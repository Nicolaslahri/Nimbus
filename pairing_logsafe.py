"""What the daemon may write to its debug log about phone pairing (ported from the phone-security audit).

The daemon logs every event it emits, and the log (~/.cache/nimbus.log) is readable by every program the user runs, the
assistant's own shell tools included. The pairing card carries the one-time secret twice: inside the pairing link
(`url`) and inside the QR picture (`qr`, the same link drawn as a grid). While the five-minute window is open that
secret is all a stranger on the tailnet needs, short of the approval tap, so it must never reach the log.

`line_for_log` takes the JSON line the daemon is about to log and returns the text to write: the same line with those
fields removed. The bar still gets the full event on stdout; only the log copy is cleaned.
"""
import json
import re

# events that carry a one-time pairing secret, and the fields to drop from the logged copy
_DROP = {
    "phone_pair_card": ("url", "qr", "link", "secret", "code"),
}
# the phone dispatch (dispatch.py) shows a short code and a link that carries it
_DISPATCH_PAIR = ("code", "link", "qr", "url")
_PAIR_TITLE = re.compile(r"pair your phone", re.I)
_CODE_IN_TEXT = re.compile(r"\benter\s+[A-Z0-9]{6,12}\b")
_FRAGMENT_SECRET = re.compile(r"(#(?:[^\s\"']*&)?(?:s|code)=)[A-Za-z0-9_\-]{6,}")


def _clean(ev: str, data):
    """A cleaned copy of `data`, or None when nothing needs to change."""
    if not isinstance(data, dict):
        return None
    drop = _DROP.get(ev)
    if drop:
        if not any(k in data for k in drop):
            return None
        return {k: v for k, v in data.items() if k not in drop}
    if ev == "dispatch" and isinstance(data.get("pair"), dict):
        out = dict(data)
        out["pair"] = {k: v for k, v in data["pair"].items() if k not in _DISPATCH_PAIR}
        return out
    if ev == "card" and _PAIR_TITLE.search(str(data.get("title", ""))):
        out = dict(data)
        out["text"] = _CODE_IN_TEXT.sub("enter [code not logged]", str(data.get("text", "")))
        return out
    return None


def line_for_log(ev: str, line: str) -> str:
    """The text to append to the log for this event (the line itself when it holds no pairing secret)."""
    if ev not in _DROP and ev not in ("dispatch", "card"):
        return line
    try:
        o = json.loads(line)
    except ValueError:
        return _FRAGMENT_SECRET.sub(r"\1[not logged]", line)
    cleaned = _clean(ev, o.get("data") if isinstance(o, dict) else None)
    if cleaned is None:
        return line
    o["data"] = cleaned
    out = json.dumps(o, ensure_ascii=False)
    return _FRAGMENT_SECRET.sub(r"\1[not logged]", out)
