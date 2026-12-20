"""Static checks on the Windows installer scripts. Windows cannot run here, so these catch the mistakes that
would only show on a real machine: a script file Windows PowerShell 5.1 misreads, unbalanced brackets, a switch the
Inno Setup code passes that install.ps1 does not declare, and the policy and scope traps found in review."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

WIN = Path(__file__).resolve().parent.parent / "windows"
PS_FILES = [WIN / "install.ps1", WIN / "get.ps1"]


def strip_ps(src: str) -> str:
    """Drop comments, strings and here-strings so only code brackets remain."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith("<#", i):
            j = src.find("#>", i + 2)
            i = n if j < 0 else j + 2
        elif c == "#":
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif c == "@" and i + 1 < n and src[i + 1] in "\"'" and src[i + 2:i + 3] in ("\n", "\r"):
            q = src[i + 1]
            m = re.compile(r"\n" + q + "@").search(src, i + 2)
            i = n if not m else m.end()
        elif c in "\"'":
            j = i + 1
            while j < n:
                if c == '"' and src[j] == "`":
                    j += 2
                    continue
                if src[j] == c:
                    if j + 1 < n and src[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
        elif c == "`":
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def balanced(code: str) -> bool:
    stack, pairs = [], {")": "(", "]": "[", "}": "{"}
    for ch in code:
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                return False
    return not stack


class TestInstallerScripts(unittest.TestCase):
    def test_ascii_only(self):
        # Windows PowerShell 5.1 reads a BOM-less file as the ANSI code page: any non-ASCII byte is garbled.
        for p in PS_FILES + [WIN / "nimbus.iss"]:
            p.read_bytes().decode("ascii")

    def test_brackets_balance(self):
        for p in PS_FILES:
            self.assertTrue(balanced(strip_ps(p.read_text(encoding="utf-8"))), p.name)
        self.assertFalse(balanced(strip_ps("function f { if ($x) { 1 }")))

    def test_real_parser_when_available(self):
        exe = shutil.which("pwsh") or shutil.which("powershell")
        if not exe:
            self.skipTest("no PowerShell here")
        for p in PS_FILES:
            cmd = f"$e=$null;[void][Management.Automation.Language.Parser]::ParseFile('{p}',[ref]$null,[ref]$e);if($e){{$e;exit 1}}"
            self.assertEqual(subprocess.run([exe, "-NoProfile", "-Command", cmd]).returncode, 0, p.name)

    def test_switches_passed_by_the_setup_exist(self):
        ps1 = (WIN / "install.ps1").read_text(encoding="utf-8")
        param_block = ps1[ps1.index("param("):ps1.index(")\n", ps1.index("param("))]
        declared = set(re.findall(r"\[switch\]\$(\w+)", param_block))
        iss = (WIN / "nimbus.iss").read_text(encoding="utf-8")
        workflow = (WIN.parent / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
        used = set(re.findall(r"'?\s-(NoVoice|NoStartup|NoClaude|Launch|NoPause|Elevated|NoSignIn)\b", iss + workflow))
        self.assertTrue(used)
        self.assertLessEqual(used, declared)
        for needed in ("Uninstall", "Purge", "DryRun"):
            self.assertIn(needed, declared)

    def test_setup_does_not_exclude_runtime_files(self):
        files = (WIN / "nimbus.iss").read_text(encoding="utf-8")
        excludes = re.search(r'Excludes: "([^"]*)"', files).group(1)
        # the Premiere panel ships its ws dependency in the repo; only the browser extension's dev dependencies stay out
        for pat in excludes.split(","):
            if "node_modules" in pat:
                self.assertTrue(pat.startswith("extension\\"), pat)
        self.assertNotIn("windows", excludes)

    def test_get_runs_install_with_policy_bypass(self):
        # The default policy on Windows 10/11 clients refuses .ps1 files; "irm | iex" itself needs none.
        self.assertIn("-ExecutionPolicy Bypass", (WIN / "get.ps1").read_text(encoding="utf-8"))

    def test_values_set_inside_do_it_use_script_scope(self):
        # Do-It runs its block in a child scope: a plain assignment there never reaches the later checks.
        s = (WIN / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("$script:ClaudeNew = $true", s)
        self.assertNotRegex(s, r"\n\s+\$ClaudeNew = \$true")

    def test_running_nimbus_filter_is_parenthesised(self):
        # `a -and b -or c` binds wrongly and also matched the installer itself.
        s = (WIN / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("$_.ProcessId -ne $PID -and (", s)

    def test_setup_leaves_settings_unless_asked(self):
        iss = (WIN / "nimbus.iss").read_text(encoding="utf-8")
        self.assertIn("UninstallSilent", iss)
        self.assertNotRegex(iss, r'Type: filesandordirs; Name: "\{userappdata\}')


class TestInstallerFixes(unittest.TestCase):
    def setUp(self):
        self.iss = (WIN / "nimbus.iss").read_text(encoding="utf-8")
        self.ps1 = (WIN / "install.ps1").read_text(encoding="utf-8")

    def test_stop_nimbus_matches_only_own_venv_python(self):
        body = self.iss[self.iss.index("procedure StopNimbus"):self.iss.index("function PrepareToInstall")]
        self.assertNotIn("*\\nimbus\\*", body)
        self.assertNotIn("python*", body)
        self.assertIn("StartsWith", body)
        self.assertIn("nimbus\\venv\\Scripts\\", body)
        self.assertIn("pythonw.exe", body)

    def test_uninstall_removes_app_owned_files_not_settings(self):
        for name in ("qml", "qmlcache", "state", "*-errors.log*"):
            self.assertIn('Name: "{localappdata}\\nimbus\\%s"' % name, self.iss)
        self.assertNotIn('Name: "{localappdata}\\nimbus\\settings.json"', self.iss)  # only after asking
        self.assertNotIn('Name: "{localappdata}\\nimbus\\position.json"', self.iss)  # kept with settings
        self.assertIn("DeleteFile(ExpandConstant('{localappdata}\\nimbus\\settings.json'))", self.iss)
        self.assertLess(self.iss.index("MsgBox('Also delete"), self.iss.index("DeleteFile(ExpandConstant('{localappdata}"))

    def test_prompt_names_where_settings_really_live(self):
        import win_store
        from unittest import mock
        with mock.patch.object(win_store, "WIN", True), mock.patch.dict(
                "os.environ", {"LOCALAPPDATA": "C:\\L", "APPDATA": "C:\\R"}, clear=False), \
                mock.patch.dict("os.environ", {"NIMBUS_DATA": "", "NIMBUS_CONFIG": ""}):
            self.assertTrue(win_store.cache_dir().startswith("C:\\L"))   # bar.py DATA: settings.json
            self.assertTrue(win_store.config_dir().startswith("C:\\R"))  # memory
        prompt = self.iss[self.iss.index("MsgBox('Also delete"):]
        prompt = prompt[:prompt.index("mbConfirmation")]
        self.assertIn("%LOCALAPPDATA%\\nimbus\\settings.json", prompt)
        self.assertIn("%APPDATA%\\nimbus", prompt)
        self.assertIn("%LOCALAPPDATA%\\nimbus\\settings.json", self.ps1)

    def test_dry_run_never_overwrites_install_log(self):
        self.assertIn("install-dry.log", self.ps1)
        self.assertRegex(self.ps1, r"Start-Transcript -Path \$Log -Append")
        self.assertNotIn("Start-Transcript -Path $Log -Force", self.ps1)

    def test_ps_uninstall_cleans_app_owned_data(self):
        for name in ("'qml'", "'qmlcache'", "'state'", "*-errors.log*"):
            self.assertIn(name, self.ps1)

    def test_single_autostart(self):
        i = self.ps1.index("if (-not $NoStartup -and -not $Elevated)")
        block = self.ps1[i:i + 900]
        self.assertIn("Unregister-ScheduledTask", block)
        self.assertLess(block.index("Unregister-ScheduledTask"), block.index("Shortcut $StartupLnk"))
        self.assertIn("Remove-Item -ErrorAction SilentlyContinue $StartupLnk", self.ps1)  # task replaces the shortcut


if __name__ == "__main__":
    unittest.main()
