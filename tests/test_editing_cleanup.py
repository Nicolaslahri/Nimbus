"""editing/cleanup.py: filter planning, parsing, clip planning, every handler against FakePremiere, and (when ffmpeg
is installed) a real render that removes a 60 Hz hum."""
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest
import wave
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import NeedsApproval, SkillError, cleanup, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

STEREO_ASTATS = """[Parsed_astats_0 @ 0x1] Channel: 1
[Parsed_astats_0 @ 0x1] RMS level dB: -20.5
[Parsed_astats_0 @ 0x1] Channel: 2
[Parsed_astats_0 @ 0x1] RMS level dB: -inf
[Parsed_astats_0 @ 0x1] Overall
[Parsed_astats_0 @ 0x1] RMS level dB: -23.5
"""
MONO_ASTATS = """[Parsed_astats_1 @ 0x1] Channel: 1
[Parsed_astats_1 @ 0x1] RMS level dB: -40.8
"""


class Pure(unittest.TestCase):
    def test_level_words(self):
        self.assertEqual([cleanup.level_name(x) for x in ("lightly", "a bit", "strongly", "a lot", "heavy", None, "whatever")],
                         ["light", "light", "strong", "strong", "strong", "medium", "medium"])

    def test_make_opts(self):
        o = cleanup.make_opts("voice")
        self.assertEqual((o.denoise, o.hum, o.declick, o.lowcut), ("medium", "auto", True, 80))
        o = cleanup.make_opts("dialogue", denoise="strong", hum="60", lowcut="100 hz", engine="nlmeans")
        self.assertEqual((o.denoise, o.hum, o.lowcut, o.engine), ("strong", 60, 100.0, "nlmeans"))
        self.assertIsNone(cleanup.make_opts("noise", declick=None).hum)
        with self.assertRaises(SkillError):
            cleanup.make_opts()
        with self.assertRaises(SkillError):
            cleanup.make_opts("karaoke")
        with self.assertRaises(SkillError):
            cleanup.make_opts("hum", hum="75")
        with self.assertRaises(SkillError):
            cleanup.make_opts("lowcut", lowcut="5000")

    def test_hum_filters_stay_below_nyquist(self):
        self.assertEqual(cleanup.hum_filters(60), [f"bandreject=f={f}:width_type=q:w=30" for f in (60, 120, 180, 240)])
        self.assertEqual(len(cleanup.hum_filters(60, harmonics=10, rate=400)), 2)    # 60, 120 under 180 Hz

    def test_chain_order_and_content(self):
        o = cleanup.make_opts("voice", deess=True, dereverb=True)
        f, said = cleanup.build_chain(o, 50, -52.3)
        names = [x.split("=")[0] for x in f]
        self.assertEqual(names, ["highpass", "bandreject", "bandreject", "bandreject", "bandreject", "adeclick", "afftdn", "agate", "deesser"])
        self.assertIn("afftdn=nr=14:nf=-52.3:tn=1", f)
        self.assertTrue(any("50 Hz hum" in s for s in said))
        # no hum found: no notches, and nothing else is lost
        f2, _ = cleanup.build_chain(cleanup.make_opts("voice"), None, None)
        self.assertNotIn("bandreject", " ".join(f2))
        self.assertIn("afftdn=nr=14:nf=-45:tn=1", f2)
        # hum only and nothing found: no filters at all
        self.assertEqual(cleanup.build_chain(cleanup.make_opts("hum"), None)[0], [])

    def test_engines_and_levels(self):
        f, _ = cleanup.build_chain(cleanup.make_opts("noise", denoise="strong", engine="nlmeans"))
        self.assertTrue(f[0].startswith("anlmdn=s=0.3"))
        f, _ = cleanup.build_chain(cleanup.make_opts("noise", denoise="light"), floor_db=-90)
        self.assertEqual(f[0], "afftdn=nr=8:nf=-80:tn=1")        # floor clamped into afftdn's range
        f, _ = cleanup.build_chain(cleanup.make_opts("noise"), floor_db=-20)
        self.assertEqual(f[0], "afftdn=nr=14:nf=-30:tn=1")       # a loud 'floor' is never trusted

    def test_hum_choice(self):
        self.assertEqual(cleanup.choose_hum({50: 2.0, 60: 21.0}), 60)
        self.assertEqual(cleanup.choose_hum({50: 12.0, 60: 9.0}), 50)
        self.assertIsNone(cleanup.choose_hum({50: 3.0, 60: 7.9}))
        self.assertAlmostEqual(cleanup.band_excess(-30, [-50, -54]), 22.0)

    def test_astats_parsing(self):
        self.assertEqual(cleanup.parse_rms(STEREO_ASTATS), -23.5)
        self.assertEqual(cleanup.parse_rms(MONO_ASTATS), -40.8)
        self.assertIsNone(cleanup.parse_rms("nothing here"))

    def test_noise_floor(self):
        vals = [-60.0] * 3 + [-30.0] * 20 + [-200.0 + 80] * 0
        self.assertEqual(cleanup.noise_floor(vals), -60.0)
        self.assertIsNone(cleanup.noise_floor([-30, -31]))
        self.assertIsNone(cleanup.noise_floor([-30.0, -29.0, -31.0, -30.5, -29.5, -30.2]))    # no pauses: no floor
        self.assertEqual(cleanup.parse_windows("frame:0\nlavfi.astats.Overall.RMS_level=-31.5\nlavfi.astats.Overall.RMS_level=-inf"),
                         [-31.5, -120.0])

    def test_file_names(self):
        n = cleanup.clean_filename("My Voice: take 1", "abc123")
        self.assertEqual(n, "My_Voice_take_1__nimbus-clean-abc123.wav")
        k1 = cleanup.render_key("/a.wav", 1.0, 5.0, ["x"])
        self.assertEqual(k1, cleanup.render_key("/a.wav", 1.0, 5.0, ["x"]))
        self.assertNotEqual(k1, cleanup.render_key("/a.wav", 1.0, 5.0, ["y"]))

    def test_plan_clips_skips_with_reasons(self):
        good = {"name": "Voice", "start": 0, "end": 5, "inPoint": 2.0, "outPoint": 7.0, "mediaPath": "/m/v.wav", "enabled": True, "speed": 1.0}
        clips = [good, dict(good, name="Fast", speed=2.0), dict(good, name="Nest", mediaPath=""),
                 dict(good, name="Off", enabled=False), dict(good, name="Retimed", outPoint=9.0),
                 dict(good, name="x__nimbus-clean-1.wav"), dict(good, name="Tiny", end=0.02, outPoint=2.02)]
        plans, notes = cleanup.plan_clips(clips, 30.0)
        self.assertEqual([p.clip["name"] for p in plans], ["Voice"])
        self.assertEqual((plans[0].start, plans[0].dur), (2.0, 5.0))
        self.assertEqual(len(notes), 6)
        self.assertTrue(any("speed" in n for n in notes) and any("nested" in n for n in notes))

    def test_cleaned_pairs_finds_original_by_name_and_range(self):
        tl = make_timeline(audio=[[{"name": "Voice.wav", "start": 0, "end": 5, "enabled": False},
                                   {"name": "Other.wav", "start": 5, "end": 9}],
                                  [{"name": "Voice__nimbus-clean-abc.wav", "start": 0, "end": 5},
                                   {"name": "Ghost__nimbus-clean-def.wav", "start": 5, "end": 9}]])
        pairs = cleanup.cleaned_pairs(tl["tracks"]["audio"], 30.0)
        self.assertEqual(len(pairs), 2)
        self.assertEqual(pairs[0][1]["name"], "Voice.wav")
        self.assertIsNone(pairs[1][1])

    def test_advice(self):
        r = cleanup.Report("v", hum=60, hum_excess={60: 18.0}, floor=-35, level=-20, rumble_db=-5, sibilance_db=-8, click_pct=2.0)
        text = " | ".join(cleanup.advise(r))
        for word in ("60 Hz", "denoise", "low cut", "de-ess", "clicks"):
            self.assertIn(word, text)
        clean = cleanup.Report("v", floor=-70, level=-20, rumble_db=-30, sibilance_db=-25, click_pct=0.0)
        self.assertEqual(len(cleanup.advise(clean)), 1)      # just "quiet background"


class Commands(unittest.TestCase):
    def test_phrases_route_with_slots(self):
        cases = {
            "clean up the audio": ("cleanup_voice", {}),
            "clean up all the audio": ("cleanup_voice", {"whole": "all "}),
            "remove the background noise": ("cleanup_denoise", {}),
            "denoise this lightly": ("cleanup_denoise", {"amount": "lightly"}),
            "remove the 60 hz hum": ("cleanup_hum", {"hz": "60"}),
            "get rid of the buzz": ("cleanup_hum", {}),
            "remove the mouth clicks": ("cleanup_declick", {}),
            "de-ess this": ("cleanup_deess", {}),
            "low cut at 120 hz": ("cleanup_lowcut", {"hz": "120"}),
            "reduce the echo": ("cleanup_dereverb", {}),
            "apply the denoise effect": ("cleanup_native_fx", {"fx": "denoise"}),
            "revert the audio cleanup": ("cleanup_revert", {}),
            "restore the original audio": ("cleanup_revert", {}),
            "what's wrong with this audio": ("cleanup_check", {}),
        }
        for text, (name, slots) in cases.items():
            got = match(text)
            self.assertIsNotNone(got, text)
            self.assertEqual((got[0].name, got[1]), (name, slots), text)

    def test_tools_registered(self):
        from editing import TOOLS
        for t in ("cleanup_audio", "cleanup_native", "cleanup_revert", "cleanup_analyze"):
            self.assertIn(t, TOOLS)


class Fixture:
    """A fake Premiere plus stand-ins for ffmpeg: measurements are fixed, 'rendering' just names a file."""

    def __init__(self, clips=None, selected=("Voice",), **kw):
        clips = clips or [{"name": "Voice", "start": 0.0, "end": 5.0, "inPoint": 2.0, "outPoint": 7.0, "mediaPath": "/m/voice.wav"},
                          {"name": "Music", "start": 5.0, "end": 9.0, "inPoint": 0.0, "outPoint": 4.0, "mediaPath": "/m/music.wav"}]
        self.fake = FakePremiere(make_timeline(video=[], audio=[clips], selected=selected))
        self.rendered, self.hum, self.floor = [], kw.get("hum", 60), kw.get("floor", -50.0)
        self.place_rows = kw.get("place_rows")
        self.fake.on("nimbusCleanupPlace", self.place).on("nimbusCleanupRevert", self.revert).on("nimbusCleanupNative", self.native)
        self.patches = [mock.patch.object(cleanup, "detect_hum", lambda *a, **k: (self.hum, {50: 1.0, 60: 20.0})),
                        mock.patch.object(cleanup, "measure_floor", lambda *a, **k: self.floor),
                        mock.patch.object(cleanup, "render_clip", self.render)]
        for p in self.patches:
            p.start()

    def close(self):
        for p in self.patches:
            p.stop()

    def render(self, plan, filters, stopped=None):
        self.rendered.append((plan, filters))
        return f"/cache/{plan.clip['name']}__nimbus-clean-x.wav"

    def place(self, a):
        ops = json.loads(a["opsJson"])
        self.placed = ops
        rows = self.place_rows or [{"t": o["t"], "c": o["c"], "ok": True, "verified": True, "originalMuted": True, "track": 1,
                                    "trackName": "Clean A1", "warnings": []} for o in ops]
        return {"results": rows, "undoSteps": 1 + 3 * len(ops)}

    def revert(self, a):
        self.reverted = json.loads(a["opsJson"])
        return {"results": [{"name": o["clean"]["name"], "ok": True, "verified": True} for o in self.reverted], "undoSteps": 2 * len(self.reverted)}

    def native(self, a):
        self.native_ops = json.loads(a["opsJson"])
        return {"results": [{"ok": True, "verified": True, "effect": o["candidates"][0], "paramsSet": {k: float(v) for k, v in o["params"].items()},
                             "paramsMissing": []} for o in self.native_ops], "undoSteps": 2}


class Handlers(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.ctx = self.fx.fake.context()

    def tearDown(self):
        self.fx.close()

    def test_voice_cleanup_places_one_clip_and_reports(self):
        msg = run_command(*match("clean up the audio"), ctx=self.ctx)
        self.assertEqual(len(self.fx.rendered), 1)
        plan, filters = self.fx.rendered[0]
        self.assertEqual((plan.start, plan.dur), (2.0, 5.0))
        self.assertTrue(any(f.startswith("bandreject=f=60") for f in filters))
        self.assertIn("afftdn=nr=14:nf=-50:tn=1", filters)
        self.assertEqual(self.fx.placed[0]["path"], "/cache/Voice__nimbus-clean-x.wav")
        self.assertEqual((self.fx.placed[0]["start"], self.fx.placed[0]["end"]), (0.0, 5.0))
        self.assertIn("Cleaned Voice", msg)
        self.assertIn("60 Hz hum", msg)
        self.assertIn("Clean A1", msg)
        self.assertIn("confirmed in Premiere", msg)
        self.assertEqual(len(self.fx.fake.called("nimbusCleanupPlace")), 1)

    def test_undo_steps_reach_history(self):
        from editing import HISTORY
        before = len(HISTORY.items)
        run_command(*match("remove the noise"), ctx=self.ctx)
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "Clean audio")
        self.assertEqual(HISTORY.items[-1][1], 4)
        HISTORY.pop()

    def test_no_hum_found_says_so_and_skips_notches(self):
        self.fx.hum = None
        msg = run_command(*match("clean up the audio"), ctx=self.ctx)
        self.assertNotIn("bandreject", " ".join(self.fx.rendered[0][1]))
        self.assertIn("No mains hum was found", msg)

    def test_hum_only_with_no_hum_is_a_clear_error(self):
        self.fx.hum = None
        with self.assertRaises(SkillError) as e:
            run_command(*match("remove the hum"), ctx=self.ctx)
        self.assertIn("no mains hum found", str(e.exception))
        self.assertEqual(self.fx.rendered, [])
        self.assertEqual(self.fx.fake.called("nimbusCleanupPlace"), [])

    def test_explicit_hum_frequency_skips_detection(self):
        with mock.patch.object(cleanup, "detect_hum", side_effect=AssertionError("must not listen")):
            run_command(*match("kill the 50 hz hum"), ctx=self.ctx)
        self.assertTrue(self.fx.rendered[0][1][0].startswith("bandreject=f=50"))

    def test_failed_placement_is_reported_not_claimed(self):
        self.fx.place_rows = [{"t": 0, "c": 0, "ok": True, "verified": False, "error": "came out 3 s long"}]
        with self.assertRaises(SkillError) as e:
            run_command(*match("clean up the audio"), ctx=self.ctx)
        self.assertIn("3 s long", str(e.exception))

    def test_unmuted_original_is_flagged(self):
        self.fx.place_rows = [{"t": 0, "c": 0, "ok": True, "verified": True, "originalMuted": False, "trackName": "Clean A1", "warnings": ["its volume keyframes were not copied"]}]
        msg = run_command(*match("clean up the audio"), ctx=self.ctx)
        self.assertIn("would not mute the original", msg)
        self.assertIn("keyframes", msg)
        self.assertNotIn("with the original muted", msg)      # the headline must not claim what Premiere refused
        self.assertIn("not every original could be muted", msg)

    def test_render_failure_for_one_clip_keeps_the_rest(self):
        fx = Fixture(selected=("Voice", "Music"))
        try:
            def render(plan, filters, stopped=None):
                if plan.clip["name"] == "Music":
                    raise SkillError("the media file is missing: music.wav")
                return "/cache/v.wav"
            with mock.patch.object(cleanup, "render_clip", render):
                msg = run_command(*match("clean up the audio"), ctx=fx.fake.context())
            self.assertEqual([o["name"] for o in fx.placed], ["Voice"])
            self.assertIn("music.wav", msg)
        finally:
            fx.close()

    def test_skips_clip_with_speed_change_and_already_cleaned(self):
        fx = Fixture(clips=[{"name": "Fast", "start": 0.0, "end": 2.0, "inPoint": 0.0, "outPoint": 4.0, "speed": 2.0, "mediaPath": "/m/f.wav"}], selected=("Fast",))
        try:
            with self.assertRaises(SkillError) as e:
                run_command(*match("clean up the audio"), ctx=fx.fake.context())
            self.assertIn("speed change", str(e.exception))
        finally:
            fx.close()
        both = [[{"name": "Voice", "start": 0.0, "end": 5.0, "inPoint": 0.0, "outPoint": 5.0, "enabled": False, "mediaPath": "/m/v.wav", "selected": True}],
                [{"name": "Voice__nimbus-clean-x.wav", "start": 0.0, "end": 5.0, "inPoint": 0.0, "outPoint": 5.0, "mediaPath": "/cache/x.wav"}]]
        f2 = FakePremiere(make_timeline(audio=both))
        ctx = f2.context()
        with self.assertRaises(SkillError) as e:
            cleanup.clean_audio(ctx, cleanup.make_opts("voice"), track="A1")
        self.assertIn("already cleaned", str(e.exception))

    def test_many_clips_need_approval_then_run(self):
        clips = [{"name": f"C{i}", "start": float(i * 5), "end": float(i * 5 + 5), "inPoint": 0.0, "outPoint": 5.0, "mediaPath": f"/m/{i}.wav"} for i in range(8)]
        fx = Fixture(clips=clips)
        try:
            with self.assertRaises(NeedsApproval) as e:
                cleanup.clean_audio(fx.fake.context(), cleanup.make_opts("voice"), track="A1")
            self.assertIn("8 audio clips", e.exception.summary)
            self.assertEqual(fx.rendered, [])
            msg = cleanup.clean_audio(fx.fake.context(approved=True), cleanup.make_opts("voice"), track="A1")
            self.assertEqual(len(fx.rendered), 8)
            self.assertIn("Cleaned 8 clips", msg)
        finally:
            fx.close()

    def test_locked_track_is_left_alone(self):
        self.fx.fake.timeline["tracks"]["audio"][0]["locked"] = True
        with self.assertRaises(SkillError) as e:
            run_command(*match("clean up the audio"), ctx=self.fx.fake.context())
        self.assertIn("locked", str(e.exception))

    def test_tool_with_options(self):
        msg = run_tool("cleanup_audio", {"denoise": "strong", "declick": True, "engine": "nlmeans", "bogus": 1}, ctx=self.fx.fake.context())
        self.assertTrue(self.fx.rendered[0][1][0].startswith("adeclick"))
        self.assertTrue(self.fx.rendered[0][1][1].startswith("anlmdn"))
        self.assertIn("strong noise reduction", msg)
        with self.assertRaises(SkillError):
            run_tool("cleanup_audio", {}, ctx=self.fx.fake.context())

    def test_revert(self):
        both = [[{"name": "Voice.wav", "start": 0.0, "end": 5.0, "enabled": False, "mediaPath": "/m/v.wav"}],
                [{"name": "Voice__nimbus-clean-x.wav", "start": 0.0, "end": 5.0, "mediaPath": "/cache/x.wav", "selected": True}]]
        fx = Fixture(clips=[{"name": "z", "start": 0.0, "end": 1.0, "inPoint": 0.0, "outPoint": 1.0}])
        try:
            fx.fake.timeline = make_timeline(audio=both)
            msg = run_command(*match("revert the audio cleanup"), ctx=fx.fake.context())
            self.assertEqual(fx.reverted[0]["orig"]["name"], "Voice.wav")
            self.assertEqual(fx.reverted[0]["clean"]["t"], 1)
            self.assertIn("Reverted 1 clip", msg)
            fx.fake.timeline = make_timeline(audio=[[{"name": "Plain", "start": 0.0, "end": 5.0}]])
            with self.assertRaises(SkillError):
                run_command(*match("revert the audio cleanup"), ctx=fx.fake.context())
        finally:
            fx.close()

    def test_native_effect(self):
        msg = run_command(*match("add the dehum effect"), ctx=self.ctx)
        op = self.fx.native_ops[0]
        self.assertEqual((op["candidates"], op["params"]), (["DeHum"], {"Frequency": 50}))
        self.assertIn("Added DeHum (Frequency 50)", msg)
        msg = run_tool("cleanup_native", {"effect": "denoise", "amount": "strong"}, ctx=self.fx.fake.context())
        self.assertEqual(self.fx.native_ops[0]["params"], {"Amount": 80})
        self.assertIn("DeNoise", msg)
        with self.assertRaises(SkillError):
            run_tool("cleanup_native", {"effect": "reverb"}, ctx=self.fx.fake.context())

    def test_native_reports_missing_parameter(self):
        self.fx.fake.on("nimbusCleanupNative", {"results": [{"ok": True, "verified": True, "effect": "DeNoise", "paramsSet": {}, "paramsMissing": ["Amount"]}], "undoSteps": 1})
        msg = run_tool("cleanup_native", {"effect": "denoise", "amount": "light"}, ctx=self.fx.fake.context())
        self.assertIn("no 'Amount' control", msg)

    def test_analyze_reports_findings(self):
        rep = cleanup.Report("Voice", hum=60, hum_excess={50: 1, 60: 20}, floor=-35, level=-20)
        with mock.patch.object(cleanup, "analyze_plan", lambda p, stopped=None: rep):
            msg = run_command(*match("check the audio"), ctx=self.ctx)
        self.assertIn("60 Hz mains hum", msg)
        self.assertEqual(self.fx.fake.called("nimbusCleanupPlace"), [])    # analysis changes nothing


class TempWav:
    def __enter__(self):
        self.dir = tempfile.mkdtemp()
        return self.dir

    def __exit__(self, *a):
        shutil.rmtree(self.dir, ignore_errors=True)


def make_hum_wav(path, seconds=3.0, rate=48000):
    """A 440 Hz tone with a loud 60 Hz hum and its 120 Hz harmonic underneath, plus a little noise."""
    import random
    rnd = random.Random(7)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(seconds * rate)):
            t = i / rate
            v = 0.2 * math.sin(2 * math.pi * 440 * t) + 0.15 * math.sin(2 * math.pi * 60 * t) + 0.07 * math.sin(2 * math.pi * 120 * t) + rnd.uniform(-0.01, 0.01)
            frames += struct.pack("<h", int(max(-1, min(1, v)) * 32767))
        w.writeframes(bytes(frames))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealFfmpeg(unittest.TestCase):
    def test_hum_is_detected_and_removed(self):
        with TempWav() as d, mock.patch.object(cleanup, "cache_dir", lambda: d):
            src = os.path.join(d, "hum.wav")
            make_hum_wav(src)
            hz, excess = cleanup.detect_hum(src, 0.0, 3.0)
            self.assertEqual(hz, 60, excess)
            before = cleanup.band_rms(src, 0.0, 3.0, 60)
            plan = cleanup.Plan({"name": "hum"}, 0.5, 2.0, src)
            filters, _ = cleanup.build_chain(cleanup.make_opts("voice"), hz, cleanup.measure_floor(src, 0.5, 2.0))
            out = cleanup.render_clip(plan, filters)
            self.assertTrue(os.path.basename(out).endswith(".wav") and cleanup.MARK in out)
            self.assertAlmostEqual(cleanup.wav_seconds(out), 2.0, delta=0.05)
            after = cleanup.band_rms(out, 0.0, 2.0, 60)
            self.assertLess(after, before - 20, (before, after))            # hum gone
            tone = cleanup.band_rms(out, 0.0, 2.0, 440, q=5)
            self.assertGreater(tone, -30)                                    # the voice-range tone survives
            self.assertEqual(cleanup.render_clip(plan, filters), out)        # second call reuses the file

    def test_no_hum_in_a_clean_tone(self):
        with TempWav() as d:
            src = os.path.join(d, "tone.wav")
            r = os.system(f'ffmpeg -hide_banner -loglevel error -y -f lavfi -i "sine=f=440:d=2" "{src}"')
            self.assertEqual(r, 0)
            self.assertIsNone(cleanup.detect_hum(src, 0.0, 2.0)[0])


if __name__ == "__main__":
    unittest.main()
