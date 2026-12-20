"""Posture and break coach. Strictly opt-in, about the user only, and everything stays on this computer.

While it runs it looks at the camera once every 2 s (0.5 fps) with MediaPipe Pose and Face Landmarker on the CPU and
keeps only a few numbers from each look: shoulder tilt, head forward offset, face size (a screen-distance proxy), head
turn and eye aspect ratio. The picture is dropped as soon as the numbers are taken.

A quiet "Time for a break" card appears at most once every 30 minutes, and only when one of these has lasted:
  - the user's shoulders or head have been past their limit for 3 minutes,
  - the face has been too close to the screen for 3 minutes, or
  - 20 minutes have passed without a look away from the screen of at least 20 s (the 20-20-20 rule; the 20 minutes
    are the persistence for this one).
The card is spoken only if the user turned on voice nudges. Copy says "a stretch might help" and nothing about health.

What is kept: the user's baseline from "calibrate posture" (three numbers, in memory), and a daily total of nudges shown
and breaks taken (in memory, cleared at midnight). Nothing is written to disk unless the user says "save my break
stats". No per-minute data, no log, and nothing is inferred about the person beyond those numbers. It runs until the user turns it off.
"""
import datetime
import json
import os
import re
import threading
import time

from .. import paths
from .. import posture_math as pm
from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "posture-coach"
SAMPLE_FPS = 0.5            # one look every 2 s
PERSIST_S = 180.0           # a slouch or a too-close face must last this long before a nudge
MIN_GAP_S = 1800.0          # at most one nudge per 30 minutes
EYE_INTERVAL_S = 1200.0     # 20 minutes without a look away -> 20-20-20 reminder
LOOK_AWAY_S = 20.0          # a look away counts once it has lasted this long
GOOD_RESET_S = 10.0         # a bad state is forgotten after this long of being fine (one noisy look does not reset it)
MAX_SESSION_S = 0.0         # 0: never stops by itself; it runs until the user turns it off
CALIBRATE_S = 3.0
CALIBRATE_FPS = 4.0
DEFAULT_SNOOZE_S = 1800.0
MAX_SNOOZE_S = 8 * 3600.0
MAX_ANALYZE_FAILS = 5

TITLE = "Time for a break"
COPY = {
    "slouch": "You have been leaning for a while. A stretch might help.",
    "close": "You have been close to the screen for a while. A stretch might help, and so might sitting back a little.",
    "eyes": "It has been a while since you looked away from the screen. Look at something far away for 20 seconds. A stretch might help too.",
}
BUTTONS = [{"label": "Snooze 30 min", "what": "posture_snooze", "quiet": True},
           {"label": "Done", "what": "posture_done", "primary": True}]


# --------------------------------------------------------------------------- the rules (no camera, no UI)
class Engine:
    """Turns one Observation per look into at most one nudge, following the rules above. `now` is any monotonic
    seconds clock; the engine never reads time itself, which keeps it testable."""

    def __init__(self, now: float, baseline: pm.Baseline | None = None) -> None:
        self.th = pm.thresholds_for(baseline)
        self.last_look = now            # the last time the user had looked away long enough
        self._away_since = None
        self._bad = {"slouch": None, "close": None}      # since when the state has held
        self._good = {"slouch": None, "close": None}     # since when it has been fine again
        self.last_nudge = None
        self.snoozed_until = 0.0
        self.persist_s, self.gap_s, self.eye_s, self.eye_on = PERSIST_S, MIN_GAP_S, EYE_INTERVAL_S, True

    def configure(self, persist_s: float, gap_s: float, eye_s: float, eye_on: bool) -> None:
        """Change the reminder timing of a running engine (Settings): the next look uses it, nothing restarts."""
        self.persist_s, self.gap_s, self.eye_s, self.eye_on = float(persist_s), float(gap_s), float(eye_s), bool(eye_on)

    def _forget_bad(self) -> None:
        self._bad = {k: None for k in self._bad}
        self._good = {k: None for k in self._good}

    def set_baseline(self, baseline: pm.Baseline | None) -> None:
        self.th = pm.thresholds_for(baseline)
        self._forget_bad()

    def snooze(self, now: float, seconds: float) -> None:
        self.snoozed_until = max(self.snoozed_until, now + max(0.0, seconds))

    def mark_break(self, now: float) -> None:
        """The user took a break (pressed Done): start every timer afresh."""
        self._forget_bad()
        self._away_since = None
        self.last_look = now

    def _track(self, kind: str, bad: bool, now: float) -> None:
        if bad:
            self._good[kind] = None
            if self._bad[kind] is None:
                self._bad[kind] = now
        elif self._bad[kind] is not None:
            if self._good[kind] is None:
                self._good[kind] = now
            if now - self._good[kind] >= GOOD_RESET_S:
                self._bad[kind] = self._good[kind] = None

    def update(self, now: float, obs: pm.Observation):
        """The nudge kind to show now ('slouch', 'close' or 'eyes'), or None."""
        if pm.is_looking_away(obs):
            if self._away_since is None:
                self._away_since = now
            if now - self._away_since >= LOOK_AWAY_S:
                self.last_look = now
        else:
            self._away_since = None
        self._track("slouch", pm.is_slouching(obs, self.th), now)
        self._track("close", pm.is_too_close(obs, self.th), now)
        if not obs.present:
            return None
        due = [k for k in ("slouch", "close") if self._bad[k] is not None and now - self._bad[k] >= self.persist_s]
        if self.eye_on and now - self.last_look >= self.eye_s:
            due.append("eyes")
        if not due or now < self.snoozed_until:
            return None
        if self.last_nudge is not None and now - self.last_nudge < self.gap_s:
            return None
        kind = due[0]
        self.last_nudge = now
        if kind == "eyes":
            self.last_look = now
        else:
            self._bad[kind] = self._good[kind] = None
        return kind


# --------------------------------------------------------------------------- what is remembered (memory only)
class _Memory:
    def __init__(self) -> None:
        self.baseline: pm.Baseline | None = None
        self.voice = False
        self.day = None
        self.nudges = 0
        self.breaks = 0

    def roll(self, today: str) -> None:
        """Daily totals start again at midnight."""
        if self.day != today:
            self.day, self.nudges, self.breaks = today, 0, 0


_mem = _Memory()
_current: dict = {"coach": None}
_lock = threading.RLock()


def _today() -> str:
    return datetime.date.today().isoformat()


def stats_path() -> str:
    return os.environ.get("NIMBUS_POSTURE_STATS") or os.path.join(paths.config_dir(), "posture_breaks.json")


def _default_analyzer(vision):
    def analyze(img):
        h, w = img.shape[:2]
        pose = vision.pose(img)
        face = vision.face(img)
        return pm.observe(pose[0] if pose else None, face[0] if face else None, w / h if h else pm.DEFAULT_ASPECT)
    return analyze


# The 30-minute gap between nudges survives a restart (live 2026-12-21: nudges every ~13 min because each daemon
# restart started a fresh engine). Only the wall time of the last nudge is kept, nothing about the person.
def _gap_path() -> str:
    return os.path.join(paths.config_dir(), "posture_last_nudge.json")


def _load_last_nudge_wall():
    try:
        with open(_gap_path(), encoding="utf-8") as f:
            v = float(json.load(f).get("at", 0))
        return v if v > 0 else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _save_last_nudge_wall(at: float) -> None:
    try:
        tmp = _gap_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": at}, f)
        os.replace(tmp, _gap_path())
    except OSError:
        pass



# --------------------------------------------------------------------------- how often (Settings, voice)
# Minutes. The recommended values are the ones above; the user may change them in Settings, Camera, or by voice.
RECOMMENDED = {"posture_gap_min": 30, "posture_persist_min": 3, "posture_eye_min": 20, "posture_eye_on": True}
LIMITS = {"posture_gap_min": (5, 240), "posture_persist_min": (1, 30), "posture_eye_min": (5, 240)}
CHOICES = {"posture_gap_min": [15, 20, 30, 45, 60, 90, 120], "posture_persist_min": [1, 2, 3, 5, 10, 15],
           "posture_eye_min": [15, 20, 30, 45, 60, 90, 120]}


def clean_setting(key: str, value):
    """The value to store, or raise ValueError with a sentence for the user."""
    if key == "posture_eye_on":
        if not isinstance(value, bool):
            raise ValueError("The eye break switch must be on or off.")
        return value
    if key not in LIMITS:
        raise ValueError("Unknown posture setting.")
    lo, hi = LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ValueError("Give a whole number of minutes.")
    if not lo <= value <= hi:
        raise ValueError(f"Choose between {lo} and {hi} minutes.")
    return int(value)


def get_settings() -> dict:
    """The four values in force: stored ones, or the recommended value for any that is missing or out of range."""
    from .. import config  # noqa: PLC0415
    cfg, out = config.load(), {}
    for k, rec in RECOMMENDED.items():
        try:
            out[k] = clean_setting(k, cfg.get(k, rec))
        except ValueError:
            out[k] = rec
    return out


def apply_settings() -> None:
    """Hand the stored values to a running coach: the next look uses them, no restart."""
    coach = _current["coach"]
    if coach is not None and coach.engine is not None:
        v = get_settings()
        coach.engine.configure(v["posture_persist_min"] * 60.0, v["posture_gap_min"] * 60.0,
                               v["posture_eye_min"] * 60.0, v["posture_eye_on"])


def set_setting(key: str, value) -> dict:
    from .. import config  # noqa: PLC0415
    config.set_option(key, clean_setting(key, value))
    apply_settings()
    return get_settings()


def reset_settings() -> dict:
    from .. import config  # noqa: PLC0415
    for k, v in RECOMMENDED.items():
        config.set_option(k, v)
    apply_settings()
    return get_settings()


def settings_view() -> dict:
    """What Settings shows: current values, the recommended ones, and the choice lists."""
    return {"values": get_settings(), "recommended": dict(RECOMMENDED), "choices": {k: list(v) for k, v in CHOICES.items()},
            "limits": {k: list(v) for k, v in LIMITS.items()}}


# --------------------------------------------------------------------------- one running session
class Coach:
    def __init__(self, ctx, analyze=None, clock=None, today=None, sleep=None, threaded=True) -> None:
        self.ctx = ctx
        self._analyze = analyze or _default_analyzer(ctx.vision)
        self._clock = clock or time.monotonic
        self._today = today or _today
        self._sleep = sleep or time.sleep
        self._threaded = threaded
        self._lease = None
        self._thread = None
        self._stop = threading.Event()
        self._started = 0.0
        self._last_seq = None
        self._fails = 0
        self.running = False
        self.engine = None
        self.blinks = pm.BlinkDetector()
        _mem.roll(self._today())

    # ---- lifecycle
    def start(self) -> None:
        with _lock:
            if self.running:
                return
            self._lease = self.ctx.broker.lease(FEATURE_ID, "check your posture and breaks", fps=SAMPLE_FPS, ttl_s=3.0)
            now = self._clock()
            self._started = now
            self._stop.clear()
            self._last_seq = None
            self._fails = 0
            self.engine = Engine(now, _mem.baseline)
            v = get_settings()
            self.engine.configure(v["posture_persist_min"] * 60.0, v["posture_gap_min"] * 60.0,
                                  v["posture_eye_min"] * 60.0, v["posture_eye_on"])
            last = _load_last_nudge_wall()
            if last is not None and 0 <= time.time() - last < self.engine.gap_s:
                self.engine.last_nudge = now - (time.time() - last)   # carry the gap across a restart
            self.running = True
        self._pill(True)
        if self._threaded:
            self._thread = threading.Thread(target=self._loop, name="camera-posture-coach", daemon=True)
            self._thread.start()

    def stop(self, notice: str = "") -> None:
        with _lock:
            was = self.running
            self.running = False
            self._stop.set()
            lease, self._lease = self._lease, None
        if lease is not None:
            lease.close()
        if was:
            self._pill(False)
            if notice:
                self.ctx.say(notice)
                self.ctx.card({"type": "info", "icon": "self_improvement", "title": "Posture coach", "text": notice})

    def _pill(self, on: bool) -> None:
        if on:
            self.ctx.card({"type": "posture", "id": "posture", "quiet": True, "label": "Posture", "icon": "self_improvement",
                           "title": "Posture coach is on",
                           "text": "Looking at you every couple of seconds, on this computer. Nothing is saved. "
                                   "Say stop posture coach to end it."})
        else:
            self.ctx.card({"type": "cancelled", "id": "posture"})

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                if not self.step_once():
                    return
                self._sleep(0.25)
        except Exception as e:  # noqa: BLE001  (a loop that dies must not keep the camera or keep saying it is on)
            self.stop(f"Posture coach stopped: {type(e).__name__} in its loop.")

    # ---- one look
    def step_once(self) -> bool:
        """Take the latest frame (if there is a new one), reduce it to numbers, apply the rules. False once stopped."""
        lease = self._lease
        if not self.running or lease is None:
            return False
        now = self._clock()
        if MAX_SESSION_S and now - self._started >= MAX_SESSION_S:
            self.stop("Posture coach stopped after 2 hours. Say start posture coach if you want it again.")
            return False
        try:
            frame = lease.frame()
        except CameraError as e:
            why = {"killed": "The camera is switched off, so posture coach stopped.",
                   "no consent": "Posture coach is turned off in Settings, so it stopped."}.get(
                       str(e), "Posture coach stopped: the camera is not available.")
            self.stop(why)
            return False
        if frame is None or frame.seq == self._last_seq:
            return True
        self._last_seq = frame.seq
        try:
            obs = self._analyze(frame.data)
        except CameraError as e:     # mediapipe or its model files are missing: say how to get them
            self.stop(f"Posture coach needs a few things first: {e}. Tell me if you want me to install them.")
            return False
        except Exception:  # noqa: BLE001
            self._fails += 1
            if self._fails >= MAX_ANALYZE_FAILS:
                self.stop("Posture coach could not read the camera picture, so it stopped.")
                return False
            return True
        finally:
            del frame
        self._fails = 0
        self._apply(now, obs)
        return True

    def _apply(self, now: float, obs: pm.Observation) -> None:
        self.blinks.feed(obs.ear, now)
        _mem.roll(self._today())
        kind = self.engine.update(now, obs)
        if kind:
            self._nudge(kind)

    def _nudge(self, kind: str) -> None:
        _save_last_nudge_wall(time.time())
        _mem.nudges += 1
        self.ctx.card({"type": "break", "icon": "self_improvement", "title": TITLE, "text": COPY[kind], "buttons": BUTTONS,
                       "posture": kind})
        if _mem.voice:
            self.ctx.say(COPY[kind])

    # ---- what the user can ask
    def snooze(self, seconds: float) -> None:
        if self.engine:
            self.engine.snooze(self._clock(), seconds)

    def done(self) -> None:
        _mem.roll(self._today())
        _mem.breaks += 1
        if self.engine:
            self.engine.mark_break(self._clock())

    def calibrate(self) -> bool:
        """Three seconds of the user sitting well: their median becomes the baseline. The numbers stay in memory and
        the pictures are dropped as they are measured."""
        samples, last = [], None
        with self.ctx.broker.lease(FEATURE_ID, "learn your own good posture", fps=CALIBRATE_FPS, ttl_s=1.0) as lease:
            end = self._clock() + CALIBRATE_S
            while self._clock() < end:
                self._sleep(0.1)
                f = lease.frame()
                if f is None or f.seq == last:
                    continue
                last = f.seq
                try:
                    samples.append(self._analyze(f.data))
                except CameraError:
                    raise
                except Exception:  # noqa: BLE001
                    pass
                del f
        base = pm.baseline_from(samples)
        if base is None:
            return False
        _mem.baseline = base
        if self.engine:
            self.engine.set_baseline(base)
        return True

    def status_text(self) -> str:
        _mem.roll(self._today())
        now = self._clock()
        mins = int((now - self._started) // 60)
        bits = [f"Posture coach is on, {mins} min in." if mins else "Posture coach is on."]
        if self.engine and self.engine.snoozed_until > now:
            bits.append(f"Breaks are snoozed for another {int((self.engine.snoozed_until - now) // 60) + 1} min.")
        bits.append("Using your own calibrated posture." if _mem.baseline
                    else "Using standard limits. Say calibrate posture to use your own.")
        bits.append(f"Today: {_mem.nudges} nudge{'s' if _mem.nudges != 1 else ''} shown, "
                    f"{_mem.breaks} break{'s' if _mem.breaks != 1 else ''} taken.")
        rate = self.blinks.rate_per_min(now)
        if rate:
            bits.append(f"Rough blink count: about {rate:.0f} a minute.")
        return " ".join(bits)


# --------------------------------------------------------------------------- phrases
_NIM = r"^\W*(?:(?:hey\s+)?nimbus\W+)?"
START_RE = re.compile(_NIM + r"(?:(?:start|begin|turn\s+on)\s+(?:the\s+|my\s+)?posture\s+coach|watch\s+my\s+posture)\W*$", re.I)
STOP_RE = re.compile(_NIM + r"(?:stop|end|turn\s+off)\s+(?:the\s+|my\s+)?posture\s+coach\W*$", re.I)
STATUS_RE = re.compile(_NIM + r"posture\s+status\W*$", re.I)
SNOOZE_RE = re.compile(_NIM + r"snooze\s+(?:my\s+|the\s+)?breaks?(?:\s+(?:for\s+)?(?P<n>\d+|an?|one|two|three|half\s+an?)\s*"
                       r"(?P<u>hours?|hrs?|h|minutes?|mins?|m))?\W*$", re.I)
CALIBRATE_RE = re.compile(_NIM + r"calibrate\s+(?:my\s+)?posture\W*$", re.I)
SAVE_RE = re.compile(_NIM + r"save\s+my\s+break\s+stats\W*$", re.I)
VOICE_RE = re.compile(_NIM + r"(?:turn\s+)?(?:(?P<a>on|off)\s+(?:the\s+)?(?:posture\s+)?voice\s+nudges"
                      r"|(?:posture\s+)?voice\s+nudges\s+(?P<b>on|off))\W*$", re.I)
FREQ_RE = re.compile(_NIM + r"(?:remind\s+me\s+(?:about|of|to\s+check)\s+(?:my\s+)?posture|posture\s+(?:reminders?|nudges?|breaks?))"
                     r"\s+(?:every|each)\s+(?:(?P<n>\d+|an?|one|two|three|half\s+an?)\s*)?(?P<u>hours?|hrs?|h|minutes?|mins?|m)\W*$", re.I)
RESET_RE = re.compile(_NIM + r"reset\s+(?:my\s+)?posture\s+(?:reminders?|settings)(?:\s+to\s+(?:the\s+)?recommended)?\W*$", re.I)
PHRASES = [r.pattern for r in (START_RE, STOP_RE, STATUS_RE, SNOOZE_RE, CALIBRATE_RE, SAVE_RE, VOICE_RE, FREQ_RE, RESET_RE)]
OPEN_PHRASES = [FREQ_RE.pattern, RESET_RE.pattern]   # settings only: they never open the camera, so no consent is needed

_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}


def parse_snooze(text: str) -> float:
    """Seconds asked for in 'snooze breaks 1 hour' (30 minutes when no amount is given), capped at 8 hours."""
    m = SNOOZE_RE.match(text or "")
    if not m or not m.group("n"):
        return DEFAULT_SNOOZE_S
    raw = re.sub(r"\s+", " ", m.group("n").lower())
    n = 0.5 if raw.startswith("half") else float(int(raw) if raw.isdigit() else _WORDS.get(raw, 1))
    unit = 3600.0 if m.group("u").lower().startswith("h") else 60.0
    return min(MAX_SNOOZE_S, n * unit)


def parse_frequency(text: str):
    """Minutes asked for in 'posture reminders every 45 minutes' / 'every hour', or None."""
    m = FREQ_RE.match(text or "")
    if not m:
        return None
    raw = re.sub(r"\s+", " ", (m.group("n") or "one").lower())
    n = 0.5 if raw.startswith("half") else float(int(raw) if raw.isdigit() else _WORDS.get(raw, 1))
    return n * (60.0 if m.group("u").lower().startswith("h") else 1.0)


def _day() -> str:
    """Today's key, from the same clock the running coach counts with (so saved totals are never rolled away)."""
    coach = _current["coach"]
    return coach._today() if coach is not None else _today()


def save_stats() -> str:
    """Only when the user asked: add today's two totals to a small file. Returns the path."""
    _mem.roll(_day())
    path = stats_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[_mem.day] = {"nudges_shown": _mem.nudges, "breaks_taken": _mem.breaks}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    return path


def card_action(what: str) -> None:
    """The two buttons on the break card (the daemon routes posture_snooze and posture_done here)."""
    coach = _current["coach"]
    if what == "posture_snooze":
        if coach is not None and coach.running:
            coach.snooze(DEFAULT_SNOOZE_S)
    elif what == "posture_done":
        if coach is not None:
            coach.done()
        else:
            _mem.roll(_day())
            _mem.breaks += 1


OFF_TEXT = "Posture coach is off. Say start posture coach to begin."


def run(ctx, text: str) -> Result:
    t = (text or "").strip()
    coach = _current["coach"]
    live = coach if coach is not None and coach.running else None

    def reply(msg: str, ok: bool = True) -> Result:
        ctx.say(msg)
        return Result(ok=ok, text=msg)

    if STOP_RE.match(t):
        if live is None:
            return reply(OFF_TEXT)
        live.stop()
        return reply("Posture coach is off.")
    if STATUS_RE.match(t):
        msg = live.status_text() if live else OFF_TEXT
        ctx.card({"type": "info", "icon": "self_improvement", "title": "Posture coach", "text": msg})
        return reply(msg)
    if SNOOZE_RE.match(t):
        if live is None:
            return reply(OFF_TEXT)
        secs = parse_snooze(t)
        live.snooze(secs)
        return reply(f"Breaks are snoozed for {int(round(secs / 60))} min.")
    if RESET_RE.match(t):
        reset_settings()
        return reply("Posture reminders are back to the recommended timing: at most every 30 minutes, "
                     "after 3 minutes of leaning, with an eye break every 20 minutes.")
    if FREQ_RE.match(t):
        mins = parse_frequency(t)
        try:
            v = set_setting("posture_gap_min", mins)
        except ValueError as e:
            return reply(f"I can set posture reminders to at most one every 5 minutes to 4 hours. {e}", False)
        return reply(f"Posture reminders: at most one every {v['posture_gap_min']} min.")
    if SAVE_RE.match(t):
        save_stats()
        return reply(f"Saved today's totals: {_mem.nudges} nudges shown, {_mem.breaks} breaks taken.")
    m = VOICE_RE.match(t)
    if m:
        _mem.voice = (m.group("a") or m.group("b")).lower() == "on"
        return reply("Break reminders will be spoken too." if _mem.voice else "Break reminders will only show as a card.")
    if CALIBRATE_RE.match(t):
        c = live or Coach(ctx)
        ctx.say("Sit the way you want to for three seconds.")
        ok = c.calibrate()
        return reply("Done. I will use your own sitting position from now on. Only three numbers were kept." if ok else
                     "I could not see you clearly. Sit in view of the camera and say calibrate posture again.", ok)
    if START_RE.match(t):
        if live is not None:
            return reply("Posture coach is already on.")
        c = Coach(ctx)
        c.start()
        _current["coach"] = c
        return reply("Posture coach on.")
    return Result(ok=False, text="")


def _reset_for_tests() -> None:
    coach = _current["coach"]
    if coach is not None:
        coach.stop()
    _current["coach"] = None
    _mem.__init__()


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Posture coach", icon="self_improvement", default_fps=SAMPLE_FPS, phrases=PHRASES,
    needs_vision=False, cloud_capable=False, run=run, open_phrases=OPEN_PHRASES,
    description="Looks at you every couple of seconds, on this computer only, and suggests a break when you have been "
                "leaning or close to the screen for a while. Keeps no pictures and no history.")
register_feature(SPEC)
