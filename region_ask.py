"""Circle-ask: drag a rectangle on the screen, then ask about just that part.

Flow: a hotkey (or "circle this ...") dims the screen and the user drags a rectangle. The rectangle is cropped from
a full-resolution capture and only the crop goes to the vision model (or to OCR for "copy the text"). The answer is a
result card with chips: Copy text, Translate, Search web, Follow-up. "Describe my screen" is the same idea for the
whole screen, read out loud as a short structured description.

This module has no import of nimbusd. The daemon hands in what it owns (the emit function, a brain factory), so the
pure parts (intent router, geometry, crop, prompts, card building) are tested without a screen.

Region coordinates are layout points like grim's "x,y WxH" (the same space desktop.grab_region takes).
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass

from PIL import Image

import desktop

MIN_SIDE = 8              # a drag smaller than this (points) is a click, not a selection
VISION_MAX = 2048         # longest side sent to the model: crops stay at full resolution up to this
VISION_MIN = 224          # tiny crops are enlarged to this shorter side so the model can read them
PENDING_SECONDS = 120     # a selection waits this long for its question
SHELL_ACK_SECONDS = 1.5   # the shell overlay must answer "shown" within this, or the slurp fallback takes over
SELECT_TIMEOUT = 90


# ================================================================ geometry

@dataclass(frozen=True)
class Region:
    x: int
    y: int
    w: int
    h: int

    def geo(self) -> str:
        return f"{self.x},{self.y} {self.w}x{self.h}"

    @staticmethod
    def from_geo(s: str) -> "Region":
        m = re.match(r"\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)\s*$", s or "")
        if not m:
            raise ValueError(f"bad region {s!r}")
        return Region(*map(int, m.groups()))

    @staticmethod
    def from_drag(x1: float, y1: float, x2: float, y2: float, bounds: tuple[int, int, int, int] | None = None) -> "Region | None":
        """Any two corners (a drag can go up and left) into a rectangle, clamped to bounds (x, y, w, h).
        None when it is too small to mean anything."""
        x, y = round(min(x1, x2)), round(min(y1, y2))
        r, b = round(max(x1, x2)), round(max(y1, y2))
        if bounds:
            bx, by, bw, bh = bounds
            x, y, r, b = max(x, bx), max(y, by), min(r, bx + bw), min(b, by + bh)
        if r - x < MIN_SIDE or b - y < MIN_SIDE:
            return None
        return Region(x, y, r - x, b - y)


# ================================================================ intent router

@dataclass
class Intent:
    kind: str                 # describe | identify | translate | copy_text | explain_error | font | search | ask
    ocr: bool = False         # answerable from text alone (OCR first, the vision model only when OCR is not there)
    lang: str = ""            # translate: target language ("" = the user's language, English)
    question: str = ""


_LANGS = ("english|spanish|french|german|italian|portuguese|dutch|russian|polish|turkish|arabic|hindi|urdu|bengali|"
          "tamil|telugu|marathi|gujarati|punjabi|japanese|korean|chinese|mandarin|cantonese|thai|vietnamese|"
          "indonesian|swedish|norwegian|danish|finnish|greek|hebrew|ukrainian|czech|romanian|hungarian")

_ROUTES: list[tuple[str, re.Pattern]] = [
    ("copy_text", re.compile(r"\b(copy|grab|extract|get|read|ocr|transcribe|pull)\b.*\b(text|words|writing|caption|numbers?)\b|"
                             r"\b(copy|ocr|transcribe)\b(?: (?:this|it|that))?\W*$", re.I)),
    ("translate", re.compile(r"\btranslat", re.I)),
    ("explain_error", re.compile(r"\b(error|exception|traceback|stack ?trace|warning|crash|fail(?:ed|ing|ure)?|bug|"
                                 r"wrong|broken|not working|why (?:is|does|did) (?:this|it))\b", re.I)),
    ("font", re.compile(r"\b(fonts?|typeface|typography)\b", re.I)),
    ("search", re.compile(r"\b(search|google|look (?:this |it |that )?up|find (?:this|it|more|out))\b", re.I)),
    ("describe", re.compile(r"\b(describe|what(?:'s| is| are) (?:in|on|shown|happening)|tell me what you see|"
                            r"alt text|for me)\b", re.I)),
    ("identify", re.compile(r"\b(what(?:'s| is| are)|who(?:'s| is)|identify|which|what kind|name (?:of )?(?:this|that|it))\b", re.I)),
]


def route_intent(text: str) -> Intent:
    """What the user wants done with the crop. An empty question means "what is this"."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return Intent("identify", question="What is this?")
    low = t.lower()
    for kind, rx in _ROUTES:
        if rx.search(low):
            lang = ""
            if kind == "translate":
                m = re.search(rf"\b(?:to|into|in)\s+({_LANGS})\b", low) or re.search(rf"\b({_LANGS})\b", low)
                lang = m.group(1).capitalize() if m else ""
            return Intent(kind, ocr=kind in ("copy_text", "translate"), lang=lang, question=t)
    return Intent("ask", question=t)


# What starts a circle-ask by words alone: "circle this", "select an area and ...", "ask about a region".
_TRIGGER = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:(?:let me |i want to |i'll |can you |could you |please )+)?"
                      r"(?P<verb>circle|select|snip|crop|highlight|drag|region|area|ask about (?:a|an|this) (?:region|area|part|selection)|"
                      r"look at (?:this|that) (?:region|area|part))\b\W*(?P<rest>.*)$", re.I)
_DEICTIC = re.compile(r"^\W*(?:this|that|it|these|those|here|something|an? (?:area|region|part|bit|section)|and|then|to|so|for|about|"
                      r"what|where|how|why|please|now|a|my (?:selection|screen)|the (?:area|region|part|selection|bit|section))\b", re.I)
_DESCRIBE_SCREEN = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:(?:can|could) you |please )?(?:describe|read|narrate|explain) "
                              r"(?:to me |for me )?(?:my |the |this )?(?:whole |entire )?(?:screen|desktop|monitor|display)"
                              r"(?: for me| to me| out loud| aloud)?\W*$|"
                              r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:so\s+)?what(?:'s| is) (?:on|in) (?:my |the )?(?:screen|display|monitor)\W*$", re.I)


_NOT_A_QUESTION = re.compile(r"^\W*(?:nimbus\W+)?(?:open|close|launch|play|pause|resume|skip|mute|unmute|volume|turn|set|stop|cancel|"
                             r"never ?mind|forget it|switch|go to|take a screenshot|remind|timer)\b", re.I)


def match_trigger(text: str) -> str | None:
    """None when the sentence is not a circle-ask request; otherwise the question that came with it ("" if none)."""
    m = _TRIGGER.match(text or "")
    if not m:
        return None
    # "highlight the freefall chat in Claude", "circle the send button": a named thing for Nimbus to find and mark,
    # not a request for the user to drag a region. Only "circle this", "select an area ..." starts the drag.
    raw_rest = m.group("rest").strip()
    if raw_rest and not re.match(r"(?:this|that|it|here|an? (?:area|region|part|bit|section)|something|some text|"
                                 r"(?:a |the )?(?:area|region|part|selection)|and\b|then\b|to\b|so\b)", raw_rest, re.I):
        return None
    rest = re.sub(r"^(?:(?:this|that|it|an? (?:area|region|part)|something|and|then|to|so)\b\W*)+", "", m.group("rest"), flags=re.I)
    return rest.strip()


def wants_screen_description(text: str) -> bool:
    return bool(_DESCRIBE_SCREEN.match(text or ""))


# ================================================================ crop and encoding

def prepare_crop(im: Image.Image) -> Image.Image:
    """The crop at its own resolution, enlarged when tiny (models read nothing from 40 px) and capped when huge."""
    w, h = im.size
    short, long_ = min(w, h), max(w, h)
    if short < VISION_MIN:
        k = VISION_MIN / short
        im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
    elif long_ > VISION_MAX:
        k = VISION_MAX / long_
        im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
    return im


def encode_jpeg(im: Image.Image, quality: int = 90) -> str:
    """JPEG base64, the same shape Screen.shot() returns, so it goes into the same brain message."""
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode()


def crop_region(full: Image.Image, region: Region, origin: tuple[int, int] = (0, 0), scale: float = 1.0) -> Image.Image:
    """Cut the region out of a capture. `full` covers the layout starting at `origin`, drawn at `scale` pixels per
    point (a 2x monitor: scale 2). The crop is taken at the capture's own resolution, never from a downscaled copy."""
    x0 = round((region.x - origin[0]) * scale)
    y0 = round((region.y - origin[1]) * scale)
    x1 = round((region.x + region.w - origin[0]) * scale)
    y1 = round((region.y + region.h - origin[1]) * scale)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(full.width, x1), min(full.height, y1)
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise ValueError("the selection is outside the screen")
    return full.crop((x0, y0, x1, y1))


def capture_crop(region: Region) -> Image.Image:
    """Full-resolution pixels of just that rectangle (grim -g on Linux, ImageGrab on Windows)."""
    return desktop.grab_region(region.geo())


# ================================================================ OCR

def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_text(im: Image.Image, lang: str = "eng") -> str | None:
    """Text in the image through tesseract, or None when it is not installed or found nothing (the vision model
    reads it instead). Runs on a temp file that is removed at once."""
    exe = shutil.which("tesseract")
    if not exe:
        return None
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        im.convert("L").save(path)
        r = subprocess.run([exe, path, "stdout", "-l", lang, "--psm", "6"], capture_output=True, text=True, timeout=30, encoding="utf-8")
        out = re.sub(r"\n{3,}", "\n\n", r.stdout.strip())
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ================================================================ prompts

REGION_PROMPT = """You are Nimbus, a voice assistant on the user's desktop. You get ONE small image, a part of their \
screen that they circled, and what they want to know about it (JSON). Look only at that image. Answer briefly: one to \
three short sentences, plain text, no markdown, in the language of the question. Never guess at things that are not \
visible; say what is unclear. If the image has text you were asked to copy or translate, put it in "text".
Reply with ONE JSON object: {"answer": "what to show and say", "text": "text read from the image, or empty", \
"query": "a short web search for this, or empty"}"""

DESCRIBE_PROMPT = """You are Nimbus, a voice assistant on the user's desktop. You get a screenshot of their screen. \
Describe it for someone who cannot see it, to be read out loud: plain words, no markdown, no coordinates.
Reply with ONE JSON object: {"summary": "one or two sentences: what is on the screen and which app is in front", \
"sections": [{"title": "short name of a part of the screen", "detail": "one sentence"}], \
"attention": ["anything that needs the user's attention: an error, a dialog, a notification, a deadline"]}
Be brief, it is spoken: the summary is at most two short sentences; at most 2 sections of at most 12 words each, only when they add something; at most 2 attention items; leave the lists empty when there is nothing."""

_INTENT_HINT = {
    "identify": "What is in this image? Name it and say what it is for.",
    "describe": "Describe this image so someone who cannot see it understands it.",
    "translate": "Read all the text in the image and translate it into {lang}. Put the original text in \"text\" and the "
                 "translation in \"answer\".",
    "copy_text": "Read ALL the text in the image exactly as written, keep the line breaks. Put it in \"text\"; \"answer\" is "
                 "a few words like \"Copied 3 lines\".",
    "explain_error": "This is an error or warning. Say what it means in plain words and the most likely fix. Put the "
                     "error's own text in \"text\".",
    "font": "Which font is this? Give the closest named font, its family (serif, sans, mono...) and one similar free "
            "alternative. Say how sure you are.",
    "search": "What should be searched on the web to find out about this? Say what it is, and put the search in \"query\".",
    "ask": "",
}


def build_note(intent: Intent, extracted: str | None = None, extra: dict | None = None) -> dict:
    """The JSON that goes beside the crop."""
    hint = _INTENT_HINT.get(intent.kind, "").format(lang=intent.lang or "English")
    note: dict = {"question": intent.question or "What is this?", "time": time.strftime("%A %d %B %Y, %H:%M")}
    if hint:
        note["task"] = hint
    if extracted:
        note["ocr_text_for_reference"] = extracted[:6000]
    if extra:
        note.update(extra)
    return note


# ================================================================ results

def search_url(query: str) -> str:
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(query.strip()[:200])


def build_card(intent: Intent, answer: str, extracted: str, query: str, thumb: str = "", rid: str = "") -> dict:
    """The result card. Chips only appear when they can do something."""
    chips = []
    copy_value = extracted or ("" if intent.kind == "copy_text" else answer)
    if copy_value:
        chips.append({"what": "region_copy", "label": "Copy text" if extracted else "Copy answer", "icon": "content_copy"})
    if extracted or answer:
        chips.append({"what": "region_translate", "label": "Translate", "icon": "translate"})
    if query or extracted or answer:
        chips.append({"what": "region_search", "label": "Search web", "icon": "search"})
    chips.append({"what": "region_followup", "label": "Follow-up", "icon": "reply"})
    return {"type": "region", "id": rid or f"region-{int(time.time() * 1000)}", "q": intent.question or "Circle-ask",
            "kind": intent.kind, "text": answer, "extracted": extracted, "thumb": thumb, "chips": chips,
            "copy": copy_value}


def screen_description_text(r: dict) -> tuple[str, list[dict]]:
    """A structured description into what is said out loud and the items shown on the card."""
    summary = str(r.get("summary") or r.get("answer") or "").strip()
    items = []
    for s in (r.get("sections") or [])[:5]:
        if isinstance(s, dict) and (s.get("title") or s.get("detail")):
            items.append({"title": str(s.get("title", "")).strip(), "detail": str(s.get("detail", "")).strip()})
    attn = [str(a).strip() for a in (r.get("attention") or [])[:3] if str(a).strip()]
    spoken = summary
    for it in items:
        spoken += f" {it['title']}: {it['detail']}." if it["title"] else f" {it['detail']}."
    if attn:
        spoken += " Needs your attention: " + "; ".join(attn) + "."
    return spoken.strip(), items


# ================================================================ session state

class Session:
    """The last crop kept in memory so Translate and Follow-up ask about the same pixels, even if the screen moved on."""

    def __init__(self) -> None:
        self.crop_b64 = ""
        self.extracted = ""
        self.answer = ""
        self.query = ""
        self.region: Region | None = None
        self.awaiting_until = 0.0      # a crop waits for its question until this time
        self.lock = threading.Lock()

    def waiting(self) -> bool:
        return bool(self.crop_b64) and time.time() < self.awaiting_until

    def hold(self, b64: str, region: Region | None) -> None:
        with self.lock:
            self.crop_b64, self.region, self.extracted, self.answer, self.query = b64, region, "", "", ""
            self.awaiting_until = time.time() + PENDING_SECONDS

    def take_question(self) -> str:
        """The crop for the next typed or spoken question; it stays for later chips."""
        with self.lock:
            self.awaiting_until = 0.0
            return self.crop_b64


# ================================================================ selecting

def select_with_slurp() -> Region | None:
    """Linux fallback without the shell overlay: slurp dims the screen and lets you drag."""
    if not shutil.which("slurp"):
        raise RuntimeError("no region picker: install slurp, or run the Nimbus shell")
    r = subprocess.run(["slurp", "-d", "-b", "00000066", "-c", "7f9cf5ff", "-w", "2", "-f", "%x,%y %wx%h"],
                       capture_output=True, text=True, timeout=SELECT_TIMEOUT, encoding="utf-8")
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return Region.from_geo(r.stdout.strip())


def select_with_qt() -> Region | None:
    """Windows (and any desktop without the shell): a dimmed full-desktop PySide6 window, in its own process so a
    crash or a hang cannot take the daemon with it. Prints "x,y WxH" in physical desktop pixels, or nothing."""
    here = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(here, "windows", "region_select.py")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    import sys
    r = subprocess.run([sys.executable, script], capture_output=True, text=True, timeout=SELECT_TIMEOUT, creationflags=flags, encoding="utf-8")
    out = r.stdout.strip().splitlines()
    return Region.from_geo(out[-1]) if r.returncode == 0 and out else None


class ShellPicker:
    """The Quickshell overlay: the daemon emits "region_select", the shell answers with {cmd: region_shown|region|
    region_cancel}. If the shell never says "shown" (not running, old version) the slurp fallback is used."""

    def __init__(self, emit) -> None:
        self.emit = emit
        self.done = threading.Event()
        self.shown = threading.Event()
        self.result: Region | None = None

    def start(self) -> None:
        self.done.clear(), self.shown.clear()
        self.result = None
        self.emit("region_select", {"hint": "Drag around what you want to ask about. Esc cancels."})

    def feed(self, o: dict) -> None:
        cmd = o.get("cmd")
        if cmd == "region_shown":
            self.shown.set()
        elif cmd == "region":
            self.result = Region.from_drag(o.get("x", 0), o.get("y", 0), o.get("x", 0) + o.get("w", 0),
                                           o.get("y", 0) + o.get("h", 0))
            self.shown.set(), self.done.set()
        elif cmd == "region_cancel":
            self.shown.set(), self.done.set()

    def wait(self) -> Region | None:
        if not self.shown.wait(SHELL_ACK_SECONDS):
            self.emit("region_select", {"cancel": True})
            return select_with_slurp()
        self.done.wait(SELECT_TIMEOUT)
        return self.result


def pick_region(picker: ShellPicker | None) -> Region | None:
    """One call for every platform: the shell overlay on Hyprland, a Qt overlay on Windows, slurp as the fallback."""
    if desktop.WIN:
        return select_with_qt()
    if picker is not None:
        picker.start()
        return picker.wait()
    return select_with_slurp()


# ================================================================ the engine the daemon owns

class Engine:
    """Ties it together. The daemon passes in: emit(ev, data); ask(system_prompt, content) -> dict (one model call that
    returns the model's JSON); screen_b64() -> the whole screen as JPEG base64; open_url(url); copy(text);
    state_dir (where the thumbnail goes)."""

    def __init__(self, emit, ask, screen_b64, open_url, copy, state_dir: str, grab=capture_crop, picker=None,
                 settle: float = 0.2) -> None:
        self.settle = settle
        self.emit, self.ask, self.screen_b64 = emit, ask, screen_b64
        self.open_url, self.copy, self.state_dir = open_url, copy, state_dir
        self.grab = grab
        self.picker = picker
        self.s = Session()
        self.busy = threading.Lock()

    # ---- text routing (called by Task.go before anything else)
    def handle_text(self, text: str) -> bool:
        """True when this sentence was a circle-ask request or the question for a selection that is waiting."""
        if self.s.waiting() and _NOT_A_QUESTION.match(text or ""):
            self.s.awaiting_until = 0.0   # "open Spotify" after a selection is a new request, not its question
        if self.s.waiting() and not match_trigger(text):
            b64 = self.s.take_question()
            self.answer(b64, route_intent(text))
            return True
        if wants_screen_description(text):
            self.describe_screen()
            return True
        q = match_trigger(text)
        if q is not None:
            self.select_then_ask(q)
            return True
        return False

    # ---- the hotkey / "circle this" path
    def select_then_ask(self, question: str = "") -> None:
        if not self.busy.acquire(blocking=False):
            return
        try:
            self.emit("status", "Drag around what you want to ask about…")
            try:
                region = pick_region(self.picker)
            except Exception as e:  # noqa: BLE001
                self.emit("say", f"I could not open the region picker: {e}")
                self.emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": str(e)})
                return
            if region is None:
                self.emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": 0})
                return
            time.sleep(self.settle)  # the dim overlay must be gone from the pixels
            try:
                im = prepare_crop(self.grab(region))
            except Exception as e:  # noqa: BLE001
                self.emit("say", f"I could not capture that area: {e}")
                self.emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": str(e)})
                return
            b64 = encode_jpeg(im)
            self.s.hold(b64, region)
            if question.strip():
                self.s.take_question()
                self.answer(b64, route_intent(question), im)
            else:
                self.emit("status", "Got it. Say or type your question.")
                self.emit("region_waiting", {"seconds": PENDING_SECONDS})
        finally:
            self.busy.release()

    # ---- one question about one crop
    def answer(self, b64: str, intent: Intent, im: Image.Image | None = None) -> dict | None:
        t0 = time.time()
        self.emit("status", "Looking…")
        extracted = ""
        if intent.ocr and ocr_available():
            try:
                im = im or Image.open(io.BytesIO(base64.b64decode(b64)))
                extracted = ocr_text(im) or ""
            except Exception:  # noqa: BLE001
                extracted = ""
        # Copying text with OCR needs no model at all.
        if intent.kind == "copy_text" and extracted:
            self.s.extracted, self.s.answer = extracted, f"Copied {len(extracted.splitlines())} line(s)"
            self.copy(extracted)
            return self._finish(intent, self.s.answer, extracted, "", b64, t0, said="Copied")
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                   {"type": "text", "text": json.dumps(build_note(intent, extracted), ensure_ascii=False)}]
        try:
            r = self.ask(REGION_PROMPT, content)
        except Exception as e:  # noqa: BLE001
            self.emit("say", "I could not read that area.")
            self.emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": str(e)})
            return None
        answer = str(r.get("answer") or r.get("say") or "").strip()
        text = str(r.get("text") or extracted or "").strip()
        query = str(r.get("query") or "").strip()
        if not answer and not text:
            self.emit("say", "I could not make anything out in that area.")
            self.emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": "nothing recognised"})
            return None
        if intent.kind == "copy_text" and text:
            self.copy(text)
        return self._finish(intent, answer or text, text, query, b64, t0)

    def _finish(self, intent: Intent, answer: str, extracted: str, query: str, b64: str, t0: float, said: str = "") -> dict:
        self.s.extracted, self.s.answer, self.s.query = extracted, answer, query
        thumb = self._thumb(b64)
        card = build_card(intent, answer, extracted, query, thumb)
        self.s.awaiting_until = 0.0
        self.emit("card", card)
        self.emit("say", said or answer)
        self.emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": round((time.time() - t0) * 1000)})
        return card

    def _thumb(self, b64: str) -> str:
        try:
            im = Image.open(io.BytesIO(base64.b64decode(b64)))
            im.thumbnail((360, 220))
            path = os.path.join(self.state_dir, "nimbus-region.jpg")
            os.makedirs(self.state_dir, exist_ok=True)
            im.convert("RGB").save(path, "JPEG", quality=80)
            return path
        except Exception:  # noqa: BLE001
            return ""

    # ---- describe my screen
    def describe_screen(self) -> None:
        t0 = time.time()
        said_box = [""]
        self.emit("status", "Looking at your screen…")
        try:
            content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": self.screen_b64()}},
                       {"type": "text", "text": json.dumps({"question": "Describe my screen.",
                                                            "time": time.strftime("%A %d %B %Y, %H:%M")})}]
            from vision_answer import SayStream   # noqa: PLC0415
            stream = SayStream(("summary",))

            def partial(piece: str) -> None:      # say the summary sentence by sentence while the rest is written
                part = stream.feed(piece)
                if part and part != said_box[0]:
                    said_box[0] = part
                    self.emit("say", part)
            try:
                r = self.ask(DESCRIBE_PROMPT, content, on_partial=partial)
            except TypeError:                     # an ask without streaming (tests, other hosts)
                r = self.ask(DESCRIBE_PROMPT, content)
        except Exception as e:  # noqa: BLE001
            self.emit("say", "I could not look at the screen.")
            self.emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": str(e)})
            return
        spoken, items = screen_description_text(r)
        if not spoken:
            self.emit("say", "I could not make out what is on the screen.")
            self.emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": "empty description"})
            return
        self.s.answer = spoken
        self.emit("card", {"type": "notes", "title": "Your screen", "items": [
            (f"{i['title']}: {i['detail']}" if i["title"] else i["detail"]) for i in items] or [spoken]})
        if spoken != said_box[0]:
            self.emit("say", spoken)
        self.emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": round((time.time() - t0) * 1000)})

    # ---- chips
    def card_action(self, what: str, arg) -> None:
        s = self.s
        if what == "region_copy":
            value = str(arg or s.extracted or s.answer)
            if value:
                self.copy(value)
        elif what == "region_translate":
            if s.crop_b64:
                intent = Intent("translate", ocr=True, question="Translate this")
                threading.Thread(target=self.answer, args=(s.crop_b64, intent), daemon=True).start()
        elif what == "region_search":
            q = (s.query or s.extracted or s.answer)
            q = re.sub(r"\s+", " ", q).strip()
            if q:
                self.open_url(search_url(q))
        elif what == "region_followup":
            if s.crop_b64:
                s.awaiting_until = time.time() + PENDING_SECONDS
                self.emit("region_waiting", {"seconds": PENDING_SECONDS})
                self.emit("say", "What else about it?")
