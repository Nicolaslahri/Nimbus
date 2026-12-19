"""Project skill: planning logic without Premiere, then handlers against a small stateful fake project panel."""
import copy
import datetime as dt
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import project as pj  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def ms(y, m, d):
    return dt.datetime(y, m, d, 12, 0).timestamp() * 1000


def item(id_, name, bin="", path=None, **kw):
    row = {"id": id_, "name": name, "bin": bin, "isBin": False, "isSequence": False, "mediaPath": path if path is not None else f"D:/Shoot/{name}",
           "offline": False, "label": 0, "uses": 0, "sequences": {}}
    row.update(kw)
    return row


def bin_(id_, name, bin="", children=0):
    return {"id": id_, "name": name, "bin": bin, "isBin": True, "children": children}


class FakeProject:
    """Holds project items; answers scan/apply/find like the jsx does (moves update the bin, etc.)."""

    def __init__(self, items, selection=(), disk=()):
        self.items = copy.deepcopy(items)
        self.selection = list(selection)
        self.disk = list(disk)          # files on "disk": {name, path, size, modified}
        self.undo = 0
        self.fail_ids = set()

    def attach(self, fake: FakePremiere):
        fake.on("nimbusProjectScan", self.scan).on("nimbusProjectApply", self.apply).on("nimbusProjectFindFiles", self.find)
        return fake

    def scan(self, args):
        spec = json.loads(args["specJson"])
        out = []
        for i in self.items:
            row = dict(i)
            if not spec.get("files"):
                row.pop("size", None), row.pop("modified", None)
            if spec.get("usage") == "none":
                row.pop("uses", None), row.pop("sequences", None)
            out.append(row)
        return {"items": out, "selection": self.selection, "project": "P"}

    def _by_id(self, id_):
        return next((i for i in self.items if i["id"] == id_), None)

    def apply(self, args):
        results, undo = [], 0
        for op in json.loads(args["specJson"])["ops"]:
            it = self._by_id(op.get("id"))
            res = {"op": op["op"], "id": op.get("id", ""), "ok": True, "changed": False, "verified": True}
            if op.get("id") in self.fail_ids:
                res.update(ok=False, verified=False, error="Premiere refused")
            elif op["op"] == "move":
                if it["bin"] != op["bin"]:
                    self._ensure_bins(op["bin"])
                    it["bin"] = op["bin"]
                    res["changed"] = True
                    undo += 1
            elif op["op"] == "rename":
                res["changed"] = it["name"] != op["name"]
                it["name"] = op["name"]
                undo += res["changed"]
            elif op["op"] == "label":
                res["changed"] = it["label"] != op["color"]
                it["label"] = op["color"]
                undo += res["changed"]
            elif op["op"] == "relink":
                it["mediaPath"], it["offline"] = op["path"], False
                res["changed"] = True
                undo += 1
            elif op["op"] == "deleteBin":
                self.items.remove(it)
                res["changed"] = True
                undo += 1
            results.append(res)
        self.undo += undo
        return {"results": results, "done": len([r for r in results if r["ok"]]), "total": len(results), "undoSteps": undo,
                "binsCreated": 0, "verified": all(r["verified"] for r in results)}

    def _ensure_bins(self, path):
        parts = path.split("/")
        for k in range(1, len(parts) + 1):
            parent, name = "/".join(parts[:k - 1]), parts[k - 1]
            if not any(i["isBin"] and i["bin"] == parent and i["name"] == name for i in self.items):
                self.items.append(bin_(f"bin-{path}-{k}", name, parent))

    def find(self, args):
        spec = json.loads(args["specJson"])
        want = {n.lower() for n in spec["names"]}
        stems = {pj.stem_of(n).lower() for n in want}
        found = []
        for f in self.disk:
            if not any(f["path"].startswith(r) for r in spec["roots"]):
                continue
            low = f["name"].lower()
            how = "name" if low in want else "stem" if pj.stem_of(low) in stems else ""
            if how:
                found.append(dict(f, match=how))
        return {"found": found, "scanned": len(self.disk), "truncated": False, "badRoots": []}


def setup(items, selection=(), disk=(), timeline=None):
    proj = FakeProject(items, selection, disk)
    fake = proj.attach(FakePremiere(timeline or make_timeline()))
    return proj, fake


def run(text, fake, **kw):
    cmd, slots = match(text)
    return run_command(cmd, slots, fake.context(**kw))


class Pure(unittest.TestCase):
    def test_media_type(self):
        self.assertEqual(pj.media_type(item("1", "a.MOV")), "video")
        self.assertEqual(pj.media_type(item("1", "a.wav")), "audio")
        self.assertEqual(pj.media_type(item("1", "a.png")), "image")
        self.assertEqual(pj.media_type(item("1", "a.psd")), "graphic")
        self.assertEqual(pj.media_type(item("1", "Title 01", path="")), "graphic")
        self.assertEqual(pj.media_type(item("1", "x.bin")), "other")
        self.assertEqual(pj.media_type(item("1", "Main", isSequence=True, path="")), "sequence")
        self.assertEqual(pj.media_type(bin_("b", "B")), "bin")

    def test_paths(self):
        self.assertEqual(pj.basename("D:\\Shoot\\day1\\A001.mov"), "A001.mov")
        self.assertEqual(pj.dirname("D:\\Shoot\\day1\\A001.mov"), "D:/Shoot/day1")
        self.assertEqual(pj.dirname("/a.mov"), "/")

    def test_norm_by(self):
        self.assertEqual(pj.norm_by(None), ("type", "month"))
        self.assertEqual(pj.norm_by("date"), ("date", "month"))
        self.assertEqual(pj.norm_by("day"), ("date", "day"))
        self.assertEqual(pj.norm_by("type and date"), ("type_date", "month"))
        with self.assertRaises(SkillError):
            pj.norm_by("colour")

    def test_plan_organize_by_type_only_loose(self):
        items = [item("1", "a.mov"), item("2", "b.wav"), item("3", "c.png"), item("4", "Main", isSequence=True, path=""),
                 item("5", "kept.mov", bin="Mine"), bin_("b1", "Mine"), item("6", "t.mov", bin="")]
        moves = pj.plan_organize(items, "type", "loose")
        self.assertEqual({m["id"]: m["to"] for m in moves}, {"1": "Video", "2": "Audio", "3": "Images", "4": "Sequences", "6": "Video"})
        moves_all = pj.plan_organize(items, "type", "all")
        self.assertIn("5", {m["id"] for m in moves_all})

    def test_plan_organize_skips_right_place_and_reuses_bin_spelling(self):
        items = [item("1", "a.mov", bin="video"), bin_("b", "video"), item("2", "b.mov")]
        moves = pj.plan_organize(items, "type", "all")
        self.assertEqual([(m["id"], m["to"]) for m in moves], [("2", "video")])      # existing spelling reused

    def test_plan_organize_by_date(self):
        items = [item("1", "a.mov", modified=ms(2025, 3, 14)), item("2", "b.mov", modified=ms(2025, 4, 2)), item("3", "c.mov"),
                 item("4", "d.wav", modified=ms(2025, 3, 20))]
        self.assertEqual({m["id"]: m["to"] for m in pj.plan_organize(items, "date")},
                         {"1": "2025-03", "2": "2025-04", "3": "Undated", "4": "2025-03"})
        self.assertEqual(pj.plan_organize(items, "type_date")[3]["to"], "Audio/2025-03")
        self.assertEqual(pj.plan_organize(items, "date", gran="day")[0]["to"], "2025-03-14")
        self.assertEqual(pj.plan_organize(items, "date", gran="year")[0]["to"], "2025")

    def test_find_unused(self):
        items = [item("1", "a.mov", uses=2), item("2", "b.mov"), item("3", "Main", isSequence=True, path=""), item("4", "c.mov", bin="Unused"),
                 bin_("b", "Unused")]
        self.assertEqual([i["id"] for i in pj.find_unused(items)], ["2", "4"])
        self.assertEqual([i["id"] for i in pj.find_unused(items, skip_bin="unused")], ["2"])

    def test_find_duplicates(self):
        items = [item("1", "a.mov", path="D:/x/a.mov", uses=1), item("2", "a copy", path="d:\\x\\a.mov"),
                 item("3", "b.mov", path="D:/x/b.mov", size=100), item("4", "b.mov", path="E:/y/b.mov", size=100),
                 item("5", "c.mov", path="D:/x/c.mov", size=100), item("6", "t", path="")]
        g = pj.find_duplicates(items)
        self.assertEqual([(x["kind"], sorted(i["id"] for i in x["items"])) for x in g], [("same file", ["1", "2"]), ("copy", ["3", "4"])])
        self.assertEqual(g[0]["keep"]["id"], "1")          # the used one is kept

    def test_match_name(self):
        items = [item("1", "Interview_A.mov"), item("2", "Interview B roll.mov"), item("3", "drone.mov", bin="Interview/Drone"),
                 bin_("b", "Interviews")]
        hits = pj.match_name(items, "interview a")
        self.assertEqual(hits[0][1]["id"], "1")
        self.assertEqual(pj.match_name(items, "xyz"), [])
        self.assertEqual(pj.match_name(items, "interview a b")[0][1]["id"] in ("1", "2"), True)
        self.assertEqual(pj.match_name(items, "drone")[0][1]["id"], "3")

    def test_summarize_uses(self):
        s = pj.summarize_uses([{"seq": "Main", "kind": "video", "track": 1, "start": 12, "end": 20},
                               {"seq": "Main", "kind": "audio", "track": 1, "start": 12, "end": 20},
                               {"seq": "Teaser", "kind": "video", "track": 2, "start": 3, "end": 6.5}])
        self.assertEqual(s, "Main: V1 0:12-0:20; Teaser: V2 0:03-0:06.5")
        self.assertEqual(pj.summarize_uses([{"seq": "M", "kind": "audio", "track": 1, "start": 0, "end": 1}]), "M: A1 0:00-0:01")

    def test_label_index(self):
        self.assertEqual(pj.label_index("Green"), 13)
        self.assertEqual(pj.label_index("red"), 6)
        self.assertEqual(pj.label_index("12"), 12)
        self.assertEqual(pj.label_index(0), 0)
        with self.assertRaises(SkillError):
            pj.label_index("chartreuse")
        with self.assertRaises(SkillError):
            pj.label_index(16)

    def test_plan_rename(self):
        rows = [{"id": "1", "name": "IMG_0231.MOV"}, {"id": "2", "name": "clip_two.mp4"}]
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "clean")], ["IMG 0231.MOV", "clip two.mp4"])
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "prefix", text="Day1 ")], ["Day1 IMG_0231.MOV", "Day1 clip_two.mp4"])
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "suffix", text="_v2")], ["IMG_0231_v2.MOV", "clip_two_v2.mp4"])
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "number", pattern="Shot_{n:03}", start=7)], ["Shot_007", "Shot_008"])
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "number", pattern="Take")], ["Take 01", "Take 02"])
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "replace", find="img", replace="Cam")][:1], ["Cam_0231.MOV"])
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "upper")], ["CLIP_TWO.mp4"])   # IMG_0231 is already upper
        self.assertEqual([p["new"] for p in pj.plan_rename(rows, "strip_ext")], ["IMG_0231", "clip_two"])
        self.assertEqual(pj.plan_rename([{"id": "1", "name": "my CLIP"}], "title")[0]["new"], "My Clip")
        with self.assertRaises(SkillError):
            pj.plan_rename(rows, "prefix")
        with self.assertRaises(SkillError):
            pj.plan_rename(rows, "replace")
        with self.assertRaises(SkillError):
            pj.plan_rename(rows, "shout")
        with self.assertRaises(SkillError):
            pj.plan_rename([{"id": "1", "name": "x"}], "replace", find="x", replace="")     # would leave no name

    def test_guess_roots(self):
        items = [item("1", "a.mov", path="D:\\Shoot\\day2\\a.mov"), item("2", "b.mov", path="D:\\Shoot\\day2\\sub\\b.mov"),
                 item("3", "off.mov", path="D:\\Shoot\\day1\\off.mov", offline=True), item("4", "c.mov", path="D:\\c.mov")]
        roots = pj.guess_roots(items)
        self.assertEqual(roots, ["D:/Shoot"])           # parent covers day2 and sub; never the drive root
        self.assertEqual(pj.guess_roots([item("1", "a", path="/mnt/DriveD/a.mov")]), [])
        self.assertEqual(pj.guess_roots([item("1", "a", path="/mnt/DriveD/Proj/a.mov")]), ["/mnt/DriveD/Proj"])

    def test_plan_relink(self):
        off = [item("1", "a.mov", path="D:/old/day1/a.mov", offline=True), item("2", "b.mov", path="D:/old/day1/b.mov", offline=True),
               item("3", "c.mov", path="D:/old/day1/c.mov", offline=True), item("4", "d.mov", path="D:/old/d.mov", offline=True),
               item("5", "e.mov", path="D:/old/e.mov", offline=True)]
        found = [{"name": "A.MOV", "path": "E:/new/day1/A.MOV"},
                 {"name": "b.mov", "path": "E:/new/day1/b.mov"}, {"name": "b.mov", "path": "E:/new/day9/b.mov"},
                 {"name": "c.mov", "path": "E:/new/x/c.mov"}, {"name": "c.mov", "path": "E:/new/y/c.mov"},
                 {"name": "d.mp4", "path": "E:/new/d.mp4"}]
        p = pj.plan_relink(off, found)
        self.assertEqual({m["item"]["id"]: m["path"] for m in p["matches"]}, {"1": "E:/new/day1/A.MOV", "2": "E:/new/day1/b.mov"})
        self.assertEqual([a["item"]["id"] for a in p["ambiguous"]], ["3"])
        self.assertEqual([a["item"]["id"] for a in p["approximate"]], ["4"])
        self.assertEqual([i["id"] for i in p["missing"]], ["5"])
        p2 = pj.plan_relink(off, found, approximate=True)
        self.assertIn("4", {m["item"]["id"] for m in p2["matches"]})

    def test_empty_bins(self):
        items = [bin_("a", "A"), bin_("b", "B", bin="A"), bin_("c", "C"), item("1", "x.mov", bin="C"), bin_("d", "D", bin="C"), bin_("e", "Empty")]
        self.assertEqual([b["id"] for b in pj.empty_bins(items)], ["b", "d", "a", "e"])

    def test_select_items(self):
        items = [item("1", "a.mov", uses=1), item("2", "b.mov"), item("3", "c.wav", offline=True, bin="Audio")]
        self.assertEqual([i["id"] for i in pj.select_items(items, ["2"], [])], ["2"])
        self.assertEqual([i["id"] for i in pj.select_items(items, [], ["1"])], ["1"])
        self.assertEqual([i["id"] for i in pj.select_items(items, [], [], "unused")], ["2", "3"])
        self.assertEqual([i["id"] for i in pj.select_items(items, [], [], "offline")], ["3"])
        self.assertEqual([i["id"] for i in pj.select_items(items, [], [], query="c")], ["3"])
        self.assertEqual([i["id"] for i in pj.select_items(items, [], [], kind="audio")], ["3"])
        self.assertEqual([i["id"] for i in pj.select_items(items, [], [], bin="audio")], ["3"])
        with self.assertRaises(SkillError):
            pj.select_items(items, [], [])
        with self.assertRaises(SkillError):
            pj.select_items(items, [], [], "nonsense")


class Commands(unittest.TestCase):
    def test_examples_route(self):
        for c in editing.COMMANDS:
            if c.module.endswith(".project"):
                for ex in c.examples:
                    got = match(ex)
                    self.assertIsNotNone(got, ex)
                    self.assertIs(got[0], c, ex)

    def test_slots(self):
        self.assertEqual(match("organise my bins by date")[1], {"by": "date"})
        self.assertEqual(match("label the selected project items green")[1], {"color": "green"})
        self.assertEqual(match("tag offline media yellow")[1], {"target": "offline", "color": "yellow"})
        self.assertEqual(match("find interview b in the project")[1], {"query": "interview b"})
        self.assertIsNone(match("label the project items chartreuse"))
        self.assertEqual(match("label this clip blue")[0].name, "clipprops_label")   # timeline clips stay with clipprops

    def test_tools_registered(self):
        for t in ("project_organize", "project_unused", "project_find", "project_where_used", "project_label", "project_rename",
                  "project_duplicates", "project_relink", "project_summary", "project_empty_bins"):
            self.assertIn(t, editing.TOOLS)
        self.assertIn("project_relink", [h["name"] for h in editing.find_tools("relink offline media")])


class Handlers(unittest.TestCase):
    def setUp(self):
        HISTORY.items = []

    def test_organize_by_type(self):
        proj, fake = setup([item("1", "a.mov"), item("2", "b.wav"), item("3", "Main", isSequence=True, path=""), item("4", "k.mov", bin="Mine")])
        out = run("organize the project", fake)
        self.assertIn("Moved 3 items into 3 bins", out)
        self.assertEqual({i["id"]: i["bin"] for i in proj.items if not i["isBin"]}, {"1": "Video", "2": "Audio", "3": "Sequences", "4": "Mine"})
        self.assertEqual(HISTORY.items[-1][:2], ("Organise project", 3))
        self.assertEqual(run("organize the project", fake), "Nothing to move: 0 loose items left at the top.")

    def test_organize_by_date(self):
        proj, fake = setup([item("1", "a.mov", modified=ms(2025, 3, 14)), item("2", "b.mov", modified=ms(2025, 4, 2))])
        self.assertIn("2025-03 (1)", run("organise my bins by date", fake))
        self.assertEqual(json.loads(fake.called("nimbusProjectScan")[0]["specJson"])["files"], True)

    def test_organize_asks_when_big_or_all(self):
        many = [item(str(i), f"c{i}.mov") for i in range(pj.APPROVE_MOVES + 1)]
        proj, fake = setup(many)
        with self.assertRaises(NeedsApproval):
            run("organize the project", fake)
        self.assertEqual(fake.called("nimbusProjectApply"), [])
        self.assertIn("Moved 41 items", run("organize the project", fake, approved=True))
        proj, fake = setup([item("1", "a.mov", bin="X")])
        with self.assertRaises(NeedsApproval):
            run_tool("project_organize", {"scope": "all"}, fake.context())

    def test_organize_reports_failures(self):
        proj, fake = setup([item("1", "a.mov"), item("2", "b.mov")])
        proj.fail_ids = {"2"}
        out = run("organize the project", fake)
        self.assertIn("Moved 1 item", out)
        self.assertIn("1 item failed to move (Premiere refused)", out)

    def test_unused(self):
        proj, fake = setup([item("1", "a.mov", uses=2, sequences={"Main": 2}), item("2", "b.mov"), item("3", "c.mov")])
        self.assertEqual(run("show unused clips", fake), "2 items of 3 not used in any sequence: b.mov and c.mov.")
        self.assertEqual(fake.called("nimbusProjectApply"), [])
        out = run("move unused clips to a bin", fake)
        self.assertIn("Moved 2 unused items into the Unused bin", out)
        self.assertEqual(proj._by_id("2")["bin"], "Unused")
        self.assertEqual(run("move unused clips to a bin", fake), "Nothing to move: no unused media outside Unused.")
        out = run_tool("project_unused", {"action": "label", "color": "red"}, fake.context())
        self.assertIn("Labelled 2 unused items Rose", out)
        self.assertEqual(proj._by_id("2")["label"], 6)

    def test_unused_all_used(self):
        proj, fake = setup([item("1", "a.mov", uses=1)])
        self.assertIn("Every clip", run("show unused clips", fake))

    def test_find(self):
        proj, fake = setup([item("1", "Interview_A.mov", bin="Day 1", uses=3, sequences={"Main": 3}), item("2", "drone.mov", offline=True, bin="Day 2")])
        out = run("find interview a in the project", fake)
        self.assertIn("Interview_A.mov: bin Day 1, file D:/Shoot/Interview_A.mov, 3 times in 1 sequence", out)
        out = run("where is the drone clip", fake)
        self.assertIn("OFFLINE", out)
        self.assertIn("not used in any sequence", out)
        self.assertEqual(run("find banana in the project", fake), "Nothing in the project matches 'banana'.")

    def test_where_used_selection_and_timeline(self):
        used_at = [{"seq": "Main", "kind": "video", "track": 1, "start": 12, "end": 20}, {"seq": "Teaser", "kind": "video", "track": 2, "start": 3, "end": 6}]
        row = item("node-A", "A.mp4", uses=2, sequences={"Main": 1, "Teaser": 1}, usedAt=used_at)
        tl = make_timeline(video=[[("A", 0, 5)]], selected=("A",))
        proj, fake = setup([row], timeline=tl)
        out = run("where is this clip used", fake)
        self.assertEqual(out, "A.mp4: 2 times in 2 sequences. Main: V1 0:12-0:20; Teaser: V2 0:03-0:06")
        proj.selection = ["node-A"]
        self.assertIn("A.mp4: 2 times", run("where is this used", fake))
        proj.selection = []
        fake.timeline = make_timeline(video=[[("Z", 0, 5)]])
        with self.assertRaises(SkillError):
            run("where is this clip used", fake)

    def test_label(self):
        proj, fake = setup([item("1", "a.mov"), item("2", "b.mov")], selection=["2"])
        self.assertEqual(run("label the selected project items red", fake), "Labelled b.mov Rose.")
        self.assertEqual(proj._by_id("2")["label"], 6)
        self.assertEqual(proj._by_id("1")["label"], 0)
        self.assertEqual(run_tool("project_label", {"color": "blue", "query": "a"}, fake.context()), "Labelled a.mov Blue.")
        with self.assertRaises(SkillError):
            run_tool("project_label", {"color": "nope"}, fake.context())
        proj2, fake2 = setup([item("node-A", "A.mp4")], timeline=make_timeline(video=[[("A", 0, 5)]], selected=("A",)))
        self.assertEqual(run_tool("project_label", {"color": "green"}, fake2.context()), "Labelled A.mp4 Green.")
        proj3, fake3 = setup([item("1", "a.mov", uses=1), item("2", "b.mov")])
        self.assertEqual(run("label unused clips mango", fake3), "Labelled b.mov Mango.")

    def test_label_nothing_selected(self):
        proj, fake = setup([item("1", "a.mov")])
        with self.assertRaises(SkillError):
            run_tool("project_label", {"color": "green"}, fake.context())

    def test_rename(self):
        proj, fake = setup([item("1", "IMG_0231.MOV"), item("2", "IMG_0232.MOV"), item("3", "other.mov")], selection=["1", "2"])
        out = run("clean up the clip names", fake)
        self.assertIn("Renamed 2 items: IMG_0231.MOV is now IMG 0231.MOV and 1 more", out)
        self.assertEqual(proj._by_id("3")["name"], "other.mov")
        out = run_tool("project_rename", {"mode": "number", "pattern": "Shot_{n:03}", "start": 5, "query": "IMG"}, fake.context())
        self.assertEqual([proj._by_id(i)["name"] for i in "12"], ["Shot_005", "Shot_006"])
        self.assertEqual(run_tool("project_rename", {"mode": "lower", "target": "all", "query": "other"}, fake.context()), "No names would change on 1 item.")

    def test_rename_asks_for_many(self):
        proj, fake = setup([item(str(i), f"Clip_{i}.mov") for i in range(pj.APPROVE_RENAMES + 1)])
        with self.assertRaises(NeedsApproval):
            run_tool("project_rename", {"mode": "prefix", "text": "X_", "target": "all"}, fake.context())
        out = run_tool("project_rename", {"mode": "prefix", "text": "X_", "target": "all"}, fake.context(approved=True))
        self.assertIn("Renamed 21 items", out)

    def test_duplicates(self):
        proj, fake = setup([item("1", "a.mov", path="D:/x/a.mov", uses=1), item("2", "a.mov", path="D:/x/a.mov"),
                            item("3", "b.mov", path="D:/x/b.mov", size=9), item("4", "b.mov", path="E:/b.mov", size=9, uses=2)])
        out = run("find duplicates", fake)
        self.assertIn("2 duplicate groups, 2 extra items", out)
        out = run_tool("project_duplicates", {"action": "bin"}, fake.context())
        self.assertIn("Moved 2 unused duplicates into the Duplicates bin", out)
        self.assertEqual(proj._by_id("2")["bin"], "Duplicates")
        self.assertEqual(proj._by_id("1")["bin"], "")
        self.assertEqual(proj._by_id("3")["bin"], "Duplicates")        # b.mov x2: kept the used one (4)
        self.assertEqual(proj._by_id("4")["bin"], "")

    def test_duplicates_none(self):
        proj, fake = setup([item("1", "a.mov")])
        self.assertEqual(run("find duplicate media", fake), "No duplicate media in the project.")

    def test_relink(self):
        off1 = item("1", "a.mov", path="D:/old/a.mov", offline=True)
        off2 = item("2", "b.mov", path="D:/old/b.mov", offline=True)
        ok1 = item("3", "c.mov", path="E:/Proj/footage/c.mov")
        disk = [{"name": "a.mov", "path": "E:/Proj/footage/a.mov", "size": 1, "modified": 1}]
        proj, fake = setup([off1, off2, ok1], disk=disk)
        out = run("relink offline media", fake)
        self.assertIn("Relinked 1 of 2 offline items.", out)
        self.assertIn("1 item not found: b.mov", out)
        self.assertEqual(proj._by_id("1")["mediaPath"], "E:/Proj/footage/a.mov")
        self.assertFalse(proj._by_id("1")["offline"])
        sent = json.loads(fake.called("nimbusProjectFindFiles")[0]["specJson"])
        self.assertEqual(sent["roots"], ["E:/Proj"])
        self.assertEqual(sorted(sent["names"]), ["a.mov", "b.mov"])
        self.assertEqual(run("relink offline media", fake).startswith("Relinked nothing"), True)

    def test_relink_with_folder_preview_and_no_offline(self):
        proj, fake = setup([item("1", "a.mov", path="D:/old/a.mov", offline=True)], disk=[{"name": "a.mov", "path": "F:/new/a.mov", "size": 1, "modified": 1}])
        out = run_tool("project_relink", {"folder": "F:/new", "apply": False}, fake.context())
        self.assertIn("Would relink 1 of 1 offline item", out)
        self.assertTrue(proj._by_id("1")["offline"])
        self.assertEqual(fake.called("nimbusProjectApply"), [])
        self.assertIn("Relinked 1 of 1", run_tool("project_relink", {"folder": "F:/new"}, fake.context()))
        self.assertEqual(run_tool("project_relink", {}, fake.context()), "Nothing is offline: all media is linked.")

    def test_relink_needs_a_folder_when_nothing_is_online(self):
        proj, fake = setup([item("1", "a.mov", path="D:/old/a.mov", offline=True)])
        with self.assertRaises(SkillError):
            run_tool("project_relink", {}, fake.context())

    def test_relink_unverified_is_not_claimed(self):
        proj, fake = setup([item("1", "a.mov", path="D:/old/a.mov", offline=True)], disk=[{"name": "a.mov", "path": "F:/new/a.mov", "size": 1, "modified": 1}])
        original = proj.apply

        def liar(args):
            r = original(args)
            for x in r["results"]:
                x["verified"] = False
            return r
        fake.on("nimbusProjectApply", liar)
        out = run_tool("project_relink", {"folder": "F:/new"}, fake.context())
        self.assertIn("Relinked 0 of 1", out)
        self.assertIn("could not confirm 1", out)

    def test_summary(self):
        proj, fake = setup([item("1", "a.mov", uses=1), item("2", "b.mov", offline=True), item("3", "c.wav", bin="Audio"), bin_("b", "Audio"), bin_("e", "Empty"),
                            item("4", "Main", isSequence=True, path="")])
        out = run("project summary", fake)
        self.assertIn("3 media items", out)
        self.assertIn("1 sequence", out)
        self.assertIn("2 bins", out)
        self.assertIn("Offline: 1 (b.mov)", out)
        self.assertIn("Unused: 2", out)

    def test_empty_bins(self):
        proj, fake = setup([bin_("a", "A"), bin_("b", "B", "A"), bin_("c", "C"), item("1", "x.mov", bin="C")])
        out = run("delete empty bins", fake)
        self.assertIn("Deleted 2 empty bins (B and A)", out)
        self.assertEqual({i["id"] for i in proj.items}, {"c", "1"})
        self.assertEqual(run("delete empty bins", fake), "No empty bins.")

    def test_empty_bins_asks_when_many(self):
        proj, fake = setup([bin_(f"b{i}", f"B{i}") for i in range(pj.APPROVE_BINS + 1)])
        with self.assertRaises(NeedsApproval):
            run("remove all empty bins", fake)

    def test_chunking(self):
        proj, fake = setup([item(str(i), f"c{i}.mov") for i in range(700)])
        run_tool("project_organize", {}, fake.context(approved=True))
        self.assertEqual(len(fake.called("nimbusProjectApply")), 3)
        self.assertEqual(HISTORY.items[-1][1], 700)


if __name__ == "__main__":
    unittest.main()
