"""The daemon logs every event it emits; the phone's one-time pairing secret must never reach that log."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import logsafe  # noqa: E402

SECRET = "Zk3Qm-very-secret-pairing-token_0123456789ABCDEFGHIJ"
URL = f"https://host.tail1234.ts.net:8443/pair#s={SECRET}&f=AB12"


def line(ev, data):
    return json.dumps({"ev": ev, "data": data}, ensure_ascii=False)


class TestLogSafe(unittest.TestCase):
    def test_pair_card_loses_the_link_and_the_qr(self):
        raw = line("phone_pair_card", {"id": "pair", "state": "waiting", "where": "Tailscale", "url": URL,
                                       "qr": ["1010", "0101"], "total_s": 300})
        out = logsafe.line_for_log("phone_pair_card", raw)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("1010", out)
        d = json.loads(out)["data"]
        self.assertEqual((d["state"], d["where"], d["total_s"]), ("waiting", "Tailscale", 300))
        self.assertNotIn("url", d)
        self.assertNotIn("qr", d)

    def test_other_pair_card_states_are_untouched(self):
        raw = line("phone_pair_card", {"id": "pair", "state": "approved", "device": {"name": "Pixel", "fingerprint": "A1B2"}})
        self.assertEqual(logsafe.line_for_log("phone_pair_card", raw), raw)

    def test_unrelated_events_are_returned_as_is(self):
        for ev, data in (("say", "hello"), ("status", "Thinking"), ("confirm", {"id": "c1", "summary": "Send it"})):
            raw = line(ev, data)
            self.assertIs(logsafe.line_for_log(ev, raw), raw)

    def test_dispatch_pairing_code_and_link_are_not_logged(self):
        raw = line("dispatch", {"on": True, "pair": {"url": "https://x:8788", "code": "ABCD2345",
                                                      "link": "https://x:8788/#code=ABCD2345", "expires_in": 300,
                                                      "qr": "/home/u/.config/nimbus/dispatch-pair.svg", "note": "self-signed"}})
        out = logsafe.line_for_log("dispatch", raw)
        self.assertNotIn("ABCD2345", out)
        d = json.loads(out)["data"]
        self.assertEqual(d["pair"]["expires_in"], 300)
        self.assertTrue(d["on"])

    def test_dispatch_pairing_card_text_keeps_no_code(self):
        raw = line("card", {"type": "info", "title": "Pair your phone",
                            "text": "Open https://x:8788 on the phone and enter ABCD2345 (valid 5 minutes, once)."})
        out = logsafe.line_for_log("card", raw)
        self.assertNotIn("ABCD2345", out)
        self.assertIn("valid 5 minutes", out)

    def test_other_cards_are_untouched(self):
        raw = line("card", {"type": "timer", "title": "Timer", "text": "Enter ABCD2345 later"})
        self.assertIs(logsafe.line_for_log("card", raw), raw)

    def test_unparseable_line_still_loses_a_fragment_secret(self):
        out = logsafe.line_for_log("phone_pair_card", "oops not json " + URL)
        self.assertNotIn(SECRET, out)


class TestDaemonEmit(unittest.TestCase):
    def test_emit_writes_a_clean_log_line_but_the_bar_still_gets_the_event(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "nimbus.log")
            code = (
                "import io, json, sys, contextlib\n"
                "import nimbusd\n"
                "buf = io.StringIO()\n"
                "with contextlib.redirect_stdout(buf):\n"
                f"    nimbusd.emit('phone_pair_card', {{'id': 'pair', 'state': 'waiting', 'url': {URL!r}, 'qr': ['1']}})\n"
                "print('BAR=' + buf.getvalue().strip(), file=sys.stderr)\n")
            env = dict(os.environ, NIMBUS_LOG=log, NIMBUS_TEST="1")
            root = os.path.join(os.path.dirname(__file__), "..", "..")
            r = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-800:])
            self.assertIn(SECRET, r.stderr)                      # the bar's copy is complete
            with open(log, encoding="utf-8") as f:
                logged = f.read()
            self.assertIn("phone_pair_card", logged)
            self.assertNotIn(SECRET, logged)


if __name__ == "__main__":
    unittest.main()
