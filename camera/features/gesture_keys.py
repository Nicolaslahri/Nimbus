"""Gestures: hold a hand sign for a second to answer Nimbus without touching anything.

Off until the user turns it on (Settings, Camera, or "turn on the camera for gestures") and then says "enable gestures".
This is the only camera loop that keeps running; it reads 10 frames a second and runs until the user turns it off
without a gesture, on "gestures off", on "camera off", and when the user revokes the feature.

Privacy: hand landmarks exist only for the length of one recognizer call. Nothing is stored, and nothing here logs
which gesture was made: the only record is a per-action count in memory that is cleared when the loop stops. Frames
never leave this computer (the recognizer is MediaPipe on the CPU); this feature has no cloud path.

All timing and rules live in camera/gesture_logic.py (pure, tested). This file wires them to the broker, to the
recognizer, and to the daemon (answer the pending prompt, stop speech, mute, next/previous track).
"""
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .. import consent, kill, paths
from ..errors import CameraError
from ..gesture_logic import ARMED_S, FPS, REFUSED_TEXT, GestureMachine, NAMES, Prompt, hand_shape, is_destructive, palm_faces_camera
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "gesture-keys"
MODEL_FILE = "gesture_recognizer.task"
MODEL_PAGE = "ai.google.dev/edge/mediapipe/solutions/vision/gesture_recognizer"
POLL_S = 0.05
STARTED_TEXT = "Gestures on."   # short on purpose: how they work is in HELP ("what gestures work") and Settings
ALREADY_ON_TEXT = "Gestures are already on."

HELP = ("Raise an open palm to the camera for a second and the Gestures pill shows for eight seconds. While it shows, "
        "hold a sign for under a second: thumbs up confirms a prompt (never one that deletes or spends money), "
        "thumbs down says no, open palm again stops speech, a fist mutes or unmutes, a pointing finger is next track, "
        "a peace sign is previous track. Say gestures off to stop.")


@dataclass
class Actions:
    """What a gesture does in the daemon. The daemon gives real ones (nimbusd.py); these defaults do nothing."""
    pending_prompt: Callable[[], "Prompt | None"] = lambda: None   # the prompt waiting for an answer, if any
    answer_prompt: Callable[[str, bool], bool] = lambda prompt_id, ok: False
    stop_speech: Callable[[], None] = lambda: None
    toggle_mute: Callable[[], str] = lambda: ""
    media: Callable[[str], str] = lambda action: ""                 # "next" | "previous"
    emit: Callable | None = None                                    # emit(event, data) to the UI


_actions = Actions()


def set_actions(actions: Actions) -> None:
    global _actions
    _actions = actions


def daemon_actions(daemon, emit, media_control, toggle_mute, stop_speech=None) -> Actions:
    """The real Actions for nimbusd. The daemon keeps `daemon.pending_confirm` ({"id", "summary", "destructive"}) while a
    permission prompt waits, and `daemon.task.answer(id, ok)` answers it. media_control(action) and toggle_mute() are
    the daemon's own media and volume functions."""
    def pending():
        pc = getattr(daemon, "pending_confirm", None)
        if not pc:
            return None
        return Prompt(str(pc["id"]), is_destructive(str(pc.get("summary", "")), bool(pc.get("destructive"))))

    def answer(prompt_id, ok):
        task, p = getattr(daemon, "task", None), pending()
        if task is None or p is None or p.id != prompt_id:
            return False
        task.answer(prompt_id, bool(ok))
        emit("confirm_done", {"id": prompt_id})
        return True

    return Actions(pending_prompt=pending, answer_prompt=answer,
                   stop_speech=stop_speech or (lambda: emit("stop_speech", {})), toggle_mute=toggle_mute,
                   media=media_control, emit=emit)


def _emit(ev: str, data: dict, actions: Actions | None = None) -> None:
    fn = (actions or _actions).emit
    if fn is None:
        from ..indicator import default_emit  # noqa: PLC0415
        fn = default_emit()
    if fn is not None:
        try:
            fn(ev, data)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- the recognizer (optional dependency)

class MediaPipeRecognizer:
    """MediaPipe Gesture Recognizer on the CPU. recognize(bgr_frame) -> (label, confidence, facing, hand); hand is (height, upright) or None. A 3-tuple (no hand) is accepted. The model file comes
    from camera.models (Settings, Camera, Download model)."""

    def __init__(self) -> None:
        try:
            import mediapipe as mp  # noqa: PLC0415
            from mediapipe.tasks import python as mpt  # noqa: PLC0415
            from mediapipe.tasks.python import vision as mpv  # noqa: PLC0415
        except ImportError:
            raise CameraError("Gestures need MediaPipe, which is not installed. To set it up: pip install mediapipe") from None
        model = os.path.join(paths.config_dir(), "models", MODEL_FILE)
        if not os.path.exists(model):
            raise CameraError(f"Gestures need the model file {MODEL_FILE} in {os.path.dirname(model)}. "
                              "Open Settings, Camera and press Download model (or run: python -m camera.models).")
        self._mp = mp
        opts = mpv.GestureRecognizerOptions(
            base_options=mpt.BaseOptions(model_asset_path=model, delegate=mpt.BaseOptions.Delegate.CPU),
            num_hands=1, running_mode=mpv.RunningMode.IMAGE)
        self._rec = mpv.GestureRecognizer.create_from_options(opts)

    def recognize(self, bgr):
        res = self._rec.recognize(self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=bgr[:, :, ::-1].copy()))
        if not res.gestures or not res.gestures[0]:
            return None, 0.0, None, None
        top = res.gestures[0][0]
        facing, hand = None, None
        if res.hand_landmarks and res.handedness and res.handedness[0]:
            pts = [(p.x, p.y, p.z) for p in res.hand_landmarks[0]]   # used on this line only, never kept
            facing = palm_faces_camera(pts, res.handedness[0][0].category_name)
            hand = hand_shape(pts)
        return top.category_name, float(top.score), facing, hand

    def close(self) -> None:
        try:
            self._rec.close()
        except Exception:  # noqa: BLE001
            pass


def default_recognizer():
    return MediaPipeRecognizer()


# ---------------------------------------------------------------- the loop

class GestureLoop:
    """One running session of gestures. step() does one poll and is what tests call; start() runs it on a thread."""

    def __init__(self, ctx, recognizer, *, clock=time.monotonic, actions: Actions | None = None,
                 on_stop: Callable | None = None) -> None:
        self.ctx, self.rec, self.clock = ctx, recognizer, clock
        self.actions = actions or _actions
        self.on_stop = on_stop
        self.lease = None
        self.machine = GestureMachine(clock())
        self.running = False
        self.reason = ""
        self._seq = -1
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.RLock()

    # -- lifecycle
    def open(self) -> "GestureLoop":
        """Take the lease (this opens the camera, indicator first) and listen for the kill switch and revokes."""
        self.lease = self.ctx.broker.lease(FEATURE_ID, "hand gestures for hands-free control", fps=FPS)
        self.running = True
        kill.add_listener(self._on_kill)
        consent.add_listener(self._on_consent)
        self.machine.reset(self.clock())
        self._emit({"state": "on"})
        return self

    def start(self) -> "GestureLoop":
        self.open()
        self._thread = threading.Thread(target=self._run, name="camera-gestures", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            while not self._stop.wait(POLL_S):
                if not self.step():
                    return
        except Exception as e:  # noqa: BLE001  (a loop that dies must not keep saying it runs, nor keep the camera)
            self.stop(f"Gestures stopped: {type(e).__name__} in the gesture loop.")

    def alive(self) -> bool:
        """Running, and its thread (when it has one) is still there."""
        t = self._thread
        return self.running and (t is None or t.is_alive())

    def _on_kill(self, tripped: bool) -> None:
        if tripped:
            self.stop("The camera is switched off, so gestures stopped.")

    def _on_consent(self, fid) -> None:
        if (fid is None or fid == FEATURE_ID) and not consent.is_granted(FEATURE_ID):
            self.stop("Gestures were turned off in Settings.")

    def stop(self, why: str = "", say: bool = True) -> None:
        with self._lock:
            if not self.running:
                return
            self.running = False
            self.reason = why
            self._stop.set()
            kill.remove_listener(self._on_kill)
            consent.remove_listener(self._on_consent)
            try:
                if self.lease is not None:
                    self.lease.close()
            finally:
                if hasattr(self.rec, "close"):
                    self.rec.close()
                self.machine.counts.clear()   # the only record of what happened, gone with the session
                self._emit({"state": "off"})
                if why and say:
                    self.ctx.say(why)
        if self.on_stop:
            self.on_stop(self)

    # -- one poll
    def step(self) -> bool:
        if not self.running:
            return False
        now = self.clock()
        try:
            frame = self.lease.frame()
        except CameraError:
            self.stop("The camera stopped, so gestures stopped.")
            return False
        events = []
        if frame is None or frame.seq == self._seq:
            events = self.machine.tick(now)
        else:
            self._seq = frame.seq
            try:
                out = self.rec.recognize(frame.data)
                label, conf, facing = out[:3]
                hand = out[3] if len(out) > 3 else None
            except Exception as e:  # noqa: BLE001
                self.stop(f"Gestures stopped: the recognizer failed ({type(e).__name__}).")
                return False
            events = self.machine.feed(label, conf, frame.ts, facing=facing, prompt=self._prompt(), hand=hand)
        for e in events:
            self._handle(e)
        return self.running

    def _prompt(self):
        try:
            return self.actions.pending_prompt()
        except Exception:  # noqa: BLE001
            return None

    def _emit(self, data: dict) -> None:
        _emit("gesture", data, self.actions)

    def _flash(self, caption: str, tone: str = "ok") -> None:
        self._emit({"state": "flash", "caption": caption, "tone": tone})

    def _handle(self, e) -> None:
        k = e.kind
        if k == "armed":
            self._emit({"state": "armed", "armed_ms": int(ARMED_S * 1000)})
        elif k == "disarmed":
            self._emit({"state": "disarmed"})
        elif k == "progress":
            self._emit({"state": "progress", "gesture": e.gesture, "label": NAMES.get(e.gesture, ""),
                        "progress": round(e.progress, 3), "arming": e.arming})
        elif k == "cancel":
            self._emit({"state": "cancel"})
        elif k == "refused":
            self._flash(e.caption, "danger")
        elif k == "skipped":
            self._flash(e.caption, "dim")
        elif k == "fire":
            self._flash(*self._perform(e))
        elif k == "idle_stop":
            self.stop("Gestures turned off after 15 minutes without use. Say enable gestures to turn them back on.")

    def _perform(self, e) -> tuple:
        """Do what a fired gesture means. (caption, tone). Never raises."""
        a, name = self.actions, NAMES.get(e.gesture, "Gesture")
        try:
            if e.action in ("confirm", "deny"):
                p = a.pending_prompt()
                # The prompt can change between the hold starting and ending. Re-check at the moment of answering.
                if e.action == "confirm" and (p is None or p.id != e.prompt_id or p.destructive):
                    return (REFUSED_TEXT, "danger") if (p is not None and p.destructive) else (f"{name}: nothing to answer", "dim")
                if p is None:
                    return f"{name}: nothing to answer", "dim"
                if not a.answer_prompt(p.id, e.action == "confirm"):
                    return f"{name}: that prompt is gone", "dim"
            elif e.action == "stop_speech":
                a.stop_speech()
            elif e.action == "toggle_mute":
                a.toggle_mute()
            elif e.action == "next_track":
                a.media("next")
            elif e.action == "prev_track":
                a.media("previous")
        except Exception:  # noqa: BLE001  (a missing player must not stop the loop)
            return f"{name}: could not do that", "danger"
        return e.caption, "ok"


# ---------------------------------------------------------------- the feature

_lock = threading.RLock()
_loop: GestureLoop | None = None
recognizer_factory: Callable = default_recognizer   # tests replace this
clock: Callable = time.monotonic


def is_running() -> bool:
    """True only while the loop really runs: a loop whose thread died (or that never got one) is not running."""
    return _loop is not None and _loop.alive()


def _forget(loop) -> None:
    global _loop
    with _lock:
        if _loop is loop:
            _loop = None


def start(ctx) -> str:
    """Start the loop if it is not running. Returns what to tell the user. The recognizer is built first, so a missing
    library or model file is reported without ever opening the camera."""
    global _loop
    with _lock:
        if is_running():
            return ALREADY_ON_TEXT
        try:
            rec = recognizer_factory()
        except CameraError as e:
            return str(e)
        try:
            _loop = GestureLoop(ctx, rec, clock=clock, on_stop=_forget).start()
        except CameraError as e:
            if hasattr(rec, "close"):
                rec.close()
            return {"no consent": "Gestures are not turned on in Settings, Camera.", "killed": "The camera is switched off."}.get(
                str(e), f"Gestures could not start: {e}.")
    return STARTED_TEXT


def stop(why: str = "") -> bool:
    with _lock:
        loop = _loop
    if loop is None or not loop.running:
        return False
    loop.stop(why, say=False)
    return True


def run(ctx, text: str) -> Result:
    t = (text or "").lower()
    if "what" in t or "which" in t:
        ctx.card({"type": "info", "icon": "waving_hand", "title": "Gestures", "text": HELP})
        ctx.say(HELP)
        return Result(ok=True, text=HELP)
    if "off" in t or "disable" in t or t.strip(" .!").startswith("stop"):
        msg = "Gestures are off." if stop() else "Gestures were not on."
        ctx.say(msg)
        return Result(ok=True, text=msg)
    msg = start(ctx)
    ctx.say(msg)
    return Result(ok=msg in (STARTED_TEXT, ALREADY_ON_TEXT), text=msg)


_LEAD = r"^\W*(?:(?:hey\s+)?nimbus\W+)?"
_G = r"(?:hand\s+)?gestures?"
SPEC = FeatureSpec(
    id=FEATURE_ID, title="Gestures", icon="waving_hand", default_fps=FPS, needs_vision=False, cloud_capable=False,
    phrases=[_LEAD + r"(?:enable|turn\s+on|start|activate)\s+(?:the\s+)?" + _G + r"\W*$",
             _LEAD + _G + r"\s+(?:off|on)\W*$",
             _LEAD + r"(?:disable|stop|turn\s+off)\s+(?:the\s+)?" + _G + r"\W*$",
             _LEAD + r"(?:what|which)\s+" + _G + r"\s+(?:work|can\s+i\s+use|do\s+you\s+(?:know|understand|support))\W*$"],
    open_phrases=[_LEAD + _G + r"\s+off\W*$", _LEAD + r"(?:disable|stop|turn\s+off)\s+(?:the\s+)?" + _G + r"\W*$",
                  _LEAD + r"(?:what|which)\s+" + _G + r"\s+(?:work|can\s+i\s+use|do\s+you\s+(?:know|understand|support))\W*$"],
    run=run,
    description="Hold a hand sign for a second to answer prompts, stop speech, mute, or skip tracks. Needs MediaPipe.")


def register() -> FeatureSpec:
    return register_feature(SPEC)


register()
