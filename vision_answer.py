"""Describe-only requests ("what's on my screen", "what does this page say"): the fast route.

These need one look and one short answer, nothing else, so the normal route is much too heavy for them: it sends the
whole action prompt, a full-size screenshot and a page of notes, then waits for the complete reply (11 s measured).
This route sends

  * a short system prompt (no action vocabulary),
  * ONE screenshot, shrunk to ~1024 px on the long edge, or cropped to the window in front when the request says
    "this page / this window / this email",
  * a small note (question, window titles, time),
  * the cheap fast_model when the user set one,
  * max one model turn, and says the first sentence the moment it is written (the reply streams in as
    {"say": "..."}; SayStream pulls the sentence out of the half-written JSON).

Pure functions plus describe(); no Hyprland or model needed to test the pieces. nimbusd.Task.go calls
describe_only() and describe().
"""
from __future__ import annotations

import base64
import io
import json
import re
import threading
import time

from PIL import Image

EDGE = 1024          # long edge of the picture sent for a describe-only request (the normal route sends ~1568)
JPEG_QUALITY = 74    # large text stays readable; this picture is for "what is this", not for clicking on it
MIN_CROP = 240       # a window smaller than this (px, either side) is not worth a crop: use the whole screen

# ---------------------------------------------------------------- is this request describe-only?

_NOUN = (r"(?:screen|display|monitor|desktop|page|window|tab|app|site|website|email|e-?mail|message|error|dialog|popup|"
         r"pop-up|article|document|doc|pdf|code|file|image|picture|photo|chart|graph|table|video|post|thread|chat|"
         r"form|menu|notification|warning|text)")
_THIS = r"(?:this|that|the|my|the current|the open|the front)"
_DESCRIBE = [
    rf"what(?:'s|s| is| are)? (?:currently |now |even )?(?:on|in|at|open on|showing on|visible on|happening on) (?:my |the )?(?:screen|display|monitor|desktop|window)",
    r"what(?:'s|s| is| are)? (?:currently |now )?(?:open|showing|visible|happening)\b",
    r"what am i (?:looking at|seeing|viewing|reading|watching|working on|doing)(?: here| right now)?",
    r"tell me what(?:'s|s| is) (?:currently |now )?(?:on|in|open on|showing on|happening on) (?:my |the )?(?:screen|display|monitor|desktop)",
    r"what (?:does|did) (?:it|this|that) say",
    r"what(?:'s|s| is) written (?:here|on (?:my |the )?screen)",
    r"read (?:this|that|it) to me",
    r"what(?:'s|s| is) (?:on )?(?:my |the )?(?:screen|display|monitor)",
    rf"what(?:'s|s| is| does) {_THIS} {_NOUN}(?: {_NOUN})?(?: (?:say|mean|show|contain|about|for))?",
    rf"what (?:does|is) {_THIS} {_NOUN} (?:say|mean|show|contain|about)",
    rf"what (?:kind of|type of) {_NOUN} is (?:this|that)",
    r"what (?:app|program|website|site|page|window) is (?:this|that|open)",
    rf"(?:describe|summari[sz]e|read|explain|tell me about|look at|have a look at|check) {_THIS} {_NOUN}",
    rf"(?:describe|summari[sz]e|read|explain) (?:what(?:'s|s| is) )?(?:on )?(?:my |the )?(?:screen|display)",
    rf"read (?:out|aloud|to me) {_THIS} {_NOUN}",
    r"read (?:this|that|it|the screen) (?:out|aloud|out loud)",
    r"(?:can|could) you (?:see|read|describe) (?:my |the )?(?:screen|display)",
    r"what (?:do|can) you see(?: on (?:my |the )?(?:screen|display|monitor))?(?: right now| now)?",
    # Hinglish
    r"(?:screen|display)\s+(?:pe|par|me|mein|pr)\s+kya(?:\s+\w+){0,3}",
    r"(?:ye|yeh|ye\s+sab|yah)\s+kya\s+(?:hai|likha|dikh)(?:\s+\w+){0,3}",
]
DESCRIBE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+|can you\s+|could you\s+)?(?:" + "|".join(_DESCRIBE) + r")\W*(?:\s+(?:please|for me|right now))?\W*$", re.I)
# Anything that asks for an action, a place on the screen, or a second step: not describe-only.
ACTION = re.compile(r"\b(?:then|and then|after that|also|and (?:send|tell|open|click|type|reply|copy|save|put|write|email|text|message|translate)|"
                    r"open|click|go to|close|copy|paste|send|reply|type|save|delete|move|drag|scroll|draw|highlight|"
                    r"show me where|where is|where's|find|play|pause|search|write|fix|edit|change|set|turn|install|"
                    r"compare|which|better|cheaper|should i|translate|volume|battery|brightness)\b", re.I)
# "this page / this window / this email": one window is the subject, the rest of the screen only costs tokens.
WINDOW_SCOPE = re.compile(rf"\b(?:this|that|the current|the open|the front)\s+(?:page|window|tab|app|site|website|email|e-?mail|message|"
                          rf"error|dialog|popup|pop-up|article|document|doc|pdf|code|file|form|post|thread|chat|notification|warning)\b", re.I)
SCREEN_SCOPE = re.compile(r"\b(?:screen|display|monitor|desktop|everything|all my windows|what do you see)\b", re.I)


def describe_only(text: str) -> bool:
    """True for a short request that only wants the screen described or read, and changes nothing."""
    t = (text or "").strip()
    if not t or len(t.split()) > 14:
        return False
    return bool(DESCRIBE.match(t)) and not ACTION.search(t)


def window_scope(text: str) -> bool:
    """True when the subject is the window in front ("what does this page say"), not the whole screen."""
    return bool(WINDOW_SCOPE.search(text)) and not SCREEN_SCOPE.search(text)


# ---------------------------------------------------------------- the picture

def crop_box(box, iw: int, ih: int, pad: int = 8):
    """The focused window's [x, y, w, h] (screenshot px) clamped to the picture, or None when it is not worth it."""
    if not box or len(box) != 4:
        return None
    x, y, w, h = (int(v) for v in box)
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(iw, x + w + pad), min(ih, y + h + pad)
    if x1 - x0 < MIN_CROP or y1 - y0 < MIN_CROP:
        return None
    if (x1 - x0) * (y1 - y0) > 0.85 * iw * ih:  # nearly the whole screen already
        return None
    return x0, y0, x1, y1


def shrink(data: str, box=None, edge: int = EDGE) -> tuple[str, tuple[int, int], bool]:
    """A base64 JPEG cut down for a describe-only request: cropped to `box` (when given and sensible) and no longer
    than `edge` px on the long side. Returns (base64, (w, h), was_cropped). A picture already small enough is returned as is."""
    im = Image.open(io.BytesIO(base64.b64decode(data)))
    cb = crop_box(box, *im.size)
    if cb:
        im = im.crop(cb)
    long_edge = max(im.size)
    if not cb and long_edge <= edge:
        return data, im.size, False
    if long_edge > edge:
        k = edge / long_edge
        im = im.resize((max(1, round(im.size[0] * k)), max(1, round(im.size[1] * k))), Image.BILINEAR)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True, subsampling=2)
    return base64.b64encode(buf.getvalue()).decode(), im.size, bool(cb)


# ---------------------------------------------------------------- the prompt

DESCRIBE_PROMPT = """You are Nimbus, a voice assistant on the user's desktop. You get ONE screenshot (the whole screen, or \
only the window in front when the note says so) and a small JSON note: the question, the window in front, the open \
windows and the time. Answer the question about what is on the screen, in the language of the question.
Rules: plain text, no markdown, no preamble. The FIRST sentence is the direct answer (the app or page and what it \
shows); add at most two short sentences of detail, or more only when asked to read or summarise something long. Read \
exact text from the picture when the question asks what something says. Never invent what you cannot see. You cannot \
click or type here: if the request really needs an action, set "act": true and leave "say" empty.
Reply with ONE JSON object and nothing else: {"say": "..."}"""


# ---------------------------------------------------------------- streaming the first sentence

_SAY_KEY = re.compile(r'"(?:say|answer)"\s*:\s*"')
_ESC = {"n": "\n", "t": "\t", "r": "", "b": "", "f": "", '"': '"', "\\": "\\", "/": "/"}
_BOUNDARY = re.compile(r"[.!?…。！？]+[\"')\]]*\s")


class SayStream:
    """Pulls the "say" string out of a reply that is still being written. feed() takes the next piece of text and
    returns the part that can be spoken now (every sentence that is complete so far), or None when that did not
    grow. `text` is everything decoded so far; `closed` is True once the string's closing quote has arrived."""

    def __init__(self, keys: tuple = ("say", "answer")) -> None:
        self._key = re.compile(r'"(?:' + "|".join(re.escape(k) for k in keys) + r')"\s*:\s*"')
        self.buf = ""
        self.i = -1          # scan position inside the string; -1 until its opening quote has been seen
        self.text = ""
        self.closed = False
        self._said = ""

    def feed(self, piece: str) -> str | None:
        if self.closed:
            return None
        self.buf += piece
        if self.i < 0:
            m = self._key.search(self.buf)
            if not m:
                return None
            self.i = m.end()
        b, out = self.buf, []
        while self.i < len(b):
            c = b[self.i]
            if c == '"':
                self.closed = True
                self.i += 1
                break
            if c == "\\":
                if self.i + 1 >= len(b):
                    break  # the escape is cut in half: wait for the next piece
                n = b[self.i + 1]
                if n == "u":
                    if self.i + 6 > len(b):
                        break
                    try:
                        out.append(chr(int(b[self.i + 2:self.i + 6], 16)))
                    except ValueError:
                        pass
                    self.i += 6
                    continue
                out.append(_ESC.get(n, n))
                self.i += 2
                continue
            out.append(c)
            self.i += 1
        self.text += "".join(out)
        ready = self.text if self.closed else self.text[:self._cut()]
        ready = ready.strip()
        if ready and ready != self._said and len(ready) > len(self._said):
            self._said = ready
            return ready
        return None

    def _cut(self) -> int:
        end = 0
        for m in _BOUNDARY.finditer(self.text):
            end = m.end()
        return end


# ---------------------------------------------------------------- a warm brain with the short prompt

_spare: dict = {}
_spare_lock = threading.Lock()


def take(cfg: dict, model: str, make) -> object:
    """A brain with DESCRIBE_PROMPT. The first one is made on the spot; the next is started right after, so only the
    first describe request after a restart waits for a process to start."""
    with _spare_lock:
        b = _spare.pop(model, None)
    if not b or not b.alive():
        if b:
            b.close()
        b = make(cfg, model, None, DESCRIBE_PROMPT)
    threading.Thread(target=_warm, args=(cfg, model, make), daemon=True).start()
    return b


def _warm(cfg: dict, model: str, make) -> None:
    try:
        b = make(cfg, model, None, DESCRIBE_PROMPT)
        if type(b).__name__ == "Brain":  # the Claude process: its first turn is the slow one, do it ahead of time
            b.ask([{"type": "text", "text": '{"question": "warmup: reply {\\"say\\": \\"ok\\"}"}'}])
    except Exception:  # noqa: BLE001
        return
    with _spare_lock:
        old = _spare.get(model)
        _spare[model] = b
    if old:
        old.close()


def pick_model(cfg: dict, model: str) -> str:
    """The cheap model for a describe-only request, when the user set one (and did not turn routing off)."""
    fast = str(cfg.get("fast_model") or "").strip()
    return fast if fast and cfg.get("routing", True) is not False else model


# ---------------------------------------------------------------- the whole route

def _note(task, windows: list[dict], cropped: bool) -> dict:
    focused = next((w for w in windows if w.get("focused")), None)
    note: dict = {"question": task.text, "time": time.strftime("%A %d %B %Y, %H:%M"),
                  "window_in_front": f"{focused['app']}: {focused['title']}" if focused else "nothing",
                  "open_windows": [f"{w['app']}: {w['title']}"[:80] for w in windows][:12]}
    if cropped:
        note["view"] = "the picture is cropped to the window in front"
    return note


def describe(task, model: str, t0: float, host) -> bool:
    """Answer a describe-only request. Returns False when it could not (the model wants to act, or an error), and the
    normal route takes over. `host` is the nimbusd module: emit, make_brain, log_error."""
    emit = host.emit
    emit("status", "Looking…")
    emit("screenshot", {})   # the bar's arc animation
    emit("looking", {"hold_ms": 2400})   # the orb's Looking pill
    cfg = task.d.cfg
    m = pick_model(cfg, model)
    shot_box: list = []
    brain_box: list = []
    th = threading.Thread(target=lambda: shot_box.append(task.screen.shot()), daemon=True)
    tb = threading.Thread(target=lambda: brain_box.append(take(cfg, m, host.make_brain)), daemon=True)
    th.start()
    tb.start()
    t_look = time.time()
    windows = task.windows()
    th.join(5)
    tb.join(15)
    if not shot_box or not brain_box:
        return False
    brain = task.brain = brain_box[0]
    try:
        focused = next((w for w in windows if w.get("focused")), None)
        scope = window_scope(task.text) and focused is not None
        edge = int((cfg.get("vision") or {}).get("describe_edge") or EDGE)
        img, size, cropped = shrink(shot_box[0], focused.get("box") if scope else None, edge)
        look_ms = round((time.time() - t_look) * 1000)
        emit("status", "Thinking…")
        ts = time.time()
        stream = SayStream()
        first: list[float] = []
        spoken = [""]

        def partial(piece: str) -> None:
            part = stream.feed(piece)
            if part and not task.stopped and part != spoken[0]:
                spoken[0] = part
                if not first:
                    first.append(time.time())
                emit("say", part)   # the bar replaces its line each time: this grows sentence by sentence
        brain._on_partial = partial
        reply = brain.ask([
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img}},
            {"type": "text", "text": json.dumps(_note(task, windows, cropped), ensure_ascii=False)}])
        if task.stopped:
            return True
        answer = str(reply.get("say") or reply.get("answer") or "").strip()
        if reply.get("act") or not answer:
            return False
        if answer != spoken[0]:
            emit("say", answer)
        if not first:
            first.append(time.time())
        task.said = answer
        emit("think", {"ms": round((time.time() - ts) * 1000), "first_ms": round((first[0] - ts) * 1000),
                       "look_ms": look_ms, "brain": type(brain).__name__, "see": "describe", "image": list(size)})
        emit("card", {"type": "answer", "q": task.text, "text": answer})
        emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": round((time.time() - t0) * 1000)})
        task.finished = True   # this was the run's one exit: nothing after it may close the run again
        return True
    except Exception:  # noqa: BLE001
        host.log_error("describe")
        return False
    finally:
        brain._on_partial = None
        brain.close()

