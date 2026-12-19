# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""1Password through the official `op` CLI (separate process), scoped to ONE vault (default "Nimbus Wallet").

Two ways to get in, both without a master password in this process:
  * desktop-app integration: the 1Password app asks the user (biometrics or password) for each `op` session; Nimbus
    holds nothing. This is the default and the stronger choice.
  * service account: OP_SERVICE_ACCOUNT_TOKEN, kept in the OS keychain (remember_token()) or passed to unlock().
    The token is placed in the environment of one child process at a time and wiped from here on lock.
`op run` is never used (it exposes secrets in a process environment readable through /proc). Secrets to write go on
stdin as a JSON template; argv only ever carries ids, vault ids and non-secret origin lists.

Item mapping (the item needs a field labelled `nimbus:handle` = kind:slug):
  LOGIN -> login:*   username, password, `op item get --otp`; origins from `nimbus:origins` else the item's https URLs
  CREDIT_CARD -> card:*   ccnum, expiry, cardholder, cvv (CVV released only if the CVV option is on)
  any item (a Secure Note is typical) with nimbus:upi_id / nimbus:addr_* / nimbus:card_* labelled fields -> upi:* addr:*
Known limits ([verify] = from docs, not from a live account):
  * locking Nimbus does not lock the 1Password app; Nimbus only stops calling `op` and forgets any token;
  * `op item get -` reading ids from stdin (used to read all items in two calls) falls back to one call per item;
  * piping a JSON template to `op item create` and `op item edit label[text]=value` syntax;
  * `op` keeps its own encrypted cache under ~/.op or ~/.config/op, which this adapter does not control;
  * item details are held as parsed JSON while the index is built; Python cannot zero them."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Optional

from .. import keystore as _ks
from ..config import load_settings
from ..models import FillRole, Handle, InvalidHandle, ItemKind, OriginBinding
from ._cli import (BinaryPins, CliResult, clean_env, load_options, opt_str, parse_json, parse_json_stream, run_cli)
from ._external import (ADDR_FIELDS, CARD_FIELDS, HANDLE_FIELD, ORIGINS_FIELD, PAYMENT_ORIGINS_FIELD, UPI_FIELD, Entry,
                        ExternalBackend, build_binding, make_entry)
from .base import AuthFailed, BackendUnavailable, Locked, NotFound, SecretBuf
from .local import _ROLE_FIELD, _UPI, luhn_ok

_ID = re.compile(r"^[a-z0-9]{26}$")
_TOKEN = re.compile(r"^ops_[A-Za-z0-9_\-=.+/]{20,4000}$")
TOKEN_SERVICE, TOKEN_ACCOUNT = "nimbus-wallet-op", "service-account-token"


@dataclass
class OnePasswordConfig:
    vault: str = "Nimbus Wallet"
    account: Optional[str] = None       # --account shorthand or id, when the app has several accounts
    op_path: Optional[str] = None
    timeout: float = 45.0

    def validate(self) -> "OnePasswordConfig":
        if not self.vault or self.vault.startswith("-") or "\0" in self.vault:
            raise BackendUnavailable("invalid 1Password vault name")
        if self.account and (self.account.startswith("-") or "\0" in self.account):
            raise BackendUnavailable("invalid 1Password account")
        return self


class TokenStore:
    """Service-account token in the OS keychain, refusing insecure keyrings like the wallet keystore does."""

    def __init__(self, backend: Any = None) -> None:
        self._backend = backend

    def _b(self) -> Any:
        if self._backend is None:
            self._backend = _ks._pick_system_backend()
        if not _ks.is_acceptable_backend(self._backend):
            raise _ks.KeystoreUnavailable("refusing insecure keyring backend: " + type(self._backend).__name__)
        return self._backend

    def save(self, token: SecretBuf) -> None:
        t = token.expose_str()
        if not _TOKEN.match(t):
            raise ValueError("that is not a 1Password service account token")
        self._b().set_password(TOKEN_SERVICE, TOKEN_ACCOUNT, t)

    def load(self) -> Optional[SecretBuf]:
        try:
            v = self._b().get_password(TOKEN_SERVICE, TOKEN_ACCOUNT)
        except _ks.KeystoreUnavailable:
            return None
        return SecretBuf(v, "op-token") if v and _TOKEN.match(v) else None

    def delete(self) -> None:
        try:
            self._b().delete_password(TOKEN_SERVICE, TOKEN_ACCOUNT)
        except _ks.KeystoreUnavailable:
            pass
        except Exception:  # noqa: BLE001  already gone
            pass


def _s(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _lookup(item: dict) -> "tuple[dict, dict]":
    """(labels, ids) -> value. Labels are lower-cased. First occurrence wins."""
    lab: dict = {}
    ids: dict = {}
    for f in item.get("fields") or []:
        if not isinstance(f, dict) or not isinstance(f.get("value"), str):
            continue
        if isinstance(f.get("label"), str):
            lab.setdefault(f["label"].strip().lower(), f["value"])
        if isinstance(f.get("id"), str):
            ids.setdefault(f["id"], f["value"])
        if f.get("purpose") in ("USERNAME", "PASSWORD"):
            ids.setdefault(f["purpose"].lower(), f["value"])
    return lab, ids


def _expiry(raw: str) -> str:
    raw = raw.strip()
    m = re.fullmatch(r"(\d{1,2})/(\d{2}|\d{4})", raw)
    if m:
        return f"{int(m[1]):02d}/{int(m[2]) % 100:02d}"
    m = re.fullmatch(r"(\d{4})(\d{2})", raw)           # op stores month-year as YYYYMM
    if m:
        return f"{int(m[2]):02d}/{int(m[1]) % 100:02d}"
    return ""


def _item_fields(item: dict, kind: ItemKind) -> dict:
    lab, ids = _lookup(item)
    if kind is ItemKind.LOGIN:
        return {"username": _s(ids.get("username")), "password": ids.get("password") or ""}
    if kind is ItemKind.CARD:
        num = re.sub(r"[ -]", "", _s(lab.get(CARD_FIELDS["number"]) or ids.get("ccnum")))
        out = {"number": num, "name": _s(lab.get(CARD_FIELDS["name"]) or ids.get("cardholder")),
               "cvv": _s(lab.get(CARD_FIELDS["cvv"]) or ids.get("cvv")),
               "exp": _expiry(lab.get(CARD_FIELDS["exp"]) or ids.get("expiry") or "")}
        if not out["exp"]:
            del out["exp"]
        return out
    if kind is ItemKind.ADDR:
        return {k: _s(lab.get(v)) for k, v in ADDR_FIELDS.items()}
    return {"upi_id": _s(lab.get(UPI_FIELD))}


def _item_ok(kind: ItemKind, f: dict) -> bool:
    if kind is ItemKind.LOGIN:
        return bool(f["username"] or f["password"])
    if kind is ItemKind.CARD:
        return luhn_ok(f["number"])
    if kind is ItemKind.ADDR:
        return bool(f["line1"])
    return bool(_UPI.match(f["upi_id"]))


class OnePasswordBackend(ExternalBackend):
    name = "onepassword"

    def __init__(self, config: Optional[OnePasswordConfig] = None, *, pins: Optional[BinaryPins] = None,
                 tokens: Optional[TokenStore] = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.cfg = (config or OnePasswordConfig()).validate()
        self.pins = pins or BinaryPins()
        self.tokens = tokens or TokenStore()
        self._token: Optional[SecretBuf] = None
        self._vault_id: Optional[str] = None
        self._mode = "desktop"

    # ------------------------------------------------------------ process
    def _op(self, args: list, *, stdin: Optional[bytes] = None, forbidden: tuple = ()) -> CliResult:
        binary = self.pins.resolve("op", self.cfg.op_path)
        env: dict = {}
        if self._token is not None:
            env["OP_SERVICE_ACCOUNT_TOKEN"] = self._token.expose_str()
        pre = ["--account", self.cfg.account] if self.cfg.account and self._token is None else []
        return run_cli(binary, [*args, *pre, "--no-color"], env=clean_env(env), stdin=stdin, timeout=self.cfg.timeout,
                       forbidden=forbidden)

    @staticmethod
    def _fail(res: CliResult, what: str) -> None:
        s = res.stderr
        if "service account token" in s and ("invalid" in s or "expired" in s):
            raise AuthFailed("the 1Password service account token was rejected")
        if ("not currently signed in" in s or "no accounts configured" in s or "authorization" in s
                or "authentication required" in s or "sign in" in s or "signin" in s):
            raise Locked("1Password is locked or the approval was declined; approve it in the 1Password app")
        if "isn't an item" in s or "isn't a vault" in s or "not found" in s or "could not be found" in s:
            raise NotFound(f"{what}: not found")
        if "network" in s or "connection" in s or "dial" in s or "timeout" in s:
            raise BackendUnavailable("1Password cannot be reached")
        raise BackendUnavailable(f"op {what} failed")

    # ------------------------------------------------------------ lifecycle
    def _use_token(self, buf: Optional[SecretBuf]) -> None:
        if self._token is not None:
            self._token.wipe()
        self._token = buf
        self._mode = "service-account" if buf is not None else "desktop"

    def _do_unlock(self, secret: SecretBuf) -> None:
        t = secret.expose().decode("utf-8", "replace").strip()
        self._use_token(SecretBuf(t, "op-token") if t.startswith("ops_") and _TOKEN.match(t) else None)
        self._probe()

    def unlock_with_os(self) -> None:
        """Desktop-app approval (biometrics), or the service account token from the OS keychain if one was saved."""
        with self._mu:
            self._throttle.check()
            try:
                self._use_token(self.tokens.load())
                self._probe()
                self._refresh()
            except BaseException:
                self._reset()
                raise

    def remember_token(self, token: SecretBuf) -> None:
        self.tokens.save(token)

    def forget_token(self) -> None:
        self.tokens.delete()

    def _probe(self) -> None:
        r = self._op(["vault", "list", "--format", "json"])
        if not r.ok:
            self._fail(r, "vault list")
        vaults = [v for v in (parse_json(r.stdout) or []) if isinstance(v, dict) and v.get("name") == self.cfg.vault]
        if len(vaults) != 1 or not _ID.match(str(vaults[0].get("id", ""))):
            raise BackendUnavailable(f"the vault {self.cfg.vault!r} was not found (or is ambiguous)")
        self._vault_id = vaults[0]["id"]

    def _reset(self) -> None:
        super()._reset()
        self._use_token(None)
        self._vault_id = None

    def forget_all(self) -> None:
        self.lock()
        self.tokens.delete()

    def _extra_status(self) -> dict:
        return {"vault": self.cfg.vault, "auth": self._mode,
                "note": "Locking Nimbus does not lock the 1Password app"}

    # ------------------------------------------------------------ index
    def _load_index(self) -> "list[Entry]":
        lst = self._op(["item", "list", "--vault", self._vault_id, "--format", "json"])
        if not lst.ok:
            self._fail(lst, "item list")
        meta = parse_json(lst.stdout) or []
        ids = [m["id"] for m in meta if isinstance(m, dict) and _ID.match(str(m.get("id", "")))]
        items: list = []
        bulk = self._op(["item", "get", "-", "--vault", self._vault_id, "--reveal", "--format", "json"], stdin=lst.stdout)
        if bulk.ok:
            items = parse_json_stream(bulk.stdout)
        else:                                             # [verify] older op versions: one call per item
            for i in ids:
                r = self._op(["item", "get", i, "--vault", self._vault_id, "--reveal", "--format", "json"])
                if r.ok:
                    items.append(parse_json(r.stdout))
        out = []
        for it in items:
            e = self._entry_from_item(it)
            if e is not None:
                out.append(e)
        return out

    def _in_vault(self, it: Any) -> bool:
        return (isinstance(it, dict) and _ID.match(str(it.get("id", ""))) is not None
                and (it.get("vault") or {}).get("id") == self._vault_id)

    def _entry_from_item(self, it: Any) -> Optional[Entry]:
        if not self._in_vault(it):
            return None
        lab, _ = _lookup(it)
        try:
            h = Handle.parse(_s(lab.get(HANDLE_FIELD)))
        except InvalidHandle:
            return None
        cat = it.get("category")
        if (h.kind is ItemKind.LOGIN and cat != "LOGIN") or (h.kind is ItemKind.CARD and cat not in ("CREDIT_CARD", "SECURE_NOTE")):
            return None
        f = _item_fields(it, h.kind)
        if not _item_ok(h.kind, f):
            return None
        urls = [u.get("href", "") for u in (it.get("urls") or []) if isinstance(u, dict)] if h.kind is ItemKind.LOGIN else []
        binding = build_binding(lab.get(ORIGINS_FIELD), lab.get(PAYMENT_ORIGINS_FIELD), urls)
        has_otp = any(isinstance(x, dict) and x.get("type") == "OTP" for x in it.get("fields") or [])
        return make_entry(h, it["id"], str(it.get("title") or ""), f, binding, {"has_otp": has_otp})

    # ------------------------------------------------------------ reads
    def _get_item(self, entry: Entry) -> dict:
        r = self._op(["item", "get", entry.ref, "--vault", self._vault_id, "--reveal", "--format", "json"])
        if not r.ok:
            self._fail(r, "item get")
        it = parse_json(r.stdout)
        if not self._in_vault(it) or it.get("id") != entry.ref:
            raise NotFound("the item is no longer in the wallet vault")
        if _s(_lookup(it)[0].get(HANDLE_FIELD)) != str(entry.handle):
            raise NotFound("the item no longer carries this handle")
        return it

    def _fetch(self, entry: Entry, role: FillRole) -> "str | None":
        if role is FillRole.TOTP:
            if not entry.extra.get("has_otp"):
                return None
            r = self._op(["item", "get", entry.ref, "--vault", self._vault_id, "--otp"])
            if not r.ok:
                self._fail(r, "otp")
            return r.stdout.decode("utf-8", "replace").strip() or None
        return _item_fields(self._get_item(entry), entry.handle.kind).get(_ROLE_FIELD[role]) or None

    # ------------------------------------------------------------ writes
    @staticmethod
    def _template(h: Handle, f: dict, binding: OriginBinding, label: str) -> dict:
        def fld(label_: str, value: str, type_: str = "STRING", **kw: Any) -> dict:
            return {"label": label_, "type": type_, "value": value, **kw}

        flds = [fld(HANDLE_FIELD, str(h)), fld(ORIGINS_FIELD, " ".join(binding.origins)),
                fld(PAYMENT_ORIGINS_FIELD, " ".join(binding.payment_iframe_origins))]
        t: dict = {"title": label or h.slug, "tags": ["nimbus"]}
        if h.kind is ItemKind.LOGIN:
            t["category"] = "LOGIN"
            flds += [fld("username", f.get("username", ""), id="username", purpose="USERNAME"),
                     fld("password", f.get("password", ""), "CONCEALED", id="password", purpose="PASSWORD")]
            if f.get("totp_secret"):
                flds.append(fld("one-time password", f"otpauth://totp/Nimbus?secret={f['totp_secret']}", "OTP"))
            t["urls"] = [{"href": o, "primary": i == 0} for i, o in enumerate(binding.origins)]
        elif h.kind is ItemKind.CARD:
            t["category"] = "CREDIT_CARD"
            flds += [fld("number", f["number"], "CREDIT_CARD_NUMBER", id="ccnum"),
                     fld("cardholder name", f.get("name", ""), id="cardholder")]
            if f.get("exp"):
                mm, yy = f["exp"].split("/")
                flds.append(fld("expiry date", f"{mm}/{2000 + int(yy)}", "MONTH_YEAR", id="expiry"))
            if f.get("cvv"):
                flds.append(fld("verification number", f["cvv"], "CONCEALED", id="cvv"))
        else:
            t["category"] = "SECURE_NOTE"
            if h.kind is ItemKind.UPI:
                flds.append(fld(UPI_FIELD, f["upi_id"], "CONCEALED"))
            else:
                flds += [fld(ADDR_FIELDS[k], v) for k, v in f.items() if k in ADDR_FIELDS and v]
        t["fields"] = flds
        return t

    def _put(self, h: Handle, f: dict, binding: OriginBinding, label: str, existing: Optional[Entry]) -> None:
        body = json.dumps(self._template(h, f, binding, label or (existing.label if existing else ""))).encode()
        forb = tuple(v for v in f.values() if len(v) >= 4)
        r = self._op(["item", "create", "--vault", self._vault_id, "--format", "json"], stdin=body, forbidden=forb)
        if not r.ok:
            self._fail(r, "item create")
        if existing is not None:                          # create first, archive the old copy only afterwards
            self._delete(existing)

    def _delete(self, entry: Entry) -> None:
        r = self._op(["item", "delete", entry.ref, "--vault", self._vault_id, "--archive"])
        if not r.ok:
            self._fail(r, "item delete")

    def _set_binding(self, entry: Entry, binding: OriginBinding) -> None:
        self._get_item(entry)
        r = self._op(["item", "edit", entry.ref, "--vault", self._vault_id,
                      f"{ORIGINS_FIELD}[text]={' '.join(binding.origins)}",
                      f"{PAYMENT_ORIGINS_FIELD}[text]={' '.join(binding.payment_iframe_origins)}"])
        if not r.ok:
            self._fail(r, "item edit")


def create(settings: Any = None) -> OnePasswordBackend:
    o = load_options("onepassword")
    cfg = OnePasswordConfig(vault=opt_str(o, "vault", "Nimbus Wallet") or "Nimbus Wallet", account=opt_str(o, "account"),
                            op_path=opt_str(o, "op_path"))
    return OnePasswordBackend(cfg, store_cvv=lambda: load_settings().store_cvv)
