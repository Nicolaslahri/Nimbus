"""Look at this: show the webcam something and ask one question about it.

"look at this", "what is this", "what am I holding", "read this", "what does this say", "is this expired",
"what's wrong with this", "what's this error". One snapshot, never continuous:

  consent -> "Looking" -> lease at 2 fps for at most 1.5 s -> keep the sharpest of the buffered frames
  -> vision.ask (and vision.ocr first when the question is about reading) -> drop the frame -> card and reply.

Privacy: the frame lives only in memory and is dropped before the card is shown. Nothing is identified: the system
prompt tells the model to describe objects and text and never to name people. The frame stays on this computer unless
the user turned on cloud frames for this feature (then vision.ask turns the camera indicator amber and says so). There
is no "save this" follow-up on purpose.
"""
import datetime
import math
import re
import time

import numpy as np

from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "look-at-this"
FPS = 2.0                  # lease rate: one frame every half second
WINDOW_S = 1.5             # the camera is read for at most this long
FRAMES = 3                 # frames compared for sharpness (2 fps for 1.5 s gives 3)
FOOTER = "Camera used for {s} s, nothing saved"
SYSTEM = ("You look at one camera frame that the user is showing you, because they asked. "
          "Describe objects and text. Do not identify people. "
          "Never guess who someone is and do not comment on anyone's emotions. "
          "Answer briefly in plain sentences. If you cannot tell, say you are not sure instead of guessing.")
ASK_SUFFIX = "Answer briefly; say if you cannot tell."
MAX_OCR_CHARS = 600

# Phrases. They are anchored and closed on purpose, so "look at this week" or "read this email" (things on the
# screen, not on the camera) never reach the camera.
_LEAD = (r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:(?:please|pls)\s+)?"
         r"(?:(?:can|could|will|would)\s+you\s+(?:please\s+)?)?")
_SCREEN = (r"(?!\s+(?:week|weekend|month|year|morning|afternoon|evening|tonight|file|files|page|doc|docs|document|"
           r"email|emails|mail|message|tab|screen|code|folder|video|link|site|website|repo|thread|calendar|schedule|"
           r"list|article|pdf|function|class|song|track)\b)")
_THING = r"(?:\s+(?:thing|object|item|label|error|plant|bug|part|icon|symbol|sign|stuff|one|bit|message on the screen))?"
PHRASES = [
    _LEAD + r"look\s+(?:at|over)\s+(?:this|these)" + _SCREEN + r"(?:\s+(?:thing|label|part|one|item|please))?\W*$",
    _LEAD + r"what(?:'s|’s|s|\s+is)\s+this" + _SCREEN + _THING + r"(?:\s+please)?\W*$",
    _LEAD + r"what\s+am\s+i\s+(?:holding|showing(?:\s+you)?)(?:\s+up)?\W*$",
    _LEAD + r"what(?:'s|’s|\s+is)\s+in\s+my\s+hand\W*$",
    _LEAD + r"read\s+(?:this|that|the\s+(?:label|sign))" + _SCREEN +
    r"(?:\s+(?:label|sign|text|note|writing|box|packet|package|bottle|card|receipt|tag|ingredients|bit))?(?:\s+(?:for\s+me|please))?\W*$",
    _LEAD + r"what\s+(?:does|do)\s+(?:this|it|that|these)\s+say(?:\s+here)?\W*$",
    _LEAD + r"(?:is|has)\s+this\s+(?:(?:one|item|food|milk|medicine|product|packet|can|bottle|yoghurt|yogurt)\s+)?"
    r"(?:expired|gone\s+off|out\s+of\s+date|past\s+(?:its|the)\s+date)\W*$",
    _LEAD + r"what(?:'s|’s|\s+is)\s+wrong\s+with\s+(?:this|that)(?:\s+(?:thing|part|board|plant|item|one))?\W*$",
]
_ENDS = re.compile(r"[.!?]$")
_READ = re.compile(r"\b(?:read|reads|reading|say|says|label|labels|error|errors|written|text|writing)\b", re.I)
_DATEQ = re.compile(r"\b(?:expir\w*|out\s+of\s+date|gone\s+off|past\s+(?:its|the)\s+date)\b", re.I)
_LEADIN = re.compile(_LEAD, re.I)


def matches(text: str) -> bool:
    return any(re.search(p, text or "", re.I) for p in PHRASES)


# ---------------------------------------------------------------------------------------------- sharpness
def sharpness(img) -> float:
    """Variance of the Laplacian: high for a sharp picture, low for a blurred one. OpenCV when it is installed,
    plain numpy otherwise (the two agree up to border handling)."""
    try:
        import cv2  # noqa: PLC0415
        g = img if getattr(img, "ndim", 2) == 2 else cv2.cvtColor(np.asarray(img), cv2.COLOR_BGR2GRAY)
        return float(cv2.Laplacian(g, cv2.CV_64F).var())
    except ImportError:
        pass
    a = np.asarray(img, dtype=np.float64)
    if a.ndim == 3:
        a = a.mean(axis=2)
    if a.shape[0] < 3 or a.shape[1] < 3:
        return 0.0
    lap = (a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]) - 4.0 * a[1:-1, 1:-1]
    return float(lap.var())


def sharpest(frames):
    """The frame with the highest sharpness (the first one on a tie), or None for an empty list."""
    best, best_s = None, -1.0
    for f in frames:
        s = sharpness(getattr(f, "data", f))
        if s > best_s:
            best, best_s = f, s
    return best


# ---------------------------------------------------------------------------------------------- wording
def _question(text: str, today: datetime.date) -> str:
    q = _LEADIN.sub("", (text or "").strip(), count=1).strip() or (text or "").strip() or "What is this?"
    q = q[0].upper() + q[1:]
    if not _ENDS.search(q):
        q += "?" if re.match(r"(?:what|is|has|does|do)\b", q, re.I) else "."
    ctx = f" Today's date is {today.isoformat()}." if _DATEQ.search(q) else ""
    return f"{q}{ctx} {ASK_SUFFIX}"


def _sentence(answer: str) -> str:
    a = re.sub(r"\s+\n", "\n", (answer or "").strip())
    a = re.sub(r"[ \t]{2,}", " ", a)
    return (a[0].upper() + a[1:]) if a else ""


def _card(text: str, footer: str | None = None) -> dict:
    c = {"type": "info", "icon": "visibility", "tone": "violet", "title": "Look", "text": text}
    if footer:
        c["footer"] = footer
    return c


def _off(ctx) -> Result:
    ctx.card({"type": "info", "icon": "videocam_off", "title": "Camera off", "text": "The camera is off."})
    ctx.say("The camera is off.")
    return Result(ok=False, text="The camera is off.")


# ---------------------------------------------------------------------------------------------- the feature
def run(ctx, text: str, *, clock=time.monotonic, today=None) -> Result:
    from .. import consent, kill  # noqa: PLC0415  (kept local so a feature file stays easy to test with patches)
    if kill.is_tripped():
        return _off(ctx)
    if not consent.is_granted(FEATURE_ID):
        msg = "Look at this needs the camera. Turn it on in Settings, Camera."
        ctx.card({"type": "info", "icon": "videocam", "title": "Look at this", "text": msg})
        ctx.say(msg)
        return Result(ok=False, text=msg)
    today = today or datetime.date.today()
    prompt = _question(text, today)
    want_ocr = bool(_READ.search(text or ""))
    cloud = consent.cloud_allowed(FEATURE_ID)
    ctx.status("Looking")
    t0 = clock()
    lease = None
    frame = None
    try:
        lease = ctx.broker.lease(FEATURE_ID, "look at what you are showing", fps=FPS, ttl_s=WINDOW_S + 1.0, want="burst")
        frames = lease.frames(FRAMES, timeout_s=WINDOW_S)
        frame = sharpest(frames)
        frames = None
        if frame is None:
            msg = "I could not get a picture from the camera. Try again in a moment."
            ctx.card(_card(msg))
            ctx.say(msg)
            return Result(ok=False, text=msg)
        img = frame.data
        frame = None
        if not cloud:
            lease.close()   # local: the camera is done the moment the pixels are in hand
            lease = None
        ocr = ""
        if want_ocr:
            ocr = (ctx.vision.ocr(img, feature_id=FEATURE_ID) or "").strip()[:MAX_OCR_CHARS]
        answer = _sentence(ctx.vision.ask(img, prompt, SYSTEM, feature_id=FEATURE_ID))
        img = None
    except CameraError as e:
        if str(e) == "killed" or kill.is_tripped():
            return _off(ctx)
        if str(e) == "no consent":
            msg = "Look at this needs the camera. Turn it on in Settings, Camera."
            ctx.card({"type": "info", "icon": "videocam", "title": "Look at this", "text": msg})
            ctx.say(msg)
            return Result(ok=False, text=msg)
        raise
    finally:
        frame = None
        if lease is not None:
            lease.close()
    if kill.is_tripped():   # switched off while the model was thinking: say so, show nothing
        return _off(ctx)
    secs = max(1, math.ceil(clock() - t0 - 1e-6))
    answer = answer or "I am not sure what that is."
    body = f"{answer}\n\nText I could read: {ocr}" if ocr else answer
    ctx.card(_card(body, FOOTER.format(s=secs)))
    ctx.say(answer)
    return Result(ok=True, text=body, data={"ocr": bool(ocr), "cloud": cloud})


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Look at this", icon="visibility", default_fps=FPS, phrases=PHRASES, needs_vision=True,
    cloud_capable=True, run=run,
    description="Hold something up and ask about it. One snapshot, answered here, never saved.")

register_feature(SPEC)
