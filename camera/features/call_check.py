"""Call check: a pre-call framing and lighting coach. Runs once, then lets go of the camera.

Say "check my camera", "how do I look on camera", "am I ready for the call", "check my lighting" or "check my framing".
The camera is leased for 3 seconds at 5 fps, the middle (median) picture is measured (see camera/framing_metrics.py),
and you get at most three plain-language tips and a card with one row per measurement.

Saying "show me" afterwards (off by default) puts a self-view in the card for at most 15 seconds, with the camera
indicator on the whole time. "stop the preview" or "camera off" ends it early.

Privacy: nothing is written anywhere. The pictures live in memory until the answer is built. Faces are rectangles: there
is no recognition, and other people in frame are only ever counted ("someone else is in frame"). Local only: this
feature never sends a frame to a model, and cloud use is not offered for it.
"""
import base64
import threading
import time

import numpy as np

from .. import framing_metrics as fm
from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "call-check"
CHECK_S = 3.0          # how long the check holds the camera
FPS = 5                # frames per second for the check and the preview
PREVIEW_S = 15.0       # the self-view never runs longer than this
PREVIEW_EDGE = 320     # self-view width in pixels (it goes to the local shell only)
RECENT_S = 120.0       # a "show me" within this long of a check keeps that check's rows in the card

PREVIEW_RE = r"^\W*(?:(?:hey\s+)?nimbus\W+)?show\s+me(?:\s+(?:myself|my\s+camera|my\s+self[- ]?view|the\s+preview))?\W*$"
STOP_RE = r"^\W*(?:stop|hide|close)\s+(?:the\s+|my\s+)?(?:preview|self[- ]?view)\W*$"

# Replaced by tests: a monotonic clock and a sleep that can run a fake camera forward.
_clock = time.monotonic
_sleep = time.sleep
# Replaced by tests, or by a user's own detector: callable(bgr_image) -> [(x, y, w, h), ...] in pixels.
DETECTOR = None

_busy = threading.Lock()
_stop = threading.Event()
_last = {"card": None, "at": 0.0}     # the last card (text only, never pixels), so "show me" can sit beside its rows


def _haar_detector():
    """Faces as rectangles with OpenCV's bundled frontal-face cascade: no model download, runs on the CPU."""
    try:
        import cv2  # noqa: PLC0415
    except ImportError:
        raise CameraError("opencv is not installed: pip install opencv-python-headless") from None
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if cascade.empty():
        raise CameraError("the OpenCV face detector file is missing: reinstall opencv-python-headless")

    def detect(img):
        grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        found = cascade.detectMultiScale(grey, scaleFactor=1.1, minNeighbors=5, minSize=(max(30, img.shape[1] // 14),) * 2)
        return [tuple(int(v) for v in b) for b in found]
    return detect


def _detector():
    return DETECTOR or _haar_detector()


def _collect(lease, seconds: float) -> list:
    """Every new frame the lease delivers for `seconds`. The broker only keeps a few, so poll and keep each once."""
    frames, seen = [], set()
    end = _clock() + seconds
    while _clock() < end:
        f = lease.frame()
        if f is not None and f.seq not in seen:
            seen.add(f.seq)
            frames.append(np.asarray(f.data))
        _sleep(0.05)
    return frames


def _tips(codes) -> list:
    return [{"code": c, "text": fm.TIP_TEXT[c]} for c in codes]


def build_card(metrics: dict, codes: list) -> dict:
    ok = not codes
    return {"type": "camcheck", "icon": "videocam", "title": "Camera check",
            "headline": "You look good for the call" if ok else ("Let us fix a few things" if len(codes) > 1 else "One thing to fix"),
            "ok": ok, "tips": _tips(codes), "rows": fm.status_rows(metrics), "preview": "", "previewing": False}


def spoken(codes: list) -> str:
    if not codes:
        return "Your camera looks good. You are ready for the call."
    return " ".join(fm.TIP_TEXT[c] for c in codes)


def _remember(card: dict) -> None:
    _last["card"] = {k: v for k, v in card.items() if k not in ("preview", "previewing")}
    _last["at"] = _clock()


def check(ctx) -> Result:
    detect = _detector()   # a missing detector is reported before the camera is touched
    ctx.status("Checking your camera")
    with ctx.broker.lease(FEATURE_ID, "check framing and lighting", fps=FPS) as lease:
        frames = _collect(lease, CHECK_S)
    # The lease is closed: the broker lets go of the camera after its 1 s grace. Analyse from memory.
    if not frames:
        ctx.say("The camera has no picture yet. Try again in a moment.")
        return Result(ok=False, text="The camera has no picture yet.")
    shape = frames[0].shape
    img = fm.median_frame([f for f in frames if f.shape == shape])
    del frames
    metrics = fm.analyse(img, detect(img))
    codes = fm.tip_codes(metrics)
    del img
    card = build_card(metrics, codes)
    _remember(card)
    text = spoken(codes)
    ctx.card(card)
    ctx.say(text)
    return Result(ok=True, text=text, card=card, data={"codes": codes, "faces": metrics.get("faces", 0)})


def _data_uri(img) -> str:
    from ..vision import encode_jpeg  # noqa: PLC0415
    step = max(1, img.shape[1] // PREVIEW_EDGE)
    small = np.ascontiguousarray(img[::step, ::-step])   # mirrored, like a mirror: the way people expect a self-view
    return "data:image/jpeg;base64," + base64.b64encode(encode_jpeg(small)).decode("ascii")


def preview(ctx) -> Result:
    if _last["card"] is not None and _clock() - _last["at"] <= RECENT_S:
        base = dict(_last["card"])
    else:
        base = {"type": "camcheck", "icon": "videocam", "title": "Camera check", "headline": "Self-view",
                "ok": True, "tips": [], "rows": []}
    _stop.clear()
    last_sent, last_seq, shown = -1e9, None, 0
    try:
        with ctx.broker.lease(FEATURE_ID, "show your self-view", fps=FPS) as lease:
            end = _clock() + PREVIEW_S
            while _clock() < end and not _stop.is_set():
                f = lease.frame()   # raises CameraError the moment the camera is switched off
                now = _clock()
                if f is not None and f.seq != last_seq and now - last_sent >= 1.0 / FPS - 1e-6:
                    last_seq, last_sent = f.seq, now
                    ctx.card({**base, "preview": _data_uri(np.asarray(f.data)), "previewing": True})
                    shown += 1
                _sleep(0.04)
    finally:
        ctx.card({**base, "preview": "", "previewing": False})   # the tile always goes away, even when it was cut short
    return Result(ok=True, text="", data={"frames_shown": shown})


def run(ctx, text: str) -> Result:
    import re  # noqa: PLC0415
    if re.match(STOP_RE, text or "", re.I):
        _stop.set()
        ctx.say("Preview stopped.")
        return Result(ok=True, text="Preview stopped.")
    if not _busy.acquire(blocking=False):
        ctx.say("The camera check is already running.")
        return Result(ok=False, text="already running")
    try:
        return preview(ctx) if re.match(PREVIEW_RE, text or "", re.I) else check(ctx)
    finally:
        _busy.release()


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Call check", icon="videocam", default_fps=FPS,
    phrases=[r"\b(?:check|test)\s+(?:my\s+)?camera\b", r"\bhow\s+do\s+i\s+look\s+on\s+(?:camera|cam|video|the\s+call)\b",
             r"\bam\s+i\s+ready\s+for\s+(?:the|my|a|this)\s+(?:call|meeting|video\s+call)\b",
             r"\bcheck\s+(?:my\s+)?(?:lighting|light|framing)\b", PREVIEW_RE, STOP_RE],
    needs_vision=False, cloud_capable=False, run=run,
    description="Before a call: checks your framing and lighting once and gives up to three tips. Local only.")

register_feature(SPEC)
