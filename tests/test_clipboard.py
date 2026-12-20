import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest
from unittest import mock

import clipboard_hist as ch
import quick
from tests.winpaths import assert_mode  # noqa: E402


class Sandbox(unittest.TestCase):
    """History and config live in a temp folder; the real clipboard is replaced by a fake."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clip = {"text": ""}
        for name, val in (("PATH", os.path.join(self.tmp.name, "hist.json")),
                          ("CONFIG", os.path.join(self.tmp.name, "config.json"))):
            p = mock.patch.object(ch, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(ch, "_items", None)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ch, "_last_hash", "")
        p.start()
        self.addCleanup(p.stop)
        for name, fn in (("get_text", lambda: self.clip["text"]),
                         ("set_text", lambda t: self.clip.update(text=t)),
                         ("from_password_manager", lambda: self.clip.get("pm", False))):
            p = mock.patch.object(ch, name, fn)
            p.start()
            self.addCleanup(p.stop)


class Cleaning(unittest.TestCase):
    def test_tracking_removed_other_params_kept(self):
        u = ch.clean_url("https://example.com/a?id=3&utm_source=x&utm_medium=y&fbclid=zz#top")
        self.assertEqual(u, "https://example.com/a?id=3#top")

    def test_youtube_keeps_time_drops_share_id(self):
        self.assertEqual(ch.clean_url("https://youtu.be/abc?si=QQ&t=42"), "https://youtu.be/abc?t=42")

    def test_trailing_punctuation_not_part_of_link(self):
        self.assertEqual(ch.clean_text("see this link https://a.com/x?utm_source=1."), "See this link https://a.com/x.")

    def test_amazon_ref_path(self):
        self.assertEqual(ch.clean_url("https://www.amazon.com/dp/B0/ref=sr_1_1?pd_rd_r=1&tag=x"),
                         "https://www.amazon.com/dp/B0?tag=x")

    def test_spacing(self):
        self.assertEqual(ch.clean_text("Hello ,world  .Next one​ ;ok  \r\n\r\n\r\n\r\nBye  "),
                         "Hello, world. Next one; ok\n\nBye")

    def test_all_caps_to_sentence_case_keeps_links(self):
        self.assertEqual(ch.clean_text("HELLO THERE. VISIT https://Foo.com/Bar NOW"),
                         "Hello there. Visit https://Foo.com/Bar now")

    def test_lowercase_prose_gets_capitals(self):
        self.assertEqual(ch.clean_text("i went home. it was late"), "I went home. It was late")

    def test_mixed_case_and_indent_left_alone(self):
        code = "def f(x):\n    return x  + 1"
        self.assertEqual(ch.clean_text(code), "def f(x):\n    return x + 1")

    def test_shell_command_not_capitalised(self):
        self.assertEqual(ch.clean_text("ls -la /tmp"), "ls -la /tmp")

    def test_path_and_email_not_recased(self):
        self.assertEqual(ch.clean_text("mail bob@Example.com about /home/Bob/file.txt"),
                         "Mail bob@Example.com about /home/Bob/file.txt")


class Secrets(unittest.TestCase):
    def test_looks_secret(self):
        self.assertTrue(ch.looks_secret("sk-abcdefghijklmnopqrstuvwx"))
        self.assertTrue(ch.looks_secret("Tr0ub4dor&3xYz!"))
        self.assertTrue(ch.looks_secret("ghp_" + "a" * 30))

    def test_normal_text_not_secret(self):
        for t in ("hello world", "https://example.com/some/page?x=1", "bob@example.com", "/home/me/Documents/file.txt",
                  "Meeting at 5pm tomorrow"):
            self.assertFalse(ch.looks_secret(t), t)

    def test_password_manager_types(self):
        self.assertTrue(ch._hidden_types("text/plain\nx-kde-passwordManagerHint\n"))
        self.assertFalse(ch._hidden_types("text/plain\ntext/html\n"))


class History(Sandbox):
    def test_order_dedupe_and_cap(self):
        for i in range(60):
            ch.add(f"item number {i}")
        ch.add("item number 30")
        got = ch.items()
        self.assertEqual(len(got), ch.MAX_ITEMS)
        self.assertEqual(got[0]["t"], "item number 30")
        self.assertEqual(sum(1 for i in got if i["t"] == "item number 30"), 1)
        self.assertEqual(got[1]["t"], "item number 59")

    def test_file_is_private_and_reloads(self):
        ch.add("keep me")
        if os.name == "posix":
            assert_mode(self, ch.PATH, 0o600)
        ch._items = None
        self.assertEqual(ch.items()[0]["t"], "keep me")

    def test_secrets_and_giant_text_skipped(self):
        self.assertFalse(ch.add("sk-abcdefghijklmnopqrstuvwx"))
        self.assertFalse(ch.add("x " * ch.MAX_CHARS))
        self.assertFalse(ch.add("   "))
        self.assertEqual(ch.items(), [])

    def test_poll_stores_new_text_once(self):
        self.clip["text"] = "first copy"
        self.assertTrue(ch.poll_once())
        self.assertFalse(ch.poll_once())
        self.clip["text"] = "second copy"
        self.assertTrue(ch.poll_once())
        self.assertEqual([i["t"] for i in ch.items()], ["second copy", "first copy"])

    def test_poll_skips_password_manager(self):
        self.clip.update(text="a normal looking line", pm=True)
        self.assertFalse(ch.poll_once())
        self.assertEqual(ch.items(), [])

    def test_privacy_off_stops_and_deletes(self):
        ch.add("old copy")
        ch.set_enabled(False)
        self.assertFalse(ch.enabled())
        self.assertEqual(ch.items(), [])
        self.assertFalse(os.path.exists(ch.PATH))
        self.clip["text"] = "after off"
        self.assertFalse(ch.poll_once())
        self.assertEqual(ch.items(), [])
        self.assertIn("off", ch.run({"do": "clip_history"})["say"])
        ch.set_enabled(True)
        self.assertTrue(ch.poll_once())

    def test_config_other_keys_survive(self):
        json.dump({"model": "x"}, open(ch.CONFIG, "w"))
        ch.set_enabled(False)
        self.assertEqual(json.load(open(ch.CONFIG)), {"model": "x", "clipboard_history": False})


class Commands(Sandbox):
    def test_words(self):
        cases = {"clipboard history": "clip_history", "show my clipboard history": "clip_history",
                 "what did I copy before": "clip_history", "paste what I copied before": "clip_paste",
                 "paste the previous one": "clip_paste", "paste the third one": "clip_paste",
                 "clean my clipboard": "clip_clean", "clean this text": "clip_clean",
                 "remove tracking from this link": "clip_clean", "copy this as plain text": "clip_plain",
                 "turn off clipboard history": "clip_privacy", "start recording clipboard history": "clip_privacy",
                 "clear clipboard history": "clip_clear"}
        for words, do in cases.items():
            self.assertEqual((ch.parse(words) or {}).get("do"), do, words)
        self.assertTrue(ch.parse("turn on clipboard history")["on"])
        self.assertFalse(ch.parse("stop saving my clipboard history")["on"])
        self.assertEqual(ch.parse("paste the third one")["n"], 3)

    def test_not_ours(self):
        for words in ("paste", "clean this up", "what's in my clipboard", "translate my clipboard to French",
                      "open chrome", "copy", "turn off the lights"):
            self.assertIsNone(ch.parse(words), words)

    def test_quick_match_routes_here_and_existing_rules_win(self):
        self.assertEqual(quick.match("clean my clipboard")[1]["do"], "clip_clean")
        self.assertEqual(quick.match("what's in my clipboard")[1]["do"], "clipboard")
        self.assertEqual(quick.match("nimbus, paste what I copied before")[1]["do"], "clip_paste")

    def test_paste_earlier_puts_it_on_clipboard(self):
        ch.add("older")
        ch.add("newer")
        self.clip["text"] = "newer"
        r = ch.run({"do": "clip_paste", "n": 2})
        self.assertEqual(self.clip["text"], "older")
        self.assertIn("older", r["say"])

    def test_paste_counts_a_copy_the_watcher_has_not_seen_yet(self):
        ch.add("old")
        self.clip["text"] = "brand new"
        ch.run({"do": "clip_paste", "n": 2})
        self.assertEqual(self.clip["text"], "old")

    def test_paste_without_history(self):
        self.assertIn("Nothing earlier", ch.run({"do": "clip_paste", "n": 2})["say"])

    def test_clean_sets_clipboard_and_says_tracking(self):
        self.clip["text"] = "https://a.com/p?utm_source=n&x=1"
        r = ch.run({"do": "clip_clean"})
        self.assertEqual(self.clip["text"], "https://a.com/p?x=1")
        self.assertIn("tracking", r["say"])
        self.assertEqual(ch.run({"do": "clip_clean"})["say"], "It was already clean")

    def test_plain_rewrites_text_only(self):
        self.clip["text"] = "some text"
        ch.run({"do": "clip_plain"})
        self.assertEqual(self.clip["text"], "some text")

    def test_empty_clipboard(self):
        self.assertIn("no text", ch.run({"do": "clip_clean"})["say"])

    def test_history_card_and_quick_run(self):
        ch.add("alpha")
        ch.add("beta")
        out = []
        quick.run({"do": "clip_history"}, lambda k, v: out.append((k, v)))
        card = next(v for k, v in out if k == "card")
        self.assertEqual(card["items"], ["1. beta", "2. alpha"])


if __name__ == "__main__":
    unittest.main()
