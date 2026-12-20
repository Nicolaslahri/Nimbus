"""Reading model replies: JSON extraction and action validation."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import replyparse  # noqa: E402
import routing_corpus as C  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class ParseReply(unittest.TestCase):
    def test_corpus(self):
        for raw, expected in C.REPLIES:
            with self.subTest(raw=raw):
                self.assertEqual(replyparse.parse_reply(raw), expected)

    def test_none_and_empty(self):
        self.assertIsNone(replyparse.parse_reply(None))
        self.assertIsNone(replyparse.parse_reply(""))

    def test_big_reply_is_fast(self):
        raw = "x " * 50000 + '{"say": "end"}'
        self.assertEqual(replyparse.parse_reply(raw), {"say": "end"})

    def test_many_stray_braces_do_not_blow_up(self):
        self.assertIsNone(replyparse.parse_reply("{ " * 2000))


class Actions(unittest.TestCase):
    def test_corpus(self):
        for action, ok in C.ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(replyparse.action_problem(action) is None, ok, replyparse.action_problem(action))

    def test_validate_splits_good_and_bad(self):
        good, bad = replyparse.validate_actions([{"do": "key", "keys": "a"}, {"do": "nope"}, 3, {"do": "wheel", "notches": 1}])
        self.assertEqual([a["do"] for a in good], ["key", "wheel"])
        self.assertEqual(len(bad), 2)
        self.assertIn("action 1", bad[0])
        self.assertEqual(replyparse.validate_actions(None), ([], []))
        self.assertEqual(replyparse.validate_actions("key")[1], ["actions is not a list"])

    def test_known_do_covers_every_action_the_daemon_runs(self):
        src = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        body = src[src.index("    def act(self, a: dict, windows"):src.index("    def scroll_target(self)")]
        names = set(re.findall(r'\bdo == "([a-z_]+)"', body))
        for group in re.findall(r"\bdo in \(([^)]*)\)", body):
            names |= set(re.findall(r'"([a-z_]+)"', group))
        self.assertGreater(len(names), 30)
        self.assertEqual(sorted(names - replyparse.KNOWN_DO), [], "act() runs actions replyparse.KNOWN_DO does not list")


if __name__ == "__main__":
    unittest.main()
