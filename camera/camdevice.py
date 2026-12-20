"""Choosing the camera by name, for the voice commands "switch the camera to Kreo" and "list cameras".

Names come from pygrabber on Windows (DirectShow order, the same index the "dshow:N" id opens) and from V4L2 on Linux.
The spoken name is matched loosely: speech turns "Kreo" into "Kilo", so besides plain similarity the match also compares a
rough sound skeleton (l and r alike, vowels dropped). Choosing writes camera.json "device"; nothing here opens a camera.
"""
import difflib
import re
import sys

from . import config, devices

_FILLER = {"the", "my", "a", "camera", "cam", "webcam", "web", "usb", "please", "one"}
MATCH_MIN = 0.62
TIE_GAP = 0.08


def entries() -> list:
    """[(device id, name)] of the cameras that can be chosen, in the order the system lists them."""
    if sys.platform == "win32":
        names = devices.windows_camera_names()
        if names:
            return [(f"dshow:{i}", n) for i, n in enumerate(names)]
    return [(d.id, d.name) for d in devices.list_devices()]


def _words(s: str) -> list:
    return [w for w in re.findall(r"[a-z0-9]+", str(s).lower()) if w not in _FILLER]


def _skeleton(w: str) -> str:
    w = w.replace("l", "r")
    return re.sub(r"[aeiouy]", "", w) or w


def _word_score(q: str, w: str) -> float:
    if q == w:
        return 1.0
    best = difflib.SequenceMatcher(None, q, w).ratio()
    if len(q) >= 3 and (w.startswith(q) or q.startswith(w)) and min(len(q), len(w)) >= 3:
        best = max(best, 0.9)
    sq, sw = _skeleton(q), _skeleton(w)
    if len(sq) >= 2 and len(sw) >= 2:
        best = max(best, 0.9 * difflib.SequenceMatcher(None, sq, sw).ratio())
    return best


def score(query: str, name: str) -> float:
    q, n = _words(query), _words(name)
    if not q or not n:
        return 0.0
    # every spoken word should land on some word of the name; the weakest decides
    return min(max(_word_score(w, x) for x in n) for w in q)


def best_match(query: str, ents: list):
    """-> (matches, score): the entries within TIE_GAP of the best score (one = a clear pick), or ([], 0.0)."""
    scored = sorted(((score(query, n), i, n) for i, n in ents), reverse=True)
    if not scored or scored[0][0] < MATCH_MIN:
        return [], 0.0
    top = scored[0][0]
    close = {i for sc, i, n in scored if top - sc <= TIE_GAP}
    return [(i, n) for i, n in ents if i in close], top


def current_id():
    return config.load().get("device")


def list_text() -> str:
    ents = entries()
    if not ents:
        return "I cannot see any cameras on this computer."
    cur = current_id()
    names = [n + (" (in use)" if i == cur else "") for i, n in ents]
    head = f"I can see {len(ents)} camera{'s' if len(ents) != 1 else ''}: "
    return head + ", ".join(names) + "."


def switch_to(query: str, explicit: bool = True):
    """The sentence to say after "switch the camera to <query>", or None when the words are plainly not a camera name
    (more than three of them and nothing close: "use the camera to read this" is some other request)."""
    q = " ".join(str(query).split())
    ents = entries()
    hits, _ = best_match(q, ents)
    if not hits:
        if ents and (not explicit or len(q.split()) > 3):
            return None
        if not ents:
            return "I cannot see any cameras on this computer."
        return f"I could not find a camera called {q}. I can see: " + ", ".join(n for _, n in ents) + "."
    if len(hits) > 1:
        return "Which one: " + " or ".join(n for _, n in hits) + "?"
    dev_id, name = hits[0]
    config.set_option("device", dev_id)
    try:
        from . import router  # noqa: PLC0415
        from .broker import get_broker  # noqa: PLC0415
        (router._env["broker"] or get_broker()).set_device(dev_id)
    except Exception:  # noqa: BLE001  (the saved choice still applies the next time the camera starts)
        pass
    return f"Okay, the camera is now {name}."
