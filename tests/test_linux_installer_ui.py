"""The Linux installer wizard (install.sh) and its one-line entry point (get.sh): syntax, flags, and that the
non-interactive path stays question-free. Static and dry-run checks only; nothing here installs anything."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "install.sh"
GET = REPO / "get.sh"


def bash(*args, env=None, stdin=subprocess.DEVNULL):
    e = {"PATH": os.environ["PATH"], "HOME": tempfile.mkdtemp(), "USER": "tester"}
    e.update(env or {})
    return subprocess.run([shutil.which("bash"), *args], capture_output=True, text=True, env=e, timeout=60, stdin=stdin)


class Syntax(unittest.TestCase):
    def test_both_scripts_parse(self):
        for f in (INSTALL, GET):
            r = bash("-n", str(f))
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_get_sh_is_executable_and_wrapped_in_main(self):
        self.assertTrue(os.access(GET, os.X_OK))
        text = GET.read_text(encoding="utf-8")
        self.assertTrue(text.rstrip().endswith('main "$@"'), "a truncated download must not run half a script")
        for needle in ("NIMBUS_BRANCH", "NIMBUS_REPO", "NIMBUS_DATA", "--branch", "/dev/tty", "--ff-only", "status --porcelain"):
            self.assertIn(needle, text, needle)


class Wizard(unittest.TestCase):
    def test_wizard_pieces_exist(self):
        t = INSTALL.read_text(encoding="utf-8")
        for needle in ("sudo -v", "NO_COLOR", "/dev/tty", "[ -t 1 ]", "Installing system packages", "Still to do", "install.log",
                       "step_packages", "step_voice_env", "step_model", "step_claude", "step_extension", "step_autostart", "step_finish"):
            self.assertIn(needle, t, needle)

    def test_every_wizard_flag_is_accepted(self):
        for flag in ("--yes", "--no-cuda", "--no-extension", "--no-autostart", "--no-claude", "--claude", "--no-color", "--model=small"):
            r = bash(str(INSTALL), "--dry-run", "--no-voice", flag)
            self.assertEqual(r.returncode, 0, (flag, r.stderr))
            self.assertTrue(r.stdout.strip().splitlines()[-1].endswith("nothing was changed."), flag)

    def test_unknown_option_still_fails(self):
        r = bash(str(INSTALL), "--nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown option: --nope", r.stdout)

    def test_no_terminal_means_no_questions_and_no_wizard_output(self):
        r = bash(str(INSTALL), "--dry-run", "--no-voice")
        self.assertEqual(r.returncode, 0, r.stderr)
        for word in ("Your system", "Start the install?", "Still to do", "[1/10]"):
            self.assertNotIn(word, r.stdout)

    def test_claude_is_not_installed_unless_asked_when_non_interactive(self):
        r = bash(str(INSTALL), "--dry-run", "--no-voice")
        self.assertNotIn("claude.ai/install.sh", r.stdout)
        r = bash(str(INSTALL), "--dry-run", "--no-voice", "--claude", env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_model_flag_reaches_the_download_line(self):
        r = bash(str(INSTALL), "--dry-run", "--model", "medium")
        self.assertIn("download_model('medium')", r.stdout)

    def test_get_sh_passes_install_options_through(self):
        src = tempfile.mkdtemp()
        env = {"NIMBUS_DATA": os.path.join(src, "data")}
        app = Path(env["NIMBUS_DATA"]) / "app"
        app.mkdir(parents=True)
        (app / "install.sh").write_text('#!/bin/sh\necho "ARGS:$*"\n', encoding="utf-8")
        r = bash(str(GET), "--branch", "x", "--yes", "--no-voice", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ARGS:--yes --no-voice", r.stdout)


if __name__ == "__main__":
    unittest.main()
