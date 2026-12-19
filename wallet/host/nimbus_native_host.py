#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Native Messaging host: the only way a wallet secret reaches the browser extension.

Wire format (Chrome and Firefox): a 4-byte native-endian length, then UTF-8 JSON. The browser starts this process
and passes the caller on the command line (Chrome: "chrome-extension://<id>/", Firefox: manifest path then the
add-on id). The installer pins the allowed callers into the launcher as --chrome-origin / --firefox-id; a caller
that is not pinned gets no reply and exit code 2. The browser enforces the same list from the manifest first.

Requests from the extension (all keys required except id; unknown keys are refused):
  {"type": "fill", "nonce", "origin", "frame_url", "role", "tab", "frame", "top_origin"?, "id"?}
  {"type": "ping", "id"?}
Replies:
  {"ok": true, "value": "..."}                          fill
  {"ok": true, "pong": true, "protocol": 1}             ping
  {"ok": false, "error": "<code>", "reason"?: "<code>"} locked | not_approved | origin_refused | not_found |
                                                        unavailable | bad_request | nonce_replayed | error
Nothing here decides whether a fill is allowed. The wallet service owns the nonce, the origin check and the
audit entry. This process only (1) checks who is calling, (2) validates the shape, (3) refuses a nonce it has already
forwarded, (4) forwards to the service socket with the host-role token and (5) relays the answer.

No payload is ever logged: this module has no logging at all, stderr carries fixed strings only, core dumps are
disabled, and the reply buffer is zeroed after writing. HONEST LIMIT: Python strings are immutable, so the secret
may linger in freed memory until reuse; zeroing is best effort."""
from __future__ import annotations

import json
import os
import re
import struct
import sys
from typing import Any, BinaryIO, Callable, Optional

PROTOCOL = 1
HOST_NAME = "app.nimbus.wallet"
MAX_IN = 64 * 1024            # an honest request is a few hundred bytes
MAX_OUT = 900 * 1024          # browsers refuse host replies above 1 MiB
SEEN_CAP = 4096

_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_ROLES = frozenset({"username", "password", "totp", "cc-number", "cc-exp", "cc-name", "cc-csc", "address-line1",
                    "address-line2", "address-city", "address-state", "address-postal", "phone", "upi-id"})
_FILL_KEYS = frozenset({"type", "nonce", "origin", "frame_url", "role", "tab", "frame", "top_origin", "id"})
_PING_KEYS = frozenset({"type", "id"})
_CODES = frozenset({"locked", "not_approved", "origin_refused", "not_found", "unavailable", "bad_request", "auth",
                    "forbidden"})
_REASON_RE = re.compile(r"^[a-z0-9_.]{1,40}$")
EXIT_REFUSED_CALLER = 2
EOF = object()   # clean end of input; a JSON null message is a (bad) message, not EOF


class FrameError(Exception):
    """Framing problem. fatal=True means the stream is out of sync and the process must exit."""

    def __init__(self, code: str, fatal: bool = False) -> None:
        super().__init__(code)
        self.code, self.fatal = code, fatal


# ------------------------------------------------------------------------------------------------ framing

def _read_exact(stream: BinaryIO, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None if not buf else bytes(buf)
        buf += chunk
    return bytes(buf)


def read_message(stream: BinaryIO, max_len: int = MAX_IN) -> Any:
    """Next decoded message, or EOF on a clean end of input. Raises FrameError."""
    head = _read_exact(stream, 4)
    if head is None:
        return EOF
    if len(head) < 4:
        raise FrameError("short_header", fatal=True)
    (n,) = struct.unpack("=I", head)
    if n > max_len:
        raise FrameError("too_large", fatal=True)
    body = _read_exact(stream, n) if n else b""
    if body is None or len(body) < n:
        raise FrameError("short_body", fatal=True)
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FrameError("bad_json") from None


def encode_message(obj: Any) -> bytearray:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_OUT:
        raise FrameError("reply_too_large")
    out = bytearray(struct.pack("=I", len(raw)))
    out += raw
    return out


def wipe(buf: bytearray) -> None:
    for i in range(len(buf)):
        buf[i] = 0


def write_message(stream: BinaryIO, obj: Any) -> None:
    frame = encode_message(obj)
    try:
        stream.write(frame)
        stream.flush()
    finally:
        wipe(frame)


# ------------------------------------------------------------------------------------------------ caller pinning

def caller_allowed(positional: list, chrome_origins: list, firefox_ids: list) -> bool:
    """Chrome passes the extension origin as an argument; Firefox passes the manifest path then the add-on id.
    No pins means nobody is allowed."""
    pins = set(chrome_origins) | set(firefox_ids)
    if not pins:
        return False
    return any(a in pins for a in positional)


# ------------------------------------------------------------------------------------------------ request handling

def _err(rid: Any, code: str, reason: Optional[str] = None) -> dict:
    out: dict = {"ok": False, "error": code}
    if reason:
        out["reason"] = reason
    if rid is not None:
        out["id"] = rid
    return out


def _valid_id(v: Any) -> bool:
    return v is None or (isinstance(v, (str, int)) and not isinstance(v, bool) and len(str(v)) <= 64)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 2**31 - 1


class Host:
    """transport(method, **params) -> result dict. Raises an exception with .code (and .reason) on a service error,
    or OSError / BackendUnavailable when the service is unreachable."""

    def __init__(self, transport: Callable[..., Any]) -> None:
        self._call = transport
        self._seen: dict = {}       # nonce -> True, insertion ordered, capped

    def handle(self, msg: Any) -> dict:
        if not isinstance(msg, dict):
            return _err(None, "bad_request")
        rid = msg.get("id")
        if not _valid_id(rid):
            return _err(None, "bad_request")
        kind = msg.get("type")
        if kind == "ping":
            if set(msg) - _PING_KEYS:
                return _err(rid, "bad_request")
            out: dict = {"ok": True, "pong": True, "protocol": PROTOCOL}
            if rid is not None:
                out["id"] = rid
            return out
        if kind != "fill" or set(msg) - _FILL_KEYS:
            return _err(rid, "bad_request")
        nonce, origin, frame_url, role = msg.get("nonce"), msg.get("origin"), msg.get("frame_url"), msg.get("role")
        tab, frame = msg.get("tab"), msg.get("frame")
        top = msg.get("top_origin")
        if top is not None and not (isinstance(top, str) and 0 < len(top) <= 300):
            return _err(rid, "bad_request")
        if not (isinstance(nonce, str) and _NONCE_RE.match(nonce)):
            return _err(rid, "bad_request")
        if not (isinstance(origin, str) and 0 < len(origin) <= 300 and isinstance(frame_url, str) and 0 < len(frame_url) <= 2048):
            return _err(rid, "bad_request")
        if role not in _ROLES or not _is_int(tab) or not _is_int(frame):
            return _err(rid, "bad_request")
        if nonce in self._seen:
            return _err(rid, "nonce_replayed")
        self._seen[nonce] = True
        while len(self._seen) > SEEN_CAP:
            self._seen.pop(next(iter(self._seen)))
        try:
            res = self._call("release_fill", nonce=nonce, origin=origin, frame_url=frame_url, role=role, tab=tab, frame=frame,
                              **({"top_origin": top} if top else {}))
        except Exception as e:  # noqa: BLE001  never include str(e): it may carry service text
            code = getattr(e, "code", None)
            reason = getattr(e, "reason", None)
            if isinstance(e, OSError) or type(e).__name__ == "BackendUnavailable":
                code = "unavailable"
            if code not in _CODES:
                code = "error"
            if reason == "locked":      # the service reports a locked wallet as a refused fill
                code = "locked"
            return _err(rid, code, reason if isinstance(reason, str) and _REASON_RE.match(reason) else None)
        value = res.get("value") if isinstance(res, dict) else None
        if not isinstance(value, str):
            return _err(rid, "error")
        out = {"ok": True, "value": value}
        if rid is not None:
            out["id"] = rid
        res["value"] = None
        return out


# ------------------------------------------------------------------------------------------------ process plumbing

def default_transport() -> Callable[..., Any]:
    """Connects to the wallet service with the host-role token (a 0600 file written by the service)."""
    def call(method: str, **params: Any) -> Any:
        from wallet.config import runtime_dir
        from wallet.service import WalletClient
        try:
            with open(os.path.join(runtime_dir(), "host.token"), "r", encoding="ascii") as f:
                token = f.read().strip()
        except OSError:
            raise ConnectionError("no service token") from None
        return WalletClient(token).call(method, **params)
    return call


def _harden() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)   # PR_SET_DUMPABLE = 0
        except Exception:  # noqa: BLE001
            pass


def _binary_stdio() -> "tuple[BinaryIO, BinaryIO]":
    if sys.platform == "win32":
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    return sys.stdin.buffer, sys.stdout.buffer


def _crash(et: Any, ev: Any, tb: Any) -> None:
    sys.stderr.write("nimbus-native-host: internal error\n")


def parse_args(argv: list) -> "tuple[list, list, list]":
    chrome, ff, rest = [], [], []
    it = iter(argv)
    for a in it:
        if a == "--chrome-origin":
            chrome.append(next(it, ""))
        elif a == "--firefox-id":
            ff.append(next(it, ""))
        else:
            rest.append(a)
    return chrome, ff, rest


def serve(host: Host, stdin: BinaryIO, stdout: BinaryIO) -> int:
    while True:
        try:
            msg = read_message(stdin)
        except FrameError as e:
            write_message(stdout, _err(None, "bad_request", e.code if e.code in ("too_large", "bad_json") else None))
            if e.fatal:
                return 1
            continue
        if msg is EOF:
            return 0
        reply = host.handle(msg)
        try:
            write_message(stdout, reply)
        except FrameError:
            write_message(stdout, _err(reply.get("id"), "error"))
        finally:
            if "value" in reply:
                reply["value"] = None


def main(argv: Optional[list] = None, stdin: Optional[BinaryIO] = None, stdout: Optional[BinaryIO] = None,
         transport: Optional[Callable[..., Any]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    chrome, ff, rest = parse_args(argv)
    if not caller_allowed(rest, chrome, ff):
        return EXIT_REFUSED_CALLER
    _harden()
    sys.excepthook = _crash
    if stdin is None or stdout is None:
        stdin, stdout = _binary_stdio()
    return serve(Host(transport or default_transport()), stdin, stdout)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    raise SystemExit(main())
