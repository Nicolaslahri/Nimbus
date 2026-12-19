"""Nimbus subtitles: hears the sound this PC is playing (a film, a call, a stream) and writes what was said, one JSON
line per phrase, for the daemon to translate and draw at the bottom of the screen.

    python voice/subtitles.py --to hi

Output lines: {"ready": true} | {"heard": "...", "lang": "en", "en": "..."} | {"error": "..."}
("en" is only there with --to en and a foreign phrase: Whisper translates it on this PC, no model needed.)
The system sound comes from translate_os.open_loopback() (parec on Linux, WASAPI loopback on Windows, a named device
on macOS). Speech recognition is faster-whisper, as in voice/listen.py. Nothing is recorded to disk.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

out_lock = threading.Lock()


def say(**kw) -> None:
    with out_lock:
        sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def load_model():
    from faster_whisper import WhisperModel
    name = os.environ.get("NIMBUS_SUBS_WHISPER", "")
    try:
        import ctranslate2
        gpu = ctranslate2.get_cuda_device_count() > 0
    except Exception:  # noqa: BLE001
        gpu = False
    if gpu:
        try:
            return WhisperModel(name or "large-v3-turbo", device="cuda", compute_type="float16")
        except Exception:  # noqa: BLE001
            pass
    return WhisperModel(name or "small", device="cpu", compute_type="int8", cpu_threads=4)


def transcribe(model, audio, to_en: bool):
    """(text, language, english or "")"""
    segs, info = model.transcribe(audio, beam_size=1, vad_filter=True, condition_on_previous_text=False, task="transcribe")
    text = " ".join(s.text.strip() for s in segs).strip()
    lang = getattr(info, "language", "") or ""
    en = ""
    if text and to_en and lang and lang != "en":
        segs2, _ = model.transcribe(audio, beam_size=1, vad_filter=True, condition_on_previous_text=False,
                                    task="translate", language=lang)
        en = " ".join(s.text.strip() for s in segs2).strip()
    return text, lang, en


def main(argv=None, source=None, model=None) -> int:
    try:  # Windows pipes default to the ANSI code page; the daemon reads UTF-8 (Hindi, Arabic, ... would crash cp1252)
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", default="en")
    args = ap.parse_args(argv)
    import numpy as np
    import translate
    import translate_os
    try:
        src = source or translate_os.open_loopback()
    except translate_os.LoopbackUnavailable as e:
        say(error=str(e))
        return 2
    try:
        model = model or load_model()
    except Exception as e:  # noqa: BLE001
        src.close()
        say(error=f"speech model failed to load: {e}")
        return 2
    say(ready=True)
    seg = translate.Segmenter()
    chunk = 16000 // 10 * 2  # 100 ms of s16
    try:
        while True:
            data = src.read(chunk)
            if not data:
                break
            audio = np.frombuffer(data, np.int16).astype(np.float32) / 32768
            for phrase in seg.feed(audio):
                text, lang, en = transcribe(model, phrase, args.to == "en")
                if text:
                    say(heard=text, lang=lang, **({"en": en} if en else {}))
    except KeyboardInterrupt:
        pass
    finally:
        src.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
