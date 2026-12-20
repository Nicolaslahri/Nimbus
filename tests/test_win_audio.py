import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import sys
import types
import unittest
from unittest import mock

import quick
import win_audio
import winsys


class FakeVol:
    def __init__(self, v, muted=False):
        self.v, self.m = v, muted

    def GetMasterVolume(self):
        return self.v

    def SetMasterVolume(self, v, ctx):
        self.v = v

    def GetMute(self):
        return int(self.m)

    def SetMute(self, m, ctx):
        self.m = bool(m)


class FakeSession:
    def __init__(self, exe, v=0.5, muted=False, pid=1, disp=""):
        self.Process = types.SimpleNamespace(name=lambda: exe) if exe else None
        self.SimpleAudioVolume = FakeVol(v, muted)
        self.ProcessId, self.DisplayName = pid, disp


def with_sessions(*ss):
    mod = types.ModuleType("pycaw.pycaw")
    mod.AudioUtilities = types.SimpleNamespace(GetAllSessions=lambda: list(ss))
    return mock.patch.dict(sys.modules, {"pycaw": types.ModuleType("pycaw"), "pycaw.pycaw": mod}), \
        mock.patch.object(winsys, "_com", lambda: None)


class AppVolume(unittest.TestCase):
    def run_with(self, ss, fn):
        a, b = with_sessions(*ss)
        with a, b:
            return fn()

    def test_set_all_sessions_of_one_program(self):
        c1, c2, sp = FakeSession("chrome.exe", .5), FakeSession("chrome.exe", .8, pid=2), FakeSession("Spotify.exe", .3, pid=3)
        msg = self.run_with([c1, c2, sp], lambda: win_audio.app_volume("google chrome", set=20))
        self.assertEqual(msg, "Chrome at 20%")
        self.assertEqual((c1.SimpleAudioVolume.v, c2.SimpleAudioVolume.v, sp.SimpleAudioVolume.v), (.2, .2, .3))

    def test_change_clamps_and_unmutes(self):
        sp = FakeSession("Spotify.exe", .95, muted=True)
        self.run_with([sp], lambda: win_audio.app_volume("spotify", change=20))
        self.assertEqual(sp.SimpleAudioVolume.v, 1.0)
        self.assertFalse(sp.SimpleAudioVolume.m)

    def test_mute_and_unmute(self):
        sp = FakeSession("Spotify.exe")
        self.assertEqual(self.run_with([sp], lambda: win_audio.app_volume("the music", mute=True)), "Spotify muted")
        self.assertTrue(sp.SimpleAudioVolume.m)
        self.run_with([sp], lambda: win_audio.app_volume("spotify", mute=False))
        self.assertFalse(sp.SimpleAudioVolume.m)

    def test_unknown_app_lists_what_is_there(self):
        with self.assertRaisesRegex(RuntimeError, "no app called 'zoom'.*Spotify"):
            self.run_with([FakeSession("Spotify.exe")], lambda: win_audio.app_volume("zoom", set=5))

    def test_system_sounds_and_prefix(self):
        sysn = FakeSession(None, pid=0, disp="@%SystemRoot%\\System32\\AudioSrv.Dll,-202")
        rows = self.run_with([sysn, FakeSession("Spotify.exe")], win_audio.sessions)
        self.assertEqual(rows[0]["exe"], "systemsounds")
        self.assertEqual(len(win_audio.find("notifications", rows)), 1)
        self.assertEqual(len(win_audio.find("spot", rows)), 1)
        self.assertEqual(win_audio.find("volume", rows), [])

    def test_pause_playing_skips_paused(self):
        ss = [{"sid": "a", "name": "A", "status": "Playing"}, {"sid": "b", "name": "B", "status": "Paused"},
              {"sid": "c", "name": "C", "status": "Playing"}]
        with mock.patch.object(winsys, "media_sessions", return_value=ss), \
                mock.patch.object(winsys, "media_command", return_value=True) as mc:
            self.assertEqual(win_audio.pause_playing(keep_sid="c"), ["A"])
        mc.assert_called_once_with("a", "pause")


class Rules(unittest.TestCase):
    def test_rules_only_on_windows_and_only_for_playing_apps(self):
        with mock.patch.object(quick, "WIN", False):
            self.assertNotEqual((quick.match("mute spotify") or ("", {}))[1].get("do"), "app_volume")
        with mock.patch.object(quick, "WIN", True), mock.patch.object(win_audio, "find", lambda n, rows=None: [1] if "spotify" in n else []):
            self.assertEqual(quick.match("mute spotify")[1], {"do": "app_volume", "app": "spotify", "mute": True})
            self.assertEqual(quick.match("unmute the spotify")[1]["mute"], False)
            self.assertEqual(quick.match("set spotify volume to 30")[1], {"do": "app_volume", "app": "spotify", "set": 30})
            self.assertEqual(quick.match("spotify volume 40%")[1]["set"], 40)
            self.assertEqual(quick.match("turn spotify down by 15")[1]["change"], -15)
            self.assertEqual(quick.match("turn spotify up")[1]["change"], 10)
            self.assertEqual(quick.match("spotify louder")[1]["change"], 10)
            self.assertNotEqual((quick.match("mute the mic") or ("", {}))[1].get("do"), "app_volume")
            self.assertNotEqual((quick.match("set volume to 30") or ("", {}))[1].get("do"), "app_volume")


class AumidNames(unittest.TestCase):
    def test_names(self):
        f = winsys._app_name
        self.assertEqual(f("Spotify.exe")[0], "spotify")
        self.assertEqual(f("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify")[0], "spotify")
        self.assertEqual(f("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic")[0], "zunemusic")
        self.assertEqual(f("308046B0AF4A39CB"), ("firefox", "Firefox"))
        self.assertEqual(f("Chrome.7FBZ3QSR2ZPQ4WXLJ5T6UDVGLM")[0], "chrome")
        self.assertEqual(f("MSEdge")[0], "msedge")
        self.assertEqual(f("Chrome")[0], "chrome")


if __name__ == "__main__":
    unittest.main()
