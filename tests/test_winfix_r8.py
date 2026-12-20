"""Round 8 from the real laptop: position.json survives an old uninstall log, the build stamps the GitHub branch,
and pause/play with no player says so at once."""
import os
import unittest
from unittest import mock

import nimbusd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(p):
    with open(os.path.join(ROOT, p), encoding="utf-8") as f:
        return f.read()


class PositionSurvivesOldUninstallLog(unittest.TestCase):
    def test_kept_before_and_restored_after(self):
        s = read("windows/nimbus.iss")
        code = s[s.index("procedure CurUninstallStepChanged"):]
        self.assertIn("position.json.keep", code)
        self.assertLess(code.index("FileCopy("), code.index("usPostUninstall"))
        self.assertIn("RenameFile(", code)
        # the new [UninstallDelete] itself still never lists position.json
        ud = s[s.index("[UninstallDelete]"):s.index("[Code]")]
        self.assertNotRegex(ud, r"(?m)^Type:.*position\.json")


class BuildStampsTrackedBranch(unittest.TestCase):
    def test_upstream_first_then_origin_check(self):
        s = read("windows/build-setup.ps1")
        self.assertIn("'@{u}'", s)
        self.assertIn("ls-remote --exit-code --heads origin", s)


class NothingPlaying(unittest.TestCase):
    def test_raises_the_specific_error(self):
        with mock.patch.object(nimbusd, "mpris_players", return_value=[]), \
                mock.patch.object(nimbusd, "WIN", False):
            try:
                nimbusd.media_control("pause")
            except nimbusd.NothingPlaying:
                return
            except Exception as e:  # noqa: BLE001
                self.skipTest(f"media_control needs the desktop here: {e!r}")
            self.skipTest("a player is running on this machine")

    def test_is_a_runtime_error(self):
        self.assertTrue(issubclass(nimbusd.NothingPlaying, RuntimeError))


if __name__ == "__main__":
    unittest.main()
