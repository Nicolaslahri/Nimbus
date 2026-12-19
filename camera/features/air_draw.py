"""Air draw: draw or point in the air with your index finger and see it as Nimbus overlay annotations on the screen.

Privacy: hand landmarks only. There is no preview window, no frame is kept past the one being read, nothing is saved
(strokes live in memory and fade 20 s after the last one unless you say "keep it"), the camera indicator is on for the
whole session, it exits itself after 5 minutes without drawing, and "camera off" stops it. Frames never leave this
computer: hand tracking is local (mediapipe, imported only when you start it) and no model is asked anything.

Gestures: pinch (thumb and index closed) = pen down, open = pen up, open palm held 1 s = clear, fist held 1 s = exit.
Phrases: "air draw", "draw in the air", "let me draw"; then "blue pen", "green pen", "red pen", "keep it",
"clear drawing", "stop drawing".

Output: the same 'draw' event nimbusd uses for annotations (see Annotation.qml). Each stroke is one draw payload with
shape "path" and a list of points, re-sent under the same id while it grows. Clearing is {"clear": True}. The live
pointer is the "airpointer" event (the CursorGuide ring) and the Island pill is a quiet "airdraw" card.
"""
import itertools
import json
import subprocess
import sys
import threading
import time

from .. import airdraw_map as M
from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "air-draw"
CAPTION = "Pinch to draw, palm to clear"
FADE_S = 20.0           # strokes disappear this long after the last one, unless "keep it" was said
IDLE_S = 300.0          # no drawing or gesture for 5 minutes: the session ends itself
FPS = 15
MAX_STROKES = 200       # stroke data kept in memory (the oldest are forgotten, not erased from the screen)
EMIT_GAP_S = 0.08       # a growing stroke is re-sent at most this often
POINTER_GAP_S = 0.1
HAND_LOST_S = 0.4       # the pointer ring goes away when no hand has been seen for this long

_ids = itertools.count(1)


def _default_emit(ev, data):
    from .. import router  # noqa: PLC0415
    router._out(ev, data)


# ---------------------------------------------------------------- hand tracking (optional dependency)
class MediaPipeTracker:
    """21 hand landmarks per frame, on the CPU. mediapipe and numpy are imported here, not at module import."""

    def __init__(self) -> None:
        try:
            import mediapipe as mp  # noqa: PLC0415
        except ImportError:
            raise CameraError("mediapipe is not installed") from None
        self._hands = mp.solutions.hands.Hands(static_image_mode=False, max_num_hands=1, model_complexity=0,
                                               min_detection_confidence=0.6, min_tracking_confidence=0.5)

    def track(self, bgr):
        import numpy as np  # noqa: PLC0415
        res = self._hands.process(np.ascontiguousarray(bgr[:, :, ::-1]))
        if not res.multi_hand_landmarks:
            return None
        return [(p.x, p.y, p.z) for p in res.multi_hand_landmarks[0].landmark]

    def close(self) -> None:
        self._hands.close()


tracker_factory = MediaPipeTracker   # tests replace this with a fake


def screen_size(ctx=None):
    """Logical size of the focused monitor in layout points: a 'screen' setting, else Hyprland, else 1920x1080."""
    try:
        v = ctx.settings("screen", None) if ctx else None
        if v and len(v) == 2:
            return float(v[0]), float(v[1])
    except Exception:  # noqa: BLE001
        pass
    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415
            u = ctypes.windll.user32
            w, h = float(u.GetSystemMetrics(0)), float(u.GetSystemMetrics(1))   # primary monitor, in the process's DPI units
            if w > 0 and h > 0:
                return w, h
        except Exception:  # noqa: BLE001
            pass
        return 1920.0, 1080.0
    try:
        out = subprocess.run(["hyprctl", "-j", "monitors"], capture_output=True, text=True, timeout=1.5, encoding="utf-8", errors="replace").stdout
        mons = json.loads(out)
        m = next((m for m in mons if m.get("focused")), mons[0])
        sc = float(m.get("scale") or 1) or 1.0
        return m["width"] / sc, m["height"] / sc
    except Exception:  # noqa: BLE001
        return 1920.0, 1080.0


# ---------------------------------------------------------------- what is on screen
class Overlay:
    """The strokes Air draw has put on screen. They fade FADE_S after the last stroke unless kept. Outlives a session so
    that "keep it" strokes can still be cleared by voice. `schedule(delay, fn)` arms a one-shot timer (None in tests)."""

    def __init__(self, emit, clock=time.monotonic, fade_s: float = FADE_S, schedule=None) -> None:
        self._emit, self._clock, self.fade_s, self._schedule = emit, clock, fade_s, schedule
        self.strokes = M.Strokes()
        self.kept = False
        self.on_screen = 0          # strokes currently drawn
        self.last = None            # when the last stroke point arrived
        self._lock = threading.Lock()
        self._timer = None

    def touch(self, now: float, new_stroke: bool = False) -> None:
        with self._lock:
            self.last = now
            if new_stroke:
                self.on_screen += 1
        self._arm()

    def _arm(self) -> None:
        if self._schedule is None or self.kept:
            return
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self._schedule(self.fade_s + 0.05, self.expire)

    def expire(self, now: float | None = None) -> bool:
        """Clear the screen if the last stroke is old enough and nothing is kept or being drawn. True if it cleared."""
        now = self._clock() if now is None else now
        with self._lock:
            due = (self.on_screen and not self.kept and self.strokes.cur is None and self.last is not None
                   and now - self.last >= self.fade_s)
        if due:
            self.clear()
        return bool(due)

    def keep(self) -> bool:
        with self._lock:
            had = self.on_screen > 0
            self.kept = had or self.kept
        if self._timer is not None:
            self._timer.cancel()
        return had

    def clear(self) -> None:
        with self._lock:
            had = self.on_screen > 0 or self.kept
            self.on_screen, self.kept, self.last = 0, False, None
            self.strokes.clear()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if had:
            self._emit("draw", {"clear": True})

    def live(self) -> bool:
        return self.kept and self.on_screen > 0


# ---------------------------------------------------------------- one drawing session
class AirDrawSession:
    def __init__(self, ctx, tracker, overlay, *, clock=time.monotonic, screen=(1920.0, 1080.0), box=None, emit=None,
                 idle_s: float = IDLE_S, hand_lost_s: float = HAND_LOST_S) -> None:
        self.ctx, self.tracker, self.overlay, self.clock = ctx, tracker, overlay, clock
        self.emit = emit or _default_emit
        self.w, self.h = float(screen[0]), float(screen[1])
        self.box = box or M.CalibBox()
        self.idle_s, self.hand_lost_s = idle_s, hand_lost_s
        self.color = M.DEFAULT_COLOR
        self.smooth, self.pinch = M.Smoother2D(), M.Pinch()
        self.hold_palm, self.hold_fist = M.Hold(), M.Hold()
        self.lease = None
        self.reason = None
        self.stopped = threading.Event()
        self._sid = None
        self._stroke_color = self.color
        self._last_seq = None
        self._last_emit = self._last_pointer = -1e9
        self._last_hand = None
        self._pointer_on = False
        self.last_activity = clock()

    # -- lifecycle
    def begin(self) -> None:
        """Take the lease (the camera indicator goes out first, inside the broker) and show the pill."""
        self.lease = self.ctx.broker.lease(FEATURE_ID, "track your index finger to draw on screen (landmarks only)", fps=FPS)
        self.last_activity = self.clock()
        self.emit("card", {"type": "airdraw", "id": "airdraw", "state": "on", "label": "Air draw", "caption": CAPTION, "quiet": True})
        self.ctx.status(CAPTION)

    def end(self, reason: str = "stopped") -> None:
        """Give the camera back and take the pill and the pointer away. Strokes stay (they fade, or were kept)."""
        if self.reason is None:
            self.reason = reason
        self.stopped.set()
        self._finish_stroke(self.clock())
        if self.lease is not None:
            self.lease.close()
            self.lease = None
        try:
            self.tracker.close()
        except Exception:  # noqa: BLE001
            pass
        self._pointer(None)
        self.emit("card", {"type": "airdraw", "id": "airdraw", "state": "removed"})

    def stop(self, reason: str = "stopped") -> None:
        self.reason = self.reason or reason
        self.stopped.set()

    def run(self) -> str:
        """Blocking loop for the router thread. Returns why it ended."""
        try:
            self.begin()
            while not self.stopped.is_set():
                if not self.step():
                    self.stopped.wait(0.03)
        except CameraError as e:
            self.reason = self.reason or ("killed" if str(e) == "killed" else f"camera: {e}")
        finally:
            self.end()
        return self.reason

    # -- one tick
    def step(self) -> bool:
        """Read the newest frame (if there is a new one) and handle it. True if a frame was processed."""
        now = self.clock()
        did = False
        img = self.lease.frame(timeout_s=0.0) if self.lease else None
        if img is not None and img.seq != self._last_seq:
            self._last_seq = img.seq
            self.process(self.tracker.track(img.data), now)
            did = True
        self.tick(now)
        return did

    def tick(self, now: float) -> None:
        if self._last_hand is not None and now - self._last_hand > self.hand_lost_s:
            self._hand_lost(now)
        self.overlay.expire(now)
        if now - self.last_activity >= self.idle_s:
            self.stop("idle")

    # -- landmarks in, draw events out
    def process(self, lm, now: float) -> None:
        if lm is None:
            return                      # the hand is judged lost by tick() after hand_lost_s
        self._last_hand = now
        tip = lm[M.INDEX_TIP]
        u, v = M.to_box(tip[0], tip[1], self.box)
        x, y = M.to_screen(*self.smooth(u, v, now), self.w, self.h)
        fist, palm = M.is_fist(lm), M.is_open_palm(lm)
        if self.hold_fist.update(fist, now):
            self.stop("fist")
            return
        if self.hold_palm.update(palm, now):
            self._finish_stroke(now)
            self.overlay.clear()
            self.last_activity = now
        if fist or palm:
            self.pinch.reset()
            pen = False
        else:
            pen = self.pinch.update(M.pinch_ratio(lm))
        self._pointer((x, y), pen, now)
        st = self.overlay.strokes
        if pen:
            self.last_activity = now
        ev = st.update(pen, (x, y))
        if ev == "start":
            self._sid = f"air{next(_ids)}"
            self._stroke_color = self.color
            self.overlay.touch(now, new_stroke=True)
            self._emit_stroke(now, force=True)
        elif ev == "point":
            self.overlay.touch(now)
            self._emit_stroke(now)
        elif ev == "end":
            self._after_end(now)

    def _hand_lost(self, now: float) -> None:
        self._last_hand = None
        self.smooth.reset()
        self.pinch.reset()
        self.hold_palm.update(False, now)
        self.hold_fist.update(False, now)
        self._finish_stroke(now)
        self._pointer(None)

    def _finish_stroke(self, now: float) -> None:
        if self.overlay.strokes.end() == "end":
            self._after_end(now)

    def _after_end(self, now: float) -> None:
        self._emit_stroke(now, force=True, last=True)
        self.overlay.touch(now)
        if len(self.overlay.strokes.done) > MAX_STROKES:
            del self.overlay.strokes.done[: -MAX_STROKES]

    def _emit_stroke(self, now: float, force: bool = False, last: bool = False) -> None:
        if not force and now - self._last_emit < EMIT_GAP_S:
            return
        pts = self.overlay.strokes.done[-1] if last else self.overlay.strokes.cur
        if not pts:
            return
        self._last_emit = now
        self.emit("draw", M.stroke_payload(self._sid, pts, self._stroke_color))

    def _pointer(self, xy, down: bool = False, now: float = 0.0) -> None:
        if xy is None:
            if self._pointer_on:
                self._pointer_on = False
                self.emit("airpointer", {"on": False})
            return
        if now - self._last_pointer < POINTER_GAP_S:
            return
        self._last_pointer, self._pointer_on = now, True
        self.emit("airpointer", {"on": True, "x": round(xy[0], 1), "y": round(xy[1], 1), "down": bool(down)})

    # -- voice commands while it runs
    def command(self, kind: str, arg=None) -> str:
        now = self.clock()
        self.last_activity = now
        if kind == "pen":
            self.color = arg
            return "Pen changed."
        if kind == "clear":
            self._finish_stroke(now)
            self.overlay.clear()
            return "Cleared."
        if kind == "keep":
            return "Keeping the drawing." if self.overlay.keep() else "There is nothing drawn yet."
        if kind == "stop":
            self.stop("stopped")
            return "Air draw is off."
        return ""


# ---------------------------------------------------------------- the feature
class _Manager:
    def __init__(self) -> None:
        self.session = None
        self.overlay = None
        self.lock = threading.Lock()

    def live(self) -> bool:
        s, o = self.session, self.overlay
        return bool((s is not None and not s.stopped.is_set()) or (o is not None and o.live()))

    def _overlay(self) -> Overlay:
        if self.overlay is None:
            self.overlay = Overlay(_default_emit, schedule=lambda d, fn: _timer(d, fn))
        return self.overlay


def _timer(delay, fn):
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t


_manager = _Manager()


def _box_from(ctx):
    try:
        return M.CalibBox.from_setting(ctx.settings("box", None)) if ctx.settings("box", None) else M.CalibBox()
    except Exception:  # noqa: BLE001
        return M.CalibBox()


def run(ctx, text: str, manager: _Manager | None = None) -> Result:
    mgr = manager or _manager
    kind, arg = M.classify(text)
    if kind != "start":
        with mgr.lock:
            sess, ov = mgr.session, mgr.overlay
        if sess is not None and not sess.stopped.is_set():
            msg = sess.command(kind, arg)
        elif ov is not None and kind == "clear":
            ov.clear()
            msg = "Cleared."
        elif kind == "stop":
            msg = "Air draw is not on."
        else:
            msg = "Air draw is not on. Say air draw to start."
        if msg:
            ctx.say(msg)
        return Result(ok=True, text=msg)
    with mgr.lock:
        if mgr.session is not None and not mgr.session.stopped.is_set():
            ctx.say("Air draw is already on.")
            return Result(ok=True, text="already on")
        try:
            tracker = tracker_factory()
        except CameraError:
            msg = "Air draw needs the mediapipe package for hand tracking. Install it with: pip install mediapipe"
            ctx.say(msg)
            ctx.card({"type": "info", "icon": "draw", "title": "Air draw", "text": msg})
            return Result(ok=False, text=msg)
        sess = AirDrawSession(ctx, tracker, mgr._overlay(), screen=screen_size(ctx), box=_box_from(ctx))
        mgr.session = sess
    ctx.say("Air draw is on. " + CAPTION + ".")
    reason = sess.run()
    with mgr.lock:
        if mgr.session is sess:
            mgr.session = None
    ctx.say({"fist": "Air draw is off.", "idle": "Air draw turned itself off after 5 minutes without drawing.",
             "killed": "The camera is off."}.get(reason, "Air draw is off."))
    return Result(ok=reason in ("stopped", "fist", "idle"), text=reason)


SPEC = register_feature(FeatureSpec(
    id=FEATURE_ID, title="Air draw", icon="draw", default_fps=FPS, phrases=[M.START_RE.pattern], needs_vision=False,
    cloud_capable=False, run=run,
    description="Draw in the air with your index finger. Pinch to draw, open palm to clear, fist to stop. Hand landmarks only, "
                "nothing is recorded.",
    live_phrases=[M.STOP_RE.pattern, M.CLEAR_RE.pattern, M.PEN_RE.pattern, M.KEEP_RE.pattern], is_live=_manager.live))
