"""What the bar needs to always show what Nimbus is doing: run ids and sequence numbers on every event, the 5 s
heartbeat, plain-words failures (one sentence that names the cause and offers one fix), model names, the confirm
and stop vocabulary, and the debounce for connection flaps. No UI and no I/O beyond the sink it is given and the
small state file; nimbusd.py wires it in, tests drive it with fake clocks.

Rules this module enforces (see the feedback design doc, section 1):
- raw exception text never reaches the screen: explain() returns a sentence, the raw text stays in the log;
- a user stop is not a failure;
- a tick (verified) is only claimed when the daemon actually checked."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

BEAT_S = 5.0           # a live run says it is alive this often
CONN_HOLD_S = 3.0      # a connection change must hold this long before it is reported
CONFIRM_S = 60         # how long a question waits for the user
UNDO_MIN = 15          # minutes an undo stays on offer
LEAD_MS = 350          # the target is shown this long before the action fires

FIXES = {"retry": "Try again", "open_settings": "Open settings", "reconnect_browser": "Reconnect browser",
         "take_over": "Take over", "show_log": "Show log", "dismiss": "Dismiss"}

IGNORE_TEXT = {"tv_audio": "TV audio", "not_for_me": "Not for me", "too_short": "Too short",
               "noise": "Background noise", "hint_word": "Background noise", "filler": "Just a sound"}


def ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------- model names

def model_label(model: str = "", name: str = "") -> str:
    """The model as a person says it: claude-sonnet-5-5 -> Sonnet 5.5, cli:codex -> Codex, an API provider's name."""
    if name:
        return name
    m = (model or "").strip()
    if not m:
        return "The model"
    low = m.lower()
    hit = re.search(r"(opus|sonnet|haiku)[-_ ]?(\d+)(?:[-_.](\d+))?", low)
    if hit:
        fam, major, minor = hit.groups()
        return f"{fam.capitalize()} {major}" + (f".{minor}" if minor and len(minor) < 3 else "")
    hit = re.search(r"claude[-_ ](\d+)(?:[-_.](\d+))?[-_ ](opus|sonnet|haiku)", low)
    if hit:
        major, minor, fam = hit.groups()
        return f"{fam.capitalize()} {major}" + (f".{minor}" if minor and len(minor) < 3 else "")
    if ":" in m:  # cli:codex, api:openai/gpt-5
        tail = m.split(":", 1)[1].split("/")[-1]
        return tail[:1].upper() + tail[1:] if tail else m
    return m[:1].upper() + m[1:]


# ---------------------------------------------------------------- plain words for failures

def _fix(fid: str | None) -> dict | None:
    return {"id": fid, "label": FIXES[fid]} if fid else None


# (pattern on the raw text, source, sentence (format fields: model, port, n, label), fix id)
_RULES: list[tuple[str, str, str, str | None]] = [
    (r"did not answer with an action plan|not valid|could not (?:be )?parse|invalid (?:json|reply)", "model",
     "The model kept sending an answer Nimbus could not read.", "retry"),
    (r"did not answer in|timed? ?out|timeout", "model", "{model} did not answer in time.", "retry"),
    (r"same click|did nothing|scope guard|no visible change", "screen",
     "The same click did nothing three times, so Nimbus stopped.", "take_over"),
    (r"address already in use|port \d+|errno 98|errno 10048", "app", "Port {port} is in use by another program.",
     "open_settings"),
    (r"microphone|mic failed|parec|no input device", "mic", "Nimbus can't reach the microphone.", "open_settings"),
    (r"speech model", "voice", "The speech model could not start.", "show_log"),
    (r"bridge|extension|websocket|not connected|browser connection", "bridge", "The browser connection dropped.",
     "reconnect_browser"),
    (r"gave up after (\d+) turns", "model", "Nimbus tried {n} steps and could not finish.", "retry"),
    (r"already busy", "app", "Nimbus is still working on the last request.", None),
    (r"no chrome|no browser|could not open the browser", "browser", "Nimbus could not find a browser to open.",
     "open_settings"),
]

GENERIC = "Something went wrong, so Nimbus could not finish that."


def explain(raw, source: str = "", model: str = "", port=None, label: str = "") -> dict:
    """{source, reason, fix} for a failure: one sentence naming what failed and one fix button. `raw` (an exception
    or text) is only used to choose the sentence; the caller logs it, the screen never gets it."""
    text = str(raw or "")
    if source == "schedule":
        what = f"Your {label} job" if label else "Your scheduled job"
        return {"source": "schedule", "reason": f"{what} could not run.", "fix": _fix("retry")}
    for pat, src, sentence, fid in _RULES:
        m = re.search(pat, text, re.I)
        if not m:
            continue
        if src == "app" and "{port}" in sentence and port is None:
            pm = re.search(r"port (\d+)", text, re.I)
            port = pm.group(1) if pm else "8777"
        n = m.group(1) if m.groups() else ""
        return {"source": source or src, "fix": _fix(fid),
                "reason": sentence.format(model=model_label(model), port=port, n=n)}
    return {"source": source or "unknown", "reason": GENERIC, "fix": _fix("retry")}


CONFIRM_TIMEOUT = "You did not answer in time, so Nimbus did not do it."
CONFIRM_DENIED = "You said no, so Nimbus did not do it."


def stop_reason(why: str) -> str:
    """The words for why a run was stopped by the user: shown after `Stopped`."""
    w = (why or "").lower()
    if "stop" in w and "you" in w:
        return "you said stop"
    if "esc" in w:
        return "Esc pressed twice"
    return "stopped"


def is_user_stop(why: str) -> bool:
    return bool(re.search(r"you said stop|esc pressed|^stopped$|bar closed|takeover|take over", (why or ""), re.I))


IRREVERSIBLE = re.compile(r"\b(?:delete|remove|erase|send|post|publish|pay|buy|purchase|submit|empty|format|wipe|"
                          r"overwrite|uninstall|shut ?down|reboot|transfer)\b", re.I)


def intent_tone(summary: str) -> tuple[bool, str]:
    """(irreversible, tone) for the question a confirm asks: danger for what cannot be taken back, amber otherwise."""
    irr = bool(IRREVERSIBLE.search(summary or ""))
    return irr, "danger" if irr else "amber"


# ---------------------------------------------------------------- stamping and heartbeat

class Feedback:
    """The one place that knows the current run. emit() in nimbusd.py calls stamp() for every line it writes;
    beat() runs while a request is live."""

    def __init__(self, sink=None, beat_s: float = BEAT_S) -> None:
        self.sink = sink              # sink(ev, data): nimbusd.emit; used for beat
        self.beat_s = beat_s
        self.run = ""                 # id of the live run, "" between requests
        self.seq = 0
        self.level = "normal"         # quiet | normal | detailed (the bar's Feedback setting)
        self.lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_beat = 0.0
        self._tl = threading.local()  # the run a task thread speaks for (bind/unbind)

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:8]

    def begin(self, run: str = "") -> str:
        """Start a run (a request). Returns its id. The heartbeat starts with it."""
        with self.lock:
            self.run = run or self.new_id()
            self._last_beat = time.monotonic()
            started = self._thread is not None
        if not started and self.sink is not None:
            self._thread = threading.Thread(target=self._beat_loop, daemon=True, name="feedback-beat")
            self._thread.start()
        return self.run

    def end(self, run: str = "") -> None:
        with self.lock:
            if not run or run == self.run:
                self.run = ""

    def bind(self, run: str) -> None:
        """This thread speaks for `run` from now on: what it says, shows or asks carries that id even after a newer request
        began, so the bar can tell a late line of an older run from the newest command's own."""
        self._tl.run = run or ""

    def unbind(self) -> None:
        self._tl.run = ""

    @property
    def live(self) -> bool:
        return bool(self.run)

    def stamp(self, ev: str, data) -> dict:
        """The line for stdout: {"ev", "data", "run", "seq"}; a dict payload carries run and seq as well, and an
        explicit data["run"] wins (a refused request has its own id). Call under the output lock so the order of
        seq is the order of the lines."""
        with self.lock:
            self.seq += 1
            seq = self.seq
            if isinstance(data, dict) and data.get("run") is not None:
                run = data.get("run")
            else:
                run = getattr(self._tl, "run", "") or self.run   # a bound task thread keeps its own run; any other thread: the live one
        if isinstance(data, dict):
            data = {**data, "run": run, "seq": seq}
        return {"ev": ev, "data": data, "run": run, "seq": seq}

    def _beat_loop(self) -> None:
        tick = min(0.25, self.beat_s / 4)
        while True:
            time.sleep(tick)
            with self.lock:
                run, due = self.run, time.monotonic() - self._last_beat >= self.beat_s
                if run and due:
                    self._last_beat = time.monotonic()
            if run and due and self.sink is not None:
                try:
                    self.sink("beat", {"run": run, "t": ms()})
                except Exception:  # noqa: BLE001
                    pass


# ---------------------------------------------------------------- connection flaps

class Debounce:
    """A value is reported only after it has held for `hold` seconds; a flap inside that time is silent."""

    def __init__(self, initial=None, hold: float = CONN_HOLD_S, clock=time.monotonic) -> None:
        self.shown, self.cand, self.since = initial, initial, clock()
        self.hold, self.clock = hold, clock

    def feed(self, value):
        """Returns the new value once it is stable and different from what was last reported, else None."""
        now = self.clock()
        if value != self.cand:
            self.cand, self.since = value, now
        if self.cand != self.shown and now - self.since >= self.hold:
            self.shown = self.cand
            return self.cand
        return None


def conn_state(up: bool, ever_up: bool, port_error: str, down_for: float, restarted: bool = False) -> str:
    """The browser bridge as one word: ok | reconnecting | port_busy | restarted | down.
    Not connected before it ever was is not a fault (the extension may simply not be installed): that is `ok`."""
    if port_error:
        return "port_busy"
    if up:
        return "ok"
    if restarted:  # the daemon came back and the extension has not found it yet
        return "restarted"
    if not ever_up:
        return "ok"
    return "reconnecting" if down_for < 60 else "down"


RECONNECT_NO_EXT = ("Nimbus can't reach the browser extension from here. Click the Nimbus Hands icon in the browser toolbar "
                    "once and it reconnects.")


def reconnect_result(asked: int) -> tuple[bool, str]:
    """(ok, plain) for the Reconnect browser fix. asked = extensions the daemon could poke. With none connected the daemon
    cannot make the extension reconnect, so it says what to do instead of claiming it is reconnecting."""
    if asked > 0:
        return True, "Reconnecting the browser."
    return False, RECONNECT_NO_EXT


def conn_event(state: str, since: int, port: str = "") -> dict:
    fix = {"reconnecting": "reconnect_browser", "down": "reconnect_browser", "port_busy": "open_settings"}.get(state)
    detail = "Browser bridge" + (f"  ·  port {port}" if state == "port_busy" and port else "")
    return {"state": state, "since": since, "detail": detail, "fix": _fix(fix)}


# ---------------------------------------------------------------- did the daemon just restart

def startup_info(path: str) -> tuple[bool, list[str]]:
    """(restarted, what was lost) from the state file the previous process left. A normal quit leaves clean=true;
    a crash or kill leaves clean=false and the list of what it was in the middle of."""
    try:
        old = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return False, []
    if old.get("clean") and old.get("reason") != "update":
        return False, []
    return True, [] if old.get("clean") else [str(x) for x in old.get("lost", [])][:4]


def mark_state(path: str, clean: bool, lost: list[str] | None = None, reason: str = "") -> None:
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"clean": clean, "lost": lost or [], "reason": reason, "pid": os.getpid(), "at": ms()}, f)
        os.replace(tmp, path)
    except OSError:
        pass
