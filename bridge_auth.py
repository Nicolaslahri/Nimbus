# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Authentication for the browser bridge (ws://127.0.0.1:8777/hands). Standard library only.

Before this module the bridge trusted any local process that sent an extension-looking Origin header, and the
extension trusted anything listening on the port. Both are now authenticated:

  * pinned extension ID   only an extension whose ID is in the pin list (or that has just paired) may connect.
                          With no pin and no active pairing code every connection is refused. Mandatory.
  * pairing token         32 random bytes per install, stored 0600 next to the config. Handed to the extension once,
                          by a 6-digit code the user reads in the bar and types into the extension (5 minutes,
                          5 wrong tries, single use). The extension keeps it in chrome.storage.local.
  * challenge-response    the daemon sends a nonce, the extension answers with HMAC(token, ...), the daemon answers
                          with HMAC over both nonces, and the extension must verify that before it sends or does
                          anything. A rogue process that grabs the port when Nimbus is down cannot answer.
  * sealed frames         after the handshake every frame in both directions is {"n": seq, "m": msg, "mac": hmac}
                          with a per-direction counter, so injected, replayed or reordered frames are dropped.
  * frame cap             a frame over MAX_FRAME closes the connection.
  * port reservation      at startup a probe finds a process already holding the port, and on Windows the listener
                          is exclusive (SO_EXCLUSIVEADDRUSE), so another process cannot share the port.

HONEST LIMIT: the token file is readable by any process running as the same user, so same-user malware can read it
(threat T7). This stops other users, web pages, other browser extensions and processes that merely bind the port.

Wire protocol (all JSON text frames; the extension side lives in extension/background.js):
  S->C  {"auth":"challenge","v":1,"nonce":ND}
  C->S  {"auth":"hello","ext":ID,"nonce":NE,"proof":HMAC(token,"ext1|"+ND+"|"+NE+"|"+ID)}
   or   {"auth":"pair","ext":ID,"nonce":NE,"code":"123456"}
  S->C  {"auth":"ok","proof":HMAC(token,"daemon1|"+ND+"|"+NE+"|"+ID)}           (hello)
   or   {"auth":"paired","token":TOKEN,"proof":HMAC(token,"daemon1|...")}        (pair)
   or   {"auth":"denied","reason":"..."} and close
  then  {"n":N,"m":{...},"mac":HMAC(SK,DIR+"|"+N+"|"+canonical(m))}
        SK = HMAC(token,"session1|"+ND+"|"+NE+"|"+ID), DIR is "d2e" (daemon to extension) or "e2d"
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Optional

MAX_FRAME = 8 * 1024 * 1024        # bytes per websocket message (page states and screenshots stay well under)
PAIR_TTL_S = 300.0
PAIR_TRIES = 5
HANDSHAKE_TIMEOUT_S = 8.0
NONCE_BYTES = 16
_EXT_ID = re.compile(r"^(?:chrome|moz)-extension://([a-p]{32}|[0-9a-f-]{36})$")   # Chrome IDs are a-p; Firefox UUIDs


class AuthError(Exception):
    """Handshake or frame verification failed. The text is safe to show (no secrets in it)."""


class PortTaken(OSError):
    """Another process already holds the bridge port."""


# ----------------------------------------------------------------------------------------------- files

def _write_private(path: str, data: bytes) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def origin_ext_id(origin: Any) -> Optional[str]:
    """The extension ID in a chrome-extension:// or moz-extension:// Origin header, else None."""
    if not isinstance(origin, str):
        return None
    m = _EXT_ID.match(origin.strip())
    return m.group(1) if m else None


class Store:
    """Token and pinned IDs under one directory (the Nimbus config folder). Files are 0600."""

    def __init__(self, directory: str) -> None:
        self.dir = directory
        self.token_path = os.path.join(directory, "bridge-token")
        self.pins_path = os.path.join(directory, "bridge-pins.json")
        self._mu = threading.Lock()

    def token(self, create: bool = True) -> Optional[str]:
        with self._mu:
            try:
                t = open(self.token_path, encoding="ascii").read().strip()
                if re.fullmatch(r"[0-9a-f]{64}", t):
                    return t
            except OSError:
                pass
            if not create:
                return None
            t = secrets.token_hex(32)
            _write_private(self.token_path, t.encode("ascii"))
            return t

    def rotate(self) -> str:
        """A new token; every paired extension must pair again. Also what 'forget all' calls."""
        with self._mu:
            t = secrets.token_hex(32)
            _write_private(self.token_path, t.encode("ascii"))
            _write_private(self.pins_path, b'{"ids": []}')
            return t

    def pins(self) -> list[str]:
        try:
            ids = json.load(open(self.pins_path, encoding="utf-8")).get("ids", [])
        except (OSError, ValueError, AttributeError):
            return []
        return [i for i in ids if isinstance(i, str) and _EXT_ID.match("chrome-extension://" + i)]

    def pin(self, ext_id: str) -> None:
        with self._mu:
            ids = self.pins()
            if ext_id not in ids:
                ids.append(ext_id)
            _write_private(self.pins_path, json.dumps({"ids": ids[-8:]}).encode())


# ------------------------------------------------------------------------------------------ primitives

def _mac(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def canonical(msg: Any) -> str:
    return json.dumps(msg, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def ext_proof(token: str, nd: str, ne: str, ext: str) -> str:
    return _mac(token.encode(), f"ext1|{nd}|{ne}|{ext}")


def daemon_proof(token: str, nd: str, ne: str, ext: str) -> str:
    return _mac(token.encode(), f"daemon1|{nd}|{ne}|{ext}")


def session_key(token: str, nd: str, ne: str, ext: str) -> bytes:
    return hmac.new(token.encode(), f"session1|{nd}|{ne}|{ext}".encode(), hashlib.sha256).digest()


def verify_daemon_proof(token: str, nd: str, ne: str, ext: str, proof: Any) -> bool:
    """What the extension runs before it trusts the daemon (reference for the JS, and used by tests)."""
    return isinstance(proof, str) and hmac.compare_digest(daemon_proof(token, nd, ne, ext), proof)


class Channel:
    """Sealed frames for one authenticated connection. Not thread-safe per direction: callers hold a lock to send."""

    def __init__(self, key: bytes, send_dir: str, recv_dir: str) -> None:
        self.key, self.send_dir, self.recv_dir = key, send_dir, recv_dir
        self.tx = 0
        self.rx = 0

    def seal(self, msg: Any) -> dict:
        self.tx += 1
        return {"n": self.tx, "m": msg, "mac": _mac(self.key, f"{self.send_dir}|{self.tx}|{canonical(msg)}")}

    def open(self, frame: Any) -> Any:
        if not isinstance(frame, dict) or not isinstance(frame.get("n"), int) or isinstance(frame.get("n"), bool) \
                or not isinstance(frame.get("mac"), str) or "m" not in frame:
            raise AuthError("unsealed frame")
        n = frame["n"]
        if n != self.rx + 1:                       # strictly the next one: no replay, no reorder, no gap
            raise AuthError("bad sequence")
        want = _mac(self.key, f"{self.recv_dir}|{n}|{canonical(frame['m'])}")
        if not hmac.compare_digest(want, frame["mac"]):
            raise AuthError("bad mac")
        self.rx = n
        return frame["m"]


# --------------------------------------------------------------------------------------------- pairing

class Pairing:
    """One active pairing code at a time. start() returns the code to show in the bar."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._code: Optional[str] = None
        self._exp = 0.0
        self._tries = 0
        self._mu = threading.Lock()

    def start(self) -> str:
        with self._mu:
            self._code = f"{secrets.randbelow(1_000_000):06d}"
            self._exp = self._clock() + PAIR_TTL_S
            self._tries = 0
            return self._code

    @property
    def active(self) -> bool:
        with self._mu:
            return self._code is not None and self._clock() < self._exp and self._tries < PAIR_TRIES

    def cancel(self) -> None:
        with self._mu:
            self._code = None

    def check(self, code: Any) -> bool:
        """True once, for the right code in time. Wrong tries count; after PAIR_TRIES the code is dead."""
        with self._mu:
            if self._code is None or self._clock() >= self._exp:
                self._code = None
                return False
            self._tries += 1
            ok = isinstance(code, str) and hmac.compare_digest(code.encode(), self._code.encode())
            if ok or self._tries >= PAIR_TRIES:
                self._code = None
            return ok


# ------------------------------------------------------------------------------------------- handshake

class Authenticator:
    """The daemon side of the handshake. One per Bridge."""

    def __init__(self, store: Store, pairing: Optional[Pairing] = None,
                 extra_pins: Optional[list] = None) -> None:
        self.store = store
        self.pairing = pairing or Pairing()
        self.extra_pins = [p for p in (extra_pins or []) if isinstance(p, str)]   # from the shipped config
        self._failures: list[float] = []

    def allowed(self, ext_id: Optional[str]) -> bool:
        if ext_id is None:
            return False
        return ext_id in self.store.pins() or ext_id in self.extra_pins

    def may_try(self, origin: Any) -> tuple[bool, str]:
        """Checked on the HTTP upgrade, before any frame. Mandatory pinning: no pin and no pairing means no entry."""
        ext = origin_ext_id(origin)
        if ext is None:
            return False, "not an extension origin"
        if self.allowed(ext) or self.pairing.active:
            return True, ""
        return False, "extension not paired"

    def challenge(self) -> tuple[str, dict]:
        nd = secrets.token_hex(NONCE_BYTES)
        return nd, {"auth": "challenge", "v": 1, "nonce": nd}

    def respond(self, origin: Any, nd: str, reply: Any) -> tuple[dict, Channel, str]:
        """Verify the extension's reply. Returns (message to send, channel, ext id) or raises AuthError.
        The ID in the reply must equal the ID in the Origin header (the browser sets Origin; a page cannot forge it)."""
        if not isinstance(reply, dict):
            raise AuthError("bad hello")
        ext, ne = reply.get("ext"), reply.get("nonce")
        hdr = origin_ext_id(origin)
        if hdr is None or ext != hdr:
            raise AuthError("extension id mismatch")
        if not isinstance(ne, str) or not re.fullmatch(r"[0-9a-f]{16,64}", ne):
            raise AuthError("bad nonce")
        token = self.store.token()
        kind = reply.get("auth")
        if kind == "hello":
            if not self.allowed(ext):
                raise AuthError("extension not paired")
            if not hmac.compare_digest(ext_proof(token, nd, ne, ext), str(reply.get("proof", ""))):
                raise AuthError("bad proof")
            out = {"auth": "ok", "proof": daemon_proof(token, nd, ne, ext)}
        elif kind == "pair":
            if not self.pairing.check(reply.get("code")):
                raise AuthError("bad pairing code")
            self.store.pin(ext)
            out = {"auth": "paired", "token": token, "proof": daemon_proof(token, nd, ne, ext)}
        else:
            raise AuthError("bad hello")
        key = session_key(token, nd, ne, ext)
        return out, Channel(key, "d2e", "e2d"), ext


# ------------------------------------------------------------------------------------- port reservation

def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """True when something already accepts connections on host:port (a rogue squatter, or a second Nimbus)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def reserve_port(port: int, host: str = "127.0.0.1") -> socket.socket:
    """Bind and listen exclusively, or raise PortTaken. Never uses SO_REUSEADDR on Windows (it lets another process
    bind the same port); on POSIX it only allows reuse of a TIME_WAIT address, not of a live listener."""
    if port_in_use(port, host):
        raise PortTaken(f"port {port} is already in use by another process")
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform.startswith("win"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)   # type: ignore[attr-defined]
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        s.listen(4)
    except OSError as e:
        s.close()
        raise PortTaken(f"port {port}: {e}") from e
    return s


# -------------------------------------------------------------------------------------------- pay tokens
# The daemon mints one only after a local yes bound to the cart hash. The extension verifies it (with the session
# key of THIS connection, so it cannot be replayed on another one) before it will press a classified pay control.
#   "v1." + base64url(JSON payload) + "." + hex HMAC(SK, "pay1|" + base64url(payload))
#   payload {cart_hash, total_paise, origin, tab, frame, exp (unix seconds), jti}

def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def mint_pay_token(key: bytes, *, cart_hash: str, total_paise: int, origin: str, tab: int, frame: int = 0,
                   ttl_s: float = 60.0, now: Optional[float] = None) -> str:
    payload = {"cart_hash": str(cart_hash), "total_paise": int(total_paise), "origin": str(origin), "tab": int(tab),
               "frame": int(frame), "exp": int((time.time() if now is None else now) + ttl_s), "jti": secrets.token_hex(12)}
    body = b64u(canonical(payload).encode("utf-8"))
    return f"v1.{body}.{_mac(key, 'pay1|' + body)}"


def verify_pay_token(token: Any, key: Optional[bytes], *, tab: int, frame: int, origin: str, total_paise: Optional[int] = None,
                     seen: Optional[set] = None, now: Optional[float] = None) -> tuple[bool, str]:
    """Reference for the extension's check (the JS twin is NimbusWallet.pair.verifyPayToken). Burns the jti when ok."""
    if not key:
        return False, "no_session"
    if not isinstance(token, str):
        return False, "no_token"
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        return False, "bad_token"
    if not hmac.compare_digest(_mac(key, "pay1|" + parts[1]), parts[2]):
        return False, "bad_token_mac"
    try:
        p = json.loads(unb64u(parts[1]))
    except ValueError:
        return False, "bad_token"
    t = time.time() if now is None else now
    if not isinstance(p.get("exp"), (int, float)) or t >= p["exp"]:
        return False, "token_expired"
    if p.get("tab") != tab or p.get("frame") != frame:
        return False, "token_tab_frame_mismatch"
    if p.get("origin") != origin:
        return False, "token_origin_mismatch"
    if not isinstance(p.get("total_paise"), int) or p["total_paise"] < 0:
        return False, "bad_token"
    if total_paise is not None and p["total_paise"] != total_paise:
        return False, "token_total_mismatch"
    jti = p.get("jti")
    if not isinstance(jti, str) or not jti:
        return False, "bad_token"
    if seen is not None:
        if jti in seen:
            return False, "token_used"
        seen.add(jti)
    return True, ""
