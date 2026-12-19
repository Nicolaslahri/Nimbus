"""ae/comps.py: scale math, naming, phrase parsing, the specs sent to the host, and the host JSX through node."""
import itertools
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ae  # noqa: E402,F401
from ae import comps as C  # noqa: E402
from ae import platforms as P  # noqa: E402
from ae.core import Context, SkillError, match, run_command, run_tool  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeHost:
    """Records host calls; answers aeSnapshot with a comp and each comp function with a plausible read-back."""

    def __init__(self, comp=(1920, 1080, 30.0)):
        self.calls = []
        self.comp = {"id": 5, "name": "Main", "width": comp[0], "height": comp[1], "fps": comp[2], "duration": 12.0}

    def __call__(self, fn, args, timeout=30):
        self.calls.append((fn, args))
        if fn == "aeSnapshot":
            return {"comp": dict(self.comp) if self.comp else None, "layers": [], "project": {}}
        spec = json.loads(args["specJson"])
        if fn == "aeCompCreate":
            return {"id": 9, "name": spec.get("name", "Nimbus Comp"), "width": spec.get("width", 1920), "height": spec.get("height", 1080),
                    "fps": spec.get("fps", 30), "duration": spec.get("duration", 10), "layers": ["a"] if spec.get("fromSelection") else [],
                    "verified": True}
        if fn == "aeCompVariant":
            return {"source": self.comp, "variants": [{"id": 10 + i, "name": f"Main - {t['label']}", "width": t["width"], "height": t["height"],
                                                       "verified": True, "warnings": []} for i, t in enumerate(spec["targets"])]}
        if fn == "aeCompSafeZone":
            if spec["show"] is False:
                return {"shown": False, "removed": 1, "comp": "Main"}
            s = P.fractions_px(spec["safe"], 1080, 1920)
            return {"shown": True, "rect": {"x": s["left"], "y": s["top"], "w": 1080 - s["left"] - s["right"], "h": 1920 - s["top"] - s["bottom"]},
                    "comp": "Main", "label": spec["label"]}
        if fn == "aeCompSettings":
            return {"id": 5, "name": "Main", "width": spec.get("width", 1920), "height": spec.get("height", 1080), "fps": spec.get("fps", 30),
                    "duration": spec.get("duration", 12), "changed": sorted(spec), "verified": True}
        raise AssertionError(fn)

    def spec(self, fn):
        return json.loads([a for f, a in self.calls if f == fn][-1]["specJson"])


def say(text, host=None):
    host = host or FakeHost()
    m = match(text)
    assert m, f"no command for {text!r}"
    cmd, slots = m
    return run_command(cmd, slots, Context(call=host, text=text)), host, cmd.name


class Math(unittest.TestCase):
    def test_cover_fit_every_pair(self):
        sizes = {(v["width"], v["height"]) for v in P.PLATFORMS.values()} | {(3840, 2160), (1280, 720), (1000, 3000)}
        for (sw, sh), (dw, dh) in itertools.product(sizes, sizes):
            cov, fit = C.cover_scale(sw, sh, dw, dh), C.fit_scale(sw, sh, dw, dh)
            self.assertGreaterEqual(cov + 1e-9, fit)
            # cover: the scaled source reaches both edges; fit: it touches at least one edge and never overflows
            self.assertGreaterEqual(sw * cov / 100 + 1e-6, dw)
            self.assertGreaterEqual(sh * cov / 100 + 1e-6, dh)
            self.assertLessEqual(sw * fit / 100, dw + 1e-6)
            self.assertLessEqual(sh * fit / 100, dh + 1e-6)
            self.assertTrue(abs(sw * fit / 100 - dw) < 1e-6 or abs(sh * fit / 100 - dh) < 1e-6)
            self.assertTrue(abs(sw * cov / 100 - dw) < 1e-6 or abs(sh * cov / 100 - dh) < 1e-6)
            if sw * dh == sh * dw:
                self.assertAlmostEqual(cov, fit)

    def test_known_values(self):
        self.assertAlmostEqual(C.cover_scale(1920, 1080, 1080, 1920), 177.7777, places=3)
        self.assertAlmostEqual(C.fit_scale(1920, 1080, 1080, 1920), 56.25)
        self.assertAlmostEqual(C.cover_scale(1920, 1080, 1080, 1080), 100.0)
        self.assertAlmostEqual(C.fit_scale(1920, 1080, 1080, 1350), 56.25)
        self.assertAlmostEqual(C.cover_scale(1080, 1920, 1920, 1080), 177.7777, places=3)
        self.assertAlmostEqual(C.scale_for(1920, 1080, 1080, 1920, "fit"), 56.25)

    def test_unique_name(self):
        self.assertEqual(C.unique_name("Comp", []), "Comp")
        self.assertEqual(C.unique_name("Comp", ["Comp"]), "Comp 2")
        self.assertEqual(C.unique_name("Comp", ["comp", "Comp 2", "COMP 3"]), "Comp 4")

    def test_targets_skip_source_and_dupes(self):
        ts = C.targets_for(["reels", "reels", "square", "youtube"], (1920, 1080))
        self.assertEqual([t["key"] for t in ts], ["reels", "square"])
        self.assertEqual(ts[0]["safe"], P.PLATFORMS["reels"]["safe"])
        self.assertEqual(C.targets_for(["bogus"]), [])

    def test_default_safe(self):
        self.assertEqual(C.default_safe(1080, 1920)[0], P.safe_fractions(P.VERTICAL))
        self.assertEqual(C.default_safe(1920, 1080)[0], P.PLATFORMS["youtube"]["safe"])
        self.assertEqual(C.default_safe(1000, 1000)[1], "Square 1:1")

    def test_colors(self):
        self.assertEqual(C.color("black"), [0, 0, 0])
        self.assertEqual(C.color("#ff8000"), [1.0, 0.502, 0.0])
        with self.assertRaises(SkillError):
            C.color("mauve-ish")


class Create(unittest.TestCase):
    def test_from_selection(self):
        out, h, name = say("make a comp from this")
        self.assertEqual(name, "ae_comp_from_selection")
        self.assertEqual(h.spec("aeCompCreate"), {"fromSelection": True, "sequence": False})
        self.assertIn("1 layer", out)
        say("new comp from these clips end to end", h)
        self.assertTrue(h.spec("aeCompCreate")["sequence"])

    def test_916(self):
        out, h, _ = say("new 9:16 comp")
        s = h.spec("aeCompCreate")
        self.assertEqual((s["width"], s["height"]), (1080, 1920))
        self.assertNotIn("fps", s)                      # the host defaults to 30 (or the footage rate)
        self.assertIn("1080x1920", out)

    def test_explicit_size_and_fps(self):
        _, h, _ = say("9:16 comp 1080x1920 30 fps")
        s = h.spec("aeCompCreate")
        self.assertEqual((s["width"], s["height"], s["fps"]), (1080, 1920, 30.0))
        self.assertNotIn("duration", s)                 # "30 fps" must not read as 30 seconds
        _, h, _ = say("new comp 1280x720 24 fps for 12 seconds")
        s = h.spec("aeCompCreate")
        self.assertEqual((s["width"], s["height"], s["fps"], s["duration"]), (1280, 720, 24.0, 12.0))

    def test_square_duration(self):
        _, h, _ = say("new square comp 10 seconds")
        s = h.spec("aeCompCreate")
        self.assertEqual((s["width"], s["height"], s["duration"]), (1080, 1080, 10.0))
        self.assertTrue(s["name"].startswith("Square"))

    def test_hinglish(self):
        _, h, name = say("reels size ka comp banao")
        self.assertEqual(name, "ae_new_comp")
        self.assertEqual((h.spec("aeCompCreate")["width"], h.spec("aeCompCreate")["height"]), (1080, 1920))

    def test_ratio_words(self):
        for text, size in (("make a new vertical comp at 24 fps", (1080, 1920)), ("new 4:5 comp", (1080, 1350)), ("new 16:9 comp", (1920, 1080)),
                           ("new tiktok comp", (1080, 1920)), ("new 1:1 comp", (1080, 1080))):
            _, h, _ = say(text)
            s = h.spec("aeCompCreate")
            self.assertEqual((s["width"], s["height"]), size, text)

    def test_unknown_ratio(self):
        with self.assertRaises(SkillError):
            say("new 7:3 comp")

    def test_tool(self):
        h = FakeHost()
        r = run_tool("ae_comp_create", {"platform": "reels", "duration": 15, "fps": 24, "background": "black", "safe_zones": True,
                                        "from_selection": True, "sequence": True}, Context(call=h))
        s = h.spec("aeCompCreate")
        self.assertEqual((s["width"], s["height"], s["fps"], s["duration"]), (1080, 1920, 24.0, 15.0))
        self.assertEqual(s["bg"], [0, 0, 0])
        self.assertEqual(s["safe"], P.PLATFORMS["reels"]["safe"])
        self.assertTrue(s["fromSelection"] and s["sequence"])
        self.assertIn("summary", r)
        with self.assertRaises(SkillError):
            run_tool("ae_comp_create", {"platform": "myspace"}, Context(call=h))

    def test_footage_derived_when_nothing_given(self):
        h = FakeHost()
        run_tool("ae_comp_create", {"from_selection": True}, Context(call=h))
        s = h.spec("aeCompCreate")
        for k in ("width", "height", "fps", "duration"):
            self.assertNotIn(k, s)                      # the host reads them off the selected footage

    def test_undo_bookkeeping(self):
        from ae.core import HISTORY
        before = len(HISTORY.items)
        say("new square comp")
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1].steps, 1)


class Variants(unittest.TestCase):
    def test_vertical(self):
        out, h, name = say("make a vertical version")
        self.assertEqual(name, "ae_make_variants")
        s = h.spec("aeCompVariant")
        self.assertEqual([t["key"] for t in s["targets"]], ["shorts"])
        self.assertEqual((s["method"], s["mode"]), ("precomp", "fill"))
        self.assertIn("1 version", out)

    def test_reels_and_square(self):
        _, h, _ = say("make reels and square versions")
        self.assertEqual([t["key"] for t in h.spec("aeCompVariant")["targets"]], ["reels", "square"])

    def test_all_social_skips_source_size(self):
        out, h, name = say("make all social sizes")
        self.assertEqual(name, "ae_make_all_social")
        self.assertEqual([t["key"] for t in h.spec("aeCompVariant")["targets"]], ["shorts", "square", "portrait45"])
        h2 = FakeHost(comp=(1080, 1920, 30.0))
        say("make all social sizes", h2)
        self.assertEqual([t["key"] for t in h2.spec("aeCompVariant")["targets"]], ["youtube", "square", "portrait45"])
        self.assertIn("3 versions", out)

    def test_options(self):
        _, h, _ = say("make a square version with blurred background")
        self.assertEqual(h.spec("aeCompVariant")["mode"], "fit")
        _, h, _ = say("make a square version fit without blur")
        s = h.spec("aeCompVariant")
        self.assertEqual((s["mode"], s["blurFill"]), ("fit", False))
        _, h, _ = say("make a vertical version deep")
        self.assertEqual(h.spec("aeCompVariant")["method"], "deep")

    def test_same_size_refused(self):
        with self.assertRaises(SkillError):
            say("make a youtube version")

    def test_no_comp(self):
        h = FakeHost()
        h.comp = None
        with self.assertRaises(SkillError):
            run_tool("ae_comp_variant", {"targets": "reels"}, Context(call=h))

    def test_tool(self):
        h = FakeHost()
        r = run_tool("ae_comp_variant", {"targets": ["reels", "square"], "mode": "fit", "method": "deep", "safe_zones": True}, Context(call=h))
        s = h.spec("aeCompVariant")
        self.assertEqual((s["method"], s["mode"], s["safeZone"]), ("deep", "fit", True))
        self.assertEqual(len(r["variants"]), 2)
        run_tool("ae_comp_variant", {"targets": "all"}, Context(call=h))
        self.assertEqual(len(h.spec("aeCompVariant")["targets"]), 3)
        with self.assertRaises(SkillError):
            run_tool("ae_comp_variant", {"targets": ["nope"]}, Context(call=h))

    def test_warning_and_unverified_text(self):
        s = C._variant_sentence({"variants": [{"name": "A", "verified": False, "warnings": ["left Camera 1 unchanged"]}]})
        self.assertIn("different size for A", s)
        self.assertIn("Left camera 1 unchanged", s)


class SafeZones(unittest.TestCase):
    def test_show_for_platform(self):
        out, h, _ = say("show safe zones for reels")
        s = h.spec("aeCompSafeZone")
        self.assertEqual(s["safe"], P.PLATFORMS["reels"]["safe"])
        self.assertIs(s["show"], True)
        self.assertIn("885x1171 at 65,269", out)

    def test_show_default_uses_comp_shape(self):
        _, h, _ = say("show safe zones", FakeHost(comp=(1080, 1920, 30)))
        self.assertEqual(h.spec("aeCompSafeZone")["safe"], P.safe_fractions(P.VERTICAL))
        _, h, _ = say("show safe zones", FakeHost(comp=(1920, 1080, 30)))
        self.assertEqual(h.spec("aeCompSafeZone")["safe"], P.PLATFORMS["youtube"]["safe"])

    def test_hide_and_toggle(self):
        out, h, _ = say("hide safe zones")
        self.assertIs(h.spec("aeCompSafeZone")["show"], False)
        self.assertIn("Removed", out)
        _, h, _ = say("toggle safe zones")
        self.assertEqual(h.spec("aeCompSafeZone")["show"], "toggle")

    def test_tool(self):
        h = FakeHost()
        r = run_tool("ae_comp_safe_zones", {"platform": "tiktok"}, Context(call=h))
        self.assertEqual(h.spec("aeCompSafeZone")["label"], "TikTok")
        self.assertTrue(r["shown"])
        with self.assertRaises(SkillError):
            run_tool("ae_comp_safe_zones", {"platform": "x"}, Context(call=h))


class Settings(unittest.TestCase):
    def test_duration(self):
        _, h, _ = say("make the comp 15 seconds")
        self.assertEqual(h.spec("aeCompSettings"), {"duration": 15.0})
        _, h, _ = say("make the comp 2 minutes")
        self.assertEqual(h.spec("aeCompSettings"), {"duration": 120.0})

    def test_fps_size_trim_work_bg(self):
        for text, want in (("set comp to 60 fps", {"fps": 60.0}), ("set comp size to 1080x1350", {"width": 1080, "height": 1350}),
                           ("trim comp to work area", {"trimToWork": True}), ("set work area to layers", {"workToLayers": True}),
                           ("set comp background white", {"bg": [1, 1, 1]})):
            _, h, name = say(text)
            self.assertEqual(name, "ae_comp_settings_cmd", text)
            self.assertEqual(h.spec("aeCompSettings"), want, text)

    def test_tool(self):
        h = FakeHost()
        run_tool("ae_comp_settings", {"width": 1080, "height": 1080, "fps": 24, "trim_to_work_area": True}, Context(call=h))
        self.assertEqual(h.spec("aeCompSettings"), {"width": 1080, "height": 1080, "fps": 24.0, "trimToWork": True})
        for bad in ({}, {"width": 100}):
            with self.assertRaises(SkillError):
                run_tool("ae_comp_settings", bad, Context(call=h))


class Registry(unittest.TestCase):
    def test_tools_and_no_clash(self):
        from ae.core import TOOLS, find_tools
        for t in ("ae_comp_create", "ae_comp_variant", "ae_comp_settings", "ae_comp_safe_zones"):
            self.assertIn(t, TOOLS)
        self.assertEqual(find_tools("make a vertical reels version of the comp")[0]["name"], "ae_comp_variant")

    def test_comp_phrases_do_not_steal_state_phrases(self):
        for text in ("what comp is this", "how long is this comp", "list layers"):
            m = match(text)
            self.assertTrue(m is None or not m[0].name.startswith(("ae_new_comp", "ae_comp_settings", "ae_comp_from"))), text


class SmokeFile(unittest.TestCase):
    """The live smoke checks run against a stub that behaves like the host (and always cleans up)."""

    def test_checks_pass_and_clean_up(self):
        sys.path.insert(0, os.path.join(ROOT, "tools", "smoke_checks"))
        import ae_comps as smoke
        comps, removed = {}, []

        def call(fn, args=None, timeout=30):
            spec = json.loads((args or {}).get("specJson", "{}"))
            if fn == "aeCompCaps":
                return {k: True for k in ("duplicate", "openInViewer", "guideLayer", "addNull", "gaussianBlur", "itemByID", "selection")}
            if fn == "aeCompCreate":
                c = {"id": len(comps) + 1, "name": spec["name"], "width": spec["width"], "height": spec["height"], "fps": spec["fps"],
                     "duration": spec["duration"], "verified": True}
                comps[c["id"]] = c
                return c
            if fn == "aeCompVariant":
                src, out = comps[spec["compId"]], []
                for t in spec["targets"]:
                    c = {"id": len(comps) + 1, "name": "v", "width": t["width"], "height": t["height"], "fps": src["fps"],
                         "duration": src["duration"], "verified": True}
                    comps[c["id"]] = c
                    out.append(c)
                return {"variants": out}
            if fn == "aeCompInfo":
                return comps[spec["compId"]]
            if fn == "aeCompSafeZone":
                if spec["show"]:
                    return {"shown": True, "rect": {"x": 65, "y": 269, "w": 885, "h": 1171}}
                return {"shown": False, "removed": 1}
            if fn == "aeCompSettings":
                comps[spec["compId"]].update({"fps": spec["fps"], "duration": spec["duration"]})
                return {**comps[spec["compId"]], "verified": True}
            if fn == "aeCompRemove":
                removed.extend(spec["ids"])
                return {"removed": [], "skipped": []}
            raise AssertionError(fn)

        for name, fn, opts in smoke.CHECKS:
            self.assertTrue(isinstance(fn(call), str), name)
        self.assertEqual(len(removed), 4)                  # create + variant in two checks, every scratch comp removed

    def test_failure_still_removes(self):
        sys.path.insert(0, os.path.join(ROOT, "tools", "smoke_checks"))
        import ae_comps as smoke
        removed = []

        def call(fn, args=None, timeout=30):
            spec = json.loads((args or {}).get("specJson", "{}"))
            if fn == "aeCompCreate":
                return {"id": 1, "width": 10, "height": 10, "verified": False}
            if fn == "aeCompRemove":
                removed.extend(spec["ids"])
                return {}
            raise AssertionError(fn)

        with self.assertRaises(AssertionError):
            smoke.check_create_variant(call)
        self.assertEqual(removed, [1])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class HostThroughNode(unittest.TestCase):
    def test_cjs(self):
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_comps.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Passed: ae comps", r.stdout)


if __name__ == "__main__":
    unittest.main()
