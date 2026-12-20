import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import tempfile
import time
import unittest
from unittest import mock

import clipthat
import quick
from tests.winpaths import assert_mode  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "Clips")
        self.cfgdir = os.path.join(self.tmp.name, "cfg")
        for p in (mock.patch.object(quick, "STATE", os.path.join(self.tmp.name, "state")),
                  mock.patch.object(quick, "CONFIG_DIR", self.cfgdir)):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = {"dir": self.root, "seconds": 60, "backend": "auto", "obs": {}}

    def raw(self, name="replay.mkv", data=b"video"):
        p = os.path.join(self.tmp.name, name)
        open(p, "wb").write(data)
        return p


class Naming(Base):
    def test_safe_name(self):
        self.assertEqual(clipthat.safe_name('Boss: "Hades" / final?'), "Boss Hades final")
        self.assertEqual(clipthat.safe_name("..."), "Clip")
        self.assertEqual(clipthat.safe_name("CON"), "Clip")
        self.assertLessEqual(len(clipthat.safe_name("word " * 40)), 60)

    def test_basename_has_timestamp_and_title(self):
        when = time.mktime((2026, 12, 19, 21, 5, 9, 0, 0, -1))
        self.assertEqual(clipthat.clip_basename(when, "Triple kill", ".mkv"), "2026-12-19 21-05-09 - Triple kill.mkv")
        self.assertEqual(clipthat.clip_basename(when, "", ".mp4"), "2026-12-19 21-05-09.mp4")

    def test_unique_path(self):
        a = self.raw("a.mkv")
        self.assertEqual(clipthat.unique_path(a), os.path.join(self.tmp.name, "a (2).mkv"))

    def test_heuristic_title(self):
        t = clipthat.heuristic_title(["oh no the boss is stunned", "boss boss almost dead", "yeah"])
        self.assertIn("Boss", t.split())
        self.assertNotIn("The", t.split())
        self.assertEqual(clipthat.heuristic_title(["um the a"]), "")

    def test_ai_title_and_fallback(self):
        lines = [(1.0, "that was insane"), (2.0, "he never saw me")]
        self.assertEqual(clipthat.make_title(lines, lambda p: '"Title: Sneaky Win"\nextra'), "Sneaky Win")
        asked = []
        clipthat.make_title(lines, lambda p: asked.append(p) or "x", game="Hades")
        self.assertIn("Hades", asked[0])
        self.assertIn("he never saw me", asked[0])
        def boom(p):
            raise RuntimeError("model down")
        self.assertTrue(clipthat.make_title(lines, boom))
        self.assertEqual(clipthat.make_title([], lambda p: "x"), "")


class Games(Base):
    def test_steam_cmdline_and_manifest_name(self):
        c = "/home/u/.local/share/Steam/steamapps/common/Hades/Hades.exe SteamAppId=1145360"
        self.assertEqual(clipthat.game_from_cmdline(c, {"1145360": "Hades"}), ("Hades", "1145360"))
        self.assertEqual(clipthat.game_from_cmdline(c), ("Hades", "1145360"))
        self.assertEqual(clipthat.game_from_cmdline("x steam_app_620"), ("Steam 620", "620"))
        self.assertEqual(clipthat.game_from_cmdline(r"C:\Program Files (x86)\Steam\steamapps\common\Celeste\Celeste.exe"),
                         ("Celeste", ""))
        self.assertIsNone(clipthat.game_from_cmdline("/usr/bin/firefox"))

    def test_detect_game(self):
        procs = ["/usr/bin/steamwebhelper -steamapps/common x", "/usr/bin/bash",
                 "wine /steamapps/common/Portal 2/portal2.exe SteamAppId=620"]
        self.assertEqual(clipthat.detect_game(procs, None, {"620": "Portal 2"}), "Portal 2")
        self.assertEqual(clipthat.detect_game([], {"app": "steam_app_730"}, {"730": "Counter-Strike 2"}), "Counter-Strike 2")
        self.assertEqual(clipthat.detect_game([], {"app": "Minecraft"}, {}), "Minecraft")
        self.assertEqual(clipthat.detect_game([], {"app": "firefox"}, {}), "Unsorted")
        self.assertEqual(clipthat.detect_game([], None, {}), "Unsorted")

    def test_read_steam_manifests(self):
        d = os.path.join(self.tmp.name, "steamapps")
        os.makedirs(d)
        open(os.path.join(d, "appmanifest_620.acf"), "w").write('"AppState"\n{\n\t"appid"\t\t"620"\n\t"name"\t\t"Portal 2"\n}')
        self.assertEqual(clipthat.read_steam_names([d]), {"620": "Portal 2"})


class Filing(Base):
    def test_file_into_game_folder(self):
        when = time.mktime((2026, 12, 19, 21, 5, 9, 0, 0, -1))
        src = self.raw()
        dest = clipthat.file_clip(src, "Half-Life: Alyx", "Headcrab jump", self.root, when)
        self.assertEqual(dest, os.path.join(self.root, "Half-Life Alyx", "2026-12-19 21-05-09 - Headcrab jump.mkv"))
        self.assertTrue(os.path.exists(dest))
        self.assertFalse(os.path.exists(src))
        again = clipthat.file_clip(self.raw(), "Half-Life: Alyx", "Headcrab jump", self.root, when)
        self.assertNotEqual(again, dest)
        with self.assertRaises(clipthat.ClipError):
            clipthat.file_clip(os.path.join(self.tmp.name, "missing.mkv"), "G", "t", self.root)

    def test_chapters_and_marker_files(self):
        end = 1000.0
        lines = [(950.0, "start here"), (955.0, "too close"), (975.0, "second beat"), (1010.0, "after the clip")]
        ch = clipthat.chapters_for("My title", lines, end, 60)
        self.assertEqual(ch[0], (0.0, "My title"))
        self.assertEqual([c[1] for c in ch], ["My title", "start here", "second beat"])
        self.assertEqual(ch[1][0], 10.0)
        clip = self.raw("c.mkv")
        txt = clipthat.write_markers(clip, ch)
        self.assertEqual(open(txt).read().splitlines(), ["00:00 My title", "00:10 start here", "00:35 second beat"])
        self.assertEqual(json.load(open(self.tmp.name + "/c.markers.json"))[2]["label"], "second beat")

    def test_rename_moves_sidecars(self):
        when = time.mktime((2026, 12, 19, 21, 5, 9, 0, 0, -1))
        p = clipthat.file_clip(self.raw(), "G", "old", self.root, when)
        clipthat.write_markers(p, [(0.0, "old")])
        new = clipthat.rename_with_title(p, "New Name", when)
        self.assertTrue(new.endswith("- New Name.mkv"))
        self.assertTrue(os.path.exists(new))
        self.assertTrue(os.path.exists(new[:-4] + ".chapters.txt"))
        self.assertFalse(os.path.exists(p))
        self.assertFalse(os.path.exists(p[:-4] + ".chapters.txt"))

    def test_delete_needs_confirm_and_stays_inside_root(self):
        p = clipthat.file_clip(self.raw(), "G", "t", self.root, 1.0)
        clipthat.write_markers(p, [(0.0, "t")])
        with self.assertRaises(clipthat.ClipError):
            clipthat.delete_clip(p, self.root)
        self.assertTrue(os.path.exists(p))
        outside = self.raw("outside.mkv")
        with self.assertRaises(clipthat.ClipError):
            clipthat.delete_clip(outside, self.root, True)
        self.assertTrue(os.path.exists(outside))
        with self.assertRaises(clipthat.ClipError):
            clipthat.delete_clip(self.root, self.root, True)
        trashed = clipthat.delete_clip(p, self.root, True)
        self.assertFalse(os.path.exists(p))
        self.assertTrue(os.path.exists(trashed))
        self.assertIn(".trash", trashed)
        self.assertFalse(os.path.exists(p[:-4] + ".chapters.txt"))


class Pipeline(Base):
    def test_clip_that_saves_titles_and_files(self):
        now = time.mktime((2026, 12, 19, 21, 5, 9, 0, 0, -1))
        tr = clipthat.Transcript()
        tr.note("nobody saw that coming", now - 30)
        tr.note("what a clutch", now - 10)
        tr.note("old news", now - 400)
        src = self.raw()
        calls = []
        res = clipthat.clip_that(60, self.cfg, window={"app": "steam_app_620"}, now=now, backend="obs", transcript=tr,
                                 save=lambda b, s, c: calls.append((b, s)) or src)
        self.assertEqual(calls, [("obs", 60)])
        self.assertTrue(res["path"].startswith(os.path.join(self.root, "Steam 620") + os.sep) or "Portal" in res["path"])
        self.assertTrue(os.path.exists(res["path"]))
        self.assertTrue(os.path.exists(res["path"][:-4] + ".chapters.txt"))
        self.assertNotIn("old", res["title"].lower())
        self.assertEqual(clipthat.last_clip()["path"], res["path"])

    def test_retitle_updates_index_and_files(self):
        now = 1_800_000_000.0
        tr = clipthat.Transcript()
        tr.note("sneaky stealth takedown", now - 5)
        src = self.raw()
        res = clipthat.clip_that(30, self.cfg, window=None, now=now, backend="gsr", transcript=tr, save=lambda *a: src)
        better = clipthat.retitle(res, lambda p: "Silent Takedown")
        self.assertIn("Silent Takedown", better["path"])
        self.assertTrue(os.path.exists(better["path"]))
        self.assertFalse(os.path.exists(res["path"]))
        self.assertEqual(clipthat.last_clip()["path"], better["path"])
        self.assertEqual(open(better["path"][:-4] + ".chapters.txt").read().splitlines()[0], "00:00 Silent Takedown")

    def test_no_backend_is_an_error_not_a_crash(self):
        with mock.patch.object(clipthat, "choose_backend", return_value="none"):
            with self.assertRaises(clipthat.ClipError):
                clipthat.clip_that(10, self.cfg)

    def test_marker_on_last_clip(self):
        res = clipthat.clip_that(30, self.cfg, now=1_800_000_000.0, backend="obs", transcript=clipthat.Transcript(),
                                 save=lambda *a: self.raw())
        txt = clipthat.add_marker("Ace", at=12)
        self.assertIn("00:12 Ace", open(txt).read())

    def test_speech_ring_skips_the_clip_command(self):
        tr = clipthat.TRANSCRIPT
        tr.lines.clear()
        clipthat.note_speech("Nimbus, clip that")
        clipthat.note_speech("clip it")
        clipthat.note_speech("what a play")
        self.assertEqual([s for _, s in tr.lines], ["what a play"])
        tr.lines.clear()


class Backends(Base):
    def test_obs_auth_matches_spec(self):
        import base64, hashlib
        secret = base64.b64encode(hashlib.sha256(b"pwsalt").digest()).decode()
        want = base64.b64encode(hashlib.sha256((secret + "chal").encode()).digest()).decode()
        self.assertEqual(clipthat.obs_auth("pw", "salt", "chal"), want)

    def test_obs_save_waits_for_file(self):
        saved = self.raw("obs.mkv")
        seen = []

        class Fake:
            def __init__(self, *a):
                pass
            def request(self, kind, data=None):
                seen.append(kind)
                return {"GetReplayBufferStatus": {"outputActive": True},
                        "GetLastReplayBufferReplay": {"savedReplayPath": saved}}.get(kind, {})
            def close(self):
                pass
        self.assertEqual(clipthat.obs_save(self.cfg, connect=Fake), saved)
        self.assertEqual(seen, ["GetReplayBufferStatus", "SaveReplayBuffer", "GetLastReplayBufferReplay"])

    def test_obs_buffer_off_is_explained(self):
        class Fake:
            def __init__(self, *a):
                pass
            def request(self, kind, data=None):
                return {"outputActive": False}
            def close(self):
                pass
        with self.assertRaises(clipthat.ClipError) as e:
            clipthat.obs_save(self.cfg, connect=Fake)
        self.assertIn("replay buffer", str(e.exception))

    def test_obs_down_is_clip_error(self):
        def refuse(*a):
            raise ConnectionRefusedError()
        with self.assertRaises(clipthat.ClipError):
            clipthat.obs_save(self.cfg, connect=refuse)
        self.assertFalse(clipthat.obs_available(self.cfg, connect=refuse))

    def test_choose_backend_order_per_os(self):
        cfg = {"backend": "auto"}
        have = lambda *tools: (lambda t: t in tools)
        self.assertEqual(clipthat.choose_backend(cfg, have(), "linux", obs_ok=True), "obs")
        self.assertEqual(clipthat.choose_backend(cfg, have("gpu-screen-recorder", "ffmpeg"), "linux", obs_ok=False), "gsr")
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}):
            self.assertEqual(clipthat.choose_backend(cfg, have("ffmpeg"), "linux", obs_ok=False), "none")
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": ""}):
            self.assertEqual(clipthat.choose_backend(cfg, have("ffmpeg"), "linux", obs_ok=False), "ffmpeg")
        self.assertEqual(clipthat.choose_backend(cfg, have("ffmpeg"), "win", obs_ok=False), "ffmpeg")
        self.assertEqual(clipthat.choose_backend(cfg, have("ffmpeg", "gpu-screen-recorder"), "mac", obs_ok=False), "none")
        self.assertIn("OBS", clipthat.no_backend_message("mac"))
        self.assertEqual(clipthat.choose_backend({"backend": "ffmpeg"}, have(), "linux"), "ffmpeg")

    def test_commands(self):
        g = clipthat.gsr_command(45, "/x")
        self.assertEqual((g[0], g[g.index("-r") + 1], g[g.index("-o") + 1]), ("gpu-screen-recorder", "45", "/x"))
        w = clipthat.ffmpeg_command(60, "/x", "win")
        self.assertIn("gdigrab", w)
        self.assertIn("x11grab", clipthat.ffmpeg_command(60, "/x", "linux"))
        self.assertEqual(w[w.index("-segment_wrap") + 1], "8")

    def test_newest_segments(self):
        files = [(f"s{i}", 100.0 + i * 10) for i in range(10)]
        keep = clipthat.newest_segments(files, 30)
        self.assertEqual(keep, ["s6", "s7", "s8", "s9"])
        self.assertEqual(clipthat.newest_segments([], 30), [])

    def test_ffmpeg_save_joins_segments(self):
        d = clipthat.buffer_dir()
        os.makedirs(d)
        for i in range(4):
            p = os.path.join(d, f"seg00{i}.ts")
            open(p, "wb").write(b"x")
            os.utime(p, (100 + i * 10, 100 + i * 10))
        def fake_run(cmd, **kw):
            open(cmd[-1], "wb").write(b"joined")
            return mock.Mock(returncode=0)
        out = clipthat.ffmpeg_save(20, run=fake_run)
        self.assertTrue(out.endswith(".mkv"))
        lst = open(os.path.join(os.path.dirname(out), "concat.txt")).read()
        self.assertEqual(lst.count("seg00"), 3)
        self.assertNotIn("seg000", lst)

    def test_gsr_save_needs_running_buffer(self):
        with self.assertRaises(clipthat.ClipError):
            clipthat.gsr_save(30)

    @unittest.skipIf(os.name == "nt", "posix permissions")
    def test_obs_key_is_private(self):
        path = clipthat.save_obs_key("hunter2", self.cfg)
        assert_mode(self, path, 0o600)
        self.assertEqual(clipthat._obs_password(self.cfg), "hunter2")


class Premiere(Base):
    def test_send_last_clip_imports_into_bin(self):
        res = clipthat.clip_that(30, self.cfg, now=1_800_000_000.0, backend="obs", transcript=clipthat.Transcript(),
                                 save=lambda *a: self.raw())
        call = mock.Mock()
        self.assertEqual(clipthat.send_to_premiere(call=call), res["path"])
        fn, args = call.call_args.args
        self.assertEqual(fn, "importFiles")
        self.assertEqual(args["filePaths"], [res["path"]])

    def test_no_clip_yet(self):
        with self.assertRaises(clipthat.ClipError):
            clipthat.send_to_premiere(call=mock.Mock())

    def test_premiere_down_is_clip_error(self):
        self.raw()
        p = clipthat.file_clip(self.raw("b.mkv"), "G", "t", self.root, 1.0)
        with self.assertRaises(clipthat.ClipError):
            clipthat.send_to_premiere(p, call=mock.Mock(side_effect=RuntimeError("not running")))


class Voice(Base):
    def test_phrases_route_to_clip_that(self):
        for phrase, what in [("clip that", "save"), ("Nimbus, clip that!", "save"), ("save that clip", "save"),
                             ("send the last clip to my Premiere project", "premiere"),
                             ("send last clip to premiere", "premiere"), ("start the clip buffer", "start"),
                             ("turn off the clip buffer", "stop"), ("mark that as ace", "marker")]:
            m = quick.match(phrase)
            self.assertIsNotNone(m, phrase)
            self.assertEqual((m[1]["do"], m[1]["what"]), ("clip_that", what), phrase)
        self.assertEqual(quick.match("clip the last 2 minutes")[1]["secs"], 120)
        self.assertEqual(quick.match("clip the last 30 seconds")[1]["secs"], 30)
        self.assertIsNone(quick.match("clip the wallpaper to my notes"))

    def test_fast_path_reaches_it(self):
        import nimbusd
        with mock.patch.object(nimbusd, "media_window", return_value={"app": "Hades"}):
            got = nimbusd.fast_path("clip that", mock.Mock(up=False))
        self.assertEqual(got[1][0]["args"]["do"], "clip_that")

    def test_run_emits_clip_card(self):
        emitted = []
        src = self.raw()
        with mock.patch.object(clipthat, "config", return_value=self.cfg), \
             mock.patch.object(clipthat, "choose_backend", return_value="obs"), \
             mock.patch.object(clipthat, "obs_save", return_value=src), \
             mock.patch.object(clipthat, "detect_game", return_value="Hades"), \
             mock.patch.object(clipthat, "TITLER", None):
            r = quick.run({"do": "clip_that", "what": "save"}, lambda ev, d: emitted.append((ev, d)))
        card = [d for ev, d in emitted if ev == "card"][0]
        self.assertEqual((card["type"], card["game"]), ("clip", "Hades"))
        self.assertTrue(os.path.exists(card["path"]))
        self.assertIn("Hades", r)

    def test_card_delete_requires_confirm(self):
        p = clipthat.file_clip(self.raw(), "G", "t", self.root, 1.0)
        out = []
        emit = lambda ev, d: out.append((ev, d))
        with mock.patch.object(clipthat, "config", return_value=self.cfg):
            quick.card_action("clip_delete", {"path": p}, emit)
            self.assertTrue(os.path.exists(p))
            quick.card_action("clip_delete", {"path": p, "confirm": True}, emit)
        self.assertFalse(os.path.exists(p))
        self.assertEqual(out[-2][1]["type"], "cancelled")


if __name__ == "__main__":
    unittest.main()
