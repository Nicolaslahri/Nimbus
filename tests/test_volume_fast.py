import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import nimbusd


class T(unittest.TestCase):
    def act(self, phrase):
        r = nimbusd.fast_path(phrase, mock.Mock(up=False))
        return r[1] if r else None

    def test_set_absolute_no_model(self):
        for p in ("set volume to 40 percent", "Set the volume to 40 percent.", "set volume to 40%", "volume 40",
                  "put the volume at 40 per cent", "set my volume to 40"):
            self.assertEqual(self.act(p), [{"do": "volume", "set": 40}], p)

    def test_clamped_and_zero(self):
        self.assertEqual(self.act("set volume to 250 percent"), [{"do": "volume", "set": 100}])
        self.assertEqual(self.act("set volume to 0 percent"), [{"do": "volume", "set": 0}])

    def test_does_not_steal_other_commands(self):
        self.assertIsNone(self.act("set volume to loud"))
        self.assertEqual(self.act("volume up"), [{"do": "volume", "change": 10}])



if __name__ == "__main__":
    unittest.main()
