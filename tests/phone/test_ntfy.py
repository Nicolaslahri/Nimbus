"""ntfy publisher: validation and request shape. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import ntfy, push  # noqa: E402


class Rec:
    def __init__(self, status=200):
        self.calls, self.status = [], status

    def __call__(self, url, headers, body, timeout=8.0):
        self.calls.append((url, headers, body))
        return self.status


class Validation(unittest.TestCase):
    def test_server_rules(self):
        self.assertEqual(ntfy.validate_server("https://ntfy.example.com/"), "https://ntfy.example.com")
        self.assertEqual(ntfy.validate_server("http://192.168.0.62:2586"), "http://192.168.0.62:2586")
        self.assertEqual(ntfy.validate_server("http://100.101.102.103"), "http://100.101.102.103")
        self.assertEqual(ntfy.validate_server("http://ntfy.home"), "http://ntfy.home")
        for bad in ("", "ftp://x", "http://ntfy.example.com", "https://u:p@x.com", "https://x.com/?a=1", "javascript:alert(1)", "https://"):
            with self.assertRaises(ntfy.NtfyConfigError, msg=bad):
                ntfy.validate_server(bad)

    def test_topic_rules(self):
        for bad in ("", "a b", "a/b", "x" * 65, "../x"):
            with self.assertRaises(ntfy.NtfyConfigError):
                ntfy.NtfyPublisher("https://n.example.com", bad)

    def test_from_config_off_without_url(self):
        self.assertIsNone(ntfy.NtfyPublisher.from_config(None))
        self.assertIsNone(ntfy.NtfyPublisher.from_config({"enabled": True, "server": ""}))
        self.assertIsNone(ntfy.NtfyPublisher.from_config({"enabled": False, "server": "https://n.example.com", "topic": "t"}))
        self.assertIsNotNone(ntfy.NtfyPublisher.from_config({"enabled": True, "server": "https://n.example.com", "topic": "t"}))


class Publish(unittest.TestCase):
    def test_request_shape_and_no_task_text(self):
        rec = Rec()
        p = ntfy.NtfyPublisher("https://n.example.com/base", "nimbus-abc", token="tk_secret",
                               click_url="https://pc.tailnet.ts.net", transport=rec)
        self.assertTrue(p.publish("confirm", push.build_payload("confirm", "c1")))
        url, h, body = rec.calls[0]
        self.assertEqual(url, "https://n.example.com/base/nimbus-abc")
        self.assertEqual(h["Authorization"], "Bearer tk_secret")
        self.assertEqual(h["Priority"], "high")
        self.assertEqual(h["Title"], "Nimbus needs you")
        self.assertEqual(h["Click"], "https://pc.tailnet.ts.net")
        self.assertEqual(body, b"Tap to review and approve.")

    def test_basic_auth_and_failure(self):
        rec = Rec(500)
        p = ntfy.NtfyPublisher("https://n.example.com", "t", user="u", password="p", transport=rec)
        self.assertFalse(p.publish("done", push.build_payload("done")))
        self.assertTrue(rec.calls[0][1]["Authorization"].startswith("Basic "))
        self.assertEqual(p.last_status, 500)

    def test_header_is_ascii(self):
        rec = Rec()
        ntfy.NtfyPublisher("https://n.example.com", "t", transport=rec).publish("done", {"title": "Hi — Nimbus", "body": "b"})
        rec.calls[0][1]["Title"].encode("ascii")


if __name__ == "__main__":
    unittest.main()
