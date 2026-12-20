"""Guided "show me how" walkthroughs.

"Show me how to export this as a GIF": Nimbus looks at the screen, asks the model for the ONE next control, flies
its pointer there with a ring and a one-line caption, then waits for the screen to change (that is the check that the
user really did it) before looking again. It never clicks by itself. The user steers with short commands:

    next / back / repeat / do it for me / stop

"do it for me" hands just that one step to the normal agent (which keeps its own confirm-first rules); a step that
sends, posts, buys or deletes asks for a second "do it for me" first.

The loop (Walkthrough) knows nothing about the desktop: everything it needs comes through a host object, so tests run
it with a stub model and a stub screen. NimbusHost is the real one (Hyprland and Windows through Task's helpers;
where the screen cannot be read it still works by voice: the user says "next"). Nothing here imports nimbusd.
"""
from __future__ import annotations

import queue
import re
import sys
import threading
import time
from typing import Callable

SYSTEM = """You are the coach of a desktop assistant. The user wants to LEARN how to do something on their own \
computer, so you show them one step at a time; you never do it for them. Each turn you get a screenshot and a JSON \
note with the goal, the steps already shown, the step that is on screen now, and what just happened. Answer with ONE \
JSON object and nothing else:

{"see": "a few words", "step_done": true, "done": false, "say": "optional line for the user",
 "step": {"label": "Export", "caption": "Click File, then Export", "x": 812, "y": 44, "r": 40}}

- step: the single next control the user should use. x,y = its centre in screenshot pixels, r = ring radius in \
screenshot pixels (about the control's size). label = the control's name (2-4 words). caption = ONE short sentence \
telling the user what to do there ("Click Export"), no more than 12 words.
- step_done: only when a step is on screen now: did the screenshot show that step really happened? true or false. \
If false, give the same step again, or a corrected one if something unexpected is open (a menu, a dialog). \
Leave it out on the first look.
- done: true when the goal is reached (then no step); put a short closing line in "say".
- If the control is not visible (a menu is closed, another window is in front), step on the control that gets \
there first. If the goal cannot be done in this app, set done and say why.
- When the event is "user_says_done" the user says the step is finished: believe them, move on.
- When the event is "user_went_back" the user wants the previous step again: show how to return to it.
- Steps that send, post, buy, pay or delete something: show the control as normal, and put the word "careful" in \
the caption. The user presses it themselves.
- Never type text or click for the user. Answer in the user's language."""

# What the user may say while a walkthrough is open (a bare word is enough; "Nimbus," in front is ignored).
_WAKE = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?(?:nimbus\b[\s,.:!?-]*)?", re.I)
COMMANDS: list[tuple[str, re.Pattern]] = [
    ("do_it", re.compile(r"(?:do (?:it|this|that|this one|this step|the step) for me|you do (?:it|this|that)|"
                         r"just do (?:it|this|that)|can you do (?:it|this|that) for me)", re.I)),
    ("stop", re.compile(r"(?:stop|cancel|exit|quit|end|enough|never ?mind)(?: the)?(?: walk ?through| tutorial| lesson| guide)?"
                        r"|i(?:'m| am) (?:done|good)|that'?s (?:all|enough)", re.I)),
    ("back", re.compile(r"(?:go )?back(?: one| a)?(?: step)?|previous(?: step)?|last step|undo that step", re.I)),
    ("repeat", re.compile(r"repeat(?: that| it| the step)?|(?:say|show) (?:that|it|me) again|again|where(?: is it| was that)?|"
                          r"what(?: was| is) that|come again|i missed that", re.I)),
    ("next", re.compile(r"next(?: step| one)?|(?:i(?:'ve| have)? )?(?:did|done) (?:it|that|this)|done|got it|ok(?:ay)? next|"
                        r"continue|go on|carry on|move on|then what|what next|what now|ready", re.I)),
]
START = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?(?:nimbus\b[\s,.:!?-]*)?"
                   r"(?:please\s+)?(?:can you |could you |will you )?"
                   r"(?:show me how (?:to|do i|i can|i could|you))\s+(?P<g1>.+)|"
                   r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?(?:nimbus\b[\s,.:!?-]*)?"
                   r"(?:please\s+)?(?:can you |could you |will you )?"
                   r"(?:walk me through|guide me through|coach me (?:through|on)|teach me how to|talk me through)\s+(?P<g2>.+)",
                   re.I)
# Steps that act on other people or on money or files: a second "do it for me" is needed first.
RISKY = re.compile(r"\b(?:send|post|publish|submit|buy|purchase|pay|checkout|check out|order|delete|remove|erase|empty|"
                   r"uninstall|format|wipe|careful)\b", re.I)


def match_command(text: str) -> str | None:
    """'next' | 'back' | 'repeat' | 'do_it' | 'stop' when the whole phrase is a walkthrough command, else None."""
    t = _WAKE.sub("", text.strip(), count=1).strip(" .!?,").lower()
    if not t or len(t.split()) > 7:
        return None
    for name, rx in COMMANDS:
        if rx.fullmatch(t):
            return name
    return None


def match_start(text: str) -> str | None:
    """The goal of 'show me how to export this as a GIF' (-> 'export this as a GIF'), else None."""
    m = START.match(text.strip())
    if not m:
        return None
    goal = (m.group("g1") or m.group("g2") or "").strip(" .!?,")
    return goal or None


def supported() -> tuple[bool, str]:
    """macOS has no screen or window adapter yet: say so instead of failing halfway."""
    if sys.platform == "darwin":
        return False, "Walkthroughs work on Linux and Windows for now."
    return True, ""


def caption_pos(x: float, y: float, r: float, iw: int, ih: int, size: int = 26) -> tuple[int, int]:
    """Where a one-line caption goes (its centre): below the ring, or above when there is no room, kept on the screen."""
    gap = size * 1.2
    cy = y + r + gap
    if cy + size > ih:
        cy = y - r - gap
    return int(min(max(x, iw * 0.15), iw * 0.85)), int(min(max(cy, size), ih - size))


def pixels_changed(a: bytes, b: bytes) -> bool:
    """Two raw-pixel grabs of the same area differ by more than ~0.5%: the screen reacted (the same test the
    agent uses to check that a click did something)."""
    if len(a) != len(b):
        return True
    n = len(a)
    diff = sum(1 for i in range(64, n, 5) if abs(a[i] - b[i]) > 30)
    return diff > max(6, n // 5 // 200)


class Walkthrough:
    """The coach loop. One thread; commands arrive through send(). Host duck type:

        shot() -> str                    JPEG base64 of the screen as the model sees it
        brain() -> obj with .ask(content) and .close()
        show(step, caption_only=False)   point the pointer and draw the ring and caption (never clicks)
        clear()                          take the ring and caption down
        fingerprint() -> object | None   what the screen looks like now (None: cannot tell, user says "next")
        changed(a, b) -> bool
        settle()                         wait until the screen stops moving
        agent(text) -> None              run the normal agent on one step
        size() -> (iw, ih)               screenshot size
    """

    def __init__(self, host, emit: Callable[[str, object], None], goal: str, *, poll: float = 0.5,
                 max_steps: int = 30, idle_timeout: float = 900.0, clock: Callable[[], float] = time.time) -> None:
        self.host, self.emit, self.goal = host, emit, goal
        self.poll, self.max_steps, self.idle_timeout, self.clock = poll, max_steps, idle_timeout, clock
        self.q: queue.Queue = queue.Queue()
        self.history: list[dict] = []     # steps already shown and done
        self.current: dict | None = None  # the step on screen now
        self.active = False
        self.finished = ""                # why it ended: done | stopped | error | limit | idle
        self.corrections = 0              # steps shown again because the screen did not match
        self.risky_ok = False             # the user asked once for a risky step; the next ask goes through
        self._brain = None
        self._thread: threading.Thread | None = None
        self._n = 0
        self._sid = ""

    # ---- control
    def start(self, wait: bool = False) -> None:
        self.active = True
        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()
        if wait:
            self._thread.join()

    def send(self, cmd: str) -> None:
        self.q.put(cmd)

    def stop(self) -> None:
        self.q.put("stop")

    # ---- the loop
    def run(self) -> None:
        self.active = True
        try:
            self._brain = self.host.brain()
            self.emit("status", "Looking…")
            self._turn("first_look")
            while self.active:
                ev = self._wait()
                if ev == "stop":
                    self._end("stopped", "Okay, stopping the walkthrough.")
                elif ev == "idle":
                    self._end("idle", "Nobody there? I closed the walkthrough.")
                elif ev == "changed":
                    self._turn("screen_changed")
                elif ev == "next":
                    self._turn("user_says_done", force_done=True)
                elif ev == "back":
                    self._back()
                elif ev == "repeat":
                    self._repeat()
                elif ev == "do_it":
                    self._do_it()
        except Exception as e:  # noqa: BLE001
            self._end("error", f"The walkthrough stopped: {e}")
        finally:
            self.active = False
            try:
                if self._brain:
                    self._brain.close()
            except Exception:  # noqa: BLE001
                pass

    def _wait(self) -> str:
        """Block until a command, a screen change (the step happened) or the idle timeout."""
        try:
            base = self.host.fingerprint()
        except Exception:  # noqa: BLE001
            base = None
        t0 = self.clock()
        while True:
            try:
                return self.q.get(timeout=self.poll)
            except queue.Empty:
                pass
            if self.clock() - t0 > self.idle_timeout:
                return "idle"
            if base is None:
                continue  # the screen cannot be watched here: only the user's commands move on
            try:
                now = self.host.fingerprint()
                if now is not None and self.host.changed(base, now):
                    self.host.settle()
                    return "changed"
            except Exception:  # noqa: BLE001
                continue

    def _turn(self, event: str, force_done: bool = False, extra: dict | None = None) -> None:
        """Look at the screen, learn whether the shown step happened, show the next one (or finish)."""
        note: dict = {"goal": self.goal, "event": event,
                      "steps_done": [s["caption"] for s in self.history],
                      "step_on_screen": self.current["caption"] if self.current else None}
        if extra:
            note.update(extra)
        self.emit("status", "Thinking…")
        reply = self._ask(note)
        if reply is None:
            return
        done_step = force_done or reply.get("step_done") is True
        if self.current and done_step:
            self.history.append(self.current)
            self.current = None
        step = reply.get("step") if isinstance(reply.get("step"), dict) else None
        if reply.get("done") or not step:
            self._end("done", str(reply.get("say") or "That's it, you're done."))
            return
        if len(self.history) >= self.max_steps:
            self._end("limit", "That is a lot of steps. I will stop here; ask again if you want to keep going.")
            return
        if self.current and reply.get("step_done") is False:
            self.corrections += 1
        self.current = self._clean(step)
        if not self.current:
            self._end("error", "I could not find where to point. Try again with the app in front.")
            return
        self.risky_ok = False
        if reply.get("say") and event != "first_look":
            self.emit("say", str(reply["say"]))
        self._show()
        self.emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": 0})  # the bar is free to take "next" while the pointer waits

    def _ask(self, note: dict) -> dict | None:
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": self.host.shot()}},
                   {"type": "text", "text": _json(note)}]
        last: Exception | None = None
        for _ in range(2):  # one retry: a model reply that is not the JSON object happens now and then
            try:
                r = self._brain.ask(content)
                if isinstance(r, dict):
                    return r
            except Exception as e:  # noqa: BLE001
                last = e
        self._end("error", f"The walkthrough stopped: {last or 'no usable answer from the model'}")
        return None

    def _clean(self, step: dict) -> dict | None:
        try:
            iw, ih = self.host.size()
            x = min(max(float(step["x"]), 0), iw - 1)
            y = min(max(float(step["y"]), 0), ih - 1)
            r = min(max(float(step.get("r") or 40), 16), min(iw, ih) / 4)
        except (KeyError, TypeError, ValueError):
            return None
        caption = str(step.get("caption") or step.get("label") or "").strip()
        if not caption:
            return None
        return {"label": str(step.get("label") or caption)[:40], "caption": caption[:140], "x": x, "y": y, "r": r}

    def _show(self) -> None:
        s = self.current
        self._n += 1
        if self._sid:
            self.emit("result", {"id": self._sid, "ok": True})
        self._sid = f"w{self._n}"
        self.emit("say", s["caption"])
        self.host.show(s, self._sid)

    def _repeat(self) -> None:
        if not self.current:
            self.emit("say", "There is no step on screen yet.")
            return
        self._show()

    def _back(self) -> None:
        if not self.history:
            self.emit("say", "This is the first step.")
            self._repeat()
            return
        prev = self.history.pop()
        self.current = prev
        self._turn("user_went_back", extra={"previous_step": prev["caption"]})

    def _do_it(self) -> None:
        s = self.current
        if not s:
            self.emit("say", "Nothing to do yet.")
            return
        if RISKY.search(s["caption"]) and not self.risky_ok:
            self.risky_ok = True
            self.emit("say", f"“{s['caption']}” changes something for real. Say “do it for me” again to let me do it.")
            return
        self.host.clear()
        self.emit("status", "Doing this step…")
        # The normal agent takes this one step; confirm-first rules for deleting and sending are its own.
        self.host.agent(f"{self.goal}. Do only this one step, then stop: {s['caption']}")
        self._turn("agent_did_step", force_done=True)

    def _end(self, why: str, say: str) -> None:
        if not self.active and self.finished:
            return
        self.finished = why
        self.active = False
        try:
            self.host.clear()
        except Exception:  # noqa: BLE001
            pass
        if self._sid:
            self.emit("result", {"id": self._sid, "ok": True})  # lets the bar put the pointer away
        self.emit("say", say)
        self.emit("exit", {"ok": why in ("done", "stopped"), "outcome": "done" if why == "done" else ("stopped" if why == "stopped" else "failed"), "verified": None, "ms": 0, **({"error": say} if why in ("error", "limit", "idle") else {})})


def _json(o) -> str:
    import json
    return json.dumps(o, ensure_ascii=False)


# ================================================================ the real host

class NimbusHost:
    """Walkthrough host over the daemon: Task's screen, pointer and drawing helpers, so the pointer, ring and
    caption look and fly exactly like the agent's. `task_cls` is nimbusd.Task (passed in: no circular import)."""

    def __init__(self, daemon, emit, task_cls) -> None:
        self.d, self.emit, self.task_cls = daemon, emit, task_cls
        self.t = task_cls(daemon, "", False)
        self.t._running = False
        self._last_draw: list[str] = []

    def size(self) -> tuple[int, int]:
        return self.d.screen.iw, self.d.screen.ih

    def shot(self) -> str:
        self.d.screen = self.t.screen = type(self.d.screen)()  # monitors may have moved since the last step
        return self.d.screen.shot()

    def brain(self):
        import nimbusd  # lazy: nimbusd imports this module
        return nimbusd.make_brain(self.d.cfg, self.d.model, None, SYSTEM)

    def show(self, s: dict, sid: str) -> None:
        self.clear()
        t = self.t
        pts = t.point({"do": "move", "x": s["x"], "y": s["y"]})
        self.emit("step", {"id": sid, "label": s["label"], "icon": "ads_click", "points": [pts] if pts else []})
        time.sleep(0.22)
        iw, ih = self.size()
        cx, cy = caption_pos(s["x"], s["y"], s["r"], iw, ih)
        for a in ({"do": "draw", "shape": "circle", "x": s["x"], "y": s["y"], "r": s["r"], "color": "#4dff88", "seconds": 0},
                  {"do": "draw", "shape": "text", "text": s["caption"], "x": cx, "y": cy, "size": 26, "box": True,
                   "seconds": 0}):
            d = t.drawing(a)
            self._last_draw.append(d["id"])
            self.emit("draw", d)
        # the pointer stays on the control until the next step replaces it (no "result" event hides it)

    def clear(self) -> None:
        if self._last_draw:
            self._last_draw.clear()
            self.emit("draw", {"clear": True})

    def _active(self):
        w = self.t.windows()
        return next((x for x in w if x["focused"]), None)

    def fingerprint(self):
        import nimbusd
        try:
            w = nimbusd.hypr("activewindow")
            geo = f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}"
            return (w.get("address"), w.get("title"), self.t.grab(geo, 12))
        except Exception:  # noqa: BLE001
            return None  # no window adapter (macOS...): the user says "next"

    @staticmethod
    def changed(a, b) -> bool:
        return a[:2] != b[:2] or pixels_changed(a[2], b[2])

    def settle(self) -> None:
        self.t.settle()

    def agent(self, text: str) -> None:
        t = self.task = self.task_cls(self.d, text, False, True)  # ask_deletes: its confirm-first stays on
        t._running = True
        self.d.task = t
        try:
            t.go(self.d.model)
        finally:
            t._running = False
            t.hands.release()
        self.settle()


def route(daemon, o: dict, emit, task_cls) -> bool:
    """The daemon's run command: True when a walkthrough took the request (start, or a command to the open one)."""
    text = str(o.get("text", ""))
    wt = getattr(daemon, "tutor", None)
    live = bool(wt and wt.active)
    if o.get("mode") == "dry-run":
        return False
    goal = match_start(text)
    if goal:
        ok, why = supported()
        if not ok:
            emit("say", why)
            emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": why})
            return True
        if live:
            wt.stop()
            if wt._thread:
                wt._thread.join(3)
        emit("say", f"Okay, I will show you how to {goal}. Say next, back, repeat, do it for me or stop.")
        daemon.tutor = Walkthrough(NimbusHost(daemon, emit, task_cls), emit, goal)
        daemon.tutor.start()
        return True
    cmd = match_command(text) if live else None
    if cmd:
        wt.send(cmd)
        if cmd != "stop":
            emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": 0})
        return True
    return False
