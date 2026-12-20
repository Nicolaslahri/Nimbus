"""ae/setup.py: the setup checklist, connect, and the live smoke checks run against a fake host."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import importlib.util
import os
import unittest
from unittest.mock import patch

import aftereffects
from ae import core, setup  # noqa: F401
from ae.core import Context, SkillError, match, run_command, run_tool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = {"version": 26.0, "build": "26.0 31", "scriptingFileNetwork": True, "scriptingFileNetworkKnown": True,
         "scriptingFileNetworkSection": "Main Pref Section", "expressionEngine": "javascript-1.0",
         "aerender": "C:/Program Files/Adobe/Adobe After Effects 2026/Support Files/aerender.exe", "language": "en_US",
         "caps": {"trackMatte": True}, "templates": {"count": 5, "missing": [], "wanted": []}}
UP = {"ae": True, "ae_panel": True, "ae_connected": True, "ae_running": True}


class Fake:
    def __init__(self, probe=PROBE, error=None):
        self.probe, self.error, self.calls = probe, error, []

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append(fn)
        if self.error:
            raise self.error
        return self.probe


def lines(state, probe=PROBE, error=None, app="C:/AE/AfterFX.exe", remote=False):
    ctx = Context(call=Fake(probe, error))
    with patch.object(aftereffects, "state", return_value=state), patch.object(aftereffects, "app_path", return_value=app), \
         patch.object(aftereffects, "aerender_path", return_value=""), patch.object(aftereffects, "is_remote", return_value=remote):
        return setup.checklist(ctx)


class Checklist(unittest.TestCase):
    def test_all_good(self):
        out = lines(UP)
        self.assertTrue(all(l.startswith("OK: ") for l in out), out)
        text = "\n".join(out)
        for needle in ("installed", "panel is installed", "open and answering", "scripts may write files", "version 26.0",
                       "javascript-1.0", "aerender found", "Nimbus output templates are installed"):
            self.assertIn(needle, text)

    def test_not_installed(self):
        out = lines({"ae": False}, app="")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("TODO: ") and "not installed" in out[0])

    def test_panel_missing_says_what_to_do(self):
        out = lines({"ae": True, "ae_panel": False, "ae_connected": False, "ae_running": False})
        self.assertTrue(any("connect to after effects" in l and l.startswith("TODO") for l in out), out)

    def test_panel_not_answering(self):
        running = lines({"ae": True, "ae_panel": True, "ae_connected": False, "ae_running": True})
        self.assertTrue(any("restart After Effects once" in l for l in running))
        closed = lines({"ae": True, "ae_panel": True, "ae_connected": False, "ae_running": False})
        self.assertTrue(any("not running" in l for l in closed))

    def test_scripting_write_off_names_the_menu(self):
        out = lines(UP, dict(PROBE, scriptingFileNetwork=False))
        bad = [l for l in out if l.startswith("TODO") and "write files" in l]
        self.assertEqual(len(bad), 1)
        self.assertIn("Edit > Settings > Scripting & Expressions > Allow Scripts to Write Files and Access Network", bad[0])
        self.assertIn("Edit > Preferences", bad[0])

    def test_scripting_write_unreadable(self):
        out = lines(UP, dict(PROBE, scriptingFileNetworkKnown=False, scriptingFileNetwork=False))
        self.assertTrue(any(l.startswith("?: ") and "could not read the scripting-write preference" in l for l in out), out)

    def test_missing_templates_and_aerender(self):
        out = lines(UP, dict(PROBE, aerender="", templates={"count": 2, "missing": ["Nimbus H264", "Nimbus PNG Sequence"]}))
        self.assertTrue(any(l.startswith("TODO") and "aerender not found" in l for l in out), out)
        self.assertTrue(any(l.startswith("TODO") and "Nimbus H264, Nimbus PNG Sequence" in l for l in out), out)

    def test_probe_failure_is_a_line_not_a_crash(self):
        out = lines(UP, error=SkillError("After Effects did not answer: a dialog may be open"))
        self.assertTrue(any("could not read the setup details" in l for l in out), out)

    def test_remote(self):
        up = lines({"ae": True, "ae_panel": True, "ae_connected": True, "ae_running": True, "ae_host": "10.0.0.5"}, remote=True)
        self.assertTrue(any("on " in l and "installed" in l for l in up))
        down = lines({"ae": True, "ae_panel": False, "ae_connected": False, "ae_running": False, "ae_note": "panel at 10.0.0.5:9812 did not answer"}, remote=True)
        self.assertTrue(down[-1].startswith("TODO") or any("did not answer" in l for l in down), down)


class Commands(unittest.TestCase):
    def test_phrases(self):
        for phrase, name in (("connect to after effects", "ae_connect"), ("check after effects setup", "ae_setup_check"),
                             ("after effects status", "ae_setup_check"), ("Nimbus, please check after effects setup.", "ae_setup_check")):
            m = match(phrase)
            self.assertIsNotNone(m, phrase)
            self.assertEqual(m[0].name, name, phrase)

    def test_check_command_returns_the_checklist(self):
        ctx = Context(call=Fake())
        with patch.object(aftereffects, "state", return_value=UP), patch.object(aftereffects, "app_path", return_value="x"), \
             patch.object(aftereffects, "is_remote", return_value=False):
            out = run_command(match("after effects status")[0], {}, ctx)
        self.assertIn("OK: After Effects is installed", out)
        self.assertEqual(out.count("\n"), 7)

    def test_connect_installed(self):
        ctx = Context(call=Fake())
        with patch.object(aftereffects, "install", return_value="installed"):
            out = run_command(match("connect to after effects")[0], {}, ctx)
        self.assertIn("Restart After Effects", out)

    def test_connect_current_and_answering(self):
        with patch.object(aftereffects, "install", return_value="current"), patch.object(aftereffects, "ping", return_value=True):
            self.assertIn("Connected", setup.connect(Context(call=Fake())))

    def test_connect_current_not_answering_shows_checklist(self):
        st = {"ae": True, "ae_panel": True, "ae_connected": False, "ae_running": False}
        with patch.object(aftereffects, "install", return_value="current"), patch.object(aftereffects, "ping", return_value=False), \
             patch.object(aftereffects, "state", return_value=st), patch.object(aftereffects, "app_path", return_value="x"), \
             patch.object(aftereffects, "is_remote", return_value=False):
            out = setup.connect(Context(call=Fake()))
        self.assertIn("not running", out)

    def test_connect_failure_text_passes_through(self):
        with patch.object(aftereffects, "install", return_value="could not update the panel while After Effects is open"):
            self.assertEqual(setup.connect(Context(call=Fake())), "could not update the panel while After Effects is open")

    def test_tool(self):
        self.assertIn("ae_setup", core.TOOLS)
        ctx = Context(call=Fake())
        with patch.object(aftereffects, "install", return_value="installed"):
            self.assertIn("Restart", run_tool("ae_setup", {"action": "connect"}, ctx))
        with patch.object(aftereffects, "state", return_value={"ae": False}), patch.object(aftereffects, "is_remote", return_value=False):
            self.assertIn("not installed", run_tool("ae_setup", {}, ctx))


class SmokeFile(unittest.TestCase):
    """tools/smoke_checks/ae_setup.py against a fake host that answers like the documented core."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("ae_setup_smoke", os.path.join(ROOT, "tools", "smoke_checks", "ae_setup.py"))
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    @staticmethod
    def host(fn, args=None, timeout=30):
        if fn == "aePing":
            return {"ae": True, "version": 26, "project": "Promo.aep"}
        if fn == "aeSetupProbe":
            return PROBE
        if fn == "aeProjectCopy":
            return {"path": "D:/Work/Nimbus Backups/Promo_20261220-101500.aep", "bytes": 1000}
        if fn == "aeBatch":
            steps = args["stepsJson"]
            res, stop = [], args.get("stopOnError", True)
            for s in steps:
                ok = s["fn"] == "aePing"
                res.append({"ok": ok, "data": {}} if ok else {"ok": False, "error": "Unsupported"})
                if not ok and stop:
                    break
            return {"results": res, "done": len(res), "total": len(steps)}
        raise RuntimeError(f"{fn} failed: Unsupported After Effects command: {fn}")

    def test_shape(self):
        self.assertEqual(self.mod.APP, "ae")
        for name, fn, opts in self.mod.CHECKS:
            self.assertTrue(callable(fn) and isinstance(name, str) and set(opts) == {"mutates", "needs"}, name)

    def test_every_check_passes_on_a_good_host(self):
        for name, fn, opts in self.mod.CHECKS:
            out = fn(self.host)
            self.assertTrue(isinstance(out, str) and out, name)

    def test_failures_fail(self):
        bad = lambda fn, args=None, timeout=30: dict(PROBE, scriptingFileNetwork=False) if fn == "aeSetupProbe" else self.host(fn, args)
        with self.assertRaisesRegex(AssertionError, "Allow Scripts to Write Files"):
            self.mod.check_scripting_write(bad)
        unknown = lambda fn, args=None, timeout=30: dict(PROBE, scriptingFileNetworkKnown=False) if fn == "aeSetupProbe" else self.host(fn, args)
        self.assertEqual(self.mod.check_scripting_write(unknown)[0], "skip")
        with self.assertRaises(AssertionError):
            self.mod.check_unknown_command(lambda fn, args=None, timeout=30: {})
        with self.assertRaises(AssertionError):
            self.mod.check_ping(lambda fn, args=None, timeout=30: {"ae": False})


if __name__ == "__main__":
    unittest.main()
