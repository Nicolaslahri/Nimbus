"""Colorlog skill: profile detection, curves, LUT maths, request parsing and white balance are pure Python; the
handlers run against FakePremiere with a tiny stateful Lumetri model."""
import colorsys
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import colorlog as C  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def hue_of(rgb):
    return colorsys.rgb_to_hsv(*rgb)[0] * 360


def sat_of(rgb):
    return colorsys.rgb_to_hsv(*rgb)[1]


class Detect(unittest.TestCase):
    def test_hdr_tags_beat_everything(self):
        blob = "Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv, bt2020nc/bt2020/arib-std-b67), 3840x2160"
        self.assertEqual(C.detect_profile(blob, "/x/a.mov").key, "hlg")
        self.assertEqual(C.detect_profile("yuv420p10le(tv, bt2020nc/bt2020/smpte2084)", "a.mov").key, "pq")

    def test_names_spelled_out(self):
        for name, key in [("/v/A001_S-Log3_clip.mov", "slog3"), ("/v/C0001_slog3.mp4", "slog3"), ("/v/shot_C-Log3.mov", "clog3"),
                          ("/v/DJI_0012_D-Log.MP4", "dlog"), ("/v/pana_V-Log.mov", "vlog"), ("/v/fuji_F-Log.mov", "flog"),
                          ("/v/LogC/clip.mov", "logc"), ("C:\\shots\\SLOG3\\C0001.MP4", "slog3"), ("/v/iphone_apple_log.mov", "applelog")]:
            p = C.detect_profile("", name)
            self.assertEqual((p.key, p.confidence), (key, "named"), name)

    def test_the_word_vlog_is_not_a_profile(self):
        for name in ["/v/my vlog 12.mp4", "/v/vlog.mp4", "/v/travel_vlog_final.mov", "/v/clog.mp4", "/v/dialog.mp4", "/v/catalog.mov"]:
            self.assertEqual(C.detect_profile("", name).key, "sdr", name)

    def test_metadata_may_use_the_loose_spelling_but_the_input_line_is_ignored(self):
        self.assertEqual(C.detect_profile("  Metadata:\n    comment : V-Log L gamut", "a.mov").key, "vlog")
        blob = "Input #0, mov, from '/v/my vlog 3.mp4':\n  Stream #0:0: Video: h264, yuv420p"
        self.assertEqual(C.detect_profile(blob, "/v/my vlog 3.mp4").key, "sdr")

    def test_iphone_pro_bt2020_untagged_is_a_guess(self):
        blob = "com.apple.quicktime.model: iPhone 15 Pro\n Video: prores (HQ), yuv422p10le(bt2020nc/bt2020/unknown)"
        p = C.detect_profile(blob, "IMG_1.MOV")
        self.assertEqual((p.key, p.confidence), ("applelog", "guess"))

    def test_plain_footage_is_assumed_rec709(self):
        p = C.detect_profile("Video: h264, yuv420p(tv, bt709)", "/v/a.mp4")
        self.assertEqual((p.key, p.kind, p.confidence), ("sdr", "sdr", "assumed"))

    def test_profile_by_name(self):
        for text, key in [("S-Log3", "slog3"), ("v log", "vlog"), ("apple log", "applelog"), ("Rec 709", "sdr"), ("hdr", "hlg"), ("LogC3", "logc")]:
            self.assertEqual(C.profile_by_name(text).key, key)
        self.assertIsNone(C.profile_by_name("auto"))
        self.assertIsNone(C.profile_by_name("banana"))


class Maths(unittest.TestCase):
    def test_mid_grey_lands_on_point_eighteen(self):
        for fn, code in [(C.slog3, 420 / 1023), (C.vlog, 0.42311), (C.logc3, 0.391007)]:
            self.assertAlmostEqual(fn(code), 0.18, delta=0.005)

    def test_every_curve_is_finite_and_rising(self):
        for p in C.PROFILES.values():
            if not p.curve:
                continue
            prev = -1e9
            for i in range(0, 101):
                v = p.curve(i / 100)
                self.assertTrue(math.isfinite(v), p.key)
                self.assertGreaterEqual(v, prev - 1e-9, f"{p.key} falls at {i / 100}")
                prev = v

    def test_gamut_matrices_keep_white(self):
        for name in C.PRIMARIES:
            m = C.gamut_to_709(name)
            for v in C.mat_vec(m, (1, 1, 1)):
                self.assertAlmostEqual(v, 1.0, places=4, msg=name)
        ident = C.gamut_to_709("rec709")
        for i in range(3):
            for j in range(3):
                self.assertAlmostEqual(ident[i][j], 1.0 if i == j else 0.0, places=6)
        m = C.gamut_to_709("rec2020")      # the published BT.2020 -> BT.709 matrix
        self.assertAlmostEqual(m[0][0], 1.6605, places=3)
        self.assertAlmostEqual(m[1][1], 1.1329, places=3)

    def test_display_keeps_grey_and_never_passes_white(self):
        self.assertAlmostEqual(C.display(0.18), C.rec709_oetf(0.18), places=6)
        for x in (1, 4, 50):
            self.assertLessEqual(C.display(x), 1.0)
        self.assertLess(C.display(0.5), C.display(2.0))

    def test_conversion_lut_roundtrip_keeps_grey_neutral(self):
        with tempfile.TemporaryDirectory() as d:
            fn = C.convert_fn(C.PROFILES["slog3"], 9)
            path = C.write_cube(Path(d) / "c.cube", fn, 9)
            lut = C.read_cube(path)
            self.assertEqual(lut[0], 9)
            prev = -1
            for i in range(9):
                v = i / 8
                o = C.lookup(lut, (v, v, v))
                self.assertAlmostEqual(o[0], o[1], places=4)
                self.assertAlmostEqual(o[1], o[2], places=4)
                self.assertGreaterEqual(o[0], prev)
                prev = o[0]
            # log mid grey comes out as a normal mid tone, and log black is near display black
            mid = C.lookup(lut, (420 / 1023,) * 3)[0]
            self.assertTrue(0.35 < mid < 0.50, mid)
            self.assertLess(C.lookup(lut, (0.09,) * 3)[0], 0.08)

    def test_cube_header_and_size(self):
        with tempfile.TemporaryDirectory() as d:
            path = C.write_cube(Path(d) / "x.cube", lambda r, g, b: (r, g, b), 5, "T")
            text = Path(path).read_text(encoding="utf-8")
            self.assertIn("LUT_3D_SIZE 5", text)
            self.assertEqual(len([l for l in text.splitlines() if l[:1].isdigit()]), 125)
            # red varies fastest
            rows = C.read_cube(path)[1]
            self.assertEqual(rows[1], (0.25, 0.0, 0.0))
            self.assertEqual(rows[5], (0.0, 0.25, 0.0))
            self.assertEqual(rows[25], (0.0, 0.0, 0.25))

    def test_bad_cube_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.cube"
            p.write_text("LUT_3D_SIZE 3\n0 0 0\n", encoding="utf-8")
            with self.assertRaises(SkillError):
                C.read_cube(p)

    def test_hdr_curves_map_reference_white_near_display_white(self):
        for key, code in (("hlg", 0.75), ("pq", 0.58)):
            fn = C.convert_fn(C.PROFILES[key])
            o = fn(code, code, code)
            self.assertTrue(0.7 < o[0] < 1.0, (key, o))


class Selective(unittest.TestCase):
    SKY = (0.35, 0.55, 0.75)
    GRASS = (0.25, 0.60, 0.20)
    RED = (0.80, 0.15, 0.12)
    SKIN = (0.85, 0.62, 0.50)

    def fn(self, text, amount=1.0):
        return C.selective_fn(C.parse_request(text), amount)

    def test_greys_never_move(self):
        f = self.fn("desaturate the greens and make the sky bluer and warm the skin and boost the reds")
        for v in (0.0, 0.1, 0.4, 0.75, 1.0):
            o = f(v, v, v)
            for c in o:
                self.assertAlmostEqual(c, v, places=5)

    def test_bluer_sky_moves_toward_blue_and_leaves_other_colours(self):
        f = self.fn("make the sky bluer")
        o = f(*self.SKY)
        self.assertGreater(hue_of(o), hue_of(self.SKY))
        self.assertGreater(sat_of(o), sat_of(self.SKY))
        for other in (self.GRASS, self.RED, self.SKIN):
            for a, b in zip(f(*other), other):
                self.assertAlmostEqual(a, b, places=4)

    def test_desaturate_greens_only_touches_green(self):
        f = self.fn("desaturate the greens")
        o = f(*self.GRASS)
        self.assertLess(sat_of(o), sat_of(self.GRASS) * 0.65)
        self.assertAlmostEqual(C._luma(*o), C._luma(*self.GRASS), delta=0.01)
        self.assertEqual(f(*self.RED), self.RED)
        self.assertEqual(f(*self.SKY), self.SKY)

    def test_warm_skin_slightly_is_small_and_stays_orange(self):
        f = self.fn("warm the skin slightly")
        o = f(*self.SKIN)
        self.assertLess(abs(hue_of(o) - hue_of(self.SKIN)), 4.0)
        self.assertGreater(C._luma(*o) / C._luma(*self.SKIN), 0.97)
        strong = self.fn("warm the skin a lot")(*self.SKIN)
        self.assertGreater(abs(hue_of(strong) - hue_of(self.SKIN)), abs(hue_of(o) - hue_of(self.SKIN)))
        self.assertLess(abs(hue_of(strong) - hue_of(self.SKIN)), 9.0)

    def test_skin_range_ignores_blue_sky_and_dark_shadows(self):
        self.assertEqual(C.range_weight("skin", *self.SKY), 0.0)
        self.assertEqual(C.range_weight("skin", 0.05, 0.03, 0.02), 0.0)
        self.assertGreater(C.range_weight("skin", *self.SKIN), 0.8)

    def test_sky_needs_brightness(self):
        self.assertGreater(C.range_weight("sky", *self.SKY), 0.8)
        self.assertLess(C.range_weight("sky", 0.03, 0.06, 0.12), 0.05)       # a dark blue is not sky

    def test_amount_scales_the_move(self):
        full = self.fn("desaturate the greens")(*self.GRASS)
        half = self.fn("desaturate the greens", 0.5)(*self.GRASS)
        self.assertTrue(sat_of(full) < sat_of(half) < sat_of(self.GRASS))

    def test_brighten_and_darken(self):
        up = self.fn("brighten the sky")(*self.SKY)
        down = self.fn("darken the sky")(*self.SKY)
        self.assertGreater(C._luma(*up), C._luma(*self.SKY))
        self.assertLess(C._luma(*down), C._luma(*self.SKY))

    def test_output_in_range(self):
        f = self.fn("boost the reds a lot and brighten the sky a lot")
        for rgb in [(1, 0, 0), (1, 0.2, 0.1), (0.2, 0.5, 1.0), (0, 0, 1)]:
            for c in f(*rgb):
                self.assertTrue(0 <= c <= 1)

    def test_lut_file_matches_the_function(self):
        f = self.fn("make the sky bluer")
        with tempfile.TemporaryDirectory() as d:
            lut = C.read_cube(C.write_cube(Path(d) / "s.cube", f, 33))
        got = C.lookup(lut, self.SKY)
        want = f(*self.SKY)
        for a, b in zip(got, want):
            self.assertAlmostEqual(a, b, delta=0.03)


class Parse(unittest.TestCase):
    def test_requests(self):
        a, = C.parse_request("make the sky bluer")
        self.assertEqual(a.target, "sky")
        self.assertGreater(a.hue, 0)
        self.assertGreater(a.sat, 0)
        a, = C.parse_request("desaturate the greens")
        self.assertEqual((a.target, a.sat), ("green", -0.5))
        slight, normal, lot = (C.parse_request(t)[0].sat for t in ("desaturate the greens slightly", "desaturate the greens", "desaturate the greens a lot"))
        self.assertTrue(slight > normal > lot)
        a, = C.parse_request("warm the skin slightly")
        self.assertEqual(a.target, "skin")
        self.assertTrue(0 < abs(a.hue) <= 2.5)

    def test_several_parts_and_carried_target(self):
        got = C.parse_request("make the sky bluer and desaturate the greens, then darken the sky")
        self.assertEqual([x.target for x in got], ["sky", "green", "sky"])
        got = C.parse_request("desaturate the greens and blues")
        self.assertEqual([(x.target, x.sat) for x in got], [("green", -0.5), ("blue", -0.5)])
        got = C.parse_request("make the sky bluer and a bit darker")
        self.assertEqual([x.target for x in got], ["sky", "sky"])
        self.assertLess(got[1].lum, 0)

    def test_percent_and_full_removal(self):
        a, = C.parse_request("desaturate the reds by 20%")
        self.assertAlmostEqual(a.sat, -0.2, places=2)
        a, = C.parse_request("remove all the color from the greens")
        self.assertEqual(a.sat, -1.0)

    def test_less_is_the_opposite(self):
        more, = C.parse_request("make the greens more yellow")
        less, = C.parse_request("make the greens less yellow")
        self.assertEqual(more.hue, -less.hue)
        self.assertNotEqual(more.hue, 0)

    def test_errors_are_plain(self):
        for bad in ("", "make it nicer", "desaturate everything", "wibble the greens"):
            with self.assertRaises(SkillError):
                C.parse_request(bad)

    def test_file_name_is_stable_and_distinct(self):
        a = C.selective_name(C.parse_request("make the sky bluer"))
        self.assertEqual(a, C.selective_name(C.parse_request("make the sky bluer")))
        self.assertNotEqual(a, C.selective_name(C.parse_request("make the sky bluer a lot")))
        self.assertTrue(a.endswith(".cube"))


def warm_pixels(r=1.0, g=1.0, b=1.0, n=400):
    """A grey-ish scene (ramp of brightnesses) lit by a coloured light, as display values."""
    out = []
    for i in range(n):
        v = 0.08 + 0.7 * i / (n - 1)
        lin = (v * r, v * g, v * b)
        out.append(tuple(min(0.96, c ** (1 / 2.2)) for c in lin))
    return out


class WhiteBalance(unittest.TestCase):
    def test_neutral_scene_reads_neutral(self):
        c = C.estimate_cast(warm_pixels())
        self.assertAlmostEqual(c["warm"], 0, places=2)
        self.assertAlmostEqual(c["tint"], 0, places=2)

    def test_tungsten_light_reads_warm_and_gets_cooled(self):
        c = C.estimate_cast(warm_pixels(1.25, 1.0, 0.75))
        self.assertGreater(c["warm"], 0.3)
        plan = C.plan_balance({"a": C.merge_casts([c])})["a"]
        self.assertLess(plan["temperature"], -15)
        self.assertEqual(plan["skip"], "")

    def test_cool_light_gets_warmed_and_green_gets_magenta(self):
        c = C.merge_casts([C.estimate_cast(warm_pixels(0.8, 1.0, 1.25))])
        self.assertGreater(C.plan_balance({"a": c})["a"]["temperature"], 15)
        g = C.merge_casts([C.estimate_cast(warm_pixels(1.0, 1.3, 1.0))])
        self.assertGreater(C.plan_balance({"a": g})["a"]["tint"], 10)

    def test_clipped_and_black_pixels_do_not_count(self):
        self.assertIsNone(C.estimate_cast([(1.0, 1.0, 1.0)] * 100))
        self.assertIsNone(C.estimate_cast([(0.0, 0.0, 0.0)] * 100))
        self.assertIsNone(C.estimate_cast([(0.5, 0.5, 0.5)] * 5))

    def test_a_field_of_grass_is_not_called_a_cast(self):
        px = [(0.2, 0.6, 0.15)] * 300 + [(0.5, 0.5, 0.5)] * 20
        c = C.merge_casts([C.estimate_cast(px)])
        plan = C.plan_balance({"a": c})["a"]
        self.assertIn("too colourful", plan["skip"])
        self.assertEqual(C.plan_balance({"a": c}, force=True)["a"]["skip"], "")

    def test_neutral_shot_is_left_alone(self):
        c = C.merge_casts([C.estimate_cast(warm_pixels())])
        self.assertEqual(C.plan_balance({"a": c})["a"]["skip"], "already neutral")

    def test_limits_hold(self):
        c = {"warm": 0.7, "tint": 0.6, "chroma": 0.1}
        p = C.plan_balance({"a": c}, strength=1.0)["a"]
        self.assertGreaterEqual(p["temperature"], -C.WB_MAX_TEMP)
        self.assertLessEqual(p["tint"], C.WB_MAX_TINT)

    def test_match_mode_moves_shots_to_the_median_not_to_neutral(self):
        mk = lambda w: {"warm": w, "tint": 0.0, "chroma": 0.1}
        plan = C.plan_balance({"a": mk(0.30), "b": mk(0.32), "c": mk(0.55)}, mode="match")
        self.assertEqual(plan["b"]["skip"], "already neutral")        # the median shot stays as it is
        self.assertLess(plan["c"]["temperature"], 0)                   # the warmer shot is cooled toward it
        self.assertGreaterEqual(plan["a"]["temperature"], 0)
        ref = C.plan_balance({"a": mk(0.30), "c": mk(0.55)}, mode="match", reference="a")
        self.assertLess(ref["c"]["temperature"], 0)

    def test_spread_flags_changing_light(self):
        a = {"warm": 0.0, "tint": 0, "chroma": 0.1}
        b = {"warm": 0.5, "tint": 0, "chroma": 0.1}
        self.assertAlmostEqual(C.merge_casts([a, b])["spread"], 0.5)


# ---------------------------------------------------------------- handlers

class FakeLumetri:
    """Stateful stand-in for nimbusColorlogRead/Apply. Accepts LUT paths unless refuse=True."""

    def __init__(self, fake, refuse=False, state=None):
        self.state = state or {}
        self.refuse = refuse
        fake.on("nimbusColorlogRead", self.read)
        fake.on("nimbusColorlogApply", self.apply)

    def read(self, a):
        rows = []
        for ref in json.loads(a["clipsJson"]):
            s = self.state.get(ref["name"], {})
            rows.append({"t": ref["t"], "c": ref["c"], "ok": True, "name": ref["name"], "hasLumetri": bool(s),
                         "inputLut": s.get("inputLut", ""), "look": s.get("look", ""), "temperature": s.get("temperature", 0)})
        return {"results": rows}

    def apply(self, a):
        rows = []
        for op in json.loads(a["opsJson"]):
            s = self.state.setdefault(op["name"], {})
            row = {"t": op["t"], "c": op["c"], "ok": True, "name": op["name"], "steps": 0}
            if "temperature" in op:
                s["temperature"], s["tint"] = op["temperature"], op["tint"]
                row.update(tempVerified=True, tintVerified=True, steps=row["steps"] + 2)
            if "lut" in op:
                if self.refuse == "unverified":
                    row.update(ok=False, lutVerified=False, lutState="unverified",
                               lutError="unverified: Premiere took the writes but Input LUT reads 'menu 0' instead of x.cube")
                elif self.refuse:
                    row.update(ok=False, lutVerified=False, lutError="Premiere did not take the LUT path from a script")
                else:
                    s["inputLut" if op["lut"]["slot"] == "input" else "look"] = os.path.basename(op["lut"]["path"])
                    row.update(lutVerified=True, steps=row["steps"] + 1)
            rows.append(row)
        return {"results": rows}


class Handlers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (C.LIBRARY, C.read_media_tags, C.sample_frames)
        C.LIBRARY = Path(self.tmp.name)
        self.tags = {"/media/Slog.mp4": "Metadata:\n  comment: S-Log3 S-Gamut3.Cine", "/media/Plain.mp4": "Video: h264, yuv420p(tv, bt709)",
                     "/media/Hlg.mp4": "yuv420p10le(tv, bt2020nc/bt2020/arib-std-b67)", "/media/Warm.mp4": "Video: h264", "/media/Cool.mp4": "Video: h264"}
        C.read_media_tags = lambda path: self.tags.get(path, "")
        self.frames = {"/media/Warm.mp4": warm_pixels(1.25, 1.0, 0.75), "/media/Cool.mp4": warm_pixels(0.8, 1.0, 1.2),
                       "/media/Plain.mp4": warm_pixels(), "/media/Slog.mp4": warm_pixels()}
        C.sample_frames = lambda path, times, w=64, h=36: [self.frames[path]] * len(times) if path in self.frames else []
        HISTORY.items = []

    def tearDown(self):
        C.LIBRARY, C.read_media_tags, C.sample_frames = self.old
        self.tmp.cleanup()

    def clips(self, names, selected=()):
        rows, t = [], 0.0
        for n in names:
            rows.append({"name": n, "start": t, "end": t + 4.0, "inPoint": 1.0, "outPoint": 5.0, "mediaPath": f"/media/{n}.mp4"})
            t += 4.0
        return make_timeline(video=[rows], selected=selected, playhead=1.0)

    def setup_fake(self, names, selected=(), refuse=False, state=None):
        fake = FakePremiere(self.clips(names, selected))
        fake.lumetri = FakeLumetri(fake, refuse, state)
        return fake, fake.context()

    def test_detect_says_what_it_found(self):
        fake, ctx = self.setup_fake(["Slog", "Plain", "Hlg"])
        msg = C.detect(ctx, "all")
        self.assertIn("Sony S-Log3", msg)
        self.assertIn("HLG", msg)
        self.assertIn("plain Rec.709", msg)
        self.assertIn("still need converting", msg)
        self.assertEqual(fake.called("nimbusColorlogApply"), [])

    def test_detect_this_uses_the_clip_under_the_playhead(self):
        fake, ctx = self.setup_fake(["Slog", "Plain"])
        self.assertIn("S-Log3", C.detect(ctx, "this"))

    def test_convert_generates_a_lut_and_sets_the_input_slot(self):
        fake, ctx = self.setup_fake(["Slog"])
        msg = run_tool("colorlog_convert", {}, ctx)
        op = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])[0]
        self.assertEqual(op["lut"]["slot"], "input")
        self.assertTrue(os.path.isfile(op["lut"]["path"]))
        self.assertIn(C.GEN_FOLDER, op["lut"]["path"])
        self.assertEqual(C.read_cube(op["lut"]["path"])[0], C.LUT_SIZE)
        self.assertIn("verified in Premiere", msg)
        self.assertIn("S-Log3", msg)
        self.assertEqual(HISTORY.items[-1][:2], ("Convert log footage", 1))

    def test_convert_prefers_the_users_official_lut(self):
        official = C.LIBRARY / "Sony" / "SLog3_SGamut3.Cine_to_Rec709.cube"
        C.write_cube(official, lambda r, g, b: (r, g, b), 3)
        C.write_cube(C.LIBRARY / "Sony" / "Creative_warm_slog3_look.cube", lambda r, g, b: (r, g, b), 3)
        fake, ctx = self.setup_fake(["Slog"])
        msg = C.convert_log(ctx)
        op = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])[0]
        self.assertEqual(op["lut"]["path"], str(official))
        self.assertIn("your own LUT", msg)

    def test_convert_says_so_when_premiere_refuses_the_path(self):
        fake, ctx = self.setup_fake(["Slog"], refuse=True)
        msg = C.convert_log(ctx)
        self.assertNotIn("verified in Premiere", msg)
        self.assertIn("not set", msg)
        self.assertIn("Input LUT > Browse", msg)
        self.assertIn(C.GEN_FOLDER, msg)

    def test_convert_skips_clips_that_already_have_an_input_lut(self):
        fake, ctx = self.setup_fake(["Slog"], state={"Slog": {"inputLut": "Mine.cube"}})
        msg = C.convert_log(ctx)
        self.assertIn("already carry an Input LUT", msg)
        self.assertEqual(fake.called("nimbusColorlogApply"), [])
        C.convert_log(ctx, replace=True)
        self.assertEqual(len(fake.called("nimbusColorlogApply")), 1)

    def test_convert_with_nothing_log_explains(self):
        fake, ctx = self.setup_fake(["Plain"])
        with self.assertRaises(SkillError) as e:
            C.convert_log(ctx)
        self.assertIn("none look like log", str(e.exception))

    def test_convert_forced_profile_and_unknown_curve(self):
        fake, ctx = self.setup_fake(["Plain"])
        with self.assertRaises(SkillError) as e:
            C.convert_log(ctx, profile="slog2")
        self.assertIn("official", str(e.exception))
        self.assertEqual(fake.called("nimbusColorlogApply"), [])
        C.convert_log(ctx, profile="vlog")
        self.assertEqual(len(fake.called("nimbusColorlogApply")), 1)
        with self.assertRaises(SkillError):
            C.convert_log(ctx, profile="nonsense")

    def test_convert_apply_false_only_writes_the_file(self):
        fake, ctx = self.setup_fake(["Slog"])
        msg = C.convert_log(ctx, apply=False)
        self.assertIn("nothing changed", msg)
        self.assertEqual(fake.called("nimbusColorlogApply"), [])

    def test_convert_all_asks_first(self):
        fake, ctx = self.setup_fake(["Slog", "Hlg"])
        with self.assertRaises(NeedsApproval):
            C.convert_log(ctx, "all")
        ctx.approved = True
        C.convert_log(ctx, "all")
        ops = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])
        self.assertEqual(len(ops), 2)

    def test_balance_warm_and_cool_shots_get_opposite_corrections(self):
        fake, ctx = self.setup_fake(["Warm", "Cool"])
        ctx.approved = True
        msg = C.balance_white(ctx, "all")
        ops = {o["name"]: o for o in json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])}
        self.assertLess(ops["Warm"]["temperature"], 0)
        self.assertGreater(ops["Cool"]["temperature"], 0)
        self.assertIn("Balanced white on 2 shots", msg)
        self.assertIn("verified in Premiere", msg)
        self.assertEqual(HISTORY.items[-1][:2], ("Balance white", 4))

    def test_balance_match_mode_needs_two_clips(self):
        fake, ctx = self.setup_fake(["Warm"])
        with self.assertRaises(SkillError):
            C.balance_white(ctx, "this", mode="match")

    def test_balance_skips_neutral_and_reports_it(self):
        fake, ctx = self.setup_fake(["Plain", "Warm"])
        ctx.approved = True
        msg = C.balance_white(ctx, "all")
        ops = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])
        self.assertEqual([o["name"] for o in ops], ["Warm"])
        self.assertIn("Plain: already neutral", msg)

    def test_balance_nothing_to_do_changes_nothing(self):
        fake, ctx = self.setup_fake(["Plain"])
        with self.assertRaises(SkillError):
            C.balance_white(ctx, "this")
        self.assertEqual(fake.called("nimbusColorlogApply"), [])

    def test_balance_rejects_log_without_a_curve(self):
        self.tags["/media/Slog.mp4"] = "comment: S-Log2"
        fake, ctx = self.setup_fake(["Slog"])
        with self.assertRaises(SkillError) as e:
            C.balance_white(ctx, "this")
        self.assertIn("official LUT", str(e.exception))

    def test_balance_flags_lighting_that_changes_inside_a_clip(self):
        seq = iter([warm_pixels(1.3, 1.0, 0.7), warm_pixels(0.8, 1.0, 1.2), warm_pixels(1.3, 1.0, 0.7)])
        C.sample_frames = lambda path, times, w=64, h=36: [next(seq) for _ in times]
        fake, ctx = self.setup_fake(["Warm"])
        msg = C.balance_white(ctx, "this", force=True)
        self.assertIn("lighting changes inside Warm", msg)

    def test_balance_locked_track_is_not_touched(self):
        tl = self.clips(["Warm"])
        tl["tracks"]["video"][0]["locked"] = True
        fake = FakePremiere(tl)
        FakeLumetri(fake)
        with self.assertRaises(SkillError):
            C.balance_white(fake.context(), "this")

    def test_selective_sets_the_look_slot_and_reuses_the_file(self):
        fake, ctx = self.setup_fake(["Plain"])
        msg = run_tool("colorlog_selective", {"request": "make the sky bluer"}, ctx)
        op = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])[0]
        self.assertEqual(op["lut"]["slot"], "look")
        self.assertTrue(op["lut"]["path"].endswith(".cube") and os.path.isfile(op["lut"]["path"]))
        self.assertIn("sky: hue", msg)
        self.assertIn("verified in Premiere", msg)
        mtime = os.path.getmtime(op["lut"]["path"])
        again = fake.context()
        again.approved = True              # the first run left a Look on the clip
        C.selective(again, "make the sky bluer")
        self.assertEqual(os.path.getmtime(op["lut"]["path"]), mtime)

    def test_selective_does_not_silently_replace_a_look(self):
        fake, ctx = self.setup_fake(["Plain"], state={"Plain": {"look": "Film.cube"}})
        with self.assertRaises(NeedsApproval):
            C.selective(ctx, "desaturate the greens")
        self.assertEqual(fake.called("nimbusColorlogApply"), [])
        ctx.approved = True
        C.selective(ctx, "desaturate the greens")
        self.assertEqual(len(fake.called("nimbusColorlogApply")), 1)

    def test_selective_refused_path_gives_the_manual_step(self):
        fake, ctx = self.setup_fake(["Plain"], refuse=True)
        msg = C.selective(ctx, "warm the skin slightly")
        self.assertIn("Creative > Look > Browse", msg)
        self.assertIn(".cube", msg)

    def test_selective_apply_false_and_bad_request(self):
        fake, ctx = self.setup_fake(["Plain"])
        msg = C.selective(ctx, "make the sky bluer", apply=False)
        self.assertIn("nothing changed", msg)
        self.assertEqual(fake.calls and [f for f, _ in fake.calls if f.startswith("nimbusColorlog")], [])
        with self.assertRaises(SkillError):
            C.selective(ctx, "make it better")

    def test_selective_amount_gets_its_own_file(self):
        fake, ctx = self.setup_fake(["Plain"])
        a = C._selective_file(C.parse_request("make the sky bluer"))
        b = C._selective_file(C.parse_request("make the sky bluer"), 0.5)
        self.assertNotEqual(a, b)

    def test_official_lut_matching(self):
        C.write_cube(C.LIBRARY / "a" / "VLog_to_V709.cube", lambda r, g, b: (r, g, b), 3)
        C.write_cube(C.LIBRARY / "a" / "CLog3_to_709.cube", lambda r, g, b: (r, g, b), 3)
        C.write_cube(C.LIBRARY / C.GEN_FOLDER / "Nimbus Canon Log to Rec709.cube", lambda r, g, b: (r, g, b), 3)
        self.assertTrue(C.find_official_lut(C.PROFILES["vlog"]).endswith("VLog_to_V709.cube"))
        self.assertTrue(C.find_official_lut(C.PROFILES["clog3"]).endswith("CLog3_to_709.cube"))
        self.assertIsNone(C.find_official_lut(C.PROFILES["clog"]))          # C-Log must not take the C-Log3 LUT
        self.assertIsNone(C.find_official_lut(C.PROFILES["dlog"]))


class ApplyLut(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = C.LIBRARY
        C.LIBRARY = Path(self.tmp.name)
        for n in ("Moody Teal.cube", "Warm Film.cube", "warm film kodak.cube", "notes.txt"):
            (C.LIBRARY / n).write_text("LUT_3D_SIZE 2\n")

    def tearDown(self):
        C.LIBRARY = self.old
        self.tmp.cleanup()

    def setup_fake(self, refuse=False):
        tl = make_timeline(video=[[{"name": "Plain", "start": 0, "end": 4, "inPoint": 0, "outPoint": 4, "mediaPath": "/media/Plain.mp4"}]],
                           playhead=1.0)
        fake = FakePremiere(tl)
        fake.lumetri = FakeLumetri(fake, refuse)
        return fake, fake.context()

    def test_apply_lut_by_name_sets_the_look_and_verifies(self):
        fake, ctx = self.setup_fake()
        msg = C.apply_lut(ctx, "warm film")
        op = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])[0]
        self.assertEqual(op["lut"]["slot"], "look")
        self.assertEqual(os.path.basename(op["lut"]["path"]), "Warm Film.cube")       # exact name beats the longer one
        self.assertIn("verified in Premiere", msg)

    def test_apply_lut_input_slot_and_group(self):
        fake, ctx = self.setup_fake()
        C.apply_lut(ctx, "moody", slot="input")
        op = json.loads(fake.called("nimbusColorlogApply")[0]["opsJson"])[0]
        self.assertEqual(op["lut"]["slot"], "input")

    def test_apply_lut_says_unverified_not_done(self):
        fake, ctx = self.setup_fake(refuse="unverified")
        msg = C.apply_lut(ctx, "moody")
        self.assertIn("unverified", msg)
        self.assertNotIn("verified in Premiere", msg)
        self.assertIn("Creative > Look", msg)
        self.assertIn("Moody Teal.cube", msg)

    def test_convert_says_unverified_when_readback_disagrees(self):
        tl = make_timeline(video=[[{"name": "Slog", "start": 0, "end": 4, "inPoint": 0, "outPoint": 4, "mediaPath": "/media/Slog_S-Log3.mp4"}]], playhead=1.0)
        fake = FakePremiere(tl)
        FakeLumetri(fake, refuse="unverified")
        msg = C.convert_log(fake.context())
        self.assertIn("unverified", msg)
        self.assertNotIn("verified in Premiere", msg)
        self.assertIn("Input LUT", msg)

    def test_unknown_name_and_bad_file_are_refused_before_the_timeline_moves(self):
        fake, ctx = self.setup_fake()
        with self.assertRaises(SkillError) as e:
            C.apply_lut(ctx, "does not exist")
        self.assertIn("Moody Teal", str(e.exception))
        with self.assertRaises(SkillError):
            C.apply_lut(ctx, str(C.LIBRARY / "notes.txt"))
        self.assertEqual(fake.called("nimbusColorlogApply"), [])

    def test_commands_route_and_run(self):
        fake, ctx = self.setup_fake()
        for text in ("apply this lut", "make it rec709", "convert log to rec709"):
            self.assertEqual(match(text)[0].name, "colorlog_convert", text)
        out = run_command(*match("apply lut warm film"), ctx=ctx)
        self.assertIn("Warm Film.cube", out)
        self.assertIn("colorlog_apply_lut", editing.TOOLS)

    @unittest.skipUnless(__import__("shutil").which("node"), "node is not installed")
    def test_the_host_script_passes_under_node(self):
        import subprocess
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.run(["node", os.path.join(root, "tests", "editing_colorlog.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class Commands(unittest.TestCase):
    def test_examples_route_here(self):
        mine = [c for c in editing.COMMANDS if c.module.endswith("colorlog")]
        self.assertGreaterEqual(len(mine), 6)
        for c in mine:
            self.assertGreaterEqual(len(c.examples), 2, c.name)
            for ex in c.examples:
                got = match(ex)
                self.assertTrue(got and got[0] is c, f"{ex!r} -> {got and got[0].name}")

    def test_everyday_phrases_do_not_catch_unrelated_requests(self):
        for text in ["make the clip louder", "make this clip longer", "darken the video", "warm up the voice", "cut here",
                     "add a marker", "make it shorter", "fade this out"]:
            got = match(text)
            self.assertFalse(got and got[0].module.endswith("colorlog"), text)

    def test_selective_command_carries_scope(self):
        c, slots = match("desaturate the greens on all clips")
        self.assertEqual(c.name, "colorlog_selective")
        self.assertEqual(slots["req"], "desaturate the greens")
        self.assertEqual(C._scope_word(slots["scope"]), "all")

    def test_selective_command_runs(self):
        tmp = tempfile.TemporaryDirectory()
        old = C.LIBRARY
        C.LIBRARY = Path(tmp.name)
        try:
            tl = make_timeline(video=[[{"name": "Plain", "start": 0, "end": 4, "inPoint": 0, "outPoint": 4, "mediaPath": "/media/Plain.mp4"}]],
                               playhead=1.0)
            fake = FakePremiere(tl)
            FakeLumetri(fake)
            out = run_command(*match("make the sky bluer"), ctx=fake.context())
            self.assertIn("Creative Look", out)
        finally:
            C.LIBRARY = old
            tmp.cleanup()

    def test_tools_registered(self):
        for name in ("colorlog_detect", "colorlog_convert", "colorlog_balance", "colorlog_selective"):
            self.assertIn(name, editing.TOOLS)
        hits = [h["name"] for h in editing.find_tools("make the sky bluer selective colour")]
        self.assertIn("colorlog_selective", hits)


if __name__ == "__main__":
    unittest.main()
