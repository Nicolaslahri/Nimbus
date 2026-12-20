# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Built-in local vault: the fallback when the user has no password manager Nimbus can use.

No custom cryptography. Primitives are libraries: Argon2id from argon2-cffi (so parallelism p is honoured) and
XChaCha20-Poly1305 AEAD from PyNaCl (libsodium). Layout:

  master password --Argon2id(params in header)--> KDF key --AEAD--> wraps a random 32-byte DEK
  optional: OS keychain wrapping key (32 random bytes) --AEAD--> wraps the same DEK  ("OS unlock", weaker)
  DEK --AEAD, AAD = "index|v1"--> index (handle -> label, masked hint, origin binding)
  DEK --AEAD, AAD = "rec|" + handle--> one record per item (the secret fields)

Because the handle is the AAD, a record copied under another handle fails to decrypt. The index is encrypted too,
so even the list of what you store is not readable at rest.

Honest limits: records are decrypted into Python objects while a fill is prepared; Python cannot zero those copies
(SecretBuf zeroes its own bytearray only). A same-user malware can read process memory while unlocked. Rollback of
the whole file to an older copy is not detected. Argon2id cost is calibrated to roughly 0.5-1 s on this machine, never
below m=64 MiB, t=3, p=4 when memory allows (the floor on load is lower so low-memory machines can still open it)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from ..config import atomic_write, wallet_dir
from ..keystore import Keystore, KeystoreUnavailable
from ..models import FillRole, Handle, ItemKind, MaskedHint, OriginBinding, ROLES_BY_KIND
from .base import AuthFailed, BackendUnavailable, Locked, NotFound, SecretBuf, check_origin

VERSION = 1
_NPUB = 24
_AAD_DEK = b"nimbus-wallet/v1/dek"
_AAD_OS = b"nimbus-wallet/v1/dek-os"
_AAD_INDEX = b"index|v1"


class VaultCorrupt(BackendUnavailable):
    pass


class CvvNotAllowed(ValueError):
    pass


# ---------------------------------------------------------------- crypto glue (thin; primitives are libraries)

def _aead_encrypt(key: bytes, plaintext: bytes, aad: bytes) -> dict:
    from nacl.bindings import crypto_aead_xchacha20poly1305_ietf_encrypt as enc
    nonce = os.urandom(_NPUB)
    return {"n": base64.b64encode(nonce).decode(), "c": base64.b64encode(enc(plaintext, aad, nonce, key)).decode()}


def _aead_decrypt(key: bytes, blob: dict, aad: bytes) -> bytes:
    from nacl.bindings import crypto_aead_xchacha20poly1305_ietf_decrypt as dec
    from nacl.exceptions import CryptoError
    try:
        return dec(base64.b64decode(blob["c"]), aad, base64.b64decode(blob["n"]), key)
    except (CryptoError, KeyError, ValueError, TypeError):
        raise AuthFailed("could not decrypt (wrong password or corrupted data)") from None


@dataclass(frozen=True)
class KdfParams:
    m_kib: int = 65536
    t: int = 3
    p: int = 4

    FLOOR_M = 19456   # 19 MiB, OWASP minimum for Argon2id with t=2,p=1
    CEIL_M = 1048576  # 1 GiB: refuse absurd values from a tampered header (denial of service)

    def validate(self) -> "KdfParams":
        if not (self.FLOOR_M <= self.m_kib <= self.CEIL_M and 2 <= self.t <= 20 and 1 <= self.p <= 16):
            raise VaultCorrupt("KDF parameters out of the accepted range")
        return self

    @classmethod
    def minimum(cls) -> "KdfParams":
        """For tests and very small machines only."""
        return cls(cls.FLOOR_M, 2, 1)

    def to_dict(self) -> dict:
        return {"alg": "argon2id", "m": self.m_kib, "t": self.t, "p": self.p}


def derive_key(password: str, salt: bytes, params: KdfParams) -> bytes:
    from argon2.low_level import Type, hash_secret_raw
    params.validate()
    pw = unicodedata.normalize("NFKC", password).encode("utf-8")
    return hash_secret_raw(pw, salt, params.t, params.m_kib, params.p, 32, Type.ID)


def _mem_available_kib() -> Optional[int]:
    try:
        for line in open("/proc/meminfo", encoding="utf-8"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def calibrate(target_lo: float = 0.5, target_hi: float = 1.0, start: KdfParams = KdfParams()) -> KdfParams:
    """Pick parameters taking about 0.5-1 s here. Never below the start values unless memory is short."""
    m, t, p = start.m_kib, start.t, start.p
    avail = _mem_available_kib()
    if avail is not None and avail < m * 4:
        m = max(KdfParams.FLOOR_M, min(m, avail // 4))
    t0 = time.perf_counter()
    derive_key("calibration", os.urandom(16), KdfParams(m, t, p))
    dt = time.perf_counter() - t0
    if dt < target_lo:
        t = min(12, max(t, int(t * (target_lo + target_hi) / 2 / max(dt, 0.01)) + 1))
    return KdfParams(m, t, p).validate()


# ---------------------------------------------------------------- field handling

_UPI = re.compile(r"^[\w.-]{2,64}@[A-Za-z][A-Za-z0-9]{1,30}$")
_REQUIRED = {ItemKind.LOGIN: ("username", "password"), ItemKind.CARD: ("number",), ItemKind.UPI: ("upi_id",),
             ItemKind.ADDR: ("line1",)}
_ALLOWED = {ItemKind.LOGIN: {"username", "password", "totp_secret"},
            ItemKind.CARD: {"number", "exp", "exp_month", "exp_year", "name", "cvv"},
            ItemKind.UPI: {"upi_id"},
            ItemKind.ADDR: {"name", "line1", "line2", "city", "state", "postal", "phone"}}
_ROLE_FIELD = {FillRole.USERNAME: "username", FillRole.PASSWORD: "password", FillRole.TOTP: "totp_secret",
               FillRole.CC_NUMBER: "number", FillRole.CC_EXP: "exp", FillRole.CC_NAME: "name", FillRole.CC_CSC: "cvv",
               FillRole.ADDRESS_LINE1: "line1", FillRole.ADDRESS_LINE2: "line2", FillRole.ADDRESS_CITY: "city",
               FillRole.ADDRESS_STATE: "state", FillRole.ADDRESS_POSTAL: "postal", FillRole.PHONE: "phone",
               FillRole.UPI_ID: "upi_id"}


def luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def card_brand(n: str) -> str:
    if n.startswith("4"):
        return "Visa"
    if re.match(r"^(5[1-5]|2(2[2-9]|[3-6]|7[01]|720))", n):
        return "Mastercard"
    if n[:2] in ("34", "37"):
        return "Amex"
    if re.match(r"^(60|65|81|82|508)", n):
        return "RuPay"
    if n[:2] in ("36", "38") or n[:3] in ("300", "301", "302", "303", "304", "305"):
        return "Diners"
    if n[:2] == "35":
        return "JCB"
    return "Card"


def totp_now(secret_b32: str, at: Optional[float] = None, step: int = 30, digits: int = 6) -> str:
    """RFC 6238 over HMAC-SHA1 (stdlib hmac; this is the standard algorithm, not a custom scheme)."""
    key = base64.b32decode(re.sub(r"[\s-]", "", secret_b32).upper() + "=" * (-len(re.sub(r"[\s-]", "", secret_b32)) % 8))
    counter = int((time.time() if at is None else at) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 15
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def _pyrage() -> Any:
    try:
        import pyrage
        return pyrage
    except ImportError:
        raise BackendUnavailable("backups need the pyrage package (pip install pyrage)") from None


def _clean_label(label: str) -> str:
    return "".join(c for c in label if c.isprintable())[:40].strip()


def _mask_user(u: str) -> str:
    if "@" in u:
        local, dom = u.split("@", 1)
        return (local[:1] + "•••" if local else "•••") + "@" + dom
    return (u[:1] + "•••") if len(u) > 3 else "••••"


def _make_hint(handle: Handle, f: Mapping[str, str], label: str) -> str:
    k = handle.kind
    if k is ItemKind.CARD:
        n = f["number"]
        base = f"{card_brand(n)} ••{n[-4:]}"
        return f"{base} ({label})" if label else base
    if k is ItemKind.UPI:
        return "UPI ••@" + f["upi_id"].split("@", 1)[1]
    if k is ItemKind.ADDR:
        tail = " ".join(x for x in (f.get("city", ""), f.get("postal", "")) if x)
        return ", ".join(x for x in (label or "Address", tail) if x)
    return f"{label or handle.slug}: {_mask_user(f['username'])}"


class LocalVault:
    name = "local"

    def __init__(self, path: Optional[str] = None, *, keystore: Optional[Keystore] = None,
                 kdf: Optional[KdfParams] = None, store_cvv: "bool | Callable[[], bool]" = False,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.path = path or os.path.join(wallet_dir(), "vault.json")
        self.keystore = keystore or Keystore()
        self._kdf = kdf
        self._store_cvv = store_cvv if callable(store_cvv) else (lambda: store_cvv)
        self._mono = monotonic
        self._lock = threading.RLock()
        self._dek: Optional[SecretBuf] = None
        self._index: dict[str, dict] = {}
        self._fails, self._locked_until = 0, 0.0

    # ------------------------------------------------------------ file
    def exists(self) -> bool:
        return os.path.exists(self.path)

    def _read(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                doc = json.load(f)
        except OSError:
            raise BackendUnavailable("the local vault has not been created") from None
        except ValueError:
            raise VaultCorrupt("vault file is not valid JSON") from None
        if not isinstance(doc, dict) or doc.get("v") != VERSION:
            raise VaultCorrupt("unsupported vault version")
        return doc

    def _write(self, doc: dict) -> None:
        atomic_write(self.path, json.dumps(doc).encode())

    # ------------------------------------------------------------ lifecycle
    def status(self) -> dict:
        with self._lock:
            if not self.exists():
                state, mode = "uninitialised", None
            else:
                state = "unlocked" if self._dek is not None else "locked"
                try:
                    mode = "password+os" if self._read().get("os_wrap") else "password"
                except WalletErrors:
                    mode = None
            return {"name": self.name, "state": state, "unlock_mode": mode, "items": len(self._index) if self._dek else None,
                    "note": "OS unlock lets any process running as you unlock the wallet" if mode == "password+os" else ""}

    def create(self, master: SecretBuf, *, params: Optional[KdfParams] = None) -> None:
        """Make a new vault protected by the master password. Leaves it unlocked."""
        with self._lock:
            if self.exists():
                raise BackendUnavailable("a vault already exists here; forget_all() first to replace it")
            params = (params or self._kdf or calibrate()).validate()
            salt, dek = os.urandom(16), os.urandom(32)
            kk = derive_key(master.expose_str(), salt, params)
            doc = {"v": VERSION, "created": int(time.time()),
                   "kdf": {**params.to_dict(), "salt": base64.b64encode(salt).decode()},
                   "wrap": _aead_encrypt(kk, dek, _AAD_DEK), "os_wrap": None, "records": {}}
            self._dek = SecretBuf(dek, "dek")
            self._index = {}
            doc["index"] = self._seal_index()
            self._write(doc)

    def _derive_dek(self, secret: SecretBuf) -> "tuple[bytes, dict]":
        """The vault key for this master password, with the wrong-attempt lockout. Caller holds the lock."""
        now = self._mono()
        if now < self._locked_until:
            raise Locked(f"too many wrong attempts; try again in {int(self._locked_until - now) + 1} s")
        doc = self._read()
        k = doc.get("kdf") or {}
        try:
            params = KdfParams(int(k["m"]), int(k["t"]), int(k["p"])).validate()
            salt = base64.b64decode(k["salt"])
        except (KeyError, ValueError, TypeError):
            raise VaultCorrupt("bad KDF header") from None
        try:
            dek = _aead_decrypt(derive_key(secret.expose_str(), salt, params), doc["wrap"], _AAD_DEK)
        except AuthFailed:
            self._fails += 1
            if self._fails >= 5:
                self._locked_until = now + min(300, 2 ** (self._fails - 5))
            raise
        self._fails, self._locked_until = 0, 0.0
        return dek, doc

    def unlock(self, secret: SecretBuf) -> None:
        with self._lock:
            dek, doc = self._derive_dek(secret)
            self._open(dek, doc)

    def verify_master(self, secret: SecretBuf) -> None:
        """Re-check the master password of an already unlocked vault (a fresh confirm before showing a value). Same lockout
        as unlock; changes nothing. Raises AuthFailed / Locked."""
        with self._lock:
            self._need_dek()
            self._derive_dek(secret)

    def verify_os(self) -> None:
        """The OS-keychain version of verify_master (only when OS unlock is enabled for this vault)."""
        with self._lock:
            self._need_dek()
            doc = self._read()
            if not doc.get("os_wrap"):
                raise Locked("OS unlock is not enabled for this vault")
            key = self.keystore.get()
            if key is None:
                raise Locked("the OS keychain has no wrapping key for this vault")
            _aead_decrypt(key, doc["os_wrap"], _AAD_OS)

    def unlock_with_os(self) -> None:
        """Unlock with the key held by the OS keychain. Weaker: any process as this user can do this. The keychain is asked
        BEFORE the vault lock is taken: a locked keychain may wait on a prompt and must not freeze status calls."""
        doc = self._read()
        if not doc.get("os_wrap"):
            raise Locked("OS unlock is not enabled for this vault")
        key = self.keystore.get()
        if key is None:
            raise Locked("the OS keychain has no wrapping key for this vault")
        with self._lock:
            if self._dek is not None:
                return   # unlocked meanwhile (typed password); keep that session
            self._open(_aead_decrypt(key, doc["os_wrap"], _AAD_OS), doc)

    def _open(self, dek: bytes, doc: dict) -> None:
        self._dek = SecretBuf(dek, "dek")
        try:
            self._index = json.loads(_aead_decrypt(dek, doc["index"], _AAD_INDEX))["items"]
        except (ValueError, KeyError):
            self.lock()
            raise VaultCorrupt("index unreadable") from None

    def lock(self) -> None:
        with self._lock:
            if self._dek is not None:
                self._dek.wipe()
            self._dek, self._index = None, {}

    def enable_os_unlock(self) -> None:
        with self._lock:
            dek = self._need_dek()
            key = self.keystore.get() or self.keystore.create()
            doc = self._read()
            doc["os_wrap"] = _aead_encrypt(key, dek.expose(), _AAD_OS)
            self._write(doc)

    def disable_os_unlock(self) -> None:
        with self._lock:
            doc = self._read()
            doc["os_wrap"] = None
            self._write(doc)
            try:
                self.keystore.delete()
            except KeystoreUnavailable:
                pass

    def change_master(self, new: SecretBuf, *, params: Optional[KdfParams] = None) -> None:
        with self._lock:
            dek = self._need_dek()
            params = (params or self._kdf or calibrate()).validate()
            salt = os.urandom(16)
            doc = self._read()
            doc["kdf"] = {**params.to_dict(), "salt": base64.b64encode(salt).decode()}
            doc["wrap"] = _aead_encrypt(derive_key(new.expose_str(), salt, params), dek.expose(), _AAD_DEK)
            self._write(doc)

    def forget_all(self) -> None:
        """Delete the vault file and the OS keychain entry. Not recoverable."""
        with self._lock:
            self.lock()
            try:
                self.keystore.delete()
            except KeystoreUnavailable:
                pass
            for p in (self.path,):
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass
            self._fails, self._locked_until = 0, 0.0

    # ------------------------------------------------------------ backup (age format)
    def export_backup(self, path: str, passphrase: SecretBuf) -> int:
        """Write every item, decrypted, into one age-encrypted file (scrypt passphrase recipient; pyrage, an `age`
        implementation, does the cryptography). The file is the user's offline backup and can be read with the `age`
        tool. Needs the vault unlocked. CVV is included only if it was stored. Returns the item count."""
        pyrage = _pyrage()
        pw = passphrase.expose_str()
        if len(pw) < 12:
            raise ValueError("backup passphrase must be at least 12 characters")
        with self._lock:
            dek = self._need_dek().expose()
            doc = self._read()
            items = []
            for hs, entry in sorted(self._index.items()):
                h = Handle.parse(hs)
                rec = _aead_decrypt(dek, doc["records"][self._rid(h)], b"rec|" + str(h).encode())
                items.append({"handle": hs, "label": entry["label"], "binding": entry["binding"],
                              "fields": json.loads(rec)})
        plain = bytearray(json.dumps({"format": "nimbus-wallet-export", "v": 1, "created": int(time.time()),
                                      "items": items}).encode())
        try:
            atomic_write(path, pyrage.passphrase.encrypt(bytes(plain), pw))
        finally:
            for i in range(len(plain)):
                plain[i] = 0
        return len(items)

    def import_backup(self, path: str, passphrase: SecretBuf) -> int:
        """Read a file made by export_backup() and put() every item (so all validation and the CVV rule apply)."""
        pyrage = _pyrage()
        try:
            with open(path, "rb") as f:
                blob = f.read(16 * 1024 * 1024 + 1)
        except OSError:
            raise BackendUnavailable("the backup file cannot be read") from None
        if len(blob) > 16 * 1024 * 1024:
            raise ValueError("backup file is too large")
        try:
            doc = json.loads(pyrage.passphrase.decrypt(blob, passphrase.expose_str()))
        except Exception:  # noqa: BLE001  pyrage raises its own types; all mean wrong passphrase or damaged file
            raise AuthFailed("wrong backup passphrase or damaged file") from None
        if not isinstance(doc, dict) or doc.get("format") != "nimbus-wallet-export" or doc.get("v") != 1:
            raise ValueError("not a Nimbus wallet backup")
        n = 0
        for it in doc.get("items", []):
            self.put(Handle.parse(it["handle"]), it["fields"], OriginBinding.from_dict(it["binding"]), label=it.get("label", ""))
            n += 1
        return n

    # ------------------------------------------------------------ items
    def _need_dek(self) -> SecretBuf:
        if self._dek is None:
            raise Locked("wallet is locked")
        return self._dek

    def _rid(self, h: "Handle | str") -> str:
        """Record key in the file: HMAC of the handle under the DEK, so the file does not list item names."""
        return hmac.new(self._need_dek().expose(), b"nimbus-wallet/v1/record-id|" + str(h).encode(), hashlib.sha256).hexdigest()

    def _seal_index(self) -> dict:
        return _aead_encrypt(self._need_dek().expose(), json.dumps({"items": self._index}).encode(), _AAD_INDEX)

    def list_handles(self) -> list[Handle]:
        with self._lock:
            self._need_dek()
            return sorted((Handle.parse(h) for h in self._index), key=str)

    def _entry(self, handle: Handle) -> dict:
        self._need_dek()
        try:
            return self._index[str(Handle.parse(handle))]
        except KeyError:
            raise NotFound("no such item: " + str(handle)) from None

    def hint(self, handle: Handle) -> MaskedHint:
        with self._lock:
            h = Handle.parse(handle)
            return MaskedHint(h, self._entry(h)["hint"])

    def binding(self, handle: Handle) -> OriginBinding:
        with self._lock:
            return OriginBinding.from_dict(self._entry(Handle.parse(handle))["binding"])

    def set_binding(self, handle: Handle, binding: OriginBinding) -> None:
        with self._lock:
            h = Handle.parse(handle)
            self._entry(h)["binding"] = binding.to_dict()
            doc = self._read()
            doc["index"] = self._seal_index()
            self._write(doc)

    def put(self, handle: Handle, fields: Mapping[str, "str | bytes | SecretBuf"], binding: OriginBinding, *,
            label: str = "") -> None:
        h = Handle.parse(handle)
        bufs: list[SecretBuf] = []
        try:
            clean: dict[str, str] = {}
            for k, v in fields.items():
                if k not in _ALLOWED[h.kind]:
                    raise ValueError(f"field {k!r} is not valid for {h.kind.value} items")
                if k == "cvv" and not self._store_cvv():
                    raise CvvNotAllowed("storing CVV is off; enable the labelled option to store it (not recommended)")
                b = SecretBuf(v, f"{h.kind.value}.{k}")
                bufs.append(b)
                clean[k] = b.expose_str().strip()
            self._validate(h, clean)
            with self._lock:
                dek = self._need_dek()
                doc = self._read()
                doc["records"][self._rid(h)] = _aead_encrypt(dek.expose(), json.dumps(clean).encode(), b"rec|" + str(h).encode())
                label = _clean_label(label)
                self._index[str(h)] = {"label": label, "hint": _make_hint(h, clean, label), "binding": binding.to_dict(),
                                       "created": int(time.time())}
                doc["index"] = self._seal_index()
                self._write(doc)
        finally:
            for b in bufs:
                b.wipe()

    @staticmethod
    def _validate(h: Handle, f: dict) -> None:
        for r in _REQUIRED[h.kind]:
            if not f.get(r):
                raise ValueError(f"{h.kind.value} items need {r}")
        if h.kind is ItemKind.CARD:
            f["number"] = re.sub(r"[ -]", "", f["number"])
            if not luhn_ok(f["number"]):
                raise ValueError("card number fails the Luhn check")
            if "exp_month" in f or "exp_year" in f:
                mm, yy = f.pop("exp_month", ""), f.pop("exp_year", "")
                f["exp"] = f"{int(mm):02d}/{int(yy) % 100:02d}"
            if f.get("exp") and not re.fullmatch(r"(0[1-9]|1[0-2])/\d{2}", f["exp"]):
                raise ValueError("expiry must look like MM/YY")
            if f.get("cvv") and not re.fullmatch(r"\d{3,4}", f["cvv"]):
                raise ValueError("cvv must be 3 or 4 digits")
        elif h.kind is ItemKind.UPI and not _UPI.match(f["upi_id"]):
            raise ValueError("not a UPI id (name@bank)")
        elif h.kind is ItemKind.LOGIN and f.get("totp_secret"):
            totp_now(f["totp_secret"])  # raises if not valid base32

    def delete(self, handle: Handle) -> None:
        with self._lock:
            h = str(Handle.parse(handle))
            self._entry(Handle.parse(h))
            doc = self._read()
            doc["records"].pop(self._rid(h), None)
            self._index.pop(h, None)
            doc["index"] = self._seal_index()
            self._write(doc)

    def _field(self, h: Handle, role: FillRole) -> SecretBuf:
        """Decrypt one stored field. Caller holds the lock and has already decided the caller may have it."""
        try:
            rec = self._read()["records"][self._rid(h)]
        except KeyError:
            raise VaultCorrupt("index lists an item with no record") from None
        fields = json.loads(_aead_decrypt(self._need_dek().expose(), rec, b"rec|" + str(h).encode()))
        field = _ROLE_FIELD[role]
        if field not in fields:
            raise NotFound("cvv_not_stored" if role is FillRole.CC_CSC else f"{role.value} is not stored for {h}")
        value = totp_now(fields[field]) if role is FillRole.TOTP else fields[field]
        return SecretBuf(value, f"{h.kind.value}.{field}")

    def get_fill(self, handle: Handle, role: FillRole, origin: str) -> SecretBuf:
        with self._lock:
            h = Handle.parse(handle)
            entry = self._entry(h)                      # Locked / NotFound first
            role = FillRole(role)
            if role not in ROLES_BY_KIND[h.kind]:
                raise NotFound(f"{role.value} does not apply to {h}")
            check_origin(origin, role, OriginBinding.from_dict(entry["binding"]))  # raises OriginRefused; nothing decrypted yet
            return self._field(h, role)

    def reveal(self, handle: Handle, role: FillRole) -> SecretBuf:
        """A stored value for the owner to read on this computer (Settings > Wallet > Show). No origin check: nothing is
        filled into a page. The service asks for a fresh master password before it calls this."""
        with self._lock:
            h = Handle.parse(handle)
            self._entry(h)
            role = FillRole(role)
            if role not in ROLES_BY_KIND[h.kind]:
                raise NotFound(f"{role.value} does not apply to {h}")
            return self._field(h, role)

    def has_field(self, handle: Handle, role: FillRole) -> bool:
        """Is this field stored? Metadata only, nothing is returned."""
        with self._lock:
            h = Handle.parse(handle)
            self._entry(h)
            try:
                self._field(h, FillRole(role)).wipe()
            except NotFound:
                return False
            return True


from ..models import WalletError as WalletErrors  # noqa: E402  (status() swallows only wallet errors)
