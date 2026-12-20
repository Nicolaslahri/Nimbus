"""aelink: handoff schema round trip, commands, place_render with FakePremiere (which picks a free track)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import aelink as A  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

HOST_HANDOFF = {
    "premiereProject": "C:\\Users\\me\\Docs\\Edit.prproj",
    "sequence": {"name": "Seq \"1\"\n", "fps": 29.97, "width": 1920, "height": 1080},
    "clips": [{"name": "A \"cam\"\nline2", "mediaPath": "C:\\m\\a'b.mp4", "inPoint": 1.5, "outPoint": 6.0,
               "start": 10.0, "end": 14.5, "track": 1, "trackType": "video"}],
    "skipped": [], "source": "selected"}


def manifest(**kw):
    m = {"version": 1, "id": "ae-1", "created": "2026-12-20T10:00:00", "file": "", "comp": "Lower Third", "alpha": True,
         "fps": 30, "width": 1920, "height": 1080, "duration": 4.0, "placeAt": 12.0, "track": None, "sourceHandoff": None}
    m.update(kw)
    return m


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("NIMBUS_HANDOFF_DIR")
        os.environ["NIMBUS_HANDOFF_DIR"] = os.path.join(self.tmp.name, "handoff")

    def tearDown(self):
        if self.old is None:
            os.environ.pop("NIMBUS_HANDOFF_DIR", None)
        else:
            os.environ["NIMBUS_HANDOFF_DIR"] = self.old
        self.tmp.cleanup()

    def render_file(self, name="r.mov"):
        p = os.path.join(self.tmp.name, name)
        open(p, "wb").close()
        return p


class Handoff(Env):
    def test_round_trip_keeps_odd_names_exactly(self):
        doc = A.build_handoff(HOST_HANDOFF, "t-1")
        path = A.write_handoff(doc)
        self.assertTrue(path.endswith("pr2ae-t-1.json"))
        with open(path, encoding="utf-8") as f:
            back = json.load(f)
        self.assertEqual(back, doc)
        self.assertEqual(back["clips"][0]["name"], "A \"cam\"\nline2")
        self.assertEqual(back["version"], 1)
        A.validate_pr2ae(back)
        self.assertFalse([p for p in os.listdir(A.handoff_dir()) if p.endswith(".tmp")])

    def test_schema_rejects_bad_documents(self):
        good = A.build_handoff(HOST_HANDOFF, "t-2")
        for mutate in (lambda d: d.pop("clips"), lambda d: d.update(version=2), lambda d: d.update(clips=[]),
                       lambda d: d["clips"][0].pop("track"), lambda d: d["clips"][0].update(end=1.0),
                       lambda d: d["clips"][0].update(mediaPath=""), lambda d: d["clips"][0].update(trackType="x"),
                       lambda d: d["sequence"].pop("fps")):
            d = json.loads(json.dumps(good))
            mutate(d)
            with self.assertRaises(SkillError):
                A.validate_pr2ae(d)

    def test_unsafe_id_is_refused(self):
        doc = A.build_handoff(HOST_HANDOFF, "../x")
        with self.assertRaises(SkillError):
            A.write_handoff(doc)

    def test_send_writes_file_and_is_honest(self):
        f = FakePremiere(make_timeline())
        f.on("nimbusAeHandoff", HOST_HANDOFF)
        out = run_command(*match("send this clip to after effects"), ctx=f.context())
        self.assertIn("pick up the Premiere clip", out)
        self.assertIn("no public way", out)
        sent = json.loads(f.called("nimbusAeHandoff")[0]["selectionJson"])
        self.assertEqual(sent["scope"], "auto")
        files = [p for p in os.listdir(A.handoff_dir()) if p.startswith("pr2ae-")]
        self.assertEqual(len(files), 1)

    def test_send_uses_ae_bridge_when_importable(self):
        import types
        mod = types.ModuleType("aftereffects")
        mod.pickup = lambda hid: f"got {hid[:4]}"
        sys.modules["aftereffects"] = mod
        try:
            f = FakePremiere()
            f.on("nimbusAeHandoff", HOST_HANDOFF)
            out = A.send(f.context())
            self.assertIn("After Effects picked it up", out)
            self.assertNotIn("pick up the Premiere clip", out)
        finally:
            del sys.modules["aftereffects"]


class Commands(Env):
    def test_routes(self):
        cases = {"send this clip to after effects": "ae_send", "open this in after effects": "ae_send",
                 "import comp Lower Third from /h/t.aep": "ae_import_comp", "import all comps from /h/t.aep": "ae_import_all",
                 "bring in the after effects render": "ae_bring_in_render", "dynamic link status": "ae_link_status",
                 "refresh after effects comps": "ae_refresh"}
        for text, name in cases.items():
            m = match(text)
            self.assertTrue(m and m[0].name == name, (text, m and m[0].name))

    def test_import_comp_keeps_case_of_name_and_path(self):
        aep = os.path.join(self.tmp.name, "My Titles.aep")
        open(aep, "wb").close()
        f = FakePremiere()
        f.on("importAEComp", {"imported": 1, "newItems": ["Lower Third"], "verified": True, "targetBin": "root", "undoSteps": 1})
        text = f"import comp Lower Third from {aep}"
        out = run_command(*match(text), ctx=f.context(text=text))
        args = f.called("importAEComp")[0]
        self.assertEqual(args["compName"], "Lower Third")
        self.assertEqual(args["aepPath"], aep)
        self.assertIn("Imported", out)

    def test_import_comp_unconfirmed_says_so(self):
        aep = os.path.join(self.tmp.name, "t.aep")
        open(aep, "wb").close()
        f = FakePremiere().on("importAEComp", {"imported": 0, "newItems": [], "verified": False})
        self.assertIn("unverified", A.import_comp(f.context(), aep, "X"))

    def test_import_rejects_non_aep_and_missing(self):
        f = FakePremiere()
        with self.assertRaises(SkillError):
            A.import_comp(f.context(), os.path.join(self.tmp.name, "x.aep.bak"), "X")
        with self.assertRaises(SkillError):
            A.import_comp(f.context(), os.path.join(self.tmp.name, "nope.aep"), "X")
        self.assertEqual(f.calls, [])

    def test_import_all_passes_comp_list_as_json(self):
        aep = os.path.join(self.tmp.name, "t.aepx")
        open(aep, "wb").close()
        f = FakePremiere().on("importAllAEComps", {"imported": 2, "newItems": ["a", "b"], "verified": True, "targetBin": "root"})
        A.import_all(f.context(), aep, comps=['a"b', "c\nd"])
        self.assertEqual(json.loads(f.called("importAllAEComps")[0]["compNamesJson"]), ['a"b', "c\nd"])

    def test_status_and_refresh(self):
        f = FakePremiere()
        f.on("getDynamicLinkStatus", {"linkedItems": [{"name": "Comp 1", "offline": False}, {"name": "Comp 2", "offline": True}], "scanned": 9})
        out = run_command(*match("dynamic link status"), ctx=f.context())
        self.assertIn("2 After Effects links", out)
        self.assertIn("Offline: Comp 2", out)
        f.on("refreshAllDynamicLinks", {"linked": 2, "refreshedCount": 1, "failed": ["Comp 2"]})
        out = run_command(*match("refresh after effects comps"), ctx=f.context())
        self.assertIn("Refreshed 1 of 2", out)
        self.assertIn("Comp 2", out)


class PlaceRender(Env):
    def fake_place(self, tl, locked=()):
        """nimbusAePlace as the host does it: first unlocked free track above base."""
        f = FakePremiere(tl)

        def place(a):
            tracks = f.timeline["tracks"]["video"]
            at, span = a["placeAt"], a["seconds"] or 3

            def free(t, x, y):
                return all(not (c["start"] < y and c["end"] > x) for c in t["clips"])
            base = a["track"]
            if base < 0:
                base = max([t["index"] for t in tracks if not free(t, at, at + 0.04)] or [-1])
            cand = base + 1
            while cand < len(tracks) and (cand in locked or not free(tracks[cand], at, at + span)):
                cand += 1
            if cand >= len(tracks):
                tracks.append({"index": cand, "name": f"V{cand + 1}", "locked": False, "clips": []})
            tracks[cand]["clips"].append({"name": a["label"], "start": at, "end": at + span})
            return {"trackIndex": cand, "name": a["label"], "start": at, "end": at + span, "verified": True, "undoSteps": 2}
        f.on("nimbusAePlace", place)
        return f

    def test_picks_first_free_track_above(self):
        tl = make_timeline(video=[[("A", 0, 20)], [("Title", 10, 15)], []])
        f = self.fake_place(tl, locked=(2,))
        out = A.place_render(f.context(), manifest(file=self.render_file()))
        self.assertIn("V4", out)           # V1 and V2 busy at 12s, V3 locked -> new V4
        self.assertIn("Placed", out)
        self.assertEqual(f.called("nimbusAePlace")[0]["track"], -1)

    def test_free_v2_used_when_free(self):
        f = self.fake_place(make_timeline(video=[[("A", 0, 20)], []]))
        out = A.place_render(f.context(), manifest(file=self.render_file()))
        self.assertIn("V2", out)

    def test_source_track_is_the_base(self):
        f = self.fake_place(make_timeline(video=[[("A", 0, 20)], [], []]))
        A.place_render(f.context(), manifest(file=self.render_file(), track=1))
        self.assertEqual(f.called("nimbusAePlace")[0]["track"], 1)

    def test_playhead_used_when_place_at_null(self):
        tl = make_timeline(video=[[("A", 0, 20)]], playhead=7.0)
        f = self.fake_place(tl)
        A.place_render(f.context(), manifest(file=self.render_file(), placeAt=None))
        self.assertEqual(f.called("nimbusAePlace")[0]["placeAt"], 7.0)

    def test_one_undo_group(self):
        f = self.fake_place(make_timeline(video=[[("A", 0, 20)]]))
        ctx = f.context()
        A.place_render(ctx, manifest(file=self.render_file()))
        self.assertEqual(ctx.steps, 2)

    def test_missing_file_and_bad_manifest(self):
        f = self.fake_place(make_timeline())
        with self.assertRaises(SkillError):
            A.place_render(f.context(), manifest(file="/nowhere/r.mov"))
        with self.assertRaises(SkillError):
            A.place_render(f.context(), manifest(file=self.render_file(), track=-2))
        with self.assertRaises(SkillError):
            A.place_render(f.context(), {"version": 1})

    def test_unverified_placement_is_not_claimed(self):
        f = FakePremiere().on("nimbusAePlace", {"trackIndex": 0, "name": "x", "start": 1.0, "end": 2.0, "verified": False})
        self.assertIn("unverified", A.place_render(f.context(), manifest(file=self.render_file())))

    def test_bring_in_takes_newest_valid_and_marks_it_placed(self):
        d = A.handoff_dir()
        old = os.path.join(d, "ae2pr-old.json")
        new = os.path.join(d, "ae2pr-new.json")
        broken = os.path.join(d, "ae2pr-zzbroken.json")
        for p, m in ((old, manifest(id="old", file=self.render_file("o.mov"))), (new, manifest(id="new", file=self.render_file("n.mov")))):
            with open(p, "w") as fh:
                json.dump(m, fh)
        with open(broken, "w") as fh:
            fh.write("{not json")
        os.utime(old, (1000, 1000))
        os.utime(new, (2000, 2000))
        os.utime(broken, (500, 500))
        f = self.fake_place(make_timeline(video=[[]]))
        out = run_command(*match("bring in the after effects render"), ctx=f.context())
        self.assertIn("Placed", out)
        self.assertTrue(f.called("nimbusAePlace")[0]["path"].endswith("n.mov"))
        self.assertTrue(os.path.exists(new + ".placed") and not os.path.exists(new))
        # second call takes the next one (old), never the placed render again
        run_command(*match("bring in the after effects render"), ctx=f.context())
        self.assertTrue(f.called("nimbusAePlace")[1]["path"].endswith("o.mov"))

    def test_no_manifest(self):
        with self.assertRaises(SkillError):
            A.bring_in(FakePremiere().context())

    def test_source_handoff_filter(self):
        d = A.handoff_dir()
        with open(os.path.join(d, "ae2pr-a.json"), "w") as fh:
            json.dump(manifest(id="a", file="/x", sourceHandoff="pr-1"), fh)
        with open(os.path.join(d, "ae2pr-b.json"), "w") as fh:
            json.dump(manifest(id="b", file="/y", sourceHandoff="pr-2"), fh)
        _, m = A.latest_manifest("pr-1")
        self.assertEqual(m["id"], "a")


class Tools(Env):
    def test_tools_registered(self):
        for n in ("ae_send", "ae_import_comp", "ae_place_render", "ae_link_status"):
            self.assertIn(n, editing.TOOLS)

    def test_link_status_tool_refresh_flag(self):
        f = FakePremiere().on("refreshAllDynamicLinks", {"linked": 0})
        self.assertIn("No After Effects comps", run_tool("ae_link_status", {"refresh_all": True}, f.context()))


if __name__ == "__main__":
    unittest.main()
