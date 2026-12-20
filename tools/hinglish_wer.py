#!/usr/bin/env python3
"""Score Nimbus's Hinglish transcription mode against plain whisper auto-detect.

  python tools/hinglish_wer.py FOLDER [--modes hinglish,auto] [--script roman] [--fair] [--no-run] [--save]

FOLDER holds hand-checked transcripts: clip.txt next to clip.mp4 (any media extension). The reference is written the way
the captions should read (Roman Hinglish). For every clip the tool transcribes it in each mode and prints WER and CER:

  auto      video.transcribe with no language: whisper's own detection (Hindi comes out in Devanagari)
  hinglish  editing.hinglish: language hi + Roman prompt + vocabulary + transliteration + price normalisation

Hypotheses are cached as clip.<mode>.txt: with --no-run only those files are read (no whisper needed, no media needed);
--save writes them after a run. --fair also transliterates the auto output to Roman before scoring, to separate
"wrong script" from "wrong words". Runs on Linux and Windows; needs faster-whisper only when it has to transcribe.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

MEDIA = (".mp4", ".mov", ".mkv", ".m4v", ".webm", ".avi", ".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg")
_DIGITS = {ord(d): str(i) for i, d in enumerate("०१२३४५६७८९")}


def normalize(text: str) -> str:
    """Case, punctuation and spacing do not count as errors; the script and the spelling do."""
    t = unicodedata.normalize("NFC", str(text or "")).translate(_DIGITS).lower()
    t = t.replace("₹", " rs ").replace("।", " ")
    t = re.sub(r"[^\w\s]", " ", t, flags=re.U).replace("_", " ")
    t = re.sub(r"\brs\s+(\d)", r"rs\1", t)
    return re.sub(r"\s+", " ", t).strip()


def edit_distance(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def wer(ref: str, hyp: str) -> tuple[int, int]:
    """(word errors, reference words)"""
    r, h = normalize(ref).split(), normalize(hyp).split()
    return edit_distance(r, h), len(r)


def cer(ref: str, hyp: str) -> tuple[int, int]:
    r, h = normalize(ref), normalize(hyp)
    return edit_distance(list(r), list(h)), len(r)


def find_clips(folder: str) -> list[dict]:
    """[{name, ref, media}] for every X.txt that is not a hypothesis file (X.<mode>.txt)."""
    out = []
    for f in sorted(os.listdir(folder)):
        stem, ext = os.path.splitext(f)
        if ext.lower() != ".txt" or "." in stem:
            continue
        media = next((os.path.join(folder, stem + e) for e in MEDIA if os.path.isfile(os.path.join(folder, stem + e))), None)
        out.append({"name": stem, "ref": os.path.join(folder, f), "media": media})
    return out


def read(path: str) -> str:
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


def hypothesis(folder: str, clip: dict, mode: str, run: bool, save: bool, script: str, fair: bool) -> str:
    cached = os.path.join(folder, f"{clip['name']}.{mode}.txt")
    if os.path.isfile(cached) and not (run and clip["media"] and save):
        text = read(cached)
    elif not run or not clip["media"]:
        raise SystemExit(f"{clip['name']}: no {mode} hypothesis ({os.path.basename(cached)}) and nothing to transcribe")
    else:
        text = " ".join(w["w"] for w in transcribe(clip["media"], mode, script))
        if save:
            with open(cached, "w", encoding="utf-8") as f:
                f.write(text)
    if fair and mode == "auto":
        from editing import hinglish
        text = hinglish.to_roman(text)
    return text


def transcribe(path: str, mode: str, script: str) -> list[dict]:
    if mode == "auto":
        import video
        return video.transcribe(path, language="")
    from editing import hinglish
    return hinglish.transcribe(path, mode, script)


def table(rows: list[dict], modes: list[str]) -> str:
    head = ["clip", "words"] + [f"WER {m}" for m in modes] + [f"CER {m}" for m in modes]
    lines = [head]
    tot = {m: [0, 0, 0, 0] for m in modes}
    words = 0
    for r in rows:
        line = [r["name"], str(r["words"])]
        for m in modes:
            e, n = r["wer"][m]
            line.append(f"{100 * e / max(n, 1):.1f}%")
        for m in modes:
            e, n = r["cer"][m]
            line.append(f"{100 * e / max(n, 1):.1f}%")
        lines.append(line)
        words += r["words"]
        for m in modes:
            tot[m][0] += r["wer"][m][0]
            tot[m][1] += r["wer"][m][1]
            tot[m][2] += r["cer"][m][0]
            tot[m][3] += r["cer"][m][1]
    if len(rows) > 1:
        lines.append(["ALL", str(words)] + [f"{100 * tot[m][0] / max(tot[m][1], 1):.1f}%" for m in modes]
                     + [f"{100 * tot[m][2] / max(tot[m][3], 1):.1f}%" for m in modes])
    widths = [max(len(l[i]) for l in lines) for i in range(len(head))]
    sep = "  "
    out = [sep.join(c.ljust(widths[i]) if i == 0 else c.rjust(widths[i]) for i, c in enumerate(l)) for l in lines]
    out.insert(1, sep.join("-" * w for w in widths))
    return "\n".join(out)


def run(folder: str, modes: list[str], script: str = "roman", fair: bool = False, do_run: bool = True, save: bool = False) -> tuple[str, list[dict]]:
    clips = find_clips(folder)
    if not clips:
        raise SystemExit(f"no clip.txt transcripts in {folder}")
    rows = []
    for c in clips:
        ref = read(c["ref"])
        row = {"name": c["name"], "words": len(normalize(ref).split()), "wer": {}, "cer": {}}
        for m in modes:
            hyp = hypothesis(folder, c, m, do_run, save, script, fair)
            row["wer"][m] = wer(ref, hyp)
            row["cer"][m] = cer(ref, hyp)
        rows.append(row)
    return table(rows, modes), rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--modes", default="auto,hinglish", help="comma list of auto, hinglish, hi, en (default auto,hinglish)")
    ap.add_argument("--script", default="roman", choices=["roman", "devanagari"])
    ap.add_argument("--fair", action="store_true", help="transliterate the auto output to Roman before scoring")
    ap.add_argument("--no-run", action="store_true", help="only score the cached clip.<mode>.txt files")
    ap.add_argument("--save", action="store_true", help="write clip.<mode>.txt after transcribing")
    a = ap.parse_args(argv)
    modes = [m.strip() for m in a.modes.split(",") if m.strip()]
    text, _ = run(a.folder, modes, a.script, a.fair, not a.no_run, a.save)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
