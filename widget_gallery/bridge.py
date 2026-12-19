"""Glue between the bar's JSON messages (cmd: gallery, gallery_add, ...) and the Host.

`handle` returns [(event, data), ...] for the daemon to emit. Anything that deletes goes through a confirm round trip:
the first call answers with a `gallery_confirm` event, and only a repeat with "confirmed": true does the work."""
from __future__ import annotations

import threading

from .host import Host

_BUSY = threading.Lock()   # one request at a time: the bar polls every 3 s, a slow provider must not pile up threads


def snapshot(host: Host) -> tuple[str, dict]:
    return "gallery", {"catalog": host.catalog(), "models": host.models()}


def handle(host: Host, cmd: str, o: dict) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    uid, confirmed = str(o.get("uid", "")), bool(o.get("confirmed"))
    r: dict = {"ok": True}
    if cmd == "gallery_add":
        r = host.add(str(o.get("type", "")), o.get("params") if isinstance(o.get("params"), dict) else None)
    elif cmd == "gallery_set":
        r = host.set_params(uid, o.get("params") if isinstance(o.get("params"), dict) else {})
    elif cmd == "gallery_remove":
        r = host.remove(uid, confirmed)
        if r.get("needs_confirm"):
            return [("gallery_confirm", {"uid": uid, "cmd": "gallery_remove", "message": r["message"]})]
    elif cmd == "gallery_act":
        action = str(o.get("action", ""))
        args = o.get("args") if isinstance(o.get("args"), dict) else {}
        r = host.act(uid, action, args, confirmed)
        if r.get("needs_confirm"):
            return [("gallery_confirm", {"uid": uid, "cmd": "gallery_act", "action": action, "args": args, "message": r["message"]})]
    if not r.get("ok", True):
        out.append(("gallery_msg", {"text": r.get("error") or "That did not work"}))
    out.append(snapshot(host))
    return out


def run(host: Host, cmd: str, o: dict) -> list[tuple[str, dict]]:
    """The daemon's entry point: serialised, and a poll (`gallery`) that finds a request still running is dropped."""
    if cmd == "gallery":
        if not _BUSY.acquire(blocking=False):
            return []
        try:
            return [snapshot(host)]
        finally:
            _BUSY.release()
    with _BUSY:
        return handle(host, cmd, o)
