"""The "No network" pill's data: is a network link up at all (offline.link_up), the snapshot's `link` flag, opening the system's network
page, and the daemon commands behind the Offline pill's Reconnect and Open network settings.
Run alone: PYTHONPATH=. python3 -m unittest tests.test_offline_link"""
import pathlib, tempfile, unittest
from unittest import mock

import offline

ROOT = pathlib.Path(__file__).resolve().parent.parent


class LinkUp(unittest.TestCase):
    def test_linux_reads_the_interfaces_and_skips_the_virtual_ones(self):
        names = ["lo", "docker0", "veth12", "wlan0"]
        states = {"wlan0": "down", "docker0": "up", "veth12": "up", "lo": "unknown"}

        def fake_open(path, *a, **k):
            return mock.mock_open(read_data=states[path.split("/")[-2]] + "\n")()
        with mock.patch.object(offline.sys, "platform", "linux"), mock.patch.object(offline.os, "listdir", return_value=names), \
                mock.patch("builtins.open", fake_open):
            self.assertFalse(offline.link_up())
            states["wlan0"] = "up"
            self.assertTrue(offline.link_up())

    def test_an_unreadable_system_says_unknown(self):
        with mock.patch.object(offline.sys, "platform", "linux"), mock.patch.object(offline.os, "listdir", side_effect=OSError):
            self.assertIsNone(offline.link_up())

    def test_other_systems_look_for_an_address_that_is_not_loopback_or_self_assigned(self):
        with mock.patch.object(offline.sys, "platform", "win32"):
            with mock.patch.object(offline.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("169.254.3.4", 0)), (2, 1, 6, "", ("127.0.0.1", 0))]):
                self.assertFalse(offline.link_up())
            with mock.patch.object(offline.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("192.168.0.24", 0))]):
                self.assertTrue(offline.link_up())


class Snapshot(unittest.TestCase):
    def make(self, mode="auto"):
        d = tempfile.mkdtemp(prefix="nimbus-offline-link-")
        self.addCleanup(__import__("shutil").rmtree, d, True)
        return offline.Offline(d + "/queue.json", mode)

    def test_online_link_is_true_without_asking(self):
        o = self.make()
        with mock.patch.object(offline, "link_up", side_effect=AssertionError("not asked while online")):
            self.assertIs(o.snapshot()["link"], True)

    def test_offline_with_no_link_says_no_network(self):
        o = self.make()
        o.net._online = False; o.net._fails = 9
        with mock.patch.object(offline, "link_up", return_value=False):
            s = o.snapshot()
        self.assertTrue(s["offline"]); self.assertIs(s["link"], False)
        self.assertEqual(s["hint"].split(",")[0], "No network connection")

    def test_offline_with_a_link_is_just_no_internet(self):
        o = self.make()
        o.net._online = False; o.net._fails = 9
        with mock.patch.object(offline, "link_up", return_value=True):
            s = o.snapshot()
        self.assertIs(s["link"], True); self.assertTrue(s["hint"].startswith("No internet"))


class OpenSettings(unittest.TestCase):
    def test_linux_takes_the_first_tool_that_exists(self):
        started = []
        have = {"gnome-control-center": "/usr/bin/gnome-control-center"}
        ok = offline.open_network_settings("linux", which=lambda n: have.get(n), popen=lambda cmd, **k: started.append(cmd))
        self.assertTrue(ok); self.assertEqual(started, [["gnome-control-center", "network"]])

    def test_nothing_installed_is_false(self):
        self.assertFalse(offline.open_network_settings("linux", which=lambda n: None, popen=lambda *a, **k: self.fail("started")))

    def test_mac_and_windows_use_their_own_pages(self):
        started = []
        self.assertTrue(offline.open_network_settings("darwin", popen=lambda cmd, **k: started.append(cmd)))
        self.assertEqual(started[0][0], "open")
        with mock.patch.object(offline.os, "startfile", create=True) as sf:
            self.assertTrue(offline.open_network_settings("win32"))
            sf.assert_called_once_with("ms-settings:network")


class DaemonCommands(unittest.TestCase):
    def test_the_daemon_knows_both_commands(self):
        src = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        self.assertIn('elif cmd == "net_recheck":', src)
        self.assertIn("self.net.net.check()", src)
        self.assertIn('elif cmd == "open_network_settings":', src)
        self.assertIn("offline.open_network_settings()", src)


if __name__ == "__main__":
    unittest.main()
