"""tools/editing_smoke.py against a fake Premiere: PASS/FAIL/SKIP/crash handling, timing capture, fixture writing and
scrubbing, scratch-only mutation guard, --list, exit codes. No Premiere, no ffmpeg."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "windows"))
sys.path.insert(0, ROOT)
import editing_smoke as es  # noqa: E402


def jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class FakePremiere:
    """The host side of the runner's helper script plus a few plain functions, with a user sequence already open."""

    def __init__(self, refuse_from=None, fail_build=False, user="Nicolas"):
        self.calls, self.ops = [], []
        self.seqs = {"u1": "My Edit"}
        self.active, self.bin, self.refuse_from, self.fail_build, self.user = "u1", None, refuse_from, fail_build, user
        self.activations = 0
        self.removed = []

    def ping(self):
        return 1.5

    def call(self, fn, args=None, timeout=30):
        self.calls.append((fn, args))
        if fn == "executeScriptWithArgs":
            a = json.loads(args["argsJson"])
            self.ops.append(a["op"])
            return {"result": json.dumps(self.script(a)), "status": "executed"}
        if fn == "nimbusTimeline":
            return {"name": self.seqs[self.active], "fps": 25.0, "seconds": 4.0, "tracks": {"video": [], "audio": []},
                    "mediaRoot": f"C:\\Users\\{self.user}\\Videos\\clip.mp4"}
        if fn == "getPlayheadPosition":
            return {"seconds": 0.0}
        if fn == "editSomething":
            return {"edited": self.seqs[self.active]}
        if fn == "boom":
            raise RuntimeError("host exploded")
        raise KeyError(fn)

    def script(self, a):
        op = a["op"]
        act = {"id": self.active, "name": self.seqs[self.active]}
        if op == "state":
            return {"ok": True, "project": "P", "active": act, "sequences": [{"id": k, "name": v} for k, v in self.seqs.items()]}
        if op == "probe":
            return {"ok": True, "version": "26.0", "build": "7", "has": {}}
        if op == "build":
            if self.fail_build:
                return {"ok": False, "error": "createNewSequenceFromClips is not a function"}
            before = dict(self.seqs)
            self.seqs["s1"] = a["seq"]
            self.bin, self.active = {"name": a["bin"], "nodeId": "n9"}, "s1"
            return {"ok": True, "bin": self.bin, "sequence": {"name": a["seq"], "id": "s1"}, "before": before}
        if op == "activate":
            self.activations += 1
            if self.refuse_from is not None and self.activations > self.refuse_from:
                self.active = "u1"       # focus drifted back to the user's sequence and cannot be taken again
            else:
                self.active = a["id"]
            return {"ok": True, "active": {"id": self.active, "name": self.seqs[self.active]}}
        if op == "cleanup":
            for k in [k for k, v in self.seqs.items() if v.startswith("Nimbus Smoke") and k not in a["keepIds"]]:
                self.removed.append(self.seqs.pop(k))
            self.bin = None
            return {"ok": True, "removedSequences": list(self.removed), "binRemoved": True}
        return {"ok": False, "error": "unknown op"}


CHECK_OK = textwrap.dedent('''
    import time
    APP = "premiere"
    def good(call):
        time.sleep(0.01)
        tl = call("nimbusTimeline")
        return "fps %s" % tl["fps"]
    def skipper(call):
        return ("skip", "not on this build")
    def failer(call):
        assert 1 == 2, "one is not two"
    def crasher(call):
        call("boom")
    def edits(call):
        r = call("editSomething")
        return r["edited"]
    CHECKS = [("good", good, {}), ("skipper", skipper), ("failer", failer, {}), ("crasher", crasher, {}),
              ("edits", edits, {"mutates": True})]
''')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.checks = os.path.join(self.tmp, "checks")
        self.fix = os.path.join(self.tmp, "fixtures")
        os.makedirs(self.checks)
        env = patch.dict(os.environ, {"USERNAME": "Nicolas", "USER": "Nicolas"})
        env.start()
        self.addCleanup(env.stop)

    def write(self, name, text):
        with open(os.path.join(self.checks, name), "w", encoding="utf-8") as f:
            f.write(text)

    def run_smoke(self, argv=(), fake=None, env_rows=None, **kw):
        fake = fake or FakePremiere()
        lines = []
        backend = es.Backend("premiere", call=fake.call, ping=fake.ping)

        def media(tmp):
            out = []
            for label, _rate, fps in es.RATES:
                p = os.path.join(tmp, f"{label}.mp4")
                open(p, "wb").close()
                out.append({"path": p, "label": label, "fps": fps})
            return out
        code = es.main(list(argv) + ["--json", os.path.join(self.tmp, "report.json")], out=lines.append,
                       backend_factory=lambda app, h, p: (backend, None), checks_dir=self.checks, fixtures_dir=self.fix,
                       env_factory=lambda pm, which=None: env_rows or [], media_factory=media, **kw)
        return code, lines, fake

    def rows(self):
        with open(os.path.join(self.tmp, "report.json"), encoding="utf-8") as f:
            return json.load(f)


class Runner(Base):
    def test_pass_fail_skip_and_crash_each_get_a_row_and_exit_is_1(self):
        self.write("pr_demo.py", CHECK_OK)
        code, lines, _ = self.run_smoke()
        rows = {r["name"]: r for r in self.rows()["rows"] if r["feature"] == "demo"}
        self.assertEqual(rows["good"]["status"], "PASS")
        self.assertEqual(rows["good"]["detail"], "fps 25.0")
        self.assertEqual(rows["skipper"]["status"], "SKIP")
        self.assertEqual(rows["skipper"]["detail"], "not on this build")
        self.assertEqual(rows["failer"]["status"], "FAIL")
        self.assertIn("one is not two", rows["failer"]["detail"])
        self.assertEqual(rows["crasher"]["status"], "FAIL")
        self.assertIn("RuntimeError: host exploded", rows["crasher"]["detail"])
        self.assertEqual(code, 1)
        text = "\n".join(lines)
        self.assertRegex(text, r"demo: good\s+PASS\s+\d+")
        self.assertIn("per feature:", text)
        self.assertIn("RESULT: 2 check(s) failed", text)

    def test_all_pass_or_skip_exits_0(self):
        self.write("pr_ok.py", 'APP = "premiere"\nCHECKS = [("a", lambda c: "fine", {}), ("b", lambda c: ("skip", "later"), {})]\n')
        code, lines, _ = self.run_smoke()
        self.assertEqual(code, 0)
        self.assertIn("RESULT: all good", "\n".join(lines))

    def test_a_broken_check_file_is_one_fail_row_not_a_crash(self):
        self.write("pr_syntax.py", "def (:\n")
        self.write("pr_noattr.py", 'APP = "premiere"\n')
        self.write("pr_badentry.py", 'APP = "premiere"\nCHECKS = [("x", 5)]\n')
        self.write("pr_exit.py", 'import sys\nsys.exit(3)\n')
        self.write("pr_fine.py", 'APP = "premiere"\nCHECKS = [("fine", lambda c: "yes", {})]\n')
        code, _lines, _ = self.run_smoke()
        rows = self.rows()["rows"]
        broken = [r for r in rows if r["name"].endswith(": load")]
        self.assertEqual(len(broken), 4)
        self.assertTrue(all(r["status"] == "FAIL" for r in broken))
        self.assertTrue(any(r["name"] == "fine" and r["status"] == "PASS" for r in rows))
        self.assertEqual(code, 1)

    def test_app_filter_ae_files_are_skipped_for_premiere(self):
        self.write("ae_one.py", 'APP = "ae"\nCHECKS = [("ae thing", lambda c: "x", {})]\n')
        self.write("pr_one.py", 'APP = "premiere"\nCHECKS = [("pr thing", lambda c: "x", {})]\n')
        _code, _lines, _ = self.run_smoke()
        names = [r["name"] for r in self.rows()["rows"]]
        self.assertIn("pr thing", names)
        self.assertNotIn("ae thing", names)

    def test_ae_without_the_module_skips_with_a_reason(self):
        self.write("ae_one.py", 'APP = "ae"\nCHECKS = [("ae thing", lambda c: "x", {})]\n')
        lines = []
        code = es.main(["--app", "ae", "--json", os.path.join(self.tmp, "r.json")], out=lines.append,
                       backend_factory=lambda app, h, p: (es.Backend("ae", note="the aftereffects module is not importable here"), None),
                       checks_dir=self.checks, fixtures_dir=self.fix)
        self.assertEqual(code, 0)
        row = next(r for r in jload(os.path.join(self.tmp, "r.json"))["rows"] if r["name"] == "ae thing")
        self.assertEqual(row["status"], "SKIP")
        self.assertEqual(row["detail"], "not connected")
        self.assertTrue(any("aftereffects module" in l for l in lines))

    def test_only_filters_by_file_or_name(self):
        self.write("pr_demo.py", CHECK_OK)
        self.write("pr_other.py", 'APP = "premiere"\nCHECKS = [("zzz", lambda c: "y", {})]\n')
        self.run_smoke(["--only", "zzz"])
        names = {r["name"] for r in self.rows()["rows"] if r["feature"] in ("demo", "other")}
        self.assertEqual(names, {"zzz"})

    def test_list_touches_nothing_and_exits_0(self):
        self.write("pr_demo.py", CHECK_OK)
        lines = []

        def never(*a):
            raise AssertionError("--list must not connect")
        code = es.main(["--list"], out=lines.append, backend_factory=never, checks_dir=self.checks, fixtures_dir=self.fix)
        self.assertEqual(code, 0)
        self.assertTrue(any("demo" in l and "edits" in l and "mutates" in l for l in lines))
        self.assertFalse(os.path.exists(self.fix))

    def test_not_connected_skips_every_check(self):
        self.write("pr_demo.py", CHECK_OK)

        def dead(*a, **k):
            raise ConnectionError("panel does not answer")
        backend = es.Backend("premiere", call=dead, ping=dead)
        lines = []
        code = es.main(["--json", os.path.join(self.tmp, "r.json")], out=lines.append, backend_factory=lambda *a: (backend, None),
                       checks_dir=self.checks, fixtures_dir=self.fix, env_factory=lambda pm, which=None: [])
        rows = jload(os.path.join(self.tmp, "r.json"))["rows"]
        self.assertEqual(code, 1)
        self.assertEqual(next(r for r in rows if r["name"] == "connect + ping")["status"], "FAIL")
        self.assertTrue(all(r["status"] == "SKIP" for r in rows if r["feature"] == "demo"))

    def test_environment_rows_count_and_fail_the_run(self):
        self.write("pr_ok.py", 'APP = "premiere"\nCHECKS = [("a", lambda c: "fine", {})]\n')
        code, _l, _ = self.run_smoke(env_rows=[es._row("ffmpeg", "FAIL", "ffmpeg not on PATH")])
        self.assertEqual(code, 1)


class Scratch(Base):
    def test_mutating_checks_run_on_the_scratch_sequence_and_cleanup_removes_it(self):
        self.write("pr_demo.py", CHECK_OK)
        _code, _l, fake = self.run_smoke()
        row = next(r for r in self.rows()["rows"] if r["name"] == "edits")
        self.assertEqual((row["status"], row["detail"]), ("PASS", "Nimbus Smoke"))
        self.assertIn("build", fake.ops)
        self.assertEqual(fake.ops[-1], "cleanup")
        self.assertEqual(fake.removed, ["Nimbus Smoke"])
        self.assertEqual(fake.seqs, {"u1": "My Edit"})   # the user's sequence is still there

    def test_a_scratch_name_that_is_taken_gets_a_suffix_and_the_user_sequence_is_never_used(self):
        self.write("pr_demo.py", CHECK_OK)
        fake = FakePremiere()
        fake.seqs["u2"] = "Nimbus Smoke"
        _code, _l, fake = self.run_smoke(fake=fake)
        self.assertEqual(fake.seqs["u2"], "Nimbus Smoke")
        self.assertEqual(fake.removed and fake.removed[0].startswith("Nimbus Smoke "), True)

    def test_read_only_builds_nothing_and_skips_mutating_checks(self):
        self.write("pr_demo.py", CHECK_OK)
        _code, _l, fake = self.run_smoke(["--read-only"])
        row = next(r for r in self.rows()["rows"] if r["name"] == "edits")
        self.assertEqual(row["status"], "SKIP")
        self.assertIn("--read-only", row["detail"])
        self.assertNotIn("build", fake.ops)
        self.assertNotIn("cleanup", fake.ops)
        self.assertNotIn(("editSomething", {}), fake.calls)

    def test_guard_skips_the_edit_when_the_scratch_sequence_cannot_be_activated(self):
        self.write("pr_demo.py", CHECK_OK)
        fake = FakePremiere(refuse_from=1)
        _code, _l, fake = self.run_smoke(fake=fake)
        edits = [c for c in fake.calls if c[0] == "editSomething"]
        self.assertEqual(edits, [])    # the user's sequence stayed active, so nothing edited it
        row = [r for r in self.rows()["rows"] if r["name"] == "edits"]
        self.assertEqual(row[0]["status"], "SKIP")

    def test_a_failed_build_is_a_fail_row_and_edits_are_skipped(self):
        self.write("pr_demo.py", CHECK_OK)
        _code, _l, fake = self.run_smoke(fake=FakePremiere(fail_build=True))
        rows = self.rows()["rows"]
        self.assertEqual(next(r for r in rows if r["name"] == "scratch sequence")["status"], "FAIL")
        self.assertEqual(next(r for r in rows if r["name"] == "edits")["status"], "SKIP")
        self.assertNotIn("cleanup", fake.ops)   # nothing was created, nothing is removed

    def test_no_editing_check_means_no_scratch_build(self):
        self.write("pr_ro.py", 'APP = "premiere"\nCHECKS = [("a", lambda c: "fine", {})]\n')
        _code, _l, fake = self.run_smoke()
        self.assertNotIn("build", fake.ops)

    def test_needs_open_sequence_skips_when_nothing_is_open(self):
        self.write("pr_need.py", 'APP = "premiere"\nCHECKS = [("r", lambda c: "read", {"needs": ["open_sequence"]})]\n')
        fake = FakePremiere()
        orig = fake.script
        fake.script = lambda a: dict(orig(a), active=None) if a["op"] == "state" else orig(a)
        _code, _l, _ = self.run_smoke(fake=fake)
        row = next(r for r in self.rows()["rows"] if r["name"] == "r")
        self.assertEqual((row["status"], row["detail"]), ("SKIP", "no open sequence"))


class Recording(Base):
    def test_every_call_is_timed_and_recorded_with_the_user_name_scrubbed(self):
        self.write("pr_demo.py", CHECK_OK)
        self.run_smoke()
        path = os.path.join(self.fix, "premiere", "demo-good.json")
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        doc = json.loads(raw)
        self.assertNotIn("Nicolas", raw)
        self.assertIn("C:\\\\Users\\\\USER\\\\Videos", raw)
        call = doc["calls"][0]
        self.assertEqual(call["fn"], "nimbusTimeline")
        self.assertTrue(call["ok"])
        self.assertGreaterEqual(call["ms"], 0)
        self.assertEqual(call["response"]["fps"], 25.0)
        self.assertEqual(doc["app"], "premiere")

    def test_a_failed_call_is_recorded_with_its_error(self):
        self.write("pr_demo.py", CHECK_OK)
        self.run_smoke()
        doc = jload(os.path.join(self.fix, "premiere", "demo-crasher.json"))
        self.assertFalse(doc["calls"][0]["ok"])
        self.assertIn("host exploded", doc["calls"][0]["error"])
        self.assertNotIn("response", doc["calls"][0])

    def test_no_record_writes_no_fixtures(self):
        self.write("pr_demo.py", CHECK_OK)
        self.run_smoke(["--no-record"])
        self.assertFalse(os.path.exists(self.fix))

    def test_huge_responses_are_cut_and_call_lists_are_capped(self):
        self.write("pr_big.py", 'APP = "premiere"\n'
                   'def many(call):\n    for i in range(40):\n        call("getPlayheadPosition")\n'
                   '    return "ok"\nCHECKS = [("many", many, {})]\n')
        self.run_smoke()
        doc = jload(os.path.join(self.fix, "premiere", "big-many.json"))
        self.assertEqual(len(doc["calls"]), es.MAX_RECORDED_CALLS)
        self.assertEqual(doc["callsTotal"], 40)
        cut = es._clip_response({"x": "y" * (es.MAX_RESPONSE_CHARS + 10)})
        self.assertTrue(cut["_truncated"])

    def test_token_values_and_secret_keys_never_reach_a_fixture(self):
        out = es.scrub({"token": "abc", "path": "/home/nicolas/x/y", "hex": "a" * 64, "mac": "/Users/Nicolas/Movies"}, {"Nicolas"})
        self.assertEqual(out["token"], "<redacted>")
        self.assertEqual(out["path"], "/home/USER/x/y")
        self.assertEqual(out["hex"], "<hex>")
        self.assertEqual(out["mac"], "/Users/USER/Movies")

    def test_latency_table_groups_by_tag_and_reports_percentiles(self):
        self.write("pr_lat.py", 'APP = "premiere"\n'
                   'def lat(call):\n    call.tag("clips=10")\n    for i in range(5):\n        call("nimbusTimeline")\n'
                   '    call.tag(None)\n    return "ok"\nCHECKS = [("lat", lat, {})]\n')
        _code, lines, _ = self.run_smoke()
        rep = self.rows()
        tagged = [r for r in rep["latency"] if r["fn"] == "nimbusTimeline"]
        self.assertEqual((tagged[0]["tag"], tagged[0]["n"]), ("clips=10", 5))
        self.assertTrue(any(r["fn"] == "ping" and r["tag"] == "idle" and r["n"] == 20 for r in rep["latency"]))
        self.assertTrue(any("clips=10" in l and "p95" in l for l in lines))

    def test_percentile(self):
        self.assertEqual(es.percentile([1, 2, 3, 4, 5], .5), 3)
        self.assertEqual(es.percentile([10], .95), 10)
        self.assertEqual(es.percentile([], .5), 0.0)
        self.assertAlmostEqual(es.percentile([0, 100], .95), 95)

    def test_report_file_default_name_has_the_date(self):
        self.write("pr_ok.py", 'APP = "premiere"\nCHECKS = [("a", lambda c: "fine", {})]\n')
        lines = []
        backend = es.Backend("premiere", call=FakePremiere().call, ping=lambda: 1.0)
        es.main(["--no-record"], out=lines.append, backend_factory=lambda *a: (backend, None), checks_dir=self.checks,
                fixtures_dir=self.fix, env_factory=lambda pm, which=None: [], report_dir=self.tmp)
        import datetime
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, f"editing-smoke-{datetime.date.today().isoformat()}.json")))


class Environment(unittest.TestCase):
    class PM:
        TOKEN_PATH = ""
        HOST, PORT = "127.0.0.1", 9811
        PANEL_SRC = ""
        def __init__(self, token="x" * 64, app="C:\\Adobe\\Premiere.exe", remote=False, ext=""):
            self._t, self._a, self._r, self._e = token, app, remote, ext
            self.TOKEN_PATH = os.path.join(tempfile.mkdtemp(), "tok")
            if token is not None:
                with open(self.TOKEN_PATH, "w") as f:
                    f.write(token)
        def is_remote(self): return self._r
        def app_path(self): return self._a
        def ext_dir(self): return self._e
        def _panel_stamp(self, root): return "stamp1"

    def names(self, rows):
        return {r["name"]: r for r in rows}

    def test_all_good(self):
        ext = tempfile.mkdtemp()
        with open(os.path.join(ext, ".nimbus-stamp"), "w") as f:
            f.write("stamp1")
        rows = self.names(es.env_rows(self.PM(ext=ext), which=lambda t: "/usr/bin/" + t, platform="win32", glob_=lambda p: ["C:\\AME.exe"]))
        self.assertTrue(all(r["status"] == "PASS" for r in rows.values()), rows)
        self.assertNotIn("x" * 64, json.dumps(rows))     # the token value is never printed
        self.assertIn("64 characters", rows["token present"]["detail"])

    def test_problems(self):
        ext = tempfile.mkdtemp()
        with open(os.path.join(ext, ".nimbus-stamp"), "w") as f:
            f.write("old")
        rows = self.names(es.env_rows(self.PM(token="short", app="", ext=ext), which=lambda t: None, platform="win32", glob_=lambda p: []))
        for name in ("Premiere installed", "panel installed and current", "token present", "ffmpeg", "ffprobe", "Media Encoder"):
            self.assertEqual(rows[name]["status"], "FAIL", name)
        self.assertIn("out of date", rows["panel installed and current"]["detail"])

    def test_not_installed_panel_and_remote(self):
        rows = self.names(es.env_rows(self.PM(ext=os.path.join(tempfile.mkdtemp(), "nope")), which=lambda t: t, platform="darwin", glob_=lambda p: ["a"]))
        self.assertEqual(rows["panel installed and current"]["status"], "FAIL")
        rows = self.names(es.env_rows(self.PM(remote=True), which=lambda t: t, platform="linux", glob_=lambda p: []))
        self.assertEqual(rows["Premiere installed"]["status"], "SKIP")
        self.assertEqual(rows["platform"]["status"], "SKIP")


class Media(unittest.TestCase):
    def test_ffmpeg_commands_for_the_three_rates(self):
        cmds = []

        def fake_run(cmd, **kw):
            cmds.append(cmd)
            open(cmd[-1], "wb").close()
            return subprocess.CompletedProcess(cmd, 0, "", "")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        files = es.make_media(tmp, run=fake_run, which=lambda t: "ffmpeg")
        self.assertEqual([f["fps"] for f in files], [23.976, 25.0, 29.97])
        joined = [" ".join(c) for c in cmds]
        self.assertIn("rate=24000/1001", joined[0])
        self.assertIn("rate=30000/1001", joined[2])
        self.assertTrue(all("sine=frequency=440" in j for j in joined))

    def test_ffmpeg_failure_raises(self):
        with self.assertRaises(RuntimeError):
            es.make_media(tempfile.mkdtemp(), run=lambda c, **k: subprocess.CompletedProcess(c, 1, "", "no encoder"), which=lambda t: "ffmpeg")


class HelperScript(unittest.TestCase):
    def test_is_es3_and_parses(self):
        for bad in ("let ", "const ", "=>", "`"):
            self.assertNotIn(bad, es.SCRATCH_JSX)
        if not shutil.which("node"):
            self.skipTest("node not installed")
        r = subprocess.run(["node", "-e", "new (require('vm').Script)(process.argv[1])", es.SCRATCH_JSX], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_runs_against_a_fake_host_object_model(self):
        """node:vm with a tiny app/Time mock: state, build, activate, cleanup behave and nothing leaves the project."""
        if not shutil.which("node"):
            self.skipTest("node not installed")
        js = r"""
        const vm = require('vm'); const src = process.argv[1];
        function mk() {
          const seqs = [{name: 'Mine', sequenceID: 'u1'}], root = {children: {numItems: 0}};
          const kids = []; function sync() { root.children = {numItems: kids.length}; kids.forEach((k, i) => root.children[i] = k); }
          const P = { name: 'P', rootItem: root, sequences: {get numSequences() { return seqs.length; }}, activeSequence: seqs[0] };
          function sync2() { P.sequences = {numSequences: seqs.length}; seqs.forEach((s, i) => P.sequences[i] = s); }
          sync2();
          root.createBin = n => { const b = {name: n, nodeId: 'bin1', type: 2, children: {numItems: 0}, files: [], deleteBin: () => { kids.splice(kids.indexOf(b), 1); sync(); }}; kids.push(b); sync(); return b; };
          P.importFiles = (files, s, bin) => { files.forEach((f, i) => { bin.children[i] = {name: f, type: 1, getMediaPath: () => 'C:\\\\LONGUS~1\\' + f.toUpperCase(), nodeId: 'f' + i}; }); bin.children.numItems = files.length; return true; };
          P.createNewSequenceFromClips = (n, items) => { seqs.push({name: n, sequenceID: 's' + seqs.length}); sync2(); };
          P.openSequence = id => { P.activeSequence = seqs.find(s => s.sequenceID === id); return true; };
          P.deleteSequence = s => { seqs.splice(seqs.indexOf(s), 1); sync2(); };
          return {P, seqs, kids};
        }
        const world = mk();
        function run(args) {
          const ctx = {app: {project: world.P, version: '26.0', build: '1'}, ProjectItemType: {BIN: 2, CLIP: 1}, Time: function () {},
                       $: {global: {_scriptArgs: args}}, qe: {}};
          return JSON.parse(JSON.stringify(vm.runInNewContext(src, ctx)));
        }
        const out = {};
        out.build = run({op: 'build', bin: 'Nimbus Smoke', seq: 'Nimbus Smoke', files: ['a.mp4', 'b.mp4']});
        out.active = run({op: 'activate', id: out.build.sequence.id}).active.name;
        out.cleanup = run({op: 'cleanup', keepIds: out.build.before, binNodeId: out.build.bin.nodeId, prevId: out.build.prevActive.id});
        out.restored = world.P.activeSequence.name;
        out.left = world.seqs.map(s => s.name); out.bins = world.kids.length;
        console.log(JSON.stringify(out));
        """
        r = subprocess.run(["node", "-e", js, es.SCRATCH_JSX], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["build"]["ok"], out)
        self.assertEqual(out["build"]["imported"], 2)
        self.assertEqual(out["active"], "Nimbus Smoke")
        self.assertEqual(out["left"], ["Mine"])
        self.assertEqual(out["bins"], 0)
        self.assertEqual(out["restored"], "Mine")          # the user's own sequence is active again
        self.assertTrue(out["cleanup"]["binRemoved"])
        self.assertEqual(out["cleanup"]["removedSequences"], ["Nimbus Smoke"])


class Wrapper(unittest.TestCase):
    def test_premiere_smoke_delegates_read_only(self):
        import premiere_smoke
        seen = []
        with patch.object(es, "main", lambda argv, **k: seen.append(argv) or 0):
            self.assertEqual(premiere_smoke.main(["--install", "--json", "x.json"]), 0)
        self.assertEqual(seen[0][:3], ["--app", "premiere", "--read-only"])
        self.assertIn("--install", seen[0])
        self.assertIn("x.json", seen[0])


if __name__ == "__main__":
    unittest.main()
