"""How the Nimbus daemon uses Talkback: what to speak, when to stay quiet, how to cut speech, instant voice commands.

Imports no audio libraries and nothing from nimbusd.py (everything it needs from the daemon is passed in), so it is
testable without a desktop. nimbusd.py owns one `Talkback` and calls:

  on_emit(ev, data)        every emit() of the daemon ("say" and "confirm" are spoken, "status" with speak=all)
  command(text)            an instant voice command ("talk to me", "change your voice to Isla"); returns the reply
  stop(reason)             barge-in: silence now
  user_speaking()          the listener heard the user start talking (headset mode, where it is not gated)
  is_echo(text)            a transcript that is just Nimbus's own voice coming back through the mic
  handle(o)                the shell's commands: tts_config {tts}, tts_preview {voice, text}, tts_stop, tts_speaking,
                           tts_get, tts_set {changes}, tts_download (the Settings > Voice page)

Events to the shell (the names shell.qml's onTtsEvent reads):
  tts_voices [ {id, name, style, lang, beta, note} ]
  tts_state  {"speaking": true, "gate": true, "preview": id?}   Nimbus starts talking; gate = the listener should
                                                                  drop frames (no headset on)
  tts_state  {"speaking": false, "interrupted": b, "gate": bool}
  tts_state  {"gate": false}      250 ms after speech ended (reverb tail): the listener may hear again
  tts_state  {"first_audio_ms": n} | {"quiet": "meeting"|"game"|"app"|""} | {"enabled", "voice", "ready", ...}
  tts_msg    {"text": "..."}      a line for the settings page (engine missing, speech error)
  tts        the Settings > Voice page's whole state (page.py): engines, voices, speed, replies, download
"""
from __future__ import annotations

import difflib
import importlib
import re
import threading
import time
from collections import deque
from typing import Callable, Optional

from . import page as _page
from .core import DEFAULT_VOICE, EngineUnavailable, SpeechQueue, TalkbackConfig, VOICES, get_voice, list_voices
from .persona import Persona, TextShaper, looks_like_error
from .selfvoice import SelfVoiceSignal, chain

GATE_TAIL = 0.25          # seconds the listener stays deaf after speech ends (room reverb)
ECHO_WINDOW = 3.0         # a transcript this soon after speech, resembling it, is our own voice
PENDING_MAX = 3           # lines said while the engine is still loading
PENDING_TTL = 20.0
_SENT = re.compile(r"(?<=[.!?।])\s+")

# ------------------------------------------------------------------------------------------- quiet rules

CALL_RE = re.compile(r"\bzoom\b|meet\.google|google meet|\bteams\b|webex|skype|slack.*huddle|whatsapp.*call", re.I)
MEETING_TITLE_RE = re.compile(r"zoom meeting|meet\.google\.com|^meet\b|google meet|huddle|\bin a call\b|"
                              r"microsoft teams.*(?:meeting|call)|webex meeting", re.I)
GAME_RE = re.compile(r"^steam_app_\d+$|^gamescope|^lutris|^heroic|^minecraft|^(?:cs2|csgo|dota2|valorant|fortnite)\b|"
                     r"^(?:eldenring|witcher3|cyberpunk2077|gta5|rocketleague)(?:\.exe)?$", re.I)


def quiet_reason(windows: list, quiet: Optional[dict] = None) -> str:
    """Why Nimbus should keep its voice down right now ('' = no reason). Looks at the focused window, and for
    meetings at every open window's title. quiet = {"meetings": true, "games": true, "apps": [regex, ...]}."""
    q = {"meetings": True, "games": True, "apps": []}
    q.update(quiet if isinstance(quiet, dict) else {})
    wins = [w for w in (windows or []) if isinstance(w, dict)]
    focus = next((w for w in wins if w.get("focused")), None)
    if focus:
        app, title = str(focus.get("app", "")), str(focus.get("title", ""))
        if q.get("games") and GAME_RE.search(app):
            return "game"
        if q.get("meetings") and CALL_RE.search(app + " " + title):
            return "meeting"
        for pat in q.get("apps") or []:
            try:
                if re.search(str(pat), app + " " + title, re.I):
                    return "app"
            except re.error:
                continue
    if q.get("meetings") and any(MEETING_TITLE_RE.search(str(w.get("title", ""))) for w in wins):
        return "meeting"
    return ""


# ------------------------------------------------------------------------------------------- instant commands

_WAKE = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?nimbus\b[\s,.:!?-]*", re.I)
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|would you\s+|will you\s+|i want you to\s+|i'd like you to\s+)+", re.I)
_TAIL = re.compile(r"[\s,.!?]*(?:please|now|for me|thanks|thank you)?[\s,.!?]*$", re.I)

_ON = re.compile(r"^(?:talk to me|speak to me|start talking|start speaking|talk back|talk back to me|speak back|"
                 r"use your voice|voice on|talkback on|(?:turn on|enable|switch on|start) (?:the )?(?:talkback|talk back|"
                 r"voice(?: replies| answers)?|speech|spoken replies)|speak (?:your )?(?:answers|replies)(?: out loud)?|"
                 r"say (?:your )?(?:answers|replies) out loud)$")
_OFF = re.compile(r"^(?:stop talking(?: to me| back)?|stop speaking|stop talkback|be quiet|stay quiet|keep quiet|shut up|"
                  r"no more talking|mute yourself|mute your voice|voice off|talkback off|(?:turn off|disable|switch off) (?:the )?"
                  r"(?:talkback|talk back|voice(?: replies| answers)?|speech|spoken replies)|don'?t talk(?: to me)?|"
                  r"don'?t speak)$")
_VOICE_SET = re.compile(r"^(?:change|switch|set|make|swap)\s+(?:your |the |my )?(?:voice|speaker)\s*(?:to|as|into|for me to)?\s*(.*)$")
_VOICE_USE = re.compile(r"^(?:use|switch to|speak (?:as|in|like|with)|talk (?:as|in|like|with)|sound like|be)\s+(.+?)(?:'s)?(?: voice)?$")
_VOICE_NEXT = re.compile(r"^(?:another voice|next voice|try another voice|different voice|a different voice|"
                         r"change (?:your )?voice|switch (?:your )?voice)$")
_VOICE_LIST = re.compile(r"^(?:what|which) voices (?:do you (?:have|got)|are there|can you (?:use|do))$|^(?:list|show) (?:your |the )?voices$")
_FASTER = re.compile(r"^(?:(?:speak|talk|say it|read)\s+(?:a (?:bit|little) |much |way )?(?:faster|quicker)|speed up (?:your )?(?:voice|speech|talking)|"
                     r"(?:faster|quicker) please)$")
_SLOWER = re.compile(r"^(?:(?:speak|talk|say it|read)\s+(?:a (?:bit|little) |much |way )?(?:slower|more slowly)|slow down (?:your )?(?:voice|speech|talking)|"
                     r"(?:slower|more slowly) please)$")
_NORMAL = re.compile(r"^(?:(?:speak|talk) (?:at )?(?:a )?normal(?: speed| pace)?|normal (?:speech )?(?:speed|pace)|reset (?:your )?(?:speed|pace))$")
_LOUDER = re.compile(r"^(?:(?:speak|talk) (?:a (?:bit|little) |much )?(?:louder|up)|speak up|louder please|raise your voice)$")
_QUIETER = re.compile(r"^(?:(?:speak|talk) (?:a (?:bit|little) |much )?(?:quieter|softer|lower)|quieter please|lower your voice)$")
_BIG = re.compile(r"\b(?:much|way)\b")

SPEED_STEP, SPEED_BIG, SPEED_MIN, SPEED_MAX = 0.1, 0.25, 0.6, 1.6
VOL_STEP = 0.15


def _norm(text: str) -> str:
    t = _WAKE.sub("", str(text or "").strip())
    t = _POLITE.sub("", t.lower().strip())
    t = _TAIL.sub("", t)
    return re.sub(r"\s+", " ", t.replace("’", "'")).strip()


def resolve_voice(phrase: str, current: str = DEFAULT_VOICE) -> Optional[str]:
    """A voice id for 'atlas', 'isla's voice', 'a british female voice', 'hindi male'... or None."""
    p = re.sub(r"[^\w\s]", " ", phrase.lower()).strip()
    for v in VOICES.values():
        if re.search(rf"\b(?:{re.escape(v.id)}|{re.escape(v.name.lower())})\b", p):
            return v.id
    female = bool(re.search(r"\b(?:female|woman|lady|girl|she)\b", p))
    male = bool(re.search(r"\b(?:male|man|guy|boy|he|butler|gentleman)\b", p)) and not female
    if re.search(r"\b(?:hindi|hinglish|indian|desi)\b", p):
        return "arjun" if male else "meera"
    if re.search(r"\b(?:american|us|usa)\b", p):
        return "aria"
    if re.search(r"\b(?:british|english|uk|butler|posh)\b", p) or female or male:
        return "isla" if female else "atlas"
    return None


def parse_command(text: str, current: str = DEFAULT_VOICE) -> Optional[dict]:
    """An instant talkback command in `text`, or None. Pure: nothing is changed here."""
    t = _norm(text)
    if not t or len(t.split()) > 12:
        return None
    if _ON.match(t):
        return {"op": "on"}
    if _OFF.match(t):
        return {"op": "off"}
    if _VOICE_LIST.match(t):
        return {"op": "voices"}
    if _VOICE_NEXT.match(t):
        return {"op": "voice", "voice": None}
    m = _VOICE_SET.match(t)
    if m and m.group(1).strip():
        return {"op": "voice", "voice": resolve_voice(m.group(1)), "asked": m.group(1).strip()}
    m = _VOICE_USE.match(t)
    if m and re.search(r"\bvoice\b|\b(?:" + "|".join(VOICES) + r")\b", t):
        return {"op": "voice", "voice": resolve_voice(m.group(1)), "asked": m.group(1).strip()}
    if _NORMAL.match(t):
        return {"op": "speed", "to": 1.0}
    if _FASTER.match(t):
        return {"op": "speed", "by": SPEED_BIG if _BIG.search(t) else SPEED_STEP}
    if _SLOWER.match(t):
        return {"op": "speed", "by": -(SPEED_BIG if _BIG.search(t) else SPEED_STEP)}
    if _LOUDER.match(t):
        return {"op": "volume", "by": VOL_STEP}
    if _QUIETER.match(t):
        return {"op": "volume", "by": -VOL_STEP}
    return None


VOICE_HELLO = {
    "atlas": "Atlas here. At your service.", "sterling": "Sterling here. How may I help?",
    "isla": "Isla here. Lovely to meet you.", "aria": "Aria here. What shall we do?",
    "meera": "नमस्ते, मैं मीरा हूँ।", "arjun": "नमस्ते, मैं अर्जुन हूँ।", "alba": "Alba here. Ready when you are.",
}


# ------------------------------------------------------------------------------------------- echo

def _words(t: str) -> list:
    # what speech-to-text writes for symbols Nimbus says out loud ("drive mode + Quickshell" comes back as "plus")
    t = str(t).lower().replace("+", " plus ").replace("&", " and ").replace("@", " at ").replace("%", " percent ")
    return re.findall(r"[\w']+", t)


def looks_like_echo(heard: str, spoken: list) -> bool:
    """Is `heard` (a transcript) mostly the sentences Nimbus just spoke?"""
    h = " ".join(_words(heard))
    if not h:
        return False
    for s in spoken:
        sw = " ".join(_words(s))
        if not sw:
            continue
        if len(h.split()) >= 2 and h in sw:  # a fragment of it
            return True
        hj, sj = h.replace(" ", ""), sw.replace(" ", "")   # "quick shell" heard for "Quickshell" said
        if len(hj) >= 8 and hj in sj:
            return True
        if difflib.SequenceMatcher(None, h, sw).ratio() >= 0.6:
            return True
        # most of what was heard is a stretch of what was said (a fragment of a long sentence, a word or two off)
        if len(h.split()) >= 3 and len(hj) >= 10:
            m = difflib.SequenceMatcher(None, hj, sj).find_longest_match(0, len(hj), 0, len(sj))
            if m.size >= 0.8 * len(hj):
                return True
    return False


# ------------------------------------------------------------------------------------------- engine choice

def default_factory(cfg: TalkbackConfig, raw: dict, pcm_tap=None):
    """(engine, sink, engine_name). A missing engine or audio library is an EngineUnavailable, never a crash."""
    from . import engines, output
    engine = engines.resolve_engine(cfg.engine, online=raw.get("online"), system_kind=str(raw.get("system_engine") or ""),
                                    system_voice=str(raw.get("system_voice") or ""))
    return engine, output.SpeakerSink(pcm_tap=pcm_tap), getattr(engine, "name", cfg.engine)


# ------------------------------------------------------------------------------------------- the controller

class Talkback:
    """Owns the SpeechQueue for the daemon. Everything here returns quickly; engine loading happens on a thread."""

    def __init__(self, tts: Optional[dict], emit: Callable[[str, object], None],
                 headset: Callable[[], bool] = lambda: False, windows: Callable[[], list] = lambda: [],
                 save: Callable[[dict], None] = lambda d: None, factory: Callable = default_factory,
                 gate_tail: float = GATE_TAIL, log: Callable[[str], None] = lambda s: None,
                 signal: Optional[SelfVoiceSignal] = None) -> None:
        self.raw: dict = dict(tts) if isinstance(tts, dict) else {}
        self.cfg = TalkbackConfig.from_dict(self.raw)
        self._emit, self._headset, self._windows, self._save = emit, headset, windows, save
        self._factory, self._gate_tail, self._log = factory, gate_tail, log
        self._signal = signal if signal is not None else SelfVoiceSignal()
        self._shaper = self._make_shaper()
        self._lock = threading.RLock()
        self._q: Optional[SpeechQueue] = None
        self._engine_name = ""
        self._building = False
        self._unavailable = ""           # why the engine cannot start; cleared when the settings change
        self._pending: deque = deque()   # (text, kind, voice id, time) said while the engine loads
        self._spoken: deque = deque(maxlen=3)
        self._speech_end = 0.0
        self._speaking = False
        self._gated = False
        self._gate_timer: Optional[threading.Timer] = None
        self._idle_timer: Optional[threading.Timer] = None
        self._quiet = ""
        self._previewing = ""
        self._ack_once = ""              # the one status line that must not be spoken (see read_aloud)
        self._dl: dict = {"state": "idle", "percent": 0, "stage": "", "error": ""}   # the voice download
        self.first_audio_ms: Optional[int] = None
        self._closed = False

    # -- config

    @property
    def enabled(self) -> bool:
        return self.cfg.enabled

    @property
    def speaking(self) -> bool:
        return self._speaking

    def _opt(self, key: str, default):
        v = self.raw.get(key, default)
        return default if v is None else v

    @property
    def barge_in(self) -> bool:
        return self._opt("barge_in", True) is not False

    def _apply(self, **changes) -> None:
        """Change settings: rebuild the config, tell the queue, persist, tell the shell."""
        with self._lock:
            was_enabled = self.cfg.enabled
            before = tuple(self.raw.get(k) for k in ("engine", "system_engine", "system_voice"))
            self.raw.update(changes)
            self.cfg = TalkbackConfig.from_dict({**self.raw, "enabled": self.raw.get("enabled") is True})
            self.raw.update(self.cfg.to_dict())
            self._unavailable = ""
            self._shaper = self._make_shaper()
            q = self._q
            moved = before != tuple(self.raw.get(k) for k in ("engine", "system_engine", "system_voice"))
        if q and moved:  # another engine or system voice: the next line builds it afresh
            self.stop("engine changed")
            self._unload_later(0)
        elif q:
            q.apply_config(self._qcfg())
        if was_enabled and not self.cfg.enabled:
            self.stop("talkback turned off")
            self._unload_later(0)
        try:
            self._save(dict(self.raw))
        except Exception:  # noqa: BLE001
            pass
        self._push_state()

    def _make_shaper(self) -> TextShaper:
        p = self.raw.get("persona") if isinstance(self.raw.get("persona"), dict) else {}
        try:
            persona = Persona(**{k: p[k] for k in ("formality", "wit", "address") if k in p})
        except (TypeError, ValueError):
            persona = Persona()
        return TextShaper(persona, max_words=self.cfg.max_words)

    def _qcfg(self) -> TalkbackConfig:
        """The queue always runs 'enabled' (so a preview works with talkback off); this class enforces the switch."""
        c = TalkbackConfig.from_dict({**self.cfg.to_dict(), "enabled": True})
        return c

    def _state(self, **kw) -> None:
        self._emit("tts_state", kw)

    def _msg(self, text: str) -> None:
        self._emit("tts_msg", {"text": text})

    def _push_state(self) -> None:
        st = self.status()
        for k in ("voices", "speaking"):
            st.pop(k)
        self._state(**st)
        self.push_page()

    # -- Settings > Voice (see page.py)

    def page(self) -> dict:
        """The `tts` event for the settings page: engines, voices, speed, the replies switch, the download."""
        with self._lock:
            dl = dict(self._dl)
        return _page.describe(self.raw, dl)

    def push_page(self) -> None:
        try:
            self._emit("tts", self.page())
        except Exception as e:  # noqa: BLE001  (a settings page must never break speech)
            self._log(f"talkback page: {e}")

    def page_set(self, ch: dict) -> None:
        """The page's changes: {engine, voice, rate, replies}. 'replies' is Talkback's own on/off switch."""
        if not isinstance(ch, dict):
            return
        out: dict = {}
        if ch.get("engine") in _page.ENGINE_CHOICES:
            out["engine"] = ch["engine"]
            if ch["engine"] != self.raw.get("engine"):
                out["system_voice"] = ""        # another engine's voice name means nothing here
        if "replies" in ch:
            out["enabled"] = ch["replies"] is True
        if isinstance(ch.get("rate"), (int, float)) and not isinstance(ch.get("rate"), bool):
            out["speed"] = float(ch["rate"])
        v = ch.get("voice")
        if isinstance(v, str) and v:
            if v in VOICES and get_voice(v).engine in ("kokoro", "pocket") and self.page()["active"] != "system":
                out["voice"] = v
            else:
                out["system_voice"] = v
        if out:
            self._apply(**out)
            if self.cfg.enabled:
                self.warm()

    def download_voices(self) -> None:
        """Fetch the Kokoro weights and voice files (about 350 MB, once) on a thread, reporting progress to the page."""
        with self._lock:
            if self._dl.get("state") == "running" or self._closed:
                return
            self._dl = {"state": "running", "percent": 0, "stage": "Starting the download", "error": ""}
        self.push_page()
        threading.Thread(target=self._download, name="talkback-download", daemon=True).start()

    def _download(self) -> None:
        last = [-1]

        def progress(stage: str, percent: int) -> None:
            with self._lock:
                self._dl.update(stage=stage, percent=int(percent))
            if int(percent) != last[0] and (int(percent) - last[0] >= 1 or percent >= 100):
                last[0] = int(percent)
                self.push_page()
        try:
            _page.download_voices(progress)
        except Exception as e:  # noqa: BLE001
            with self._lock:
                self._dl = {"state": "error", "percent": 0, "stage": "", "error": str(e) or e.__class__.__name__}
            self._log(f"talkback download failed: {e}")
            self._msg("Voice download failed: " + (str(e) or e.__class__.__name__))
            self.push_page()
            return
        with self._lock:
            self._dl = {"state": "done", "percent": 100, "stage": "Voices ready", "error": ""}
            self._unavailable = ""
        self._msg("Voices downloaded.")
        self.push_page()
        if self.cfg.enabled:
            self.warm()

    def voices(self) -> list:
        return self.status()["voices"]

    def status(self) -> dict:
        v = get_voice(self.cfg.voice)
        cpu = self._engine_name == "pocket"
        return {"enabled": self.cfg.enabled, "voice": v.id, "speed": self.cfg.speed, "volume": self.cfg.volume,
                "speak": self._opt("speak", "answers"), "barge_in": self.barge_in, "device": self.cfg.output_device,
                "engine": self._engine_name or self.cfg.engine, "ready": bool(self._q) and not self._building,
                "loading": self._building, "unavailable": self._unavailable, "speaking": self._speaking,
                "first_audio_ms": self.first_audio_ms, "quiet": self._quiet,
                "voices": [{"id": x.id, "name": x.name, "style": x.style, "lang": x.lang, "beta": x.beta, "note": x.note}
                           for x in list_voices(cpu_engine=cpu)]}

    # -- building the queue (never on the caller's thread)

    def warm(self) -> None:
        """Start loading the engine now, so the first line is quick. Only when talkback is on."""
        if self.cfg.enabled:
            self._ensure()

    def _ensure(self) -> None:
        with self._lock:
            if self._q or self._building or self._unavailable or self._closed:
                return
            self._building = True
        threading.Thread(target=self._build, name="talkback-build", daemon=True).start()

    def _build(self) -> None:
        try:
            engine, sink, name = self._factory(self.cfg, self.raw, self._signal.pcm_tap)
            sink.open(self.cfg.output_device)
            sink.set_volume(self.cfg.volume)
            q = SpeechQueue(engine, sink, self._qcfg(), on_event=chain(self._signal.on_event, self._on_queue_event))
            engine.warmup()
        except Exception as e:  # noqa: BLE001
            with self._lock:
                self._building = False
                self._unavailable = str(e) or e.__class__.__name__
                self._pending.clear()
            self._log(f"talkback unavailable: {self._unavailable}")
            self._msg("Voice engine unavailable: " + self._unavailable)
            self._emit("say", "I could not start my voice. The text is on screen.")
            self._push_state()
            return
        with self._lock:
            if self._closed:
                q.close()
                return
            self._q, self._engine_name, self._building = q, name, False
            pend, self._pending = list(self._pending), deque()
        self._push_state()
        now = time.monotonic()
        for text, kind, vid, at in pend:
            if now - at < PENDING_TTL:
                q.say(text, kind, self._voice_for(vid))

    def _unload_later(self, seconds: float) -> None:
        with self._lock:
            if self._idle_timer:
                self._idle_timer.cancel()
            if seconds <= 0:
                q, self._q, self._engine_name = self._q, None, ""
                self._idle_timer = None
            else:
                t = self._idle_timer = threading.Timer(seconds, self._unload_if_idle)
                t.daemon = True
                t.start()
                return
        if q:
            threading.Thread(target=q.close, daemon=True).start()

    def _unload_if_idle(self) -> None:
        if not self._speaking:
            self._unload_later(0)
            self._push_state()

    # -- queue events (worker threads)

    def _on_queue_event(self, name: str, **info) -> None:
        if name == "speaking_started":
            with self._lock:
                self._speaking = True
                if self._gate_timer:
                    self._gate_timer.cancel()
                    self._gate_timer = None
                if self._idle_timer:
                    self._idle_timer.cancel()
                    self._idle_timer = None
                self._gated = not self._headset()
            pv = {"preview": self._previewing} if self._previewing else {}
            self._state(speaking=True, gate=self._gated, **pv)
        elif name == "first_audio":
            self.first_audio_ms = int(info.get("ms", 0))
            self._state(first_audio_ms=self.first_audio_ms)
        elif name == "speaking_stopped":
            with self._lock:
                self._speaking = False
                self._speech_end = time.monotonic()
                gated = self._gated
                if gated:
                    self._gate_timer = threading.Timer(self._gate_tail, self._release_gate)
                    self._gate_timer.daemon = True
                    self._gate_timer.start()
            self._previewing = ""
            self._state(speaking=False, interrupted=bool(info.get("interrupted")), gate=gated)
            mins = self._opt("idle_unload_min", 10)
            if isinstance(mins, (int, float)) and mins > 0 and not self._closed:
                self._unload_later(mins * 60)
        elif name == "error":
            self._log(f"talkback error: {info.get('error')}")
            self._msg("Speech error: " + str(info.get("error")))

    def _release_gate(self) -> None:
        with self._lock:
            if self._speaking or not self._gated:
                return
            self._gated = False
        self._state(gate=False)

    # -- speaking

    def _voice_for(self, voice_id: Optional[str]) -> str:
        """A voice whose engine is not the one that started (CPU fallback) is replaced by that engine's own voice."""
        v = get_voice(voice_id or self.cfg.voice)
        if self._engine_name and v.engine != self._engine_name:
            v = next((x for x in VOICES.values() if x.engine == self._engine_name), v)
        return v.id

    def say(self, text: object, kind: str = "answer") -> Optional[str]:
        """Speak a line shown on screen. Returns the text that was queued, or None (off, quiet, nothing to say)."""
        if self._ack_once and str(text or "").strip() == self._ack_once:  # the line announcing a read-aloud: not read out too
            self._ack_once = ""
            return None
        if not self.cfg.enabled or self._closed:
            return None
        reason = quiet_reason(self._windows(), self._opt("quiet", {}))
        if reason != self._quiet:
            self._quiet = reason
            self._state(quiet=reason)
        if reason:
            return None
        if self._unavailable:
            return None
        sp = self._shaper.shape(str(text or ""), kind, self.cfg.voice)  # trims, normalises, routes Hindi, short errors
        prepared = sp.spoken.strip()
        if not prepared:
            return None
        self._remember(prepared)
        self._enqueue(prepared, kind, sp.voice)
        return prepared

    def read_aloud(self, text: str, ack: str = "") -> bool:
        """Read text the user asked to hear (the selection, the clipboard) even while talkback is off, like a preview. The
        text is spoken as it is (trimmed to a spoken length, not shortened like a reply). `ack` is the status line the
        daemon is about to show for it; that one line is not spoken a second time. False when there is nothing to say."""
        line = " ".join(str(text or "").split())[:1200].strip()
        if not line or self._closed:
            return False
        self._unavailable = ""
        self._ack_once = ack.strip()
        self._remember(line)
        self._enqueue(line, "answer", self._voice_for(None))
        return True

    def _enqueue(self, text: str, kind: str, voice: Optional[str] = None) -> None:
        self._cancel_idle()
        q = self._q
        if q:
            self._signal.note_text(text)
            q.say(text, kind, self._voice_for(voice))
            return
        with self._lock:
            if kind == "answer":
                self._pending = deque(p for p in self._pending if p[1] != "status")
            self._pending.append((text, kind, voice, time.monotonic()))
            while len(self._pending) > PENDING_MAX:
                self._pending.popleft()
        self._ensure()

    def _cancel_idle(self) -> None:
        with self._lock:
            if self._idle_timer:
                self._idle_timer.cancel()
                self._idle_timer = None

    def _remember(self, text: str) -> None:
        for s in _SENT.split(text):
            if s.strip():
                self._spoken.append(s.strip())

    def preview(self, voice: Optional[str] = None, text: str = "") -> None:
        """Play a sample (the voice's hello line, or `text`) even while talkback is off: the user is choosing.
        It ignores the quiet rules and uses the speed and volume now in the settings."""
        v = get_voice(voice or self.cfg.voice)
        line = self._shaper.shape(text, "answer", v.id).spoken if str(text).strip() else ""
        line = line or VOICE_HELLO.get(v.id, f"{v.name} here.")
        self._unavailable = ""  # the user asks again: try the engine once more
        self._previewing = v.id
        self._remember(line)
        self._enqueue(line, "answer", v.id)

    def on_emit(self, ev: str, data: object) -> None:
        """Called after every emit() of the daemon. Cheap; speaking is queued, never waited for."""
        if not self.cfg.enabled:
            return
        try:
            if ev == "say":
                self.say(data)
            elif ev == "confirm" and isinstance(data, dict):
                s = str(data.get("summary", "")).strip().splitlines()
                line = s[0] if s else ""
                self.say(line if 0 < len(line.split()) <= self.cfg.max_words // 2 and not looks_like_error(line)
                         else "I need your confirmation. It is on screen.")
            elif ev == "status" and self._opt("speak", "answers") == "all" and isinstance(data, str):
                self.say(data, "status")
        except Exception as e:  # noqa: BLE001  (never let speech break the assistant)
            self._log(f"talkback on_emit: {e}")

    # -- barge-in and the listener

    def stop(self, reason: str = "") -> bool:
        """Silence now and drop everything queued. True if something was speaking or waiting."""
        with self._lock:
            had = bool(self._pending)
            self._pending.clear()
        q = self._q
        was = q.stop() if q else False
        if was or had:
            self._log(f"talkback stopped: {reason}")
        return was or had

    def user_speaking(self) -> bool:
        """The listener heard the user start talking while Nimbus speaks (headset or echo-cancelled mic)."""
        return self.stop("user speaking") if self.barge_in and self._speaking else False

    def heard_stop_word(self) -> bool:
        """The user said 'stop' / 'cancel' / ...: cut speech. True if speech was cut."""
        return self.stop("you said stop")

    def is_echo(self, text: str) -> bool:
        """Is this transcript Nimbus's own voice picked up by the mic (during speech, or within 3 s after)?"""
        if not self._spoken:
            return False
        if not (self._speaking or time.monotonic() - self._speech_end < ECHO_WINDOW):
            return False
        return looks_like_echo(text, list(self._spoken))

    # -- instant commands

    def command(self, text: str) -> Optional[str]:
        """Run an instant talkback command. Returns what Nimbus says back, or None if `text` is not one."""
        c = parse_command(text, self.cfg.voice)
        if not c:
            return None
        op = c["op"]
        if op == "on":
            if self.cfg.enabled:
                return "Talkback is already on."
            self._apply(enabled=True)
            self.warm()
            return get_voice(self.cfg.voice).name + " here. I will talk back."
        if op == "off":
            if not self.cfg.enabled:
                return "Talkback is already off."
            self._apply(enabled=False)
            return "Talkback is off. Say talk to me to bring my voice back."
        if op == "voices":
            names = [v.name for v in list_voices(cpu_engine=self._engine_name == "pocket")]
            return "I have " + ", ".join(names[:-1]) + " and " + names[-1] + ". I am using " + get_voice(self.cfg.voice).name + "."
        if op == "voice":
            ids = [v.id for v in list_voices(cpu_engine=self._engine_name == "pocket")]
            vid = c.get("voice")
            if vid is None and not c.get("asked"):  # "another voice": the next one in the list
                cur = ids.index(self.cfg.voice) if self.cfg.voice in ids else -1
                vid = ids[(cur + 1) % len(ids)]
            if vid is None or vid not in ids:
                return f"I do not have a voice called {c.get('asked')}. Try " + ", ".join(
                    v.name for v in list_voices()[:-1]) + " or " + list_voices()[-1].name + "."
            self._apply(voice=vid)
            if not self.cfg.enabled:
                return f"Voice set to {get_voice(vid).name}. Say talk to me to hear it."
            return VOICE_HELLO.get(vid, f"{get_voice(vid).name} here.")
        if op == "speed":
            new = c["to"] if "to" in c else self.cfg.speed + c["by"]
            new = round(min(SPEED_MAX, max(SPEED_MIN, new)), 2)
            if new == self.cfg.speed:
                return "That is as " + ("fast" if c.get("by", 0) > 0 else "slow") + " as I go."
            self._apply(speed=new)
            return "Normal pace." if c.get("to") == 1.0 else ("Faster." if c["by"] > 0 else "Slower.")
        if op == "volume":
            new = round(min(1.0, max(0.1, self.cfg.volume + c["by"])), 2)
            if new == self.cfg.volume:
                return "That is as " + ("loud" if c["by"] > 0 else "quiet") + " as I go."
            self._apply(volume=new)
            return "Louder." if c["by"] > 0 else "Quieter."
        return None

    # -- the settings page

    FORMALITY = ("casual", "polished", "formal")

    def configure(self, tts: dict) -> None:
        """The shell's tts block: enabled, voice, speed, volume, formality (0 casual .. 1 formal), and optionally
        device, engine, speak, barge_in, quiet, max_words, persona."""
        if not isinstance(tts, dict):
            return
        ch = {k: tts[k] for k in ("enabled", "voice", "speed", "volume", "engine", "speak", "barge_in", "quiet",
                                   "max_words", "persona") if k in tts}
        if "device" in tts:
            ch["output_device"] = tts["device"] or None
        f = tts.get("formality")
        if isinstance(f, (int, float)) and not isinstance(f, bool):
            persona = dict(self.raw.get("persona") or {})
            persona["formality"] = self.FORMALITY[0 if f < 0.34 else 1 if f < 0.67 else 2]
            ch["persona"], ch["formality"] = persona, float(f)
        if "enabled" in ch:
            ch["enabled"] = ch["enabled"] is True
        self._apply(**ch)
        if self.cfg.enabled:
            self.warm()

    def handle(self, o: dict) -> None:
        """A command from the shell: tts_config {tts}, tts_preview {voice, text}, tts_stop, tts_speaking."""
        cmd = str(o.get("cmd", ""))
        if cmd == "tts_config":
            self.configure(o.get("tts") or {})
        elif cmd == "tts_preview":
            self.preview(o.get("voice"), str(o.get("text") or ""))
        elif cmd == "tts_get":
            self.push_page()
        elif cmd == "tts_set":
            self.page_set(o.get("changes") or {})
        elif cmd == "tts_download":
            self.download_voices()
        elif cmd == "tts_stop":
            self._previewing = ""
            self.stop("stop button")
            self._state(speaking=False)
        elif cmd == "tts_speaking":  # the listener: the user started talking
            self.user_speaking()

    def close(self) -> None:
        self._closed = True
        for t in (self._gate_timer, self._idle_timer):
            if t:
                t.cancel()
        q, self._q = self._q, None
        if q:
            q.close()
        if self._gated:
            self._gated = False
            self._state(gate=False)
