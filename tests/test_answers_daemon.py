"""The daemon half of the Answers and Panels bloom states (r31-design-1): a pausable and snoozable timer, the cards that now carry
what the design shows (rain end, rate and symbol, the time somewhere else, file sizes, a remembered fact), and the ring cards."""
import datetime as dt
import os
import tempfile
import time
import unittest
from unittest import mock

import quick


def timers() -> quick.Timers:
    t = quick.Timers()
    t.path = os.path.join(tempfile.mkdtemp(), "timers.json")
    t.items = []
    t.emit = lambda ev, d: t.events.append((ev, d))
    t.events = []
    return t


class TimerPauseSnooze(unittest.TestCase):
    def setUp(self):
        self.t = timers()
        for name in ("notify", "sound"):
            p = mock.patch.object(quick, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def test_pause_freezes_the_time_left_and_resume_restarts_it(self):
        it = self.t.add("timer", time.time() + 300, "Focus timer")
        p = self.t.pause(it["id"])
        self.assertTrue(p["paused"])
        self.assertAlmostEqual(p["left"], 300, delta=2)
        card = quick.Timers.card_for(p)
        self.assertEqual((card["type"], card["paused"], card["label"]), ("timer", True, "Focus timer"))
        self.assertAlmostEqual(card["left"], 300, delta=2)
        time.sleep(0.05)
        self.assertAlmostEqual(self.t.pause(it["id"])["left"], p["left"], places=3)   # pausing twice changes nothing
        r = self.t.resume(it["id"])
        self.assertNotIn("paused", r)
        self.assertAlmostEqual(r["at"] - time.time(), 300, delta=2)
        self.assertNotIn("paused", quick.Timers.card_for(r))

    def test_a_paused_timer_does_not_ring(self):
        it = self.t.add("timer", time.time() - 5, "x")        # would be due
        it["paused"], it["left"] = True, 10
        self.t.save()
        time.sleep(1.2)                                       # the loop ticks twice a second
        self.assertIn(it, self.t.items)
        self.assertEqual([d for ev, d in self.t.events if ev == "card"], [])

    def test_ring_asks_for_a_snooze_and_a_snooze_makes_a_new_timer(self):
        it = self.t.add("timer", time.time() - 1, "Tea")
        self.t.items.remove(it)
        self.t.ring(it)
        card = [d for ev, d in self.t.events if ev == "card"][0]
        self.assertEqual((card["type"], card["kind"], card["id"], card["snooze"], card["name"]), ("ring", "timer", it["id"], True, "Tea"))
        self.assertIn("created", card)
        n = self.t.snooze(it["id"], 300)
        self.assertEqual(n["label"], "Tea")
        self.assertAlmostEqual(n["at"] - time.time(), 300, delta=2)
        self.assertIsNone(self.t.snooze("t-unknown"))


class Cards(unittest.TestCase):
    def test_timer_card_helper_matches_the_old_shape(self):
        it = {"id": "t1", "kind": "timer", "at": 2000.0, "start": 500.0, "label": ""}
        self.assertEqual(quick.Timers.card_for(it), {"type": "timer", "id": "t1", "label": "Timer", "ends": 2000.0, "total": 1500.0})

    def test_rain_until_names_the_hour_it_stops(self):
        hourly = {"time": [f"2026-12-21T{h:02d}:00" for h in range(20, 24)] + ["2026-12-22T00:00", "2026-12-22T01:00"],
                  "weather_code": [61, 63, 61, 61, 3, 3]}
        self.assertEqual(quick._rain_until(hourly, 0), "midnight")
        hourly["weather_code"] = [61, 61, 3, 3, 3, 3]
        self.assertEqual(quick._rain_until(hourly, 0), dt.datetime(2026, 12, 21, 22).strftime(quick.tf("%-I %p")))
        self.assertEqual(quick._rain_until(hourly, 2), "")        # dry now
        self.assertEqual(quick._rain_until({"time": hourly["time"], "weather_code": [61] * 6}, 0), "")   # the forecast ends before the rain does

    def test_convert_currency_carries_rate_and_symbol(self):
        with mock.patch.object(quick, "get_json", return_value={"rates": {"EUR": 92.4}}):
            r = quick.convert(100, "dollars", "euros")["card"]
        self.assertEqual((r["type"], r["from"], r["to"]), ("convert", "100 USD", "92.40 EUR"))
        self.assertEqual((r["from_text"], r["to_text"], r["rate"], r["symbol"]), ("100 US dollars", "92.40 €", "0.924", "€"))

    def test_convert_units_has_no_rate(self):
        r = quick.convert(5, "km", "miles")["card"]
        self.assertNotIn("rate", r)

    def test_world_clock(self):
        here = dt.datetime(2026, 12, 21, 18, 41, tzinfo=dt.timezone.utc)             # Monday evening UTC
        r = quick.world_clock("Tokyo", now=here)["card"]
        self.assertEqual((r["place"], r["weekday"], r["time"]), ("Tokyo", "Tuesday", "03:41"))
        self.assertEqual(r["offset"], "9 hours ahead of you")
        r = quick.world_clock("new york", now=here)["card"]
        self.assertEqual((r["place"], r["offset"]), ("New York", "5 hours behind you"))
        r = quick.world_clock("mumbai", now=here)["card"]
        self.assertEqual(r["offset"], "5 hours 30 minutes ahead of you")
        with self.assertRaises(ValueError):
            quick.world_clock("Atlantis")

    def test_time_in_a_place_is_a_quick_rule(self):
        hit = quick.match("what time is it in Tokyo")
        self.assertEqual((hit[1]["do"], hit[1]["place"].lower()), ("say_time", "tokyo"))
        self.assertEqual(quick.match("what time is it")[1], {"do": "say_time"})

    def test_local_time_card_has_the_fields_the_bloom_reads(self):
        got = []
        quick.run({"do": "say_time"}, lambda ev, d: got.append((ev, d)))
        c = next(d for ev, d in got if ev == "card")
        self.assertTrue(c["time"] and c["weekday"])

    def test_remember_card_is_marked(self):
        with mock.patch.object(quick.memory, "remember", return_value="You like exports in 4K"):
            got = []
            quick.run({"do": "remember", "text": "I like exports in 4K"}, lambda ev, d: got.append((ev, d)))
        c = next(d for ev, d in got if ev == "card")
        self.assertEqual((c["kind"], c["text"]), ("remembered", "You like exports in 4K"))

    def test_forget_button(self):
        got = []
        with mock.patch.object(quick.memory, "forget", return_value=["You like exports in 4K"]) as f:
            quick.card_action("mem_forget", "You like exports in 4K", lambda ev, d: got.append((ev, d)))
        f.assert_called_once_with("You like exports in 4K")
        self.assertEqual(got[0], ("say", "Forgot 1 thing"))


class CardActions(unittest.TestCase):
    def setUp(self):
        self.got = []
        self.t = timers()
        for target, val in (("TIMERS", self.t),):
            p = mock.patch.object(quick, target, val)
            p.start()
            self.addCleanup(p.stop)

    def emit(self, ev, d):
        self.got.append((ev, d))

    def test_pause_and_resume_buttons(self):
        it = self.t.add("timer", time.time() + 100, "Tea")
        quick.card_action("timer_pause", it["id"], self.emit)
        self.assertTrue(self.got[0][1]["paused"])
        quick.card_action("timer_resume", it["id"], self.emit)
        self.assertNotIn("paused", self.got[2][1])

    def test_snooze_a_timer_that_rang(self):
        self.t.rung["t9"] = {"kind": "timer", "label": "Tea"}
        quick.card_action("rem_snooze", "t9@300", self.emit)
        cards = [d for ev, d in self.got if ev == "card"]
        self.assertEqual(cards[0], {"type": "cancelled", "id": "t9"})
        self.assertEqual((cards[1]["type"], cards[1]["label"]), ("timer", "Tea"))

    def test_snooze_a_reminder_for_an_hour(self):
        with mock.patch.object(quick.REMINDERS, "snooze", return_value={"id": "r1", "text": "x", "trigger": {"type": "time", "at": time.time() + 3600}}) as sn, \
                mock.patch.object(quick.REMINDERS, "card_for", return_value={"type": "reminder"}):
            quick.card_action("rem_snooze", "r1@3600", self.emit)
        sn.assert_called_once_with(3600.0, "r1")


class OtherModules(unittest.TestCase):
    def test_file_card_carries_sizes_for_the_bars(self):
        import filefinder
        hits = [{"path": "/v/Clips/a.mov", "size": 5.4 * 2 ** 30, "t": time.time()}, {"path": "/v/Clips/b.mov", "size": 3 * 2 ** 20, "t": time.time()}]
        files = filefinder._card_files(hits)
        self.assertEqual(files[0], {"text": "a.mov", "size": "5.4 GB", "bytes": int(5.4 * 2 ** 30), "folder": "/v/Clips", "path": "/v/Clips/a.mov"})
        self.assertEqual(files[1]["size"], "3.0 MB")

    def test_phone_card_is_marked(self):
        import phone_link
        dev = {"name": "Pixel 8"}
        b = mock.Mock()
        with mock.patch.object(phone_link, "pick", return_value=b), mock.patch.object(phone_link, "device_for", return_value=dev), \
                mock.patch.object(phone_link, "PhoneLink", type("X", (), {})):
            c = phone_link.send_clipboard("https://maps.example/dir")["card"]
        self.assertEqual((c["kind"], c["device"], c["icon"]), ("phone_sent", "Pixel 8", "content_paste_go"))

    def test_palette_card_says_where_it_came_from(self):
        import colorpick
        self.assertEqual(colorpick._color_card([], "Palette", source="screen")["source"], "screen")


if __name__ == "__main__":
    unittest.main()
