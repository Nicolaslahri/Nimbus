"""learning_hooks: the guarded bridge nimbusd uses (no nimbusd import)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import learning_hooks as lh  # noqa: E402
from learning import core  # noqa: E402


class Hooks(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.out = []
        lh.start(self.d, lambda ev, data: self.out.append((ev, data)))

    def tearDown(self):
        lh._L = None

    def test_learn_then_instant_replay_and_gate(self):
        ctx = lh.begin("when I say standup open slack", "voice", "kitty")
        lh.taint(ctx, "screen")
        r = lh.learn(ctx, {"kind": "lesson", "text": "Slack search needs ctrl+k", "app": "slack"})
        self.assertTrue(r.startswith("quarantine"), r)            # tainted model write never becomes active
        L = lh._L
        L.propose(core.make_turn_ctx("standup", "user_voice"), core.Draft(
            core.Kind.skill, "standup opens slack", "standup", {"steps": [{"do": "open", "args": {"target": "slack"}}]}))
        c2 = lh.begin("standup", "voice")
        got = lh.instant(c2, lambda q: True)
        self.assertEqual(got[1], [{"do": "open", "target": "slack"}])
        self.assertTrue(c2.replay)
        self.assertEqual(lh.gate(c2, {"do": "run", "cmd": "ls"}), "confirm")
        self.assertEqual(lh.gate(lh.begin("x", ""), {"do": "run", "cmd": "ls"}), "allow")

    def test_never_raises_when_off(self):
        lh._L = None
        for f, a in ((lh.begin, ("x",)), (lh.intercept, (None,)), (lh.note, (None,)), (lh.command, ({"op": "list"},))):
            f(*a)
        self.assertEqual(lh.gate(None, {"do": "run"}), "allow")


if __name__ == "__main__":
    unittest.main()
