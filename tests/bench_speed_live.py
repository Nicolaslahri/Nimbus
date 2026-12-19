"""Offline speed benchmark for the instant commands and the model tier (no daemon, no bar, no network, no real input).

    python3 tests/bench_speed_live.py            # prints the per-phrase table, exit 1 on a failed check or a blown budget
    python3 tests/bench_speed_live.py --json out.json --runs 40
    python3 -m unittest tests.test_speed_live_bench

Everything below the daemon is mocked: subprocess (wpctl, ydotool, hyprctl, wl-paste ...), the network, the app list and
the screenshot. The same phrases go through Task.go, so the numbers cover fast_path plus run_actions, and the checks say
what must NOT happen (model call, screenshot, "Clear drawing" step, command run for a read-only question ...).

Each case names the fixes it needs (`needs=("volume_get",)`). A case whose fix is not in the tree yet is skipped with a
message instead of failing, so this file can land before the fixes do and starts guarding each one as it arrives.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import types
from dataclasses import dataclass, field
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NIMBUS_TEST"] = "1"
_TMP = tempfile.mkdtemp(prefix="nimbus-bench-")
os.environ.setdefault("NIMBUS_LOG", os.path.join(_TMP, "nimbus.log"))

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
BUDGETS_FILE = os.path.join(os.path.dirname(__file__), "fixtures", "speed_live_budgets.json")

import desktop  # noqa: E402
import nimbusd  # noqa: E402
import quick  # noqa: E402

REAL_RUN = subprocess.run


def _fake_jpeg() -> str:
    import base64
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1600, 900), (40, 60, 90)).save(buf, "JPEG", quality=60)
    return base64.b64encode(buf.getvalue()).decode()


FAKE_SHOT = _fake_jpeg()
TEST_PLACE = {"name": "Testville", "lat": 28.58, "lon": 77.33}


# ---------------------------------------------------------------- which fixes are in this tree

def _module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _fast(text: str, **kw):
    """fast_path with everything mocked (the same rig as a task): its answer, or None."""
    with Rig() as rig:
        return nimbusd.fast_path(text, rig.d.bridge, ctx=nimbusd.ScreenCtx(), **kw)


def _src(name: str) -> str:
    try:
        return open(os.path.join(ROOT, name), encoding="utf-8").read()
    except OSError:
        return ""


def _wired(module: str) -> bool:
    """The module exists AND nimbusd imports it: a file nobody calls yet does not count as the fix being in."""
    return _module(module) and bool(__import__("re").search(rf"^\s*(?:import {module}\b|from {module} import)", _src("nimbusd.py"), __import__("re").M))


def have(feature: str) -> bool:
    """Is this fix in the tree and hooked in? Probes the code, never the phrases' results, so a regression fails loudly."""
    import re
    if feature in ("instant_cmds", "screen_gate", "where_is", "vision_answer"):
        return _wired(feature)
    if feature == "volume_get":
        return _wired("instant_cmds") and "def read_volume" in _src("instant_cmds.py") and "VOL_GET" in _src("instant_cmds.py")
    if feature == "weather_cache":
        return hasattr(quick, "prefetch_weather")
    if feature == "stream_say":
        return _wired("vision_answer") and "_on_partial" in _src("nimbusd.py")
    return False


# ---------------------------------------------------------------- the rig: a fake daemon and a fake machine

class _Proc:
    def __init__(self, cmd, out="", rc=0):
        self.args, self.returncode, self.stdout, self.stderr = cmd, rc, out, ""
        self.pid = 4242
        self.stdin = self.stdout_ = None

    def communicate(self, *a, **k):
        return self.stdout, ""

    def wait(self, *a, **k):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        pass

    terminate = kill

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_output(cmd) -> str:
    c = " ".join(map(str, cmd)) if isinstance(cmd, (list, tuple)) else str(cmd)
    if "wpctl get-volume" in c:
        return "Volume: 0.55\n"
    if "pactl get-sink-volume" in c:
        return "Volume: front-left: 36044 /  55% / -15.20 dB\n"
    if "hyprctl" in c and "cursorpos" in c:
        return '{"x": 10, "y": 10}'
    if "hyprctl" in c:
        return "[]"
    return ""


class Rig:
    """A fake daemon plus a fake machine. Records every command, network call, screenshot and event."""

    def __init__(self, brain=None, answerer=None, overlay: bool = False, bridge_up: bool = False):
        self.cmds: list[str] = []
        self.net: list[str] = []
        self.events: list[tuple[float, str, object]] = []
        self.brain, self.answerer = brain, answerer
        self.d = mock.MagicMock()
        self.d.bridge.up = bridge_up
        self.d.bridge.has_window = bridge_up
        self.d.bridge.call.return_value = {}
        self.d.pending = None
        self.d.overlay_until = time.time() + 60 if overlay else 0
        self.d.overlay = []
        self.d.last_app, self.d.last_task_end = "", 0
        self.d.history = []
        self.d.cfg = {"model": "claude-sonnet-5-5", "max_turns": 2, "takeover": False}
        self.d.screen.shot.return_value = FAKE_SHOT
        self.d.screen.to_image.return_value = {"x": 10, "y": 10}
        self.d.screen.boxes.return_value = []
        for fn in ("draw", "edit", "step", "clear"):
            getattr(self.d.draw, fn).return_value = {"ok": True}
        self.d.draw.open.return_value = overlay  # the engine says whether something is on screen
        self.d.draw.context.return_value = []
        self.d.region_engine.return_value.handle_text.return_value = False  # a bare MagicMock is truthy and would end the task
        self.d.offline_gate.return_value = False  # the daemon is online in the benchmark
        self.d.take_brain.side_effect = lambda model: self.brain or _NoBrain()
        self.d.take_answerer.side_effect = lambda model: self.answerer or _NoBrain()
        self._stack = contextlib.ExitStack()

    # -- patches
    def _record(self, cmd, *a, **k):
        self.cmds.append(" ".join(map(str, cmd)) if isinstance(cmd, (list, tuple)) else str(cmd))
        return cmd

    def _fake_run(self, cmd, *a, **k):
        self._record(cmd)
        out = _fake_output(cmd)
        return subprocess.CompletedProcess(cmd, 0, out if k.get("text") or k.get("universal_newlines") else out.encode(), "" if k.get("text") else b"")

    def _fake_popen(self, cmd, *a, **k):
        self._record(cmd)
        return _Proc(cmd, _fake_output(cmd))

    def _fake_check_output(self, cmd, *a, **k):
        self._record(cmd)
        out = _fake_output(cmd)
        return out if k.get("text") or k.get("universal_newlines") else out.encode()

    def _fake_urlopen(self, req, *a, **k):
        self.net.append(getattr(req, "full_url", str(req)))
        raise OSError("network is off in the benchmark")

    def _hypr(self, what, *a, **k):
        return {"x": 10, "y": 10} if what == "cursorpos" else []

    def __enter__(self) -> "Rig":
        s = self._stack
        s.enter_context(mock.patch.object(subprocess, "run", self._fake_run))
        s.enter_context(mock.patch.object(subprocess, "Popen", self._fake_popen))
        s.enter_context(mock.patch.object(subprocess, "check_output", self._fake_check_output))
        s.enter_context(mock.patch.object(subprocess, "call", lambda cmd, *a, **k: self._record(cmd) and 0))
        s.enter_context(mock.patch.object(subprocess, "check_call", lambda cmd, *a, **k: self._record(cmd) and 0))
        s.enter_context(mock.patch("urllib.request.urlopen", self._fake_urlopen))
        s.enter_context(mock.patch("shutil.which", lambda name, *a, **k: None if name in ("firefox", "wpctl-missing") else f"/usr/bin/{name}"))
        s.enter_context(mock.patch.object(desktop, "desktop_apps", lambda: [("org.kde.dolphin", ["dolphin", "files"]),
                                                                           ("google-chrome", ["google chrome", "chrome"])]))
        s.enter_context(mock.patch.object(nimbusd, "make_brain", lambda cfg, model, screen, system=None: self.brain or _NoBrain()))
        if "vision_answer" in sys.modules:
            s.enter_context(mock.patch.object(sys.modules["vision_answer"], "_spare", {}, create=True))
        s.enter_context(mock.patch.object(nimbusd, "hypr", self._hypr))
        s.enter_context(mock.patch.object(nimbusd, "emit", self._emit))
        s.enter_context(mock.patch.object(nimbusd.memory, "for_model", lambda *a, **k: ""))
        s.enter_context(mock.patch.object(nimbusd.Task, "settle", lambda self, cap=2.5: None))
        s.enter_context(mock.patch.object(nimbusd.Task, "follow_monitor", lambda self, turn: ""))
        s.enter_context(mock.patch.object(nimbusd.Task, "other_monitors", lambda self: []))
        s.enter_context(mock.patch.object(nimbusd.Task, "page_note", lambda self, windows: None))
        # the after-action check polls the (mocked, never-changing) browser for up to ~2 s; that is not what is measured here
        s.enter_context(mock.patch.object(nimbusd.Task, "verified", lambda self, a, before, exp: None))
        s.enter_context(mock.patch.object(nimbusd, "media_window", lambda *a, **k: {}))
        s.enter_context(mock.patch.object(nimbusd, "primary_selection", lambda *a, **k: ""))
        # the weather and the place must never come from (or be written to) the user's real files or the network
        s.enter_context(mock.patch.dict(os.environ, {"XDG_CACHE_HOME": _TMP, "XDG_CONFIG_HOME": _TMP}))
        s.enter_context(mock.patch.object(quick, "place_of", lambda name="": dict(TEST_PLACE)))
        s.enter_context(mock.patch.object(quick, "_wx_cache", {}))
        s.enter_context(mock.patch.object(quick, "_WX_FILE", os.path.join(_TMP, "weather.json"), create=True))
        s.enter_context(mock.patch.object(quick, "_wx_loaded", True, create=True))
        return self

    def seed_weather(self) -> None:
        """Fill the forecast cache the way a boot prefetch would: one canned answer through the real fetch code."""
        hours = [f"2026-12-20T{h:02d}:00" for h in range(24)]
        canned = {"current": {"time": "2026-12-20T10:00", "temperature_2m": 21.4, "apparent_temperature": 20.0,
                              "weather_code": 1, "wind_speed_10m": 9.0, "is_day": 1},
                  "hourly": {"time": hours, "temperature_2m": [20.0] * 24, "weather_code": [1] * 24, "is_day": [1] * 24},
                  "daily": {"weather_code": [1, 2, 3], "temperature_2m_max": [24, 25, 26], "temperature_2m_min": [14, 15, 16]}}
        with mock.patch("urllib.request.urlopen", lambda *a, **k: io.BytesIO(json.dumps(canned).encode())):
            quick._wx_fetch(quick._wx_url(dict(TEST_PLACE)))

    def __exit__(self, *exc) -> bool:
        self._stack.close()
        return False

    def _emit(self, ev, data=None):
        self.events.append((time.perf_counter(), ev, data))

    # -- running
    def go(self, text: str) -> "Result":
        task = nimbusd.Task(self.d, text, False)
        self.cmds.clear(), self.net.clear(), self.events.clear()
        self.d.screen.shot.reset_mock()
        self.d.draw.reset_mock()
        t0 = time.perf_counter()
        try:
            task.go("claude-sonnet-5-5")
            err = ""
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
        dt = (time.perf_counter() - t0) * 1000
        feedback = next((t for t, ev, _ in self.events if ev in ("status", "step", "say")), None)
        return Result(text, dt, None if feedback is None else (feedback - t0) * 1000, list(self.events), list(self.cmds),
                      list(self.net), self.d.screen.shot.call_count, err, t0, self.d.draw.clear.call_count)


class _NoBrain:
    """Any model call in an instant case is a failure: record it, then say so loudly."""
    model = "none"
    calls = 0

    def ask(self, *a, **k):
        _NoBrain.calls += 1
        raise AssertionError("the model was called")

    def close(self):
        pass

    def alive(self):
        return True


@dataclass
class Result:
    text: str
    ms: float
    first_ms: float | None
    events: list
    cmds: list
    net: list
    shots: int
    error: str
    t0: float = 0.0
    clears: int = 0

    @property
    def says(self) -> list[str]:
        return [str(d) for _, ev, d in self.events if ev == "say"]

    @property
    def steps(self) -> list[str]:
        return [str((d or {}).get("label", "")) for _, ev, d in self.events if ev == "step"]

    @property
    def exit(self) -> dict:
        return next((d for _, ev, d in reversed(self.events) if ev == "exit"), {})

    @property
    def model_used(self) -> bool:
        return any(ev == "think" for _, ev, _ in self.events) or bool(self.error and "model was called" in self.error)

    def cmd_count(self, word: str) -> int:
        return sum(1 for c in self.cmds if word in c)


# ---------------------------------------------------------------- the cases

def _no_model(r: Result) -> list[str]:
    out = []
    if r.model_used:
        out.append("used the model")
    if r.shots:
        out.append(f"took {r.shots} screenshot(s)")
    if r.error:
        out.append(r.error)
    if r.exit.get("ok") is not True:
        out.append(f"exit not ok: {r.exit}")
    return out


def _no_clear_step(r: Result) -> list[str]:
    return [f"visible step {s!r}" for s in r.steps if "clear" in s.lower()]


def _one_wpctl(word: str):
    def check(r: Result) -> list[str]:
        # the undo journal reads the old volume first (one read-only get-volume); that is not a second action
        n = r.cmd_count("wpctl") - (0 if word == "get-volume" else r.cmd_count("wpctl get-volume"))
        return [] if n == 1 and r.cmd_count(word) == 1 else [f"expected exactly one wpctl {word} command, ran {r.cmds}"]
    return check


def _says(*needles: str):
    def check(r: Result) -> list[str]:
        t = " ".join(r.says).lower()
        return [] if all(n.lower() in t for n in needles) else [f"say {r.says!r} lacks {needles}"]
    return check


def _combine(*checks):
    def check(r: Result) -> list[str]:
        return [m for c in checks for m in c(r)]
    return check


def _zero_commands(r: Result) -> list[str]:
    return [f"ran {r.cmds}"] if r.cmds else []


def _no_network(r: Result) -> list[str]:
    return [f"network call {r.net}"] if r.net else []


def _clears_once(r: Result) -> list[str]:
    return [] if r.clears == 1 else [f"expected one clear of the drawing, got {r.clears}"]


@dataclass
class Case:
    name: str
    phrase: str
    check: object = _no_model
    needs: tuple = ()
    tier: str = "instant"
    kw: dict = field(default_factory=dict)  # Rig options
    setup: str = ""  # a Rig method to call once before the timed runs ("seed_weather")


INSTANT = [
    Case("time", "what time is it", _combine(_no_model, _zero_commands)),
    Case("percent calc", "what is 15 percent of 80", _no_model),
    Case("volume up", "volume up", _combine(_no_model, _one_wpctl("set-volume"))),
    Case("mute", "mute", _combine(_no_model, _one_wpctl("set-mute"))),
    Case("unmute", "unmute", _combine(_no_model, _one_wpctl("set-mute"))),
    Case("volume set (plain)", "set volume to 30", _combine(_no_model, _one_wpctl("30%"))),
    Case("volume set (percent)", "set volume to 30 percent", _combine(_no_model, _one_wpctl("30%")), needs=("instant_cmds",)),
    Case("volume N", "volume 30", _combine(_no_model, _one_wpctl("30%")), needs=("instant_cmds",)),
    Case("N% volume", "30% volume", _combine(_no_model, _one_wpctl("30%")), needs=("instant_cmds",)),
    Case("volume at N", "volume at 30", _combine(_no_model, _one_wpctl("30%")), needs=("instant_cmds",)),
    Case("volume hinglish", "awaaz 30 karo", _combine(_no_model, _one_wpctl("30%")), needs=("instant_cmds",)),
    Case("volume get", "what's my volume", _combine(_no_model, _one_wpctl("get-volume"), _says("55")), needs=("volume_get",)),
    Case("volume get (loud)", "how loud is it", _combine(_no_model, _one_wpctl("get-volume")), needs=("volume_get",)),
    Case("open missing app", "open firefox", _combine(_no_model, _says("not installed")), needs=("instant_cmds",)),
    Case("weather (cached)", "what's the weather", _combine(_no_model, _no_network, _says("Testville")), needs=("weather_cache",), setup="seed_weather"),
    Case("clear drawings (nothing open)", "clear drawings", _combine(_no_model, _no_clear_step), needs=("instant_cmds",)),
    Case("clear drawings (overlay open)", "clear drawings", _combine(_no_model, _clears_once), needs=("instant_cmds",), kw={"overlay": True}),
    Case("open url, no clear step", "open example.com in a new tab", _combine(_no_clear_step), needs=("screen_gate",), kw={"bridge_up": True}),
    Case("go to site, no clear step", "go to wikipedia.org", _combine(_no_clear_step), needs=("screen_gate",), kw={"bridge_up": True}),
]


# ---------------------------------------------------------------- model-tier mock brain

class SlowBrain:
    """A scripted model with artificial latency. `stream_at` seconds into the call it hands the first `say` sentence to
    the streaming hook (when the code under test installs one)."""
    model = "claude-sonnet-5-5"

    def __init__(self, reply: dict, latency: float = 0.3, stream_at: float | None = None):
        self.reply, self.latency, self.stream_at = reply, latency, stream_at
        self.calls, self.t_start, self.t_end = 0, [], []
        self._on_partial = None

    def ask(self, content, on_action=None):
        self.calls += 1
        self.t_start.append(time.perf_counter())
        if self.stream_at is not None and self._on_partial is not None:
            # the reply arrives as raw JSON text in two pieces: the first holds the whole first sentence of "say"
            text = json.dumps(self.reply, ensure_ascii=False)
            cut = text.index(". ") + 2 if ". " in text else len(text) // 2
            time.sleep(self.stream_at)
            self._on_partial(text[:cut])
            time.sleep(max(0.0, self.latency - self.stream_at))
            self._on_partial(text[cut:])
        else:
            time.sleep(self.latency)
        self.t_end.append(time.perf_counter())
        for a in self.reply.get("actions", []):
            if on_action:
                on_action(a)
        return dict(self.reply)

    def close(self):
        pass

    def alive(self):
        return True


def model_feedback_before_reply() -> list[str]:
    """First visible feedback (a status) must arrive before the model returns, and a screen task takes one screenshot."""
    brain = SlowBrain({"say": "Two windows are open.", "done": True, "actions": []}, latency=0.3)
    with Rig(brain=brain, answerer=_Answerer({"needs_screen": True})) as rig:
        r = rig.go("what is on my screen")
        problems = []
        if brain.calls != 1:
            problems.append(f"expected 1 model call, got {brain.calls}")
        if r.first_ms is None or not brain.t_end or r.t0 + r.first_ms / 1000 >= brain.t_end[0]:
            problems.append(f"no feedback before the model returned (first feedback {r.first_ms} ms)")
        if r.shots != 1:
            problems.append(f"expected exactly 1 screenshot for a screen task, got {r.shots}")
        return problems


def model_no_screenshot_for_system_state() -> list[str]:
    brain = SlowBrain({"say": "Battery is at 80 percent.", "done": True, "actions": []}, latency=0.05)
    with Rig(brain=brain, answerer=_Answerer({"needs_screen": True})) as rig:
        r = rig.go("what's my battery level")
        return [f"took {r.shots} screenshot(s) for a system-state question"] if r.shots else []


def model_streams_first_sentence() -> list[str]:
    brain = SlowBrain({"say": "Gmail is open. The rest is a long description.", "done": True, "actions": []},
                      latency=0.6, stream_at=0.1)
    with Rig(brain=brain, answerer=_Answerer({"needs_screen": True})) as rig:
        r = rig.go("what's on my screen")
        first_say = next((t for t, ev, _ in rig.events if ev == "say"), None)
        if first_say is None:
            return ["no say event"]
        if not brain.t_end or first_say >= brain.t_end[0]:
            return ["the first sentence was said only after the model call returned"]
        if len(r.says) != 1 and len({s for s in r.says}) != len(r.says):
            return [f"the answer was said twice: {r.says}"]
        return []


class _Answerer:
    model = "claude-sonnet-5-5"

    def __init__(self, reply):
        self.reply = reply

    def ask(self, *a, **k):
        return dict(self.reply)

    def close(self):
        pass

    def alive(self):
        return True


MODEL_CASES = [
    ("model: feedback before reply, one screenshot", model_feedback_before_reply, ()),
    ("model: no screenshot for system state", model_no_screenshot_for_system_state, ("screen_gate",)),
    ("model: first sentence streamed", model_streams_first_sentence, ("stream_say",)),
]


def label_cases() -> list[tuple[str, list[str], tuple]]:
    """A draw step's label is never empty ('Draw “”')."""
    out = []
    actions = [{"do": "draw", "shapes": [{"shape": "arrow", "at": {"px": [10, 10]}}]},
               {"do": "draw", "at": {"text": "clock"}},
               {"do": "draw", "shape": "text", "text": "Hi"},
               {"do": "draw", "shapes": [{"shape": "circle", "at": {"mark": "m1"}}]}]
    with Rig() as rig:
        task = nimbusd.Task(rig.d, "x", False)
        for a in actions:
            lab = task.label(a)
            bad = [] if lab.strip() and "“”" not in lab and not lab.rstrip().endswith("Draw") else [f"label {lab!r} for {a}"]
            out.append((f"label: {json.dumps(a)[:60]}", bad, ("screen_gate",)))
    return out


# ---------------------------------------------------------------- running everything

@dataclass
class Row:
    name: str
    tier: str
    runs: int
    median_ms: float | None
    max_ms: float | None
    first_ms: float | None
    model: bool
    steps: int
    shots: int
    budget_ms: float | None
    status: str  # PASS | FAIL | SKIP
    notes: list[str]


def load_budgets() -> dict:
    try:
        return json.load(open(BUDGETS_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_instant(c: Case, runs: int, budgets: dict) -> Row:
    missing = [n for n in c.needs if not have(n)]
    budget = budgets.get(c.name, {}).get("budget_ms", budgets.get("_default_instant_ms", 25))
    if missing:
        return Row(c.name, c.tier, 0, None, None, None, False, 0, 0, budget, "SKIP", [f"needs {', '.join(missing)} (not in this tree)"])
    notes: list[str] = []
    times: list[float] = []
    last = None
    with Rig(**c.kw) as rig:
        if c.setup:
            getattr(rig, c.setup)()
        for _ in range(runs + 1):  # the first run warms regexes and imports; it is not timed
            last = rig.go(c.phrase)
            times.append(last.ms)
        notes += last and c.check(last) or []
    times = times[1:]
    med = statistics.median(times)
    limit = 2 * budget
    if med > limit:
        notes.append(f"median {med:.1f} ms is over 2x the budget ({budget} ms)")
    return Row(c.name, c.tier, runs, med, max(times), last.first_ms, last.model_used, len(last.steps), last.shots,
               budget, "FAIL" if notes else "PASS", notes)


def run_checks(runs: int = 20, only: str = "") -> list[Row]:
    budgets = load_budgets()
    rows = [run_instant(c, runs, budgets) for c in INSTANT if only in c.name or only in c.phrase]
    extra = [(n, fn, needs) for n, fn, needs in MODEL_CASES] + [(n, (lambda b=b: b), needs) for n, b, needs in label_cases()]
    for name, fn, needs in extra:
        if only and only not in name:
            continue
        missing = [n for n in needs if not have(n)]
        if missing:
            rows.append(Row(name, "model", 0, None, None, None, False, 0, 0, None, "SKIP", [f"needs {', '.join(missing)} (not in this tree)"]))
            continue
        t = time.perf_counter()
        try:
            problems = fn()
        except Exception as e:  # noqa: BLE001
            problems = [f"{type(e).__name__}: {e}"]
        rows.append(Row(name, "model", 1, (time.perf_counter() - t) * 1000, None, None, True, 0, 0, None,
                        "FAIL" if problems else "PASS", problems))
    return rows


def print_table(rows: list[Row]) -> None:
    w = max(len(r.name) for r in rows)
    print(f"{'case':<{w}}  {'tier':<7} {'median':>8} {'max':>8} {'budget':>7} {'model':>5} {'steps':>5} {'shots':>5}  result")
    for r in rows:
        f = lambda v: "-" if v is None else f"{v:.1f}"  # noqa: E731
        print(f"{r.name:<{w}}  {r.tier:<7} {f(r.median_ms):>8} {f(r.max_ms):>8} {f(r.budget_ms):>7} "
              f"{'yes' if r.model else 'no':>5} {r.steps:>5} {r.shots:>5}  {r.status}")
        for n in r.notes:
            print(f"{'':<{w}}    - {n}")
    fail = sum(r.status == "FAIL" for r in rows)
    skip = sum(r.status == "SKIP" for r in rows)
    print(f"\n{len(rows) - fail - skip} passed, {fail} failed, {skip} skipped (fix not in this tree)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=20, help="timed runs per instant phrase (median is compared with the budget)")
    ap.add_argument("--json", help="write the rows here")
    ap.add_argument("--only", default="", help="only cases whose name or phrase contains this")
    args = ap.parse_args(argv)
    rows = run_checks(args.runs, args.only)
    print_table(rows)
    if args.json:
        json.dump([r.__dict__ for r in rows], open(args.json, "w"), indent=1)
    return 1 if any(r.status == "FAIL" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
