#!/usr/bin/env python3
"""Decode-speed probe for faster-whisper settings (not the daemon): python3 voice/bench_decode.py FIXTURE_DIR [model]
Needs the CUDA libraries findable (LD_LIBRARY_PATH to the venv's nvidia/*/lib), same as listen.py arranges.
Prints cold vs warm first decode, language detection cost, beam 1 vs 5, vad_filter on/off, per compute type."""
import os, sys, time
import numpy as np
from faster_whisper import WhisperModel

d = sys.argv[1]
name = sys.argv[2] if len(sys.argv) > 2 else "large-v3-turbo"
HOT = "Nimbus Claude ChatGPT Discord Spotify"


def clip(n, secs=None):
    a = np.fromfile(os.path.join(d, n + ".raw"), np.int16).astype(np.float32) / 32768
    return a[:int(secs * 16000)] if secs else a


def t(f, n=5):
    xs = []
    for _ in range(n):
        s = time.perf_counter(); f(); xs.append((time.perf_counter() - s) * 1000)
    return f"{sorted(xs)[len(xs) // 2]:6.0f} ms"


for compute in sys.argv[3].split(",") if len(sys.argv) > 3 else ["float16", "int8_float16"]:
    s = time.perf_counter()
    m = WhisperModel(name, device="cuda", compute_type=compute)
    print(f"== {compute}: load {time.perf_counter() - s:.1f} s")
    a = clip("short", 2.8)  # 1 s lead + "Good afternoon" + a bit
    b = clip("medium", 5.0)

    def tr(x, beam, vad=True, lang="en", ts=True):
        return " ".join(s.text for s in m.transcribe(x, language=lang, beam_size=beam, vad_filter=vad,
                        condition_on_previous_text=False, hotwords=HOT, without_timestamps=not ts)[0])
    s = time.perf_counter(); tr(a, 5); cold = (time.perf_counter() - s) * 1000
    print(f"first decode ever: {cold:.0f} ms")
    s = time.perf_counter(); m.detect_language(a); print(f"first detect_language: {(time.perf_counter() - s) * 1000:.0f} ms")
    print("detect_language:        ", t(lambda: m.detect_language(a)))
    for nm, x in (("short 2.8s", a), ("medium 5s", b)):
        print(f"[{nm}]")
        print("  beam5 vad ts   (old):", t(lambda: tr(x, 5)))
        print("  beam1 vad ts        :", t(lambda: tr(x, 1)))
        print("  beam5 vad no-ts     :", t(lambda: tr(x, 5, ts=False)))
        print("  beam1 vad no-ts     :", t(lambda: tr(x, 1, ts=False)))
        print("  beam5 novad no-ts   :", t(lambda: tr(x, 5, vad=False, ts=False)))
        print("  lang=None beam5     :", t(lambda: tr(x, 5, lang=None)))
        print("  old: detect+beam5   :", t(lambda: (m.detect_language(x), tr(x, 5))))
    time.sleep(20)
    print("after 20 s idle, beam5:", t(lambda: tr(b, 5), 3))
    del m
