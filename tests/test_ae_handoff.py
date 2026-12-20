"""[A12] ae/handoff.py: handoff files, live Premiere selection, the host call, phrases, comment tag. No After Effects
or Premiere needed; the host math is tested by tests/ae_handoff.cjs (run from here too)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from ae import core, handoff
from ae.core import Context, SkillError, match, run_command, run_tool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")


def clip(**kw):
    return dict({"name": "A", "mediaPath": "C:\\media\\a.mov", "inPoint": 2.0, "outPoint": 7.0, "start": 10.0, "end": 15.0,
                 "track": 0, "trackType": "video"}, **kw)


def doc(clips=None, hid="20261220-101500-ab12cd", **kw):
    return dict({"version": 1, "id": hid, "created": "2026-12-20T10:15:00+0000", "premiereProject": "C:\\Work\\Shoot.prproj",
                 "sequence": {"name": "Seq", "fps": 23.976, "width": 1920, "height": 1080}, "clips": clips or [clip()]}, **kw)


HOST_OK = {"comp": {"id": 5, "name": "A (PR x)", "width": 1920, "height": 1080, "fps": 23.976, "duration": 5.0},
           "layers": [{"index": 1, "name": "A", "clip": "A", "verified": True}], "imported": 1, "reused": 0, "missing": [],
           "flagged": [], "skipped": [], "saved": None, "saveNote": None, "folder": "From Premiere", "verified": True}


class Fake:
    def __init__(self, result=None, error=None):
        self.calls, self.result, self.error = [], result if result is not None else HOST_OK, error

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if self.error:
            raise SkillError(self.error)
        assert fn == "aeHandoffImport", fn
        return self.result


class FakePremiere:
    def __init__(self, timeline=None, project="C:\\Work\\Shoot.prproj", down=False):
        self.timeline, self.project, self.down, self.calls = timeline, project, down, []

    def call(self, fn, args=None, timeout=30.0):
        self.calls.append(fn)
        if self.down:
            raise RuntimeError("Premiere Pro is not running")
        if fn == "nimbusTimeline":
            return self.timeline
        if fn == "getProjectState":
            return {"path": self.project}
        raise AssertionError(fn)


def tl(selected=(), playhead=0.0):
    def c(i, name, s, e, sel, **kw):
        return dict({"index": i, "name": name, "start": s, "end": e, "inPoint": 1.0, "outPoint": 1.0 + (e - s), "selected": sel,
                     "enabled": True, "speed": 1.0, "mediaPath": f"C:\\m\\{name}.mov"}, **kw)
    v0 = [c(0, "one", 0, 5, "one" in selected), c(1, "two", 5, 9, "two" in selected)]
    v1 = [c(0, "over", 2, 6, "over" in selected)]
    return {"name": "Seq", "fps": 25, "width": 1920, "height": 1080, "playhead": playhead,
            "tracks": {"video": [{"index": 0, "clips": v0}, {"index": 1, "clips": v1}], "audio": [{"index": 0, "clips": []}]}}


class Env(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = os.environ.get("NIMBUS_HANDOFF_DIR")
        os.environ["NIMBUS_HANDOFF_DIR"] = self.dir
        self._pr = handoff._premiere
        handoff._premiere = lambda: None

    def tearDown(self):
        handoff._premiere = self._pr
        if self._old is None:
            os.environ.pop("NIMBUS_HANDOFF_DIR", None)
        else:
            os.environ["NIMBUS_HANDOFF_DIR"] = self._old
        shutil.rmtree(self.dir, ignore_errors=True)

    def put(self, d, age=0.0, name=None):
        p = os.path.join(self.dir, name or f"pr2ae-{d['id']}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
        if age:
            os.utime(p, (time.time() - age, time.time() - age))
        return p


class Manifest(Env):
    def test_valid_roundtrip(self):
        self.assertEqual(handoff.validate(doc())["id"], "20261220-101500-ab12cd")

    def test_bad_version(self):
        with self.assertRaisesRegex(SkillError, "version 2 is not supported"):
            handoff.validate(doc(version=2))

    def test_missing_and_bad_fields(self):
        d = doc()
        del d["clips"]
        with self.assertRaisesRegex(SkillError, "missing clips"):
            handoff.validate(d)
        with self.assertRaisesRegex(SkillError, "no clips"):
            handoff.validate(doc(clips=[]) | {"clips": []})
        with self.assertRaisesRegex(SkillError, "ends before it starts"):
            handoff.validate(doc([clip(start=5, end=1)]))
        with self.assertRaisesRegex(SkillError, "bad track"):
            handoff.validate(doc([clip(trackType="text")]))
        with self.assertRaisesRegex(SkillError, "id must be"):
            handoff.validate(doc(hid="../evil"))
        with self.assertRaisesRegex(SkillError, "must be a number"):
            handoff.validate(doc([clip(inPoint="2")]))

    def test_clip_without_media_is_allowed_for_the_host_to_flag(self):
        handoff.validate(doc([clip(mediaPath="")]))

    def test_stale_file_must_be_named(self):
        self.put(doc(), age=handoff.MAX_AGE + 60)
        with self.assertRaisesRegex(SkillError, "minutes old"):
            handoff.find_manifest(None)
        _, m = handoff.find_manifest("20261220-101500-ab12cd")      # named: any age
        self.assertEqual(m["id"], "20261220-101500-ab12cd")

    def test_newest_fresh_file_wins(self):
        self.put(doc(hid="old"), age=100)
        self.put(doc(hid="new"), age=5)
        self.assertEqual(handoff.find_manifest(None)[1]["id"], "new")

    def test_nothing_waiting_and_unknown_name(self):
        with self.assertRaisesRegex(SkillError, "no Premiere clip is waiting"):
            handoff.find_manifest(None)
        with self.assertRaisesRegex(SkillError, "no Premiere handoff named"):
            handoff.find_manifest("nope")

    def test_corrupt_file(self):
        with open(os.path.join(self.dir, "pr2ae-x.json"), "w") as f:
            f.write("{oops")
        with self.assertRaisesRegex(SkillError, "not valid JSON"):
            handoff.find_manifest("x")

    def test_named_by_path(self):
        p = self.put(doc(hid="byp"), age=5000)
        self.assertEqual(handoff.find_manifest(p)[1]["id"], "byp")

    def test_save_path(self):
        self.assertEqual(handoff.save_path("C:\\Work\\Shoot.prproj"), "C:\\Work\\Shoot_AE.aep")
        self.assertEqual(handoff.save_path("/home/u/p/Shoot.PRPROJ"), "/home/u/p/Shoot_AE.aep")
        self.assertIsNone(handoff.save_path(""))


class Live(Env):
    def test_selected_clips_across_tracks(self):
        pr = FakePremiere(tl(selected=("one", "over")))
        d, hints, how = handoff.read_live("auto", pr)
        self.assertEqual(how, "selected")
        self.assertEqual([(c["name"], c["track"]) for c in d["clips"]], [("one", 0), ("over", 1)])
        self.assertEqual(d["sequence"], {"name": "Seq", "fps": 25, "width": 1920, "height": 1080})
        self.assertEqual(d["premiereProject"], "C:\\Work\\Shoot.prproj")
        handoff.validate(d)
        self.assertEqual(hints, [{"speed": 1.0}, {"speed": 1.0}])
        self.assertNotIn("_speed", d["clips"][0])

    def test_playhead_clip_topmost_track(self):
        d, _, how = handoff.read_live("auto", FakePremiere(tl(playhead=3.0)))
        self.assertEqual(how, "playhead")
        self.assertEqual(d["clips"][0]["name"], "over")
        d, _, _ = handoff.read_live("auto", FakePremiere(tl(playhead=7.0)))
        self.assertEqual(d["clips"][0]["name"], "two")

    def test_nothing_selected_nothing_under_playhead(self):
        with self.assertRaisesRegex(SkillError, "select a clip first"):
            handoff.read_live("auto", FakePremiere(tl(playhead=50)))
        with self.assertRaisesRegex(SkillError, "no clip is selected"):
            handoff.read_live("selected", FakePremiere(tl(playhead=3)))

    def test_premiere_down_is_none(self):
        self.assertIsNone(handoff.read_live("auto", FakePremiere(down=True)))
        self.assertIsNone(handoff.read_live("auto", FakePremiere(timeline={"success": False})))

    def test_pickup_live_writes_contract_file_and_sends_one_host_call(self):
        handoff._premiere = lambda: FakePremiere(tl(selected=("one",)))
        f = Fake()
        out = run_command(match("pick up the premiere clip")[0], {}, Context(call=f))
        self.assertEqual([c[0] for c in f.calls], ["aeHandoffImport"])
        sent = json.loads(f.calls[0][1]["manifestJson"])
        self.assertEqual(sent["saveAs"], "C:\\Work\\Shoot_AE.aep")
        self.assertEqual(sent["clips"][0]["speed"], 1.0)
        files = os.listdir(self.dir)
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.dir, files[0]), encoding="utf-8") as fh:
            written = json.load(fh)
        handoff.validate(written)
        self.assertEqual(written["id"], sent["id"])
        self.assertEqual(set(written["clips"][0]), set(handoff.CLIP_KEYS))
        self.assertIn('Brought 1 clip into the comp "A (PR x)"', out)

    def test_pickup_falls_back_to_fresh_file_when_premiere_is_down(self):
        handoff._premiere = lambda: FakePremiere(down=True)
        self.put(doc(hid="fresh"), age=30)
        f = Fake()
        run_tool("ae_handoff_from_premiere", {}, Context(call=f))
        self.assertEqual(json.loads(f.calls[0][1]["manifestJson"])["id"], "fresh")

    def test_nothing_selected_uses_fresh_file_else_reports_selection_problem(self):
        handoff._premiere = lambda: FakePremiere(tl(playhead=99))
        with self.assertRaisesRegex(SkillError, "select a clip first"):
            run_tool("ae_handoff_from_premiere", {}, Context(call=Fake()))
        self.put(doc(hid="fresh"), age=30)
        f = Fake()
        run_tool("ae_handoff_from_premiere", {}, Context(call=f))
        self.assertEqual(json.loads(f.calls[0][1]["manifestJson"])["id"], "fresh")

    def test_named_handoff_skips_live(self):
        pr = FakePremiere(tl(selected=("one",)))
        handoff._premiere = lambda: pr
        self.put(doc(hid="named"), age=9999)
        f = Fake()
        run_tool("ae_handoff_from_premiere", {"handoff": "named"}, Context(call=f))
        self.assertEqual(pr.calls, [])
        self.assertEqual(json.loads(f.calls[0][1]["manifestJson"])["id"], "named")


class Import(Env):
    def run_pickup(self, result=None, error=None, d=None):
        self.put(d or doc(), age=5)
        return run_tool("ae_handoff_from_premiere", {}, Context(call=Fake(result, error)))["summary"]

    def test_names_travel_as_json_data(self):
        nasty = 'q"uote\nnew \\ \u00e9\u4e2d'
        f = Fake()
        self.put(doc([clip(name=nasty, mediaPath="C:\\m\\x \"y\".mov")]), age=5)
        run_tool("ae_handoff_from_premiere", {}, Context(call=f))
        self.assertEqual(list(f.calls[0][1]), ["manifestJson"])
        sent = json.loads(f.calls[0][1]["manifestJson"])
        self.assertEqual(sent["clips"][0]["name"], nasty)
        self.assertEqual(sent["clips"][0]["mediaPath"], 'C:\\m\\x "y".mov')

    def test_summary_reports_everything_lost(self):
        r = dict(HOST_OK, reused=1, missing=[{"name": "gone", "reason": "media file is offline or missing: C:/x"}],
                 skipped=[{"name": "nest", "reason": "nested sequence"}],
                 flagged=[{"name": "A", "lost": ["speed 200% applied as a constant layer stretch"]}],
                 layers=[{"name": "A", "verified": False}], saved="C:\\Work\\Shoot_AE.aep")
        out = self.run_pickup(r)
        for s in ("1 footage item reused", "Missing: gone", "Not brought in: nest", "speed 200%", "Timing could not be confirmed for A",
                  "saved as C:\\Work\\Shoot_AE.aep", "undo is one step"):
            self.assertIn(s, out)

    def test_nothing_imported_is_an_error_with_reasons(self):
        r = dict(HOST_OK, comp=None, layers=[], missing=[{"name": "gone", "reason": "media file is offline or missing"}])
        with self.assertRaisesRegex(SkillError, "nothing could be brought in. gone: media file is offline"):
            self.run_pickup(r)

    def test_after_effects_not_running_message(self):
        for msg in ("After Effects is not running", "the Nimbus panel is not answering", "connection refused"):
            with self.assertRaisesRegex(SkillError, "open After Effects and the Nimbus AE panel"):
                self.run_pickup(error=msg)

    def test_other_host_errors_pass_through(self):
        with self.assertRaisesRegex(SkillError, "^the handoff has no clips$"):
            self.run_pickup(error="the handoff has no clips")

    def test_one_undo_group(self):
        ctx = Context(call=Fake())
        self.put(doc(), age=5)
        before = len(core.HISTORY.items)
        run_tool("ae_handoff_from_premiere", {}, ctx)
        self.assertEqual(len(core.HISTORY.items), before + 1)
        self.assertEqual(core.HISTORY.items[-1].label, "bring in from Premiere")
        self.assertEqual(core.HISTORY.items[-1].steps, 1)

    def test_bad_scope(self):
        with self.assertRaisesRegex(SkillError, "scope is auto"):
            run_tool("ae_handoff_from_premiere", {"scope": "everything"}, Context(call=Fake()))


class Phrases(unittest.TestCase):
    def test_examples_route(self):
        for ex in ("send this clip to after effects", "pick up the premiere clip", "bring in the clip from premiere",
                   "open the premiere selection here", "premiere wali clip yahan lao"):
            m = match(ex)
            self.assertTrue(m and m[0].name == "ae_pickup_premiere", ex)

    def test_tool_registered(self):
        self.assertIn("ae_handoff_from_premiere", core.TOOLS)
        self.assertTrue(core.find_tools("premiere clip handoff"))


class CommentTag(unittest.TestCase):
    def test_roundtrip(self):
        t = handoff.format_comment("20261220-101500-ab12cd", 12.5, 3)
        self.assertEqual(t, 'nimbus-handoff {"id":"20261220-101500-ab12cd","placeAt":12.5,"track":3}')
        self.assertEqual(handoff.parse_comment(t), {"id": "20261220-101500-ab12cd", "placeAt": 12.5, "track": 3})

    def test_reads_what_the_host_writes_among_other_comment_text(self):
        host_text = 'nimbus-handoff {"id":"T1","placeAt":10,"track":0}'
        self.assertEqual(handoff.parse_comment("my note\n" + host_text + "\n"), {"id": "T1", "placeAt": 10, "track": 0})
        self.assertIsNone(handoff.parse_comment("just a comment"))
        self.assertIsNone(handoff.parse_comment('nimbus-handoff {broken'))
        self.assertIsNone(handoff.parse_comment(None))

    def test_unicode_id_free_null_values(self):
        self.assertEqual(handoff.parse_comment(handoff.format_comment("x", None, None)), {"id": "x", "placeAt": None, "track": None})


@unittest.skipUnless(NODE, "node is not installed")
class HostMath(unittest.TestCase):
    def test_host_script(self):
        r = subprocess.run([NODE, os.path.join(ROOT, "tests", "ae_handoff.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-1500:])
        self.assertIn("handoff host tests passed", r.stdout)


class SmokeFile(unittest.TestCase):
    def test_check_file_shape(self):
        spec = importlib.util.spec_from_file_location("ae_handoff_smoke", os.path.join(ROOT, "tools", "smoke_checks", "ae_handoff.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.APP, "ae")
        self.assertTrue(all(len(c) == 3 and callable(c[1]) and "mutates" in c[2] for c in mod.CHECKS))

    def test_smoke_against_the_fake_host_contract(self):
        """The smoke manifest is accepted by the Python validator and its comment tag is the reader's format."""
        spec = importlib.util.spec_from_file_location("ae_handoff_smoke2", os.path.join(ROOT, "tools", "smoke_checks", "ae_handoff.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        m = mod._manifest("C:\\x\\a.mp4", "video")
        handoff.validate(dict(m, version=1))


if __name__ == "__main__":
    unittest.main()
