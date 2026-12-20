import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from widget_gallery import adapters, gallery, providers, spec
from widget_gallery.host import Host
from widget_gallery.store import Store
from tests.winpaths import assert_mode, posix# noqa: E402

NOW = dt.datetime(2026, 12, 19, 10, 30, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.host = Host(self.store, providers.Ctx(self.store, now=lambda: NOW))

    def add(self, type_, **params):
        r = self.host.add(type_, params)
        self.assertTrue(r["ok"], r)
        return r["uid"]


class Specs(unittest.TestCase):
    def test_ten_valid_specs(self):
        self.assertEqual(len(gallery.GALLERY), 10)
        self.assertEqual(len({s["id"] for s in gallery.GALLERY}), 10)
        for s in gallery.GALLERY:
            self.assertEqual(spec.validate_spec(s), [], s["id"])
            self.assertIn(s["provider"], providers.PROVIDERS)
            for a in s["actions"]:
                self.assertIn(a["id"], providers.ACTIONS[s["provider"]], f"{s['id']}.{a['id']}")

    def test_validate_catches_problems(self):
        bad = {"id": "X", "layout": [{"type": "nope"}], "accent": "red"}
        self.assertGreaterEqual(len(spec.validate_spec(bad)), 5)

    def test_coerce_params(self):
        s = gallery.BY_ID["clock"]
        p = spec.coerce_params(s, {"hours": "99", "seconds": "yes", "junk": 1})
        self.assertEqual((p["hours"], p["seconds"], "junk" in p), ("24", True, False))
        self.assertEqual(spec.coerce_params(gallery.BY_ID["todo"], {"limit": "abc"})["limit"], 6)

    def test_render_model_survives_odd_data(self):
        for s in gallery.GALLERY:
            m = spec.render_model(s, {"items": [1, "x", {"id": 3, "title": None}], "buttons": [None, {"label": "a"}]})
            self.assertEqual(m["error"], "")
        self.assertEqual(spec.render_model(gallery.BY_ID["clock"], {"error": "boom"})["error"], "boom")


class Providers(Base):
    def test_clock(self):
        m = self.host.model(self.add("clock"))
        self.assertEqual(m["rows"][0]["text"], "10:30")
        self.assertEqual(m["rows"][1]["text"], "Saturday, 19 December")
        m = self.host.model(self.add("clock", hours="12", seconds=True))
        self.assertEqual(m["rows"][0]["text"], "10:30:00 AM")
        self.assertIn("Unknown time zone", self.host.model(self.add("clock", timezone="Not/AZone"))["error"])

    def test_agenda_parses_ics_with_repeats(self):
        ics = "\r\n".join([
            "BEGIN:VCALENDAR", "BEGIN:VEVENT", "SUMMARY:Dentist", "DTSTART:20261219T140000", "END:VEVENT",
            "BEGIN:VEVENT", "SUMMARY:Past\\, early", "DTSTART:20261219T080000", "END:VEVENT",
            "BEGIN:VEVENT", "SUMMARY:Holiday", "DTSTART;VALUE=DATE:20261220", "END:VEVENT",
            "BEGIN:VEVENT", "SUMMARY:Stand-up", "DTSTART:20261201T093000", "RRULE:FREQ=DAILY;INTERVAL=2", "END:VEVENT",
            "BEGIN:VEVENT", "SUMMARY:Folded long", " title", "DTSTART:20261225T100000", "END:VEVENT",
            "END:VCALENDAR"])
        path = os.path.join(self.tmp.name, "cal.ics")
        with open(path, "w") as f:
            f.write(ics)
        m = self.host.model(self.add("agenda", ics_path=path, limit=10))
        items = m["rows"][0]["items"]
        titles = [i["title"] for i in items]
        self.assertEqual(titles[0], "Dentist")
        self.assertNotIn("Past, early", titles)  # started hours ago
        self.assertIn("Holiday", titles)
        self.assertIn("Folded longtitle", titles)
        self.assertEqual(titles.count("Stand-up"), 3)  # 21st, 23rd, 25th: the 19th's 09:30 is already over
        self.assertEqual(items[0]["sub"], "Today · 14:00")
        self.assertEqual(items[1]["sub"], "Tomorrow · all day")

    def test_agenda_missing_file_hints(self):
        with mock.patch.object(adapters, "config_dir", return_value=self.tmp.name):
            m = self.host.model(self.add("agenda"))
        self.assertEqual(m["rows"][0]["items"], [])
        self.assertIn("calendar.ics", m["rows"][1]["text"])

    def test_weather_maps_and_errors(self):
        card = {"place": "Pune", "temp": 28, "cond": "Clear", "icon": "clear_day", "feels": 30, "wind": 9, "low": 20, "high": 31}
        with mock.patch.object(adapters, "weather", return_value=card) as w:
            m = self.host.model(self.add("weather", place="Pune"))
        w.assert_called_once_with("Pune")
        self.assertEqual(m["rows"][0]["text"], "28°")
        with mock.patch.object(adapters, "weather", side_effect=RuntimeError("the weather service did not answer")):
            self.assertIn("did not answer", self.host.model(self.add("weather"))["error"])

    def test_sysmon_with_and_without_battery(self):
        info = {"cpu": 12, "ram_used": 8 * 2**30, "ram_total": 16 * 2**30, "disk_used": 100 * 2**30, "disk_total": 400 * 2**30,
                "battery": None}
        with mock.patch.object(adapters, "sysinfo", return_value=info):
            m = self.host.model(self.add("sysmon"))
            self.assertEqual([r["label"] for r in m["rows"]], ["CPU", "RAM", "Disk"])
            self.assertEqual(m["rows"][1]["pct"], 50)
            self.assertEqual(m["rows"][2]["text"], "300.0 GB free")
        with mock.patch.object(adapters, "sysinfo", return_value={**info, "battery": 77}):
            self.assertEqual(self.host.model(self.add("sysmon"))["rows"][3]["text"], "77%")
        with mock.patch.object(adapters, "sysinfo", side_effect=adapters.Unsupported("needs psutil")):
            self.assertEqual(self.host.model(self.add("sysmon"))["error"], "needs psutil")

    def test_nowplaying_states_and_controls(self):
        uid = self.add("nowplaying")
        with mock.patch.object(adapters, "media_now", return_value={"title": "Song", "artist": "Band", "playing": True}):
            m = self.host.model(uid)
        self.assertEqual(m["rows"][0]["text"], "Song")
        self.assertEqual([b["label"] for b in m["rows"][3]["items"]], ["Previous", "Pause", "Next"])
        with mock.patch.object(adapters, "media_now", side_effect=RuntimeError("nothing is playing")):
            self.assertEqual(self.host.model(uid)["rows"][0]["text"], "Nothing playing")
        with mock.patch.object(adapters, "media_control") as c:
            self.assertTrue(self.host.act(uid, "toggle")["ok"])
        c.assert_called_once_with("toggle")

    def test_todo_flow_and_confirmation(self):
        uid = self.add("todo", list="Home")
        self.assertFalse(self.host.act(uid, "add", {"text": "   "})["ok"])
        self.host.act(uid, "add", {"text": "buy  milk"})
        self.host.act(uid, "add", {"text": "call mum"})
        items = self.host.model(uid)["rows"][1]["items"]
        self.assertEqual([i["title"] for i in items], ["buy milk", "call mum"])
        self.host.act(uid, "toggle", {"id": items[0]["id"]})
        m = self.host.model(uid)
        self.assertEqual(m["rows"][0]["text"], "1 to do")
        self.assertTrue(m["rows"][1]["items"][1]["checked"])  # ticked tasks sink to the bottom
        r = self.host.act(uid, "remove", {"id": items[1]["id"]})
        self.assertTrue(r["needs_confirm"])
        self.assertEqual(len(self.host.model(uid)["rows"][1]["items"]), 2)  # nothing deleted yet
        self.assertTrue(self.host.act(uid, "remove", {"id": items[1]["id"]}, confirmed=True)["ok"])
        self.assertTrue(self.host.act(uid, "clear_done")["needs_confirm"])
        self.assertEqual(self.host.act(uid, "clear_done", confirmed=True)["removed"], 1)
        self.assertEqual(self.host.model(uid)["rows"][0]["text"], "All done")

    def test_countdown(self):
        r = lambda **p: [x["text"] for x in self.host.model(self.add("countdown", **p))["rows"]]
        self.assertEqual(r(), ["12 days", "New Year", "until 1 January 2027"])
        self.assertEqual(r(date="2026-12-19", label="Now")[0], "Today")
        self.assertEqual(r(date="2026-12-19 12:45")[0], "2 h 15 min")
        self.assertEqual(r(date="2026-12-18")[0], "1 day ago")
        self.assertIn("Date should", self.host.model(self.add("countdown", date="soon"))["error"])

    def test_daily_is_stable_per_day(self):
        uid = self.add("daily")
        a = self.host.model(uid)["rows"]
        self.assertEqual(a, self.host.model(uid)["rows"])
        self.host.ctx.now = lambda: NOW + dt.timedelta(days=1)
        self.assertNotEqual(a[1], self.host.model(uid)["rows"][1])
        w = self.host.model(self.add("daily", kind="word"))["rows"]
        self.assertEqual(w[0]["text"], "Word of the day")

    def test_quicklaunch_only_runs_configured_buttons(self):
        uid = self.add("launch", buttons="Docs | https://example.org\nNotes|notes\nJust")
        m = self.host.model(uid)
        self.assertEqual([b["label"] for b in m["rows"][0]["items"]], ["Docs", "Notes", "Just"])
        with mock.patch.object(adapters, "launch") as run:
            self.assertTrue(self.host.act(uid, "launch", {"id": "0"})["ok"])
            run.assert_called_once_with("https://example.org")
            self.assertFalse(self.host.act(uid, "launch", {"id": "7"})["ok"])
            self.assertFalse(self.host.act(uid, "launch", {"id": "x", "target": "rm -rf /"})["ok"])
            self.assertEqual(run.call_count, 1)
        with mock.patch.object(adapters, "OS", "windows"):
            self.assertIn("edge", providers.launch_targets({})[0][1])
        if os.name != "nt":   # the default-browser name comes from the OS
            self.assertEqual(providers.launch_targets({})[0][1], "browser")

    def test_netspeed_uses_deltas(self):
        uid = self.add("netspeed")
        clock = {"t": NOW}
        self.host.ctx.now = lambda: clock["t"]
        with mock.patch.object(adapters, "net_counters", side_effect=[(0, 0), (2 * 2**20, 512 * 1024), (0, 0)]):
            self.assertEqual(self.host.model(uid)["rows"][2]["text"], "Measuring…")
            clock["t"] += dt.timedelta(seconds=2)
            m = self.host.model(uid)
            self.assertEqual((m["rows"][0]["text"], m["rows"][1]["text"]), ("1.0 MB/s", "256.0 KB/s"))
            clock["t"] += dt.timedelta(seconds=2)
            self.assertEqual(self.host.model(uid)["rows"][0]["text"], "–")  # counters went backwards: no negative speed

    def test_broken_provider_becomes_error_line(self):
        uid = self.add("clock")
        with mock.patch.dict(providers.PROVIDERS, {"clock": mock.Mock(side_effect=KeyError("x"))}):
            self.assertIn("Clock failed", self.host.model(uid)["error"])


class HostAndStore(Base):
    def test_catalog_availability_per_os(self):
        for os_name, nowplaying in (("linux", True), ("windows", True), ("darwin", False)):
            with mock.patch.object(adapters, "OS", os_name):
                cat = {c["id"]: c for c in self.host.catalog()}
                self.assertEqual(cat["nowplaying"]["available"], nowplaying)
                self.assertTrue(cat["clock"]["available"])
                if not nowplaying:
                    self.assertFalse(self.host.add("nowplaying")["ok"])

    def test_remove_needs_confirmation(self):
        uid = self.add("clock")
        self.assertTrue(self.host.remove(uid)["needs_confirm"])
        self.assertEqual(len(self.store.instances()), 1)
        self.assertTrue(self.host.remove(uid, confirmed=True)["ok"])
        self.assertEqual(self.store.instances(), [])
        self.assertFalse(self.host.remove(uid, confirmed=True)["ok"])

    def test_set_params_and_unknown_widget(self):
        uid = self.add("countdown")
        self.host.set_params(uid, {"label": "Trip", "date": "2027-01-10"})
        self.assertEqual(self.store.instances()[0]["params"]["label"], "Trip")
        self.assertFalse(self.host.add("nope")["ok"])
        self.assertIsNone(self.host.model("ghost"))

    def test_files_are_private_and_survive_damage(self):
        self.add("clock")
        if os.name != "nt":
            assert_mode(self, self.store.layout_path, 0o600)
        self.store.set_data("k", [1])
        if os.name != "nt":
            assert_mode(self, self.store.data_path, 0o600)
        with open(self.store.layout_path, "w") as f:
            f.write("{not json")
        self.assertEqual(self.store.instances(), [])
        self.assertTrue(os.path.exists(self.store.layout_path + ".bad"))
        self.assertEqual(json.loads(open(self.store.data_path).read())["k"], [1])

    def test_config_dir_per_os(self):
        with mock.patch.object(adapters, "OS", "windows"), mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\n\AppData\Roaming"}):
            self.assertTrue(adapters.config_dir().endswith("nimbus"))
            self.assertIn("AppData", adapters.config_dir())
        with mock.patch.object(adapters, "OS", "linux"), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x/cfg"}):
            self.assertEqual(posix(adapters.config_dir()), "/x/cfg/nimbus")

    def test_windows_media_control_path(self):
        import types
        fake_q = types.SimpleNamespace(_win_active=lambda ps: {"sid": "S1"}, _win_players=lambda: [1])
        fake_w = types.SimpleNamespace(media_command=mock.Mock())
        with mock.patch.object(adapters, "OS", "windows"), mock.patch.dict("sys.modules", {"quick": fake_q, "winsys": fake_w}):
            adapters.media_control("next")
        fake_w.media_command.assert_called_once_with("S1", "next")
        with self.assertRaises(ValueError):
            adapters.media_control("format")

    def test_net_counters_proc_fallback_skips_loopback(self):
        proc = ("hdr\nhdr\n  lo: 100 0 0 0 0 0 0 0 100 0 0 0 0 0 0 0\n eth0: 5000 0 0 0 0 0 0 0 700 0 0 0 0 0 0 0\n")
        with mock.patch.object(adapters, "_psutil", return_value=None), mock.patch.object(adapters, "OS", "linux"), \
                mock.patch("builtins.open", mock.mock_open(read_data=proc)):
            self.assertEqual(adapters.net_counters(), (5000, 700))
        with mock.patch.object(adapters, "_psutil", return_value=None), mock.patch.object(adapters, "OS", "darwin"):
            with self.assertRaises(adapters.Unsupported):
                adapters.net_counters()


class Bridge(Base):
    def test_commands_round_trip_with_confirmation(self):
        from widget_gallery import bridge
        ev = dict(bridge.handle(self.host, "gallery_add", {"type": "todo"}))
        self.assertEqual(len(ev["gallery"]["models"]), 1)
        uid = ev["gallery"]["models"][0]["uid"]
        bridge.handle(self.host, "gallery_act", {"uid": uid, "action": "add", "args": {"text": "x"}})
        task = self.host.model(uid)["rows"][1]["items"][0]["id"]
        out = bridge.handle(self.host, "gallery_act", {"uid": uid, "action": "remove", "args": {"id": task}})
        self.assertEqual([e for e, _ in out], ["gallery_confirm"])  # asks first, deletes nothing
        self.assertEqual(out[0][1]["cmd"], "gallery_act")
        self.assertEqual(len(self.host.model(uid)["rows"][1]["items"]), 1)
        bridge.handle(self.host, "gallery_act", {"uid": uid, "action": "remove", "args": {"id": task}, "confirmed": True})
        self.assertEqual(self.host.model(uid)["rows"][1]["items"], [])
        self.assertEqual(bridge.handle(self.host, "gallery_remove", {"uid": uid})[0][0], "gallery_confirm")
        out = dict(bridge.handle(self.host, "gallery_remove", {"uid": uid, "confirmed": True}))
        self.assertEqual(out["gallery"]["models"], [])
        bad = dict(bridge.handle(self.host, "gallery_add", {"type": "zzz"}))
        self.assertIn("No widget called", bad["gallery_msg"]["text"])


if __name__ == "__main__":
    unittest.main()


class Hardening(Base):
    def test_launch_refuses_shell_breakout_and_odd_schemes(self):
        for os_name in ("linux", "windows"):
            with mock.patch.object(adapters, "OS", os_name), mock.patch.dict("sys.modules", {"desktop": mock.Mock()}):
                for bad in ("x'; rm -rf ~; '", 'a" & calc & "', "a`id`", "a\nb"):
                    with self.assertRaises(ValueError, msg=bad):
                        adapters.launch(bad)
                with self.assertRaises(ValueError):
                    adapters.launch("ms-msdt://id")
        with mock.patch.object(adapters, "OS", "windows"):
            with self.assertRaises(ValueError):
                adapters.launch("a & b")

    def test_launch_web_link_goes_to_browser(self):
        with mock.patch.object(adapters.webbrowser, "open") as op:
            adapters.launch("https://example.com/?a=1&b='2'")
        op.assert_called_once()

    def test_countdown_accepts_timezone_aware_date(self):
        uid = self.add("countdown", date="2027-03-14T18:30:00Z")
        self.assertEqual(self.host.model(uid)["error"], "")

    def test_slow_widgets_honour_refresh_and_actions_invalidate(self):
        calls = []
        orig = providers.PROVIDERS["countdown"]
        with mock.patch.dict(providers.PROVIDERS, {"countdown": lambda c, p: calls.append(1) or orig(c, p)}):
            uid = self.add("countdown")
            self.host.model(uid)
            self.host.model(uid)
            self.assertEqual(len(calls), 1)
            self.host.set_params(uid, {"label": "Trip"})
            self.host.model(uid)
            self.assertEqual(len(calls), 2)

    def test_fast_widgets_are_not_cached(self):
        uid = self.add("clock")
        a = self.host.model(uid)
        self.assertIsNot(a, self.host.model(uid))

    def test_poll_is_dropped_while_a_request_runs(self):
        from widget_gallery import bridge
        with bridge._BUSY:
            self.assertEqual(bridge.run(self.host, "gallery", {}), [])
        self.assertEqual(bridge.run(self.host, "gallery", {})[0][0], "gallery")
