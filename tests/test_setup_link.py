"""voice/setup_link.py: the setup wizard's link to whichever listener engine runs (voice_status, meter, mic, reload)."""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "voice"))
import setup_link as sl  # noqa: E402


class Lines:
    def __init__(self):
        self.buf = io.StringIO()

    def write(self, s):
        return self.buf.write(s)

    def flush(self):
        pass

    def events(self):
        return [json.loads(l) for l in self.buf.getvalue().splitlines() if l.startswith("{")]


class SetupLink(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.out = Lines()
        self.patches = [mock.patch.object(sl, "STATUS_FILE", os.path.join(self.d, "status.json")),
                        mock.patch.dict(sl._real, {"out": self.out, "filter": None}),
                        mock.patch.dict(sl.status_state, {"phase": "loading", "pct": None, "device": None, "detail": None}),
                        mock.patch.object(sl, "_device", return_value="cpu"),
                        mock.patch.object(sl, "model_name", return_value="small")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_engine_ready_line_becomes_voice_status_and_passes_through(self):
        f = sl._OutFilter(self.out)
        f.write(json.dumps({"ready": True}) + "\n")
        ev = self.out.events()
        self.assertEqual(ev[0], {"ready": True})
        st = [e for e in ev if e.get("ev") == "voice_status"]
        self.assertEqual((st[-1]["phase"], st[-1]["device"], st[-1]["detail"]), ("ready", "cpu", "small"))
        with open(sl.STATUS_FILE, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["phase"], "ready")

    def test_partial_writes_are_buffered_until_the_newline(self):
        f = sl._OutFilter(self.out)
        f.write('{"rea')
        f.write('dy": true}\n')
        self.assertTrue([e for e in self.out.events() if e.get("ev") == "voice_status"])

    def test_speech_error_is_reported_once_loading_but_not_after_ready(self):
        f = sl._OutFilter(self.out)
        f.write(json.dumps({"error": "speech model failed to load: x"}) + "\n")
        self.assertEqual(sl.status_state["phase"], "error")
        sl.set_status("ready")
        f.write(json.dumps({"error": "speech model hiccup"}) + "\n")
        self.assertEqual(sl.status_state["phase"], "ready")

    def test_setup_commands_never_reach_the_engine(self):
        lines = ['{"cmd":"meter","on":true}\n', "start\n", '{"cmd":"mic","id":"7"}\n', '{"cmd":"mute","secs":5}\n', "quit\n"]
        with mock.patch.object(sl, "set_meter") as meter, mock.patch.object(sl, "set_mic") as mic:
            got = list(sl._InFilter(io.StringIO("".join(lines))))
        self.assertEqual(got, ["start\n", '{"cmd":"mute","secs":5}\n', "quit\n"])
        meter.assert_called_once_with(True)
        mic.assert_called_once_with("7")

    def test_set_mic_reports_and_follows_the_environment(self):
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.dict(sl.MIC, {"id": ""}):
            sl.set_mic("3")
            self.assertEqual(os.environ["NIMBUS_MIC"], "3")
            sl.set_mic("")
            self.assertNotIn("NIMBUS_MIC", os.environ)
        self.assertIn({"ev": "mic_selected", "id": "3"}, self.out.events())

    def test_missing_mic_is_reported_as_mic_none(self):
        with mock.patch.object(sl, "open_mic", side_effect=FileNotFoundError("parec")), \
                mock.patch.dict(sl.meter, {"on": True, "gen": 5, "proc": None}):
            sl.meter_loop(5)
        err = [e for e in self.out.events() if e.get("ev") == "mic_error"]
        self.assertEqual(err[0]["code"], "mic_none")

    def test_download_failure_is_a_status_not_a_crash(self):
        with mock.patch.object(sl, "cached", return_value=False), \
                mock.patch.object(sl, "download", side_effect=sl.DownloadError("offline")):
            sl.predownload()
        self.assertEqual(sl.status_state["phase"], "error")
        st = [e for e in self.out.events() if e.get("ev") == "voice_status"][-1]
        self.assertEqual(st["code"], "model_download_failed")

    def test_a_cached_model_is_not_downloaded(self):
        with mock.patch.object(sl, "cached", return_value=True), mock.patch.object(sl, "download") as dl:
            sl.predownload()
        dl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
