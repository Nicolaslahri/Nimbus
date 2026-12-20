"""Quick actions: the one-tap grid on the phone and the long-press shortcuts on its home-screen icon.

Each action is a label, an icon, a colour and a prompt. Tapping it runs the prompt as a normal task from the phone
(the same queue as typing, so confirmations and the risk policy apply exactly as they do for typed words). The list
is the user's: edit it on the phone, it is saved on the PC next to the other phone settings. The defaults are the
same six as the desktop Quick actions tab.

Nothing here opens a socket. QuickActions.handle(method, path, device_id, body) returns (status, obj) for the
gateway, after the gateway has checked the request signature.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time

from .share import _Rate, _private_dir, clean_text, state_dir

MAX_ACTIONS = 12
MAX_LABEL = 24
MAX_PROMPT = 500
MANIFEST_SHORTCUTS = 4           # Android shows at most four long-press shortcuts
RUN_PER_MIN = 30

# Icon names the phone UI can draw (web/quick.js has the drawing for each). Colours are the six pastel accents the
# desktop Quick actions tiles already use, so no new hue enters the design.
ICONS = ["weather", "timer", "bell", "screenshot", "audio", "cpu", "notes", "language", "note", "eye", "download",
         "list", "info", "bolt", "mic", "link", "image", "folder", "play", "mail"]
HUES = ["#ffd293", "#89e5ff", "#c9b5ff", "#8fefcd", "#ffb4ca", "#a2bdff"]

DEFAULTS = [
    {"id": "weather", "label": "Weather", "icon": "weather", "hue": "#ffd293", "prompt": "What's the weather today?"},
    {"id": "timer", "label": "Focus timer", "icon": "timer", "hue": "#89e5ff", "prompt": "Set a 25 minute timer"},
    {"id": "reminder", "label": "Reminder", "icon": "bell", "hue": "#c9b5ff", "prompt": "Remind me in 30 minutes to stretch"},
    {"id": "screenshot", "label": "Screenshot", "icon": "screenshot", "hue": "#8fefcd", "prompt": "Take a screenshot"},
    {"id": "playing", "label": "Now playing", "icon": "audio", "hue": "#ffb4ca", "prompt": "What's playing?"},
    {"id": "system", "label": "System stats", "icon": "cpu", "hue": "#a2bdff", "prompt": "System stats"},
]

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


class QuickError(Exception):
    def __init__(self, msg: str, status: int = 400) -> None:
        super().__init__(msg)
        self.msg, self.status = msg, status


def validate(items) -> list[dict]:
    """A clean list from whatever the phone sent, or QuickError with a plain reason. Unknown keys are dropped; ids
    must be unique; icon and hue must come from the lists above (so the page can always draw them)."""
    if not isinstance(items, list):
        raise QuickError("I could not read that list.")
    if len(items) > MAX_ACTIONS:
        raise QuickError("Up to %d quick actions." % MAX_ACTIONS)
    out, seen = [], set()
    for n, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise QuickError("Action %d is not readable." % n)
        label = clean_text(raw.get("label"), MAX_LABEL).replace("\n", " ")
        prompt = clean_text(raw.get("prompt"), MAX_PROMPT)
        if not label:
            raise QuickError("Action %d needs a name." % n)
        if not prompt:
            raise QuickError("“%s” needs something to say." % label)
        if len(str(raw.get("prompt") or "").strip()) > MAX_PROMPT:
            raise QuickError("“%s” is too long (up to %d characters)." % (label, MAX_PROMPT))
        icon = raw.get("icon") if raw.get("icon") in ICONS else "bolt"
        hue = raw.get("hue") if raw.get("hue") in HUES else HUES[(n - 1) % len(HUES)]
        ident = raw.get("id")
        if not isinstance(ident, str) or not _ID.fullmatch(ident):
            ident = "q-" + secrets.token_hex(4)
        if ident in seen:
            raise QuickError("Two actions share an id.")
        seen.add(ident)
        out.append({"id": ident, "label": label, "icon": icon, "hue": hue, "prompt": prompt})
    return out


def manifest_shortcuts(actions: list[dict], limit: int = MANIFEST_SHORTCUTS) -> list[dict]:
    """The manifest `shortcuts` member: the first few actions, each opening `./#/quick?run=<id>`. The page runs it on load."""
    return [{"name": a["label"], "short_name": a["label"][:12], "description": a["prompt"][:80],
             "url": "./#/quick?run=" + a["id"]} for a in actions[:limit]]


def merge_manifest(base: dict, actions: list[dict]) -> dict:
    """The base manifest with share_target and the quick shortcuts added. Serve this from the gateway so edits to the
    list show up the next time Android reads the manifest."""
    from . import share  # noqa: PLC0415
    m = dict(base)
    m["share_target"] = share.manifest_share_target()
    m["shortcuts"] = manifest_shortcuts(actions)
    return m


class QuickActions:
    """submit(text, attachments, meta) -> task id: the same call ShareService uses."""

    def __init__(self, submit, folder: str | None = None, clock=time.time) -> None:
        self.submit = submit
        self.folder = folder or state_dir()
        self.path = os.path.join(self.folder, "quick_actions.json")
        self.clock = clock
        self.lock = threading.Lock()
        self.rate = _Rate(clock)

    # ---- storage
    def load(self) -> list[dict]:
        """The saved list, or the defaults when there is none or it is damaged (never an exception)."""
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return validate(d.get("actions"))
        except (OSError, ValueError, AttributeError, QuickError):
            return [dict(a) for a in DEFAULTS]

    def save(self, items) -> list[dict]:
        clean = validate(items)
        with self.lock:
            _private_dir(self.folder)
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "actions": clean}, f, indent=1)
            os.replace(tmp, self.path)
        return clean

    def reset(self) -> list[dict]:
        with self.lock:
            try:
                os.remove(self.path)
            except OSError:
                pass
        return self.load()

    def prompt_for(self, ident: str) -> str | None:
        for a in self.load():
            if a["id"] == ident:
                return a["prompt"]
        return None

    # ---- the gateway entry point
    def handle(self, method: str, path: str, device_id: str, body: bytes = b"") -> tuple[int, dict]:
        path = path.split("?", 1)[0].rstrip("/") or "/"
        try:
            if path == "/api/quick" and method == "GET":
                return 200, self._view(self.load())
            if path == "/api/quick" and method == "PUT":
                return 200, self._view(self.save(self._json(body).get("actions")))
            if path == "/api/quick/reset" and method == "POST":
                return 200, self._view(self.reset())
            m = re.fullmatch(r"/api/quick/([a-z0-9-]{1,32})/run", path)
            if m and method == "POST":
                return self._run(device_id, m.group(1))
            return 404, {"ok": False, "error": "Not found."}
        except QuickError as e:
            return e.status, {"ok": False, "error": e.msg}

    def handle_request(self, device_id: str, req) -> tuple[int, dict]:
        """handle() for the gateway's Request object."""
        return self.handle(req.method, req.path, device_id, req.body)

    @staticmethod
    def _view(actions: list[dict]) -> dict:
        return {"ok": True, "actions": actions, "icons": ICONS, "hues": HUES, "max": MAX_ACTIONS,
                "limits": {"label": MAX_LABEL, "prompt": MAX_PROMPT}}

    @staticmethod
    def _json(body: bytes) -> dict:
        try:
            d = json.loads(body.decode("utf-8") or "{}")
        except ValueError:
            raise QuickError("I could not read that.") from None
        if not isinstance(d, dict):
            raise QuickError("I could not read that.")
        return d

    def _run(self, device_id: str, ident: str) -> tuple[int, dict]:
        if not self.rate.allow(device_id, RUN_PER_MIN, 60):
            raise QuickError("Slow down a little, then try again.", 429)
        prompt = self.prompt_for(ident)
        if prompt is None:
            raise QuickError("That quick action is gone.", 404)
        try:
            tid = self.submit(prompt, [], {"source": "phone", "device": device_id, "quick": ident})
        except Exception as e:  # noqa: BLE001
            msg = getattr(e, "msg", None) or "Nimbus could not start that. Try again in a moment."
            raise QuickError(msg, getattr(e, "status", 503)) from None
        return 200, {"ok": True, "task_id": tid}
