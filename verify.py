"""Did that action do anything, and is the task already finished?

Three small pieces used by Task.run_actions and Task.claude in nimbusd.py:

* expect()/check(): cheap before and after snapshots (frontmost window, window list, browser URL and title,
  a few downscaled pixels of the target region, the focused page element) tell whether an action had any
  visible effect. A miss is fed back to the model as "NO EFFECT: ..." instead of being believed.
* preflight(): before the first action, compares "open X" with what is already on screen.
* Budget: caps the number of actions per task, stops identical actions that change nothing, and refuses
  further actions once the model has confirmed the goal is done.

Everything that touches the desktop is injected (Observer takes plain callables), so the rules are testable
with stubs. Nothing here raises into the caller: a failed snapshot just means "cannot tell" and passes.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Callable

CLICKS = ("click", "web_click")
TYPES = ("type", "web_type")
FOCUSES = ("open", "focus")
# Keys, scrolling, waiting and the like legitimately change nothing visible: never judged.
EXEMPT = ("spot", "key", "scroll", "wheel", "web_scroll", "wait", "move", "hover", "stroke", "volume", "media")
OPEN_WAIT, ACT_WAIT = 2.0, 1.5  # seconds an effect may take to show up
REPEATABLE = ("click", "web_click", "type", "web_type", "open", "focus", "web_go", "drag")  # repeat-checked kinds


@dataclass
class Result:
    ok: bool
    why: str = ""


@dataclass
class Expectation:
    kind: str                 # focus | url | change | type | exempt
    action: dict
    before: dict
    target: str = ""          # focus: what must be in front; type: the text
    wait: float = ACT_WAIT

    @property
    def exempt(self) -> bool:
        return self.kind == "exempt"


# ---------------------------------------------------------------- snapshots

class Observer:
    """Takes snapshots. hypr(name) -> dict/list as Hyprland reports it; grab(geo, factor) -> raw pixels;
    page_state() -> the browser bridge's state dict (url, title, page.elements) or raises."""

    def __init__(self, hypr: Callable, grab: Callable, page_state: Callable | None = None) -> None:
        self.hypr, self.grab, self.page_state = hypr, grab, page_state

    def window_geo(self) -> str | None:
        try:
            w = self.hypr("activewindow")
            return f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}"
        except Exception:  # noqa: BLE001
            return None

    def snap(self, geo: str | None = None, web: bool = False) -> dict:
        s: dict = {"active": None, "windows": None, "url": None, "title": None, "value": None, "pix": None}
        try:
            w = self.hypr("activewindow") or {}
            s["active"] = {"id": w.get("address", ""), "app": w.get("class", ""), "title": w.get("title", "")}
        except Exception:  # noqa: BLE001
            pass
        try:
            s["windows"] = {c["address"]: (c.get("class", ""), c.get("title", ""))
                            for c in self.hypr("clients") if c.get("mapped", True) and not c.get("hidden")}
        except Exception:  # noqa: BLE001
            pass
        if web and self.page_state:
            try:
                st = self.page_state() or {}
                s["url"], s["title"] = st.get("url"), st.get("title")
                for e in (st.get("page") or {}).get("elements", []):
                    if e.get("focused"):
                        s["value"] = str(e.get("value") or "")
                        break
            except Exception:  # noqa: BLE001
                pass
        geo = geo or self.window_geo()
        if geo:
            try:
                s["pix"] = self.grab(geo, 4)
            except Exception:  # noqa: BLE001
                pass
        return s


def pix_changed(a: bytes | None, b: bytes | None, strict: bool = False) -> bool | None:
    """Do two small captures differ? None when one is missing (cannot tell). strict=True counts even a few
    changed samples (typing alters little); otherwise under ~0.5% changed counts as the same."""
    if a is None or b is None:
        return None
    if len(a) != len(b):
        return True
    n = len(a)
    step = 3 if strict else 5
    diff = sum(1 for i in range(64, n, step) if abs(a[i] - b[i]) > 30)
    return diff > (1 if strict else max(6, n // 5 // 200))


# ---------------------------------------------------------------- expectations

def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", s.lower()) if len(w) >= 3]


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def looks_like_url(target: str) -> bool:
    t = target.strip()
    return bool(re.match(r"(?:https?|file)://", t, re.I) or re.fullmatch(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|in|co|ai|app)(?:/\S*)?", t, re.I))


def matches_window(target: str, app: str, title: str = "") -> bool:
    """Is the window (class app, title) the thing `target` names?"""
    c = _compact(target.rsplit("/", 1)[-1] if "/" in target else target)
    if not c:
        return False
    if c in _compact(app) or (len(_compact(app)) >= 3 and _compact(app) in c):
        return True
    ws = _words(target)
    return bool(ws) and all(w in (app + " " + title).lower() for w in ws)


def expect(action: dict, before: dict) -> Expectation:
    do = action.get("do")
    if do == "open" and looks_like_url(str(action.get("target", ""))):
        return Expectation("change", action, before, wait=OPEN_WAIT)
    if do == "open":
        return Expectation("focus", action, before, str(action.get("target", "")), OPEN_WAIT)
    if do == "focus":
        return Expectation("focus", action, before, str(action.get("window", "")), OPEN_WAIT)
    if do in CLICKS or do == "web_go":
        return Expectation("change", action, before)
    if do in TYPES:
        return Expectation("type", action, before, str(action.get("text", "")))
    return Expectation("exempt", action, before)


def kind_of(action: dict) -> str:
    """The kind expect() would give, without a snapshot (so exempt actions skip the snapshot cost)."""
    return expect(action, {}).kind


def _something_changed(b: dict, a: dict, strict: bool = False) -> str | None:
    """The first sign that anything changed, or None."""
    if b.get("active") != a.get("active") and a.get("active") is not None and b.get("active") is not None:
        return "the frontmost window changed"
    if b.get("windows") is not None and a.get("windows") is not None and set(b["windows"]) != set(a["windows"]):
        return "the window list changed"
    if b.get("windows") is not None and a.get("windows") is not None and b["windows"] != a["windows"]:
        return "a window title changed"
    if (b.get("url"), b.get("title")) != (a.get("url"), a.get("title")) and (a.get("url") or a.get("title")):
        return "the page URL or title changed"
    if pix_changed(b.get("pix"), a.get("pix"), strict):
        return "the screen region changed"
    return None


def _opened_window(exp: Expectation, after: dict) -> bool:
    """Did "open <app>" put a window for that app on screen that was not there before? (The front window can still
    differ: a UWP app's frame is not always the foreground window the moment it shows up.)"""
    if str(exp.action.get("do")) != "open":
        return False
    now, was = after.get("windows"), exp.before.get("windows")
    if now is None or was is None:
        return False
    return any(addr not in was and matches_window(exp.target, cls, title) for addr, (cls, title) in now.items())


def check(exp: Expectation, after: dict) -> Result:
    b = exp.before
    if exp.exempt:
        return Result(True)
    if exp.kind == "focus":
        act = after.get("active")
        if act is None:
            return Result(True, "cannot tell")
        if str(exp.action.get("do")) == "focus":
            ok = act["id"] == exp.target
            return Result(ok, "" if ok else f"window {exp.target} is not in front (front is {act['app']}: {act['title'][:50]})")
        ok = matches_window(exp.target, act["app"], act["title"])
        if not ok and _opened_window(exp, after):   # winfix-r5: a Store app (Calculator) opens behind ApplicationFrameHost; it is up even if it is not "active"
            return Result(True)
        return Result(ok, "" if ok else f"{exp.target} is not the frontmost window (front is {act['app']}: {act['title'][:50]})")
    if exp.kind == "type":
        text = exp.target.strip()
        val = after.get("value")
        if val is not None and text and text.lower()[:60] in val.lower():
            return Result(True)
        if _something_changed(b, after, strict=True):
            return Result(True)
        if after.get("pix") is None and val is None:
            return Result(True, "cannot tell")
        return Result(False, "the text did not appear anywhere (nothing changed where you typed)")
    # change
    if _something_changed(b, after):
        return Result(True)
    if all(after.get(k) is None for k in ("active", "windows", "url", "pix")):
        return Result(True, "cannot tell")
    return Result(False, "no visible effect (window, title, URL and the area around it are all unchanged)")


def wait_check(exp: Expectation, observe: Callable[[], dict], cap: float | None = None,
               sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
               stopped: Callable[[], bool] = lambda: False) -> Result:
    """Poll until the expectation holds or the cap runs out."""
    if exp.exempt:
        return Result(True)
    end = clock() + (exp.wait if cap is None else cap)
    res = check(exp, observe())
    while not res.ok and clock() < end and not stopped():
        sleep(0.12)
        res = check(exp, observe())
    return res


# ---------------------------------------------------------------- preflight

_OPEN_REQ = re.compile(r"\b(?:open|launch|start|run|switch to|bring up)\s+(?:up\s+)?(?:the\s+|my\s+)?(?P<app>[A-Za-z][\w.+-]*(?:\s+[\w.+-]+){0,2}?)"
                       r"(?=\s+(?:and|then|in|on|to|for|app|window)\b|\s*[.,!?;]|\s*$)", re.I)
_STOP = {"a", "an", "the", "new", "up", "my", "this", "that", "it", "file", "folder", "tab", "page", "website", "site", "url", "link"}


def requested_app(text: str) -> str:
    m = _OPEN_REQ.search(text or "")
    if not m:
        return ""
    app = m.group("app").strip()
    if app.lower() in _STOP or looks_like_url(app):
        return ""
    return app


def preflight(text: str, windows: list[dict]) -> str | None:
    """A note for the model when the request names an app that is already around. Windows are Task.windows() dicts
    (id, app, title, focused)."""
    app = requested_app(text)
    if not app:
        return None
    by_class = [w for w in windows if matches_window(app, w["app"])]
    by_title = [w for w in windows if w not in by_class and matches_window(app, w["app"], w["title"])]
    front = next((w for w in windows if w.get("focused")), None)
    if front in by_class and len(by_class) == 1:
        return f"{app} is already open and focused ({front['app']}: {front['title'][:60]}). Do not open another one."
    if front in by_class:
        others = "; ".join(f"{w['id']} {w['title'][:40]}" for w in by_class if w is not front)
        return (f"{app} is already open and focused ({front['title'][:60]}), and {len(by_class) - 1} more window(s) of it exist "
                f"({others}). Check which one the user means before opening another.")
    if by_class:
        ws = "; ".join(f"{w['id']} {w['title'][:40]}" for w in by_class[:4])
        extra = " A different version or window than the one meant may be open: look at the titles." if len(by_class) > 1 else ""
        return f"{app} is already open but not focused ({ws}). Focus it with its window id instead of launching a new copy.{extra}"
    if by_title:
        ws = "; ".join(f"{w['app']}: {w['title'][:40]}" for w in by_title[:3])
        return (f"No window of the app {app} is open, only other windows that mention it ({ws}). "
                f"A different version is open, so launch {app} itself.")
    return None


# ---------------------------------------------------------------- scope guard

class Budget:
    """Per-task action cap, dead-repeat stopper and goal-done latch."""

    def __init__(self, max_actions: int = 40, max_repeats: int = 3) -> None:
        self.max_actions, self.max_repeats = max(1, int(max_actions)), max(1, int(max_repeats))
        self.total = 0
        self.last_key: str | None = None
        self.streak = 0          # identical actions in a row that had no effect
        self.tripped = ""        # the message once a limit stopped the task
        self.done = False        # the model confirmed the goal: nothing more is accepted
        self.goal_asked = False
        self.dropped: list[str] = []

    @staticmethod
    def key(a: dict) -> str | None:
        if a.get("do") not in REPEATABLE:
            return None
        return json.dumps({k: v for k, v in a.items() if k not in ("label", "why")}, sort_keys=True, default=str)

    def admit(self, a: dict) -> tuple[str, str]:
        """('ok'|'drop'|'stop', message) for an action about to run."""
        if self.done:
            msg = f"dropped {a.get('do')}: the task is already marked DONE"
            self.dropped.append(msg)
            return "drop", msg
        if self.tripped:
            return "stop", self.tripped
        if self.total >= self.max_actions:
            self.tripped = (f"Stopped after {self.total} actions (the limit). Say what is left instead of continuing, "
                            f"or ask the user to raise max_actions.")
            return "stop", self.tripped
        k = self.key(a)
        if k is not None and k == self.last_key and self.streak >= self.max_repeats:
            self.tripped = (f"Stopped: the same {a.get('do')} was tried {self.streak} times and nothing changed. "
                            f"Try a different approach or tell the user it did not work.")
            return "stop", self.tripped
        return "ok", ""

    def record(self, a: dict, effective: bool) -> None:
        """After an action ran. effective=True: it verifiably did something, so a repeat is legitimate (paging)."""
        self.total += 1
        k = self.key(a)
        if k is None or effective:
            self.streak, self.last_key = 0, k
        else:
            self.streak = self.streak + 1 if k == self.last_key else 1
            self.last_key = k

    GOAL_PROMPT = ("(Goal check: look at the screenshot. Reply with \"see\" set to exactly \"DONE\" if the user's request is "
                   "fully finished, or \"NOT DONE: <what is missing>\". No say, no actions unless NOT DONE.)")

    def want_goal_check(self) -> bool:
        """True once, after the last action, when something was actually done."""
        if self.goal_asked or self.done or self.total == 0 or self.tripped:
            return False
        self.goal_asked = True
        return True

    @staticmethod
    def parse_goal(text: str | None) -> bool | None:
        t = (text or "").strip().lstrip("\"'* ")
        if re.match(r"not\s+done", t, re.I):
            return False
        if re.match(r"done\b", t, re.I):
            return True
        return None

    def finish(self) -> None:
        self.done = True
