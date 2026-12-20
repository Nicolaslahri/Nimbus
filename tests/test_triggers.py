import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import stat
import tempfile
import unittest

import triggers
from tests.winpaths import assert_mode  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "triggers.toml")
        self.ran = []
        self.now = [1000.0]

    def tearDown(self):
        self.dir.cleanup()

    def engine(self, cfg):
        triggers.save(cfg, self.path)
        return triggers.Engine(self.ran.append, self.path, clock=lambda: self.now[0])


WATCHED = os.path.join(tempfile.gettempdir(), "watched")   # a real absolute path on this OS ("/tmp/..." is not one on Windows)


def trig(name, etype, action="do it", **kw):
    return {"name": name, "type": etype, "action": action, **kw}


class EngineFires(Base):
    def test_five_types_fire_and_run_action(self):
        e = self.engine({"trigger": [
            trig("mon", "display_connected", "move chrome to {display}"),
            trig("wifi", "wifi_joined", "say home wifi {ssid}", match="Home"),
            trig("usb", "usb_plugged", "open {device}"),
            trig("bat", "battery_below", "say low {level}", level=20),
            trig("app", "app_opened", "say steam", match="steam"),
            trig("dl", "download_finished", "open {path}"),
            trig("exit", "process_exit", "say done", match="make"),
            trig("file", "file_saved", "say saved", path=WATCHED),
        ]})
        self.assertEqual(e.dispatch("display_connected", display="HDMI-A-1"), ["mon"])
        self.assertEqual(e.dispatch("wifi_joined", ssid="HomeNet"), ["wifi"])
        self.assertEqual(e.dispatch("usb_plugged", device="Sandisk"), ["usb"])
        self.assertEqual(e.dispatch("battery_below", pct=15, charging=False, name="Battery"), ["bat"])
        self.assertEqual(e.dispatch("app_opened", name="steam"), ["app"])
        self.assertEqual(e.dispatch("download_finished", path="/d/a.zip"), ["dl"])
        self.assertEqual(e.dispatch("process_exit", name="make"), ["exit"])
        self.assertEqual(e.dispatch("file_saved", path=os.path.join(WATCHED, "x.txt")), ["file"])
        self.assertEqual(self.ran, ["move chrome to HDMI-A-1", "say home wifi HomeNet", "open Sandisk", "say low 20",
                                    "say steam", "open /d/a.zip", "say done", "say saved"])

    def test_filter_and_wrong_folder_do_not_fire(self):
        e = self.engine({"trigger": [trig("w", "wifi_joined", match="Home"),
                                     trig("f", "file_saved", path="/tmp/watched"),
                                     trig("g", "app_opened", match="stea*")]})
        self.assertEqual(e.dispatch("wifi_joined", ssid="Cafe"), [])
        self.assertEqual(e.dispatch("file_saved", path="/tmp/watched2/x"), [])
        self.assertEqual(e.dispatch("app_opened", name="Steam"), ["g"])
        self.assertEqual(e.dispatch("display_connected", display="x"), [])

    def test_cooldown(self):
        e = self.engine({"trigger": [trig("u", "usb_plugged", cooldown=60)]})
        self.assertEqual(e.dispatch("usb_plugged", device="a"), ["u"])
        self.now[0] += 30
        self.assertEqual(e.dispatch("usb_plugged", device="a"), [])
        self.now[0] += 31
        self.assertEqual(e.dispatch("usb_plugged", device="a"), ["u"])

    def test_disabled_does_not_fire(self):
        e = self.engine({"trigger": [trig("u", "usb_plugged", enabled=False)]})
        self.assertEqual(e.dispatch("usb_plugged", device="a"), [])
        self.assertEqual(e.needed(), set())

    def test_battery_fires_only_on_the_way_down(self):
        e = self.engine({"trigger": [trig("b", "battery_below", level=20, cooldown=0)]})
        self.assertEqual(e.dispatch("battery_below", pct=50, charging=False), [])
        self.assertEqual(e.dispatch("battery_below", pct=19, charging=False), ["b"])
        self.assertEqual(e.dispatch("battery_below", pct=18, charging=False), [])
        self.assertEqual(e.dispatch("battery_below", pct=10, charging=True), [])   # charging resets
        self.assertEqual(e.dispatch("battery_below", pct=9, charging=False), ["b"])

    def test_routine_runs_every_step_and_bad_action_does_not_stop_it(self):
        def runner(text):
            self.ran.append(text)
            if text == "boom":
                raise RuntimeError("x")
        triggers.save({"trigger": [trig("r", "usb_plugged", "routine:work")],
                       "routines": {"work": {"steps": ["boom", "open slack"]}}}, self.path)
        e = triggers.Engine(runner, self.path, clock=lambda: 0.0)
        self.assertEqual(e.dispatch("usb_plugged", device="d"), ["r"])
        self.assertEqual(self.ran, ["boom", "open slack"])

    def test_edits_to_the_file_are_picked_up(self):
        e = self.engine({"trigger": []})
        self.assertEqual(e.dispatch("usb_plugged", device="a"), [])
        os.utime(self.path, (1, 1))
        cfg = {"trigger": [trig("u", "usb_plugged")]}
        triggers.save(cfg, self.path)
        os.utime(self.path, (5, 5))
        self.assertEqual(e.dispatch("usb_plugged", device="a"), ["u"])

    def test_file_is_private(self):
        triggers.save({"trigger": [trig("u", "usb_plugged")]}, self.path)
        if not triggers.WIN:
            assert_mode(self, self.path, 0o600)


class Sources(unittest.TestCase):
    def test_hyprland_lines(self):
        p = triggers.parse_hypr_line
        self.assertEqual(p("monitoradded>>HDMI-A-1"), ("display_connected", {"display": "HDMI-A-1", "name": "HDMI-A-1"}))
        self.assertEqual(p("monitoraddedv2>>1,DP-2,Dell U2720")[1]["display"], "DP-2")
        self.assertEqual(p("monitorremoved>>DP-2")[0], "display_disconnected")
        ev = p("openwindow>>80a1,3,firefox,Mozilla Firefox")
        self.assertEqual((ev[0], ev[1]["class"], ev[1]["window"], ev[1]["workspace"]), ("window_opened", "firefox", "Mozilla Firefox", "3"))
        self.assertEqual(p("workspace>>2")[1]["workspace"], "2")
        self.assertIsNone(p("activewindow>>x"))
        self.assertIsNone(p("garbage"))

    def test_hypr_feed_dispatches(self):
        got = []
        src = triggers.HyprSource(lambda t, **d: got.append((t, d)), sock_path="/nonexistent")
        src.feed("monitoradded>>HDMI-A-1")
        self.assertEqual(got[0][0], "display_connected")

    def test_display_wifi_usb_pollers_baseline_then_diff(self):
        seq = [{"eDP-1"}, {"eDP-1", "HDMI-A-1"}, {"eDP-1"}]
        d = triggers.DisplayPoller(read=lambda: seq.pop(0))
        self.assertEqual(d.poll(), [])
        self.assertEqual(d.poll(), [("display_connected", {"display": "HDMI-A-1", "name": "HDMI-A-1"})])
        self.assertEqual(d.poll()[0][0], "display_disconnected")
        ss = iter(["Old", "Old", "", "Home"])
        w = triggers.WifiPoller(read=lambda: next(ss))
        self.assertEqual([w.poll() for _ in range(4)], [[], [], [], [("wifi_joined", {"ssid": "Home", "name": "Home"})]])
        us = iter([{"kb"}, {"kb", "disk"}])
        u = triggers.UsbPoller(read=lambda: next(us))
        self.assertEqual(u.poll(), [])
        self.assertEqual(u.poll(), [("usb_plugged", {"device": "disk", "name": "disk"})])

    def test_process_poller(self):
        seq = iter([["a", "b"], ["a", "b", "steam"], ["a", "steam"]])
        p = triggers.ProcessPoller(read=lambda: next(seq))
        self.assertEqual(p.poll(), [])
        self.assertEqual(p.poll(), [("app_opened", {"name": "steam"})])
        self.assertEqual(p.poll(), [("process_exit", {"name": "b"})])

    def test_folder_poller_and_download_poller_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            fp = triggers.FolderPoller(d)
            dp = triggers.DownloadPoller(d)
            self.assertEqual(fp.poll(), [])
            self.assertEqual(dp.poll(), [])
            f = os.path.join(d, "a.txt")
            open(f, "w").write("hi")
            self.assertEqual([e[1]["path"] for e in fp.poll()], [f])
            self.assertEqual(dp.poll(), [])                      # size seen once
            self.assertEqual(dp.poll()[0][0], "download_finished")  # unchanged: finished
            self.assertEqual(dp.poll(), [])                      # only once
            part = os.path.join(d, "b.zip.crdownload")
            open(part, "w").write("xx")
            self.assertEqual(dp.poll(), [])
            self.assertEqual(dp.poll(), [])                      # temp names never count
            self.assertEqual(fp.poll(), [])                      # temp name is no save either

    def test_battery_poller_skips_wireless_devices(self):
        b = triggers.BatteryPoller(read=lambda: [{"name": "Battery", "pct": 10, "charging": False, "device": False},
                                                 {"name": "Mouse", "pct": 5, "charging": False, "device": True}])
        self.assertEqual(len(b.poll()), 1)


class Supervisor(Base):
    def test_tick_polls_only_needed_sources_and_runs_action(self):
        usb = iter([{"kb"}, {"kb", "disk"}])
        called = {"wifi": 0}

        class W:
            interval = 0
            def poll(self_):
                called["wifi"] += 1
                return []
        triggers.save({"trigger": [trig("u", "usb_plugged", "open {device}")]}, self.path)
        s = triggers.Triggers(self.ran.append, path=self.path, clock=lambda: self.now[0],
                              pollers={"usb": triggers.UsbPoller(read=lambda: next(usb)), "wifi": W()})
        s.tick()
        self.now[0] += 10
        s.tick()
        self.assertEqual(self.ran, ["open disk"])
        self.assertEqual(called["wifi"], 0)

    def test_folder_trigger_through_tick(self):
        with tempfile.TemporaryDirectory() as d:
            triggers.save({"trigger": [trig("f", "file_saved", "say saved {name}", path=d)]}, self.path)
            s = triggers.Triggers(self.ran.append, path=self.path, clock=lambda: self.now[0])
            s.tick()
            open(os.path.join(d, "n.txt"), "w").write("1")
            self.now[0] += 10
            s.tick()
            self.assertEqual(self.ran, ["say saved n.txt"])


class Voice(Base):
    def test_create_from_sentences(self):
        p = triggers.parse_voice
        self.assertEqual(p("when I plug in the monitor, move Chrome to it"),
                         {"type": "display_connected", "action": "move Chrome to {display}"})
        self.assertEqual(p("Nimbus, whenever I unplug the monitor, pause the music")["type"], "display_disconnected")
        self.assertEqual(p("when I connect to the wifi Home, turn off do not disturb"),
                         {"type": "wifi_joined", "action": "turn off do not disturb", "match": "Home"})
        self.assertEqual(p("when my battery drops below 15%, turn on night light"),
                         {"type": "battery_below", "action": "turn on night light", "level": 15})
        self.assertEqual(p("when a download finishes, open it")["action"], "open {path}")
        self.assertEqual(p("when I open steam, set volume to 30")["match"], "steam")
        self.assertEqual(p("when make finishes, say build done"),
                         {"type": "process_exit", "action": "say build done", "match": "make"})
        self.assertEqual(p("when a usb drive is plugged in, open files")["type"], "usb_plugged")
        self.assertIsNone(p("when is the next holiday"))
        self.assertIsNone(p("when my battery drops below 500, x"))

    def test_quick_routes_trigger_sentences(self):
        import quick
        qm = quick.match("when I plug in the monitor, move Chrome to it")
        self.assertEqual(qm[1]["do"], "trigger")
        self.assertEqual(qm[1]["op"], "create")
        self.assertEqual(quick.match("list my triggers")[1]["op"], "list")
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")
        self.assertIsNone(quick.match("when is the meeting"))

    def test_create_list_disable_by_voice(self):
        a = triggers.voice_rule("when I plug in the monitor, move Chrome to it")
        r = triggers.voice_run(a, self.path)
        self.assertIn("Trigger saved", r["say"])
        cfg = triggers.load(self.path)
        self.assertEqual(cfg["trigger"][0]["type"], "display_connected")
        self.assertEqual(cfg["trigger"][0]["action"], "move Chrome to {display}")
        triggers.voice_run(triggers.voice_rule("when I plug in the monitor, open files"), self.path)
        self.assertEqual([t["name"] for t in triggers.load(self.path)["trigger"]],
                         ["display-connected", "display-connected-2"])
        self.assertIn("2 triggers", triggers.voice_run({"op": "list"}, self.path)["card"]["text"])
        d = triggers.voice_rule("disable the display connected 2 trigger")
        self.assertEqual(d["op"], "disable")
        self.assertIn("off", triggers.voice_run(d, self.path)["say"])
        self.assertFalse(triggers.load(self.path)["trigger"][1]["enabled"])
        e = triggers.Engine(self.ran.append, self.path, clock=lambda: 0.0)
        e.dispatch("display_connected", display="DP-1")
        self.assertEqual(self.ran, ["move Chrome to DP-1"])
        self.assertIn("no trigger", triggers.set_enabled("nope", False, self.path))


if __name__ == "__main__":
    unittest.main()
