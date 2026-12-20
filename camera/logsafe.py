"""What the daemon may write to its debug log about camera activity.

The daemon logs every event it emits. For the camera layer that would turn the log into a diary: when the camera was on
(every indicator heartbeat), when the user stepped away, which way a finger moved, and pictures (a self-view or a
scanned page travels inside a card as a data URI). This decides what is kept: nothing of the first kinds, and the
picture bytes replaced by a short marker. Everything else is logged as before.
"""
import json
import re

# events that describe the user's presence or movement, or repeat the camera state every second
NO_LOG = frozenset({"camera", "gesture", "presence", "airpointer"})
_IMG = re.compile(r"data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=_-]{64,}", re.I)


def line_for_log(ev: str, line: str):
    """The text to append to the log for this event, or None to write nothing."""
    if ev == "gesture":   # its state and caption only ("armed", "Thumbs up: confirmed"): no picture, no landmarks, nothing else
        try:
            import json  # noqa: PLC0415
            o = json.loads(line)
            d = o.get("data") or {}
            keep = {k: d[k] for k in ("state", "caption", "tone") if k in d}
            return json.dumps({"ev": "gesture", "data": keep}) if keep else None
        except Exception:  # noqa: BLE001
            return None
    if ev in NO_LOG:
        return None
    if ev == "draw" and '"path"' in line:    # a finger-drawn stroke is a trace of hand movement
        return None
    return _IMG.sub("data:image/[not logged]", line)


def drops(ev: str, data) -> bool:
    """True when this event is never logged (for tests and docs)."""
    return line_for_log(ev, json.dumps({"ev": ev, "data": data})) is None
