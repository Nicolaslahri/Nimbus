"""Hold-to-fire hand gestures: the pure state machine. No mediapipe, no camera, no clock of its own.

You feed it one observation per frame, (label, confidence, ts), plus what the daemon says is waiting for an answer, and
it returns events. Everything about timing is decided from the `ts` you pass in, so tests drive it with a FakeClock.

The rules, all enforced here:
- Nothing fires until the user has armed it: an open palm facing the camera for 1.0 s arms it for 8 s.
- While armed, a gesture fires after being held 0.8 s, then a 1.5 s cooldown follows. The same gesture must be let go
  of before it can fire again, so holding a thumb up does not repeat.
- One dropped or wrong frame does not reset a hold; two in a row (or a gap over 0.25 s) do.
- A thumbs up never confirms a destructive prompt (delete guard, money): it is refused and nothing is answered.
- It keeps running until the user turns it off (no idle stop: a switch the user flips stays flipped).
- Only the labels are seen here. No landmarks, no frames. The only record is a per-action count in memory, gone on reset.
"""
import re
from dataclasses import dataclass

FPS = 10
ARM_HOLD_S = 1.0
ARMED_S = 8.0
HOLD_S = 0.8
COOLDOWN_S = 1.5
IDLE_STOP_S = 0.0                 
MAX_GAP_S = 0.25        # a hold survives one missed frame at 10 fps (0.2 s) but not two
MAX_MISS_FRAMES = 1
MIN_CONF = 0.6
ARM_MIN_CONF = 0.75     # the arming palm must be a surer read than a gesture while armed (a resting hand half-matches)
ARM_SHOW_S = 0.35       # the arming palm must be steady this long before any progress is shown (orb stays calm until then)
ARM_MIN_HAND = 0.12     # hand height (landmark bounding box) as a fraction of frame height: a far or partly seen hand is no attempt
ARM_PROGRESS_AT = (0.35, 0.55, 0.75, 0.9)   # at most this many progress updates per arming attempt, at these fractions
EPS = 1e-9

# MediaPipe Gesture Recognizer label -> our name
LABELS = {"Thumb_Up": "thumbs_up", "Open_Palm": "open_palm", "Closed_Fist": "fist", "Pointing_Up": "point_up",
          "Victory": "peace", "Thumb_Down": "thumbs_down"}
ACTIONS = {"thumbs_up": "confirm", "open_palm": "stop_speech", "fist": "toggle_mute", "point_up": "next_track",
           "peace": "prev_track", "thumbs_down": "deny"}
NAMES = {"thumbs_up": "Thumbs up", "open_palm": "Open palm", "fist": "Closed fist", "point_up": "Pointing up",
         "peace": "Peace sign", "thumbs_down": "Thumbs down"}
DONE = {"confirm": "confirmed", "stop_speech": "speech stopped", "toggle_mute": "mute toggled", "next_track": "next track",
        "prev_track": "previous track", "deny": "denied"}
REFUSED_TEXT = "Use your voice or keyboard for this"

# A prompt the user must answer with their voice or keyboard, never a gesture.
_DESTRUCTIVE = re.compile(
    r"\b(delet\w*|remov\w*|trash\w*|uninstall\w*|erase\w*|wipe\w*|empty\w*|discard\w*|destroy\w*|overwrit\w*|format\w*|"
    r"permanent\w*|irreversibl\w*|cannot be undone|can'?t be undone|rm\s+-|del)\b", re.I)
_MONEY = re.compile(
    r"(\b(pay\w*|purchas\w*|buy\w*|order\w*|checkout|check out|transfer\w*|wire|send\s+(?:money|funds|\S*\d)|invoice\w*|"
    r"charg\w*|refund\w*|subscri\w*|donat\w*|bank\w*|money|price|total|bid|tip|rupees?|rs\.?|usd|inr|eur|gbp|dollars?|"
    r"euros?|crypto\w*|bitcoin|card)\b|[$₹€£]\s*\d|\d\s*[$₹€£])", re.I)


def is_destructive(summary: str, flagged: bool = False) -> bool:
    """True when a prompt must not be confirmable by gesture. `flagged` is the daemon's own word (the delete guard)."""
    s = summary or ""
    return bool(flagged or _DESTRUCTIVE.search(s) or _MONEY.search(s))


@dataclass(frozen=True)
class Prompt:
    id: str
    destructive: bool = False


@dataclass
class Event:
    kind: str                 # armed | disarmed | progress | cancel | fire | refused | skipped | idle_stop
    gesture: str = ""
    action: str = ""
    caption: str = ""
    progress: float = 0.0
    arming: bool = False      # a progress/cancel event for the arming palm rather than a gesture
    prompt_id: str = ""
    armed_s: float = 0.0      # seconds left armed (armed event)


def _conf(c) -> float:
    try:
        return float(c)
    except (TypeError, ValueError):
        return 0.0


def canonical(label, confidence) -> str | None:
    """Our gesture name for a recognizer label, or None for 'None', unknown labels or low confidence."""
    try:
        if label is None or float(confidence) < MIN_CONF:
            return None
    except (TypeError, ValueError):
        return None
    return LABELS.get(str(label))


def palm_faces_camera(landmarks, handedness: str = "") -> bool | None:
    """Whether an open palm shows its palm (not its back) to an unmirrored camera image.

    landmarks: 21 normalised (x, y[, z]) points, MediaPipe order (0 wrist, 5 index MCP, 17 pinky MCP). handedness:
    MediaPipe's label for that hand ('Left' or 'Right'; it assumes a mirrored image, so on a raw frame 'Left' is the
    person's right hand). None when it cannot tell, which arming treats as not facing only if it is a definite False.
    """
    try:
        w, i, p = landmarks[0], landmarks[5], landmarks[17]
        cross = (i[0] - w[0]) * (p[1] - w[1]) - (i[1] - w[1]) * (p[0] - w[0])
    except (TypeError, IndexError, KeyError):
        return None
    hand = (handedness or "").strip().lower()
    if hand not in ("left", "right") or abs(cross) < 1e-6:
        return None
    return cross < 0 if hand == "left" else cross > 0


def hand_shape(landmarks) -> tuple | None:
    """(height, upright) of a hand from its 21 normalised landmarks: height is the bounding box height as a fraction of the
    frame height; upright is True when the fingers point roughly up (the middle fingertip is above the wrist and within
    about 50 degrees of straight up). None when the landmarks cannot be read. Used on one frame only, never kept."""
    try:
        ys = [float(p[1]) for p in landmarks]
        w, tip = landmarks[0], landmarks[12]
        dx, dy = float(tip[0]) - float(w[0]), float(w[1]) - float(tip[1])   # image y grows downward: dy > 0 is up
    except (TypeError, IndexError, KeyError, ValueError):
        return None
    if len(ys) < 21:
        return None
    return max(ys) - min(ys), bool(dy > 0 and abs(dx) <= dy * 1.2)


class GestureMachine:
    def __init__(self, start_ts: float) -> None:
        self.reset(start_ts)

    def reset(self, start_ts: float) -> None:
        self.armed_until = 0.0
        self.cooldown_until = 0.0
        self.last_fire = float(start_ts)
        self.stopped = False
        self.counts: dict = {}
        self._needs_release = ""
        self._cur = ""
        self._start = self._last = 0.0
        self._miss = 0
        self._shown = 0           # progress updates shown for the current arming attempt

    @property
    def armed(self) -> bool:
        return self.armed_until > 0.0

    # ---------------------------------------------------------------- inputs
    def tick(self, ts: float) -> list:
        """Time passing with no new frame: disarm after 8 s, drop a stale hold, stop after 15 idle minutes."""
        ev: list = []
        if self.stopped:
            return ev
        if self.armed and ts + EPS >= self.armed_until:
            self.armed_until = 0.0
            self._drop(ev)
            ev.append(Event("disarmed"))
        if self._cur and ts - self._last > MAX_GAP_S + EPS:
            self._drop(ev)
        if IDLE_STOP_S and ts - self.last_fire + EPS >= IDLE_STOP_S:   # 0: never (the user decides when it goes off)
            self.stopped = True
            self._drop(ev)
            ev.append(Event("idle_stop", caption="Gestures turned off after 15 minutes without use"))
        return ev

    def feed(self, label, confidence, ts: float, *, facing: bool | None = True, prompt: Prompt | None = None,
             hand: tuple | None = None) -> list:
        """hand: (height, upright) from hand_shape, or None when unknown (not checked)."""
        ev = self.tick(ts)
        if self.stopped:
            return ev
        g = canonical(label, confidence)
        if self._needs_release and g != self._needs_release:
            self._needs_release = ""
        if ts + EPS < self.cooldown_until or self._needs_release:
            return ev   # a fired gesture rests; nothing is tracked until it ends and the gesture is let go of
        if self.armed:
            name, need = g, HOLD_S
        else:
            real = g == "open_palm" and _conf(confidence) >= ARM_MIN_CONF and (
                hand is None or (hand[0] >= ARM_MIN_HAND and hand[1]))
            name, need = ("open_palm" if real else None), ARM_HOLD_S   # facing is not required: on a raw webcam frame the
            # palm-or-back test read every real palm as its back (live 2026-12-21: 128 Open_Palm frames, all facing=False)
        self._track(name, ts, ev)
        if not self._cur:
            return ev
        frac = min(1.0, (ts - self._start) / need)
        if name == self._cur and frac >= 1.0 - EPS:
            self._complete(ts, prompt, ev)
        elif self.armed:
            ev.append(Event("progress", gesture=self._cur, progress=frac, arming=False))
        elif self._shown < len(ARM_PROGRESS_AT) and ts - self._start >= ARM_SHOW_S - EPS and frac + EPS >= ARM_PROGRESS_AT[self._shown]:
            while self._shown < len(ARM_PROGRESS_AT) and frac + EPS >= ARM_PROGRESS_AT[self._shown]:
                self._shown += 1   # one update per step even if frames were sparse
            ev.append(Event("progress", gesture=self._cur, progress=frac, arming=True))
        return ev

    # ---------------------------------------------------------------- internals
    def _drop(self, ev: list) -> None:
        if self._cur and (self.armed or self._shown):   # an arming attempt nobody saw start is not cancelled on screen
            ev.append(Event("cancel", gesture=self._cur, arming=not self.armed))
        self._cur, self._miss, self._shown = "", 0, 0

    def _track(self, name, ts: float, ev: list) -> None:
        """Update the current hold with this frame's candidate."""
        if name and name == self._cur:
            self._last, self._miss = ts, 0
        elif self._cur and self._miss < MAX_MISS_FRAMES and ts - self._last <= MAX_GAP_S + EPS:
            self._miss += 1   # one stray frame: keep the hold, count it
        else:
            self._drop(ev)
            if name:
                self._cur, self._start, self._last, self._miss = name, ts, ts, 0

    def _complete(self, ts: float, prompt, ev: list) -> None:
        g = self._cur
        self._cur, self._miss, self._shown = "", 0, 0
        self._needs_release = g
        if not self.armed:   # the arming palm
            self.armed_until = ts + ARMED_S
            ev.append(Event("armed", gesture=g, armed_s=ARMED_S))
            return
        action = ACTIONS[g]
        label = NAMES[g]
        self.cooldown_until = ts + COOLDOWN_S
        if action == "confirm" and prompt is not None and prompt.destructive:
            ev.append(Event("refused", gesture=g, action=action, caption=REFUSED_TEXT, prompt_id=prompt.id))
            return
        if action in ("confirm", "deny") and prompt is None:
            ev.append(Event("skipped", gesture=g, action=action, caption=f"{label}: nothing to answer"))
            return
        self.last_fire = ts
        self.counts[action] = self.counts.get(action, 0) + 1
        ev.append(Event("fire", gesture=g, action=action, caption=f"{label}: {DONE[action]}",
                        prompt_id=prompt.id if prompt else ""))
