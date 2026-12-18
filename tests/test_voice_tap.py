"""Exercise the real voice command loop without a model, microphone or desktop."""
import io
import json
from pathlib import Path
import runpy
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

from voice import attention, streaming


class TapTests(TestCase):
    def test_hands_free_tap_uses_one_stream_and_expires(self):
        timers = []
        mic = Mock()
        mic.stdout.read.return_value = bytes(streaming.FRAME * 2)
        detector = Mock(return_value=0.0)
        model = Mock()
        profile = Mock(generation=0, busy=False, failed=False)
        fake_stream = Mock(FRAME=streaming.FRAME)
        fake_stream.Detector.return_value = detector
        fake_stream.Decoder.return_value = model
        modules = {"attention": attention, "streaming": fake_stream,
                   "speaker": Mock(Profile=Mock(return_value=profile)),
                   "faster_whisper": Mock(), "ctranslate2": Mock(get_cuda_device_count=lambda: 0)}

        def timer(seconds, callback, args):
            timers.append(lambda: callback(*args))
            return Mock()

        def commands():
            yield "auto on"
            yield "start"
            yield "cancel"
            yield "start"
            timers[0]()  # An old timeout cannot cancel the new tap.
            timers[1]()
            yield "quit"

        output = io.StringIO()
        with patch.dict(sys.modules, modules), patch.dict("os.environ", {"NIMBUS_VENV": "/nonexistent"}), \
                patch("sys.stdin", commands()), patch("sys.stdout", output), \
                patch("threading.Timer", timer), patch("threading.Thread"), \
                patch("subprocess.Popen", return_value=mic) as capture, patch("glob.glob", return_value=[]):
            runpy.run_path(str(Path(__file__).resolve().parents[1] / "voice" / "listen.py"))
        capture.assert_not_called()  # The capture thread is stubbed. Taps must never open another device.
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([e for e in events if "listening" in e], [
            {"listening": True}, {"listening": False}, {"listening": True}, {"listening": False, "final": ""}])
