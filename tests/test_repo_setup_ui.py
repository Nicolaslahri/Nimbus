"""UI for repo setup: QML lints clean, every scene renders offscreen, and the buttons say the right thing to the daemon.

Runs with PySide6 (software backend, no display). The cards are real files from shell/; the host is a mock root
(tests/repo_setup_ui/Ui.qml) that records every message sent to the daemon."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "repo_setup_ui"))

try:
    import PySide6  # noqa: F401
    import render
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False

QMLLINT = shutil.which("qmllint6") or ("/usr/lib/qt6/bin/qmllint" if Path("/usr/lib/qt6/bin/qmllint").exists() else None)
FILES = ["RepoStack", "RepoCard", "RepoHead", "RepoMono", "RepoPlanCard", "RepoPickCard", "SecretPrompt", "ElevatePrompt",
         "AppsPanel", "RepoJobCard", "ResultCard", "CommandBar"]
SCENES = ["pick", "plan", "plan-risky", "delta", "secret", "secret-required", "elevate", "apps", "apps-empty", "apps-confirm",
          "job-running", "job-retry", "job-done", "job-failed"]


class TestLint(unittest.TestCase):
    @unittest.skipUnless(QMLLINT, "Qt 6 qmllint not installed")
    def test_qml_lints_clean(self):
        r = subprocess.run([QMLLINT, "-I", str(ROOT / "shell")] + [str(ROOT / "shell" / f"{n}.qml") for n in FILES],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((r.stdout + r.stderr).strip(), "")

    def test_secret_field_is_hidden_and_private(self):
        src = (ROOT / "shell" / "SecretPrompt.qml").read_text(encoding="utf-8")
        for needle in ("echoMode: TextInput.Password", "ImhSensitiveData", "ImhNoPredictiveText", "Accessible.passwordEdit"):
            self.assertIn(needle, src)
        self.assertNotIn("console.", src)

    def test_hosts_load_the_cards(self):
        for host in ("shell/shell.qml", "windows/bar.qml"):
            t = (ROOT / host).read_text(encoding="utf-8")
            self.assertIn("RepoStack {", t, host)
            self.assertIn("repoStack.handle(o.ev, d)", t, host)
        # windows/bar.py copies every shell/*.qml (except the Linux host) next to bar.qml, so the cards need no list there
        bar = (ROOT / "windows" / "bar.py").read_text(encoding="utf-8")
        self.assertIn('(ROOT / "shell").glob(pat)', bar)  # shared_components(): every shell/*.qml and *.js
        for n in ("RepoStack.qml", "RepoJobCard.qml", "SecretPrompt.qml", "AppsPanel.qml", "RepoPlanCard.qml"):
            self.assertTrue((ROOT / "shell" / n).is_file(), n)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class TestScenes(unittest.TestCase):
    def open(self, name):
        s = render.Scene(name)
        self.addCleanup(s.close)
        return s

    def test_every_scene_renders(self):
        out = Path(os.environ.get("NIMBUS_UI_SHOTS") or tempfile.mkdtemp(prefix="repo-ui-"))
        out.mkdir(parents=True, exist_ok=True)
        for name in SCENES:
            s = render.Scene(name)
            png = out / f"{name}.png"
            s.shot(png)
            s.close()
            self.assertGreater(png.stat().st_size, 4000, name)

    def last(self, s, cmd):
        got = [m for m in s.sent if m.get("cmd") == cmd]
        self.assertTrue(got, f"nothing sent for {cmd}: {s.sent}")
        return got[-1]

    # ---- plan card
    def test_plan_install_says_yes_and_closes(self):
        s = self.open("plan")
        self.assertEqual(s.call("pending")[1], "q2")
        s.click("Install  ↵")
        m = self.last(s, "repo_plan")
        self.assertEqual((m["id"], m["decision"]), ("q2", "yes"))
        self.assertEqual(s.call("pending"), [None, None, None, None])

    def test_plan_cancel_says_no(self):
        s = self.open("plan")
        s.click("Cancel  ·  Esc")
        m = self.last(s, "repo_plan")
        self.assertEqual((m["id"], m["decision"]), ("q2", "no"))

    def test_plan_escape_key_says_no(self):
        from PySide6.QtCore import Qt
        s = self.open("plan")
        s.key(Qt.Key_Escape)
        self.assertEqual(self.last(s, "repo_plan")["decision"], "no")

    def test_plan_return_key_says_yes(self):
        from PySide6.QtCore import Qt
        s = self.open("plan")
        s.key(Qt.Key_Return)
        self.assertEqual(self.last(s, "repo_plan")["decision"], "yes")

    def test_risky_plan_shows_alt_route_and_sends_tier_override(self):
        s = self.open("plan-risky")
        self.assertIn("Use container instead", s.buttons)
        s.click("Use container instead")
        m = self.last(s, "repo_plan")
        self.assertEqual(m["decision"], "edit")
        self.assertEqual(m["opts"]["tier_override"], 2)

    def test_delta_card_asks_once(self):
        s = self.open("delta")
        s.click("Run it  ↵")
        m = self.last(s, "repo_plan")
        self.assertEqual((m["id"], m["decision"]), ("q3", "yes"))

    # ---- pick
    def test_pick_none_sends_null_choice(self):
        s = self.open("pick")
        s.click("None of these  ·  Esc")
        m = self.last(s, "repo_pick")
        self.assertEqual(m["id"], "q1")
        self.assertIsNone(m["choice"])

    def test_pick_click_sends_index(self):
        s = self.open("pick")
        s.click_at(300, 125)  # first row
        self.assertEqual(self.last(s, "repo_pick")["choice"], 0)

    # ---- secret
    def test_secret_saved_goes_only_to_the_secret_command(self):
        s = self.open("secret")
        s.type("sk-test-123")
        s.click("Save  ↵")
        m = self.last(s, "secret")
        self.assertEqual((m["id"], m["value"]), ("q4", "sk-test-123"))
        self.assertEqual([x for x in s.sent if "sk-test-123" in str(x)], [m])
        self.assertEqual(s.call("pending")[2], None)

    def test_secret_skip_sends_null(self):
        s = self.open("secret")
        s.type("typed-then-skipped")
        s.click("Skip")
        m = self.last(s, "secret")
        self.assertIsNone(m["value"])
        self.assertNotIn("typed-then-skipped", str(s.sent))

    def test_required_secret_says_not_now(self):
        s = self.open("secret-required")
        self.assertIn("Not now", s.buttons)
        self.assertNotIn("Skip", s.buttons)

    # ---- elevation handoff
    def test_elevate_done(self):
        s = self.open("elevate")
        s.click("Done  ↵")
        self.assertIs(self.last(s, "elevate_done")["ok"], True)

    def test_elevate_skip(self):
        s = self.open("elevate")
        s.click("Skip  ·  Esc")
        self.assertIs(self.last(s, "elevate_done")["ok"], False)

    # ---- apps
    def test_apps_start_stop_open(self):
        s = self.open("apps")
        s.click("Stop")
        m = self.last(s, "app")
        self.assertEqual((m["what"], m["slug"]), ("stop", "comfyanonymous-comfyui"))
        self.assertIn("Open", s.buttons)

    def test_apps_uninstall_asks_first_then_keeps_data_by_default(self):
        s = self.open("apps")
        s.click("Uninstall")
        self.assertEqual([m for m in s.sent if m.get("what") == "uninstall"], [])
        self.assertIn("Remove", s.buttons)
        s.click("Remove")
        m = self.last(s, "app")
        self.assertEqual((m["what"], m["slug"], m["purge_data"]), ("uninstall", "comfyanonymous-comfyui", False))

    def test_apps_uninstall_can_delete_data_when_asked(self):
        s = self.open("apps-confirm")
        s.click("Delete data too")
        s.click("Remove")
        self.assertIs(self.last(s, "app")["purge_data"], True)

    def test_apps_keep_cancels_the_removal(self):
        s = self.open("apps-confirm")
        s.click("Keep")
        self.assertEqual([m for m in s.sent if m.get("what") == "uninstall"], [])

    def test_apps_update_sends_update(self):
        s = self.open("apps")
        s.click("Update")
        self.assertEqual(self.last(s, "app")["what"], "update")

    def test_apps_empty_says_how_to_start(self):
        s = self.open("apps-empty")
        self.assertNotIn("Start", s.buttons)

    # ---- job card
    def test_running_job_cancels(self):
        s = self.open("job-running")
        s.click("Cancel")
        m = self.last(s, "job")
        self.assertEqual((m["what"], m["id"]), ("cancel", "jr"))

    def test_done_job_offers_next_steps_and_uninstalls_through_the_app_command(self):
        s = self.open("job-done")
        for want in ("Stop", "Open", "Folder", "Uninstall"):
            self.assertIn(want, s.buttons)
        s.click("Uninstall")
        s.click("Remove")
        m = self.last(s, "app")
        self.assertEqual((m["what"], m["slug"], m["purge_data"]), ("uninstall", "comfyanonymous-comfyui", False))

    def test_failed_job_shows_what_was_tried_and_the_log(self):
        s = self.open("job-failed")
        self.assertIn("Log", s.buttons)
        self.assertNotIn("Start", s.buttons)

    # ---- event routing
    def test_events_are_claimed_and_job_end_clears_open_questions(self):
        s = self.open("plan")
        self.assertIs(s.call("feed", "job", {"kind": "repo_setup", "state": "running"}), False)
        self.assertEqual(s.call("pending")[1], "q2")
        self.assertIs(s.call("feed", "job", {"kind": "repo_setup", "state": "error"}), False)
        self.assertEqual(s.call("pending"), [None, None, None, None])
        self.assertIs(s.call("feed", "repo_apps", {"apps": [], "show": False}), True)
        self.assertIs(s.call("feed", "say", "hello"), False)
        self.assertIs(s.call("feed", "job", {"kind": "video", "state": "done"}), False)

    def test_repo_done_asks_for_the_fresh_app_list(self):
        s = self.open("job-running")
        s.call("feed", "repo_done", {"job": "jr", "result": {"slug": "x"}})
        m = self.last(s, "app")
        self.assertEqual(m["what"], "list")
        self.assertIs(m["show"], False)


if __name__ == "__main__":
    unittest.main()
