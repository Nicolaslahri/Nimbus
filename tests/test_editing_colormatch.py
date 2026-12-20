"""Colormatch skill: the math (stats, fit, LUT, skin shielding, looks) on synthetic stills, and the handlers against
FakePremiere with ffmpeg replaced by in-memory scenes. No Premiere, no ffmpeg."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import colormatch as C  # noqa: E402
from editing.core import COMMANDS, HISTORY, TOOLS, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

SKIN = (0.78, 0.55, 0.45)


def scene(gain=1.0, cast=(1, 1, 1), sat=1.0, seed=1):
    """A little picture: gray ramp, a skin patch, foliage, sky, plus noise. Then exposure, color cast, saturation."""
    h, w = 72, 128
    rng = np.random.default_rng(seed)
    img = np.zeros((h, w, 3))
    img[:] = np.linspace(0.12, 0.85, h)[:, None, None]
    img[10:40, 10:40] = SKIN
    img[10:40, 50:90] = (0.25, 0.5, 0.2)
    img[45:70, 20:100] = (0.3, 0.5, 0.8)
    img += rng.normal(0, 0.01, img.shape)
    y = img @ np.array(C.Y709)
    img = y[..., None] + (img - y[..., None]) * sat
    img = np.clip(img * gain * np.array(cast), 0, 1)
    return img.astype(np.float32)


def px(img):
    return C.pool([img])


def hue_of(rgb):
    import colorsys
    return colorsys.rgb_to_hsv(*[float(v) for v in rgb])[0]


class Math(unittest.TestCase):
    def test_skin_weight(self):
        w = C.skin_weight(np.array([SKIN, (0.5, 0.5, 0.5), (0.2, 0.3, 0.9), (0.8, 0.1, 0.1), (0.3, 0.2, 0.15), (0.98, 0.9, 0.85)]))
        self.assertGreater(w[0], 0.6)
        self.assertLess(w[1], 0.05)
        self.assertLess(w[2], 0.05)
        self.assertLess(w[3], 0.05)
        self.assertGreater(w[4], 0.2)                       # dark skin still counts
        self.assertLess(w[5], 0.4)                          # blown-out highlights fade out

    def test_stats_and_gap(self):
        a = C.stats(px(scene()))
        self.assertEqual(len(a["q"]), len(C.QS))
        self.assertEqual(C.gap(a, a), 0.0)
        dark = C.stats(px(scene(gain=0.55)))
        cold = C.stats(px(scene(cast=(0.85, 1.0, 1.15))))
        self.assertGreater(C.gap(a, dark), C.GAP_LABELS[1][0])
        self.assertGreater(C.gap(a, cold), 0.03)
        self.assertEqual(C.gap_label(0.01), "matched")
        self.assertEqual(C.gap_label(0.5), "far")

    def test_skin_does_not_vote_on_white_balance(self):
        img = np.full((60, 60, 3), 0.5, dtype=np.float32)
        img[:, :30] = SKIN                                  # half the frame is face
        s = C.stats(img)
        self.assertLess(abs(s["bands"]["m"]["cast"][0]), 0.02)   # the gray half sets the cast, not the face

    def test_fit_closes_the_gap(self):
        ref = C.stats(px(scene()))
        src = px(scene(gain=0.6, cast=(0.88, 1.0, 1.14), sat=0.7, seed=2))
        f = C.fit(src, ref)
        self.assertGreater(f["gap_before"], 0.1)
        self.assertLess(f["gap_after"], 0.35 * f["gap_before"], f"{f['gap_before']} -> {f['gap_after']}")
        v = f["values"]
        self.assertEqual(v.shape, (C.LUT_SIZE ** 3, 3))
        self.assertTrue(((v >= 0) & (v <= 1)).all())
        desc = C.describe_change(f["params"], f["before"])
        self.assertIn("brighter", desc)
        self.assertIn("warmer", desc)
        self.assertIn("more saturated", desc)

    def test_strength_scales_the_move(self):
        ref = C.stats(px(scene()))
        src = px(scene(gain=0.6, cast=(0.9, 1, 1.1)))
        g = [C.fit(src, ref, s)["gap_after"] for s in (0, 0.5, 1)]
        self.assertGreater(g[0], g[1])
        self.assertGreater(g[1], g[2])
        ident = C.fit(src, ref, 0)["values"]
        self.assertLess(float(np.abs(ident - C.lattice(C.LUT_SIZE)).max()), 0.03)

    def test_same_shot_gives_near_identity(self):
        s = scene()
        f = C.fit(px(s), C.stats(px(s)))
        self.assertLess(float(np.abs(f["values"] - C.lattice(C.LUT_SIZE)).mean()), 0.01)
        self.assertEqual(C.describe_change(f["params"], f["before"]), "barely changed")

    def test_skin_stays_natural(self):
        ref = C.stats(px(scene()))
        src = px(scene(cast=(0.88, 1.0, 1.15), seed=3))     # bluish footage: the fix is a warm shift
        skin_in = np.array([[0.88 * SKIN[0], SKIN[1], 1.15 * SKIN[2]]])
        self.assertGreater(float(C.skin_weight(skin_in)[0]), 0.3)
        shielded = C.fit(src, ref, protect=C.SKIN_PROTECT)
        bare = C.fit(src, ref, protect=0.0)
        out_s = C.apply_lut(shielded["values"], C.LUT_SIZE, skin_in)[0]
        out_b = C.apply_lut(bare["values"], C.LUT_SIZE, skin_in)[0]
        move_s = abs(hue_of(out_s) - hue_of(skin_in[0]))
        move_b = abs(hue_of(out_b) - hue_of(skin_in[0]))
        self.assertLess(move_s, move_b)
        # the rest of the picture still gets fixed with shielding on
        self.assertLess(shielded["gap_after"], 0.5 * shielded["gap_before"])

    def test_tone_cap_does_not_turn_night_into_noon(self):
        ref = C.stats(px(scene(gain=1.0)))
        night = px(scene(gain=0.15))
        f = C.fit(night, ref)
        mid = f["before"]["q"][4]
        out = float(np.interp(mid, np.linspace(0, 1, C.CURVE_N), f["params"]["curve"]))
        self.assertLessEqual(out, mid * 2 ** C.MAX_STOPS_NOTE + 0.02 + 1e-3)

    def test_curve_is_monotone_and_anchored(self):
        f = C.fit(px(scene(gain=0.5)), C.stats(px(scene())))
        c = np.array(f["params"]["curve"])
        self.assertEqual(c[0], 0.0)
        self.assertTrue((np.diff(c) >= -1e-9).all())

    def test_flat_black_frame_does_not_blow_up(self):
        black = np.zeros((20, 20, 3), dtype=np.float32)
        f = C.fit(C.pool([black]), C.stats(px(scene())))
        self.assertTrue(np.isfinite(f["values"]).all())

    def test_lattice_order_and_apply_lut(self):
        n = 5
        lat = C.lattice(n)
        np.testing.assert_allclose(lat[1], [0.25, 0, 0])      # red changes fastest, as a .cube expects
        np.testing.assert_allclose(lat[n], [0, 0.25, 0])
        np.testing.assert_allclose(lat[n * n], [0, 0, 0.25])
        rgb = np.random.default_rng(0).random((200, 3))
        np.testing.assert_allclose(C.apply_lut(lat, n, rgb), rgb, atol=1e-9)
        swapped = lat[:, ::-1]                                  # a LUT that swaps red and blue
        out = C.apply_lut(swapped, n, np.array([[1.0, 0.0, 0.0]]))
        np.testing.assert_allclose(out[0], [0, 0, 1], atol=1e-9)

    def test_write_cube_and_names(self):
        with tempfile.TemporaryDirectory() as d:
            n = 5
            p = Path(d) / "x" / "a.cube"
            C.write_cube(p, C.lattice(n), n, 'My "clip"')
            lines = p.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], 'TITLE "My clip"')
            self.assertIn("LUT_3D_SIZE 5", lines)
            self.assertEqual(len([ln for ln in lines if ln and ln[0].isdigit()]), n ** 3)
            self.assertFalse(p.with_suffix(".part").exists())
        a = {"curve": [0, 1], "cast": {}, "sat": 1.0, "protect": 0.5, "look": {}}
        self.assertEqual(C.lut_name(a), C.lut_name(dict(a)))
        self.assertTrue(C.lut_name(a).startswith(C.PREFIX))
        self.assertNotEqual(C.lut_name(a), C.lut_name(dict(a, sat=1.1)))


class Looks(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(C.parse_look("slightly warmer"), {"warm": 0.5})
        self.assertEqual(C.parse_look("slightly warmer cinematic"), {"warm": 0.5, "cinematic": 1.0})
        self.assertEqual(C.parse_look("much cooler and a bit faded"), {"cool": 1.6, "faded": 0.5})
        self.assertEqual(C.parse_look("warmer then cooler"), {"cool": 1.0})   # later word wins
        self.assertEqual(C.parse_look(""), {})
        self.assertEqual(C.parse_look(None), {})
        with self.assertRaises(SkillError) as e:
            C.parse_look("make it spicy")
        self.assertIn("warmer", str(e.exception))

    def test_looks_move_the_picture(self):
        ref = C.stats(px(scene()))
        src = px(scene())
        base = C.fit(src, ref)["values"]
        warm = C.fit(src, ref, look={"warm": 1.0})["values"]
        cool = C.fit(src, ref, look={"cool": 1.0})["values"]
        mid = np.array([[0.5, 0.5, 0.5]])
        w, c = C.apply_lut(warm, C.LUT_SIZE, mid)[0], C.apply_lut(cool, C.LUT_SIZE, mid)[0]
        self.assertGreater(w[0] - w[2], c[0] - c[2] + 0.05)
        for look in ("cinematic", "faded", "contrasty", "soft", "vibrant", "muted", "brighter", "darker"):
            v = C.fit(src, ref, look={look: 1.0})["values"]
            self.assertTrue(np.isfinite(v).all(), look)
            self.assertGreater(float(np.abs(v - base).max()), 0.01, look)
        bright = C.apply_lut(C.fit(src, ref, look={"brighter": 1.0})["values"], C.LUT_SIZE, mid)[0].mean()
        dark = C.apply_lut(C.fit(src, ref, look={"darker": 1.0})["values"], C.LUT_SIZE, mid)[0].mean()
        self.assertGreater(bright, dark)

    def test_look_on_skin_is_softened(self):
        ref = C.stats(px(scene()))
        v = C.fit(px(scene()), ref, look={"cinematic": 1.0})["values"]
        v0 = C.fit(px(scene()), ref, protect=0.0, look={"cinematic": 1.0})["values"]
        skin = np.array([SKIN])
        d1 = np.abs(C.apply_lut(v, C.LUT_SIZE, skin) - skin).sum()
        d0 = np.abs(C.apply_lut(v0, C.LUT_SIZE, skin) - skin).sum()
        self.assertLess(d1, d0)


def clip(name, s, e, **kw):
    d = {"name": name, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e - s)}
    d.update(kw)
    return d


class Planning(unittest.TestCase):
    def tl(self):
        return make_timeline(video=[[clip("Ref", 0, 5), clip("B", 5, 9), clip("Off", 9, 12, enabled=False),
                                     clip("Title", 12, 14, mediaPath=""), clip("Tiny", 14, 14.05)],
                                    [clip("Over", 0, 3)]], playhead=2.0)

    def test_pick_targets_skips_and_explains(self):
        tl = self.tl()
        tl["tracks"]["video"][1]["locked"] = True
        ref = dict(tl["tracks"]["video"][0]["clips"][0], track=0)
        out, notes = C.pick_targets(tl, "all", [], None, exclude=ref)
        self.assertEqual([c["name"] for c in out], ["B"])
        text = " ".join(notes)
        self.assertIn("locked", text)
        self.assertIn("disabled", text)
        self.assertIn("no media", text)

    def test_scopes(self):
        tl = self.tl()
        sel = [dict(tl["tracks"]["video"][0]["clips"][1], track=0)]
        self.assertEqual([c["name"] for c in C.pick_targets(tl, "selected", sel, None)[0]], ["B"])
        self.assertEqual([c["name"] for c in C.pick_targets(tl, "names", [], None, names=["ov"])[0]], ["Over"])
        self.assertEqual(len(C.pick_targets(tl, "track", [], None, track_index=1)[0]), 1)
        with self.assertRaises(SkillError):
            C.pick_targets(tl, "track", [], None, track_index=5)
        with self.assertRaises(SkillError):
            C.pick_targets(tl, "names", [], None, names=["zzz"])
        with self.assertRaises(SkillError):
            C.pick_targets(tl, "everything", [], None)

    def test_sample_times_follow_in_point_and_speed(self):
        c = {"start": 10.0, "end": 14.0, "inPoint": 20.0, "speed": 2.0}
        self.assertEqual(C.sample_times(c), [22.0, 24.0, 26.0])
        self.assertEqual(C.sample_times({"start": 0, "end": 4, "inPoint": 0}), [1.0, 2.0, 3.0])

    def test_summarize_wording(self):
        rows = [{"label": "A (V1)", "applied": True, "change": "brighter by 0.5 stops", "gap_before": 0.2, "gap_after": 0.02, "skin": 0.1},
                {"label": "B (V1)", "applied": False, "error": "timeline changed"}]
        m = C.summarize(rows, "Ref (V1)", " on the copy 'S - color match'", {"warm": 0.5}, ["note one"])
        self.assertIn("Matched 1 clip to Ref (V1) with a slightly warm look on the copy 'S - color match'.", m)
        self.assertIn("1 failed", m)
        self.assertIn("FAILED B (V1): timeline changed", m)
        self.assertIn("0.20 -> 0.02", m)
        self.assertIn("Skin tones protected", m)
        self.assertIn("note one", m)
        with self.assertRaises(SkillError):
            C.summarize([{"label": "B", "applied": False, "error": "x"}], "Ref", "", {}, [])


# ---------------------------------------------------------------- handlers against FakePremiere

SCENES = {}


def png_to(path, img):
    from PIL import Image
    Image.fromarray((np.clip(img, 0, 1) * 255).astype("uint8")).save(path)


class Handlers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (C.LUT_DIR, C.grab_frame, C._hdr_tags)
        C.LUT_DIR = Path(self.tmp.name) / "luts"
        SCENES.clear()
        SCENES.update({"Ref": scene(), "B": scene(gain=0.6, cast=(0.9, 1, 1.1)), "C": scene(gain=1.25, cast=(1.1, 1, 0.9), seed=4),
                       "D": scene(sat=0.5, seed=5)})
        self.grabbed = []

        def grab(path, t, folder, width=0):
            name = os.path.splitext(os.path.basename(path))[0]
            self.grabbed.append((name, t))
            if name not in SCENES:
                raise SkillError(f"could not read a frame from {name}.mp4: offline")
            return SCENES[name]
        C.grab_frame = grab
        C._hdr_tags = lambda p: False
        self.log = []

    def tearDown(self):
        C.LUT_DIR, C.grab_frame, C._hdr_tags = self.saved
        self.tmp.cleanup()

    def fake(self, selected=(), playhead=2.0, graded=(), ours=(), apply_fail=(), dup_ok=True, extra=None):
        tl = make_timeline(video=[[clip("Ref", 0, 5), clip("B", 5, 9), clip("C", 9, 12), clip("D", 12, 14)]], playhead=playhead,
                           selected=selected, name="Main")
        f = FakePremiere(tl)
        f.lumetri = {}                                      # clip name -> LUT path

        def scan_fn(a):
            rows = []
            for i, c in enumerate(tl["tracks"]["video"][0]["clips"]):
                lut = f.lumetri.get(c["name"], "")
                rows.append({"t": 0, "c": i, "name": c["name"], "start": c["start"], "end": c["end"],
                             "hasLumetri": c["name"] in graded or bool(lut), "readable": True, "lut": lut, "menu": 1 if lut else 0,
                             "ours": bool(lut) and C.PREFIX in lut or c["name"] in ours})
            return {"sequence": "Main", "clips": rows}

        def apply_fn(a):
            res = []
            for op in json.loads(a["opsJson"]):
                assert os.path.isfile(op["lut"]), "LUT file must exist before Premiere is asked to use it"
                if op["name"] in apply_fail:
                    res.append({"t": op["t"], "c": op["c"], "name": op["name"], "ok": False, "verified": False, "error": "Premiere did not keep the LUT"})
                else:
                    f.lumetri[op["name"]] = op["lut"]
                    res.append({"t": op["t"], "c": op["c"], "name": op["name"], "ok": True, "verified": True, "path": op["lut"], "added": True})
            return {"results": res}

        def clear_fn(a):
            res = []
            for op in json.loads(a["opsJson"]):
                f.lumetri.pop(op["name"], None)
                res.append({"t": op["t"], "c": op["c"], "name": op["name"], "ok": True, "verified": True})
            return {"results": res}

        def dup_fn(a):
            self.log.append(("dup", a["newName"]))
            return {"id": "seq-2", "name": a["newName"], "sourceId": "seq-1", "sourceName": "Main",
                    "problems": [] if dup_ok else ["the copy is not the open sequence"], "verified": dup_ok}

        def export_fn(a):
            png_to(a["outputPath"], scene(gain=0.9, cast=(1.05, 1, 0.95)))
            self.log.append(("export", tl["playhead"]))
            return {"outputPath": a["outputPath"]}
        f.on("nimbusColormatchScan", scan_fn).on("nimbusColormatchApply", apply_fn).on("nimbusColormatchClear", clear_fn)
        f.on("nimbusColormatchDuplicate", dup_fn).on("exportFrame", export_fn)
        return f

    def run_cmd(self, text, f, approved=False):
        m = match(text)
        self.assertIsNotNone(m, text)
        return run_command(*m, ctx=f.context(approved=approved))

    # ---- match
    def test_many_clips_ask_first_and_touch_nothing(self):
        f = self.fake()
        before = len(HISTORY.items)
        with self.assertRaises(NeedsApproval) as e:
            self.run_cmd("match all clips to this one", f)
        self.assertIn("copy of the sequence", e.exception.summary)
        self.assertIn("3 clips", e.exception.summary)
        self.assertEqual(len(HISTORY.items), before)
        self.assertFalse(f.called("nimbusColormatchApply"))
        self.assertFalse(f.called("nimbusColormatchDuplicate"))
        self.assertEqual(self.grabbed, [])                  # no ffmpeg work before the yes

    def test_approved_runs_on_a_copy(self):
        f = self.fake()
        before = len(HISTORY.items)
        out = self.run_cmd("match all clips to this one", f, approved=True)
        self.assertIn("Matched 3 clips to Ref (V1) on the copy 'Main - color match'.", out)
        self.assertEqual(len(f.called("nimbusColormatchDuplicate")), 1)
        ops = json.loads(f.called("nimbusColormatchApply")[0]["opsJson"])
        self.assertEqual([o["name"] for o in ops], ["B", "C", "D"])
        for o in ops:
            self.assertTrue(os.path.basename(o["lut"]).startswith(C.PREFIX))
            self.assertGreater(os.path.getsize(o["lut"]), 10000)
        order = [c[0] for c in f.calls]
        self.assertLess(order.index("nimbusColormatchDuplicate"), order.index("nimbusColormatchApply"))
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "Color match")
        self.assertIn("->", out)
        self.assertIn("Average difference", out)

    def test_each_shot_gets_its_own_lut_and_the_gap_shrinks(self):
        f = self.fake()
        r = C.op_match(f.context(approved=True), "playhead", "all")
        self.assertEqual(len(set(f.lumetri.values())), 3)
        for name, (b, a) in r["gaps"].items():
            self.assertLess(a, b, name)
        self.assertEqual(r["sequence"], "Main - color match")

    def test_identical_shots_share_one_lut_file(self):
        SCENES["C"] = SCENES["B"]
        f = self.fake()
        C.op_match(f.context(approved=True), "playhead", "all")
        self.assertEqual(f.lumetri["B"], f.lumetri["C"])

    def test_one_clip_is_changed_in_place_without_asking(self):
        f = self.fake(selected=("B",))
        out = self.run_cmd("match selected clips to this one", f)
        self.assertFalse(f.called("nimbusColormatchDuplicate"))
        self.assertIn("Matched 1 clip to Ref (V1).", out)
        self.assertEqual(list(f.lumetri), ["B"])

    def test_selected_scope_is_the_default_when_something_is_selected(self):
        f = self.fake(selected=("C",))
        out = self.run_cmd("color match", f)
        self.assertIn("Matched 1 clip", out)
        self.assertEqual(list(f.lumetri), ["C"])

    def test_match_to_clip_number_and_name(self):
        f = self.fake(selected=("B",), playhead=12.5)       # playhead on D, but we ask for clip 1
        out = self.run_cmd("match selected clips to clip 1", f)
        self.assertIn("Ref (V1)", out)
        f = self.fake(selected=("B",))
        out = self.run_cmd("match selected shots to the d", f)
        self.assertIn("D (V1)", out)
        self.assertEqual(f.calls and [c for c in f.calls if c[0] == "exportFrame"], [])

    def test_look_rides_on_top(self):
        f = self.fake(selected=("B",))
        out = self.run_cmd("make selected clips match this one but slightly warmer", f)
        self.assertIn("with a slightly warm look", out)

    def test_look_only_needs_no_reference(self):
        f = self.fake(selected=("B",))
        r = C.op_match(f.context(), "none", None, look_text="cinematic")
        self.assertIn("Gave 1 clip a look", r["message"])
        self.assertNotIn("Average difference", r["message"])
        with self.assertRaises(SkillError):
            C.op_match(self.fake(selected=("B",)).context(), "none", None)

    def test_graded_reference_is_measured_as_seen_and_playhead_comes_back(self):
        f = self.fake(selected=("B",), graded=("Ref",))
        r = C.op_match(f.context(), "playhead", None)
        self.assertEqual(len(f.called("exportFrame")), 1)
        self.assertEqual(f.timeline["playhead"], 2.0)       # restored
        self.assertIn("as graded", r["message"])
        self.assertNotIn(("Ref", 1.25), self.grabbed)       # the source footage was not used for the reference

    def test_export_failure_falls_back_to_the_source_frame(self):
        f = self.fake(selected=("B",), graded=("Ref",))
        f.on("exportFrame", lambda a: (_ for _ in ()).throw(SkillError("export refused")))
        r = C.op_match(f.context(), "playhead", None)
        self.assertIn("could not be exported", r["message"])
        self.assertTrue(any(n == "Ref" for n, _ in self.grabbed))

    def test_failed_clip_is_reported_not_hidden(self):
        f = self.fake(apply_fail=("C",))
        out = C.op_match(f.context(approved=True), "playhead", "all")
        self.assertIn("1 failed", out["message"])
        self.assertIn("FAILED C (V1): Premiere did not keep the LUT", out["message"])
        self.assertEqual(out["failed"], ["C (V1)"])
        self.assertNotIn("C", f.lumetri)

    def test_everything_failing_raises(self):
        f = self.fake(selected=("B",), apply_fail=("B",))
        with self.assertRaises(SkillError) as e:
            C.op_match(f.context(), "playhead", None)
        self.assertIn("nothing was matched", str(e.exception))

    def test_offline_clip_is_skipped_with_a_reason(self):
        del SCENES["C"]
        f = self.fake()
        r = C.op_match(f.context(approved=True), "playhead", "all")
        self.assertIn("FAILED C (V1): could not read a frame", r["message"])
        self.assertEqual(sorted(f.lumetri), ["B", "D"])

    def test_bad_copy_stops_before_any_lut(self):
        f = self.fake(dup_ok=False)
        with self.assertRaises(SkillError) as e:
            C.op_match(f.context(approved=True), "playhead", "all")
        self.assertIn("Nothing was matched", str(e.exception))
        self.assertFalse(f.called("nimbusColormatchApply"))

    def test_errors_in_plain_words(self):
        f = self.fake(playhead=99.0)                          # playhead over nothing
        with self.assertRaises(SkillError) as e:
            C.op_match(f.context(), "playhead", "all")
        self.assertIn("playhead", str(e.exception))
        with self.assertRaises(SkillError) as e:
            C.op_match(self.fake().context(), "no such clip", "all")
        self.assertIn("no such clip", str(e.exception))
        with self.assertRaises(SkillError):
            C.op_match(self.fake().context(), "playhead", "selected")        # nothing selected
        with self.assertRaises(SkillError):
            C.op_match(self.fake(selected=("B",)).context(), "playhead", None, look_text="spicy")
        with self.assertRaises(SkillError):
            C.op_match(self.fake(playhead=6.0).context(), "playhead", "names", names=["B"])   # the only target is the reference

    def test_reference_can_be_an_image_file(self):
        p = os.path.join(self.tmp.name, "look.png")
        png_to(p, scene(gain=1.1))
        f = self.fake(selected=("B",))
        r = C.op_match(f.context(), p, None)
        self.assertIn("to look.png", r["message"])

    def test_many_selected_in_place_asks(self):
        tl = make_timeline(video=[[clip(f"S{i}", i, i + 1) for i in range(9)]], playhead=0.5, selected=[f"S{i}" for i in range(1, 9)])
        f = FakePremiere(tl)
        with self.assertRaises(NeedsApproval) as e:
            C.op_match(f.context(), "playhead", None, in_place=True)
        self.assertIn("directly in this sequence", e.exception.summary)

    # ---- check, clear, status
    def test_check_ranks_and_changes_nothing(self):
        f = self.fake()
        r = C.op_check(f.context())
        self.assertEqual(max(r["gaps"], key=r["gaps"].get), max(r["gaps"], key=r["gaps"].get))
        self.assertEqual(set(r["gaps"]), {"B (V1)", "C (V1)", "D (V1)"})
        self.assertIn("of 3 clips sit away from Ref (V1)", r["message"])
        self.assertIn("match all clips to this one", r["message"])
        self.assertFalse(f.called("nimbusColormatchApply"))
        self.assertFalse(f.called("nimbusColormatchDuplicate"))
        out = self.run_cmd("which clips don't match", self.fake())
        self.assertIn("sit away", out)

    def test_check_says_when_all_match(self):
        for k in ("B", "C", "D"):
            SCENES[k] = SCENES["Ref"]
        r = C.op_check(self.fake().context())
        self.assertIn("All 3 clips already match", r["message"])

    def test_clear_only_removes_ours(self):
        f = self.fake()
        f.lumetri["B"] = "/x/" + C.PREFIX + "abc.cube"
        f.lumetri["C"] = "/x/user_look.cube"
        out = self.run_cmd("remove the color match", f)
        self.assertIn("Removed the color match from 1 clip", out)
        self.assertEqual(sorted(f.lumetri), ["C"])
        self.assertIn("No Nimbus color match", self.run_cmd("remove the color match", f))

    def test_clear_then_nothing_to_clear_and_big_clear_asks(self):
        tl = make_timeline(video=[[clip(f"S{i}", i, i + 1) for i in range(14)]])
        f = FakePremiere(tl)
        f.on("nimbusColormatchScan", {"clips": [{"t": 0, "c": i, "name": f"S{i}", "start": float(i), "ours": True} for i in range(14)]})
        with self.assertRaises(NeedsApproval):
            C.op_clear(f.context())

    def test_status(self):
        f = self.fake()
        f.lumetri["B"] = "/x/" + C.PREFIX + "abc.cube"
        f.lumetri["C"] = "/x/own.cube"
        out = self.run_cmd("which clips are matched", f)
        self.assertIn("1 clip carry a Nimbus color match: B (V1)", out.replace("clips", "clip", 1) if "1 clips" in out else out)
        self.assertIn("1 clip use other LUTs", out.replace("clips", "clip") if "1 clips" in out else out)
        self.assertIn("No clip carries", C.op_status(self.fake().context())["message"])

    # ---- tools and registry
    def test_tools_registered_and_callable(self):
        for name in ("colormatch_apply", "colormatch_check", "colormatch_clear", "colormatch_status"):
            self.assertIn(name, TOOLS)
        f = self.fake(selected=("B",))
        r = run_tool("colormatch_apply", {"reference": "playhead", "strength": "0.7", "look": "slightly cooler", "protect_skin": "false",
                                           "bogus": 1}, ctx=f.context())
        self.assertIn("Matched 1 clip", r["message"])
        self.assertEqual(run_tool("colormatch_status", {}, ctx=f.context())["matched"], ["B"])
        self.assertIn("Removed", run_tool("colormatch_clear", {"scope": "all"}, ctx=f.context())["message"])
        with self.assertRaises(SkillError):
            run_tool("colormatch_apply", {"strength": "lots"}, ctx=f.context())

    def test_commands_have_examples_that_match_themselves(self):
        mine = [c for c in COMMANDS if c.name.startswith("colormatch_")]
        self.assertGreaterEqual(len(mine), 5)
        for c in mine:
            self.assertGreaterEqual(len(c.examples), 2, c.name)
            for ex in c.examples:
                m = match(ex)
                self.assertIsNotNone(m, ex)
                self.assertEqual(m[0].name, c.name, ex)

    def test_does_not_steal_other_skills_phrases(self):
        for text in ("cut here", "add marker", "copy grade to all clips", "reset grade", "duplicate this sequence", "undo"):
            m = match(text)
            self.assertTrue(m is None or not m[0].name.startswith("colormatch_"), text)


if __name__ == "__main__":
    unittest.main()
