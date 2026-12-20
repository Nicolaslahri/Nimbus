"""media_control follows the window in front: a focused YouTube tab is paused/played/skipped through the bridge and
a background Spotify is left alone; Spotify in front is controlled alone; with nothing visible the old behaviour stays."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402
import quick  # noqa: E402

SPOTIFY = {"bus": "org.mpris.MediaPlayer2.spotify", "name": "Spotify", "status": "Playing"}
CHROME = {"bus": "org.mpris.MediaPlayer2.chromium.instance1", "name": "Chromium", "status": "Paused"}
CHROME_WIN = {"app": "chromium", "class": "chromium", "title": "video - YouTube", "address": "0x1", "recent": 0}
SPOTIFY_WIN = {"app": "spotify", "class": "Spotify", "title": "Spotify", "address": "0x2", "recent": 0}
TERM_WIN = {"app": "kitty", "class": "kitty", "title": "zsh", "address": "0x3", "recent": 0}


class FakeBridge:
    up = True

    def __init__(self, media=True):
        self.calls, self.media = [], media

    def call(self, op, **kw):
        self.calls.append((op, kw))
        if op == "media":
            if not self.media:
                raise RuntimeError("no video or audio on this page")
            return {"paused": kw["action"] in ("pause", "status")}
        return {"ok": True}


class VisibleMedia(unittest.TestCase):
    def run_media(self, action, hint, window, players, bridge):
        sent = []
        with mock.patch.object(nimbusd, "media_window", return_value=window), \
                mock.patch.object(nimbusd, "mpris_players", return_value=[dict(p) for p in players]), \
                mock.patch.object(nimbusd, "WIN", False), \
                mock.patch.object(nimbusd, "run", side_effect=lambda *a, **k: sent.append(a[-1].rsplit(".", 1)[-1] + "@" + a[3])):
            result = nimbusd.media_control(action, hint, bridge)
        return result, sent

    def test_pause_with_a_paused_tab_in_front_pauses_what_is_playing(self):
        # live 2026-12-21: a paused YouTube tab took every "pause" while Spotify kept playing
        b = FakeBridge()
        _, sent = self.run_media("pause", "", CHROME_WIN, [SPOTIFY, CHROME], b)
        self.assertNotIn(("media", {"action": "pause"}), b.calls)
        self.assertEqual(sent, [f"Pause@--dest={SPOTIFY['bus']}"])

    def test_pause_pauses_the_focused_tab_when_it_is_the_one_playing(self):
        b = FakeBridge()
        _, sent = self.run_media("pause", "", CHROME_WIN, [SPOTIFY, dict(CHROME, status="Playing")], b)
        self.assertIn(("media", {"action": "pause"}), b.calls)
        self.assertEqual(sent, [])

    def test_play_plays_the_tab_and_leaves_spotify_playing(self):
        b = FakeBridge()
        _, sent = self.run_media("play", "", CHROME_WIN, [SPOTIFY, CHROME], b)
        self.assertIn(("media", {"action": "play"}), b.calls)
        self.assertEqual(sent, [])

    def test_next_uses_the_pages_own_next(self):
        b = FakeBridge()
        _, sent = self.run_media("next", "", CHROME_WIN, [SPOTIFY, CHROME], b)
        self.assertIn(("video", {"action": "next", "value": None}), b.calls)
        self.assertEqual(sent, [])

    def test_spotify_in_front_pauses_only_spotify(self):
        chrome_playing = dict(CHROME, status="Playing")
        b = FakeBridge()
        _, sent = self.run_media("pause", "", SPOTIFY_WIN, [SPOTIFY, chrome_playing], b)
        self.assertEqual(sent, [f"Pause@--dest={SPOTIFY['bus']}"])
        self.assertEqual(b.calls, [])

    def test_terminal_in_front_keeps_old_behaviour(self):
        _, sent = self.run_media("pause", "", TERM_WIN, [SPOTIFY, CHROME], FakeBridge())
        self.assertEqual(sent, [f"Pause@--dest={SPOTIFY['bus']}"])

    def test_pause_everything_pauses_all(self):
        chrome_playing = dict(CHROME, status="Playing")
        b = FakeBridge()
        _, sent = self.run_media("pause", "everything", CHROME_WIN, [SPOTIFY, chrome_playing], b)
        self.assertEqual(len(sent), 2)
        self.assertEqual(b.calls, [])

    def test_pause_music_pauses_the_music_player_not_the_tab(self):
        b = FakeBridge()
        _, sent = self.run_media("pause", "music", CHROME_WIN, [SPOTIFY, CHROME], b)
        self.assertEqual(sent, [f"Pause@--dest={SPOTIFY['bus']}"])

    def test_browser_without_media_falls_back(self):
        _, sent = self.run_media("pause", "", CHROME_WIN, [SPOTIFY, CHROME], FakeBridge(media=False))
        self.assertEqual(sent, [f"Pause@--dest={SPOTIFY['bus']}"])

    def test_phrases_route_to_media_actions(self):
        class B:
            up = True
        for phrase, hint in (("pause", ""), ("pause everything", "everything"), ("play it", "")):
            got = nimbusd.fast_path(phrase, B(), None, None)
            self.assertEqual(got[1][0]["do"], "media", phrase)
            self.assertEqual(got[1][0]["hint"], hint, phrase)

    def test_skip_forward_on_a_youtube_tab_seeks_the_video(self):
        b = FakeBridge()
        with mock.patch.object(nimbusd, "media_window", return_value=CHROME_WIN), \
                mock.patch.object(nimbusd, "mpris_players", return_value=[SPOTIFY, CHROME]):
            got = nimbusd.fast_path("skip forward 10 seconds", b, None, None)
        self.assertEqual(got[1][0], {"do": "video", "action": "seek", "value": 10.0})

    def test_quick_active_player_prefers_the_front_app(self):
        with mock.patch.object(quick, "WIN", False), \
                mock.patch.object(quick, "_players", return_value=[CHROME["bus"], SPOTIFY["bus"]]), \
                mock.patch.object(quick, "_prop", return_value='"Playing"'), \
                mock.patch.object(quick, "VISIBLE_PLAYER", lambda: SPOTIFY["bus"]):
            self.assertEqual(quick._active_player(), SPOTIFY["bus"])

    # ---- r23: "play lofi on youtube" then "what's playing" answered from a paused Spotify in front
    def _status(self, states):
        return lambda bus, name: f'variant string "{states[bus]}"' if name == "PlaybackStatus" else ""

    def test_front_player_that_is_paused_loses_to_one_that_plays(self):
        states = {SPOTIFY["bus"]: "Paused", CHROME["bus"]: "Playing"}
        with mock.patch.object(quick, "WIN", False), \
                mock.patch.object(quick, "_players", return_value=[SPOTIFY["bus"], CHROME["bus"]]), \
                mock.patch.object(quick, "_prop", self._status(states)), \
                mock.patch.object(quick, "VISIBLE_PLAYER", lambda: SPOTIFY["bus"]):
            self.assertEqual(quick._active_player(), CHROME["bus"])

    def test_front_player_still_wins_when_it_plays_or_nothing_does(self):
        for states in ({SPOTIFY["bus"]: "Playing", CHROME["bus"]: "Playing"}, {SPOTIFY["bus"]: "Paused", CHROME["bus"]: "Paused"}):
            with mock.patch.object(quick, "WIN", False), \
                    mock.patch.object(quick, "_players", return_value=[CHROME["bus"], SPOTIFY["bus"]]), \
                    mock.patch.object(quick, "_prop", self._status(states)), \
                    mock.patch.object(quick, "VISIBLE_PLAYER", lambda: SPOTIFY["bus"]):
                self.assertEqual(quick._active_player(), SPOTIFY["bus"])

    def test_browser_tab_playing_beats_a_paused_mpris_player(self):
        card = {"say": "lofi hip hop radio", "card": {"type": "media", "title": "lofi hip hop radio", "playing": True, "player": "chrome"}}
        with mock.patch.object(quick, "WIN", False), mock.patch.object(quick.sys, "platform", "linux"), \
                mock.patch.object(quick, "_active_player", return_value=SPOTIFY["bus"]), \
                mock.patch.object(quick, "_prop", return_value='"Paused"'), \
                mock.patch.object(quick, "BROWSER_MEDIA", lambda: card):
            self.assertIs(quick._now_playing(), card)

    def test_browser_media_card_from_the_bridge(self):
        class B:
            up = True
            def call(self, op, **kw):
                return {"has_media": True, "playing": True, "paused": False, "title": "lofi hip hop radio - YouTube", "current": 12.5, "duration": 0}
        c = nimbusd.browser_media_card(B())["card"]
        self.assertEqual((c["type"], c["title"], c["playing"]), ("media", "lofi hip hop radio", True))
        B.call = lambda self, op, **kw: {"has_media": True, "playing": False, "paused": True}
        self.assertIsNone(nimbusd.browser_media_card(B()))

    def test_asked_now_playing_card_is_kept_on_screen(self):
        card = {"say": "x", "card": {"type": "media", "title": "x", "playing": False}}
        sent = []
        with mock.patch.object(quick, "now_playing", return_value=card):
            quick._run({"do": "now_playing"}, lambda ev, d=None: sent.append((ev, d)))
        cards = [d for ev, d in sent if ev == "card"]
        self.assertTrue(cards and cards[0]["keep"])


if __name__ == "__main__":
    unittest.main()
