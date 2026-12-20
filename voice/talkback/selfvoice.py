"""Tell the listener when Nimbus is speaking, so it never hears itself and "stop" still gets through.

SelfVoiceSignal.on_event is a SpeechQueue on_event handler. On speaking_started / speaking_stopped it:
  * publishes tts.start{text} / tts.end on the listening bus (voice/listening: selfvoice, aec, barge stages),
  * sends "tts_start <text>" / "tts_end" lines to the legacy listen.py daemon through `listener_write`,
  * writes / removes a flag file any other process can poll with is_speaking(),
  * ducks other apps (optional, via Ducker).
Echo reference: `pcm_tap` (give it to SpeakerSink) publishes every played block as tts.pcm{pcm, sr, channels, t0},
which the AEC uses as the exact reference signal. connect_interrupt() makes the listener's tts.interrupt (it heard
"stop") call SpeechQueue.stop().
The bus is anything with publish(topic, payload) and subscribe(topic, fn); every call is guarded, so a broken
listener can never take speech down.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from typing import Callable, List, Optional

FLAG_MAX_AGE_S = 120.0     # a flag older than this is a crash leftover and is ignored


def default_flag_path() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "nimbus", "speaking.json")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return True                 # no cheap check; the age limit covers a crash
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def is_speaking(path: Optional[str] = None, now: Callable[[], float] = time.time) -> bool:
    """True while a live Nimbus process has the flag set. Safe for any process to call."""
    try:
        with open(path or default_flag_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return False
    if not d.get("speaking"):
        return False
    if now() - float(d.get("since", 0)) > FLAG_MAX_AGE_S:
        return False
    return _pid_alive(int(d.get("pid", 0)))


class SelfVoiceSignal:
    def __init__(self, bus=None, listener_write: Optional[Callable[[str], None]] = None, flag_path: Optional[str] = None,
                 ducker=None, clock: Optional[Callable[[], float]] = None, wall: Callable[[], float] = time.time):
        self.bus, self.listener_write, self.ducker = bus, listener_write, ducker
        self.flag_path = flag_path or default_flag_path()
        self._clock, self._wall = clock, wall
        self._texts: List[str] = []
        self._unsub: list = []

    # -- feed text: call with the same string given to SpeechQueue.say()
    def note_text(self, text: str) -> None:
        if text:
            self._texts.append(text)

    def on_event(self, name: str, **info) -> None:
        if name == "speaking_started":
            self._start()
        elif name == "speaking_stopped":
            self._end(bool(info.get("interrupted")))

    def pcm_tap(self, pcm: bytes, rate: int, t_play: float) -> None:
        """SpeakerSink pcm_tap: the exact audio about to play, for echo cancellation. t_play is on the sink clock."""
        self._publish("tts.pcm", {"pcm": pcm, "sr": rate, "channels": 1, "t0": t_play})

    def connect_interrupt(self, stop: Callable[[], object]) -> None:
        """Call stop() (SpeechQueue.stop) when the listener publishes tts.interrupt."""
        if self.bus is None:
            return
        try:
            self._unsub.append(self.bus.subscribe("tts.interrupt", lambda p=None: stop()))
        except Exception:
            pass

    def close(self) -> None:
        for u in self._unsub:
            try:
                if callable(u):
                    u()
            except Exception:
                pass
        self._unsub = []
        self._end(False)

    # -- internals
    def _start(self) -> None:
        text = " ".join(self._texts).strip()
        self._texts = []
        payload = {"text": text}
        if self._clock:
            payload["t"] = self._clock()
        self._publish("tts.start", payload)
        self._line("tts_start " + " ".join(text.split()))
        self._flag(True, text)
        if self.ducker is not None:
            try:
                self.ducker.duck()
            except Exception:
                pass

    def _end(self, interrupted: bool) -> None:
        self._texts = []
        payload = {"interrupted": interrupted}
        if self._clock:
            payload["t"] = self._clock()
        self._publish("tts.end", payload)
        self._line("tts_end")
        self._flag(False)
        if self.ducker is not None:
            try:
                self.ducker.restore()
            except Exception:
                pass

    def _publish(self, topic: str, payload: dict) -> None:
        if self.bus is None:
            return
        try:
            self.bus.publish(topic, payload)
        except Exception:
            pass

    def _line(self, line: str) -> None:
        if self.listener_write is None:
            return
        try:
            self.listener_write(line)
        except Exception:
            pass

    def _flag(self, on: bool, text: str = "") -> None:
        try:
            if on:
                os.makedirs(os.path.dirname(self.flag_path), exist_ok=True)
                tmp = f"{self.flag_path}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"speaking": True, "pid": os.getpid(), "since": self._wall(), "text": text[:200]}, f)
                os.replace(tmp, self.flag_path)
            else:
                os.remove(self.flag_path)
        except OSError:
            pass


def chain(*handlers: Optional[Callable[..., None]]) -> Callable[..., None]:
    """Combine several SpeechQueue on_event handlers (UI, logging, the self-voice signal) into one."""
    hs = [h for h in handlers if h]

    def run(name: str, **info) -> None:
        for h in hs:
            try:
                h(name, **info)
            except Exception:
                pass
    return run
