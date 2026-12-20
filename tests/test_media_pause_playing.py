"""Live 2026-12-21: 'pause' / 'pause music' with a stopped YouTube tab on screen went to the tab and Spotify kept playing;
'stop spotify' was dropped as a hint-word echo because an app called 'stop' is in the hotwords."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402
import vocab  # noqa: E402

SPOT = {"bus": "org.mpris.MediaPlayer2.spotify", "name": "Spotify", "status": "Playing"}
TAB = {"bus": "org.mpris.MediaPlayer2.chromium.instance1", "name": "Chromium", "status": "Stopped"}


class PauseGoesToWhatIsPlaying(unittest.TestCase):
    def run_pause(self, action, hint):
        calls = []
        br = mock.Mock()
        with mock.patch.object(nimbusd, "mpris_players", return_value=[dict(SPOT), dict(TAB)]), \
             mock.patch.object(nimbusd, "visible_player", return_value={"kind": "browser"}), \
             mock.patch.object(nimbusd, "WIN", False), \
             mock.patch.object(nimbusd, "run", side_effect=lambda *a, **k: calls.append(a)):
            out = nimbusd.media_control(action, hint, br)
        return out, calls, br

    def test_pause_with_a_stopped_tab_in_front_pauses_spotify(self):
        for action, hint in (("pause", ""), ("pause", "music"), ("toggle", "")):
            out, calls, br = self.run_pause(action, hint)
            self.assertTrue(any("spotify" in " ".join(c) and c[-1].endswith("Pause") for c in calls), (action, hint, out, calls))
            br.call.assert_not_called()


class StopSpotifyIsACommand(unittest.TestCase):
    def test_command_verbs_are_never_a_hint_echo(self):
        with mock.patch.dict(vocab._state, {"hot": "stop player spotify discord"}):
            self.assertFalse(vocab.is_hint_echo("stop spotify"))
            self.assertFalse(vocab.is_hint_echo("open discord"))
            self.assertTrue(vocab.is_hint_echo("spotify discord"))


if __name__ == "__main__":
    unittest.main()
