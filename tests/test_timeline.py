import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import stat
import tempfile
import unittest
from unittest import mock

from PIL import Image

import quick
import timeline

DAY = 86400


def solid(c):
    return Image.new("RGB", (320, 200), c)


def striped(n):
    im = Image.new("RGB", (320, 200), (255, 255, 255))
    for x in range(0, 320, 2 * n):
        for y in range(200):
            for dx in range(min(n, 320 - x)):
                im.putpixel((x + dx, y), (0, 0, 0))
    return im


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = os.path.join(self.tmp.name, "data")
        self.conf = os.path.join(self.tmp.name, "conf")
        self.now = 1_800_000_000.0
        self.win = ("firefox", "Pasta recipe - Mozilla Firefox")
        self.img = striped(8)
        self.text = "boil the pasta for ten minutes"
        self.tl = timeline.Timeline(self.data, self.conf, clock=lambda: self.now,
                                    grab=lambda: self.img, window=lambda: self.win, reader=lambda i: self.text)

    def enable(self, **kw):
        self.tl.update_settings(enabled=True, **kw)


class Exclusions(Base):
    def test_defaults(self):
        s = timeline.DEFAULTS
        for app, title in [("KeePassXC", "Database"), ("firefox", "Gmail - Private Browsing"),
                           ("chrome", "New Incognito tab"), ("firefox", "HDFC Net Banking"), ("msedge", "Doc - InPrivate"),
                           ("bitwarden", ""), ("", "")]:
            self.assertTrue(timeline.is_excluded(app, title, s), (app, title))
        self.assertFalse(timeline.is_excluded("firefox", "Pasta recipe - Mozilla Firefox", s))

    def test_user_entries_and_defaults_off(self):
        s = {**timeline.DEFAULTS, "exclude_apps": ["slack"], "exclude_titles": ["secret plans"]}
        self.assertTrue(timeline.is_excluded("Slack", "general", s))
        self.assertTrue(timeline.is_excluded("code", "Secret Plans.md", s))
        s["defaults_on"] = False
        self.assertFalse(timeline.is_excluded("keepassxc", "db", s))

    def test_excluded_window_never_grabbed_or_stored(self):
        self.enable()
        grab = mock.Mock(return_value=self.img)
        self.tl.grab = grab
        self.win = ("keepassxc", "Passwords")
        self.assertEqual(self.tl.capture_once(), "excluded")
        grab.assert_not_called()
        self.assertEqual(self.tl.count(), 0)

    def test_focus_change_during_grab_is_dropped(self):
        self.enable()
        wins = iter([("firefox", "Recipe"), ("bitwarden", "Vault")])
        self.tl.window = lambda: next(wins)
        self.assertEqual(self.tl.capture_once(), "excluded")
        self.assertEqual(self.tl.count(), 0)


class Capture(Base):
    def test_off_by_default(self):
        self.assertFalse(timeline.load_settings(self.conf)["enabled"])
        self.assertEqual(self.tl.capture_once(), "off")
        self.assertEqual(self.tl.count(), 0)

    def test_hash_diff_and_pause(self):
        self.enable()
        self.assertEqual(self.tl.capture_once(), "stored")
        self.assertEqual(self.tl.capture_once(), "unchanged")
        self.img = striped(3)
        self.assertEqual(self.tl.capture_once(), "stored")
        self.tl.update_settings(paused=True)
        self.img = solid((10, 200, 10))
        self.assertEqual(self.tl.capture_once(), "paused")
        self.assertEqual(self.tl.count(), 2)

    def test_hash_ignores_tiny_noise(self):
        a = striped(8)
        b = a.copy()
        b.putpixel((1, 1), (200, 200, 200))
        self.assertFalse(timeline.changed(timeline.image_hash(a), timeline.image_hash(b)))
        self.assertTrue(timeline.changed(timeline.image_hash(a), timeline.image_hash(solid((0, 0, 0)))))

    def test_stores_fields_and_thumbnail(self):
        self.enable()
        self.tl.capture_once()
        r = self.tl.search("pasta")[0]
        self.assertEqual((r["app"], r["title"]), self.win)
        self.assertTrue(os.path.exists(r["thumb"]))

    def test_no_ocr_still_stores_title(self):
        self.enable()
        self.tl.reader = lambda i: None
        self.assertEqual(self.tl.capture_once(), "stored")
        self.assertEqual(len(self.tl.search("pasta")), 1)

    def test_grab_failure_is_survivable(self):
        self.enable()
        self.tl.grab = mock.Mock(side_effect=OSError("no grim"))
        self.assertEqual(self.tl.capture_once(), "failed")


class Privacy(Base):
    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_file_modes(self):
        self.enable()
        self.tl.capture_once()
        mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)
        self.assertEqual(mode(self.tl.db_path), 0o600)
        self.assertEqual(mode(self.tl.data_dir), 0o700)
        self.assertEqual(mode(self.tl.search("pasta")[0]["thumb"]), 0o600)
        self.assertEqual(mode(timeline.settings_path(self.conf)), 0o600)


class Retention(Base):
    def test_prune_7_and_30(self):
        self.enable()
        for age in (1, 6, 8, 20, 40):
            self.tl.add("a", f"t{age}", f"word{age}", solid((age, 0, 0)), ts=self.now - age * DAY)
        self.assertEqual(self.tl.prune(), 3)  # 8, 20 and 40 days old are gone at 7 days
        self.assertEqual(self.tl.count(), 2)
        self.tl.update_settings(retention_days=30)
        self.tl.add("a", "t", "w", solid((3, 3, 3)), ts=self.now - 25 * DAY)
        self.tl.add("a", "t", "w", solid((4, 4, 4)), ts=self.now - 35 * DAY)
        self.assertEqual(self.tl.prune(), 1)  # only the 35 day old one at 30 days
        self.assertEqual(self.tl.count(), 3)

    def test_prune_removes_thumbnails_and_index(self):
        old = self.tl.add("a", "old", "ancientword", solid((1, 1, 1)), ts=self.now - 9 * DAY)
        thumb = os.path.join(self.tl.thumbs, f"{old}.jpg")
        self.assertTrue(os.path.exists(thumb))
        self.tl.prune()
        self.assertFalse(os.path.exists(thumb))
        self.assertEqual(self.tl.search("ancientword"), [])

    def test_invalid_retention_falls_back(self):
        self.tl.update_settings(retention_days=3)
        self.assertEqual(self.tl.settings()["retention_days"], 7)

    def test_purge(self):
        for i in range(3):
            self.tl.add("a", "t", f"w{i}", solid((i, 0, 0)), ts=self.now - i)
        self.assertEqual(self.tl.purge(), 3)
        self.assertEqual(self.tl.count(), 0)
        self.assertEqual(os.listdir(self.tl.thumbs), [])
        self.assertEqual(self.tl.search("w1"), [])


class Search(Base):
    def setUp(self):
        super().setUp()
        t = self.now
        self.tl.add("firefox", "Lasagne recipe", "layer the pasta sheets with ragu and bechamel", solid((9, 9, 9)), ts=t - 1 * DAY)
        self.tl.add("code", "nimbusd.py", "def capture_once(self): return stored", solid((8, 8, 8)), ts=t - 3600)
        self.tl.add("firefox", "Old news", "election results pasta tax", solid((7, 7, 7)), ts=t - 10 * DAY)

    def test_fts_ranking_and_prefix(self):
        r = self.tl.search("recipes lasagne")
        self.assertEqual(r[0]["title"], "Lasagne recipe")
        self.assertEqual(len(self.tl.search("pasta")), 2)

    def test_stemming(self):
        self.assertEqual(self.tl.search("layering")[0]["title"], "Lasagne recipe")

    def test_time_window(self):
        now = dt.datetime.fromtimestamp(self.now)
        since, until, label = timeline.parse_when("that recipe I saw yesterday", now)
        self.assertEqual(label, "yesterday")
        # yesterday is relative to the calendar day, so place the sample row inside it explicitly
        mid = (since + until) / 2
        self.tl.add("firefox", "Soup recipe", "soup", solid((5, 5, 5)), ts=mid)
        hits = self.tl.search("recipe", since, until)
        titles = [h["title"] for h in hits]
        self.assertIn("Soup recipe", titles)
        self.assertNotIn("Old news", titles)
        self.assertEqual(self.tl.search("news", since, until), [])

    def test_bad_syntax_is_safe(self):
        for q in ['"unbalanced', "a OR NOT (b", "col:umn *", "';DROP TABLE frames;--"]:
            self.tl.search(q)
        self.assertEqual(self.tl.count(), 3)

    def test_empty_query_returns_recent(self):
        self.assertEqual(self.tl.search("", limit=1)[0]["title"], "nimbusd.py")

    def test_parse_when_phrases(self):
        now = dt.datetime(2026, 12, 19, 15, 0)  # a Saturday
        for text, label in [("this morning", "this morning"), ("last week", "last week"), ("2 days ago", "2 days ago"),
                            ("on tuesday", "Tuesday"), ("yesterday evening", "yesterday evening")]:
            a, b, lab = timeline.parse_when(text, now)
            self.assertEqual(lab, label)
            self.assertLess(a, b)
        self.assertEqual(timeline.parse_when("pasta", now), (None, None, ""))
        a, b, _ = timeline.parse_when("on tuesday", now)
        self.assertEqual(dt.datetime.fromtimestamp(a), dt.datetime(2026, 12, 15))

    def test_search_card_shape(self):
        self.enable()
        c = timeline.search_card(self.tl, "that lasagne recipe", dt.datetime.fromtimestamp(self.now))["card"]
        self.assertEqual(c["type"], "timeline")
        self.assertEqual(c["items"][0]["title"], "Lasagne recipe")
        none = timeline.search_card(self.tl, "zzzzqqq")["card"]
        self.assertEqual(none["type"], "info")


class Voice(Base):
    def run_say(self, text):
        m = quick.match(text)
        self.assertIsNotNone(m, text)
        self.assertEqual(m[1]["do"], "timeline", text)
        with mock.patch.object(timeline, "_INSTANCE", self.tl), mock.patch.object(self.tl, "start"), \
                mock.patch.object(timeline, "available", return_value=(True, "")):
            cards = []
            quick.run(m[1], lambda kind, p: cards.append((kind, p)) if kind == "card" else None)
        return cards

    def test_enable_pause_resume_disable(self):
        self.run_say("turn on screen timeline")
        self.assertTrue(self.tl.settings()["enabled"])
        self.run_say("pause the screen timeline")
        self.assertTrue(self.tl.settings()["paused"])
        self.run_say("resume screen timeline")
        self.assertFalse(self.tl.settings()["paused"])
        self.run_say("turn off screen timeline")
        self.assertFalse(self.tl.settings()["enabled"])

    def test_retention_and_exclude(self):
        self.run_say("keep my screen timeline for 30 days")
        self.assertEqual(self.tl.settings()["retention_days"], 30)
        self.run_say("don't capture slack")
        self.assertIn("slack", self.tl.settings()["exclude_apps"])

    def test_search_phrases_route(self):
        self.enable()
        self.tl.add("firefox", "Lasagne recipe", "pasta", solid((1, 2, 3)), ts=self.now - 100)
        for phrase in ["find that lasagne recipe I saw yesterday", "what was that recipe I saw yesterday",
                       "search my screen timeline for lasagne"]:
            m = quick.match(phrase)
            self.assertEqual(m[1]["do"], "timeline", phrase)
            self.assertEqual(m[1]["what"], "search")

    def test_purge_needs_confirmation(self):
        self.tl.add("a", "t", "x", solid((1, 1, 1)), ts=self.now)
        cards = self.run_say("delete my screen timeline")
        self.assertEqual(cards[0][1]["type"], "timeline_confirm")
        self.assertEqual(self.tl.count(), 1)  # saying it deleted nothing
        emitted = []
        timeline.card_action("timeline_purge", None, lambda k, p: emitted.append(k), self.tl)
        self.assertEqual(self.tl.count(), 0)

    def test_macos_degrades(self):
        with mock.patch.object(timeline, "MAC", True):
            r = timeline.command("enable", {}, self.tl)
        self.assertIn("macOS", r["say"])
        self.assertFalse(self.tl.settings()["enabled"])

    def test_existing_commands_unaffected(self):
        self.assertEqual(quick.match("take a screenshot")[1]["do"], "screenshot")
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")


if __name__ == "__main__":
    unittest.main()
