"""voice/listen.py end to end with a stand-in speech model: a recording plays as the mic (NIMBUS_MIC_FILE), the
fake WhisperModel answers with STUB_TEXT, and we read what the listener says on stdout."""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RATE = 16000
STUB = '''
import os, time
class _Seg:
    def __init__(self, text): self.text = text
class WhisperModel:
    def __init__(self, *a, **k): pass
    def detect_language(self, audio): return ("en", 0.9, [("en", 0.9), ("hi", 0.1)])
    def transcribe(self, audio, **kw):
        time.sleep(0.05)
        with open(os.environ["STUB_LOG"], "a") as f: f.write("%d\\n" % audio.size)
        return iter([_Seg(os.environ["STUB_TEXT"])]), None
'''


def recording(path):
    t = np.arange(int(RATE * 1.0)) / RATE
    tone = (np.sin(2 * np.pi * 200 * t) * 0.3 * 32767).astype(np.int16)
    quiet = lambda s: np.zeros(int(RATE * s), np.int16)
    np.concatenate([quiet(0.6), tone, quiet(2.6)]).tofile(path)
    return 0.6 + 1.0  # when speech ends (s)


def run_listener(text, tmp):
    stub = os.path.join(tmp, "stub")
    os.makedirs(os.path.join(stub, "faster_whisper"), exist_ok=True)
    with open(os.path.join(stub, "faster_whisper", "__init__.py"), "w") as f:
        f.write(STUB)
    rec = os.path.join(tmp, "rec.raw")
    speech_end = recording(rec)
    log = os.path.join(tmp, "calls.log")
    env = dict(os.environ, PYTHONPATH=stub, NIMBUS_MIC_FILE=rec, STUB_TEXT=text, STUB_LOG=log, XDG_CACHE_HOME=tmp,
               NIMBUS_VENV=os.path.join(tmp, "novenv"), NIMBUS_LANGS="en,hi", HOME=tmp,
               NIMBUS_LISTEN="legacy")  # listen.py now defaults to the v2 pipeline; this test covers the legacy single-file loop
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "voice", "listen.py")], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    q = queue.Queue()
    threading.Thread(target=lambda: [q.put(("out", l)) for l in p.stdout], daemon=True).start()
    threading.Thread(target=lambda: [q.put(("err", l)) for l in p.stderr], daemon=True).start()
    t_mic, heard, msgs = None, None, []
    deadline = time.time() + 20
    while time.time() < deadline and heard is None:
        if t_mic and time.time() > t_mic + 5.5:  # the recording is over
            break
        try:
            kind, l = q.get(timeout=0.2)
        except queue.Empty:
            continue
        if kind == "err":
            if l.startswith("mic-start"):
                t_mic = float(l.split()[1])
            continue
        o = json.loads(l)
        msgs.append(o)
        if o.get("ready"):
            p.stdin.write("auto on\n"); p.stdin.flush()
        if "heard" in o:
            heard = (time.time(), o)
    p.stdin.write("quit\n"); p.stdin.flush()
    p.wait(5)
    for f in (p.stdin, p.stdout, p.stderr):
        f.close()
    calls = []
    if os.path.exists(log):
        with open(log) as f:
            calls = f.read().split()
    return heard, t_mic, speech_end, msgs, calls


class ListenerFlow(unittest.TestCase):
    def test_finished_sentence_is_dispatched_early_from_the_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            heard, t_mic, end, msgs, calls = run_listener("Open Spotify.", tmp)
        self.assertIsNotNone(heard)
        self.assertEqual(heard[1]["heard"], "Open Spotify.")
        self.assertTrue(heard[1]["early"])
        after_end = heard[0] - (t_mic + end)
        self.assertLess(after_end, 1.0)  # not the full 1.1 s wait
        self.assertTrue(any("live" in m for m in msgs))
        # warm-up decodes the 2 s noise twice; the utterance itself is decoded once (the probe), not again at the end
        self.assertEqual(len(calls) - 2, 1, calls)

    def test_unfinished_text_waits_the_full_time_and_still_decodes_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            heard, t_mic, end, msgs, calls = run_listener("Open Spotify and", tmp)
        self.assertEqual(heard[1]["heard"], "Open Spotify and")
        self.assertFalse(heard[1]["early"])
        after_end = heard[0] - (t_mic + end)
        self.assertGreater(after_end, 1.05)
        self.assertEqual(len(calls) - 2, 1, calls)

    def test_junk_is_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            heard, *_ = run_listener("you", tmp)
        self.assertIsNone(heard)


if __name__ == "__main__":
    unittest.main()
