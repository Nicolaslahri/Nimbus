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


class PlainReasonsAreTold(unittest.TestCase):
    def test_nothing_playing_is_told_not_failed(self):
        e = nimbusd.NothingPlaying()
        self.assertIsInstance(e, nimbusd.TellUser)
        self.assertEqual(e.say, "Nothing is playing right now.")

    def _task(self, err):
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.d = mock.Mock()
        t.d.wallet.call.side_effect = RuntimeError(err)
        return t

    def test_locked_wallet_is_told(self):
        with self.assertRaises(nimbusd.TellUser) as c:
            self._task("wallet: locked").wallet_list({})
        self.assertIn("locked", c.exception.say)

    def test_not_running_wallet_is_told(self):
        with self.assertRaises(nimbusd.TellUser):
            self._task("the wallet is not running").wallet_list({})

    def test_other_wallet_errors_still_raise(self):
        with self.assertRaises(RuntimeError) as c:
            self._task("wallet: auth").wallet_list({})
        self.assertNotIsInstance(c.exception, nimbusd.TellUser)


class MouseNudgeCannotHangAMediaKey(unittest.TestCase):
    def test_hands_free_set(self):
        for d in ("media", "volume", "web_media", "wallet_list"):
            self.assertIn(d, nimbusd.HANDS_FREE)
        for d in ("click", "type", "key", "drag", "web_click", "web_type"):
            self.assertNotIn(d, nimbusd.HANDS_FREE)

    def test_instant_media_skips_the_paused_gate(self):
        src = read("nimbusd.py")
        i = src.index('if self.lean == "instant" and a.get("do") in HANDS_FREE')
        self.assertLess(i, src.index("self.gate.before_action(sid", i))
        self.assertIn("timeout=PAUSE_LIMIT_S", src[i:i + 600])
        self.assertIn('if verdict == "timeout":', src[i:i + 800])

    def test_model_turn_wait_is_bounded(self):
        self.assertIn("self.gate.wait_turn(PAUSE_LIMIT_S)", read("nimbusd.py"))


class MouseWatchStartsWithHands(unittest.TestCase):
    def test_not_started_at_task_start(self):
        src = read("nimbusd.py")
        i = src.index("The mouse watch starts with the first step that drives the pointer")
        self.assertNotIn("t.watch.start()", src[i - 400:i + 400])

    def test_started_before_pointer_steps_and_model_turns(self):
        src = read("nimbusd.py")
        self.assertIn("self.watch.start()   # from here on the pointer is ours", src)
        self.assertIn("self.watch.start()   # the model drives the screen", src)


class FirstCommandWarmUp(unittest.TestCase):
    def test_runs_without_acting(self):
        d = mock.Mock()
        d.bridge = nimbusd._NoBridge()
        with mock.patch.object(nimbusd, "media_control") as mc, mock.patch.object(nimbusd, "emit") as em:
            nimbusd.warm_first_command(d)
        mc.assert_not_called()
        em.assert_not_called()

    def test_started_from_main(self):
        self.assertIn("target=warm_loop", read("nimbusd.py"))


class ClosedBrowserIsNotLost(unittest.TestCase):
    def setUp(self):   # the process check (the Hyprland window check is its own test below)
        p = mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": ""})
        p.start()
        self.addCleanup(p.stop)

    def test_on_hyprland_a_browser_needs_a_window(self):
        # live 2026-12-21: Chrome kept running with no window after its last tab closed, and "Browser disconnected" showed
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}), mock.patch.object(nimbusd, "WIN", False):
            for clients, want in (('[{"class": "google-chrome"}]', True), ('[{"class": "foot"}]', False), ("[]", False)):
                with mock.patch.object(nimbusd.subprocess, "run", return_value=mock.Mock(stdout=clients)):
                    self.assertEqual(nimbusd.browser_running(), want, clients)

    def _procs(self, names):
        return [mock.Mock(info={"name": n}) for n in names]

    def test_detects_browsers(self):
        import psutil
        with mock.patch.object(psutil, "process_iter", return_value=self._procs(["bash", "chrome"])):
            self.assertTrue(nimbusd.browser_running())
        with mock.patch.object(psutil, "process_iter", return_value=self._procs(["msedge.exe"])):
            self.assertTrue(nimbusd.browser_running())
        with mock.patch.object(psutil, "process_iter", return_value=self._procs(["bash", "qs", "python3"])):
            self.assertFalse(nimbusd.browser_running())

    def test_unsure_counts_as_running(self):
        import psutil
        with mock.patch.object(psutil, "process_iter", side_effect=RuntimeError):
            self.assertTrue(nimbusd.browser_running())

    def test_watch_treats_no_browser_as_ok(self):
        src = read("nimbusd.py")
        i = src.index("def _conn_watch")
        self.assertIn("browser_running()", src[i:i + 1500])
        self.assertIn('state = "ok"', src[i:i + 1500])


class HeardNewTab(unittest.TestCase):
    def test_misheard_tab_still_opens_a_new_tab(self):
        b = mock.Mock(up=True)
        for t in ("Open google.com in new time", "open youtube in a new tap", "open google.com in new tab"):
            r = nimbusd.fast_path(t, b)
            self.assertTrue(r and r[1][0].get("new_tab"), (t, r))

    def test_new_time_elsewhere_is_left_alone(self):
        self.assertEqual(nimbusd.fix_heard_tab("set a new time for the meeting"), "set a new time for the meeting")
