"""Phone clips are transcribed in the voice venv when the daemon's python has no faster-whisper (Linux)."""
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from phone import audio


def fake_python(dirpath, body):
    """A stand-in 'python' that runs the real interpreter on a fake worker (ignores the real worker path)."""
    worker = os.path.join(dirpath, "w.py")
    with open(worker, "w") as f:
        f.write(textwrap.dedent(body))
    exe = os.path.join(dirpath, "python")
    with open(exe, "w") as f:
        f.write(f"#!/bin/sh\nexec {sys.executable} {worker}\n")
    os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
    return exe


class VenvTranscriber(unittest.TestCase):
    def test_text_comes_back_and_the_worker_is_reused(self):
        with tempfile.TemporaryDirectory() as d:
            exe = fake_python(d, """
                import json, os, sys
                for line in sys.stdin:
                    req = json.loads(line)
                    print(json.dumps({"text": "heard " + os.path.basename(req["path"]) + " pid " + str(os.getpid())}), flush=True)
            """)
            asr = audio._VenvASR(exe)
            a = asr.transcribe("/x/one.m4a")
            b = asr.transcribe("/x/two.m4a")
            self.assertTrue(a.startswith("heard one.m4a"))
            self.assertEqual(a.split("pid ")[1], b.split("pid ")[1])   # one process, model loaded once
            asr.p.kill()

    def test_worker_error_is_an_audio_error(self):
        with tempfile.TemporaryDirectory() as d:
            exe = fake_python(d, """
                import json, sys
                for line in sys.stdin:
                    print(json.dumps({"error": "This audio format is not supported"}), flush=True)
            """)
            with self.assertRaisesRegex(audio.AudioError, "not supported"):
                audio._VenvASR(exe).transcribe("/x/a.bin")

    def test_dead_worker_is_restarted_then_reported(self):
        with tempfile.TemporaryDirectory() as d:
            exe = fake_python(d, "import sys; sys.exit(1)\n")
            with self.assertRaisesRegex(audio.AudioError, "try again"):
                audio._VenvASR(exe).transcribe("/x/a.m4a", timeout=5)

    def test_no_voice_env_says_how_to_fix(self):
        with mock.patch.dict(sys.modules, {"faster_whisper": None}), mock.patch.object(audio, "voice_python", return_value=None):
            with self.assertRaisesRegex(audio.AudioError, "installer with voice"):
                audio.whisper_transcribe("/x/a.m4a")


if __name__ == "__main__":
    unittest.main()
