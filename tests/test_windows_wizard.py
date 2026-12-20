"""Static checks for the interactive Windows install: windows/nimbus.iss (the wizard), windows/get.ps1 (the console flow) and the
step lines windows/install.ps1 prints for both. Windows, Inno Setup and PowerShell are not available in the test run, so these
check the contract between the three files as text: the protocol kinds and field positions, the switches the wizard passes, the
step plan against the Step calls, and that the unattended paths are still there."""
import re
import unittest
from pathlib import Path

WIN = Path(__file__).resolve().parent.parent / "windows"
ISS = (WIN / "nimbus.iss").read_text(encoding="utf-8")
INSTALL = (WIN / "install.ps1").read_text(encoding="utf-8")
GET = (WIN / "get.ps1").read_text(encoding="utf-8")


def pascal_code(src):
    code = src[src.index("[Code]"):]
    code = re.sub(r"//[^\n]*", "", code)
    return re.sub(r"'(?:[^']|'')*'", "''", code)


class Protocol(unittest.TestCase):
    def test_every_kind_install_ps1_sends_is_handled_by_the_wizard(self):
        kinds = set(re.findall(r"Mark '(\w+)'", INSTALL))
        self.assertTrue({"STEP", "STEPEND", "WARN", "FAIL", "LOG", "TODO", "INFO"} <= kinds, kinds)
        handled = set(re.findall(r"Kind = '(\w+)'", ISS))
        # INFO is a fact for readers of the log; the wizard shows what the other kinds say
        self.assertLessEqual(kinds - {"INFO"}, handled)
        self.assertIn("EXIT", handled)       # written by the wizard's own PowerShell wrapper, not by install.ps1

    def test_step_fields_are_where_the_wizard_reads_them(self):
        # @@NIMBUS|STEP|<n>|<of>|<id>|<label>: field 0 is the tag, 1 the kind
        self.assertRegex(INSTALL, r"Mark 'STEP' @\(\$script:StepNo, \$StepTotal, \$id, \$label\)")
        self.assertIn("RunStepNo := StrToIntDef(Field(Line, 2), 0)", ISS)
        self.assertIn("RunStepTotal := StrToIntDef(Field(Line, 3), 0)", ISS)
        self.assertIn("RunLabel := Field(Line, 5)", ISS)
        self.assertRegex(INSTALL, r"Mark 'STEPEND' @\(\$script:StepId, \$\(if")        # STEPEND|<id>|ok or warn
        self.assertIn("Status := Field(Line, 3)", ISS)
        self.assertRegex(INSTALL, r"Mark 'WARN' @\(\$script:StepId, ")                  # WARN|<id>|<text>
        self.assertRegex(INSTALL, r"Mark 'FAIL' @\(\$script:StepId, ")                  # FAIL|<id>|<text>
        self.assertIn("Field(Line, 3)", ISS)
        # get.ps1 reads the same positions after the kind
        self.assertIn("$f[0]", GET)
        self.assertIn("$f[3]", GET)

    def test_markers_are_plain_ascii_and_have_no_pipes_inside_fields(self):
        self.assertIn("'[^\\x20-\\x7E]'", INSTALL)
        self.assertIn(".Replace('|', '/')", INSTALL)

    def test_the_wizard_adds_its_own_exit_line(self):
        self.assertIn("@@NIMBUS|EXIT|", ISS)
        self.assertIn("$LASTEXITCODE", ISS[ISS.index("RunInstallLive"):])

    def test_progress_variables_match(self):
        self.assertIn("NIMBUS_PROGRESS", INSTALL)
        self.assertIn("NIMBUS_PROGRESS", ISS)
        self.assertIn("NIMBUS_MARKERS", INSTALL)
        self.assertIn("NIMBUS_MARKERS", GET)
        self.assertIn("install-progress.log", ISS)


class StepPlan(unittest.TestCase):
    def test_plan_and_step_calls_agree(self):
        plan = INSTALL[INSTALL.index("$StepPlan = @("):INSTALL.index("$StepTotal = $StepPlan.Count")]
        planned = set(re.findall(r"'([a-z]+)'", plan))
        called = set(re.findall(r"^\s*Step '([a-z]+)'", INSTALL, re.M))
        called |= set(re.findall(r"\{ Step '([a-z]+)'", INSTALL))
        self.assertEqual(planned, called)

    def test_each_step_is_guarded_like_its_plan_entry(self):
        for sid, switch in (("voice", "NoVoice"), ("font", "NoFont"), ("claude", "NoClaude"), ("exthost", "NoExtensionHost")):
            self.assertRegex(INSTALL, r"if \(-not \$%s\) \{ \$StepPlan \+= '%s'" % (switch, sid))
        self.assertRegex(INSTALL, r"if \(-not \$NoVoice\) \{ \$StepPlan \+= 'voice', 'model' \}")

    def test_human_step_line_keeps_the_arrow_text(self):
        self.assertIn('Write-Host "==> [$($script:StepNo)/$StepTotal] $label"', INSTALL)


class Switches(unittest.TestCase):
    def test_new_switches_are_declared_and_have_env_twins(self):
        block = INSTALL[INSTALL.index("param("):INSTALL.index(")\n", INSTALL.index("param("))]
        for sw in ("NoCuda", "NoExtensionHost"):
            self.assertIn("[switch]$%s" % sw, block)
        self.assertIn("NIMBUS_NO_CUDA", INSTALL)
        self.assertIn("NIMBUS_NO_EXTENSION_HOST", INSTALL)
        self.assertRegex(INSTALL, r"if \(-not \$NoVoice -and -not \$Cuda -and -not \$NoCuda\)")     # an unticked CUDA box wins over auto-detection
        self.assertRegex(INSTALL, r"if \(-not \$DryRun -and -not \$NoExtensionHost\)")

    def test_every_switch_the_wizard_or_get_passes_is_declared(self):
        block = INSTALL[INSTALL.index("param("):INSTALL.index(")\n", INSTALL.index("param("))]
        declared = set(re.findall(r"\[switch\]\$(\w+)", block))
        passed = set(re.findall(r"[' ]-(Launch|NoPause|Elevated|NoStartup|NoVoice|Cuda|NoCuda|NoClaude|NoExtensionHost|NoSignIn)\b", ISS + GET))
        self.assertTrue({"NoCuda", "NoExtensionHost", "Cuda"} <= passed, passed)
        self.assertLessEqual(passed, declared)

    def test_whisper_model_goes_through_the_existing_env_var(self):
        self.assertIn("NIMBUS_WHISPER", INSTALL)
        self.assertIn("$env:NIMBUS_WHISPER=", ISS)
        self.assertIn("$env:NIMBUS_WHISPER = $o.Model", GET)


class Wizard(unittest.TestCase):
    def test_pages_exist(self):
        for needle in ("CreateCustomPage(wpWelcome", "CreateCustomPage(SysPage.ID", "CreateCustomPage(wpInstalling",
                       "function UpdateReadyMemo", "procedure RegisterPreviousData", "function ShouldSkipPage"):
            self.assertIn(needle, ISS)
        self.assertNotIn("DisableReadyPage=yes", ISS)         # the Ready page is the confirmation

    def test_options_cover_the_same_choices_as_get_ps1(self):
        for needle in ("ChkVoice", "RadSmall", "RadLarge", "ChkCuda", "ChkExt", "ChkStartup", "ChkClaude", "ChkElevated", "FindNvidia"):
            self.assertIn(needle, ISS)
        self.assertIn("large-v3-turbo", ISS)
        # CUDA is pre-ticked when an NVIDIA GPU is found
        self.assertIn("PrevBool('cuda', HasNvidia) and HasNvidia", ISS)
        self.assertIn("UseLarge := HasNvidia", ISS)

    def test_choices_are_remembered(self):
        for name in ("voice", "model", "cuda", "exthost", "startup", "claude", "elevated"):
            self.assertIn("'%s'" % name, ISS[ISS.index("procedure RegisterPreviousData"):])
            self.assertIn("GetPreviousData('%s'" % name, ISS)

    def test_silent_path_is_the_old_one(self):
        body = ISS[ISS.index("procedure CurStepChanged"):ISS.index("procedure DeinitializeSetup")]
        self.assertIn("if WizardSilent then", body)
        self.assertIn("SW_SHOW, ewWaitUntilTerminated", body)
        self.assertIn("-NoProfile -ExecutionPolicy Bypass -File", body)
        flags = ISS[ISS.index("function InstallFlags"):ISS.index("function PrevBool")]
        self.assertIn("WizardIsTaskSelected('startup')", ISS)
        self.assertIn("WizardIsTaskSelected('elevated')", ISS)
        for sw in ("NOVOICE", "NOCLAUDE", "NOLAUNCH"):
            self.assertIn("HasSwitch('%s')" % sw, ISS)
        self.assertIn("' -NoSignIn'", flags)
        self.assertIn("if WizardSilent then", flags)
        self.assertIn("ExitProcess(9)", ISS)

    def test_tasks_still_exist_for_the_silent_switch(self):
        tasks = ISS[ISS.index("[Tasks]"):ISS.index("[UninstallRun]")]
        self.assertIn('Name: "startup"', tasks)
        self.assertIn('Name: "elevated"', tasks)

    def test_uninstall_logic_is_intact(self):
        for needle in ("position.json.keep", "DropPythonLinks", "InitializeUninstall", "usPostUninstall", "UninstallSilent"):
            self.assertIn(needle, ISS)
        self.assertIn('{localappdata}\\nimbus\\install-progress.log', ISS)

    def test_live_loop_has_a_way_out(self):
        loop = ISS[ISS.index("while not RunDone do"):ISS.index("function BuildSummary")]
        self.assertIn("PumpMessages", loop)              # Inno has no Application object (round 14: ISCC error)
        self.assertNotIn("Application.ProcessMessages", pascal_code(ISS))
        self.assertIn("Sleep(", loop)
        self.assertIn("RunDone := True", loop)       # the "never started" and "stuck" exits
        self.assertIn("CancelButton.Enabled := True", loop)

    def test_pascal_blocks_balance(self):
        code = pascal_code(ISS)
        opened = len(re.findall(r"\b(begin|try|case|record)\b", code))
        closed = len(re.findall(r"\bend\b", code))
        self.assertEqual(opened, closed)

    def test_no_short_circuit_reliance(self):
        # Pascal Script evaluates both sides of "and"/"or": nothing on the right may depend on the left
        code = pascal_code(ISS)
        for m in re.finditer(r"\b(?:if|while)\b[^\n]*\b(?:and|or)\b[^\n]*", code):
            line = m.group(0)
            self.assertNotRegex(line, r"\[[^\]]*\]", line)          # no array indexing in a combined condition


class GetPs1(unittest.TestCase):
    def test_non_interactive_switches(self):
        self.assertIn("NIMBUS_YES", GET)
        self.assertIn("$env:CI", GET)
        self.assertIn("IsInputRedirected", GET)
        self.assertIn("Read-Host", GET)
        self.assertIn("if (-not $Ask) { return $default }", GET)

    def test_flow_has_summary_confirm_and_numbered_steps(self):
        for needle in ("'This PC'", "'Ready to install'", "'Summary'", "Install now?", "Start-Step", "Still for you to do"):
            self.assertIn(needle, GET)

    def test_env_defaults_exist(self):
        for name in ("NIMBUS_NO_VOICE", "NIMBUS_WHISPER", "NIMBUS_NO_CUDA", "NIMBUS_NO_EXTENSION_HOST", "NIMBUS_NO_STARTUP",
                     "NIMBUS_NO_CLAUDE", "NIMBUS_ELEVATED"):
            self.assertIn(name, GET)

    def test_a_console_user_keeps_the_window_on_failure(self):
        catch = GET[GET.rindex("} catch {"):]
        self.assertIn("if ($Ask)", catch)
        self.assertIn("exit 1", catch)

    def test_files_are_ascii(self):
        for p in (WIN / "get.ps1", WIN / "install.ps1", WIN / "nimbus.iss"):
            p.read_bytes().decode("ascii")


if __name__ == "__main__":
    unittest.main()
