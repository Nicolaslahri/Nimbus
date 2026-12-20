import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pairing_logsafe  # noqa: E402


class PairingLog(unittest.TestCase):
    def test_dispatch_pair_secret_dropped(self):
        line = json.dumps({"ev": "dispatch", "data": {"on": True, "pair": {"code": "ABCD2345", "link": "https://x/#code=ABCD2345", "url": "https://x", "expires_in": 300}}})
        out = pairing_logsafe.line_for_log("dispatch", line)
        self.assertNotIn("ABCD2345", out)
        self.assertEqual(json.loads(out)["data"]["pair"]["expires_in"], 300)

    def test_card_text_code_hidden(self):
        line = json.dumps({"ev": "card", "data": {"title": "Pair your phone", "text": "Open https://x on the phone and enter ABCD2345 (valid 5 minutes)."}})
        self.assertNotIn("ABCD2345", pairing_logsafe.line_for_log("card", line))

    def test_other_events_untouched(self):
        line = json.dumps({"ev": "say", "data": "hello"})
        self.assertEqual(pairing_logsafe.line_for_log("say", line), line)


if __name__ == "__main__":
    unittest.main()
