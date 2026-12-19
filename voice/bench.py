#!/usr/bin/env python3
"""Wake-to-dispatch benchmark for voice/listen.py (always-on mode), using recorded audio played at real-time pace.

  python3 voice/bench.py make DIR [SOURCE.wav]   build the fixtures (speech cut from SOURCE, plus silence and light noise)
  python3 voice/bench.py run DIR [--runs 3] [--warm] [--python PY] [--env K=V ...]   (--warm: time the 2nd playing)

`run` starts listen.py with NIMBUS_MIC_FILE pointing at each fixture, sends "auto on", and times from the moment the
speech ended in the recording to the {"heard": ...} line: the whole end-of-speech detection plus transcription delay.
Needs numpy and ffmpeg for `make`; `run` needs whatever listen.py needs (faster-whisper and a model).
Nothing here touches the real microphone or the running Nimbus."""
import json, os, subprocess, sys, tempfile, time

RATE = 16000
HERE = os.path.dirname(os.path.abspath(__file__))
# name -> list of (start s, end s) pieces of the source recording, joined with the given gaps (s)
FIXTURES = {
    "short":  {"pieces": [(0.0, 0.78)], "gaps": [], "text": "good afternoon"},
    "medium": {"pieces": [(1.14, 4.08)], "gaps": [], "text": "this is ashford calling on behalf of master nicholas"},
    "long":   {"pieces": [(0.0, 7.54)], "gaps": [], "text": "good afternoon this is ashford"},
    # two sentences; the detector sees about 0.6 s of quiet between them in "close" and 0.9 s in "far"
    "close":  {"pieces": [(1.14, 4.08), (4.82, 7.54)], "gaps": [0.0], "text": "two sentences, short breath"},
    "far":    {"pieces": [(1.14, 4.08), (4.82, 7.54)], "gaps": [0.3], "text": "two sentences, 0.9 s between"},
}
LEAD, TAIL = 1.0, 3.5


def make(outdir, source):
    import numpy as np
    os.makedirs(outdir, exist_ok=True)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", source, "-ar", str(RATE), "-ac", "1", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    src = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    rng = np.random.default_rng(7)
    noise = lambda secs: rng.normal(0, 0.002, int(secs * RATE)).astype(np.float32)
    for name, f in FIXTURES.items():
        parts = [noise(LEAD)]
        t = LEAD
        for i, (a, b) in enumerate(f["pieces"]):
            if i:
                parts.append(noise(f["gaps"][i - 1]))
                t += f["gaps"][i - 1]
            clip = src[int(a * RATE):int((b + 0.3) * RATE)]  # +0.3 s: the natural tail of the last word, so Whisper hears a sentence end
            clip = clip + rng.normal(0, 0.002, clip.size).astype(np.float32)
            parts.append(clip)
            t += clip.size / RATE
        parts.append(noise(TAIL))
        audio = np.concatenate(parts)
        (audio * 32767).clip(-32768, 32767).astype(np.int16).tofile(os.path.join(outdir, name + ".raw"))
        json.dump({"speech_end": t, "speech_start": LEAD, "ref": f["text"]}, open(os.path.join(outdir, name + ".json"), "w", encoding="utf-8"))
        print(f"{name}: {audio.size / RATE:.1f} s, speech ends at {t:.2f} s")


def run_one(path, python, extra_env, timeout=60, twice=False, listen=None):
    meta = json.load(open(path[:-4] + ".json", encoding="utf-8"))
    skip = 0.0
    if twice:  # play it twice and time the second: the first decode in a fresh process is slower (cold model)
        skip = os.path.getsize(path) / (RATE * 2)
        meta["speech_end"] += skip
        tmp = tempfile.NamedTemporaryFile(suffix=".raw", delete=False)
        tmp.write(open(path, "rb").read() * 2); tmp.close()
        path = tmp.name
    env = dict(os.environ, NIMBUS_MIC_FILE=path, **extra_env)
    p = subprocess.Popen([python, listen or os.path.join(HERE, "listen.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=env, encoding="utf-8")
    lines, heard = [], []
    t_mic = None
    import threading, queue
    q = queue.Queue()
    threading.Thread(target=lambda: [q.put(("out", l)) for l in p.stdout], daemon=True).start()
    threading.Thread(target=lambda: [q.put(("err", l)) for l in p.stderr], daemon=True).start()
    sent = False
    t_end = time.time() + timeout
    audio_len = os.path.getsize(path) / (RATE * 2)
    while time.time() < t_end:
        try:
            kind, l = q.get(timeout=0.2)
        except queue.Empty:
            if t_mic and time.time() > t_mic + audio_len + 3:
                break
            continue
        if kind == "err":
            if l.startswith("mic-start"):
                t_mic = float(l.split()[1])
            continue
        try:
            o = json.loads(l)
        except ValueError:
            continue
        if o.get("ready") and not sent:
            p.stdin.write("auto on\n"); p.stdin.flush(); sent = True
        if "heard" in o:
            heard.append((time.time(), o))
        if t_mic and time.time() > t_mic + audio_len + 1.5 and heard:
            break
    try:
        p.stdin.write("quit\n"); p.stdin.flush()
    except OSError:
        pass
    try:
        p.wait(5)
    except subprocess.TimeoutExpired:
        p.kill()
    if twice:
        os.unlink(path)
    if not heard or not t_mic:
        return None
    out = []
    for t, o in heard:
        if t < t_mic + skip + 0.5:  # still the first copy (twice mode)
            continue
        out.append({"ms": round((t - (t_mic + meta["speech_end"])) * 1000), "text": o["heard"], "early": o.get("early", False)})
    return out or None


def main(argv):
    if len(argv) >= 2 and argv[0] == "make":
        make(argv[1], argv[2] if len(argv) > 2 else os.path.expanduser("~/AI/caller/zonos_ashford_sample.wav"))
        return
    if len(argv) >= 2 and argv[0] == "run":
        d, runs, python, env, twice, listen = argv[1], 3, sys.executable, {}, False, None
        a = argv[2:]
        while a:
            k = a.pop(0)
            if k == "--runs": runs = int(a.pop(0))
            elif k == "--python": python = a.pop(0)
            elif k == "--warm": twice = True
            elif k == "--listen": listen = a.pop(0)  # another listen.py, e.g. the old one, to compare
            elif k == "--env": kv = a.pop(0).split("=", 1); env[kv[0]] = kv[1]
        names = sorted(f[:-4] for f in os.listdir(d) if f.endswith(".raw"))
        for n in names:
            res = [run_one(os.path.join(d, n + ".raw"), python, env, twice=twice, listen=listen) for _ in range(runs)]
            ok = [r for r in res if r]
            first = [r[0]["ms"] for r in ok]
            print(f"{n:8s} first-dispatch ms after speech end: {sorted(first)}  utterances/run: {[len(r) for r in ok]}  text: {ok[0][0]['text']!r}" if ok else f"{n}: nothing heard")
        return
    print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
