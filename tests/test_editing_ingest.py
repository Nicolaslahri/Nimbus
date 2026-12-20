"""editing/ingest.py: classification and grouping on a temp tree of generated ffmpeg clips, plan builder, templates,
drive-letter / UNC prefix swap, file verification, and every handler against a recorded-shape fake Premiere."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import SkillError, ingest, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere  # noqa: E402

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def _ff(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def make_tree(root):
    """A small shoot: 2 cameras with metadata, name-pattern cameras, audio, music, stills, graphics, junk, proxies."""
    def vid(rel, secs=1.0, meta=(), fps=10):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        cmd = ["-f", "lavfi", "-i", f"color=c=blue:s=160x90:r={fps}:d={secs}", "-pix_fmt", "yuv420p", "-movflags", "use_metadata_tags"]
        for k, v in meta:
            cmd += ["-metadata", f"{k}={v}"]
        _ff(*cmd, p)
        return p
    vid("DayOne/A001_C001.mp4", meta=[("make", "SONY"), ("model", "ILCE-7SM3"), ("creation_time", "2026-12-01T10:00:00Z")])
    vid("DayOne/A001_C002.mp4", meta=[("make", "SONY"), ("model", "ILCE-7SM3"), ("creation_time", "2026-12-01T10:05:00Z")])
    vid("DayOne/C0001.mp4")
    vid("DayOne/DJI_0001.mp4", secs=2.0)
    vid("DayOne/GX010001.mp4")
    vid("DayOne/IMG_0001.mp4")
    vid("DayOne/Proxy/C0001.mp4")                  # same duration: attaches
    vid("DayOne/Proxy/DJI_0001.mp4", secs=1.0)     # 1 s against 2 s: must not attach
    _ff("-f", "lavfi", "-i", "sine=f=440:d=3", os.path.join(root, "DayOne", "voice.wav"))
    os.makedirs(os.path.join(root, "Audio"), exist_ok=True)
    _ff("-f", "lavfi", "-i", "sine=f=220:d=3", "-metadata", "artist=Someone", "-metadata", "album=Tracks", os.path.join(root, "Audio", "song.mp3"))
    _ff("-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-frames:v", "1", "-pix_fmt", "rgba", os.path.join(root, "logo.png"))
    _ff("-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-frames:v", "1", "-pix_fmt", "rgb24", os.path.join(root, "flat.png"))
    _ff("-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-frames:v", "1", os.path.join(root, "photo.jpg"))
    for rel in ("poster.psd", "lower.mogrt", "grade.cube", "notes.txt", "brief.pdf", ".DS_Store"):
        with open(os.path.join(root, rel), "wb") as fh:
            fh.write(b"x" * 10)


class Pure(unittest.TestCase):
    def test_classify_by_extension(self):
        c = ingest.classify
        self.assertEqual(c("a/poster.psd")[0], "graphic")
        self.assertEqual(c("a/photo.JPG")[0], "still")
        self.assertEqual(c("a/x.mogrt")[0], "skip")
        self.assertIn("LUT", c("a/x.cube")[1])
        self.assertEqual(c("a/notes.txt"), ("skip", "not media"))
        self.assertEqual(c("a/.hidden.mp4")[0], "skip")
        self.assertEqual(c("a/clip.mp4", {"has_video": True, "has_audio": True})[0], "video")
        self.assertEqual(c("a/clip.mp4")[0], "skip")                       # unreadable: nothing probed
        self.assertEqual(c("a/audio_only.mp4", {"has_video": False, "has_audio": True, "duration": 5})[0], "audio")

    def test_png_alpha_is_graphic(self):
        self.assertEqual(ingest.classify("a/logo.png", {"alpha": True})[0], "graphic")
        self.assertEqual(ingest.classify("a/flat.png", {"alpha": False})[0], "still")
        self.assertEqual(ingest.classify("a/scan.tif", {"alpha": False})[0], "still")

    def test_music_by_tags_duration_and_folder(self):
        c = ingest.classify
        info = {"has_audio": True, "has_video": False, "duration": 20.0, "tags": {}}
        self.assertEqual(c("a/take.wav", info)[0], "audio")
        self.assertEqual(c("a/take.wav", dict(info, tags={"artist": "X"}))[0], "music")
        self.assertEqual(c("a/long.mp3", dict(info, duration=200))[0], "music")
        self.assertEqual(c("a/long.wav", dict(info, duration=200))[0], "audio")      # long field recording stays audio
        self.assertEqual(c("a/take.wav", info, rel_dirs=["Music"])[0], "music")

    def test_camera_from_name_and_meta(self):
        n = ingest.camera_from_name
        self.assertEqual(n("/x/A001_C002_0101.mov"), "A-Cam")
        self.assertEqual(n("/x/B004_C001.mov"), "B-Cam")
        self.assertEqual(n("/x/C0001.MP4"), "Sony")
        self.assertEqual(n("/x/DJI_0042.MP4"), "DJI")
        self.assertEqual(n("/x/GX010123.MP4"), "GoPro")
        self.assertEqual(n("/x/IMG_9001.MOV"), "Phone")
        self.assertIsNone(n("/x/interview.mp4"))
        m = ingest.camera_from_meta
        self.assertEqual(m({"make": "SONY", "model": "ILCE-7SM3"}), "Sony ILCE-7SM3")
        self.assertEqual(m({"com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 14 Pro"}), "Apple iPhone 14 Pro")
        self.assertEqual(m({"make": "Canon", "model": "Canon EOS R5"}), "Canon EOS R5")
        self.assertIsNone(m({}))
        self.assertEqual(ingest.clean_name("a/b:c"), "a-b-c")

    def test_shoot_date(self):
        self.assertEqual(ingest.shoot_date({"creation_time": "2026-12-01T10:00:00.000000Z"}, None), "2026-12-01")
        self.assertEqual(ingest.shoot_date({"creation_time": "1904-01-01T00:00:00Z"}, 0), "undated")   # QuickTime epoch
        self.assertRegex(ingest.shoot_date({}, 1_700_000_000), r"^\d{4}-\d{2}-\d{2}$")

    def test_label_index(self):
        self.assertEqual(ingest.label_index("Cerulean"), 4)
        self.assertEqual(ingest.label_index("mango"), 7)
        self.assertIsNone(ingest.label_index("nope"))
        self.assertIsNone(ingest.label_index(None))

    def test_rename_rule(self):
        self.assertEqual(ingest.rename_name("{camera}_{date}_{n}", "Sony ILCE-7SM3", "2026-12-01", 7), "Sony-ILCE-7SM3_2026-12-01_007")

    def test_templates(self):
        cfg = {"default": {"audio": "Sound"}, "clients": {"Acme": {"footage": "Acme/Footage/{date}/{camera}", "rename": "{camera}_{n}",
                                                                   "labels": {"video": "Rose"}}}}
        t, note = ingest.get_template("acme", cfg)
        self.assertEqual((t["audio"], t["footage"], t["rename"], t["labels"]["video"], t["labels"]["audio"], note),
                         ("Sound", "Acme/Footage/{date}/{camera}", "{camera}_{n}", "Rose", "Forest", ""))
        t, note = ingest.get_template("zed", cfg)
        self.assertEqual(t["footage"], "Footage/{camera}")
        self.assertIn("no template for client 'zed'", note)
        self.assertEqual(ingest.static_bins(ingest.get_template(None, {})[0]),
                         ["Footage", "Audio", "Music", "Graphics", "Stills", "Sequences", "Exports"])
        self.assertEqual(ingest.static_bins(t)[:2], ["Footage", "Sound"])
        self.assertEqual(ingest.static_bins(ingest.get_template("acme", cfg)[0])[:3], ["Acme", "Acme/Footage", "Sound"])

    def test_config_file_read(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ingest.json")
            with open(p, "w") as fh:
                json.dump({"clients": {"Zed": {"music": "Songs"}}}, fh)
            with mock.patch.object(ingest, "CONFIG_PATH", p):
                self.assertEqual(ingest.get_template("zed")[0]["music"], "Songs")
            with mock.patch.object(ingest, "CONFIG_PATH", os.path.join(d, "missing.json")):
                self.assertEqual(ingest.get_template("zed")[0]["music"], "Music")


class PrefixSwap(unittest.TestCase):
    def test_drive_letter(self):
        s = ingest.swap_prefix
        self.assertEqual(s("E:\\Shoots\\a.mov", "E:", "F:"), "F:\\Shoots\\a.mov")
        self.assertEqual(s("e:/Shoots/a.mov", "E:", "F:"), "F:/Shoots/a.mov")        # case-insensitive, keeps the path's slashes
        self.assertEqual(s("E:\\Shoots\\a.mov", "E:\\Shoots", "F:\\Archive\\Old"), "F:\\Archive\\Old\\a.mov")
        self.assertEqual(s("E:\\Shoots2\\a.mov", "E:\\Shoots", "F:\\X"), None)       # whole components only
        self.assertEqual(s("G:\\a.mov", "E:", "F:"), None)

    def test_unc(self):
        s = ingest.swap_prefix
        self.assertEqual(s("\\\\nas\\share\\a\\b.mov", "\\\\nas\\share", "Z:"), "Z:\\a\\b.mov")
        self.assertEqual(s("Z:\\a\\b.mov", "Z:", "\\\\nas2\\media"), "\\\\nas2\\media\\a\\b.mov")
        self.assertEqual(s("//NAS/Share/a.mov", "\\\\nas\\share", "\\\\nas\\share2"), "\\\\nas\\share2\\a.mov")
        self.assertIsNone(s("\\\\other\\share\\a.mov", "\\\\nas\\share", "Z:"))

    def test_posix_is_case_sensitive(self):
        s = ingest.swap_prefix
        self.assertEqual(s("/mnt/a/x.mov", "/mnt/a", "/media/b"), "/media/b/x.mov")
        self.assertIsNone(s("/mnt/A/x.mov", "/mnt/a", "/media/b"))

    def test_swap_drive_and_parse(self):
        self.assertEqual(ingest.swap_drive("E:\\a\\b.mov", "F"), "F:\\a\\b.mov")
        self.assertIsNone(ingest.swap_drive("F:\\a\\b.mov", "F:"))
        self.assertIsNone(ingest.swap_drive("/mnt/a.mov", "F:"))
        self.assertEqual([ingest.parse_prefix(x) for x in ("e", "E:", "f drive", "drive g:", "\\\\nas\\share", "/mnt/a")],
                         ["E:", "E:", "F:", "G:", "\\\\nas\\share", "/mnt/a"])

    def test_plan_remap(self):
        items = [{"id": "1", "name": "a", "path": "E:\\s\\a.mov", "offline": True}, {"id": "2", "name": "b", "path": "E:\\s\\b.mov", "offline": False},
                 {"id": "3", "name": "c", "path": "G:\\c.mov", "offline": True}, {"id": "4", "name": "d", "path": "F:\\d.mov", "offline": True}]
        self.assertEqual([r["id"] for r in ingest.plan_remap(items, "E:", "F:")], ["1", "2"])
        self.assertEqual([r["id"] for r in ingest.plan_remap(items, "E:", "F:", offline_only=True)], ["1"])
        got = ingest.plan_remap(items, drive="F:")
        self.assertEqual([(r["id"], r["new"]) for r in got], [("1", "F:\\s\\a.mov"), ("3", "F:\\c.mov")])     # offline only, not already on F:


class Verify(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def f(self, name, size):
        p = os.path.join(self.d, name)
        with open(p, "wb") as fh:
            fh.write(b"x" * size)
        return p

    def row(self, new, old="E:\\gone\\a.mov", dur=0):
        return {"old": old, "new": new, "duration": dur, "name": "a"}

    def test_ok_by_index(self):
        new = self.f("a.mov", 100)
        idx = {ingest.norm_key("E:\\gone\\a.mov"): {"size": 100, "duration": 5.0}}
        st, _ = ingest.verify_candidate(self.row(new), idx, probe=lambda p: {"duration": 5.0, "fps": 25})
        self.assertEqual(st, "ok")
        st, d = ingest.verify_candidate(self.row(new), idx, probe=lambda p: {"duration": 5.03, "fps": 25})
        self.assertEqual(st, "ok")                                   # within a frame

    def test_size_and_duration_mismatch(self):
        new = self.f("a.mov", 100)
        idx = {ingest.norm_key("E:\\gone\\a.mov"): {"size": 101, "duration": 5.0}}
        self.assertEqual(ingest.verify_candidate(self.row(new), idx, probe=lambda p: {"duration": 5.0, "fps": 25})[0], "mismatch")
        idx = {ingest.norm_key("E:\\gone\\a.mov"): {"size": 100, "duration": 5.0}}
        st, d = ingest.verify_candidate(self.row(new), idx, probe=lambda p: {"duration": 6.0, "fps": 25})
        self.assertEqual(st, "mismatch")
        self.assertIn("duration", d)

    def test_missing_and_unverified(self):
        self.assertEqual(ingest.verify_candidate(self.row(os.path.join(self.d, "nope.mov")), {})[0], "missing")
        new = self.f("a.mov", 100)
        st, d = ingest.verify_candidate(self.row(new), {}, probe=lambda p: {"duration": 5.0, "fps": 25})
        self.assertEqual((st, d), ("unverified", "nothing to compare against"))            # a name is never enough

    def test_premiere_duration_only_is_flagged(self):
        new = self.f("a.mov", 100)
        st, d = ingest.verify_candidate(self.row(new, dur=5.0), {}, probe=lambda p: {"duration": 5.0, "fps": 25})
        self.assertEqual(st, "ok")
        self.assertIn("size unverified", d)
        self.assertEqual(ingest.verify_candidate(self.row(new, dur=9.0), {}, probe=lambda p: {"duration": 5.0, "fps": 25})[0], "mismatch")

    def test_old_file_still_there(self):
        old = self.f("old.mov", 100)
        new = self.f("new.mov", 100)
        self.assertEqual(ingest.verify_candidate(self.row(new, old), {}, probe=lambda p: {"duration": 2.0, "fps": 25})[0], "ok")
        other = self.f("other.mov", 90)
        self.assertEqual(ingest.verify_candidate(self.row(other, old), {}, probe=lambda p: {"duration": 2.0, "fps": 25})[0], "mismatch")

    def test_stills_are_checked_by_size_only(self):
        new = self.f("a.jpg", 10)
        idx = {ingest.norm_key("E:\\gone\\a.jpg"): {"size": 10}}
        self.assertEqual(ingest.verify_candidate(self.row(new, "E:\\gone\\a.jpg"), idx, probe=lambda p: 1 / 0)[0], "ok")


@unittest.skipUnless(FFMPEG, "ffmpeg/ffprobe not installed")
class Tree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.root = os.path.join(cls.tmp, "Shoot")
        os.makedirs(cls.root)
        make_tree(cls.root)
        cls.scan = ingest.scan_folder(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def by_name(self):
        return {os.path.basename(f.path): f for f in self.scan["items"]}

    def test_kinds(self):
        k = {n: f.kind for n, f in self.by_name().items()}
        self.assertEqual(k, {"A001_C001.mp4": "video", "A001_C002.mp4": "video", "C0001.mp4": "video", "DJI_0001.mp4": "video",
                             "GX010001.mp4": "video", "IMG_0001.mp4": "video", "voice.wav": "audio", "song.mp3": "music",
                             "logo.png": "graphic", "flat.png": "still", "photo.jpg": "still", "poster.psd": "graphic"})

    def test_skipped_and_proxy_files_not_imported(self):
        sk = {os.path.basename(s["path"]): s["reason"] for s in self.scan["skipped"]}
        self.assertEqual(set(sk), {"lower.mogrt", "grade.cube", "notes.txt", "brief.pdf", ".DS_Store"})
        self.assertNotIn("Proxy", " ".join(f.path for f in self.scan["items"]))

    def test_cameras_and_dates(self):
        f = self.by_name()
        self.assertEqual(f["A001_C001.mp4"].camera, "Sony ILCE-7SM3")          # metadata wins over the A001_ pattern
        self.assertEqual(f["A001_C001.mp4"].date, "2026-12-01")
        self.assertEqual([f[n].camera for n in ("C0001.mp4", "DJI_0001.mp4", "GX010001.mp4", "IMG_0001.mp4")], ["Sony", "DJI", "GoPro", "Phone"])
        self.assertIsNone(f["voice.wav"].camera)

    def test_plan(self):
        plan = ingest.build_plan(self.scan, ingest.get_template(None, {})[0], rename="{camera}_{date}_{n}", root=self.root)
        bins = set(plan["bins"])
        self.assertTrue({"Footage", "Footage/Sony ILCE-7SM3", "Footage/DJI", "Footage/GoPro", "Footage/Phone", "Footage/Sony", "Audio", "Music",
                         "Graphics", "Stills", "Sequences", "Exports"} <= bins)
        imp = {g["bin"]: [os.path.basename(p) for p in g["paths"]] for g in plan["imports"]}
        self.assertEqual(imp["Footage/Sony ILCE-7SM3"], ["A001_C001.mp4", "A001_C002.mp4"])
        self.assertEqual(imp["Music"], ["song.mp3"])
        self.assertEqual(sorted(imp["Graphics"]), ["logo.png", "poster.psd"])
        self.assertEqual(sorted(imp["Stills"]), ["flat.png", "photo.jpg"])
        rows = {os.path.basename(r["path"]): r for r in plan["items"]}
        self.assertEqual(rows["A001_C001.mp4"]["name"], "Sony-ILCE-7SM3_2026-12-01_001")
        self.assertEqual(rows["A001_C002.mp4"]["name"], "Sony-ILCE-7SM3_2026-12-01_002")
        self.assertIsNone(rows["voice.wav"]["name"])
        self.assertEqual(rows["song.mp3"]["label"], ingest.label_index("Mango"))
        self.assertEqual(plan["counts"], {"video": 6, "audio": 1, "music": 1, "graphic": 2, "still": 2})
        # proxies: the same-duration one attaches, the 1 s proxy of a 2 s clip does not
        self.assertEqual(os.path.basename(rows["C0001.mp4"]["proxy"] or ""), "C0001.mp4")
        self.assertIn("Proxy", rows["C0001.mp4"]["proxy"])
        self.assertIsNone(rows["DJI_0001.mp4"]["proxy"])
        hp = ingest.host_plan(plan)
        self.assertEqual(set(hp), {"bins", "imports", "items"})
        self.assertEqual(set(hp["items"][0]), {"path", "name", "label", "proxy"})

    def test_plan_without_rename_or_proxies_and_with_date_template(self):
        tpl = ingest.get_template(None, {"default": {"footage": "Footage/{date}/{camera}"}})[0]
        plan = ingest.build_plan(self.scan, tpl, proxies=False)
        self.assertTrue(all(r["name"] is None and r["proxy"] is None for r in plan["items"]))
        self.assertIn("Footage/2026-12-01/Sony ILCE-7SM3", plan["bins"])

    def test_missing_folder(self):
        with self.assertRaises(SkillError):
            ingest.scan_folder(os.path.join(self.tmp, "nope"))


def fake_apply(state):
    """The shape nimbusIngestApply returns (see tests/editing_ingest.cjs for the host side)."""
    def apply(args):
        plan = json.loads(args["planJson"])
        n = sum(len(g["paths"]) for g in plan["imports"])
        new = [p for g in plan["imports"] for p in g["paths"] if p not in state["have"]]
        state["have"].update(new)
        state["plans"].append(plan)
        return {"binsCreated": 0 if state["have"] and state["calls"] else len(plan["bins"]), "imported": len(new), "skippedExisting": n - len(new),
                "renamed": sum(1 for r in plan["items"] if r["name"] and r["path"] in new), "labeled": len(new),
                "proxiesAttached": sum(1 for r in plan["items"] if r["proxy"]), "missing": [], "failed": [], "errors": [], "counts": {},
                "undoSteps": len(new) + 1, "unverified": []}
    return apply


@unittest.skipUnless(FFMPEG, "ffmpeg/ffprobe not installed")
class Handlers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.root = os.path.join(cls.tmp, "Shoot")
        os.makedirs(cls.root)
        make_tree(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        p = mock.patch.multiple(ingest, CONFIG_PATH=os.path.join(self.tmp, "cfg.json"), INDEX_PATH=os.path.join(self.tmp, "idx.json"),
                                JOURNAL_PATH=os.path.join(self.tmp, "journal.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_ingest_command_one_call_and_idempotent(self):
        state = {"have": set(), "plans": [], "calls": 0}
        fake = FakePremiere().on("nimbusIngestApply", fake_apply(state))
        cmd, slots = match(f"ingest {self.root}")
        self.assertEqual(cmd.name, "ingest_path")
        ctx = fake.context(text=f"ingest {self.root}")
        out = run_command(cmd, slots, ctx)
        self.assertEqual(len(fake.called("nimbusIngestApply")), 1)         # ONE bridge call
        self.assertIn("12 imported", out)
        self.assertIn("5 skipped", out)
        self.assertIn("ms", out)
        self.assertEqual(len(state["plans"][0]["items"]), 12)
        state["calls"] = 1
        out2 = run_command(cmd, slots, fake.context(text=f"ingest {self.root}"))
        self.assertIn("0 imported, 12 already in the project", out2)
        with open(ingest.INDEX_PATH) as fh:
            idx = json.load(fh)
        self.assertEqual(len(idx), 12)

    def test_this_folder_uses_the_project_folder(self):
        fake = FakePremiere().on("nimbusIngestScan", {"project": os.path.join(self.root, "x.prproj"), "items": [], "bins": [], "offline": 0})
        state = {"have": set(), "plans": [], "calls": 0}
        fake.on("nimbusIngestApply", fake_apply(state))
        cmd, slots = match("ingest this folder")
        self.assertEqual(cmd.name, "ingest_here")
        out = run_command(cmd, slots, fake.context(text="ingest this folder"))
        self.assertIn("imported", out)
        fake2 = FakePremiere().on("nimbusIngestScan", {"project": "", "items": [], "bins": [], "offline": 0})
        with self.assertRaises(SkillError):
            run_command(cmd, slots, fake2.context())

    def test_tool_rename_and_client(self):
        with open(ingest.CONFIG_PATH, "w") as fh:
            json.dump({"clients": {"acme": {"audio": "Sound"}}}, fh)
        state = {"have": set(), "plans": [], "calls": 0}
        fake = FakePremiere().on("nimbusIngestApply", fake_apply(state))
        out = run_tool("ingest_folder", {"path": self.root, "client": "acme", "rename": True}, fake.context())
        plan = state["plans"][0]
        self.assertIn("Sound", plan["bins"])
        self.assertTrue(any(r["name"] for r in plan["items"]))
        self.assertIn("renamed", out)
        out = run_tool("ingest_folder", {"path": self.root, "client": "ghost"}, FakePremiere().on("nimbusIngestApply", fake_apply(
            {"have": set(), "plans": [], "calls": 0})).context())
        self.assertIn("no template for client 'ghost'", out)

    def test_bins_command(self):
        state = {"have": set(), "plans": [], "calls": 0}
        fake = FakePremiere().on("nimbusIngestApply", fake_apply(state))
        cmd, slots = match("make the bin structure")
        out = run_command(cmd, slots, fake.context())
        self.assertIn("Footage, Audio, Music", out)
        self.assertEqual(state["plans"][0]["imports"], [])

    def test_empty_folder(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty, exist_ok=True)
        self.assertIn("Nothing to import", ingest.ingest_folder(FakePremiere().context(), empty))

    def test_attach_proxies_command(self):
        clip = os.path.join(self.root, "DayOne", "C0001.mp4")
        dji = os.path.join(self.root, "DayOne", "DJI_0001.mp4")
        fake = FakePremiere().on("nimbusIngestScan", {"project": "", "bins": [], "offline": 0, "items": [
            {"id": "n1", "name": "C0001.mp4", "path": clip, "offline": False, "hasProxy": False, "canProxy": True, "duration": 1.0},
            {"id": "n2", "name": "DJI_0001.mp4", "path": dji, "offline": False, "hasProxy": False, "canProxy": True, "duration": 2.0},
            {"id": "n3", "name": "done.mp4", "path": clip, "offline": False, "hasProxy": True, "canProxy": True, "duration": 1.0}]})
        fake.on("nimbusIngestAttach", lambda a: {"results": [{"id": r["id"], "ok": True, "verified": True} for r in json.loads(a["planJson"])["items"]],
                                                 "attached": len(json.loads(a["planJson"])["items"]), "unverified": 0})
        cmd, slots = match("attach proxies")
        out = run_command(cmd, slots, fake.context())
        sent = json.loads(fake.called("nimbusIngestAttach")[0]["planJson"])["items"]
        self.assertEqual([s["id"] for s in sent], ["n1"])                  # DJI proxy has the wrong duration, n3 already has one
        self.assertIn("1 proxies attached to 2 clips", out)


class Remap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.multiple(ingest, INDEX_PATH=os.path.join(self.tmp, "idx.json"), JOURNAL_PATH=os.path.join(self.tmp, "journal.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_remap_end_to_end(self):
        newdir = os.path.join(self.tmp, "F")
        os.makedirs(newdir)
        for name, size in (("a.mov", 100), ("b.mov", 50), ("c.mov", 77)):
            with open(os.path.join(newdir, name), "wb") as fh:
                fh.write(b"x" * size)
        idx = {ingest.norm_key("E:\\a.mov"): {"size": 100, "duration": 5.0}, ingest.norm_key("E:\\b.mov"): {"size": 51, "duration": 5.0},
               ingest.norm_key("E:\\z.mov"): {"size": 1, "duration": 5.0}}
        ingest._write_json(ingest.INDEX_PATH, idx)
        items = [{"id": "1", "name": "a", "path": "E:\\a.mov", "offline": True}, {"id": "2", "name": "b", "path": "E:\\b.mov", "offline": True},
                 {"id": "3", "name": "z", "path": "E:\\z.mov", "offline": True}, {"id": "4", "name": "c", "path": "E:\\c.mov", "offline": True}]
        fake = FakePremiere().on("nimbusIngestScan", {"project": "", "bins": [], "offline": 4, "items": items})
        fake.on("nimbusIngestRemap", lambda a: {"relinked": len(json.loads(a["planJson"])["items"]), "results": [{"ok": True}] * len(json.loads(a["planJson"])["items"])})
        # swap E: -> a real folder so the new files exist
        out = ingest.remap(fake.context(), "E:", newdir, probe=lambda p: {"duration": 5.0, "fps": 25})
        sent = json.loads(fake.called("nimbusIngestRemap")[0]["planJson"])["items"]
        self.assertEqual([s["id"] for s in sent], ["1"])
        self.assertIn("Relinked 1 of 4", out)
        self.assertIn("Not found: 1", out)          # z.mov is not in the new folder
        self.assertIn("Mismatched, left alone: 1", out)      # b.mov is 50 bytes, the index says 51
        self.assertIn("Could not verify, left alone: 1", out)   # c.mov: no record at all
        j = json.load(open(ingest.JOURNAL_PATH))
        self.assertEqual(j["items"][0]["old"], "E:\\a.mov")

    def test_remap_commands_route(self):
        for text, name, slots in [("drive moved from e to f", "ingest_remap_drive", {"old": "e", "new": "f"}),
                                  ("relink to F drive", "ingest_relink_drive", {"drive": "f"}),
                                  ("relink from E:\\Shoots to F:\\Old", "ingest_relink_prefix", {"old": "e:\\shoots", "new": "f:\\old"}),
                                  ("what is offline", "ingest_offline", {}), ("offline report", "ingest_offline", {}),
                                  ("undo the relink", "ingest_undo_relink", {})]:
            got = match(text)
            self.assertEqual((got[0].name, got[1]), (name, slots), text)

    def test_raw_capitals_for_prefix_phrase(self):
        seen = {}
        with mock.patch.object(ingest, "remap", lambda ctx, old=None, new=None, **k: seen.update(old=old, new=new) or "ok"):
            cmd, slots = match("relink from E:\\Shoots\\Acme to \\\\NAS\\Media")
            run_command(cmd, slots, FakePremiere().context(text="Relink from E:\\Shoots\\Acme to \\\\NAS\\Media"))
        self.assertEqual(seen, {"old": "E:\\Shoots\\Acme", "new": "\\\\NAS\\Media"})

    def test_remap_nothing_to_do(self):
        fake = FakePremiere().on("nimbusIngestScan", {"project": "", "bins": [], "offline": 0, "items": [{"id": "1", "name": "a", "path": "G:\\a.mov", "offline": False}]})
        self.assertIn("No project items under E:", ingest.remap(fake.context(), "E:", "F:"))

    def test_offline_report(self):
        items = [{"id": "1", "name": "a.mov", "path": "E:\\Shoots\\a.mov", "offline": True}, {"id": "2", "name": "b.mov", "path": "E:\\Shoots\\b.mov", "offline": True},
                 {"id": "3", "name": "c.mov", "path": "\\\\nas\\media\\c.mov", "offline": True}, {"id": "4", "name": "d.mov", "path": "C:\\d.mov", "offline": False}]
        fake = FakePremiere().on("nimbusIngestScan", {"project": "", "bins": [], "offline": 3, "items": items})
        rep = ingest.offline_report(fake.context())
        self.assertEqual((rep["total"], rep["offline"]), (4, 3))
        self.assertEqual(len(rep["roots"]["E:"]), 2)
        self.assertTrue(any(k.lower().startswith("//nas") for k in rep["roots"]))
        msg = ingest.say_offline(rep)
        self.assertIn("3 of 4 media items are offline", msg)
        self.assertIn("2 under E:", msg)
        clean = FakePremiere().on("nimbusIngestScan", {"project": "", "bins": [], "offline": 0, "items": items[3:]})
        self.assertIn("Nothing is offline", ingest.say_offline(ingest.offline_report(clean.context())))

    def test_undo_relink(self):
        old = os.path.join(self.tmp, "old.mov")
        open(old, "wb").close()
        ingest._write_json(ingest.JOURNAL_PATH, {"items": [{"id": "1", "old": old, "new": "F:\\x.mov"}]})
        fake = FakePremiere().on("nimbusIngestRemap", lambda a: {"relinked": 1, "results": []})
        self.assertIn("Restored 1 of 1", ingest.undo_relink(fake.context()))
        self.assertEqual(json.loads(fake.called("nimbusIngestRemap")[0]["planJson"])["items"], [{"id": "1", "path": old}])


if __name__ == "__main__":
    unittest.main()
