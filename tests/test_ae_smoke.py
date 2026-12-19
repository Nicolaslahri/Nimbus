"""tools/ae_smoke.py (the After Effects real-app smoke runner) driven in-process against a fake bridge. No After Effects needed."""
import copy
import getpass
import json
import os
import sys
import tempfile
import textwrap
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ae_smoke  # noqa: E402

REAL_CHECKS = os.path.join(ROOT, "tools", "smoke_checks")


class Err(RuntimeError):
    pass


class FakeAE:
    """A stand-in for aftereffects.call: a project with comps, layers and an undo stack, answering what the runner and the
    ae_core / ae_latency checks ask. Every call sleeps 1 ms like a round trip."""

    def __init__(self, probe=None, user_comp="Client Reel", project="ClientProject.aep"):
        self.calls, self.comps, self.active, self.next_id, self.history = [], {}, None, 100, []
        self.project = project
        self.probe = dict({"version": 26.0, "build": "26.0 x1", "scriptingFileNetwork": True, "scriptingFileNetworkKnown": True,
                           "projectOpen": False, "os": "Windows 11"}, **(probe or {}))
        self.user_id = self._add_comp(user_comp)
        self.active = self.user_id
        self.fail = {}      # fn -> exception to raise
        self.latency = 0.001

    def _add_comp(self, name):
        names = {c["name"] for c in self.comps.values()}
        final, n = name, 2
        while final in names:
            final, n = f"{name} {n}", n + 1
        self.next_id += 1
        self.comps[self.next_id] = {"name": final, "layers": []}
        return self.next_id

    def names(self):
        return [c["name"] for c in self.comps.values()]

    def _push(self):
        self.history.append((self.active, copy.deepcopy(self.comps[self.active]["layers"])))

    def __call__(self, fn, args=None, timeout=30):
        time.sleep(self.latency)
        args = args or {}
        self.calls.append((fn, args))
        if fn in self.fail:
            raise self.fail[fn]
        return self._run(fn, args, group=False)

    def count(self, fn):
        return sum(1 for f, _ in self.calls if f == fn)

    def _spec(self, args, key="specJson"):
        v = args.get(key, {})
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                raise Err("Invalid command arguments: bad json") from None
        return v

    def _run(self, fn, args, group):
        comp = self.comps.get(self.active)
        if fn == "aePing":
            return {"ae": True, "version": 26.0, "projectOpen": False, "project": self.project, "comp": comp["name"] if comp else ""}
        if fn == "aeSetupProbe":
            return dict(self.probe)
        if fn == "aeHandoffImport":
            manifest = self._spec(args, "manifestJson")
            # the real host names the comp "<first clip name> (PR <id>)", not after the sequence
            cid = self._add_comp(f"{manifest['clips'][0]['name']} (PR {manifest['id']})")
            self.active = cid
            return {"comp": {"id": cid, "name": self.comps[cid]["name"]}, "imported": 1, "missing": [], "skipped": []}
        if fn == "aeCompCreate":
            spec = self._spec(args)
            cid = self._add_comp(spec["name"])
            self.active = cid
            return {"id": cid, "name": self.comps[cid]["name"], "width": spec["width"], "height": spec["height"], "fps": spec["fps"],
                    "duration": spec["duration"], "numLayers": 0}
        if fn == "aeCompInfo":
            self._spec(args)
            return {"id": self.active, "name": comp["name"], "numLayers": len(comp["layers"])}
        if fn == "aeCompRemove":
            spec = self._spec(args)
            removed, skipped = [], []
            for i in spec["ids"]:
                if i in self.comps and self.comps[i]["name"].startswith(spec["namePrefix"]):
                    removed.append(self.comps.pop(i)["name"])
                else:
                    skipped.append(i)
            return {"removed": removed, "skipped": skipped}
        if fn in ("aeSolid", "aeTextAdd", "aeCompSafeZone", "aeResolveScratch"):
            spec = self._spec(args)
            if not group:
                self._push()
            name = spec.get("name") or spec.get("label") or spec.get("text") or "layer"
            comp["layers"].insert(0, {"name": name})
            return {"index": 1, "name": name}
        if fn == "aeDelete":
            spec = self._spec(args)
            if any(i < 1 or i > len(comp["layers"]) for i in spec["indexes"]):
                raise Err("aeDelete failed: layer index out of range (1-based)")
            self._push()
            for i in sorted(spec["indexes"], reverse=True):
                del comp["layers"][i - 1]
            return {"removed": 1}
        if fn == "aeSnapshot":
            return {"project": {"name": self.project, "path": "C:\\Users\\" + getpass.getuser() + "\\x.aep"}, "comp": {"name": comp["name"]},
                    "layers": [{"index": i + 1, "name": l["name"]} for i, l in enumerate(comp["layers"][:500])]}
        if fn == "aeQuickMenu":
            if not self.history:
                return {"name": "undo", "id": 16, "via": "fallback id"}
            cid, layers = self.history.pop()
            self.comps[cid]["layers"] = layers
            return {"name": "undo", "id": 16, "via": "fallback id", "verified": True}
        if fn == "aeActivate":
            self.active = args["id"]
            return {}
        if fn == "aeBatch":
            stop = args.get("stopOnError", True)
            if args.get("groupLabel"):
                self._push()
            results = []
            for step in args["steps"]:
                if step["fn"] in ("aeBatch", "aeDispatch"):
                    results.append({"ok": False, "error": "no nested batches"})
                else:
                    try:
                        results.append({"ok": True, "data": self._run(step["fn"], step.get("args") or {}, group=bool(args.get("groupLabel")))})
                    except Err as e:
                        results.append({"ok": False, "error": str(e)})
                if not results[-1]["ok"] and stop:
                    break
            return {"results": results, "done": len(results), "total": len(args["steps"])}
        raise Err(f"Unsupported After Effects command: {fn}")


def copy_file(src, dst):
    with open(dst, "w", encoding="utf-8") as out:
        out.write(slurp(src))


def put(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def slurp(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write_checks(folder, **files):
    for name, body in files.items():
        with open(os.path.join(folder, name + ".py"), "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(body))


def run(fake, checks_dir, *argv, media=True, env=None, probe_backend=None, clock=None):
    """-> (exit code, output text, fixtures dir, report dict)."""
    tmp = tempfile.mkdtemp(prefix="ae_smoke_test_")
    lines = []
    fixtures = os.path.join(tmp, "fixtures")
    report_path = os.path.join(tmp, "report.json")
    ticks = iter(x * 0.25 for x in range(100000))
    code = ae_smoke.main(list(argv) + ["--json", report_path], out=lines.append,
                         backend_factory=lambda h, p: probe_backend or ae_smoke.Backend(call=fake, am=None),
                         checks_dir=checks_dir, fixtures_dir=fixtures, report_dir=tmp,
                         env_factory=env or (lambda am, which=None, want_render=False: []),
                         media_factory=(lambda d: "C:\\clip.mp4") if media else (lambda d: (_ for _ in ()).throw(RuntimeError("no ffmpeg"))),
                         clock=clock or (lambda: next(ticks)))
    report = {}
    if os.path.isfile(report_path):
        with open(report_path, encoding="utf-8") as f:
            report = json.load(f)
    return code, "\n".join(lines), fixtures, report


def rows_by_name(report):
    return {r["name"]: r for r in report["rows"]}


class RunnerBasics(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ae_checks_")

    def test_pass_fail_skip_and_crashing_check(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def ok(call): return "all good"
            def bad(call): raise AssertionError("scale is 5")
            def skipper(call): return ("skip", "nothing selected")
            def boom(call): raise ValueError("kaput")
            def exits(call): raise SystemExit(3)
            CHECKS = [("ok", ok, {}), ("bad", bad, {}), ("skipper", skipper), ("boom", boom), ("exits", exits)]
        ''')
        code, text, _, report = run(FakeAE(), self.dir)
        r = rows_by_name(report)
        self.assertEqual((r["ok"]["status"], r["ok"]["detail"]), ("PASS", "all good"))
        self.assertEqual(r["bad"]["status"], "FAIL")
        self.assertIn("assertion: scale is 5", r["bad"]["detail"])
        self.assertEqual((r["skipper"]["status"], r["skipper"]["detail"]), ("SKIP", "nothing selected"))
        self.assertIn("ValueError: kaput", r["boom"]["detail"])
        self.assertEqual(r["exits"]["status"], "FAIL")
        self.assertEqual(code, 1)
        self.assertIn("RESULT: 3 check(s) failed", text)
        self.assertEqual(report["failed"], 3)

    def test_exit_code_zero_when_nothing_fails(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            CHECKS = [("ok", lambda call: "fine", {}), ("skip", lambda call: ("skip", "later"), {})]
        ''')
        code, text, _, report = run(FakeAE(), self.dir)
        self.assertEqual(code, 0)
        self.assertEqual(report["failed"], 0)
        self.assertIn("RESULT: all good", text)
        self.assertTrue(any("connect + ping" == r["name"] and r["status"] == "PASS" for r in report["rows"]))

    def test_broken_check_file_is_one_fail_row(self):
        write_checks(self.dir, ae_syntax="CHECKS = [", ae_nochecks="APP = 'ae'\n", ae_ok='''
            APP = "ae"
            CHECKS = [("fine", lambda call: "yes", {})]
        ''', ae_badentry='''
            APP = "ae"
            CHECKS = [("x", "not callable", {})]
        ''', ae_other='''
            APP = "premiere"
            CHECKS = [("never", lambda call: "no", {})]
        ''')
        code, _, _, report = run(FakeAE(), self.dir)
        r = rows_by_name(report)
        self.assertEqual(r["ae_syntax: load"]["status"], "FAIL")
        self.assertEqual(r["ae_nochecks: load"]["status"], "FAIL")
        self.assertEqual(r["ae_badentry: load"]["status"], "FAIL")
        self.assertEqual(r["fine"]["status"], "PASS")
        self.assertNotIn("never", r)
        self.assertEqual(code, 1)

    def test_timing_is_captured_per_check_and_call(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def f(call):
                call("aePing")
                return str(round(call.last_ms) >= 1)
            CHECKS = [("timed", f, {})]
        ''')
        _, _, fixtures, report = run(FakeAE(), self.dir)
        self.assertEqual(rows_by_name(report)["timed"]["ms"], 250.0)       # the injected clock ticks 0.25 s per read
        self.assertEqual(rows_by_name(report)["timed"]["detail"], "True")
        with open(os.path.join(fixtures, "ae", "demo-timed.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["calls"][0]["fn"], "aePing")
        self.assertTrue(doc["calls"][0]["ok"])
        self.assertGreater(doc["calls"][0]["ms"], 0)
        self.assertEqual(doc["app"], "ae")

    def test_list_touches_nothing(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            CHECKS = [("one", lambda c: "x", {"mutates": True}), ("two", lambda c: "x", {"needs": ["render"]})]
        ''', ae_broken="raise RuntimeError('nope')")
        lines = []

        def never(h, p):
            raise AssertionError("--list must not connect")
        code = ae_smoke.main(["--list"], out=lines.append, backend_factory=never, checks_dir=self.dir)
        self.assertEqual(code, 0)
        text = "\n".join(lines)
        self.assertIn("one  mutates", text)
        self.assertIn("two", text)
        self.assertIn("BROKEN", text)
        lines.clear()
        ae_smoke.main(["--list", "--only", "two"], out=lines.append, backend_factory=never, checks_dir=self.dir)
        self.assertTrue(all("one" not in l for l in lines))

    def test_only_filter(self):
        write_checks(self.dir, ae_alpha='APP = "ae"\nCHECKS = [("first", lambda c: "x", {}), ("second", lambda c: "y", {})]\n')
        _, _, _, report = run(FakeAE(), self.dir, "--only", "sec")
        names = [r["name"] for r in report["rows"]]
        self.assertIn("second", names)
        self.assertNotIn("first", names)

    def test_latency_file_runs_last(self):
        order = os.path.join(self.dir, "order.txt")
        body = ('APP = "ae"\ndef f(call):\n    with open(%r, "a") as fh:\n        fh.write("NAME,")\n    return "x"\n'
                'CHECKS = [("NAME", f, {})]\n' % order)
        for n in ("ae_latency", "ae_zeta", "ae_alpha"):
            put(os.path.join(self.dir, n + ".py"), body.replace("NAME", n[3:]))
        run(FakeAE(), self.dir)
        self.assertEqual(slurp(order), "alpha,zeta,latency,")

    def test_not_connected(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("one", lambda c: "x", {})]\n')
        fake = FakeAE()
        fake.fail["aePing"] = TimeoutError("After Effects did not answer: a dialog may be open")
        code, text, _, report = run(fake, self.dir)
        r = rows_by_name(report)
        self.assertEqual(r["connect + ping"]["status"], "FAIL")
        self.assertIn("modal dialog", r["connect + ping"]["detail"])
        self.assertEqual(r["one"]["status"], "SKIP")
        self.assertEqual(code, 1)

    def test_no_bridge_at_all(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("one", lambda c: "x", {})]\n')
        code, _, _, report = run(None, self.dir, probe_backend=ae_smoke.Backend(note="cannot import aftereffects.py"))
        r = rows_by_name(report)
        self.assertEqual(r["connect"]["status"], "SKIP")
        self.assertEqual(r["one"]["status"], "SKIP")
        self.assertEqual(code, 0)

    def test_timeout_adds_modal_dialog_hint(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def stuck(call): call("aeSlow", {}, timeout=1)
            CHECKS = [("stuck", stuck, {})]
        ''')
        fake = FakeAE()
        fake.fail["aeSlow"] = TimeoutError("After Effects did not answer: a dialog may be open")
        _, text, _, report = run(fake, self.dir)
        self.assertIn("modal dialog may be open", rows_by_name(report)["stuck"]["detail"])
        self.assertIn("modal dialog", text)


class ScratchAndGuard(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ae_checks_")

    def test_scratch_is_built_with_the_documented_layers_and_removed_by_id(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def f(call): return call.scratch["comp"] + ":" + str(call.scratch["layers"])
            CHECKS = [("edit", f, {"mutates": True})]
        ''')
        fake = FakeAE()
        code, _, _, report = run(fake, self.dir)
        r = rows_by_name(report)
        self.assertEqual(r["scratch comp"]["status"], "PASS", r["scratch comp"]["detail"])
        self.assertEqual(r["edit"]["detail"], "Nimbus Smoke:4")
        create = [a for f, a in fake.calls if f == "aeCompCreate"][0]["specJson"]
        self.assertEqual((create["width"], create["height"], create["fps"], create["duration"]), (1920, 1080, 30, 10))
        self.assertEqual(r["scratch cleanup"]["status"], "PASS")
        # the user's comp survives, ours are gone
        self.assertEqual(fake.names(), ["Client Reel"])
        removal = [a for f, a in fake.calls if f == "aeCompRemove"][0]["specJson"]
        self.assertNotIn(fake.user_id, removal["ids"])
        self.assertEqual(removal["namePrefix"], "Nimbus Smoke")
        self.assertEqual(code, 0)

    def test_existing_comp_with_the_scratch_name_is_not_removed(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("edit", lambda c: "x", {"mutates": True})]\n')
        fake = FakeAE(user_comp="Nimbus Smoke")
        run(fake, self.dir)
        self.assertEqual(fake.names(), ["Nimbus Smoke"])

    def test_guard_refuses_edits_when_another_comp_becomes_active(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def wander(call):
                call("aeActivate", {"id": 101})          # a check that leaves the scratch comp
                call("aeSolid", {"specJson": {"name": "must not be made"}})
            def reads_are_fine(call):
                call("aeActivate", {"id": 101})
                return call("aeCompInfo", {"specJson": {}})["name"]
            CHECKS = [("wander", wander, {"mutates": True}), ("reads", reads_are_fine, {"mutates": True})]
        ''')
        fake = FakeAE()
        _, _, _, report = run(fake, self.dir)
        r = rows_by_name(report)
        self.assertEqual(r["wander"]["status"], "FAIL")
        self.assertIn("refused aeSolid", r["wander"]["detail"])
        self.assertEqual(fake.comps[101]["layers"], [])        # the user's comp was never edited
        self.assertEqual(sum(1 for f, a in fake.calls if f == "aeSolid" and a["specJson"].get("name") == "must not be made"), 0)
        # the next mutating check starts with the user's comp active: skipped, not run
        self.assertEqual(r["reads"]["status"], "SKIP")
        self.assertIn("scratch comp is not active", r["reads"]["detail"])

    def test_edits_that_look_like_reads_still_go_through_the_guard(self):
        # aeResolveScratch (adds a solid) and aeShapeProbe (adds a shape layer) match the read-only name prefixes
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def sneaky(call):
                call("aeActivate", {"id": 101})
                call("aeResolveScratch", {"action": "make"})
            CHECKS = [("sneaky", sneaky, {"mutates": True})]
        ''')
        fake = FakeAE()
        _, _, _, report = run(fake, self.dir)
        self.assertEqual(rows_by_name(report)["sneaky"]["status"], "FAIL")
        self.assertEqual(fake.comps[101]["layers"], [])
        import importlib.util
        spec = importlib.util.spec_from_file_location("ae_smoke_mod", os.path.join(os.path.dirname(REAL_CHECKS), "ae_smoke.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for fn in ("aeSnapshot", "aePing", "aeCompInfo", "aeSetupProbe", "aeTextRead", "aeKeysRead"):
            self.assertTrue(mod.is_read_only(fn), fn)
        for fn in ("aeResolveScratch", "aeResolveSelect", "aeShapeProbe", "aeSolid", "aeBatch", "aeDelete"):
            self.assertFalse(mod.is_read_only(fn), fn)

    def test_guard_allows_comps_named_nimbus_smoke(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def own(call):
                made = call("aeCompCreate", {"specJson": {"name": "Nimbus Smoke variant", "width": 100, "height": 100, "fps": 25, "duration": 1}})
                call("aeSolid", {"specJson": {"name": "inside"}})
                return made["name"]
            CHECKS = [("own", own, {"mutates": True})]
        ''')
        _, _, _, report = run(FakeAE(), self.dir)
        self.assertEqual(rows_by_name(report)["own"]["status"], "PASS")

    def test_non_mutating_checks_run_on_the_users_comp_without_the_guard(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def reads(call): return call("aeCompInfo", {"specJson": {}})["name"]
            CHECKS = [("reads", reads, {"mutates": False})]
        ''')
        fake = FakeAE()
        _, _, _, report = run(fake, self.dir, "--read-only")
        self.assertEqual(rows_by_name(report)["reads"]["detail"], "Client Reel")

    def test_read_only_flag_skips_edits_and_builds_nothing(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("edit", lambda c: "x", {"mutates": True}), ("read", lambda c: "y", {})]\n')
        fake = FakeAE()
        code, _, _, report = run(fake, self.dir, "--read-only")
        r = rows_by_name(report)
        self.assertEqual(r["edit"]["status"], "SKIP")
        self.assertIn("--read-only", r["edit"]["detail"])
        self.assertEqual(r["read"]["status"], "PASS")
        self.assertEqual(fake.count("aeCompCreate"), 0)
        self.assertEqual(code, 0)

    def test_scratch_comp_failure_skips_edits(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("edit", lambda c: "x", {"mutates": True})]\n')
        fake = FakeAE()
        fake.fail["aeCompCreate"] = Err("aeCompCreate failed: nope")
        code, _, _, report = run(fake, self.dir)
        r = rows_by_name(report)
        self.assertEqual(r["scratch comp"]["status"], "FAIL")
        self.assertEqual(r["edit"]["status"], "SKIP")
        self.assertEqual(code, 1)

    def test_missing_clip_does_not_stop_the_scratch_comp(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("edit", lambda c: "x", {"mutates": True})]\n')
        fake = FakeAE()
        _, _, _, report = run(fake, self.dir, media=False)
        r = rows_by_name(report)
        self.assertEqual(r["scratch clip"]["status"], "SKIP")
        self.assertEqual(r["edit"]["status"], "PASS")
        self.assertEqual(fake.count("aeHandoffImport"), 0)


class PreferenceAndRender(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ae_checks_")

    def test_scripting_preference_off_skips_dependent_checks_with_the_menu_path(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def saves(call): raise AssertionError("must not run")
            def late(call): raise RuntimeError("scripts may not write files yet: turn on Edit > Settings")
            CHECKS = [("saves", saves, {"needs": ["scripting_write"]}), ("late", late, {}), ("plain", lambda c: "fine", {})]
        ''')
        fake = FakeAE(probe={"scriptingFileNetwork": False})
        code, text, _, report = run(fake, self.dir)
        r = rows_by_name(report)
        self.assertEqual(r["saves"]["status"], "SKIP")
        self.assertIn("Allow Scripts to Write Files and Access Network", r["saves"]["detail"])
        self.assertEqual(r["late"]["status"], "SKIP")
        self.assertEqual(r["plain"]["status"], "PASS")
        self.assertEqual(r["scripting write preference"]["status"], "SKIP")
        self.assertIn("Scripting & Expressions", text)
        self.assertEqual(code, 0)

    def test_preference_unknown_does_not_skip(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("saves", lambda c: "ran", {"needs": ["scripting_write"]})]\n')
        _, _, _, report = run(FakeAE(probe={"scriptingFileNetwork": False, "scriptingFileNetworkKnown": False}), self.dir)
        self.assertEqual(rows_by_name(report)["saves"]["status"], "PASS")

    def test_pref_text_while_preference_on_is_a_real_failure(self):
        write_checks(self.dir, ae_demo='''
            APP = "ae"
            def late(call): raise RuntimeError("scripts may not write files")
            CHECKS = [("late", late, {})]
        ''')
        _, _, _, report = run(FakeAE(), self.dir)
        self.assertEqual(rows_by_name(report)["late"]["status"], "FAIL")

    def test_render_checks_need_the_flag(self):
        write_checks(self.dir, ae_demo='APP = "ae"\nCHECKS = [("render", lambda c: "rendered", {"needs": ["render"]})]\n')
        _, _, _, report = run(FakeAE(), self.dir)
        self.assertEqual(rows_by_name(report)["render"]["status"], "SKIP")
        self.assertIn("--render", rows_by_name(report)["render"]["detail"])
        _, _, _, report = run(FakeAE(), self.dir, "--render")
        self.assertEqual(rows_by_name(report)["render"]["status"], "PASS")


class Scrubbing(unittest.TestCase):
    def test_user_name_and_project_are_scrubbed_from_fixtures_and_report(self):
        user = getpass.getuser()
        if len(user) < 3 or user.lower() in ("root", "user", "admin"):
            self.skipTest("no scrubbable user name on this machine")
        d = tempfile.mkdtemp(prefix="ae_checks_")
        write_checks(d, ae_demo='''
            APP = "ae"
            def f(call):
                call("aeSnapshot", {"optionsJson": '{"light": true}'})
                call("aeProjectCopy", {"label": "C:\\\\Users\\\\%s\\\\Docs"})
                return "C:\\\\Users\\\\%s\\\\Docs\\\\a.aep"
            CHECKS = [("paths", f, {"needs": []})]
        ''' % (user, user))
        fake = FakeAE()
        fake.fail["aeProjectCopy"] = RuntimeError("could not copy C:\\Users\\" + user + "\\Docs\\x.aep")
        _, text, fixtures, report = run(fake, d)
        blob = slurp(os.path.join(fixtures, "ae", "demo-paths.json")) + json.dumps(report)
        self.assertNotIn(user, blob)
        self.assertNotIn("ClientProject", blob)
        self.assertNotIn("Client Reel", blob)
        self.assertIn("<project>", blob)
        self.assertIn("C:\\\\Users\\\\USER", blob)

    def test_scrub_function(self):
        out = ae_smoke.scrub({"token": "abc", "path": "/home/bob/x", "n": ["C:\\Users\\bob\\y", "a" * 50],
                              "project": {"name": "Secret.aep", "path": "D:\\clients\\s.aep"}, "comp": "Client X"}, names={"bob"})
        self.assertEqual(out["token"], "<redacted>")
        self.assertEqual(out["path"], "/home/USER/x")
        self.assertEqual(out["n"][0], "C:\\Users\\USER\\y")
        self.assertEqual(out["n"][1], "<hex>")
        self.assertEqual(out["project"], {"name": "<project>", "path": "<path>"})
        self.assertEqual(out["comp"], "<comp>")
        self.assertEqual(ae_smoke.scrub({"comp": "Nimbus Smoke"}, names=set())["comp"], "Nimbus Smoke")

    def test_big_responses_are_cut_and_call_list_is_capped(self):
        d = tempfile.mkdtemp(prefix="ae_checks_")
        write_checks(d, ae_demo='''
            APP = "ae"
            def f(call):
                for _ in range(40): call("aePing")
            CHECKS = [("many", f, {})]
        ''')
        _, _, fixtures, _ = run(FakeAE(), d)
        doc = json.loads(slurp(os.path.join(fixtures, "ae", "demo-many.json")))
        self.assertEqual(doc["callsTotal"], 40)
        self.assertEqual(len(doc["calls"]), ae_smoke.MAX_RECORDED_CALLS)
        cut = ae_smoke._clip_response({"x": "y" * 70000})
        self.assertTrue(cut["_truncated"])

    def test_no_record_writes_no_fixtures(self):
        d = tempfile.mkdtemp(prefix="ae_checks_")
        write_checks(d, ae_demo='APP = "ae"\nCHECKS = [("a", lambda c: c("aePing") and "x", {})]\n')
        _, _, fixtures, _ = run(FakeAE(), d, "--no-record")
        self.assertFalse(os.path.exists(fixtures))


class Environment(unittest.TestCase):
    def am(self, **kw):
        d = tempfile.mkdtemp(prefix="ae_ext_")
        base = dict(HOST="127.0.0.1", PANEL_SRC=d, is_remote=lambda: False, app_path=lambda: "C:\\AfterFX.exe",
                    aerender_path=lambda: "C:\\aerender.exe", ext_dir=lambda: d, _panel_stamp=lambda root: "abc",
                    premiere=types.SimpleNamespace(TOKEN_PATH=os.path.join(d, "tok")))
        base.update(kw)
        return types.SimpleNamespace(**base), d

    def test_all_good_on_windows(self):
        am, d = self.am()
        put(os.path.join(d, ".nimbus-stamp"), "abc")
        put(am.premiere.TOKEN_PATH, "t" * 40)
        rows = {r["name"]: r for r in ae_smoke.env_rows(am, which=lambda n: "/bin/" + n, platform="win32",
                                                       debug_reader=lambda v: "1" if v >= 11 else None)}
        for name in ("platform", "After Effects installed", "aerender", "panel installed and current", "PlayerDebugMode", "token present", "ffmpeg"):
            self.assertEqual(rows[name]["status"], "PASS", (name, rows[name]))
        self.assertNotIn("t" * 40, json.dumps(rows))             # the token's value is never shown
        self.assertIn("40 characters", rows["token present"]["detail"])

    def test_problems(self):
        am, d = self.am(app_path=lambda: "", aerender_path=lambda: "")
        rows = {r["name"]: r for r in ae_smoke.env_rows(am, which=lambda n: None, platform="win32", debug_reader=lambda v: None,
                                                       want_render=True)}
        self.assertEqual(rows["After Effects installed"]["status"], "FAIL")
        self.assertEqual(rows["aerender"]["status"], "FAIL")
        self.assertEqual(rows["panel installed and current"]["status"], "FAIL")
        self.assertEqual(rows["PlayerDebugMode"]["status"], "FAIL")
        self.assertEqual(rows["token present"]["status"], "FAIL")
        self.assertEqual(rows["ffmpeg"]["status"], "SKIP")

    def test_stale_panel_and_aerender_skip_without_flag(self):
        am, d = self.am(aerender_path=lambda: "")
        put(os.path.join(d, ".nimbus-stamp"), "old")
        rows = {r["name"]: r for r in ae_smoke.env_rows(am, which=lambda n: n, platform="win32", debug_reader=lambda v: "1")}
        self.assertIn("out of date", rows["panel installed and current"]["detail"])
        self.assertEqual(rows["aerender"]["status"], "SKIP")

    def test_linux_and_missing_module(self):
        rows = ae_smoke.env_rows(None, platform="linux")
        self.assertEqual(rows[0]["status"], "SKIP")
        self.assertEqual(rows[1]["status"], "FAIL")

    def test_remote_machine(self):
        am, _ = self.am(is_remote=lambda: True, HOST="10.0.0.5")
        rows = {r["name"]: r for r in ae_smoke.env_rows(am, platform="win32")}
        self.assertEqual(rows["After Effects installed"]["status"], "SKIP")


class LatencyTable(unittest.TestCase):
    def test_percentiles_and_grouping(self):
        self.assertEqual(ae_smoke.percentile([1, 2, 3, 4, 5], .5), 3)
        self.assertEqual(ae_smoke.percentile([], .5), 0.0)
        calls = [{"fn": "aeSnapshot", "tag": "light@10", "ms": m, "ok": True} for m in (10, 20, 30)] + \
                [{"fn": "aePing", "tag": None, "ms": 5, "ok": False}, {"fn": "aeSolid", "tag": None, "ms": 9, "ok": True}]
        t = ae_smoke.latency_table(calls)
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["n"], t[0]["p50"], t[0]["max"]), (3, 20, 30))


class RealCheckFiles(unittest.TestCase):
    """tools/smoke_checks/ae_core.py and ae_latency.py against the fake bridge: they pass where After Effects behaves as documented."""

    def run_only(self, only):
        d = tempfile.mkdtemp(prefix="ae_real_")
        for name in ("ae_core.py", "ae_latency.py"):
            copy_file(os.path.join(REAL_CHECKS, name), os.path.join(d, name))
        fake = FakeAE()
        code, text, fixtures, report = run(fake, d, "--only", only)
        return fake, code, text, report, fixtures

    def test_ae_core_passes_on_a_documented_host(self):
        fake, code, text, report, _ = self.run_only("core")
        r = rows_by_name(report)
        for name in ("dispatch error envelope", "batch stop-on-error", "undo group is one entry", "JSON polyfill unicode round trip",
                     "1-based layer index guard"):
            self.assertEqual(r[name]["status"], "PASS", (name, r[name]["detail"]))
        self.assertEqual(code, 0, text)
        self.assertEqual(fake.names(), ["Client Reel"])

    def test_undo_group_failure_is_reported_when_the_group_is_three_entries(self):
        d = tempfile.mkdtemp(prefix="ae_real_")
        copy_file(os.path.join(REAL_CHECKS, "ae_core.py"), os.path.join(d, "ae_core.py"))
        fake = FakeAE()
        orig = fake._run

        def ungrouped(fn, args, group):         # a host that ignores groupLabel: three entries
            if fn == "aeBatch":
                args = dict(args, groupLabel="")
            return orig(fn, args, group)
        fake._run = ungrouped
        _, _, _, report = run(fake, d, "--only", "undo group")
        r = rows_by_name(report)["undo group is one entry"]
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("not 1", r["detail"])

    def test_ae_latency_builds_layers_and_reports_timings(self):
        fake, code, text, report, _ = self.run_only("latency")
        r = rows_by_name(report)
        self.assertEqual(r["aeSnapshot light/full at 10, 100, 300 layers"]["status"], "PASS", r["aeSnapshot light/full at 10, 100, 300 layers"]["detail"])
        self.assertEqual(r["batched 50 steps vs 50 single calls"]["status"], "PASS", r["batched 50 steps vs 50 single calls"]["detail"])
        tags = {(l["fn"], l["tag"]) for l in report["latency"]}
        for want in (("aeSnapshot", "light@10"), ("aeSnapshot", "full@100"), ("aeSnapshot", "light@300"), ("aeBatch", "batch-50"),
                     ("aePing", "single-50")):
            self.assertIn(want, tags)
        self.assertIn("latency (ms)", text)


class MediaAndInstall(unittest.TestCase):
    def test_make_media_runs_ffmpeg_once_and_reuses_the_file(self):
        d = tempfile.mkdtemp(prefix="ae_media_")
        seen = []

        def fake_run(cmd, **kw):
            seen.append(cmd)
            with open(cmd[-1], "wb") as fh:
                fh.write(b"x")
            return types.SimpleNamespace(returncode=0, stderr="")
        p = ae_smoke.make_media(d, run=fake_run, which=lambda n: "ffmpeg")
        self.assertTrue(os.path.isfile(p))
        self.assertEqual(ae_smoke.make_media(d, run=fake_run, which=lambda n: "ffmpeg"), p)
        self.assertEqual(len(seen), 1)

    def test_make_media_failure(self):
        d = tempfile.mkdtemp(prefix="ae_media_")
        with self.assertRaises(RuntimeError):
            ae_smoke.make_media(d, run=lambda cmd, **kw: types.SimpleNamespace(returncode=1, stderr="boom"), which=lambda n: "ffmpeg")

    def test_install_flag_calls_the_module(self):
        d = tempfile.mkdtemp(prefix="ae_checks_")
        write_checks(d, ae_demo='APP = "ae"\nCHECKS = [("a", lambda c: "x", {})]\n')
        installed = []
        am = types.SimpleNamespace(install=lambda force=False: installed.append(force) or "installed", is_remote=lambda: True, HOST="h",
                                   premiere=types.SimpleNamespace(TOKEN_PATH="/nonexistent"))
        fake = FakeAE()
        _, text, _, _ = run(fake, d, "--install", probe_backend=ae_smoke.Backend(call=fake, am=am), env=ae_smoke.env_rows)
        self.assertEqual(installed, [False])
        self.assertIn("install: installed", text)


if __name__ == "__main__":
    unittest.main()
