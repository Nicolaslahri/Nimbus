import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import stat
import tempfile
import unittest
from unittest import mock

import quick
import unsub
from tests.winpaths import assert_mode  # noqa: E402


def hdr(frm, subj, lu=None, post=None):
    h = f"From: {frm}\r\nSubject: {subj}\r\nDate: Mon, 1 Jan 2026 10:00:00 +0000\r\n"
    if lu:
        h += f"List-Unsubscribe: {lu}\r\n"
    if post:
        h += f"List-Unsubscribe-Post: {post}\r\n"
    return h.encode() + b"\r\n"


SEEN, UNSEEN = b"1 (FLAGS (\\Seen)", b"2 (FLAGS ()"
ONE = "List-Unsubscribe=One-Click"
FIXTURE = (
    [(UNSEEN, hdr("Deals <deals@shop.example>", "Sale", "<https://shop.example/u?t=1>, <mailto:u@shop.example>", ONE))] * 6
    + [(SEEN, hdr("Deals <deals@shop.example>", "Sale", "<https://shop.example/u?t=1>", ONE))] * 2
    + [(UNSEEN, hdr("News <hi@news.example>", "Weekly", "<mailto:leave@news.example?subject=bye>"))] * 3
    + [(SEEN, hdr("Blog <b@blog.example>", "Post", "<http://blog.example/unsub>"))] * 4
    + [(SEEN, hdr("Friend <f@friend.example>", "Hello"))] * 5
)


class Parse(unittest.TestCase):
    def test_methods(self):
        self.assertEqual(unsub.parse_list_unsubscribe("<https://a/u>, <mailto:x@a>", ONE)["method"], "one-click")
        self.assertEqual(unsub.parse_list_unsubscribe("<https://a/u>, <mailto:x@a>")["method"], "mailto")
        self.assertEqual(unsub.parse_list_unsubscribe("<http://a/u>")["method"], "web")
        self.assertEqual(unsub.parse_list_unsubscribe("")["method"], "")
        # one-click needs https
        self.assertEqual(unsub.parse_list_unsubscribe("<http://a/u>", ONE)["method"], "web")

    def test_grouping_and_rates(self):
        s = unsub.scan_headers(FIXTURE)
        self.assertEqual([g["address"] for g in s], ["deals@shop.example", "hi@news.example", "b@blog.example"])
        d = s[0]
        self.assertEqual((d["count"], d["seen"], d["open_rate"], d["unsub"]["method"]), (8, 2, 25, "one-click"))
        self.assertNotIn("f@friend.example", [g["address"] for g in s])

    def test_choice(self):
        self.assertEqual(unsub.parse_choice("1, 3 and 5", 5), [0, 2, 4])
        self.assertEqual(unsub.parse_choice("all", 3), [0, 1, 2])
        self.assertEqual(unsub.parse_choice("top 2", 3), [0, 1])
        self.assertEqual(unsub.parse_choice("2 to 4", 5), [1, 2, 3])
        self.assertEqual(unsub.parse_choice("9", 3), [])

    def test_mailto_subject(self):
        self.assertIn("subject=unsubscribe", unsub.mailto_url("mailto:u@x.com"))
        self.assertIn("subject=bye", unsub.mailto_url("mailto:u@x.com?subject=bye"))


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(quick, "CONFIG_DIR", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        unsub._plan.clear()

    def test_scan_is_read_only_card(self):
        r = unsub.scan(FIXTURE)
        self.assertEqual(r["card"]["type"], "notes")
        self.assertEqual(len(r["card"]["items"]), 3)
        self.assertIn("Deals", r["card"]["items"][0])

    def test_confirm_requires_preview(self):
        unsub.scan(FIXTURE)
        opened = []
        r = unsub.confirm(opened.append, opener=mock.Mock(), archive=mock.Mock())
        self.assertIn("Nothing to confirm", r["say"])
        self.assertEqual(opened, [])

    def test_preview_changes_nothing(self):
        unsub.scan(FIXTURE)
        with mock.patch.object(unsub, "one_click_post") as post:
            r = unsub.preview("1 and 2")
        post.assert_not_called()
        self.assertIn("Preview", r["say"])
        self.assertIn("11 emails", r["say"])
        self.assertEqual(unsub.load_rules(), [])

    def test_full_confirmed_flow(self):
        unsub.scan(FIXTURE)
        unsub.preview("all")
        opened, archived = [], []
        resp = mock.Mock(status=200)
        opener = mock.Mock()
        opener.open.return_value = resp
        r = unsub.confirm(opened.append, opener=opener, archive=lambda a: archived.extend(a) or 15)
        req = opener.open.call_args[0][0]
        self.assertEqual((req.get_method(), req.data), ("POST", b"List-Unsubscribe=One-Click"))
        self.assertEqual(req.full_url, "https://shop.example/u?t=1")
        self.assertEqual(len(opened), 2)  # mailto draft + web page
        self.assertTrue(opened[0].startswith("mailto:leave@news.example"))
        self.assertEqual(opened[1], "http://blog.example/unsub")
        self.assertEqual(sorted(archived), ["b@blog.example", "deals@shop.example", "hi@news.example"])
        self.assertEqual(sorted(unsub.load_rules()), sorted(archived))
        self.assertIn("1 unsubscribed", r["say"])
        assert_mode(self, unsub.rules_path(), 0o600)
        # plan is spent: a second confirm does nothing
        self.assertIn("Nothing to confirm", unsub.confirm(opened.append)["say"])
        # swept senders are skipped on the next scan
        self.assertIn("No newsletters", unsub.scan(FIXTURE)["say"])

    def test_pick_and_go_has_no_confirm_step_and_undoes(self):
        unsub.scan(FIXTURE)
        opened, archived = [], []
        opener = mock.Mock()
        opener.open.return_value = mock.Mock(status=200)
        r = unsub.pick_and_go("1", opened.append, opener=opener, archive=lambda a: archived.extend(a) or 5)
        self.assertNotIn("confirm unsubscribe", r["say"])
        self.assertEqual(len(unsub.load_rules()), 1)
        self.assertIn("Undone", unsub.undo_last()["say"])
        self.assertEqual(unsub.load_rules(), [])

    def test_failed_one_click_falls_back_to_mailto(self):
        unsub.scan(FIXTURE)
        unsub.preview("1")
        opened = []
        opener = mock.Mock()
        opener.open.side_effect = OSError("down")
        unsub.confirm(opened.append, opener=opener, archive=lambda a: 0)
        self.assertTrue(opened and opened[0].startswith("mailto:u@shop.example"))

    def test_cancel(self):
        unsub.scan(FIXTURE)
        unsub.preview("1")
        unsub.cancel()
        self.assertIn("Nothing to confirm", unsub.confirm(lambda u: None)["say"])

    def test_expired_plan(self):
        unsub.scan(FIXTURE)
        unsub._plan["at"] -= unsub.PLAN_TTL + 1
        self.assertIn("No newsletter list", unsub.preview("1")["say"])

    def test_not_set_up(self):
        with mock.patch.object(unsub, "fetch_raw", side_effect=unsub.integrations.NotSetUp("mail")):
            r = quick.run({"do": "unsub", "step": "scan"}, lambda *a: None)
        self.assertTrue(r)


class Safety(unittest.TestCase):
    def test_no_private_or_plain_http_posts(self):
        self.assertFalse(unsub.one_click_post("http://example.com/u"))
        self.assertFalse(unsub.one_click_post("https://127.0.0.1/u"))
        self.assertFalse(unsub.one_click_post("https://localhost/u"))

    def test_phrases(self):
        for t, step in [("clean up newsletters", "scan"), ("Nimbus, clean up my newsletters", "scan"),
                        ("unsubscribe from 1, 3 and 5", "pick"), ("unsubscribe from all", "pick"),
                        ("confirm unsubscribe", "confirm"), ("cancel unsubscribe", "cancel")]:
            m = quick.match(t)
            self.assertTrue(m and m[1]["do"] == "unsub" and m[1]["step"] == step, t)
        m = quick.match("unsubscribe from 1, 3 and 5")
        self.assertEqual(unsub.parse_choice(m[1]["text"], 5), [0, 2, 4])


if __name__ == "__main__":
    unittest.main()
