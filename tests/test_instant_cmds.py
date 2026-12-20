"""speed-live [fastpath]: volume set/read, missing app, clear drawings, weather disk cache. Offline, no real audio."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import statistics
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test.log"))

import instant_cmds  # noqa: E402
import nimbusd  # noqa: E402
import quick  # noqa: E402

CORPUS = os.path.join(os.path.dirname(__file__), "fixtures", "instant_live_corpus.txt")


def corpus():
    for ln in open(CORPUS, encoding="utf-8").read().splitlines():
        if ln.strip() and not ln.startswith("#"):
            phrase, exp = [x.strip() for x in ln.rsplit("|", 1)]
            yield phrase, exp


def fp(text, overlay=False):
    return nimbusd.fast_path(text, mock.Mock(up=False), overlay=overlay)


class Corpus(unittest.TestCase):
    def test_corpus(self):
        with mock.patch.object(instant_cmds, "read_volume", return_value=(55, False)) as rv:
            for phrase, exp in corpus():
                with self.subTest(phrase=phrase):
                    rv.reset_mock()
                    r = fp(phrase, overlay=(exp == "clear"))
                    if exp.startswith("set:"):
                        self.assertEqual(r, (f"Volume {exp[4:]}%", [{"do": "volume", "set": int(exp[4:])}]))
                        rv.assert_not_called()
                    elif exp == "get":
                        self.assertEqual(r, ("Volume is 55%", []))
                    elif exp == "get-mute":
                        self.assertEqual(r, ("Not muted, volume is 55%", []))
                    elif exp == "clear":
                        self.assertEqual(r, ("Cleared", [{"do": "clear_drawing"}]))
                    else:
                        # none: not one of ours (it may be someone else's rule, never a volume/clear action of ours)
                        self.assertFalse(r and (r[1] == [] and r[0].startswith(("Volume is", "Nothing drawn"))
                                               or any(a.get("do") in ("volume", "clear_drawing") and "change" not in a
                                                      for a in r[1])), r)

    def test_clear_without_overlay_says_nothing_drawn(self):
        self.assertEqual(fp("clear drawings"), ("Nothing drawn", []))

    def test_muted_read(self):
        with mock.patch.object(instant_cmds, "read_volume", return_value=(30, True)):
            self.assertEqual(fp("is it muted"), ("Muted", []))
            self.assertEqual(fp("what's my volume"), ("Volume is 30%, muted", []))

    def test_unreadable_volume_falls_to_model(self):
        with mock.patch.object(instant_cmds, "read_volume", return_value=None):
            self.assertIsNone(fp("what's my volume"))

    def test_device_state_guard(self):
        for t in ("what's my volume", "how loud is it", "what's my battery level", "what is the current brightness",
                  "is the wifi on", "awaaz kitni hai"):
            self.assertFalse(nimbusd.text_only_question(t, False), t)
        self.assertTrue(nimbusd.text_only_question("what is the capital of France", False))
        self.assertTrue(nimbusd.text_only_question("what is the volume of a sphere", False))


class Parsers(unittest.TestCase):
    def test_wpctl(self):
        self.assertEqual(instant_cmds.parse_wpctl("Volume: 0.55"), (55, False))
        self.assertEqual(instant_cmds.parse_wpctl("Volume: 0.30 [MUTED]"), (30, True))
        self.assertIsNone(instant_cmds.parse_wpctl("nope"))

    def test_pactl(self):
        out = "Volume: front-left: 36044 /  55% / -15.13 dB,   front-right: 36044 /  55% / -15.13 dB"
        self.assertEqual(instant_cmds.parse_pactl(out, "Mute: no"), (55, False))
        self.assertEqual(instant_cmds.parse_pactl(out, "Mute: yes"), (55, True))

    def test_read_prefers_wpctl_then_pactl(self):
        with mock.patch.object(instant_cmds, "WIN", False), \
                mock.patch.object(instant_cmds.shutil, "which", side_effect=lambda t: "/x/" + t), \
                mock.patch.object(instant_cmds, "_out", side_effect=lambda *c, **k: "Volume: 0.40" if c[0] == "wpctl" else "") as o:
            self.assertEqual(instant_cmds.read_volume(), (40, False))
            self.assertEqual(o.call_count, 1)  # one command, not two
        with mock.patch.object(instant_cmds, "WIN", False), \
                mock.patch.object(instant_cmds.shutil, "which", side_effect=lambda t: "/x/" + t if t == "pactl" else None), \
                mock.patch.object(instant_cmds, "_out", side_effect=lambda *c, **k: "Mute: no" if "mute" in c[1] else "/ 61% /"):
            self.assertEqual(instant_cmds.read_volume(), (61, False))

    def test_numbers(self):
        for s, n in (("30", 30), ("thirty", 30), ("forty-five", 45), ("max", 100), ("half", 50), ("a hundred", 100), ("151", None)):
            self.assertEqual(instant_cmds.to_pct(s), n, s)


class VolumeAction(unittest.TestCase):
    def act(self, a):
        t = mock.Mock()
        t.dry = False
        t.said = ""
        with mock.patch.object(nimbusd, "emit") as em, \
                mock.patch.object(instant_cmds, "read_volume", return_value=(55, False)):
            r = nimbusd.Task.act(t, a, [])
        return r, em, t

    def test_get_says_it_and_runs_nothing(self):
        with mock.patch.object(nimbusd, "run") as run:
            r, em, t = self.act({"do": "volume", "get": True})
        self.assertEqual(r, "Volume is 55%")
        em.assert_called_with("say", "Volume is 55%")
        run.assert_not_called()

    def test_label(self):
        t = mock.Mock()
        self.assertEqual(nimbusd.Task.label(t, {"do": "volume", "get": True}), "Volume level")
        self.assertEqual(nimbusd.Task.label(t, {"do": "volume", "set": 30}), "Volume 30%")


class MissingApp(unittest.TestCase):
    def go(self, text, extra=(), which=None, desktop_hit=False):
        err = None if desktop_hit else ValueError("no app")
        with mock.patch.object(nimbusd, "open_command", side_effect=err or (lambda t: "x")), \
                mock.patch.object(instant_cmds, "_installed_extra", set(extra)), \
                mock.patch.object(instant_cmds.shutil, "which", return_value=which):
            return fp(text)

    def test_missing_app_answers_locally(self):
        r = self.go("open firefox")
        self.assertEqual(r, ("Firefox is not installed. Say 'install firefox' to get it.", []))

    def test_installed_via_flatpak_or_path_is_left_alone(self):
        self.assertIsNone(self.go("open firefox", extra=("org.mozilla.firefox", "firefox")))
        self.assertIsNone(self.go("open firefox", which="/usr/bin/firefox"))

    def test_not_claimed_for_things_that_are_not_programs(self):
        for t in ("open this", "open the second result", "open that file", "open report.pdf", "open my resume pdf file"):
            r = self.go(t)
            self.assertFalse(r and "not installed" in r[0], t)

    def test_found_app_still_opens(self):
        r = self.go("open firefox", desktop_hit=True)
        self.assertEqual(r[1], [{"do": "open", "target": "firefox"}])


class Weather(unittest.TestCase):
    FC = {"current": {"time": "2026-12-20T10:00", "temperature_2m": 21.2, "apparent_temperature": 20, "weather_code": 1,
                      "wind_speed_10m": 5, "is_day": 1},
          "hourly": {"time": [f"2026-12-20T{h:02d}:00" for h in range(8, 16)], "temperature_2m": [20] * 8,
                     "weather_code": [1] * 8, "is_day": [1] * 8},
          "daily": {"weather_code": [1, 2, 3], "temperature_2m_max": [25, 26, 27], "temperature_2m_min": [15, 16, 17]}}
    PLACE = {"name": "Testville", "lat": 1.0, "lon": 2.0}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.file = os.path.join(self.tmp, "weather.json")
        for p in (mock.patch.object(quick, "_WX_FILE", self.file), mock.patch.object(quick, "place_of", return_value=self.PLACE),
                  mock.patch.dict(quick._wx_cache, {}, clear=True), mock.patch.object(quick, "_wx_loaded", False),
                  mock.patch.object(quick, "_wx_busy", set())):
            p.start()
            self.addCleanup(p.stop)

    def seed(self, age):
        url = quick._wx_url(self.PLACE)
        with open(self.file, "w") as f:
            json.dump({url: [time.time() - age, self.FC]}, f)
        return url

    def test_cold_fetch_saves_to_disk(self):
        with mock.patch.object(quick, "get_json", return_value=self.FC) as g:
            r = quick.weather()
        self.assertEqual(g.call_count, 1)
        self.assertIn("Testville", r["say"])
        with open(self.file) as f:
            self.assertIn(quick._wx_url(self.PLACE), json.load(f))

    def test_stale_cache_from_disk_answers_at_once_and_refreshes_in_background(self):
        self.seed(2 * 3600)
        gate, called = threading.Event(), threading.Event()

        def slow(url, timeout=6):
            called.set()
            gate.wait(5)  # the network "hangs"
            return self.FC
        with mock.patch.object(quick, "get_json", side_effect=slow):
            t0 = time.perf_counter()
            r = quick.weather()
            ms = (time.perf_counter() - t0) * 1000
            self.assertLess(ms, 100)
            self.assertEqual(r["card"]["age_min"], 120)
            self.assertTrue(called.wait(2))  # refresh was started
            gate.set()

    def test_fresh_cache_makes_no_request(self):
        self.seed(60)
        with mock.patch.object(quick, "get_json", side_effect=AssertionError("network")):
            self.assertEqual(quick.weather()["card"]["age_min"], 0)

    def test_old_cache_is_used_when_the_network_is_down(self):
        self.seed(10 * 3600)
        with mock.patch.object(quick, "get_json", side_effect=OSError("down")):
            self.assertIn("Testville", quick.weather()["say"])

    def test_no_cache_and_network_down_raises(self):
        with mock.patch.object(quick, "get_json", side_effect=OSError("down")):
            with self.assertRaises(RuntimeError):
                quick.weather()

    def test_prefetch_fetches_once_at_boot(self):
        done = threading.Event()
        with mock.patch.object(quick, "_wx_thread", None), \
                mock.patch.object(quick, "_wx_fetch", side_effect=lambda u, timeout=30: done.set()) as f:
            th = quick.prefetch_weather(first_delay=0, every=3600, force=True)
            self.assertTrue(done.wait(2))
            self.assertIs(quick.prefetch_weather(force=True), th)  # once
            self.assertEqual(f.call_count, 1)

    def test_prefetch_is_off_under_tests(self):
        with mock.patch.object(quick, "_wx_thread", None):
            self.assertIsNone(quick.prefetch_weather())


class Timing(unittest.TestCase):
    def test_instant_phrases_under_50ms(self):
        phrases = [p for p, e in corpus() if e != "none"]
        with mock.patch.object(instant_cmds, "read_volume", return_value=(55, False)):
            for p in phrases:
                fp(p, True)  # warm
            ms = []
            for p in phrases:
                ts = []
                for _ in range(10):
                    t0 = time.perf_counter()
                    fp(p, True)
                    ts.append((time.perf_counter() - t0) * 1000)
                ms.append((statistics.median(ts), p))
        worst = max(ms)
        print(f"\ninstant_cmds fast_path: median-of-10 worst {worst[0]:.2f} ms ({worst[1]!r}); mean {statistics.mean(m for m, _ in ms):.2f} ms")
        self.assertLess(worst[0], 50)


class HinglishMuteTimeTest(unittest.TestCase):
    def test_mute_and_time(self):
        import quick
        for p in ("mute karo", "unmute kar do", "awaaz band karo"):
            self.assertEqual(instant_cmds.match(p)[1], [{"do": "volume", "mute": "toggle"}], p)
        for p in ("kitne baje hain", "time kya hai", "abhi kitne baje hain"):
            self.assertTrue(any(rx.match(p) for rx, _ in quick.RULES), p)


if __name__ == "__main__":
    unittest.main()
