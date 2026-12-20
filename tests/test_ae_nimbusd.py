"""nimbusd wiring for After Effects: routing, action handlers, import failure, setup state. Everything mocked."""
import os
import subprocess
import sys
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AE_WIN = {"app": "AfterFX.exe", "title": "Adobe After Effects 2026 - Project.aep"}
PR_WIN = {"app": "Adobe Premiere Pro.exe", "title": "Adobe Premiere Pro 2026 - Edit"}
CHROME = {"app": "chrome", "title": "After Effects tutorial - YouTube"}


class FakeSkillError(Exception):
    pass


class FakeNeeds(Exception):
    def __init__(self, summary="delete the footage?", details=None):
        super().__init__(summary)
        self.summary, self.details = summary, details or ["a.mov"]


class FakeAEError(Exception):
    pass


def fake_modules(run_command=None, run_tool=None, match_calls=None):
    cmd = types.SimpleNamespace(name="ae_easy_ease")
    pick = types.SimpleNamespace(name="ae_pickup_premiere")
    cmds = {"easy ease": (cmd, {"x": "1"}), "send this clip to after effects": (pick, {}),
            "send to premiere": (types.SimpleNamespace(name="ae_send_to_premiere"), {})}

    def match(text):
        if match_calls is not None:
            match_calls.append(text)
        return cmds.get(text.lower())
    ae = types.SimpleNamespace(
        match=match, COMMANDS=[cmd, pick], SkillError=FakeSkillError, NeedsApproval=FakeNeeds,
        Context=Mock(side_effect=lambda **kw: types.SimpleNamespace(**kw)),
        run_command=run_command or Mock(return_value="Eased 2 keys."), run_tool=run_tool or Mock(return_value={"say": "done", "n": 1}),
        find_tools=Mock(return_value=[{"name": "ae_ease", "args": {"a": 1}, "does": "ease keys"}]), GUIDE="ae guide")
    is_ae = lambda s: "after effects" in s.lower() or "afterfx" in s.lower()  # noqa: E731
    af = types.SimpleNamespace(is_ae=is_ae,
                               window_is_ae=lambda w: bool(w) and is_ae(str(w.get("app") or w.get("class") or "") + " " + str(w.get("title", ""))),
                               AEError=FakeAEError, call=Mock(return_value={"ok": 1}),
                               state=Mock(return_value={"ae": True, "ae_panel": True, "ae_connected": False, "ae_running": True}),
                               app_path=Mock(return_value="C:/AfterFX.exe"), install=Mock(return_value="installed"),
                               ae_running=Mock(return_value=False), ping=Mock(return_value=False))
    return ae, af


def route(text, front, ae=None, af=None):
    a, f = (ae, af) if ae else fake_modules()
    with patch.object(nimbusd, "ae", a), patch.object(nimbusd, "aftereffects", f), \
            patch.object(nimbusd, "media_window", return_value=front), patch.object(nimbusd.editing, "match", return_value=None), \
            patch.object(nimbusd.premiere, "match_quick", return_value=None):
        return nimbusd.fast_path(text, Mock(up=False))


class Routing(unittest.TestCase):
    def test_ae_front_routes_ae_cmd(self):
        r = route("easy ease", AE_WIN)
        self.assertEqual(r[1][0]["do"], "ae_cmd")
        self.assertEqual(r[1][0]["name"], "ae_easy_ease")
        self.assertEqual(r[1][0]["slots"], {"x": "1"})

    def test_premiere_front_same_phrase_not_ae(self):
        r = route("easy ease", PR_WIN)
        self.assertFalse(r and r[1][0]["do"] == "ae_cmd")

    def test_browser_tab_about_ae_is_not_ae(self):
        r = route("easy ease", CHROME)
        self.assertFalse(r and r[1][0]["do"] == "ae_cmd")
        self.assertFalse(nimbusd.ae_front(None))

    def test_cross_app_phrases(self):
        r = route("send this clip to after effects", PR_WIN)
        self.assertEqual((r[1][0]["do"], r[1][0]["name"]), ("ae_cmd", "ae_pickup_premiere"))
        r = route("send to premiere", AE_WIN)
        self.assertEqual((r[1][0]["do"], r[1][0]["name"]), ("ae_cmd", "ae_send_to_premiere"))
        r = route("send to premiere", PR_WIN)  # Premiere phrases untouched
        self.assertFalse(r and r[1][0]["do"] == "ae_cmd")

    def test_ae_phrase_routes_only_when_ae_in_front(self):
        # the phrase match is a pure regex (run first so the window lookup, a subprocess, only happens for an AE phrase)
        ae, af = fake_modules(match_calls=[])
        for w in (PR_WIN, CHROME, {"app": "kitty", "title": "zsh"}, None):
            r = route("easy ease", w or {}, ae, af)
            self.assertFalse(r and r[1][0]["do"] == "ae_cmd")
        r = route("easy ease", AE_WIN, ae, af)
        self.assertEqual(r[1][0]["do"], "ae_cmd")

    def test_ae_front_uses_real_window_check(self):
        """On Windows the owning exe decides: a Premiere window titled 'After Effects promo' is not AE."""
        _, af = fake_modules()
        af.window_is_ae = Mock(return_value=False)
        with patch.object(nimbusd, "aftereffects", af):
            self.assertFalse(nimbusd.ae_front({"app": "Adobe Premiere Pro.exe", "title": "After Effects promo", "address": "1234"}))
        af.window_is_ae.assert_called_once()

    def test_ae_off_keeps_routing(self):
        with patch.object(nimbusd, "ae", None), patch.object(nimbusd, "aftereffects", None), \
                patch.object(nimbusd, "media_window", return_value=AE_WIN):
            self.assertFalse(nimbusd.ae_front(AE_WIN))
            nimbusd.fast_path("easy ease", Mock(up=False))


class Handlers(unittest.TestCase):
    def setUp(self):
        self.ae, self.af = fake_modules()
        for p in (patch.object(nimbusd, "ae", self.ae), patch.object(nimbusd, "aftereffects", self.af),
                  patch.object(nimbusd, "emit")):
            p.start()
            self.addCleanup(p.stop)
        self.task = nimbusd.Task(Mock(), "do it", False)

    def act(self, a):
        return self.task.act(a, [])

    def test_cmd_success(self):
        r = self.act({"do": "ae_cmd", "name": "ae_easy_ease", "slots": {"x": "1"}})
        self.assertEqual(r, "Eased 2 keys.")
        self.assertEqual(self.task.said, "Eased 2 keys.")
        self.assertEqual(self.ae.run_command.call_args[0][1], {"x": "1"})
        kw = self.ae.Context.call_args.kwargs
        self.assertEqual((kw["approved"], kw["text"]), (False, "do it"))

    def test_skill_and_find(self):
        r = self.act({"do": "ae_skill", "name": "ae_ease", "args": {"a": 1}})
        self.assertTrue(r.startswith("ok: ") and "done" in r)
        self.assertEqual(self.task.said, "done")
        self.assertIn("skill ae_ease", self.act({"do": "ae_find", "query": "ease"}))
        self.ae.find_tools.return_value = []
        self.assertIn("no After Effects skill", self.act({"do": "ae_find", "query": "zzz"}))

    def test_errors_become_failed_text(self):
        self.ae.run_command.side_effect = FakeSkillError("open a composition")
        r = self.act({"do": "ae_cmd", "name": "ae_easy_ease"})
        self.assertEqual(r, "AE: Couldn't do that in After Effects: open a composition")
        self.ae.run_tool.side_effect = FakeAEError("panel not answering")
        self.assertTrue(self.act({"do": "ae_skill", "name": "x"}).startswith("AE: Couldn't"))
        self.assertIn("no instant command", self.act({"do": "ae_cmd", "name": "nope"}))

    def test_approval_yes_and_no(self):
        self.ae.run_command.side_effect = [FakeNeeds(), "removed"]
        with patch.object(self.task, "confirm", return_value=True) as ask:
            self.assertEqual(self.act({"do": "ae_cmd", "name": "ae_easy_ease"}), "removed")
        self.assertIn("a.mov", ask.call_args[0][0])
        self.assertTrue(self.ae.Context.call_args.kwargs["approved"])
        self.ae.run_command.side_effect = [FakeNeeds(), "removed"]
        with patch.object(self.task, "confirm", return_value=False):
            r = self.act({"do": "ae_cmd", "name": "ae_easy_ease"})
        self.assertIn("you said no", r)

    def test_stopped_flag_reaches_context(self):
        self.act({"do": "ae_cmd", "name": "ae_easy_ease"})
        stopped = self.ae.Context.call_args.kwargs["stopped"]
        self.assertFalse(stopped())
        self.task.stopped = True
        self.assertTrue(stopped())

    def test_raw_ae_call(self):
        r = self.act({"do": "ae", "fn": "aeSnapshot", "args": {"x": 1}})
        self.assertEqual(r, 'ok: {"ok": 1}')
        self.assertEqual(self.af.call.call_args[0], ("aeSnapshot", {"x": 1}))
        self.assertEqual(self.af.call.call_args.kwargs["timeout"], 60)
        self.act({"do": "ae", "fn": "aeRenderQueue", "args": []})
        self.assertEqual(self.af.call.call_args.kwargs["timeout"], 900)
        self.af.call.side_effect = FakeAEError("down")
        self.assertEqual(self.act({"do": "ae", "fn": "aeX"}), "FAILED: down")

    def test_no_blanket_destructive_ask_on_layer_edits(self):
        self.task.ask_deletes = True
        with patch.object(self.task, "confirm", return_value=False) as ask:
            self.act({"do": "ae", "fn": "aeDeleteLayers", "args": {}})
            self.act({"do": "ae_cmd", "name": "ae_easy_ease", "slots": {}})
        ask.assert_not_called()

    def test_labels_and_icons(self):
        self.assertEqual(self.task.label({"do": "ae_cmd", "name": "ae_easy_ease"}), "After Effects: ae easy ease")
        self.assertEqual(self.task.label({"do": "ae", "fn": "aeSnapshot"}), "After Effects: ae snapshot")
        self.assertIn("Look up", self.task.label({"do": "ae_find", "query": "x"}))
        for k in ("ae", "ae_find", "ae_cmd", "ae_skill"):
            self.assertIn(k, nimbusd.ICONS)

    def test_ae_off_handlers_do_not_crash(self):
        with patch.object(nimbusd, "ae", None), patch.object(nimbusd, "aftereffects", None):
            self.assertTrue(self.act({"do": "ae_cmd", "name": "x"}).startswith("AE:"))
            self.assertTrue(self.act({"do": "ae", "fn": "x"}).startswith("FAILED"))
            self.assertTrue(self.act({"do": "ae_find", "query": "x"}).startswith("FAILED"))


class Setup(unittest.TestCase):
    def test_state_keys_added_and_existing_kept(self):
        _, af = fake_modules()
        with patch.object(nimbusd, "aftereffects", af), patch.object(nimbusd, "find_cli", return_value=None), \
                patch.object(nimbusd, "model_list", return_value=[]), patch.object(nimbusd.premiere, "state", return_value={"premiere": False}):
            s = nimbusd.setup_state({}, True)
        for k in ("ai", "claude", "claude_signed_in", "browser", "premiere"):
            self.assertIn(k, s)
        self.assertEqual((s["ae"], s["ae_panel"], s["ae_connected"], s["ae_running"]), (True, True, False, True))

    def test_ae_setup_installs_and_pings(self):
        _, af = fake_modules()
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.cfg, d.bridge = {}, Mock(up=False)
        with patch.object(nimbusd, "aftereffects", af), patch.object(nimbusd, "emit") as emit, \
                patch.object(nimbusd, "log_line") as log, patch.object(nimbusd, "setup_state", return_value={}), \
                patch.object(nimbusd.time, "sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                d.ae_setup()
        af.install.assert_called_once()
        self.assertIn("ae_install", log.call_args[0][0])
        af.ping.assert_called_once()
        emit.assert_any_call("setup", {})

    def test_ae_setup_skips_when_not_installed(self):
        _, af = fake_modules()
        af.app_path.return_value = ""
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        with patch.object(nimbusd, "aftereffects", af):
            d.ae_setup()
        af.install.assert_not_called()


class ImportFailure(unittest.TestCase):
    def test_daemon_survives_broken_ae(self):
        code = ("import sys; sys.path.insert(0, %r)\n" % ROOT +
                "sys.modules['ae']=None; sys.modules['aftereffects']=None\n"
                "import nimbusd\n"
                "assert nimbusd.ae is None and nimbusd.aftereffects is None\n"
                "assert not nimbusd.ae_front({'app':'AfterFX.exe','title':'After Effects'})\n"
                "assert 'ae_panel' not in nimbusd.setup_state({}, False)\n"
                "from unittest.mock import Mock, patch\n"
                "with patch.object(nimbusd,'media_window',return_value={'app':'AfterFX.exe','title':'x'}):\n"
                "    nimbusd.fast_path('easy ease', Mock(up=False))\n"
                "print('alive')")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        self.assertIn("alive", r.stdout, r.stderr[-800:])
        self.assertIn("After Effects features off", r.stderr)


class NoteOnce(unittest.TestCase):
    def test_model_note_source_present(self):
        with open(os.path.join(ROOT, "nimbusd.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('note["after_effects"]', src)
        self.assertIn("self.ae_seen = True", src)


if __name__ == "__main__":
    unittest.main()
