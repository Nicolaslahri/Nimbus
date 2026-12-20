import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest

import gamemode
import quick
from tests.winpaths import assert_mode  # noqa: E402


class Fake(gamemode.Adapter):
    def __init__(self, procs=(), dnd=False, sounds=True, audio="42", fs=False):
        self.procs, self.dnd, self.sounds, self.audio, self.fs = list(procs), dnd, sounds, audio, fs
        self.gov, self.units, self.killed, self.launched, self.calls = "balanced", {"sync.service": True}, [], [], []

    def processes(self): return self.procs
    def fullscreen(self): return self.fs
    def dnd_get(self): return self.dnd
    def dnd_set(self, on): self.dnd = on; self.calls.append(("dnd", on))
    def sounds_get(self): return self.sounds
    def sounds_set(self, on): self.sounds = on
    def audio_get(self): return self.audio
    def audio_set(self, n): self.audio = n; return n
    def unit_active(self, u): return self.units.get(u, False)
    def unit_set(self, u, on): self.units[u] = on
    def terminate(self, pid): self.killed.append(pid); self.procs = [p for p in self.procs if p["pid"] != pid]
    def launch(self, argv): self.launched.append(argv)
    def governor_get(self): return self.gov
    def governor_set(self, v): self.gov = v


def P(name, cmd=None, pid=1):
    return {"pid": pid, "name": name, "cmd": cmd or name, "argv": (cmd or name).split()}


class Detect(unittest.TestCase):
    def test_exe_list_case_and_extension(self):
        cfg = dict(gamemode.DEFAULTS, exes=["EldenRing.exe"])
        self.assertTrue(gamemode.detect([P("eldenring.EXE")], cfg))
        self.assertFalse(gamemode.detect([P("firefox")], cfg))

    def test_obs(self):
        self.assertIn("obs", gamemode.detect([P("obs")], gamemode.DEFAULTS))
        self.assertFalse(gamemode.detect([P("obs64.exe")], dict(gamemode.DEFAULTS, obs=False)))

    def test_steam_proton(self):
        game = P("Game.exe", "/home/u/.steam/steamapps/common/Foo/Game.exe AppId=1245620", 7)
        self.assertIn("1245620", gamemode.detect([game], gamemode.DEFAULTS))
        self.assertFalse(gamemode.detect([game], dict(gamemode.DEFAULTS, steam=False)))

    def test_steam_client_is_not_a_game(self):
        procs = [P("steam", "/usr/bin/steam"), P("steamwebhelper", "steamwebhelper steamapps/common AppId=7"),
                 P("reaper", "reaper SteamLaunch AppId=5 steamapps")]
        self.assertEqual(gamemode.detect(procs, gamemode.DEFAULTS), "")

    def test_fullscreen_only_when_enabled(self):
        self.assertEqual(gamemode.detect([], gamemode.DEFAULTS, True), "")
        self.assertTrue(gamemode.detect([], dict(gamemode.DEFAULTS, fullscreen=True), True))


class Profile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "gamemode.json")
        self.addCleanup(gamemode._FLAGS.clear)

    def gm(self, fake, **cfg):
        cfg.setdefault("exes", ["game"])
        cfg.setdefault("grace", 2)
        return gamemode.GameMode(fake, cfg, self.path)

    def test_auto_on_off_full_revert(self):
        f = Fake(audio="42", sounds=True)
        gm = self.gm(f, audio_device="headphones", governor="performance", units=["sync.service"], kill=["discord"],
                     restart_killed=True)
        f.procs = [P("discord", "discord --x", 5)]
        self.assertEqual(gm.tick(), "")
        f.procs.append(P("game", pid=9))
        self.assertEqual(gm.tick(), "on")
        self.assertTrue(f.dnd and not f.sounds)
        self.assertEqual((f.audio, f.gov, f.units["sync.service"], f.killed), ("headphones", "performance", False, [5]))
        self.assertTrue(gamemode.paused("updates") and gamemode.paused("clipboard"))
        assert_mode(self, self.path, 0o600)
        f.procs = [p for p in f.procs if p["name"] != "game"]
        self.assertEqual(gm.tick(), "")  # grace: one miss is not exit
        self.assertTrue(gm.on)
        self.assertEqual(gm.tick(), "off")
        self.assertFalse(f.dnd)
        self.assertEqual((f.sounds, f.audio, f.gov, f.units["sync.service"]), (True, "42", "balanced", True))
        self.assertEqual(f.launched, [["discord", "--x"]])
        self.assertFalse(gamemode.paused("updates"))

    def test_dnd_already_on_stays_on(self):
        f = Fake(dnd=True, procs=[P("game")])
        gm = self.gm(f)
        gm.tick()
        gm.disable()
        self.assertTrue(f.dnd)

    def test_kill_not_restarted_by_default(self):
        f = Fake(procs=[P("discord", pid=5), P("game", pid=9)])
        gm = self.gm(f, kill=["discord"])
        gm.tick()
        gm.disable()
        self.assertEqual((f.killed, f.launched), ([5], []))

    def test_failing_step_does_not_block_others(self):
        f = Fake(procs=[P("game")])
        def boom(on): raise RuntimeError("no daemon")
        f.dnd_set = boom
        gm = self.gm(f, governor="performance")
        did = gm.enable("x")
        self.assertEqual(f.gov, "performance")
        self.assertTrue(any("failed" in d for d in did))
        gm.disable()
        self.assertEqual(f.gov, "balanced")

    def test_revert_survives_restart(self):
        f = Fake(procs=[P("game")])
        self.gm(f, governor="performance").tick()
        self.assertEqual(f.gov, "performance")
        gamemode._FLAGS.clear()
        gm2 = self.gm(f, governor="performance")  # new daemon, same state file
        self.assertTrue(gm2.on)
        self.assertTrue(gamemode.paused("updates"))
        f.procs = []
        gm2.tick(); gm2.tick()
        self.assertEqual((f.gov, f.dnd, gm2.on), ("balanced", False, False))

    def test_voice_manual_and_suppress(self):
        f = Fake(procs=[P("game")])
        gm = self.gm(f)
        self.assertIn("on", gamemode.command(True, gm))
        f.procs = []
        gm.tick(); gm.tick(); gm.tick()
        self.assertTrue(gm.on)  # by hand: no auto exit
        self.assertIn("off", gamemode.command(False, gm))
        f.procs = [P("game")]
        self.assertEqual(gm.tick(), "")  # said off: same game does not switch it back on
        f.procs = []
        gm.tick()
        f.procs = [P("game")]
        self.assertEqual(gm.tick(), "on")  # new game later does
        self.assertEqual(gamemode.command(None, gm)[:13], "Game mode off")

    def test_auto_disabled(self):
        f = Fake(procs=[P("game")])
        gm = self.gm(f, auto=False)
        self.assertEqual(gm.tick(), "")
        self.assertFalse(gm.on)

    def test_state_file_json(self):
        f = Fake(procs=[P("game")])
        self.gm(f).tick()
        self.assertTrue(json.load(open(self.path))["on"])


class Words(unittest.TestCase):
    def test_phrases(self):
        # explicit on/off words reach the game-mode tweaks directly
        for t, want in (("game mode off", False), ("turn game mode off", False), ("game mode on", None)):
            m = quick.match(t)
            self.assertIsNotNone(m, t)
            if want is None:  # "game mode on" is the Gaming mode, which also switches the tweaks on (quick.run)
                self.assertEqual(m[1], {"do": "profile", "what": "set", "name": "gaming"}, t)
            else:
                self.assertEqual(m[1], {"do": "game_mode", "on": want}, t)

    def test_mode_phrases_belong_to_the_modes(self):
        for t, want in (("turn on game mode", {"what": "set", "name": "gaming"}), ("start gaming mode", {"what": "set", "name": "gaming"}),
                        ("game mode", {"what": "set", "name": "gaming"}), ("stop game mode", {"what": "off"}),
                        ("exit game mode", {"what": "off"})):
            self.assertEqual(quick.match(t)[1], {"do": "profile", **want}, t)

    def test_dnd_unchanged(self):
        self.assertEqual(quick.match("dnd on")[1]["do"], "dnd")


if __name__ == "__main__":
    unittest.main()
