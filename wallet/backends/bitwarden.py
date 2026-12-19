# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Bitwarden and self-hosted Vaultwarden through the official `bw` CLI (a separate process; GPL-3.0, never linked).

How secrets travel:
  * master password: private env var NIMBUS_BW_PW read by `--passwordenv`, never argv, never a file;
  * API key (optional): BW_CLIENTID / BW_CLIENTSECRET in the child's environment for `bw login --apikey`;
  * session key (BW_SESSION): returned by `bw unlock --raw`, held only in a SecretBuf in this process, handed to each
    later call through the environment of that one child, wiped on lock;
  * item secrets to write: base64 JSON on the child's stdin (`bw create item` / `bw edit item` read stdin when no
    argument is given) so they are never in argv.
Every call is its own short subprocess. `bw serve` is not used. bw gets a private data directory (mode 0700) so it
never touches the user's own bw login. Items are read ONLY from one collection ("Nimbus Wallet" by default, ideally
a dedicated Vaultwarden user in an organisation so the CLI cannot see the personal vault at all).

Item mapping (the item needs the custom field `nimbus:handle` = kind:slug, e.g. login:blinkit):
  Login -> login:*   username, password, `bw get totp`; origins from `nimbus:origins` or else the https URIs
  Card -> card:*     number, expiry, cardholder; the code is returned only if the CVV option is on
  Identity -> addr:* address1/2, city, state, postal code, phone
  Secure note (or login) with custom field `nimbus:upi_id` -> upi:*
  `nimbus:origins` / `nimbus:payment_origins`: space or comma separated https origins.

Known limits, flagged [verify] where behaviour was taken from docs and not from a live server:
  * `bw list items` and `bw get item` print full item JSON, so secrets pass through this process's memory as bytes
    that Python cannot zero. Only the requested field is kept in a SecretBuf.
  * Master-password reprompt is not enforced by the CLI. Items with reprompt on are therefore NOT offered
    (honour_reprompt=True) so a user who set it does not get a silent bypass.
  * Vaultwarden [verify]: Card and Identity items work; `bw get totp` works; creating an organisation item directly
    with organizationId + collectionIds works on current Vaultwarden; login with 2FA needs the API key (a 2FA code
    would have to go in argv, which we refuse). `bw config server` is refused by bw while logged in.
  * Your own CA: set `ca_cert` (becomes NODE_EXTRA_CA_CERTS). NODE_TLS_REJECT_UNAUTHORIZED is never passed on."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from ..config import load_settings, wallet_dir
from ..models import FillRole, Handle, InvalidHandle, ItemKind, OriginBinding
from ._cli import (BinaryPins, CliResult, clean_env, load_options, opt_str, parse_json, private_dir, run_cli)
from ._external import (HANDLE_FIELD, ORIGINS_FIELD, PAYMENT_ORIGINS_FIELD, UPI_FIELD, Entry, ExternalBackend,
                        build_binding, make_entry)
from .base import AuthFailed, BackendUnavailable, Locked, NotFound, SecretBuf
from .local import _ROLE_FIELD, _UPI, luhn_ok

_PW_ENV = "NIMBUS_BW_PW"
_SESSION = re.compile(r"^[A-Za-z0-9+/=_-]{40,200}$")
_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")
T_LOGIN, T_NOTE, T_CARD, T_IDENTITY = 1, 2, 3, 4
_TYPES = {ItemKind.LOGIN: (T_LOGIN,), ItemKind.CARD: (T_CARD,), ItemKind.ADDR: (T_IDENTITY,),
          ItemKind.UPI: (T_NOTE, T_LOGIN)}


@dataclass
class BitwardenConfig:
    server_url: Optional[str] = None
    org_id: Optional[str] = None
    collection: str = "Nimbus Wallet"
    email: Optional[str] = None
    bw_path: Optional[str] = None
    appdata_dir: Optional[str] = None
    ca_cert: Optional[str] = None
    timeout: float = 30.0
    honour_reprompt: bool = True
    permanent_delete: bool = False       # False: deleted items go to the Bitwarden trash (recoverable)

    def validate(self) -> "BitwardenConfig":
        if self.server_url:
            self.server_url = normalise_server_url(self.server_url)
        if self.org_id and not _UUID.match(self.org_id):
            raise BackendUnavailable("organisation id is not a UUID")
        if self.ca_cert and not (os.path.isabs(self.ca_cert) and os.path.isfile(self.ca_cert)):
            raise BackendUnavailable("ca_cert must be the absolute path of an existing certificate file")
        return self


def normalise_server_url(url: str) -> str:
    """https only (plain http only for loopback), no credentials, no path tricks."""
    try:
        p = urlsplit(url.strip())
        host = p.hostname or ""
        p.port  # noqa: B018  raises on a bad port
    except ValueError:
        raise BackendUnavailable("the Bitwarden server URL is not valid") from None
    loopback = host in ("localhost", "127.0.0.1", "::1")
    if p.scheme not in ("https", "http") or not host or p.username or p.password or p.query or p.fragment:
        raise BackendUnavailable("the Bitwarden server URL is not valid")
    if p.scheme == "http" and not loopback:
        raise BackendUnavailable("the Bitwarden server must use https (plain http only for localhost)")
    return url.strip().rstrip("/")


def _cf(item: dict) -> dict:
    out = {}
    for f in item.get("fields") or []:
        n = f.get("name")
        if isinstance(n, str) and isinstance(f.get("value"), str):
            out.setdefault(n.strip().lower(), f["value"])
    return out


def _str(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _item_fields(it: dict, kind: ItemKind, cf: dict) -> dict:
    """Bitwarden item -> the field names the local vault uses (username, number, line1, ...)."""
    if kind is ItemKind.LOGIN:
        lg = it.get("login") or {}
        return {"username": _str(lg.get("username")), "password": lg.get("password") or ""}
    if kind is ItemKind.CARD:
        c = it.get("card") or {}
        num = re.sub(r"[ -]", "", _str(c.get("number")))
        out = {"number": num, "name": _str(c.get("cardholderName")), "cvv": _str(c.get("code"))}
        try:
            out["exp"] = f"{int(c['expMonth']):02d}/{int(c['expYear']) % 100:02d}"
        except (KeyError, ValueError, TypeError):
            pass
        return out
    if kind is ItemKind.ADDR:
        i = it.get("identity") or {}
        name = " ".join(x for x in (_str(i.get("firstName")), _str(i.get("middleName")), _str(i.get("lastName"))) if x)
        return {"name": name, "line1": _str(i.get("address1")), "line2": _str(i.get("address2")),
                "city": _str(i.get("city")), "state": _str(i.get("state")), "postal": _str(i.get("postalCode")),
                "phone": _str(i.get("phone"))}
    return {"upi_id": cf.get(UPI_FIELD, "").strip()}


def _item_ok(kind: ItemKind, f: dict) -> bool:
    if kind is ItemKind.LOGIN:
        return bool(f["username"] or f["password"])
    if kind is ItemKind.CARD:
        return luhn_ok(f["number"])
    if kind is ItemKind.ADDR:
        return bool(f["line1"])
    return bool(_UPI.match(f["upi_id"]))


def _b64(obj: dict) -> bytes:
    return base64.b64encode(json.dumps(obj).encode())


class BitwardenBackend(ExternalBackend):
    name = "bitwarden"

    def __init__(self, config: Optional[BitwardenConfig] = None, *, pins: Optional[BinaryPins] = None,
                 api_key: Optional[Callable[[], "tuple[SecretBuf, SecretBuf] | None"]] = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.cfg = (config or BitwardenConfig()).validate()
        self.pins = pins or BinaryPins()
        self._api_key = api_key
        self._session: Optional[SecretBuf] = None
        self._org: Optional[str] = None
        self._coll: Optional[str] = None
        self._reprompt_skipped = 0
        self._synced = False

    # ------------------------------------------------------------ process plumbing
    def _appdata(self) -> str:
        return private_dir(self.cfg.appdata_dir or os.path.join(wallet_dir(), "bw-data"))

    def _bw(self, args: list, *, session: bool = True, stdin: Optional[bytes] = None, env: Optional[dict] = None,
            forbidden: tuple = (), timeout: Optional[float] = None) -> CliResult:
        binary = self.pins.resolve("bw", self.cfg.bw_path)
        e = {"BITWARDENCLI_APPDATA_DIR": self._appdata(), "BW_NOINTERACTION": "true"}
        if self.cfg.ca_cert:
            e["NODE_EXTRA_CA_CERTS"] = self.cfg.ca_cert
        if session:
            if self._session is None:
                raise Locked("wallet is locked")
            e["BW_SESSION"] = self._session.expose_str()
        e.update(env or {})
        return run_cli(binary, [*args, "--nointeraction"], env=clean_env(e), stdin=stdin,
                       timeout=timeout or self.cfg.timeout, forbidden=forbidden)

    @staticmethod
    def _fail(res: CliResult, what: str) -> "None":
        """Turn a failed bw call into a wallet error with a fixed message (stderr is never repeated)."""
        s = res.stderr
        if "invalid master password" in s or "password is incorrect" in s or "username or password is incorrect" in s:
            raise AuthFailed("wrong master password")
        if "client_id or client_secret" in s or "invalid_client" in s:
            raise AuthFailed("the Bitwarden API key was rejected")
        if "not logged in" in s or "vault is locked" in s or "invalid session" in s or "session key is invalid" in s:
            raise Locked("the Bitwarden session is no longer valid; unlock again")
        if "not found" in s:
            raise NotFound(f"{what}: not found")
        if "two-step" in s or "two step" in s or "two-factor" in s or "captcha" in s:
            raise BackendUnavailable("this account needs two-step login or a captcha; use an API key login instead")
        if "certificate" in s or "self-signed" in s or "self signed" in s or "unable to verify" in s or "ssl" in s:
            raise BackendUnavailable("TLS problem talking to the server; if you use your own CA set ca_cert")
        if "econnrefused" in s or "enotfound" in s or "fetch failed" in s or "network" in s or "timed out" in s:
            raise BackendUnavailable("the Bitwarden server cannot be reached")
        raise BackendUnavailable(f"bw {what} failed")

    def _json(self, res: CliResult, what: str) -> Any:
        if not res.ok:
            self._fail(res, what)
        return parse_json(res.stdout)

    # ------------------------------------------------------------ unlock / lock
    def _do_unlock(self, secret: SecretBuf) -> None:
        pw = secret.expose()
        if not pw or b"\0" in pw or b"\n" in pw:
            raise AuthFailed("wrong master password")
        env = {_PW_ENV: pw.decode("utf-8")}
        forb = (pw,)
        st = self._json(self._bw(["status"], session=False), "status")
        state = st.get("status") if isinstance(st, dict) else None
        if state == "unauthenticated":
            if self.cfg.server_url:
                r = self._bw(["config", "server", self.cfg.server_url], session=False)
                if not r.ok:
                    self._fail(r, "config server")
            self._login(env, forb)
        elif state in ("locked", "unlocked"):
            if self.cfg.server_url and normalise_server_url(str(st.get("serverUrl") or "https://vault.bitwarden.com")) \
                    != self.cfg.server_url:
                raise BackendUnavailable("bw is logged in to a different server than the one configured; log out first")
            if self.cfg.email and str(st.get("userEmail") or "").lower() != self.cfg.email.lower():
                raise BackendUnavailable("bw is logged in as a different account than the one configured")
        else:
            raise BackendUnavailable("unexpected answer from `bw status`")
        if self._session is None:
            r = self._bw(["unlock", "--passwordenv", _PW_ENV, "--raw"], session=False, env=env, forbidden=forb)
            if not r.ok:
                self._fail(r, "unlock")
            self._set_session(r.stdout)

    def _login(self, env: dict, forb: tuple) -> None:
        creds = self._api_key() if self._api_key else None
        if creds:
            cid, csec = creds
            try:
                r = self._bw(["login", "--apikey"], session=False,
                             env={"BW_CLIENTID": cid.expose_str(), "BW_CLIENTSECRET": csec.expose_str()})
            finally:
                cid.wipe()
                csec.wipe()
            if not r.ok:
                self._fail(r, "login")
        elif self.cfg.email:
            r = self._bw(["login", self.cfg.email, "--passwordenv", _PW_ENV, "--raw"], session=False, env=env,
                         forbidden=forb)
            if not r.ok:
                self._fail(r, "login")
            self._set_session(r.stdout)
        else:
            raise BackendUnavailable("bw is not logged in; set the account email (or an API key) in the wallet settings")

    def _set_session(self, raw: bytes) -> None:
        tok = raw.decode("utf-8", "replace").strip()
        if not _SESSION.match(tok):
            raise BackendUnavailable("bw returned an unusable session key")
        if self._session is not None:
            self._session.wipe()
        self._session = SecretBuf(tok, "bw-session")

    def _do_lock(self) -> None:
        try:
            self._bw(["lock"], session=False, timeout=10)
        except Exception:  # noqa: BLE001  locking must always finish; the in-memory session is wiped regardless
            pass

    def _reset(self) -> None:
        super()._reset()
        if self._session is not None:
            self._session.wipe()
            self._session = None
        self._org = self._coll = None

    def forget_all(self) -> None:
        self.lock()
        try:
            self._bw(["logout"], session=False, timeout=15)
        except Exception:  # noqa: BLE001
            pass
        d = self.cfg.appdata_dir or os.path.join(wallet_dir(), "bw-data")
        if os.path.isdir(d) and not os.path.islink(d):
            shutil.rmtree(d, ignore_errors=True)

    def _extra_status(self) -> dict:
        return {"collection": self.cfg.collection, "reprompt_skipped": self._reprompt_skipped,
                "synced": self._synced,
                "note": "Master-password reprompt items are not offered (the CLI cannot honour reprompt)"}

    # ------------------------------------------------------------ index
    def _resolve_collection(self) -> None:
        r = self._bw(["list", "collections", "--search", self.cfg.collection])
        cols = [c for c in (self._json(r, "list collections") or [])
                if isinstance(c, dict) and c.get("name") == self.cfg.collection
                and (not self.cfg.org_id or c.get("organizationId") == self.cfg.org_id)]
        if not cols:
            raise BackendUnavailable(f"the collection {self.cfg.collection!r} was not found for this account")
        if len({c.get("organizationId") for c in cols}) > 1:
            raise BackendUnavailable("several organisations have that collection; set org_id in the wallet settings")
        self._coll, self._org = cols[0]["id"], cols[0]["organizationId"]

    def _load_index(self) -> "list[Entry]":
        s = self._bw(["sync"], timeout=120)
        self._synced = s.ok          # a failed sync only means the local copy may be stale; the list still works
        self._resolve_collection()
        r = self._bw(["list", "items", "--organizationid", self._org, "--collectionid", self._coll], timeout=120)
        items = self._json(r, "list items")
        out, self._reprompt_skipped = [], 0
        for it in items if isinstance(items, list) else []:
            e = self._entry_from_item(it)
            if e is not None:
                out.append(e)
        return out

    def _member(self, it: dict) -> bool:
        return (isinstance(it, dict) and not it.get("deletedDate") and it.get("organizationId") == self._org
                and self._coll in (it.get("collectionIds") or []))

    def _entry_from_item(self, it: dict) -> Optional[Entry]:
        if not self._member(it):
            return None
        if self.cfg.honour_reprompt and it.get("reprompt"):
            self._reprompt_skipped += 1
            return None
        cf = _cf(it)
        try:
            h = Handle.parse(cf.get(HANDLE_FIELD, "").strip())
        except InvalidHandle:
            return None
        if it.get("type") not in _TYPES[h.kind]:
            return None
        f = _item_fields(it, h.kind, cf)
        if not _item_ok(h.kind, f):
            return None
        urls = [u.get("uri", "") for u in ((it.get("login") or {}).get("uris") or []) if isinstance(u, dict)] \
            if h.kind is ItemKind.LOGIN else []
        binding = build_binding(cf.get(ORIGINS_FIELD), cf.get(PAYMENT_ORIGINS_FIELD), urls)
        return make_entry(h, str(it.get("id")), str(it.get("name") or ""), f, binding)

    # ------------------------------------------------------------ reads
    def _get_item(self, entry: Entry) -> dict:
        it = self._json(self._bw(["get", "item", entry.ref]), "get item")
        if not isinstance(it, dict) or it.get("id") != entry.ref or not self._member(it):
            raise NotFound("the item is no longer in the wallet collection")
        if _cf(it).get(HANDLE_FIELD, "").strip() != str(entry.handle):
            raise NotFound("the item no longer carries this handle")
        if self.cfg.honour_reprompt and it.get("reprompt"):
            raise Locked("this item requires master-password reprompt, which the CLI cannot do")
        return it

    def _fetch(self, entry: Entry, role: FillRole) -> "str | None":
        if role is FillRole.TOTP:
            r = self._bw(["get", "totp", entry.ref])
            if not r.ok:
                self._fail(r, "get totp")
            return r.stdout.decode("utf-8", "replace").strip() or None
        it = self._get_item(entry)
        f = _item_fields(it, entry.handle.kind, _cf(it))
        return f.get(_ROLE_FIELD[role]) or None

    # ------------------------------------------------------------ writes
    @staticmethod
    def _set_cf(item: dict, values: dict, hidden: tuple = ()) -> None:
        keep = [f for f in (item.get("fields") or []) if str(f.get("name", "")).strip().lower() not in values]
        for k, v in values.items():
            if v:
                keep.append({"name": k, "value": v, "type": 1 if k in hidden else 0})
        item["fields"] = keep

    def _build(self, item: dict, h: Handle, f: dict, binding: OriginBinding, label: str) -> dict:
        item["name"] = label or h.slug
        item.setdefault("reprompt", 0)
        if h.kind is ItemKind.LOGIN:
            item["type"] = T_LOGIN
            lg = item.setdefault("login", {})
            lg["username"], lg["password"], lg["totp"] = f.get("username"), f.get("password"), f.get("totp_secret") or lg.get("totp")
            lg["uris"] = [{"match": 1, "uri": o} for o in binding.origins]
        elif h.kind is ItemKind.CARD:
            item["type"] = T_CARD
            mm, yy = (f["exp"].split("/") if f.get("exp") else (None, None))
            item["card"] = {"cardholderName": f.get("name"), "number": f["number"], "brand": None,
                            "expMonth": str(int(mm)) if mm else None, "expYear": str(2000 + int(yy)) if yy else None,
                            "code": f.get("cvv")}
        elif h.kind is ItemKind.ADDR:
            item["type"] = T_IDENTITY
            item["identity"] = {"firstName": f.get("name"), "address1": f["line1"], "address2": f.get("line2"),
                                "city": f.get("city"), "state": f.get("state"), "postalCode": f.get("postal"),
                                "phone": f.get("phone")}
        else:
            item["type"] = T_NOTE
            item["secureNote"] = {"type": 0}
        self._set_cf(item, {HANDLE_FIELD: str(h), ORIGINS_FIELD: " ".join(binding.origins),
                            PAYMENT_ORIGINS_FIELD: " ".join(binding.payment_iframe_origins),
                            UPI_FIELD: f.get("upi_id", "") if h.kind is ItemKind.UPI else ""}, hidden=(UPI_FIELD,))
        return item

    def _put(self, h: Handle, f: dict, binding: OriginBinding, label: str, existing: Optional[Entry]) -> None:
        forb = tuple(v for v in f.values() if len(v) >= 4)
        if existing is None:
            item = self._build({"organizationId": self._org, "collectionIds": [self._coll], "folderId": None,
                                "favorite": False, "notes": None}, h, f, binding, label)
            r = self._bw(["create", "item"], stdin=_b64(item), forbidden=forb)
        else:
            item = self._build(self._get_item(existing), h, f, binding, label or existing.label)
            r = self._bw(["edit", "item", existing.ref], stdin=_b64(item), forbidden=forb)
        if not r.ok:
            self._fail(r, "save item")

    def _delete(self, entry: Entry) -> None:
        self._get_item(entry)                       # must still be a member of the wallet collection
        r = self._bw(["delete", "item", entry.ref] + (["--permanent"] if self.cfg.permanent_delete else []))
        if not r.ok:
            self._fail(r, "delete item")

    def _set_binding(self, entry: Entry, binding: OriginBinding) -> None:
        it = self._get_item(entry)
        self._set_cf(it, {ORIGINS_FIELD: " ".join(binding.origins),
                          PAYMENT_ORIGINS_FIELD: " ".join(binding.payment_iframe_origins)})
        if entry.handle.kind is ItemKind.LOGIN:
            it.setdefault("login", {})["uris"] = [{"match": 1, "uri": o} for o in binding.origins]
        r = self._bw(["edit", "item", entry.ref], stdin=_b64(it))
        if not r.ok:
            self._fail(r, "edit item")


def create(settings: Any = None) -> BitwardenBackend:
    """Factory used by wallet.service.make_backend. Options (no secrets) come from backend-bitwarden.json."""
    o = load_options("bitwarden")
    cfg = BitwardenConfig(server_url=opt_str(o, "server_url"), org_id=opt_str(o, "org_id"),
                          collection=opt_str(o, "collection", "Nimbus Wallet") or "Nimbus Wallet",
                          email=opt_str(o, "email"), bw_path=opt_str(o, "bw_path"), ca_cert=opt_str(o, "ca_cert"),
                          appdata_dir=opt_str(o, "appdata_dir"),
                          honour_reprompt=o.get("honour_reprompt") is not False,
                          permanent_delete=o.get("permanent_delete") is True)
    return BitwardenBackend(cfg, store_cvv=lambda: load_settings().store_cvv)
