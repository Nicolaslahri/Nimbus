# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""KeePassXC through `keepassxc-cli` (separate process), reading a dedicated database (default wallet/wallet.kdbx).

Secrets travel on stdin only: the database password is written as the first line of the child's stdin, never argv and
never an environment variable. Each CLI call opens the database again (that costs one KDF run, about a second), so
the master password is kept in a SecretBuf in this process while the wallet is unlocked and wiped on lock. That is the
price of not keeping a long-lived `keepassxc-cli open` session whose prompts would have to be screen-scraped.

Layout inside wallet.kdbx (group "Nimbus Wallet" by default; entries elsewhere are never read, so the recycle bin
and the user's other groups stay out of reach). KeePassXC-Browser style attributes; an optional "KPH: " prefix is
accepted on the names:
  nimbus:handle           kind:slug, required
  nimbus:origins          https origins, space or comma separated (logins fall back to URL and KP2A_URL* attributes)
  nimbus:payment_origins  https origins of payment iframes
  login   UserName, Password, otp (KeePassXC TOTP; the code comes from `show -t`)
  card    nimbus:card_number, nimbus:card_exp (MM/YY), nimbus:card_name, nimbus:card_cvv (only released if CVV option on)
  upi     nimbus:upi_id
  addr    nimbus:addr_line1, _line2, _city, _state, _postal, _phone, _name

This adapter is READ-ONLY: put/delete/set_binding refuse. keepassxc-cli cannot set arbitrary custom attributes on add
and edit [verify per version], and passing values as arguments is not allowed here. Add items in KeePassXC.
[verify] `export --format xml` prints protected values in clear, and `show --show-protected --attributes` prints one
attribute value alone with --quiet; both are what 2.7.x documents."""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Optional

from ..config import load_settings, wallet_dir
from ..models import FillRole, Handle, InvalidHandle, ItemKind
from ._cli import BinaryPins, CliResult, clean_env, load_options, opt_str, run_cli
from ._external import (ADDR_FIELDS, CARD_FIELDS, HANDLE_FIELD, ORIGINS_FIELD, PAYMENT_ORIGINS_FIELD, UPI_FIELD, Entry,
                        ExternalBackend, build_binding, make_entry)
from .base import AuthFailed, BackendUnavailable, NotFound, SecretBuf
from .local import _ROLE_FIELD, _UPI, luhn_ok

_KPH = "kph: "


@dataclass
class KeePassXCConfig:
    db_path: Optional[str] = None
    group: str = "Nimbus Wallet"
    key_file: Optional[str] = None
    cli_path: Optional[str] = None
    timeout: float = 60.0

    def validate(self) -> "KeePassXCConfig":
        self.db_path = self.db_path or os.path.join(wallet_dir(), "wallet.kdbx")
        if not os.path.isabs(self.db_path):
            raise BackendUnavailable("the KeePassXC database path must be absolute")
        if self.key_file and not os.path.isabs(self.key_file):
            raise BackendUnavailable("the key file path must be absolute")
        if not self.group or self.group.startswith("-") or "\0" in self.group:
            raise BackendUnavailable("invalid KeePassXC group name")
        return self


def _canon(key: str) -> str:
    k = key.strip().lower()
    return k[len(_KPH):].strip() if k.startswith(_KPH) else k


def _entry_strings(e: "ET.Element") -> dict:
    """{canonical lower-case key: (real key, value)} for the direct String children of an Entry."""
    out: dict = {}
    for s in e.findall("String"):
        k, v = s.findtext("Key"), s.findtext("Value")
        if k is not None:
            out[_canon(k)] = (k, v or "")
    return out


def _find_group(root: "ET.Element", path: str) -> "Optional[ET.Element]":
    cur = root
    for part in [p for p in path.split("/") if p]:
        nxt = next((g for g in cur.findall("Group") if g.findtext("Name") == part), None)
        if nxt is None:
            return None
        cur = nxt
    return cur


class KeePassXCBackend(ExternalBackend):
    name = "keepassxc"
    read_only = True

    def __init__(self, config: Optional[KeePassXCConfig] = None, *, pins: Optional[BinaryPins] = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.cfg = (config or KeePassXCConfig()).validate()
        self.pins = pins or BinaryPins()
        self._master: Optional[SecretBuf] = None
        self._group_path = self.cfg.group.strip("/")

    # ------------------------------------------------------------ process
    def _cli(self, args: list) -> CliResult:
        binary = self.pins.resolve("keepassxc-cli", self.cfg.cli_path)
        opts = ["-q"]
        stdin: Optional[bytes] = None
        if self.cfg.key_file:
            opts += ["-k", self.cfg.key_file]
        if self._master is not None and len(self._master):
            stdin = self._master.expose() + b"\n"
        else:
            opts += ["--no-password"]
        return run_cli(binary, [args[0], *opts, *args[1:]], env=clean_env(), stdin=stdin, timeout=self.cfg.timeout)

    @staticmethod
    def _fail(res: CliResult, what: str) -> None:
        s = res.stderr
        if "invalid credentials" in s or "wrong password" in s or "invalid key" in s:
            raise AuthFailed("wrong database password or key file")
        if "could not find entry" in s or "not found" in s:
            raise NotFound(f"{what}: not found")
        if "failed to open" in s or "no such file" in s or "file not found" in s:
            raise BackendUnavailable("the KeePassXC database could not be opened")
        raise BackendUnavailable(f"keepassxc-cli {what} failed")

    # ------------------------------------------------------------ lifecycle
    def _do_unlock(self, secret: SecretBuf) -> None:
        pw = secret.expose()
        if b"\n" in pw or b"\0" in pw:
            raise AuthFailed("wrong database password or key file")
        if not os.path.isfile(self.cfg.db_path):
            raise BackendUnavailable("the KeePassXC database does not exist: create wallet.kdbx in KeePassXC first")
        old, self._master = self._master, SecretBuf(pw, "keepass-master")
        if old is not None:
            old.wipe()
        # The probe is the index read itself (_load_index); a wrong password raises AuthFailed there.
        self._unlocked = False

    def _reset(self) -> None:
        super()._reset()
        if self._master is not None:
            self._master.wipe()
            self._master = None

    def _extra_status(self) -> dict:
        return {"database": os.path.basename(self.cfg.db_path), "group": self.cfg.group, "read_only": True}

    # ------------------------------------------------------------ index
    def _load_index(self) -> "list[Entry]":
        r = self._cli(["export", "--format", "xml", self.cfg.db_path])
        if not r.ok:
            self._fail(r, "export")
        raw = r.stdout
        if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
            raise BackendUnavailable("unexpected XML from keepassxc-cli")
        try:
            tree = ET.fromstring(raw)
        except ET.ParseError:
            raise BackendUnavailable("keepassxc-cli answered with something that is not XML") from None
        root = tree.find("Root")
        top = root.find("Group") if root is not None else None
        grp = _find_group(top, self._group_path) if top is not None else None
        if grp is None:
            raise BackendUnavailable(f"the group {self.cfg.group!r} was not found in the database")
        found: list = []
        counts: dict = {}
        for path, e in self._entries(grp, self._group_path):
            counts[path] = counts.get(path, 0) + 1
            found.append((path, e))
        out = []
        for path, e in found:
            if counts[path] > 1 or path.startswith("-"):
                continue                       # two entries with one path cannot be told apart by the CLI
            ent = self._entry_from_xml(path, e)
            if ent is not None:
                out.append(ent)
        return out

    def _entries(self, group: "ET.Element", prefix: str):
        for e in group.findall("Entry"):
            title = next((v for k, v in ((s.findtext("Key"), s.findtext("Value")) for s in e.findall("String")) if k == "Title"), None)
            if title and "/" not in title:
                yield f"{prefix}/{title}", e
        for g in group.findall("Group"):
            name = g.findtext("Name") or ""
            if name and "/" not in name:
                yield from self._entries(g, f"{prefix}/{name}")

    def _entry_from_xml(self, path: str, e: "ET.Element") -> Optional[Entry]:
        s = _entry_strings(e)
        val = lambda k: s.get(k, ("", ""))[1].strip()  # noqa: E731
        try:
            h = Handle.parse(val(HANDLE_FIELD))
        except InvalidHandle:
            return None
        f = self._fields(h.kind, s)
        if f is None:
            return None
        urls = [val("url")] + [v for k, (_, v) in s.items() if k.startswith("kp2a_url")] if h.kind is ItemKind.LOGIN else []
        binding = build_binding(val(ORIGINS_FIELD), val(PAYMENT_ORIGINS_FIELD), urls)
        keys = {role: s[a][0] for role, a in self._attr_names(h.kind).items() if a in s}
        return make_entry(h, path, path.rsplit("/", 1)[-1], f, binding, {"keys": keys, "has_otp": "otp" in s})

    @staticmethod
    def _attr_names(kind: ItemKind) -> dict:
        m = {ItemKind.CARD: CARD_FIELDS, ItemKind.ADDR: ADDR_FIELDS, ItemKind.UPI: {"upi_id": UPI_FIELD},
             ItemKind.LOGIN: {"username": "username", "password": "password"}}[kind]
        return m

    def _fields(self, kind: ItemKind, s: dict) -> Optional[dict]:
        f = {k: s.get(a, ("", ""))[1].strip() for k, a in self._attr_names(kind).items()}
        if kind is ItemKind.CARD:
            f["number"] = re.sub(r"[ -]", "", f["number"])
            ok = luhn_ok(f["number"])
        elif kind is ItemKind.UPI:
            ok = bool(_UPI.match(f["upi_id"]))
        elif kind is ItemKind.ADDR:
            ok = bool(f["line1"])
        else:
            ok = bool(f["username"] or f["password"])
        return f if ok else None

    # ------------------------------------------------------------ reads
    def _fetch(self, entry: Entry, role: FillRole) -> "str | None":
        if role is FillRole.TOTP:
            if not entry.extra.get("has_otp"):
                return None
            r = self._cli(["show", "-t", self.cfg.db_path, entry.ref])
        else:
            field = _ROLE_FIELD[role]
            attr = {"username": "UserName", "password": "Password"}.get(field) or entry.extra["keys"].get(field)
            if not attr:
                return None
            r = self._cli(["show", "-s", "-a", attr, self.cfg.db_path, entry.ref])
        if not r.ok:
            self._fail(r, "show")
        out = r.stdout.decode("utf-8", "replace")
        return out[:-2] if out.endswith("\r\n") else out[:-1] if out.endswith("\n") else out


def create(settings: Any = None) -> KeePassXCBackend:
    o = load_options("keepassxc")
    cfg = KeePassXCConfig(db_path=opt_str(o, "db_path"), group=opt_str(o, "group", "Nimbus Wallet") or "Nimbus Wallet",
                          key_file=opt_str(o, "key_file"), cli_path=opt_str(o, "cli_path"))
    return KeePassXCBackend(cfg, store_cvv=lambda: load_settings().store_cvv)
