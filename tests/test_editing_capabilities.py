"""editing/capabilities.py: cache keying, ladder ordering, report persistence, table text, commands (no Premiere needed).
The host side (nimbusProbe) is tested in tests/editing_capabilities.cjs; its recorded responses are the fixtures used here."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import capabilities as C  # noqa: E402
from editing.core import match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "premiere_caps")


def _text(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def _read(p):
    return json.loads(_text(p))


def _write(p, text):
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def fixture(name):
    with open(os.path.join(FIX, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


class Host:
    """A fake panel that answers nimbusProbe like the real host: skips when the key is known, else returns a recording."""

    def __init__(self, fx):
        self.fx = fx
        self.fake = FakePremiere()
        self.fake.on("nimbusProbe", self.probe)
        self.fake.on("nimbusCapsSet", lambda a: {"stored": True})

    def probe(self, a):
        o = json.loads(a["optionsJson"])
        key = self.fx["response"]["key"]
        if not o.get("force") and key in (o.get("known") or []):
            return {"skipped": True, "key": key, "version": self.fx["app"]["version"], "build": self.fx["app"]["build"]}
        return json.loads(json.dumps(self.fx["response"]))

    def ctx(self):
        return self.fake.context()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {k: os.environ.get(k) for k in ("NIMBUS_PREMIERE_CAPS", "NIMBUS_CAPS_AUTOPROBE")}
        os.environ["NIMBUS_PREMIERE_CAPS"] = os.path.join(self.tmp.name, ".nimbus", "premiere-caps.json")
        os.environ["NIMBUS_CAPS_AUTOPROBE"] = "0"
        C.forget()
        C._PROC.update(tried=False, failed_at=0.0, running=False)
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        C.forget()

    def reload(self):
        """Forget what this process holds in memory: the next read comes from the file (a new session)."""
        C._MEM["sig"] = C._MEM["data"] = None


class Unknown(Base):
    def test_nothing_probed_nothing_known(self):
        self.assertIsNone(C.get("razor_form"))
        self.assertEqual(C.get("razor_form", "x"), "x")
        self.assertFalse(C.known())
        self.assertEqual(C.ladder("razor_form", ["ticks", "timecode"]), ["ticks", "timecode"])
        self.assertEqual(C.table(), {})

    def test_get_ladder_report_never_call_the_bridge(self):
        import premiere
        real = premiere.call
        premiere.call = lambda *a, **k: self.fail("bridge call")
        try:
            C.get("qe")
            C.ladder("razor_form", ["timecode"])
            C.report("razor_form", "timecode", True)
            C.render()
        finally:
            premiere.call = real

    def test_report_before_any_probe_is_kept_for_the_first_probe(self):
        C.report("razor_form", "timecode", False)
        h = Host(fixture("pr25_6_all_ok"))
        C.probe(h.ctx())
        self.assertEqual(C.get("razor_form"), "ticks")
        self.assertEqual(C.ladder("razor_form", ["timecode", "ticks"]), ["ticks"])


class Probe(Base):
    def test_probe_caches_by_version_and_build(self):
        a, b = Host(fixture("pr25_6_all_ok")), Host(fixture("pr26_timecode_only"))
        r = C.probe(a.ctx())
        self.assertFalse(r["cached"])
        self.assertEqual(r["key"], "25.6.0|61")
        self.assertEqual(C.get("razor_form"), "timecode")
        # same version again: the host is asked, answers "skipped", nothing is probed
        r = C.probe(a.ctx())
        self.assertTrue(r["cached"])
        sent = [json.loads(x["optionsJson"]) for x in a.fake.called("nimbusProbe")]
        self.assertEqual(sent[1]["known"], ["25.6.0|61"])
        # another version is a separate entry; the first stays
        r = C.probe(b.ctx())
        self.assertEqual(r["key"], "26.0.2|84")
        self.assertEqual(C.get("razor_form"), "timecode")
        self.assertFalse(C.get("clip_start_write"))
        self.assertEqual(C.get("ripple_remove"), "move")
        d = _read(C.path())
        self.assertEqual(sorted(d["entries"]), ["25.6.0|61", "26.0.2|84"])
        self.assertEqual(d["current"], "26.0.2|84")
        # back on 25.6: cached entry becomes current again without a new scratch probe
        r = C.probe(a.ctx())
        self.assertTrue(r["cached"])
        self.assertEqual(C.get("clip_start_write"), True)

    def test_force_probes_again(self):
        h = Host(fixture("pr25_6_all_ok"))
        C.probe(h.ctx())
        r = C.probe(h.ctx(), force=True)
        self.assertFalse(r["cached"])
        self.assertTrue(json.loads(h.fake.called("nimbusProbe")[-1]["optionsJson"])["force"])

    def test_table_is_pushed_to_the_host(self):
        h = Host(fixture("pr26_timecode_only"))
        C.probe(h.ctx())
        pushed = json.loads(h.fake.called("nimbusCapsSet")[-1]["capsJson"])
        self.assertEqual(pushed["razor_form"], "timecode")
        self.assertEqual(pushed["razor_tc_sep"], ";")
        self.assertEqual(pushed["interp_codes"]["time"], None)

    def test_table_survives_a_new_process(self):
        C.probe(Host(fixture("pr26_timecode_only")).ctx())
        self.reload()
        self.assertEqual(C.get("razor_form"), "timecode")
        self.assertEqual(C.get("move_semantics"), "absolute")
        self.assertEqual(C.get("interp_codes")["bezier"], 5)

    def test_unreadable_probe_answer(self):
        fake = FakePremiere()
        fake.on("nimbusProbe", lambda a: {"nothing": 1})
        with self.assertRaises(editing.SkillError):
            C.probe(fake.context())

    def test_corrupt_file_is_ignored(self):
        os.makedirs(os.path.dirname(C.path()), exist_ok=True)
        _write(C.path(), "{nope")
        self.assertIsNone(C.get("qe"))
        C.probe(Host(fixture("pr25_6_all_ok")).ctx())
        self.assertTrue(C.get("qe"))


class Ladder(Base):
    def test_known_good_first_known_bad_dropped(self):
        C.probe(Host(fixture("pr26_timecode_only")).ctx())
        # ticks failed, timecode works, clone_trim was never testable from the panel
        self.assertEqual(C.ladder("razor_form", ["ticks", "timecode", "clone_trim"]), ["timecode", "clone_trim"])
        self.assertEqual(C.ladder("ripple_remove", ["remove_ripple", "move", "rewrite"]), ["move", "rewrite"])
        self.assertEqual(C.ladder("clip_start_write", ["native", "move"]), ["move"])
        self.assertEqual(C.ladder("interp_codes", ["time", "linear", "hold"]), ["linear", "hold"])

    def test_all_good_keeps_the_skills_order(self):
        C.probe(Host(fixture("pr25_6_all_ok")).ctx())
        self.assertEqual(C.ladder("razor_form", ["ticks", "timecode"]), ["ticks", "timecode"])

    def test_unknown_key_or_rung_keeps_default_order(self):
        C.probe(Host(fixture("pr25_6_all_ok")).ctx())
        self.assertEqual(C.ladder("mystery", ["b", "a"]), ["b", "a"])
        self.assertEqual(C.ladder("razor_form", ["zzz", "timecode"]), ["timecode", "zzz"])

    def test_everything_bad_returns_the_default_list(self):
        C.probe(Host(fixture("pr_qe_off")).ctx())
        self.assertEqual(C.ladder("razor_form", ["timecode", "ticks"]), ["timecode", "ticks"])

    def test_qe_off_table(self):
        C.probe(Host(fixture("pr_qe_off")).ctx())
        self.assertFalse(C.get("qe"))
        self.assertIsNone(C.get("razor_form"))
        self.assertEqual(C.get("ripple_remove"), "remove_ripple")

    def test_no_media_leaves_rungs_untested(self):
        C.probe(Host(fixture("pr_no_media")).ctx())
        self.assertEqual(C.ladder("razor_form", ["ticks", "timecode"]), ["ticks", "timecode"])
        self.assertEqual(C.get("ripple_remove"), "rewrite")


class Reports(Base):
    def test_report_downgrades_a_rung_and_persists(self):
        C.probe(Host(fixture("pr25_6_all_ok")).ctx())
        self.assertEqual(C.get("razor_form"), "timecode")
        C.report("razor_form", "timecode", False)
        self.assertEqual(C.get("razor_form"), "ticks")
        self.assertEqual(C.ladder("razor_form", ["timecode", "ticks"]), ["ticks"])
        self.reload()                                      # a new session reads it from the file
        self.assertEqual(C.ladder("razor_form", ["timecode", "ticks"]), ["ticks"])
        d = _read(C.path())
        self.assertEqual(d["entries"]["25.6.0|61"]["reported"], {"razor_form": {"timecode": False}})

    def test_report_can_promote_a_rung(self):
        C.probe(Host(fixture("pr26_timecode_only")).ctx())
        C.report("razor_form", "ticks", True)
        self.assertEqual(C.ladder("razor_form", ["timecode", "ticks"]), ["timecode", "ticks"])
        C.report("clip_start_write", "native", True)
        self.assertTrue(C.get("clip_start_write"))

    def test_report_bool_and_interp(self):
        C.probe(Host(fixture("pr25_6_all_ok")).ctx())
        C.report("speed_set", "native", False)
        self.assertFalse(C.get("speed_set"))
        C.report("interp_codes", "bezier", False)
        self.assertIsNone(C.get("interp_codes")["bezier"])
        self.assertEqual(C.get("interp_codes")["hold"], 4)

    def test_fresh_probe_clears_old_reports(self):
        h = Host(fixture("pr25_6_all_ok"))
        C.probe(h.ctx())
        C.report("razor_form", "timecode", False)
        C.probe(h.ctx(), force=True)
        self.assertEqual(C.get("razor_form"), "timecode")

    def test_report_never_raises(self):
        C.probe(Host(fixture("pr25_6_all_ok")).ctx())
        os.environ["NIMBUS_PREMIERE_CAPS"] = os.path.join(self.tmp.name, "a-file", "x", "caps.json")
        _write(os.path.join(self.tmp.name, "a-file"), "x")
        C.report("razor_form", "ticks", False)             # cannot write: logged, not raised


class Table(Base):
    def test_not_probed_says_unverified(self):
        t = C.render()
        self.assertIn("UNVERIFIED", t)
        self.assertIn("untested:", t)
        self.assertNotIn("works:", t)

    def test_sections_and_marks(self):
        C.probe(Host(fixture("pr26_timecode_only")).ctx())
        t = C.render()
        self.assertIn("Premiere 26.0.2 (build 84)", t)
        for h in ("works:", "fails:"):
            self.assertIn(h, t)
        self.assertRegex(t, r"trackItem.start = Time \?")           # unverified form is marked
        self.assertRegex(t, r"setInterpolationTypeAtKey code 6 \(time\)  set 6, read back 1")
        self.assertIn("? = call form not confirmed", t)
        self.assertLess(len(t.splitlines()), 40)

    def test_untested_section_and_reports_line(self):
        C.probe(Host(fixture("pr_no_media")).ctx())
        C.report("razor_form", "ticks", False)
        t = C.render()
        self.assertIn("untested:", t)
        self.assertIn("no media", t)
        self.assertIn("learned while editing: razor_form/ticks=failed", t)

    def test_catalogue_matches_host_and_fixtures(self):
        src = _text(os.path.join(ROOT, "integrations", "premiere", "panel", "src", "host", "nimbus", "00_caps.jsx"))
        host = re.findall(r'\["([a-z_0-9]+)", "([^"]*)", "(documented|unverified)", "(?:none|any|scratch)"\]', src)
        self.assertEqual([(i, l.replace("\\'", "'"), d) for i, l, d in host], [tuple(p) for p in C.PROBES])
        for name in ("pr25_6_all_ok", "pr26_timecode_only", "pr_qe_off", "pr_no_media"):
            self.assertEqual([r["id"] for r in fixture(name)["response"]["rows"]], [p[0] for p in C.PROBES], name)


class Commands(Base):
    def test_phrases_route(self):
        for text, name in (("check what works on this premiere", "caps_check"), ("what can you do in this premiere", "caps_check"),
                           ("recheck premiere", "caps_recheck"), ("Nimbus, please check what works in my Premiere Pro.", "caps_check")):
            m = match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[0].name, name, text)

    def test_check_probes_once_then_uses_the_cache(self):
        h = Host(fixture("pr25_6_all_ok"))
        out = run_command(*match("check what works on this premiere"), ctx=h.ctx())
        self.assertIn("Premiere 25.6.0", out)
        self.assertEqual(len(h.fake.called("nimbusProbe")), 1)
        run_command(*match("what can you do in this premiere"), ctx=h.ctx())
        self.assertEqual(len(h.fake.called("nimbusProbe")), 1)      # same process: no second host call
        run_command(*match("recheck premiere"), ctx=h.ctx())
        self.assertEqual(len(h.fake.called("nimbusProbe")), 2)
        self.assertTrue(json.loads(h.fake.called("nimbusProbe")[1]["optionsJson"])["force"])

    def test_tool(self):
        self.assertIn("premiere_capabilities", editing.TOOLS)
        h = Host(fixture("pr26_timecode_only"))
        out = run_tool("premiere_capabilities", {}, h.ctx())
        self.assertIn("fails:", out)
        run_tool("premiere_capabilities", {"recheck": "true"}, h.ctx())
        self.assertEqual(len(h.fake.called("nimbusProbe")), 2)

    def test_loads_and_is_not_probed_at_import(self):
        self.assertNotIn("capabilities", editing.LOAD_ERRORS)

    def test_background_probe_runs_after_first_command_only_once(self):
        os.environ["NIMBUS_CAPS_AUTOPROBE"] = "1"
        h = Host(fixture("pr25_6_all_ok"))
        calls = []
        import editing.capabilities as mod
        real_ctx = mod.Context
        mod.Context = lambda *a, **k: h.ctx()
        try:
            started = []
            real_thread = mod.threading.Thread

            class Inline:
                def __init__(self, target, **k):
                    self.t = target

                def start(self):
                    started.append(1)
                    self.t()
            mod.threading.Thread = Inline
            try:
                mod._after_run("command", "fade_out", {}, None, "ok")
                mod._after_run("command", "fade_out", {}, None, "ok")
            finally:
                mod.threading.Thread = real_thread
        finally:
            mod.Context = real_ctx
        self.assertEqual(len(started), 1)
        self.assertEqual(len(h.fake.called("nimbusProbe")), 1)
        self.assertEqual(C.get("razor_form"), "timecode")
        calls.append(1)

    def test_background_probe_skips_its_own_commands(self):
        os.environ["NIMBUS_CAPS_AUTOPROBE"] = "1"
        C._after_run("command", "caps_check", {}, None, "x")
        self.assertFalse(C._PROC["tried"])


class WindowsPaths(Base):
    def test_default_path_follows_the_home_directory(self):
        os.environ.pop("NIMBUS_PREMIERE_CAPS", None)
        saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        try:
            os.environ["HOME"] = os.environ["USERPROFILE"] = self.tmp.name
            self.assertEqual(os.path.normcase(C.path()), os.path.normcase(os.path.join(self.tmp.name, ".nimbus", "premiere-caps.json")))
            C.probe(Host(fixture("pr25_6_all_ok")).ctx())
            self.assertTrue(os.path.isfile(C.path()))
            self.assertTrue(C.get("qe"))
            C.report("razor_form", "timecode", False)       # atomic replace over an existing file
            self.reload()
            self.assertEqual(C.get("razor_form"), "ticks")
            self.assertEqual([n for n in os.listdir(os.path.dirname(C.path())) if n.endswith(".tmp")], [])
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class JsxHost(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_node_host_tests(self):
        p = subprocess.run(["node", os.path.join(ROOT, "tests", "editing_capabilities.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
