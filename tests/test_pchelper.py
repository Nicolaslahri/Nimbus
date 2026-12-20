import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import shutil
import tempfile
import unittest
from unittest import mock

import pchelper
import quick
from tests.winpaths import make_symlink  # noqa: E402

GB = 1024 ** 3


def snap(**kw):
    s = {"cpu": 10, "cores": 8, "load1": 1.0, "uptime": 3600.0, "ram_total": 16 * GB, "ram_used": 4 * GB, "swap_total": 4 * GB,
         "swap_used": 0, "disk_busy": 5, "disk_dev": "nvme0n1", "top_cpu": [("firefox", 8.0)], "top_ram": [("firefox", 2.0 * GB)],
         "top_disk": [], "temps": [("CPU", 50.0)], "gpu": None}
    s.update(kw)
    return s


class Words(unittest.TestCase):
    def kind(self, phrase):
        a = pchelper.match(phrase)
        return a["what"] if a else None

    def test_phrases(self):
        cases = {
            "why is my pc so slow": "slow", "Why is my computer slow?": "slow", "my laptop feels sluggish": "slow",
            "what's slowing down my pc": "slow", "why is my laptop so hot": "slow",
            "free up space": "space", "free up some disk space": "space", "clean up my disk": "space",
            "what's taking up all my space": "space", "my disk is full": "space", "show me the biggest folders": "space",
            "is my internet down": "net", "is the wifi working?": "net", "check my internet": "net", "run a speed test": "net",
            "why is my internet so slow": "net", "am I online": "net",
            "battery health": "power", "how long will my battery last": "power", "am I on battery": "power",
            "any updates": "updates", "are there any updates available": "updates", "how many pending updates": "updates",
            "is my pc up to date": "updates", "pc checkup": "checkup", "run a health check": "checkup", "check my computer": "checkup",
        }
        for phrase, want in cases.items():
            self.assertEqual(self.kind(phrase), want, phrase)

    def test_leaves_other_commands_alone(self):
        for phrase in ("battery", "what's eating my gpu", "disk space", "what's my ip", "check for nimbus updates",
                       "update nimbus", "turn off wifi", "volume 50", "how's my computer doing", "set a timer for 5 minutes"):
            self.assertIsNone(pchelper.match(phrase), phrase)

    def test_speed_test_asks_for_the_big_download(self):
        self.assertTrue(pchelper.match("run a speed test")["speed"])
        self.assertNotIn("speed", pchelper.match("is my internet down"))

    def test_quick_routes_to_it_first(self):
        label, args = quick.match("Nimbus, why is my PC so slow?")
        self.assertEqual(args, {"do": "pc", "what": "slow"})
        self.assertEqual(label, pchelper.LABEL["slow"])
        self.assertEqual(quick.match("battery")[1]["do"], "system")  # the plain battery reading is unchanged


class SlowDiagnosis(unittest.TestCase):
    def levels(self, **kw):
        return [(f["level"], f["text"]) for f in pchelper.diagnose_slow(snap(**kw))]

    def test_quiet_machine(self):
        out = self.levels()
        self.assertEqual(out[0][0], "ok")

    def test_cpu_maxed_names_the_culprit(self):
        out = self.levels(cpu=97, top_cpu=[("ffmpeg", 80.0)])
        self.assertEqual(out[0][0], "bad")
        self.assertIn("ffmpeg", out[0][1])

    def test_memory_and_swap(self):
        out = self.levels(ram_used=15 * GB, top_ram=[("chrome", 6.1 * GB)], swap_used=3 * GB)
        text = " ".join(t for _, t in out)
        self.assertIn("almost full", text)
        self.assertIn("chrome alone holds 6.1 GB", text)
        self.assertIn("swapping", text)

    def test_disk_bottleneck_heat_and_uptime(self):
        out = self.levels(disk_busy=99, top_disk=[("baloo", 120e6)], temps=[("CPU", 93.0)], uptime=20 * 86400)
        levels = [l for l, _ in out]
        self.assertEqual(levels[:2], ["bad", "bad"])  # worst first
        text = " ".join(t for _, t in out)
        self.assertIn("baloo", text)
        self.assertIn("93 C", text)
        self.assertIn("20 days", text)

    def test_gpu(self):
        g = {"name": "4090", "util": 99, "used": 20 * GB, "total": 24 * GB, "temp": 60.0}
        self.assertIn("GPU is flat out", " ".join(t for _, t in self.levels(gpu=g)))

    def test_report_offers_to_close_the_hog_but_never_a_system_program(self):
        r = pchelper.slow_report(snap(cpu=95, top_cpu=[("ffmpeg", 90.0)]))
        labels = [a["label"] for a in r["card"]["actions"]]
        self.assertIn("Close ffmpeg", labels)
        r = pchelper.slow_report(snap(cpu=95, top_cpu=[("Hyprland", 90.0)]))
        self.assertNotIn("Close Hyprland", [a["label"] for a in r["card"]["actions"]])
        quiet = pchelper.slow_report(snap())
        self.assertFalse([a for a in quiet["card"]["actions"] if a["what"] == "pc_ask"])
        self.assertTrue(r["say"])

    def test_protected_names(self):
        for n in ("systemd", "Hyprland", "python3.12", "svchost.exe", "explorer", "nimbusd", "quickshell"):
            self.assertTrue(pchelper.protected(n), n)
        for n in ("firefox", "chrome.exe", "ffmpeg", "steam"):
            self.assertFalse(pchelper.protected(n), n)

    def test_windows_snapshot_parse(self):
        j = {"procs": [{"Name": "chrome#1", "PercentProcessorTime": 80, "WorkingSetPrivate": 2 * GB, "IODataBytesPerSec": 10},
                       {"Name": "chrome#2", "PercentProcessorTime": 40, "WorkingSetPrivate": 1 * GB, "IODataBytesPerSec": 5},
                       {"Name": "code", "PercentProcessorTime": 8, "WorkingSetPrivate": 500e6, "IODataBytesPerSec": 0}],
             "os": {"TotalVisibleMemorySize": 16 * 1024 * 1024, "FreePhysicalMemory": 2 * 1024 * 1024,
                    "TotalVirtualMemorySize": 24 * 1024 * 1024, "FreeVirtualMemory": 5 * 1024 * 1024,
                    "LastBootUpTime": "2026-12-01T00:00:00Z"},
             "disk": {"PercentDiskTime": 100}, "cpu": {"PercentProcessorTime": 91}, "temp": {"CurrentTemperature": 3650},
             "cores": 4, "now": "2026-12-19T00:00:00Z"}
        s = pchelper.parse_win_snapshot(j)
        self.assertEqual(s["top_cpu"][0], ("chrome", 30.0))  # 120 % of one core over 4 cores
        self.assertEqual(s["top_ram"][0][0], "chrome")
        self.assertEqual(s["cpu"], 91)
        self.assertAlmostEqual(s["ram_used"] / GB, 14.0)
        self.assertEqual(s["disk_busy"], 100)
        self.assertAlmostEqual(s["temps"][0][1], 91.85, places=1)
        self.assertEqual(round(s["uptime"] / 86400), 18)
        self.assertTrue(pchelper.diagnose_slow({**s, "gpu": None}))
        one = pchelper.parse_win_snapshot({"procs": {"Name": "solo", "PercentProcessorTime": 4}, "cores": 1})  # a single item is a bare dict
        self.assertEqual(one["top_cpu"], [("solo", 4.0)])

    def test_real_linux_snapshot_has_the_shape(self):
        if pchelper.WIN or not os.path.isdir("/proc"):
            self.skipTest("Linux only")
        s = pchelper.snapshot_linux(0.1)
        for k in ("cpu", "cores", "ram_total", "ram_used", "top_cpu", "top_ram", "disk_busy", "temps"):
            self.assertIn(k, s)
        self.assertTrue(0 <= s["cpu"] <= 100)
        self.assertGreater(s["ram_total"], 0)


class NetDiagnosis(unittest.TestCase):
    base = {"gateway": "192.168.0.1", "gw_ms": 2.0, "gw_loss": 0, "ip_ms": 15.0, "dns_ms": 20.0, "wifi": None, "dns_servers": ["1.1.1.1"], "mbps": 120.0}

    def head(self, **kw):
        return pchelper.diagnose_net({**self.base, **kw})

    def test_each_layer(self):
        self.assertEqual(self.head(gateway=None, gw_ms=None)[0], "No connection")
        self.assertEqual(self.head(gw_ms=None)[0], "Router unreachable")
        self.assertEqual(self.head(ip_ms=None)[0], "Internet down")
        h, fs = self.head(dns_ms=None)
        self.assertEqual(h, "DNS is failing")
        self.assertIn("1.1.1.1", fs[-1]["text"])
        self.assertEqual(self.head()[0], "Internet is working")

    def test_working_but_poor(self):
        _, fs = self.head(gw_loss=30, wifi={"ssid": "home", "signal": 25}, mbps=2.0)
        text = " ".join(f["text"] for f in fs)
        self.assertIn("30%", text)
        self.assertIn("signal is weak", text)
        self.assertIn("2 Mbps", text)
        self.assertEqual([f["level"] for f in fs if "Mbps" in f["text"]], ["warn"])

    def test_report_text(self):
        r = pchelper.net_report(facts={**self.base})
        self.assertIn("120 megabits", r["say"])
        down = pchelper.net_report(facts={**self.base, "ip_ms": None, "mbps": None})
        self.assertIn("Internet down", down["say"])
        self.assertEqual(down["card"]["icon"], "wifi_off")

    def test_ping_parsing(self):
        self.assertEqual(pchelper.parse_ping("3 packets transmitted, 3 received, 0% packet loss, time 2003ms\nrtt min/avg/max/mdev = 0.9/1.5/2.1/0.4 ms"), (1.5, 0))
        self.assertEqual(pchelper.parse_ping("Packets: Sent = 3, Received = 2, Lost = 1 (33% loss),\n    Minimum = 8ms, Maximum = 12ms, Average = 10ms"), (10.0, 33))
        self.assertEqual(pchelper.parse_ping("3 packets transmitted, 0 received, 100% packet loss"), (None, 100))

    def test_gateway_from_proc(self):
        data = "Iface\tDestination\tGateway\tFlags\nwlan0\t00000000\t0100A8C0\t0003\neth0\t0000A8C0\t00000000\t0001\n"
        with mock.patch.object(pchelper, "WIN", False), mock.patch.object(pchelper, "_read", return_value=data):
            self.assertEqual(pchelper.default_gateway(), "192.168.0.1")


class Power(unittest.TestCase):
    def make_supply(self, root, **files):
        d = os.path.join(root, "BAT0")
        os.makedirs(d)
        for k, v in files.items():
            open(os.path.join(d, k), "w").write(str(v))

    def test_reads_sysfs_and_estimates(self):
        with tempfile.TemporaryDirectory() as root:
            self.make_supply(root, type="Battery", capacity=40, status="Discharging", energy_now=20_000_000, energy_full=40_000_000,
                             energy_full_design=50_000_000, power_now=10_000_000, cycle_count=312, model_name="X")
            ac = os.path.join(root, "AC")
            os.makedirs(ac)
            open(os.path.join(ac, "type"), "w").write("Mains")
            open(os.path.join(ac, "online"), "w").write("0")
            b = pchelper.read_battery_linux(root)
        hours, health = pchelper.battery_estimate(b)
        self.assertAlmostEqual(hours, 2.0)
        self.assertEqual(health, 80)
        r = pchelper.power_report(b, profile="balanced", hog=("blender", 70.0))
        text = " ".join(f["text"] for f in r["card"]["findings"])
        self.assertIn("2 h 00 min", text)
        self.assertIn("80%", text)
        self.assertIn("312 charge cycles", text)
        self.assertIn("blender", text)
        self.assertIn("Power saver", text)
        self.assertTrue(r["say"].startswith("On battery, 40%"))

    def test_charge_based_battery(self):
        with tempfile.TemporaryDirectory() as root:
            self.make_supply(root, type="Battery", capacity=50, status="Charging", charge_now=2_000_000, charge_full=4_000_000,
                             charge_full_design=4_000_000, current_now=1_000_000, voltage_now=12_000_000)
            b = pchelper.read_battery_linux(root)
        hours, health = pchelper.battery_estimate(b)
        self.assertAlmostEqual(hours, 2.0)  # 2 Ah to go at 1 A
        self.assertEqual(health, 100)

    def test_desktop_has_no_battery(self):
        with tempfile.TemporaryDirectory() as root:
            r = pchelper.power_report(pchelper.read_battery_linux(root), profile="")
        self.assertEqual(r["card"]["title"], "No battery")

    def test_windows_battery_parse(self):
        b = pchelper.parse_win_battery({"b": {"EstimatedChargeRemaining": 61, "BatteryStatus": 1, "EstimatedRunTime": 140},
                                        "full": 45000, "design": 50000})
        self.assertEqual((b["pct"], b["status"], b["minutes"]), (61, "Discharging", 140))
        self.assertEqual(pchelper.battery_estimate(b)[1], 90)
        r = pchelper.power_report(b, profile="")
        self.assertIn("2 h 20 min", r["say"])
        unknown = pchelper.parse_win_battery({"b": {"EstimatedChargeRemaining": 100, "BatteryStatus": 2, "EstimatedRunTime": 71582788}})
        self.assertIsNone(unknown["minutes"])


class Updates(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(pchelper.parse_updates("pacman", "linux 7.3.8-1 -> 7.3.9-1\nfirefox 1 -> 2\n"), ["linux", "firefox"])
        self.assertEqual(pchelper.parse_updates("apt", "Listing...\nlibfoo/stable 2 amd64 [upgradable from: 1]\n"), ["libfoo"])
        self.assertEqual(pchelper.parse_updates("dnf", "\nkernel.x86_64   6.1   updates\nvim.x86_64  9  updates\n\nObsoleting Packages\nold.x86_64 1 x\n"),
                         ["kernel", "vim"])
        self.assertEqual(pchelper.parse_updates("flatpak", "org.mozilla.firefox\norg.gimp.GIMP\n"), ["org.mozilla.firefox", "org.gimp.GIMP"])
        self.assertEqual(pchelper.parse_winget("Name Id\n----\nFoo  a.b 1 2\n3 upgrades available."), 3)
        self.assertEqual(pchelper.parse_winget("No installed package found"), 0)

    @unittest.skipIf(os.name == "nt", "the Windows card opens Settings instead of offering a copyable command")
    def test_report(self):
        u = {"groups": [("System", ["linux", "firefox"]), ("Flatpak", [])], "cmd": "sudo pacman -Syu", "reboot": True, "tool": True}
        r = pchelper.updates_report(u)
        self.assertIn("2 updates pending", r["say"])
        self.assertIn("restart", r["say"])
        self.assertEqual(r["card"]["actions"][0]["what"], "copy")  # it only offers the command: no silent install
        self.assertEqual(r["card"]["actions"][0]["arg"], "sudo pacman -Syu")
        clean = pchelper.updates_report({"groups": [("System", [])], "cmd": "x", "reboot": False, "tool": True})
        self.assertEqual(clean["say"], "Everything is up to date")
        self.assertFalse(clean["card"]["actions"])


class FreeSpace(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.patches = [mock.patch.object(pchelper, "HOME", self.home), mock.patch.object(pchelper, "WIN", False),
                        mock.patch.dict(os.environ, {"XDG_CACHE_HOME": os.path.join(self.home, ".cache"),
                                                     "XDG_DATA_HOME": os.path.join(self.home, ".local/share")})]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        pchelper.PENDING.clear()

    def fill(self, rel, size=1000):
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "wb").write(b"x" * size)
        return path

    def report(self, caches_mb=200):
        caches = [(t, caches_mb * 1024 ** 2) for t in pchelper.cache_targets()]
        return pchelper.space_report(folders=[(os.path.join(self.home, "Videos"), 5 * GB, True)], caches=caches,
                                     trash_bytes=30 * 1024 ** 2, hints=[])

    def test_space_report_proposes_and_deletes_nothing(self):
        cache = self.fill(".cache/pip/wheel.whl")
        trash = self.fill(".local/share/Trash/files/old.iso")
        r = self.report()
        whats = [a["what"] for a in r["card"]["actions"]]
        self.assertIn("pc_ask", whats)
        self.assertNotIn("pc_do", whats)  # the card itself can never delete: only the confirm card can
        self.assertTrue(os.path.exists(cache) and os.path.exists(trash))
        self.assertIn("Nothing is deleted until you say yes", " ".join(f["text"] for f in r["card"]["findings"]))

    def test_two_steps_then_deletes_only_the_proposed_caches(self):
        cache = self.fill(".cache/pip/wheel.whl")
        keep = self.fill(".cache/other-app/state.db")
        docs = self.fill("Documents/thesis.docx")
        r = self.report()
        ask = next(a for a in r["card"]["actions"] if a["label"].startswith("Clear caches"))
        out = []
        pchelper.card_action("pc_ask", ask["arg"], lambda ev, d: out.append((ev, d)))
        self.assertTrue(os.path.exists(cache))  # asking deletes nothing
        confirm = out[-1][1]
        self.assertTrue(confirm["confirm"])
        self.assertIn("pip cache", " ".join(f["text"] for f in confirm["findings"]))
        yes = next(a for a in confirm["actions"] if a["what"] == "pc_do")
        pchelper.card_action("pc_do", yes["arg"], lambda ev, d: out.append((ev, d)))
        self.assertFalse(os.path.exists(cache))
        self.assertTrue(os.path.isdir(os.path.join(self.home, ".cache/pip")))  # the folder stays, its contents go
        self.assertTrue(os.path.exists(keep) and os.path.exists(docs))  # not on the list, not touched
        self.assertTrue(any("Freed" in str(d) for _, d in out))
        n = len(out)
        pchelper.card_action("pc_do", yes["arg"], lambda ev, d: out.append((ev, d)))  # a second click does nothing
        self.assertIn("already", out[n][1])

    def test_trash_needs_its_own_yes(self):
        trash = self.fill(".local/share/Trash/files/old.iso")
        r = self.report()
        ask = next(a for a in r["card"]["actions"] if a["label"].startswith("Empty trash"))
        out = []
        emit = lambda ev, d: out.append((ev, d))  # noqa: E731
        pchelper.card_action("pc_ask", ask["arg"], emit)
        self.assertTrue(os.path.exists(trash))
        self.assertIn("deleted for good", out[-1][1]["findings"][0]["text"])
        pchelper.card_action("pc_do", ask["arg"], emit)
        self.assertFalse(os.path.exists(trash))

    def test_a_forged_or_expired_token_does_nothing(self):
        victim = self.fill("Documents/keep.txt")
        out = []
        emit = lambda ev, d: out.append((ev, d))  # noqa: E731
        pchelper.card_action("pc_do", "deadbeef", emit)
        pchelper.card_action("pc_do", victim, emit)  # a path where a token should be
        pchelper.card_action("pc_ask", "nope", emit)
        self.assertTrue(os.path.exists(victim))
        self.assertTrue(all(ev == "say" for ev, _ in out))
        token = pchelper.propose("clean", items=[{"label": "x", "paths": [], "bytes": 1}], trash=False)
        pchelper.PENDING[token]["ts"] -= pchelper.PENDING_TTL + 5
        pchelper.card_action("pc_do", token, emit)
        self.assertIn("expired", out[-1][1])

    def test_paths_outside_the_allow_list_are_refused_even_in_a_proposal(self):
        victim = self.fill("Documents/keep.txt")
        token = pchelper.propose("clean", items=[{"label": "Documents", "paths": [os.path.dirname(victim), self.home], "bytes": 1}], trash=False)
        pchelper.card_action("pc_do", token, lambda ev, d: None)
        self.assertTrue(os.path.exists(victim))

    def test_symlinks_in_a_cache_are_not_followed(self):
        outside = self.fill("Documents/keep.txt")
        cache = os.path.join(self.home, ".cache/pip")
        os.makedirs(cache)
        make_symlink(os.path.dirname(outside), os.path.join(cache, "link"))
        pchelper.clear_dir_contents(cache)
        self.assertTrue(os.path.exists(outside))
        self.assertFalse(os.path.lexists(os.path.join(cache, "link")))

    def test_dir_size_counts_files(self):
        self.fill("a/b.bin", 300_000)
        self.fill("a/sub/c.bin", 300_000)
        size, complete = pchelper.dir_size(os.path.join(self.home, "a"))
        self.assertTrue(complete)
        self.assertGreaterEqual(size, 600_000)


class CloseProgram(unittest.TestCase):
    def test_kill_goes_through_a_confirm_and_never_touches_protected_names(self):
        pchelper.PENDING.clear()
        r = pchelper.slow_report(snap(cpu=95, top_cpu=[("ffmpeg", 90.0)]))
        ask = next(a for a in r["card"]["actions"] if a["what"] == "pc_ask")
        out = []
        emit = lambda ev, d: out.append((ev, d))  # noqa: E731
        with mock.patch.object(pchelper, "kill_by_name", return_value=2) as kill:
            pchelper.card_action("pc_ask", ask["arg"], emit)
            kill.assert_not_called()
            self.assertIn("ffmpeg", out[-1][1]["title"])
            pchelper.card_action("pc_do", ask["arg"], emit)
            kill.assert_called_once_with("ffmpeg")
        self.assertIn("2 ffmpeg processes", out[-1][1])
        with self.assertRaises(PermissionError):
            pchelper.kill_by_name("systemd")

    def test_kill_only_signals_own_processes_by_name(self):
        if pchelper.WIN:
            self.skipTest("Linux only")
        import subprocess
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        exe = os.path.join(tmp, "nbtestsleep")  # a unique name, so no other program on the box is hit
        shutil.copy(shutil.which("sleep"), exe)
        p = subprocess.Popen([exe, "30"])
        self.addCleanup(p.kill)
        self.assertEqual(pchelper.kill_by_name("nbtestsleep"), 1)
        self.assertEqual(p.wait(5), -15)


class Hooks(unittest.TestCase):
    def test_run_and_card_action_dispatch(self):
        with mock.patch.object(pchelper, "slow_report", return_value={"say": "s", "card": {"type": "helper"}}):
            self.assertEqual(pchelper.run({"do": "pc", "what": "slow"})["say"], "s")
            out = []
            quick.card_action("pc_run", "slow", lambda ev, d: out.append((ev, d)))
            self.assertEqual([ev for ev, _ in out], ["card", "say"])
        with self.assertRaises(ValueError):
            pchelper.run({"do": "pc", "what": "nope"})
        self.assertFalse(pchelper.card_action("something_else", None, lambda *a: None))

    def test_profile_whitelist(self):
        with mock.patch.object(pchelper, "run_cmd") as cmd:
            pchelper.card_action("pc_profile", "rm -rf /", lambda *a: None)
            cmd.assert_not_called()

    def test_quick_run_emits_card_and_says(self):
        out = []
        with mock.patch.object(pchelper, "power_report", return_value={"say": "No battery", "card": {"type": "helper"}}):
            said = quick.run({"do": "pc", "what": "power"}, lambda ev, d: out.append(ev))
        self.assertEqual(said, "No battery")
        self.assertEqual(out, ["card", "say"])


if __name__ == "__main__":
    unittest.main()
