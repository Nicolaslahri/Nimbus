import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import titles as T  # noqa: E402
from editing.core import HISTORY, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def have_render_stack():
    try:
        import PIL  # noqa: F401
        import video
        video.ffmpeg_path()
        return True
    except Exception:  # noqa: BLE001
        return False


def rig(video=None, playhead=10.0, selected=(), fps=30.0, text="", **kw):
    video = video if video is not None else [[("Cam", 0, 30)]]
    tl = make_timeline(video=video, audio=[[("Cam", 0, 30)]], playhead=playhead, selected=selected, fps=fps)
    fake = FakePremiere(timeline=tl)
    placed = []

    def place(a):
        placed.append(a)
        return {"trackIndex": a["track"], "clipIndex": 0, "name": a["label"], "start": a["start"],
                "end": a["start"] + a["seconds"], "imported": True, "addedTracks": 0, "undoSteps": 2, "verified": True}
    fake.on("nimbusTitlesPlace", place)
    return fake, fake.context(text=text), placed


class Pure(unittest.TestCase):
    def test_colors(self):
        self.assertEqual(T.parse_color("red"), (255, 59, 48))
        self.assertEqual(T.parse_color("#f80"), (255, 136, 0))
        self.assertEqual(T.parse_color("00ff00"), (0, 255, 0))
        self.assertEqual(T.parse_color("nonsense", (1, 2, 3)), (1, 2, 3))
        self.assertEqual(T.ink_on((255, 212, 0)), (0, 0, 0))
        self.assertEqual(T.ink_on((20, 20, 20)), (255, 255, 255))

    def test_easing_bounds(self):
        for f in (T.out_cubic, T.in_cubic):
            self.assertEqual((f(-1), f(0), f(1), f(5)), (0, 0, 1, 1))
        self.assertAlmostEqual(T.out_back(1), 1.0)
        self.assertGreater(max(T.out_back(i / 20) for i in range(21)), 1.05)   # overshoots

    def test_intro_outro_always_fit(self):
        a, b = T.intro_outro(4)
        self.assertEqual((a, b), (0.45, 0.35))
        a, b = T.intro_outro(0.5)
        self.assertLessEqual(a + b, 0.5 * 0.7 + 1e-9)

    def test_name_role(self):
        self.assertEqual(T.split_name_role("John Smith, CEO of Acme"), ("John Smith", "CEO of Acme"))
        self.assertEqual(T.split_name_role("Sam Cole - founder"), ("Sam Cole", "founder"))
        self.assertEqual(T.split_name_role("Just A Name"), ("Just A Name", ""))

    def test_wrap_words(self):
        self.assertEqual(T.wrap_words([40, 40, 40, 40], 10, 100), [[0, 1], [2, 3]])
        self.assertEqual(T.wrap_words([300, 20], 10, 100), [[0], [1]])          # a long word keeps its own line
        self.assertEqual(T.wrap_words([], 10, 100), [])

    def test_pick_track(self):
        def tr(*clips, locked=False):
            return {"clips": [{"start": s, "end": e} for s, e in clips], "locked": locked}
        self.assertEqual(T.pick_track([tr((0, 30))], 5, 9), 1)                    # new track above V1
        self.assertEqual(T.pick_track([tr((0, 30)), tr()], 5, 9), 1)              # V2 free
        self.assertEqual(T.pick_track([tr((0, 30)), tr((6, 8))], 5, 9), 2)        # V2 busy -> V3
        self.assertEqual(T.pick_track([tr((0, 30)), tr((20, 25)), tr()], 5, 9), 1)  # V2 busy elsewhere only
        self.assertEqual(T.pick_track([tr((0, 30)), tr(locked=True)], 5, 9), 2)   # locked is skipped
        self.assertEqual(T.pick_track([tr(), tr()], 5, 9), 0)                      # nothing under it: first track
        self.assertEqual(T.pick_track([], 0, 3), 0)
        self.assertEqual(T.pick_track([tr((0, 30))], 5, 9, preferred=1), 1)
        with self.assertRaises(SkillError):
            T.pick_track([tr((0, 30))], 5, 9, preferred=0)
        with self.assertRaises(SkillError):
            T.pick_track([tr((0, 30))], 5, 9, preferred=3)
        with self.assertRaises(SkillError):
            T.pick_track([tr(), tr(locked=True)], 5, 9, preferred=1)

    def test_rate_and_clock(self):
        self.assertEqual(T.rate_arg(29.97), "30000/1001")
        self.assertEqual(T.rate_arg(25), "25")
        self.assertEqual(T.clock(75), "1:15")
        self.assertEqual(T.clock(3725), "1:02:05")

    def test_placement_geometry(self):
        x, y = T.lower_third_origin(1920, 1080, 600, 150, "left")
        self.assertEqual((x, y), (134, 1080 - 108 - 150))
        self.assertEqual(T.lower_third_origin(1920, 1080, 600, 150, "center")[0], 660)
        self.assertEqual(T.lower_third_origin(1920, 1080, 600, 150, "right")[0], 1920 - 134 - 600)
        # vertical video keeps clear of the app buttons at the bottom
        self.assertLess(T.lower_third_origin(1080, 1920, 600, 150)[1], 1920 - round(1920 * 0.2) - 150 + 1)

    def test_layer_state(self):
        L = T.Layer(delay=0.1, dur=0.4, mode="fade", dx=-40)
        a0, ox0, *_ = T.layer_state(L, 0.0, 4, 0.35)
        self.assertEqual(a0, 0)
        self.assertEqual(ox0, -40)
        a, ox, *_ = T.layer_state(L, 2.0, 4, 0.35)
        self.assertEqual((a, ox), (1.0, 0.0))
        a_end, *_ = T.layer_state(L, 4.0, 4, 0.35)
        self.assertEqual(a_end, 0)
        pop = T.Layer(mode="pop", dur=0.4, s0=0.5)
        self.assertAlmostEqual(T.layer_state(pop, 2.0, 4, 0.3)[3], 1.0, places=2)
        self.assertLess(T.layer_state(pop, 0.0, 4, 0.3)[3], 0.55)
        wipe = T.Layer(mode="wipe_x", dur=0.4)
        self.assertEqual(T.layer_state(wipe, 2.0, 4, 0.3)[4], 1.0)
        self.assertEqual(T.layer_state(wipe, 0.0, 4, 0.3)[4], 0.0)

    def test_build_spec(self):
        s = T.build_spec("lower_third", " Ann ", "CEO")
        self.assertEqual((s.text, s.style, s.position, s.seconds), ("Ann", "clean", "left", 4.0))
        s = T.build_spec("text", "Hi")
        self.assertEqual((s.style, s.animation, s.position, s.seconds), ("impact", "pop", "center", 3.0))
        for bad in (dict(kind="text", text=""), dict(kind="text", text="x" * 200), dict(kind="text", text="a", style="neon"),
                    dict(kind="text", text="a", animation="spin"), dict(kind="lower_third", text="a", position="up"),
                    dict(kind="lower_third", text="a", style="loud")):
            with self.assertRaises(SkillError, msg=str(bad)):
                T.build_spec(**bad)

    def test_spec_key_changes_with_inputs(self):
        a = T.build_spec("text", "Hi")
        k = T.spec_key(a, 1920, 1080, 30, 90)
        self.assertEqual(k, T.spec_key(a, 1920, 1080, 30, 90))
        self.assertNotEqual(k, T.spec_key(a, 1080, 1920, 30, 90))
        self.assertNotEqual(k, T.spec_key(T.build_spec("text", "Hi", color="red"), 1920, 1080, 30, 90))
        self.assertEqual(T.file_slug("Hello, World!!"), "hello-world")

    def test_parse_at(self):
        self.assertIsNone(T.parse_at(None))
        self.assertIsNone(T.parse_at("playhead"))
        self.assertEqual(T.parse_at("clip"), "clip")
        self.assertEqual(T.parse_at("1:30"), 90.0)
        self.assertEqual(T.parse_at(12), 12.0)
        self.assertEqual(T.parse_at("5 seconds"), 5.0)
        with self.assertRaises(SkillError):
            T.parse_at("whenever")


class Commands(unittest.TestCase):
    def test_examples_route_here(self):
        for c in editing.COMMANDS:
            if c.module.endswith("titles"):
                for ex in c.examples:
                    self.assertIs(match(ex)[0], c, ex)

    def test_slots(self):
        c, s = match("add a lower third for John Smith, CEO for 6 seconds")
        self.assertEqual((c.name, s), ("titles_lower_third", {"text": "john smith, ceo", "secs": "6"}))
        c, s = match("add a typewriter title saying hello there")
        self.assertEqual((c.name, s["anim"], s["text"]), ("titles_text", "typewriter", "hello there"))
        self.assertIsNone(match("add a lower third"))
        self.assertIsNone(match("add a title"))


class Handlers(unittest.TestCase):
    def setUp(self):
        self.render = mock.patch.object(T, "render_overlay", side_effect=lambda spec, w, h, fps, frames, **k: f"/tmp/{spec.kind}-{frames}.mov")
        self.render_mock = self.render.start()
        HISTORY.items.clear()

    def tearDown(self):
        self.render.stop()

    def test_lower_third_at_playhead(self):
        fake, ctx, placed = rig(text="Add a lower third for John Smith, CEO")
        c, slots = match(ctx.text)
        msg = run_command(c, slots, ctx)
        self.assertEqual(len(placed), 1)
        a = placed[0]
        self.assertEqual((a["bin"], a["track"], a["start"], a["seconds"]), ("Nimbus Graphics", 1, 10.0, 4.0))
        self.assertEqual(self.render_mock.call_args[0][0].text, "John Smith")        # capitals recovered
        self.assertEqual(self.render_mock.call_args[0][0].sub, "CEO")
        self.assertEqual(self.render_mock.call_args[0][1:4], (1920, 1080, 30.0))
        self.assertIn("V2", msg)
        self.assertIn("0:10", msg)
        self.assertEqual(HISTORY.items[-1][1], 2)                                     # undo steps counted
        self.assertEqual(len(fake.calls), 2)                                          # timeline + place

    def test_frame_exact_and_ntsc(self):
        fake, ctx, placed = rig(playhead=10.0123, fps=29.97)
        run_tool("titles_text", {"text": "Hi", "seconds": 2.51}, ctx)
        a = placed[0]
        self.assertAlmostEqual(a["start"] * 29.97, round(a["start"] * 29.97), places=6)
        self.assertAlmostEqual(a["seconds"] * 29.97, round(a["seconds"] * 29.97), places=6)
        self.assertEqual(self.render_mock.call_args[0][4], round(a["seconds"] * 29.97))

    def test_over_selected_clip_and_busy_track(self):
        video = [[("Cam", 0, 30)], [("Logo", 0, 20)]]
        fake, ctx, placed = rig(video=video, selected=("Cam",))
        msg = run_tool("titles_lower_third", {"name": "Ann Lee", "role": "Chef", "at": "clip", "seconds": 5}, ctx)
        self.assertEqual((placed[0]["track"], placed[0]["start"]), (2, 0.5))           # V2 busy: goes to new V3
        self.assertIn("V3", msg)

    def test_clip_too_short(self):
        fake, ctx, placed = rig(video=[[("Cam", 0, 0.4)]], selected=("Cam",))
        with self.assertRaises(SkillError):
            run_tool("titles_text", {"text": "Hi", "at": "clip"}, ctx)
        self.assertEqual(placed, [])

    def test_clip_shortens_title(self):
        fake, ctx, placed = rig(video=[[("Cam", 0, 3)]], selected=("Cam",))
        run_tool("titles_text", {"text": "Hi", "at": "clip", "seconds": 5}, ctx)
        self.assertAlmostEqual(placed[0]["start"] + placed[0]["seconds"], 3.0, places=2)

    def test_forced_busy_track_errors(self):
        fake, ctx, placed = rig(video=[[("Cam", 0, 30)]])
        with self.assertRaises(SkillError):
            run_tool("titles_text", {"text": "Hi", "track": 1}, ctx)
        self.assertEqual(placed, [])

    def test_hook_commands(self):
        fake, ctx, placed = rig(text="Add a hook title saying Stop scrolling")
        c, s = match(ctx.text)
        run_command(c, s, ctx)
        spec = self.render_mock.call_args[0][0]
        self.assertEqual((spec.text, spec.style, spec.animation), ("Stop scrolling", "impact", "pop"))
        fake, ctx, placed = rig(text="add a kinetic text saying Big news for 5 seconds")
        c, s = match(ctx.text)
        run_command(c, s, ctx)
        spec = self.render_mock.call_args[0][0]
        self.assertEqual((spec.text, spec.animation, spec.seconds), ("Big news", "words", 5.0))

    def test_premiere_failure_is_reported(self):
        fake, ctx, placed = rig()
        from premiere import PremiereError

        def boom(a):
            raise PremiereError("V2 is locked")
        fake.on("nimbusTitlesPlace", boom)
        with self.assertRaises(SkillError) as e:
            run_tool("titles_text", {"text": "Hi"}, ctx)
        self.assertIn("locked", str(e.exception))
        self.assertEqual(HISTORY.items, [])

    def test_unverified_is_not_success(self):
        fake, ctx, placed = rig()
        fake.on("nimbusTitlesPlace", lambda a: {"trackIndex": 1, "start": 10, "end": 13, "verified": False})
        with self.assertRaises(SkillError):
            run_tool("titles_text", {"text": "Hi"}, ctx)

    def test_batch_one_round_trip_separate_tracks(self):
        fake, ctx, placed = rig()
        items = [{"kind": "lower_third", "text": "Ann, Host", "at": 2, "seconds": 4},
                 {"kind": "lower_third", "name": "Bo", "role": "Guest", "at": 4, "seconds": 4},      # overlaps the first
                 {"kind": "text", "text": "Wow", "at": 20, "seconds": 2}]
        msg = run_tool("titles_batch", {"items": items}, ctx)
        self.assertEqual(len(fake.called("nimbusBatch")), 1)
        steps = [a for f, a in fake.calls if f == "nimbusTitlesPlace"]
        self.assertEqual([s["track"] for s in steps], [1, 2, 1])
        self.assertEqual(len(HISTORY.items), 1)
        self.assertIn("3 titles", msg)

    def test_batch_partial_failure_still_counts_for_undo(self):
        from premiere import PremiereError
        fake, ctx, placed = rig()
        good = fake.handlers["nimbusTitlesPlace"]
        n = {"i": 0}

        def flaky(a):
            n["i"] += 1
            if n["i"] == 2:
                raise PremiereError("V2 is locked")
            return good(a)
        fake.on("nimbusTitlesPlace", flaky)
        items = [{"kind": "text", "text": "A", "at": 2, "seconds": 2}, {"kind": "text", "text": "B", "at": 6, "seconds": 2},
                 {"kind": "text", "text": "C", "at": 10, "seconds": 2}]
        msg = run_tool("titles_batch", {"items": items}, ctx)
        self.assertIn("2 of 3", msg)
        self.assertIn("title 2", msg)
        self.assertIn("locked", msg)
        self.assertEqual(len(HISTORY.items), 1)
        self.assertGreaterEqual(HISTORY.items[0][1], 2)      # the titles that did land can be undone

    def test_batch_validation(self):
        fake, ctx, _ = rig()
        for bad in (None, [], "x", [5], [{"kind": "text", "text": "a", "at": "clip"}]):
            with self.assertRaises(SkillError):
                run_tool("titles_batch", {"items": bad}, ctx)
        with self.assertRaises(SkillError):
            run_tool("titles_batch", {"items": [{"text": "a"}] * 31}, ctx)

    def test_mogrt(self):
        d = tempfile.mkdtemp()
        try:
            good = os.path.join(d, "Fancy Name.mogrt")
            with open(good, "wb") as fh:
                fh.write(b"x")
            fake, ctx, _ = rig()
            seen = []
            fake.on("nimbusTitlesMogrt", lambda a: seen.append(a) or {"trackIndex": 1, "clipIndex": 0, "start": 10.0, "end": 15.0,
                    "textFields": 2, "texts": [{"index": 0, "ok": True}, {"index": 1, "ok": False, "why": "the template has no field 2"}],
                    "undoSteps": 1, "verified": False})
            msg = run_tool("titles_mogrt", {"path": good, "texts": ["Ann", "Host"]}, ctx)
            self.assertIn("not all text went in", msg)
            self.assertEqual(seen[0]["track"], 1)
            self.assertEqual(seen[0]["textsJson"], '["Ann", "Host"]')
            with self.assertRaises(SkillError):
                run_tool("titles_mogrt", {"path": os.path.join(d, "missing.mogrt")}, ctx)
            with self.assertRaises(SkillError):
                run_tool("titles_mogrt", {"path": os.path.join(d, "a.txt")}, ctx)
        finally:
            shutil.rmtree(d)

    def test_styles_tool(self):
        _, ctx, _ = rig()
        self.assertIn("typewriter", run_tool("titles_styles", {}, ctx))

    def test_discovery(self):
        hits = [h["name"] for h in editing.find_tools("add a lower third name tag for the speaker")]
        self.assertIn("titles_lower_third", hits)


@unittest.skipUnless(have_render_stack(), "needs Pillow and ffmpeg")
class Rendering(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_TITLES_DIR": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_frames_start_empty_and_fill_in(self):
        for spec in (T.build_spec("lower_third", "Maria Lopez", "Head of Growth", style="bold"),
                     T.build_spec("text", "Stop scrolling now", animation="typewriter"),
                     T.build_spec("text", "one two three", animation="words", style="highlight")):
            build = T.build_lower_third if spec.kind == "lower_third" else T.build_text
            layers, out = build(spec, 640, 360, 3.0)
            first, _ = T.draw_frame(layers, 0.0, 3.0, out, 640, 360)
            mid, sig1 = T.draw_frame(layers, 1.5, 3.0, out, 640, 360)
            mid2, sig2 = T.draw_frame(layers, 1.6, 3.0, out, 640, 360)
            last, _ = T.draw_frame(layers, 3.0, 3.0, out, 640, 360)
            self.assertIsNone(first.getchannel("A").getbbox(), spec)
            self.assertIsNotNone(mid.getchannel("A").getbbox(), spec)
            self.assertIsNone(last.getchannel("A").getbbox(), spec)
            if spec.animation != "typewriter":
                self.assertEqual(sig1, sig2)                                         # holding still reuses the frame
            bb = mid.getchannel("A").getbbox()
            self.assertGreaterEqual(bb[0], 0)
            self.assertLessEqual(bb[2], 640)                                         # inside the picture

    def test_long_text_fits_and_wraps(self):
        spec = T.build_spec("text", "this is a much longer hook title that must wrap onto several lines and still fit")
        layers, out = T.build_text(spec, 1080, 1920, 3.0)
        mid, _ = T.draw_frame(layers, 1.5, 3.0, out, 1080, 1920)
        bb = mid.getchannel("A").getbbox()
        self.assertGreaterEqual(bb[0], 0)
        self.assertLessEqual(bb[2], 1080)
        self.assertGreater(bb[1], 100)

    def test_render_file_alpha_and_cache(self):
        import subprocess
        import video
        spec = T.build_spec("lower_third", "Maria Lopez", "Head of Growth", seconds=1)
        p = T.render_overlay(spec, 320, 180, 25, 25)
        self.assertTrue(os.path.getsize(p) > 1000)
        stamp = os.path.getmtime(p)
        self.assertEqual(T.render_overlay(spec, 320, 180, 25, 25), p)
        self.assertEqual(os.path.getmtime(p), stamp)                                 # reused, not redrawn
        self.assertEqual([f for f in os.listdir(self.dir) if f.endswith(".part.mov")], [])
        r = subprocess.run([video.ffmpeg_path(), "-v", "error", "-i", p, "-vf", "select=eq(n\\,12)", "-frames:v", "1",
                            "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True)
        data = r.stdout
        self.assertEqual(len(data), 320 * 180 * 4)
        alphas = data[3::4]
        self.assertGreater(max(alphas), 200)
        self.assertEqual(min(alphas), 0)                                             # transparent around the title

    def test_stopped_cleans_up(self):
        spec = T.build_spec("text", "Hi")
        with self.assertRaises(SkillError):
            T.render_overlay(spec, 320, 180, 25, 50, stopped=lambda: True)
        self.assertEqual(os.listdir(self.dir), [])


if __name__ == "__main__":
    unittest.main()
