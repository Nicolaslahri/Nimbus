"""Talkback core: engine and sink interfaces, voice registry, config, chunking and the speech queue.

No audio libraries are imported here, so the whole module is testable with the fakes in testing.py.

Flow: SpeechQueue.say(text) -> chunk_text -> Engine.stream(chunk) yields Audio -> Sink.write(Audio).
Synthesis runs one thread ahead of playback, so the next chunk is made while the current one plays.
SpeechQueue.stop() is the barge-in call: it cancels the engine, silences the sink and drops everything queued.
"""
from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass, field, fields
from typing import Callable, Dict, Iterator, List, Optional

# ---------------------------------------------------------------------------------------------- audio

@dataclass
class Audio:
    """A piece of mono 16-bit little-endian PCM."""
    pcm: bytes
    rate: int = 24000

    @property
    def seconds(self) -> float:
        return len(self.pcm) / 2 / self.rate if self.rate else 0.0


# ---------------------------------------------------------------------------------------------- voices

@dataclass(frozen=True)
class Voice:
    id: str                    # stable key stored in config.json
    name: str                  # shown in the picker
    style: str                 # one-line description
    engine: str                # engine adapter name: kokoro | pocket | qwen
    engine_voice: str          # the engine's own voice id; "a:0.6,b:0.4" style blends are the engine's business
    lang: str = "en"           # en | hi
    speed: float = 1.0         # voice's own speed, multiplied by the user's speed
    beta: bool = False
    note: str = ""             # licence or quality remark for the settings page
    cpu_only: bool = False     # shown only when the CPU engine is active


DEFAULT_VOICE = "atlas"

VOICES: Dict[str, Voice] = {v.id: v for v in (
    Voice("atlas", "Atlas", "British male butler", "kokoro", "bm_george", speed=0.95),
    Voice("sterling", "Sterling", "British male, original blend", "kokoro", "bm_george:0.6,bm_fable:0.4"),
    Voice("isla", "Isla", "British female", "kokoro", "bf_emma"),
    Voice("aria", "Aria", "American female", "kokoro", "af_heart"),
    Voice("meera", "Meera", "Hindi female", "kokoro", "hf_alpha", lang="hi", beta=True,
          note="Needs Devanagari text"),
    Voice("arjun", "Arjun", "Hindi male", "kokoro", "hm_omega", lang="hi", beta=True,
          note="Needs Devanagari text; weaker than Meera"),
    Voice("alba", "Alba", "CPU fallback voice", "pocket", "alba", cpu_only=True, note="Pocket TTS, CC-BY-4.0"),
)}


def get_voice(voice_id: Optional[str]) -> Voice:
    """Registry lookup; an unknown or empty id gives the default voice."""
    return VOICES.get(voice_id or "") or VOICES[DEFAULT_VOICE]


def list_voices(cpu_engine: bool = False) -> List[Voice]:
    """Voices for the picker. The CPU-only voice shows only when the CPU engine is active."""
    return [v for v in VOICES.values() if cpu_engine or not v.cpu_only]


# ---------------------------------------------------------------------------------------------- config

def _clamp(x, lo, hi, default):
    try:
        return max(lo, min(hi, float(x)))
    except (TypeError, ValueError):
        return default


@dataclass
class TalkbackConfig:
    """The `tts` block of config.json. Talkback is OFF unless enabled is explicitly true."""
    enabled: bool = False
    voice: str = DEFAULT_VOICE
    speed: float = 1.0               # 0.5 .. 2.0, multiplied with the voice's own speed
    volume: float = 1.0              # 0.0 .. 1.0
    output_device: Optional[str] = None   # None = system default
    engine: str = "auto"             # auto | kokoro | pocket | system | qwen
    max_words: int = 40              # longer lines get summarised by the caller; the queue only reports it
    first_chunk_min_words: int = 4

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "TalkbackConfig":
        d = d if isinstance(d, dict) else {}
        known = {f.name for f in fields(cls)}
        c = cls(**{k: v for k, v in d.items() if k in known})
        c.enabled = d.get("enabled") is True
        c.voice = get_voice(c.voice).id
        c.speed = _clamp(c.speed, 0.5, 2.0, 1.0)
        c.volume = _clamp(c.volume, 0.0, 1.0, 1.0)
        c.output_device = c.output_device or None
        c.engine = c.engine if c.engine in ("auto", "kokoro", "pocket", "system", "qwen") else "auto"
        c.max_words = int(_clamp(c.max_words, 5, 200, 40))
        c.first_chunk_min_words = int(_clamp(c.first_chunk_min_words, 1, 12, 4))
        return c

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


# ---------------------------------------------------------------------------------------------- interfaces

class EngineUnavailable(RuntimeError):
    """Raised by an engine when its model, library or hardware is missing."""


class Engine:
    """TTS engine adapter. Subclass for Kokoro, Pocket, Qwen. Methods may be called from worker threads."""
    name = "base"

    def available(self) -> bool:
        return True

    def warmup(self) -> None:
        """Load the model. Called off the main thread, never blocks the assistant."""

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        """Yield Audio pieces for one chunk of text as they are produced. Must stop yielding soon after cancel()."""
        raise NotImplementedError

    def cancel(self) -> None:
        """Abort the synthesis in progress. Safe to call from any thread, at any time."""

    def close(self) -> None:
        """Free the model (VRAM)."""


class Sink:
    """Audio output. The real one wraps a sounddevice OutputStream."""

    def open(self, device: Optional[str] = None) -> None: ...

    def write(self, audio: Audio) -> None:
        """Play; may block until the device buffer accepts the audio."""
        raise NotImplementedError

    def stop(self) -> None:
        """Silence now: drop buffered audio and fade the cut. Safe from any thread."""

    def set_volume(self, volume: float) -> None: ...

    def drain(self) -> None:
        """Block until everything written has been played (or stop() was called)."""

    def close(self) -> None: ...


_ENGINES: Dict[str, Callable[[], Engine]] = {}


def register_engine(name: str, factory: Callable[[], Engine]) -> None:
    _ENGINES[name] = factory


def create_engine(name: str) -> Engine:
    if name not in _ENGINES:
        raise EngineUnavailable(f"no engine registered as {name!r}")
    return _ENGINES[name]()


# ---------------------------------------------------------------------------------------------- chunking

_ABBREV = {"mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e", "approx", "no", "inc"}
_SENT_END = ".!?…।"
_CLAUSE = ",;:—–" + _SENT_END


def _sentences(text: str) -> List[str]:
    """Split on sentence ends followed by whitespace (so 3.5 and file.py stay whole); skip common abbreviations."""
    out, start = [], 0
    for m in re.finditer(r"[%s]+[\"')\]]*\s+" % re.escape(_SENT_END), text):
        head = text[start:m.start() + 1].rstrip()
        last = re.split(r"\s+", head)[-1].rstrip(_SENT_END).lower() if head else ""
        if text[m.start()] == "." and last in _ABBREV:
            continue
        out.append(text[start:m.end()].strip())
        start = m.end()
    tail = text[start:].strip()
    if tail:
        out.append(tail)
    return [s for s in out if s]


def _split_at_clause(words: List[str], min_words: int) -> int:
    """Index after the first word ending in clause punctuation with >= min_words words so far; 0 if none."""
    for i, w in enumerate(words):
        if i + 1 >= min_words and w[-1:] in _CLAUSE and i + 1 < len(words):
            return i + 1
    return 0


def chunk_text(text: str, first_min_words: int = 4, max_chunk_words: int = 30, first_max_words: int = 12) -> List[str]:
    """Cut text into speakable chunks, first one as short as sensible so audio starts fast.

    The first chunk ends at the first clause boundary with at least first_min_words words (or the end of the
    sentence). Later chunks are sentences; sentences of under 3 words merge into the next one; sentences over
    max_chunk_words are cut at commas, then by word count.
    """
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    sents = _sentences(text)
    chunks: List[str] = []
    # first chunk: clause boundary inside the first sentence
    words = sents[0].split(" ")
    cut = _split_at_clause(words[:first_max_words], first_min_words) if len(words) > first_min_words else 0
    if cut:
        chunks.append(" ".join(words[:cut]))
        sents[0] = " ".join(words[cut:])
    # remaining sentences: tiny ones (under 3 words) merge into the next one, long ones are cut
    sents = [x for x in sents if x]
    pending = ""
    for i, s in enumerate(sents):
        s = (pending + " " + s).strip() if pending else s
        pending = ""
        if len(s.split()) < 3 and i < len(sents) - 1:
            pending = s
            continue
        chunks.extend(_split_long(s, max_chunk_words))
    return [c for c in chunks if c.strip()]


def _split_long(s: str, limit: int) -> List[str]:
    w = s.split()
    if len(w) <= limit:
        return [s]
    out, cur = [], []
    for word in w:
        cur.append(word)
        if len(cur) >= limit or (word[-1:] in ",;:—" and len(cur) >= limit // 2):
            out.append(" ".join(cur))
            cur = []
    if cur:
        out.append(" ".join(cur))
    return out


# ---------------------------------------------------------------------------------------------- queue

@dataclass
class _Item:
    id: int
    text: str
    kind: str                      # "answer" | "status"
    voice: Voice
    gen: int
    t_say: float = field(default_factory=time.monotonic)
    first_audio: bool = False


_END = object()


class SpeechQueue:
    """Speak lines in order without ever blocking the caller.

    Events (on_event(name, **info), called from worker threads, must not block):
      speaking_started   first audio of a burst is about to play; info: id
      first_audio        info: id, ms (say() to first write to the sink)
      speaking_stopped   queue ran dry or stop() cut it; info: interrupted (bool)
      line_done          one say() finished; info: id
      error              info: id, error (str); the queue carries on with the next line
    """

    def __init__(self, engine: Engine, sink: Sink, config: Optional[TalkbackConfig] = None,
                 on_event: Optional[Callable[..., None]] = None,
                 prep: Optional[Callable[[str], str]] = None, lookahead: int = 4):
        self.engine, self.sink = engine, sink
        self.config = config or TalkbackConfig()
        self.on_event = on_event
        self.prep = prep                                   # text cleanup (markdown, numbers); identity by default
        self._items: "queue.Queue[_Item]" = queue.Queue()
        self._audio: "queue.Queue[tuple]" = queue.Queue(maxsize=max(1, lookahead))
        self._lock = threading.Lock()
        self._gen = 0
        self._next_id = 0
        self._pending = 0                                  # lines said and not yet fully played
        self._speaking = False
        self._closed = False
        self._threads: List[threading.Thread] = []

    # -- public

    @property
    def speaking(self) -> bool:
        return self._speaking

    def start(self) -> "SpeechQueue":
        if not self._threads:
            for fn, nm in ((self._synth_loop, "talkback-synth"), (self._play_loop, "talkback-play")):
                t = threading.Thread(target=fn, name=nm, daemon=True)
                t.start()
                self._threads.append(t)
        return self

    def say(self, text: str, kind: str = "answer", voice: Optional[str] = None) -> Optional[int]:
        """Queue a line. Returns its id, or None when talkback is off or the text is empty. Never blocks."""
        if not self.config.enabled or self._closed:
            return None
        if self.prep:
            text = self.prep(text)
        if not (text or "").strip():
            return None
        if not self._threads:
            self.start()
        with self._lock:
            if kind == "answer":
                self._drop_queued_status()
            self._next_id += 1
            it = _Item(self._next_id, text, kind, get_voice(voice or self.config.voice), self._gen)
            self._pending += 1
            self._items.put(it)
            return it.id

    def stop(self) -> bool:
        """Barge-in: silence now, drop everything queued. Returns True if anything was speaking or queued."""
        with self._lock:
            was = self._pending > 0 or self._speaking
            self._gen += 1
            self._pending = 0
            was_speaking, self._speaking = self._speaking, False
        self.engine.cancel()
        self.sink.stop()
        self._drain(self._items)
        self._drain(self._audio)
        if was_speaking:
            self._emit("speaking_stopped", interrupted=True)
        return was

    def apply_config(self, config: TalkbackConfig) -> None:
        """Settings changed. Turning talkback off silences it at once."""
        was = self.config.enabled
        self.config = config
        self.sink.set_volume(config.volume)
        if was and not config.enabled:
            self.stop()

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Block until nothing is queued or playing (for tests and graceful exit)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self._pending == 0 and not self._speaking:
                return True
            time.sleep(0.002)
        return False

    def close(self) -> None:
        self._closed = True
        self.stop()
        self._items.put(None)       # type: ignore[arg-type]
        self._audio_put_nowait((self._gen, None, _END))
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads = []
        self.engine.close()
        self.sink.close()

    # -- internals

    def _emit(self, name: str, **info) -> None:
        if self.on_event:
            try:
                self.on_event(name, **info)
            except Exception:
                pass

    @staticmethod
    def _drain(q: "queue.Queue") -> None:
        try:
            while True:
                q.get_nowait()
        except queue.Empty:
            pass

    def _audio_put_nowait(self, entry) -> None:
        try:
            self._audio.put_nowait(entry)
        except queue.Full:
            pass

    def _drop_queued_status(self) -> None:
        """Called with the lock held: a new answer replaces status lines still waiting."""
        keep = []
        try:
            while True:
                it = self._items.get_nowait()
                if it is not None and it.kind == "status" and it.gen == self._gen:
                    self._pending -= 1
                else:
                    keep.append(it)
        except queue.Empty:
            pass
        for it in keep:
            self._items.put(it)

    def _put_audio(self, gen: int, entry) -> bool:
        """Bounded put that gives up as soon as the generation is stale (stop() was called)."""
        while gen == self._gen:
            try:
                self._audio.put((gen, *entry), timeout=0.02)
                return True
            except queue.Full:
                continue
        return False

    def _synth_loop(self) -> None:
        while True:
            it = self._items.get()
            if it is None:
                return
            if it.gen != self._gen:
                continue
            try:
                for chunk in chunk_text(it.text, self.config.first_chunk_min_words):
                    if it.gen != self._gen:
                        break
                    for audio in self.engine.stream(chunk, it.voice, it.voice.speed * self.config.speed):
                        if not self._put_audio(it.gen, (it, audio)):
                            break
                        if it.gen != self._gen:
                            break
            except Exception as e:      # engine failed: report, skip the line, keep the queue alive
                if it.gen == self._gen:
                    self._emit("error", id=it.id, error=f"{type(e).__name__}: {e}")
            self._put_audio(it.gen, (it, _END))

    def _play_loop(self) -> None:
        while True:
            gen, it, audio = self._audio.get()
            if audio is _END and it is None:
                return
            if gen != self._gen:
                continue
            if audio is _END:
                self._line_finished(it)
                continue
            if not it.first_audio:
                it.first_audio = True
                with self._lock:
                    started = not self._speaking and gen == self._gen
                    if started:
                        self._speaking = True
                if started:
                    self._emit("speaking_started", id=it.id)
                self._emit("first_audio", id=it.id, ms=(time.monotonic() - it.t_say) * 1000)
            try:
                self.sink.write(audio)
            except Exception as e:
                self._emit("error", id=it.id, error=f"{type(e).__name__}: {e}")

    def _line_finished(self, it: _Item) -> None:
        with self._lock:
            if it.gen != self._gen:
                return
            self._pending = max(0, self._pending - 1)
            last = self._pending == 0
        if last:
            self.sink.drain()           # only the final line waits for the device; lines in a row stay gapless
        with self._lock:
            if it.gen != self._gen:
                return
            ended = last and self._pending == 0 and self._speaking
            if ended:
                self._speaking = False
        self._emit("line_done", id=it.id)
        if ended:
            self._emit("speaking_stopped", interrupted=False)
