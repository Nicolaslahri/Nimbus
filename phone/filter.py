"""Turns the daemon's events into the frames a phone may see, and strips anything sensitive on the way.

Whitelist, not blacklist: an event the phone protocol does not know is dropped (keys, setup, models, debug, snapshots,
raw heard text, drawing data, job internals...). Fields of known events are copied one by one, never passed through,
and every string is scrubbed (home folder, API keys, bearer tokens, secrets in URLs) and length-capped."""
from __future__ import annotations

import os
import re

HOME = os.path.expanduser("~")
MAX_STR = 2000

_SECRET_PATTERNS = [
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}"), "[hidden]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "[hidden]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "[hidden]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "[hidden]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[hidden]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{12,}"), "[hidden]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|passw(?:or)?d|passwd)(\s*[=:]\s*)[^\s,;&\"']+"),
     r"\1\2[hidden]"),
    (re.compile(r"(?i)([?&](?:token|key|api_key|apikey|secret|password|sig|signature|auth|access_token)=)[^&\s]+"),
     r"\1[hidden]"),
    (re.compile(r"\b[A-Fa-f0-9]{40,}\b"), "[hidden]"),
    (re.compile(r"\b[A-Za-z0-9+/_\-]{48,}={0,2}(?![A-Za-z0-9])"), "[hidden]"),
]

# Dict keys never copied even if a future event nests them.
DENY_KEYS = frozenset({
    "key", "keys", "api_key", "apikey", "token", "secret", "password", "passwd", "authorization", "cookie",
    "image", "img", "screenshot", "b64", "base64", "png", "jpg", "jpeg", "trace", "traceback", "stdout", "stderr",
    "env", "path", "paths", "file", "files", "cmd", "command", "argv", "rect", "points", "pointer",
})

EXTREME = re.compile(
    r"\b(?:permanently|rm\s+-rf|delete\s+all|wipe|format(?:ting)?\s+(?:the\s+)?(?:drive|disk|usb)|factory\s+reset|"
    r"empty\s+(?:the\s+)?(?:trash|recycle)|purchase|buy|pay(?:ment)?|transfer\s+(?:money|funds)|send\s+money|"
    r"wire|uninstall|shut\s*down|power\s*off|reboot|restart\s+the\s+(?:pc|computer))\b", re.I)


def scrub(s, limit: int = MAX_STR) -> str:
    """A string with secrets and the home folder removed, capped to `limit` characters."""
    s = str(s)
    if HOME and HOME not in ("/", "~"):
        s = s.replace(HOME, "~")
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    return s[:limit]


def scrub_data(v, depth: int = 0):
    """Recursively scrub a JSON-like value: strings scrubbed, denied keys dropped, depth and size limited."""
    if depth > 4:
        return None
    if isinstance(v, str):
        return scrub(v)
    if isinstance(v, bool) or v is None or isinstance(v, (int, float)):
        return v
    if isinstance(v, (list, tuple)):
        return [scrub_data(x, depth + 1) for x in list(v)[:50]]
    if isinstance(v, dict):
        return {str(k)[:60]: scrub_data(x, depth + 1) for k, x in list(v.items())[:50]
                if str(k).lower() not in DENY_KEYS}
    return None


def _num(x, default=None):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else default


def is_extreme(summary: str, flagged=False) -> bool:
    return bool(flagged) or bool(EXTREME.search(str(summary)))


CARD_FIELDS = ("type", "id", "icon", "title", "text", "label", "kind", "ends", "at", "total", "quiet", "progress")
REVIEW_FIELDS = ("id", "category", "label", "short", "now_label", "seconds", "t0_ms", "kind", "can_mouse_cancel",
                 "instant_hint")


def to_frames(ev: str, data, now_ms: int) -> list[dict]:
    """The phone frames for one daemon event ([] when the phone must not see it). Frames carry `t` and no seq."""
    if ev == "status":
        text = scrub(data, 200)
        low = text.lower()
        phase = "thinking" if low.startswith(("think", "asking")) else "acting"
        return [{"t": "state", "phase": phase, "text": text}]
    if ev == "step" and isinstance(data, dict):
        return [{"t": "step", "id": scrub(data.get("id", ""), 40), "title": scrub(data.get("label", ""), 200),
                 "status": "running", "icon": scrub(data.get("icon", "bolt"), 40)}]
    if ev == "result" and isinstance(data, dict):
        ok = data.get("ok") is True
        f = {"t": "step", "id": scrub(data.get("id", ""), 40), "status": "done" if ok else "failed"}
        if not ok and data.get("error"):
            f["error"] = scrub(data["error"], 300)
        return [f]
    if ev == "say":
        text = scrub(data if isinstance(data, str) else (data or {}).get("text", "") if isinstance(data, dict) else "")
        return [{"t": "say", "text": text}] if text.strip() else []
    if ev == "exit" and isinstance(data, dict):
        err = str(data.get("error") or "")
        if err == "already busy":
            return []  # a second request while one runs: the phone gets its own refusal, not a failed task
        ok = data.get("ok") is True
        r = {"t": "result", "ok": ok, "ms": _num(data.get("ms"), 0)}
        if err:
            r["error"] = scrub(err, 300)
        return [r, {"t": "state", "phase": "done" if ok else "error", "text": ""}]
    if ev == "confirm" and isinstance(data, dict):
        summary = scrub(data.get("summary", ""), 600)
        return [{"t": "confirm", "id": scrub(data.get("id", ""), 60), "summary": summary,
                 "countdown_s": _num(data.get("countdown_s"), 60), "t0_ms": now_ms,
                 "extreme": is_extreme(summary, data.get("extreme"))}]
    if ev == "confirm_done" and isinstance(data, dict):
        return [{"t": "confirm_done", "id": scrub(data.get("id", ""), 60), "by": scrub(data.get("by", ""), 80)}]
    if ev == "review" and isinstance(data, dict):
        f = {k: scrub_data(data[k]) for k in REVIEW_FIELDS if k in data}
        f.setdefault("t0_ms", now_ms)
        f["t"] = "review"
        return [f]
    if ev == "review_end" and isinstance(data, dict):
        return [{"t": "review_end", "id": scrub(data.get("id", ""), 60), "outcome": scrub(data.get("outcome", ""), 40),
                 "source": scrub(data.get("source", ""), 40)}]
    if ev == "card" and isinstance(data, dict):
        f = {k: scrub_data(data[k]) for k in CARD_FIELDS if k in data}
        f["t"] = "card"
        return [f]
    return []


def notify_for(frame: dict, task_ms: int = 0, min_task_ms: int = 20000) -> dict | None:
    """A minimal push payload for a frame, or None. The payload never carries content: details are fetched over the
    authenticated socket after the phone opens it."""
    t = frame.get("t")
    if t == "confirm":
        return {"t": "notify", "kind": "needs_you", "title": "Nimbus needs you", "ref": frame.get("id", "")}
    if t == "review":
        return {"t": "notify", "kind": "needs_you", "title": "Nimbus is about to send", "ref": frame.get("id", "")}
    if t == "result":
        if not frame.get("ok"):
            return {"t": "notify", "kind": "failed", "title": "Task failed", "ref": ""}
        if task_ms >= min_task_ms:
            return {"t": "notify", "kind": "done", "title": "Task finished", "ref": ""}
    return None
