"""windows/install.ps1, install-helpers.ps1, build-setup.ps1 and nimbus.iss: the pieces of the Windows install that cannot
run here are checked as text (wiring, order, exit codes); the junction helpers also run for real when PowerShell
(pwsh) is on the machine. Nothing touches the real profile: every run uses a temp folder."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN = os.path.join(ROOT, "windows")
PWSH = shutil.which("pwsh")


def read(name):
    with open(os.path.join(WIN, name), encoding="utf-8") as f:
        return f.read()


class InstallScriptWiring(unittest.TestCase):
    def setUp(self):
        self.ps1 = read("install.ps1")
        self.helpers = read("install-helpers.ps1")

    def test_helpers_are_loaded_before_use(self):
        dot = self.ps1.index("install-helpers.ps1")
        self.assertLess(dot, self.ps1.index("Clear-PythonLinks $env:UV_PYTHON_INSTALL_DIR"))
        self.assertLess(dot, self.ps1.index("Remove-TreeSafe $d"))

    def test_stale_junctions_cleared_before_uv_venv_and_retried(self):
        i = self.ps1.index("& $Uv venv")
        self.assertIn("Clear-PythonLinks $env:UV_PYTHON_INSTALL_DIR", self.ps1[:i])
        # a failed uv venv clears every link, then tries a second time, then throws
        second = self.ps1.index("& $Uv venv", i + 10)
        self.assertIn("Clear-PythonLinks $env:UV_PYTHON_INSTALL_DIR -All", self.ps1[i:second])
        self.assertRegex(self.ps1[second:second + 300], r"throw .*could not create the Python environment")

    def test_link_removal_never_recurses_into_the_target(self):
        body = self.helpers[self.helpers.index("function Remove-LinkOnly"):self.helpers.index("function Clear-PythonLinks")]
        self.assertIn("[IO.Directory]::Delete($Path, $false)", body)
        self.assertNotIn("-Recurse", body)

    def test_uninstall_uses_link_safe_delete(self):
        un = self.ps1[self.ps1.index("if ($Uninstall)"):self.ps1.index("# ---------------------------------------------------------------- room to work in")]
        self.assertIn("Remove-TreeSafe $d", un)
        for leftover in ("first-run.json", "listening.hb", "nimbus-daemon.json", "nimbus-listen-starts.json",
                         "nimbus-voice-status.json", "weather.json", "'apps'", "'timeline'"):
            self.assertIn(leftover, un)
        # user settings stay: settings.json is never in the delete list outside -Purge
        self.assertNotIn("'settings.json'", un)

    def test_failure_exits_nonzero_and_success_needs_a_working_venv(self):
        trap = self.ps1[self.ps1.index("trap {"):self.ps1.index("function Say")]
        self.assertIn("exit 1", trap)
        verify = self.ps1.index("import PySide6")
        self.assertIn("throw", self.ps1[verify:verify + 400])
        # the ok marker is written after the check, last thing before the final exit
        marker_write = self.ps1.rindex("$OkMarker")
        self.assertGreater(marker_write, verify)
        self.assertTrue(self.ps1.rstrip().endswith("exit 0"))
        # and removed at the start of a real install, so an old one cannot vouch for a failed run
        self.assertLess(self.ps1.index("Remove-Item -Force -ErrorAction SilentlyContinue $OkMarker"), self.ps1.index("& $Uv venv"))

    def test_old_elevated_task_removal_asks_only_when_interactive(self):
        self.assertIn("Remove-OldTask $TaskName $Interactive", self.ps1)
        self.assertIn("$Interactive = (-not $NoSignIn)", self.ps1)
        fn = self.helpers[self.helpers.index("function Remove-OldTask"):]
        self.assertIn("if ($Interactive)", fn)
        self.assertIn("-Verb RunAs", fn)
        # the elevated step deletes the one task by name, nothing broader
        self.assertIn("schtasks /Delete /TN", fn)


class SetupScript(unittest.TestCase):
    def setUp(self):
        self.iss = read("nimbus.iss")

    def test_version_defaults_from_VERSION_file_not_just_dev(self):
        self.assertIn('FileExists(SourcePath + "..\\VERSION")', self.iss)
        self.assertLess(self.iss.index("FileRead(VersionFile)"), self.iss.index('#define NimbusVersion "dev"'))

    def test_install_failure_is_visible(self):
        # zero exit code without install-ok.json is a failure; a silent run ends with a non-zero exit code
        self.assertIn("install-ok.json", self.iss)
        self.assertRegex(self.iss, r"Code = 0\) and not FileExists\(DataDir \+ '\\install-ok.json'\)")
        self.assertIn("ExitProcess@kernel32.dll", self.iss)
        self.assertRegex(self.iss, r"if SetupFailed and WizardSilent then\s+ExitProcess\(9\)")

    def test_uninstall_leftovers_listed_but_settings_kept(self):
        for name in ("first-run.json", "listening.hb", "nimbus-daemon.json", "nimbus-listen-starts.json",
                     "nimbus-voice-status.json", "weather.json", "\\apps", "\\timeline"):
            self.assertIn("{localappdata}\\nimbus\\" + name.lstrip("\\"), self.iss)
        delete_section = "\n".join(l for l in self.iss[self.iss.index("[UninstallDelete]"):self.iss.index("[Code]")].splitlines()
                                  if not l.startswith(";"))
        self.assertNotIn("settings.json", delete_section)
        self.assertNotIn("{userappdata}", delete_section)

    def test_python_junctions_removed_as_links_on_uninstall(self):
        self.assertIn("DropPythonLinks", self.iss)
        self.assertIn("usUninstall", self.iss)
        self.assertIn("$400", self.iss)

    def test_build_script_stamps_version(self):
        b = read("build-setup.ps1")
        self.assertIn('"/DNimbusVersion=$ver"', b)
        self.assertIn("rev-parse HEAD", b)
        self.assertIn("VERSION", b)
        with open(os.path.join(ROOT, ".github", "workflows", "windows.yml"), encoding="utf-8") as f:
            self.assertIn("build-setup.ps1", f.read())


class Requirements(unittest.TestCase):
    def test_tz_packages_present(self):
        names = {re.split(r"[<>=!~; ]", ln.strip(), maxsplit=1)[0].lower() for ln in read("requirements.txt").splitlines()
                 if ln.strip() and not ln.lstrip().startswith("#")}
        self.assertIn("tzdata", names)
        self.assertIn("tzlocal", names)


@unittest.skipUnless(PWSH, "PowerShell (pwsh) not installed")
class HelpersRun(unittest.TestCase):
    """Real PowerShell, temp folders only. On Linux a symlink is a reparse point to .NET, same as a junction."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-ps1-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def ps(self, script):
        helpers = os.path.join(WIN, "install-helpers.ps1")
        r = subprocess.run([PWSH, "-NoProfile", "-Command", f". '{helpers}'; {script}"], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_dead_link_removed_live_link_kept_target_untouched(self):
        py = os.path.join(self.tmp, "python")
        real = os.path.join(self.tmp, "real312")
        os.makedirs(py)
        os.makedirs(real)
        open(os.path.join(real, "keep.txt"), "w").close()
        gone = os.path.join(self.tmp, "gone")
        os.makedirs(gone)
        try:
            os.symlink(real, os.path.join(py, "live"), target_is_directory=True)
            os.symlink(gone, os.path.join(py, "dead"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot make symlinks here")
        os.rmdir(gone)
        out = self.ps(f"(Clear-PythonLinks '{py}') -join ','")
        self.assertEqual(out, "dead")
        self.assertTrue(os.path.islink(os.path.join(py, "live")))
        out = self.ps(f"(Clear-PythonLinks '{py}' -All) -join ','")
        self.assertEqual(out, "live")
        self.assertTrue(os.path.exists(os.path.join(real, "keep.txt")))   # the target and its files are intact

    def test_remove_treesafe_leaves_link_target_alone(self):
        tree = os.path.join(self.tmp, "tree")
        real = os.path.join(self.tmp, "elsewhere")
        os.makedirs(tree)
        os.makedirs(real)
        open(os.path.join(real, "precious.txt"), "w").close()
        try:
            os.symlink(real, os.path.join(tree, "cpython-3.12"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot make symlinks here")
        self.ps(f"Remove-TreeSafe '{tree}'")
        self.assertFalse(os.path.exists(tree))
        self.assertTrue(os.path.exists(os.path.join(real, "precious.txt")))

    def test_missing_dir_is_fine(self):
        self.assertEqual(self.ps(f"@(Clear-PythonLinks '{os.path.join(self.tmp, 'nope')}').Count"), "0")


if __name__ == "__main__":
    unittest.main()
