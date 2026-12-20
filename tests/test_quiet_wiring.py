"""nimbusd wiring of the quiet policy: Task.risk_gate, act() gating, Premiere approvals, the install route, the setting."""
import os
import re
import sys
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nimbusd  # noqa: E402
from safety import risk  # noqa: E402


def task(text="", cfg=None, dry=False, **kw):
    d = mock.Mock()
    d.cfg = cfg if cfg is not None else {}
    t = nimbusd.Task(d, text, dry, **kw)
    t.hands = mock.Mock()
    return t


class Cards:
    """Records confirm cards; answers them with `answer`."""

    def __init__(self, t, answer=True):
        self.asked = []
        t.confirm = lambda summary: (self.asked.append(summary), answer)[1]


class GateTests(unittest.TestCase):
    def test_quiet_action_never_asks(self):
        t = task("save the file")
        c = Cards(t)
        v = t.risk_gate(risk.Action("click", "Save"))
        self.assertEqual(v.level, "do")
        self.assertEqual(c.asked, [])

    def test_extreme_asks_once_with_reason(self):
        # updated for the deletes-only policy: an order no longer asks by default; "More" mode still asks once
        t = task("buy it")
        c = Cards(t)
        t.risk_gate(risk.Action("order", "headphones", label="Orders headphones"))
        self.assertEqual(c.asked, [])
        t = task("buy it", ask_before="more")
        c = Cards(t)
        t.risk_gate(risk.Action("order", "headphones", label="Orders headphones"))
        self.assertEqual(c.asked, ["Orders headphones"])

    def test_a_delete_asks_once_with_reason(self):
        t = task("clean up")
        c = Cards(t)
        t.risk_gate(risk.Action("delete", "~/old", label="Deletes ~/old"))
        self.assertEqual(c.asked, ["Deletes ~/old"])

    def test_no_raises(self):
        t = task("delete it")
        Cards(t, answer=False)
        with self.assertRaises(PermissionError):
            t.risk_gate(risk.Action("delete", "~/Documents", permanent=True))

    def test_dry_run_does_not_ask(self):
        t = task("delete it", dry=True)
        c = Cards(t)
        v = t.risk_gate(risk.Action("delete", "~/Documents", permanent=True))
        self.assertEqual((v.level, c.asked), ("ask", []))

    def test_undo_recorded(self):
        t = task("text mom hi")
        v = t.risk_gate(risk.Action("message", recipients=["mom"]))
        self.assertEqual(v.level, "do_with_undo")
        self.assertEqual(t.undos, ["undo send"])

    def test_mode_from_config_and_old_flag(self):
        self.assertEqual(task().ask_before, "deletes")
        self.assertEqual(task(cfg={"ask_before": "extreme"}).ask_before, "deletes")   # the old name migrates
        self.assertEqual(task(cfg={"ask_before": "more"}).ask_before, "more")
        self.assertEqual(task(ask_deletes=True).ask_before, "more")
        self.assertEqual(task(ask_deletes=True, ask_before="extreme").ask_before, "deletes")
        t = task(ask_before="more")
        c = Cards(t)
        t.risk_gate(risk.Action("install", "obs", source_trust="A"))
        self.assertEqual(len(c.asked), 1)


class ActTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(nimbusd, "emit")
        p.start()
        self.addCleanup(p.stop)

    def test_delete_click_asks_by_default(self):
        # updated for the deletes-only policy: a click on Delete used to run with no card; deleting is the one thing that asks now
        t = task("delete the draft")
        c = Cards(t)
        t.act({"do": "wait", "seconds": 0}, [])
        with mock.patch.object(nimbusd.Task, "point", return_value=None):
            t.dry = True
            r = t.act({"do": "click", "label": "Delete", "x": 1, "y": 1}, [])
        self.assertEqual(c.asked, [])
        self.assertTrue(r.startswith("would ask you first"), r)

    def test_permanent_delete_asks(self):
        t = task("clear it out")
        c = Cards(t, answer=False)
        with self.assertRaises(PermissionError):
            t.act({"do": "click", "label": "Delete forever", "x": 1, "y": 1}, [])
        self.assertEqual(len(c.asked), 1)

    def test_destructive_flag_asks_even_in_dry_run_message(self):
        t = task("empty it", dry=True)
        r = t.act({"do": "click", "label": "Empty", "destructive": True}, [])
        self.assertTrue(r.startswith("would ask you first"))

    def test_run_rm_asks_but_ls_does_not(self):
        t = task("clean up")
        c = Cards(t, answer=False)
        with self.assertRaises(PermissionError):
            t.act({"do": "run", "cmd": "rm -rf ~/Videos"}, [])
        self.assertEqual(len(c.asked), 1)
        t2 = task("list")
        c2 = Cards(t2)
        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(stdout="x", stderr="", returncode=0)
            t2.act({"do": "run", "cmd": "ls ~"}, [])
        self.assertEqual(c2.asked, [])

    def test_message_to_unnamed_just_sends_by_default(self):
        # deletes-only policy: no question (the 5 s review pause is the safety net); "More" still asks, see the next test
        t = task("text my landlord that rent is late", dry=False)
        c = Cards(t, answer=False)
        t.whatsapp_message = mock.Mock(return_value="sent")
        self.assertEqual(t.act({"do": "whatsapp", "to": "Dave", "text": "rent is late"}, []), "sent")
        self.assertEqual(c.asked, [])

    def test_message_to_unnamed_asks(self):
        t = task("text my landlord that rent is late", dry=False, ask_before="more")
        c = Cards(t, answer=False)
        t.whatsapp_message = mock.Mock(return_value="sent")
        with self.assertRaises(PermissionError):
            t.act({"do": "whatsapp", "to": "Dave", "text": "rent is late"}, [])
        self.assertEqual(len(c.asked), 1)
        t.whatsapp_message.assert_not_called()

    def test_message_to_named_just_sends(self):
        t = task("whatsapp Dave rent is late")
        c = Cards(t)
        t.whatsapp_message = mock.Mock(return_value="sent")
        self.assertEqual(t.act({"do": "whatsapp", "to": "Dave", "text": "rent is late"}, []), "sent")
        self.assertEqual(c.asked, [])

    def test_more_mode_still_asks_for_a_delete_click(self):
        t = task("remove it", ask_before="more")
        c = Cards(t, answer=False)
        with self.assertRaises(PermissionError):
            t.act({"do": "click", "label": "Delete", "x": 1, "y": 1}, [])
        self.assertEqual(len(c.asked), 1)


class InstallWiring(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(nimbusd, "emit")
        self.emit = p.start()
        self.addCleanup(p.stop)

    def api(self, looks=True):
        a = mock.Mock()
        a.looks_like_install.return_value = looks
        a.run_install.return_value = "Installed OBS Studio via pacman."
        a.run_uninstall.return_value = "Removed OBS Studio."
        a.undo_last.return_value = "Undid the last install."
        return a

    def test_fast_path_routes_install(self):
        with mock.patch.object(nimbusd, "installer_api", return_value=self.api()):
            say, actions = nimbusd.fast_path("install obs", mock.Mock(up=False))
        self.assertEqual(actions, [{"do": "install", "what": "install obs"}])

    def test_fast_path_ignores_non_install(self):
        with mock.patch.object(nimbusd, "installer_api", return_value=self.api(looks=False)):
            r = nimbusd.fast_path("what time is it", mock.Mock(up=False))
        self.assertTrue(not r or r[1][0].get("do") != "install")

    def test_fast_path_without_installer_falls_through(self):
        with mock.patch.object(nimbusd, "installer_api", return_value=None):
            r = nimbusd.fast_path("what time is it", mock.Mock(up=False))
        self.assertTrue(not r or r[1][0].get("do") != "install")

    def test_uninstall_and_undo_words(self):
        with mock.patch.object(nimbusd, "installer_api", return_value=self.api(looks=False)):
            self.assertEqual(nimbusd.fast_path("uninstall obs", mock.Mock(up=False))[1],
                             [{"do": "install", "what": "uninstall obs", "mode": "remove"}])
            self.assertEqual(nimbusd.fast_path("undo that install", mock.Mock(up=False))[1],
                             [{"do": "install", "what": "", "mode": "undo"}])

    def test_install_in_a_longer_sentence_routes(self):
        with mock.patch.object(nimbusd, "installer_api", return_value=self.api()):
            r = nimbusd.fast_path("I need something to record my screen", mock.Mock(up=False))
        self.assertEqual(r[1][0]["do"], "install")

    def test_act_install_calls_api_without_a_card(self):
        t = task("install obs")
        c = Cards(t)
        api = self.api()
        with mock.patch.object(nimbusd, "installer_api", return_value=api):
            out = t.act({"do": "install", "what": "install obs"}, [])
            t.act({"do": "install", "what": "obs", "mode": "remove"}, [])
            t.act({"do": "install", "what": "", "mode": "undo"}, [])
        self.assertEqual(out, "Installed OBS Studio via pacman.")
        self.assertEqual(c.asked, [])
        api.run_install.assert_called_once()
        self.assertIs(api.run_install.call_args.args[1], t)  # the task, so the installer can call task.risk_gate
        api.run_uninstall.assert_called_once()
        api.undo_last.assert_called_once()

    def test_act_install_dry_run_does_nothing(self):
        t = task("install obs", dry=True)
        api = self.api()
        with mock.patch.object(nimbusd, "installer_api", return_value=api):
            self.assertTrue(t.act({"do": "install", "what": "obs"}, []).startswith("would install"))
        api.run_install.assert_not_called()

    def test_act_install_failure_is_said_not_raised(self):
        t = task("install obs")
        api = self.api()
        api.run_install.side_effect = RuntimeError("boom")
        with mock.patch.object(nimbusd, "installer_api", return_value=api):
            self.assertIn("boom", t.act({"do": "install", "what": "obs"}, []))

    def test_installer_gate_tier_c_one_card(self):
        t = task("get sketchy", ask_before="more")   # deletes-only policy: a tier C install asks only in "More" now
        c = Cards(t)
        t.risk_gate(risk.Action("install", "sketchy", source_trust="C", args={"why": "Unsigned download from a site I do not know"}))
        self.assertEqual(c.asked, ["Unsigned download from a site I do not know"])
        t.risk_gate(risk.Action("install", "obs", source_trust="A", root=True))
        self.assertEqual(len(c.asked), 2)   # "More" asks for every install
        t = task("get sketchy")
        c = Cards(t)
        t.risk_gate(risk.Action("install", "sketchy", source_trust="C", args={"why": "Unsigned download"}))
        self.assertEqual(c.asked, [])

    def test_own_extension_vs_someone_elses(self):
        w = nimbusd.wants_own_extension
        self.assertTrue(w("install your browser extension"))
        self.assertTrue(w("install the browser extension"))
        self.assertTrue(w("set up the browser"))
        self.assertFalse(w("install the dark reader extension"))
        self.assertFalse(w("get me the ublock origin extension"))
        self.assertFalse(w("add the prettier extension to vs code"))


class PremiereApproval(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(nimbusd, "emit")
        p.start()
        self.addCleanup(p.stop)

    def run_act(self, t, q):
        calls = []

        def run_command(cmd, slots, ctx):
            calls.append(ctx.approved)
            if not ctx.approved:
                raise nimbusd.editing.NeedsApproval(*q)
            return "Done"
        cmd = mock.Mock()
        cmd.name = "x"
        with mock.patch.object(nimbusd.editing, "COMMANDS", [cmd]), mock.patch.object(nimbusd.editing, "run_command", run_command):
            return t.act({"do": "premiere_cmd", "name": "x", "slots": {}}, []), calls

    def test_reversible_edit_runs_without_card(self):
        t = task("cut the silences")
        c = Cards(t)
        r, calls = self.run_act(t, ("Cut 12 silences", ["a", "b"]))
        self.assertEqual(r, "Done")
        self.assertEqual(calls, [False, True])
        self.assertEqual(c.asked, [])

    def test_more_mode_asks_and_no_stops(self):
        t = task("cut the silences", ask_before="more")
        c = Cards(t, answer=False)
        r, calls = self.run_act(t, ("Cut 12 silences", ["a"]))
        self.assertIn("you said no", r)
        self.assertEqual(calls, [False])
        self.assertEqual(len(c.asked), 1)


class DaemonSetting(unittest.TestCase):
    def test_start_persists_selector_choice(self):
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.cfg = {}
        with mock.patch.object(nimbusd, "save_config_value") as save:
            picked = d.keep_ask_before({"text": "hi", "mode": "drive", "ask_before": "more", "model": "m"})
        save.assert_called_once_with("ask_before", "more")
        self.assertEqual(picked, "more")
        self.assertEqual(d.cfg["ask_before"], "more")
        self.assertRegex(open(os.path.join(ROOT, "nimbusd.py"), encoding="utf-8").read(),
                         r"Task\(self, str\(o\.get\(\"text\", \"\"\)\), bool\(o\.get\(\"read_only\"\)\), [^\n]*, picked\)")


class UiIsQuiet(unittest.TestCase):
    """No Drive consent card, no priming: the bars never gate a task on a consent flag."""

    def read(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            return f.read()

    def test_no_consent_plumbing(self):
        for rel in ("shell/shell.qml", "windows/bar.qml", "shell/PermissionPrompt.qml", "shell/SetupCard.qml",
                    "shell/CommandBar.qml", "shell/AssistantPanel.qml"):
            src = self.read(rel)
            for word in ("askConsent", "driveConsent", "pendingText"):
                self.assertNotIn(word, src, f"{rel} still has {word}")

    def test_send_does_not_wait_for_consent(self):
        src = self.read("shell/shell.qml")
        send = src[src.index("function send(t)"):]
        send = send[:send.index("function stepFor")]
        self.assertNotRegex(send, r"Consent")
        self.assertIn("ask_before: root.askBefore", send)

    def test_selector_in_settings(self):
        src = self.read("shell/AssistantPanel.qml")
        self.assertIn('"Ask before"', src)
        self.assertIn("Deletes only", src)
        self.assertRegex(src, r'\["more", "More"\]')
        for rel in ("shell/shell.qml", "windows/bar.qml"):
            self.assertIn("askBefore", self.read(rel))

    def test_no_legacy_gate_left_in_daemon(self):
        src = self.read("nimbusd.py")
        self.assertNotIn("DESTRUCTIVE", src)
        self.assertNotIn("self.ask_deletes", src)


if __name__ == "__main__":
    unittest.main()
