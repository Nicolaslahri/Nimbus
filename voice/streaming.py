"""Streaming voice activity, speculative decoding and pause-aware turn completion."""
from __future__ import annotations

import re
import time
from collections import deque

import numpy as np

if __package__:
    from .attention import SIDE_TALK, WAKE, hold_ms
else:
    from attention import SIDE_TALK, WAKE, hold_ms

RATE = 16000
FRAME = 512  # Silero's 32 ms input at 16 kHz
FRAME_MS = 32


class Detector:
    """Carry Silero state across frames. Use the VAD shipped with faster-whisper."""
    def __init__(self):
        from faster_whisper.vad import get_vad_model
        self.session = get_vad_model().session
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.reset()

    def reset(self):
        self.context = np.zeros(64, np.float32)
        self.h = self.c = np.zeros((1, 1, 128), np.float32)
        self.state = np.zeros((2, 1, 128), np.float32)

    def __call__(self, frame):
        x = np.concatenate((self.context, frame))[None, :]
        self.context = frame[-64:]
        if "h" in self.inputs:
            out, self.h, self.c = self.session.run(None, {"input": x, "h": self.h, "c": self.c})
        else:
            out, self.state = self.session.run(None, {"input": x, "state": self.state,
                                                       "sr": np.array(RATE, dtype=np.int64)})
        return float(out.flat[0])


class Decoder:
    """One encoder pass for language detection and greedy decoding of short commands."""
    def __init__(self, model, languages, fallback):
        from faster_whisper.tokenizer import Tokenizer
        self.model = model
        self.fallback = fallback
        multi = model.model.is_multilingual
        self.tokens = {lang: Tokenizer(model.hf_tokenizer, multi, task="transcribe", language=lang)
                       for lang in (languages or ["en"]) if multi or lang == "en"}
        # Turbo on CUDA loops over short utterances with a 4-second encoder
        # window. Padding adds compute, never an extra wait for microphone data.
        self.window = 30 if model.model.device == "cuda" else 4
        self.fast = bool(self.tokens)

    def __call__(self, audio):
        if self.fast:
            try:
                return self._short(audio, self.window)
            except (TypeError, AttributeError, RuntimeError, ValueError):
                # Older CTranslate2 builds can require a fixed encoder window.
                self.fast = False
        return self.fallback(audio, final=False)

    def _short(self, audio, minimum=4):
        m = self.model
        seconds = max(minimum, int(audio.size / RATE) + 2)
        features = m.feature_extractor(audio, padding=seconds * RATE - audio.size)
        encoded = m.encode(features)
        tok = next(iter(self.tokens.values()))
        if len(self.tokens) > 1:
            probs = dict(m.model.detect_language(encoded)[0])
            lang = max(self.tokens, key=lambda code: probs.get("<|" + code + "|>", 0.0))
            tok = self.tokens[lang]
        # Keep prompts short. Never include the wake word or a sensitive action.
        prompt = m.get_prompt(tok, [], without_timestamps=True,
                              hotwords="Volume up or down. Set a timer.")
        result = m.model.generate(encoded, [prompt], beam_size=1, max_length=len(prompt) + 72,
                                  return_scores=True, return_no_speech_prob=True,
                                  suppress_blank=True, suppress_tokens=[-1])[0]
        # Very short names are sensitive to padding. Retry an uncertain clip
        # once, without priming Whisper to hear a wake word in unrelated speech.
        if minimum == 4 and audio.size < RATE * 1.3 and result.no_speech_prob < 0.2 and result.scores[0] < -1.05:
            return self._short(audio, minimum=5)
        if result.no_speech_prob > 0.65 or result.scores[0] < -1.05:
            return ""
        ids = result.sequences_ids[0]
        if len(ids) >= 71:
            return ""  # a truncated request must not execute
        text = tok.decode(ids).strip()
        # Short-window Whisper occasionally echoes the whole phrase twice.
        repeated = re.fullmatch(r"(.+?)[.,!?]*\s+\1[.,!?]*", text, re.I)
        return repeated[1] if repeated else text


class SpeakerMismatch(Exception):
    """A normal rejection. Ignore speculative results until the turn ends."""


class Turns:
    """One capture thread, one reusable decoder. Never act on a mid-speech partial.

    A decode starts as soon as the speaker pauses. New speech invalidates that
    snapshot even if the decoder is still running. Never queue old conversation.
    """
    def __init__(self, decode, pool, on_turn, on_error, on_skip=None):
        self.decode = decode
        self.pool = pool
        self.on_turn = on_turn
        self.on_error = on_error
        self.on_skip = on_skip
        self.future = None
        self.reset()

    def reset(self):
        self.pre = deque(maxlen=8)
        self.frames = []
        self.voiced = self.quiet = 0
        self.revision = 0
        self.snapshot = -1
        self.text = None
        self.reason = "unclear"
        self.overflow = False
        self.partial = False
        self.checked_prefix = False

    def feed(self, frame, probability):
        speech = probability >= (0.34 if self.frames else 0.58)
        if not self.frames:
            self.pre.append(frame)
            self.voiced = self.voiced + 1 if speech else 0
            if self.voiced >= 2:
                self.frames = list(self.pre)
                self.last_speech = time.monotonic()
            return
        if len(self.frames) >= 20 * RATE // FRAME:
            # Never turn the middle of a long conversation into a fresh command.
            self.overflow = True
        else:
            self.frames.append(frame)
        if speech:
            self.last_speech = time.monotonic()
            self.quiet = 0
            self.voiced += 1
            self.revision += 1
            self.text = None
            self.reason = "unclear"
        else:
            self.quiet += 1
        if self.overflow or self.voiced < 4:
            if self.quiet >= 8:
                self.reset()
            return
        if self.future is not None and self.future.done():
            try:
                text = self.future.result()
                if self.partial and self.snapshot >= 0 and not WAKE.match(text) and SIDE_TALK.search(text):
                    # Already talking to someone else. Ignore the rest of this turn locally.
                    self.overflow = True
                    return
                if self.snapshot == self.revision and not self.partial:
                    self.text = text
            except SpeakerMismatch:
                if self.snapshot == self.revision and not self.partial:
                    self.text = ""
                    self.reason = "speaker"
            except Exception as error:
                self.on_error(error)
                if self.snapshot == self.revision:
                    self.text = ""
            self.future = None
        if self.quiet and self.text is not None:
            if self.quiet * FRAME_MS >= (hold_ms(self.text) if self.text else 448):
                if self.text:
                    self.on_turn(self.text, round((time.monotonic() - self.last_speech) * 1000))
                elif self.on_skip:
                    self.on_skip(self.reason)
                self.reset()
            return
        # One early pass on long continuous speech. Never execute it. For short
        # commands spend the entire inference budget on the first pause instead.
        prefix = self.voiced >= 50 and not self.checked_prefix and not self.quiet
        if self.future is None and (self.quiet or prefix):
            self.snapshot = self.revision
            self.partial = prefix
            self.checked_prefix = True
            self.future = self.pool.submit(self.decode, np.concatenate(self.frames))
