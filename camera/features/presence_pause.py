"""Presence-aware pause and lock: pause media when you step away, resume when you come back, optionally lock the screen.

What it does, in plain terms
- Once a second it looks at one camera frame and counts faces. It counts; it never recognises anyone and never
  compares a face with anything. The frame is dropped as soon as it has been counted.
- 3 empty samples in a row mean "away", 2 samples with a face mean "back" (so one missed detection changes nothing).
- Away for 20 s (10 to 120, setting "away_s"): pause the media and mute speech, once.
- Away for 120 s and the user said "lock when I leave": lock the screen, once. Nimbus never unlocks anything.
- Back and staying for 3 s: resume only what Nimbus itself paused. Something you had already paused stays paused.
- It does not run while a call app is open (it would pause your call), and it stops by itself at midnight, when the
  camera switch is thrown, or when the user takes the permission back.

Privacy: no image is stored, no presence history is written anywhere (state lives in this object, in memory), and this
module makes no network calls (a test makes socket access fail and checks that it never gets used).
"""
import datetime as _dt
import re
import sys
import threading
import time

from .. import consent, kill
from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "presence-pause"
AWAY_MIN, AWAY_MAX, AWAY_DEFAULT = 10.0, 120.0, 20.0
LOCK_AFTER_S = 120.0
EMPTY_TO_AWAY = 3        # consecutive samples with no face before the user counts as away
PRESENT_TO_BACK = 2      # consecutive samples with a face before the user counts as back
STAY_S = 3.0             # back and still here for this long before media resumes
SAMPLE_S = 1.0           # one look per second
NO_FRAME_STOP = 15       # this many samples in a row without a usable frame: the camera is gone, stop
MAX_BAD_TICKS = 5         # this many ticks (or detector calls) failing in a row: stop and say so, never watch nothing in silence
TOAST_S = 20.0           # how long the "Paused while you were away" card stays up
CALL_CHECK_S = 5.0
EPS = 1e-6
TITLE = "Presence"
CAPTION = "Pauses when you step away"
TOAST_TITLE = "Paused while you were away"

INSTALL_HINT = ("Presence needs a face detector, and none is installed. Install one yourself, then try again: "
                "pip install mediapipe  (or: pip install opencv-python-headless). Nimbus does not install it for you.")

_LEAD = r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?"
START_RE = re.compile(_LEAD + r"(?:pause\s+(?:the\s+)?(?:music\s+|media\s+|video\s+)?when\s+i\s+(?:leave|step\s+away|walk\s+away|go\s+away)"
                      r"|watch\s+for\s+me\s+(?:leaving|to\s+leave|going\s+away))\W*$", re.I)
LOCK_RE = re.compile(_LEAD + r"lock\s+(?:the\s+)?(?:screen\s+|computer\s+|pc\s+)?when\s+i\s+(?:leave|step\s+away|walk\s+away|go\s+away)\W*$", re.I)
NO_LOCK_RE = re.compile(_LEAD + r"(?:stop\s+locking|don'?t\s+lock|do\s+not\s+lock)\s+(?:the\s+)?(?:screen\s+|computer\s+|pc\s+)?when\s+i\s+"
                        r"(?:leave|step\s+away|walk\s+away|go\s+away)\W*$", re.I)
STOP_RE = re.compile(_LEAD + r"(?:stop|quit|end)\s+watching(?:\s+for\s+me(?:\s+(?:leaving|to\s+leave))?)?\W*$", re.I)

CALL_CLASS_RE = re.compile(r"^(?:zoom|us\.zoom\.|ms-teams|teams|webex|skype|jitsi|slack\s+huddle)", re.I)
CALL_TITLE_RE = re.compile(r"(?:zoom\s+meeting|google\s+meet|^meet\s+[-–]|\bmeet\.google\.com|meeting\s+in\s+progress|\bhuddle\b"
                           r"|\|\s*microsoft\s+teams|jitsi\s+meet|\bon\s+a\s+call\b)", re.I)


# ----------------------------------------------------------------------------------------- the face counter
class FaceCounter:
    """count(bgr_image) -> number of faces. Nothing else: no embeddings, no landmarks kept, no identity."""

    def count(self, image) -> int:  # pragma: no cover - interface
        raise NotImplementedError


class MediaPipeCounter(FaceCounter):
    def __init__(self) -> None:
        import mediapipe as mp  # lazy: optional
        self._det = mp.solutions.face_detection.FaceDetection(model_selection=0, min_detection_confidence=0.5)

    def count(self, image) -> int:
        rgb = image[:, :, ::-1].copy()   # BGR to RGB with numpy only
        res = self._det.process(rgb)
        return len(res.detections or [])


class TasksCounter(FaceCounter):
    """MediaPipe 0.10.3x dropped mp.solutions: the Tasks FaceDetector with the downloaded face_detector.tflite (the same
    model reframe_track uses; Settings > Camera > Download model fetches it)."""

    def __init__(self) -> None:
        import os  # noqa: PLC0415
        import mediapipe as mp  # lazy: optional
        from mediapipe.tasks import python as mpt  # noqa: PLC0415
        from mediapipe.tasks.python import vision as mpv  # noqa: PLC0415
        from .. import paths  # noqa: PLC0415
        model = os.path.join(paths.config_dir(), "models", "face_detector.tflite")
        if not os.path.exists(model):
            raise RuntimeError("face_detector.tflite not downloaded")
        self._mp = mp
        self._det = mpv.FaceDetector.create_from_options(
            mpv.FaceDetectorOptions(base_options=mpt.BaseOptions(model_asset_path=model), min_detection_confidence=0.5))

    def count(self, image) -> int:
        rgb = image[:, :, ::-1].copy()
        return len(self._det.detect(self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)).detections)


class HaarCounter(FaceCounter):
    def __init__(self) -> None:
        import cv2  # lazy: optional
        self._cv2 = cv2
        self._cc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if self._cc.empty():
            raise RuntimeError("OpenCV has no Haar face model")

    def count(self, image) -> int:
        g = self._cv2.cvtColor(image, self._cv2.COLOR_BGR2GRAY)
        return len(self._cc.detectMultiScale(g, scaleFactor=1.2, minNeighbors=5, minSize=(40, 40)))


def load_detector() -> FaceCounter:
    """MediaPipe (legacy solutions, then Tasks with the downloaded model) if present, else OpenCV Haar. With neither: CameraError carrying the install hint (nothing is installed)."""
    for make in (MediaPipeCounter, TasksCounter, HaarCounter):   # OpenCV 5 has no CascadeClassifier either
        try:
            return make()
        except Exception:  # noqa: BLE001  (ImportError, a missing model, an API change: try the next one)
            continue
    raise CameraError(INSTALL_HINT)


# ----------------------------------------------------------------------------------------- media, lock, calls
def _daemon():
    for name in ("nimbusd", "__main__"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "mpris_players"):
            return m
    return None


class DaemonMedia:
    """The daemon's own media control. pause() pauses what is Playing and returns the ids it paused; resume(ids)
    plays only those, and only if each is still paused and nothing else has started playing since."""

    def _players(self) -> list:
        d = _daemon()
        return list(d.mpris_players()) if d else []

    def pause(self) -> list:
        d = _daemon()
        if d is None:
            return []
        playing = [p for p in self._players() if p.get("status") == "Playing"]
        if not playing:
            return []
        try:
            d.media_control("pause")        # the existing media control: it pauses whatever is playing
        except Exception:  # noqa: BLE001
            return []
        return [p["bus"] for p in playing]

    def resume(self, ids) -> list:
        d = _daemon()
        if d is None:
            return []
        now = self._players()
        if any(p.get("status") == "Playing" for p in now):
            return []   # the user started something else: leave it alone
        done = []
        for p in now:
            if p["bus"] in ids and p.get("status") == "Paused":
                try:
                    if getattr(d, "WIN", False):
                        d.winsys.media_command(p["sid"], "play")
                    else:
                        d.run("dbus-send", "--session", "--type=method_call", f"--dest={p['bus']}", "/org/mpris/MediaPlayer2",
                              "org.mpris.MediaPlayer2.Player.Play")
                    done.append(p["bus"])
                except Exception:  # noqa: BLE001
                    pass
        return done


def default_lock() -> None:
    """The OS lock and nothing more: LockWorkStation on Windows, loginctl lock-session on Linux."""
    import subprocess
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.LockWorkStation()
    else:
        subprocess.run(["loginctl", "lock-session"], check=False, timeout=6)


def default_call_active() -> bool:
    """True when a call app's window is open. If the window list cannot be read this says False."""
    try:
        import desktop
        wins = desktop.list_windows()
    except Exception:  # noqa: BLE001
        return False
    for w in wins:
        if CALL_CLASS_RE.search(str(w.get("class", ""))) or CALL_TITLE_RE.search(str(w.get("title", ""))):
            return True
    return False


# ----------------------------------------------------------------------------------------- the watcher
class PresenceWatcher:
    """One watch. tick() takes one sample and moves the state machine; the loop thread calls it once a second and
    tests call it by hand with a FakeClock. All state is in this object, in memory."""

    def __init__(self, broker, detector, *, clock=time.monotonic, wall=None, emit=None, media=None, lock_fn=None,
                 mute_tts=None, call_active=None, away_s=AWAY_DEFAULT, lock_s=LOCK_AFTER_S, lock_on=False, say=None) -> None:
        self.broker, self.detector, self.clock = broker, detector, clock
        self.wall = wall or _dt.datetime.now
        self._emit_fn = emit
        self.media = media if media is not None else DaemonMedia()
        self.lock_fn = lock_fn or default_lock
        self._mute = mute_tts
        self.call_active = call_active or default_call_active
        self.say = say or (lambda t: None)
        self.set_away(away_s)
        self.lock_s = max(float(lock_s), self.away_s)
        self.lock_on = bool(lock_on)
        self._mx = threading.RLock()
        self._lease = None
        self._thread = None
        self._stop = threading.Event()
        self.running = False
        self._reset_state()
        self.paused_ids: list = []       # what Nimbus paused (kept after stop so the toast's Resume button still works)
        self.tts_muted = False
        self._toast_until = 0.0
        self.stop_reason = ""

    # ---- configuration
    def set_away(self, secs) -> float:
        try:
            v = float(secs)
        except (TypeError, ValueError):
            v = AWAY_DEFAULT
        self.away_s = min(max(v, AWAY_MIN), AWAY_MAX)
        return self.away_s

    def _reset_state(self) -> None:
        self.state = "present"           # present | away
        self._empty = 0
        self._seen = 0
        self._absent_since = None
        self._back_at = None
        self._paused_done = False
        self._locked_done = False
        self._last_seq = None
        self._no_frame = 0
        self._call = False
        self._call_checked = -1e9

    # ---- events out
    def _emit(self, ev: str, data) -> None:
        fn = self._emit_fn
        if fn is None:
            from .. import router  # noqa: PLC0415
            fn = router._out
        try:
            fn(ev, data)
        except Exception:  # noqa: BLE001
            pass

    def _status(self) -> dict:
        now = self.clock()
        st = "call" if self._call else ("paused" if self.paused_ids and self.state == "away" else self.state)
        return {"active": self.running, "state": st, "title": TITLE, "caption": CAPTION, "lock": self.lock_on,
                "away_s": self.away_s, "toast": bool(self.paused_ids) and now < self._toast_until,
                "toast_title": TOAST_TITLE}

    def _beat(self) -> None:
        self._emit("presence", self._status())

    def set_muted(self, on: bool) -> None:
        if on == self.tts_muted:
            return
        self.tts_muted = on
        if self._mute is not None:
            try:
                self._mute(on)
            except Exception:  # noqa: BLE001
                pass
        else:
            self._emit("tts_mute", {"on": on})

    # ---- start / stop
    def start(self) -> None:
        with self._mx:
            if self.running:
                return
            if not consent.is_granted(FEATURE_ID):
                raise CameraError("no consent")
            if kill.is_tripped():
                raise CameraError("killed")
            self._reset_state()
            self._day0 = self.wall().date()
            self.running = True
            self.stop_reason = ""
            kill.add_listener(self._on_kill)
            consent.add_listener(self._on_consent)
            try:
                self._open_lease()
            except Exception:
                self.running = False
                kill.remove_listener(self._on_kill)
                consent.remove_listener(self._on_consent)
                raise
            self._beat()

    def start_loop(self) -> None:
        self.start()
        with self._mx:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, name="camera-presence", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        bad = 0
        while not self._stop.wait(SAMPLE_S):
            if not self.running:
                return
            try:
                self.tick()
                bad = 0
            except Exception as e:  # noqa: BLE001  (one bad frame must not kill the watch; a tick that keeps failing must say so)
                bad += 1
                if bad >= MAX_BAD_TICKS:
                    self.stop("error")
                    self.say(f"Presence watching stopped: it kept failing ({type(e).__name__}).")
                    return

    def stop(self, reason: str = "stopped") -> None:
        """Stop watching. Releases the camera, unmutes speech and forgets the counters. Media Nimbus paused stays
        paused: with the camera off there is no way to know you are back (the toast's Resume button still works)."""
        with self._mx:
            was = self.running
            self.running = False
            self.stop_reason = reason
            self._stop.set()
            self._close_lease()
            self.set_muted(False)
            kill.remove_listener(self._on_kill)
            consent.remove_listener(self._on_consent)
            self._reset_state()
            if was:
                self._emit("presence", {**self._status(), "active": False, "state": "off", "reason": reason})
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.5)

    def _open_lease(self) -> None:
        if self._lease is None:
            self._lease = self.broker.lease(FEATURE_ID, "notice when you step away", fps=1, ttl_s=2.5)

    def _close_lease(self) -> None:
        ls, self._lease = self._lease, None
        if ls is not None:
            try:
                ls.close()
            except Exception:  # noqa: BLE001
                pass

    def _on_kill(self, tripped: bool) -> None:
        if tripped:
            self.stop("camera off")

    def _on_consent(self, fid) -> None:
        if not consent.is_granted(FEATURE_ID):
            self.stop("permission taken back")

    # ---- the sample
    def tick(self) -> str:
        """One second of work. Returns the state: present, away, call, off."""
        with self._mx:
            if not self.running:
                return "off"
            now = self.clock()
            if kill.is_tripped():
                self.stop("camera off")
                return "off"
            if not consent.is_granted(FEATURE_ID):
                self.stop("permission taken back")
                return "off"
            if self.wall().date() != self._day0:
                self.stop("midnight")
                self.say("Presence watching stopped for the night. Say pause when I leave to start it again.")
                return "off"
            if now - self._call_checked + EPS >= CALL_CHECK_S:
                self._call_checked = now
                try:
                    self._call = bool(self.call_active())
                except Exception:  # noqa: BLE001
                    self._call = False
            if self._call:
                # A call is open: no frames are read at all, and the counters start over when it ends.
                self._close_lease()
                self._empty = self._seen = 0
                self._absent_since = self._back_at = None
                self.state = "present"
                self._beat()
                return "call"
            try:
                self._open_lease()
                frame = self._lease.frame(timeout_s=0.0)
            except CameraError:
                self.stop("camera off")
                return "off"
            self._sample(frame, now)
            self._act(now)
            self._beat()
            return self.state

    def _sample(self, frame, now: float) -> None:
        if frame is None or frame.seq == self._last_seq:
            self._no_frame += 1
            if self._no_frame >= NO_FRAME_STOP:
                self.stop("camera lost")
                self.say("I lost the camera, so I stopped watching for you leaving.")
            return   # no picture is not the same as nobody there: it counts as no sample
        self._last_seq = frame.seq
        self._no_frame = 0
        try:
            n = int(self.detector.count(frame.data))
            self._det_fails = 0
        except Exception as e:  # noqa: BLE001
            self._det_fails = getattr(self, "_det_fails", 0) + 1
            if self._det_fails >= MAX_BAD_TICKS:   # a detector that never works would otherwise watch nothing in silence
                self.stop("detector failed")
                self.say(f"Presence watching stopped: the face detector failed ({type(e).__name__}).")
            return
        finally:
            frame = None   # the pixels are not kept
        if n > 0:
            self._empty = 0
            self._seen += 1
            if self.state == "present":
                self._absent_since = None   # a miss between two faces is not an absence: start over
            elif self._seen >= PRESENT_TO_BACK:
                self.state = "present"
                self._back_at = now
                self._absent_since = None
                self._paused_done = False
                self._locked_done = False
        else:
            self._seen = 0
            self._empty += 1
            if self.state == "present":
                if self._absent_since is None:
                    self._absent_since = now
                if self._empty >= EMPTY_TO_AWAY:
                    self.state = "away"
                    self._back_at = None
            # while away a lone face does not reset _absent_since: only a real return (2 samples) does

    def _act(self, now: float) -> None:
        if self.state == "away" and self._absent_since is not None:
            gone = now - self._absent_since + EPS   # EPS: a clock that adds 1.0 ten times is not exactly 10
            if not self._paused_done and gone >= self.away_s:
                self._paused_done = True
                ids = self.media.pause() or []
                self.paused_ids = list(ids)
                self.set_muted(True)
                if self.paused_ids:
                    self._toast_until = now + TOAST_S
            if self.lock_on and not self._locked_done and gone >= self.lock_s:
                self._locked_done = True
                try:
                    self.lock_fn()
                except Exception:  # noqa: BLE001
                    pass
        elif self.state == "present" and self._back_at is not None and self._seen > 0 and now - self._back_at + EPS >= STAY_S:
            self._back_at = None
            self.resume_now(auto=True)

    # ---- resume
    def resume_now(self, auto: bool = False) -> list:
        """Resume what Nimbus paused (the toast's Resume button calls this, and so does a 3 s stay). Unmutes speech."""
        with self._mx:
            ids, self.paused_ids = list(self.paused_ids), []
            self._toast_until = 0.0
            self.set_muted(False)
            done = self.media.resume(ids) if ids else []
            if self.running:
                self._beat()
            return done


# ----------------------------------------------------------------------------------------- the feature
_watcher = None
_wlock = threading.Lock()


def _numeric(ctx, key, default):
    try:
        return ctx.settings(key, default)
    except Exception:  # noqa: BLE001
        return default


def get_watcher(ctx=None) -> PresenceWatcher:
    """The one process-wide watcher, made on first use. It needs a face detector; without one CameraError says how to install it."""
    global _watcher
    with _wlock:
        if _watcher is None:
            if ctx is None:
                raise CameraError("not started")
            _watcher = PresenceWatcher(ctx.broker, load_detector(), say=ctx.say,
                                       away_s=_numeric(ctx, "away_s", AWAY_DEFAULT),
                                       lock_s=_numeric(ctx, "lock_after_s", LOCK_AFTER_S))
        elif ctx is not None:
            _watcher.say = ctx.say
            _watcher.broker = ctx.broker
        return _watcher


def _reset_watcher() -> None:
    """For tests and shutdown: stop and forget the watcher."""
    global _watcher
    with _wlock:
        w, _watcher = _watcher, None
    if w is not None:
        w.stop("reset")


def resume_now() -> list:
    """The Resume button (Settings api op presence_resume). Does nothing if Nimbus paused nothing."""
    w = _watcher
    return w.resume_now() if w is not None else []


def stop_watching() -> None:
    w = _watcher
    if w is not None:
        w.stop("stopped")


def run(ctx, text: str) -> Result:
    t = (text or "").strip()
    if STOP_RE.match(t):
        stop_watching()
        ctx.say("Okay. I have stopped watching for you leaving.")
        return Result(ok=True, text="Stopped watching.")
    if NO_LOCK_RE.match(t):
        if _watcher is not None:
            _watcher.lock_on = False
        ctx.say("Okay. I will not lock the screen when you leave.")
        return Result(ok=True, text="Lock is off.")
    w = get_watcher(ctx)
    if LOCK_RE.match(t):
        w.lock_on = True
    w.start_loop()
    mins = max(1, round(w.lock_s / 60))
    msg = (f"Okay. I will pause when you step away for {int(w.away_s)} seconds"
           + (f" and lock the screen after {mins} minutes." if w.lock_on else ".")
           + " The camera light is on while I watch. Say stop watching to end it.")
    ctx.say(msg)
    return Result(ok=True, text=msg)


SPEC = FeatureSpec(
    id=FEATURE_ID, title=TITLE, icon="person", default_fps=1,
    phrases=[START_RE.pattern, LOCK_RE.pattern, NO_LOCK_RE.pattern, STOP_RE.pattern],
    needs_vision=False, cloud_capable=False, run=run,
    description="Pauses media when you step away and resumes when you are back. Counts faces only; nothing is stored.")
register_feature(SPEC)
