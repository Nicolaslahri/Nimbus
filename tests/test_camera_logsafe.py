import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import unittest

from camera import logsafe


def line(ev, data):
    return json.dumps({"ev": ev, "data": data}, ensure_ascii=False)


class LogSafe(unittest.TestCase):
    def test_presence_state_never_reaches_the_log(self):
        for ev in ("camera", "gesture", "presence", "airpointer"):
            with self.subTest(ev=ev):
                self.assertIsNone(logsafe.line_for_log(ev, line(ev, {"active": True})))

    def test_finger_drawn_strokes_are_not_logged_but_other_drawings_are(self):
        self.assertIsNone(logsafe.line_for_log("draw", line("draw", {"shape": "path", "points": [[0.1, 0.2]]})))
        ln = line("draw", {"shape": "circle", "x": 1})
        self.assertEqual(logsafe.line_for_log("draw", ln), ln)

    def test_picture_bytes_inside_a_card_are_replaced(self):
        uri = "data:image/jpeg;base64," + "QUJD" * 500
        out = logsafe.line_for_log("card", line("card", {"type": "camcheck", "preview": uri, "title": "Camera check"}))
        self.assertNotIn("QUJD", out)
        self.assertIn("Camera check", out)
        self.assertIn("[not logged]", out)

    def test_ordinary_events_pass_through_unchanged(self):
        ln = line("say", "hello")
        self.assertEqual(logsafe.line_for_log("say", ln), ln)

    def test_daemon_emit_uses_it(self):
        import re
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "nimbusd.py").read_text(encoding="utf-8")
        body = src[src.index("def emit(ev: str, data)"):src.index("def _key_path")]
        self.assertRegex(body, r"logsafe\.line_for_log\(ev, line\)")
        self.assertIsNone(re.search(r"^    log_line\(line\)$", body, re.M))


if __name__ == "__main__":
    unittest.main()
