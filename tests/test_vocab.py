import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import vocab
from tests.winpaths import assert_mode  # noqa: E402

APPS = ["Spotify", "Kdenlive", "Hyprland", "Firefox", "Visual Studio Code", "Discord", "OBS Studio", "Blender", "Inkscape"]

# (what the recogniser wrote, what it should become)
MISHEARD = [
    ("open spotty five", "open Spotify"),
    ("play music on spot if i", "play music on Spotify"),
    ("open k den live", "open Kdenlive"),
    ("open cdenlive", "open Kdenlive"),
    ("restart hyper land", "restart Hyprland"),
    ("open hyperland", "open Hyprland"),
    ("launch fire fox", "launch Firefox"),
    ("open dis cord", "open Discord"),
    ("open blendr", "open Blender"),
    ("open ink scape", "open Inkscape"),
    ("start visual studio coed", "start Visual Studio Code"),
]
# ordinary sentences that must come through unchanged
UNTOUCHED = [
    "open the downloads folder", "turn the volume to thirty", "what time is it", "play some music",
    "close this window", "take a screenshot", "set a timer for ten minutes", "open firefox", "move this to desktop two",
    "send a message to the team", "blend these two layers", "what is the weather like in london",
]


class Snap(unittest.TestCase):
    def test_misheard_names_snap(self):
        for heard, want in MISHEARD:
            with self.subTest(heard=heard):
                self.assertEqual(vocab.snap(heard, APPS), want)

    def test_ordinary_speech_untouched(self):
        for text in UNTOUCHED:
            with self.subTest(text=text):
                self.assertEqual(vocab.snap(text, APPS).lower(), text.lower())

    def test_exact_name_gets_canonical_case(self):
        self.assertEqual(vocab.snap("open spotify", APPS), "open Spotify")

    def test_punctuation_keeps_words_apart(self):
        self.assertEqual(vocab.snap("hello, kden live is open", APPS), "hello, Kdenlive is open")
        self.assertEqual(vocab.snap("spotty. five apples", APPS), "spotty. five apples")

    def test_no_entities_is_a_noop(self):
        self.assertEqual(vocab.snap("anything at all", []), "anything at all")

    def test_latency_under_20ms(self):
        names = APPS + ["%s%d Thing" % (c, i) for i in range(40) for c in "abcdefghklmnopqrstuvw"]
        index = vocab._bucket(vocab._build_index(names))
        with mock.patch.object(vocab, "_get_index", return_value=index):
            vocab.snap("open spotty five and k den live", None)  # warm
            t = time.perf_counter()
            for _ in range(10):
                vocab.snap("open spotty five and then restart hyper land please", None)
            ms = (time.perf_counter() - t) * 100
        self.assertLess(ms, 20, f"{ms:.1f} ms per sentence")


class Collect(unittest.TestCase):
    def test_collect_orders_and_dedupes(self):
        user = {"words": ["Hyprland"], "contacts": ["Priya Sharma"], "slots": {"city": ["Mumbai"]}, "corrected": {"x": "Kdenlive"}}
        got = vocab.collect(apps=["spotify", "Kdenlive"], windows=["Kdenlive", "Doc"], user=user)
        self.assertEqual(got[:5], vocab.BASE)
        self.assertIn("Priya Sharma", got)
        self.assertIn("Mumbai", got)
        self.assertEqual(len([g for g in got if g.lower() == "kdenlive"]), 1)
        self.assertEqual(len([g for g in got if g.lower() == "spotify"]), 1)

    def test_hotwords_capped(self):
        self.assertEqual(len(vocab.hotwords([f"name{i}" for i in range(100)]).split()), vocab.MAX_HOTWORDS)

    def test_open_windows_splits_titles(self):
        wins = [{"class": "org.kde.kdenlive", "title": "Untitled - Kdenlive"}]
        with mock.patch.dict("sys.modules", {"desktop": mock.Mock(list_windows=lambda: wins)}):
            self.assertIn("Kdenlive", vocab.open_windows())

    def test_hint_echo(self):
        vocab._set(["Nimbus", "Kdenlive", "Hyprland"], time.time())
        self.assertTrue(vocab.is_hint_echo("Nimbus Kdenlive Hyprland"))
        self.assertFalse(vocab.is_hint_echo("open Kdenlive"))
        self.assertFalse(vocab.is_hint_echo("Kdenlive"))


class Cache(unittest.TestCase):
    def test_refresh_writes_private_cache_and_learn_adds_word(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(vocab, "CONFIG_DIR", d), \
                mock.patch.object(vocab, "installed_apps", return_value=["Kdenlive"]), \
                mock.patch.object(vocab, "open_windows", return_value=[]):
            ents = vocab.refresh(force=True)
            self.assertIn("Kdenlive", ents)
            self.assertEqual(vocab.read_hotwords().split()[:2], ["Nimbus", "Claude"])
            assert_mode(self, vocab._cache_path(), 0o600)
            vocab.learn("tee ar", "Teeyar")
            self.assertIn("Teeyar", vocab._state["entities"])
            self.assertEqual(vocab._read_json(os.path.join(d, "vocab.json"))["corrected"]["tee ar"], "Teeyar")
            vocab._state.update(entities=[], at=0.0)
            self.assertTrue(vocab.load_cache())
            self.assertIn("Teeyar", vocab._state["entities"])


if __name__ == "__main__":
    unittest.main()
