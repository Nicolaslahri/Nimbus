"""Drop-in script commands: header parser, registry hot reload, phrases, runner, confirm flow, script writing."""
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import script_commands as sc  # noqa: E402

POSIX = not sc.WIN


def write(folder, name, text, mode=0o755):
    p = os.path.join(folder, name)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(p, mode)
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nimbus-scripts-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.reg = sc.Registry(self.dir)
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def says(self):
        return [d for e, d in self.events if e == "say"]

    def cards(self):
        return [d for e, d in self.events if e == "card"]


class Header(unittest.TestCase):
    def test_nimbus_header(self):
        s = sc.parse_header("""#!/usr/bin/env bash
# @nimbus.title Backup notes
# @nimbus.description Copy my notes
# @nimbus.aliases backup my notes, notes backup
# @nimbus.argument1 {"name": "dest", "placeholder": "Destination", "optional": true}
# @nimbus.mode confirm
# @nimbus.output card
# @nimbus.timeout 5
echo hi
""", "/x/backup-notes.sh")
        self.assertEqual((s.title, s.id, s.mode, s.output, s.timeout), ("Backup notes", "backup-notes", "confirm", "card", 5))
        self.assertEqual(s.aliases, ["backup my notes", "notes backup"])
        self.assertEqual([(a.name, a.optional) for a in s.args], [("dest", True)])
        self.assertTrue(s.needs_confirm)

    def test_no_header_is_not_a_command(self):
        self.assertIsNone(sc.parse_header("#!/bin/sh\necho hi\n"))

    def test_raycast_header(self):
        s = sc.parse_header("""#!/bin/bash
# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Say Hello
# @raycast.mode fullOutput
# @raycast.packageName Demo
# @raycast.needsConfirmation true
# @raycast.argument1 { "type": "text", "placeholder": "Who", "optional": false }
# @raycast.argument2 { "type": "password", "placeholder": "Token" }
# @raycast.description Greets
""", "/x/hello.sh")
        self.assertTrue(s.raycast)
        self.assertEqual((s.title, s.output, s.mode, s.confirm), ("Say Hello", "card", "instant", True))
        self.assertEqual([a.name for a in s.args], ["who", "token"])
        self.assertTrue(s.args[1].secure)
        self.assertFalse(s.tool)  # the AI cannot supply a secret
        self.assertFalse(s.phrase)

    def test_raycast_modes(self):
        for ray, out in (("silent", "silent"), ("compact", "toast"), ("inline", "toast"), ("fullOutput", "card")):
            s = sc.parse_header(f"# @raycast.title T\n# @raycast.mode {ray}\n", "t.sh")
            self.assertEqual(s.output, out, ray)

    def test_nimbus_wins_over_raycast(self):
        s = sc.parse_header("# @raycast.title Old\n# @nimbus.title New\n# @raycast.mode silent\n# @nimbus.output card\n", "a.sh")
        self.assertEqual((s.title, s.output), ("New", "card"))

    def test_other_comment_styles(self):
        js = sc.parse_header("#!/usr/bin/env node\n// @nimbus.title Js one\n// @nimbus.aliases [\"a b\", \"c\"]\n", "a.js")
        self.assertEqual((js.title, js.aliases), ("Js one", ["a b", "c"]))
        ps = sc.parse_header("<#\n  @nimbus.title Pwsh one\n  @nimbus.output clipboard\n#>\nWrite-Output 1\n", "a.ps1")
        self.assertEqual((ps.title, ps.output), ("Pwsh one", "clipboard"))
        bat = sc.parse_header("@echo off\nREM @nimbus.title Bat\n:: @nimbus.confirm yes\n", "a.bat")
        self.assertEqual((bat.title, bat.confirm), ("Bat", True))

    def test_title_defaults_to_filename(self):
        s = sc.parse_header("# @nimbus.description d\n", "/x/clean-downloads.py")
        self.assertEqual((s.title, s.id), ("Clean downloads", "clean-downloads"))

    def test_bad_values(self):
        for bad in ("# @nimbus.title T\n# @nimbus.mode loud\n", "# @nimbus.title T\n# @nimbus.output hologram\n",
                    "# @nimbus.title T\n# @nimbus.timeout soon\n", "# @nimbus.title T\n# @nimbus.argument1 {oops\n"):
            with self.assertRaises(sc.ScriptError, msg=bad):
                sc.parse_header(bad, "t.sh")

    def test_timeout_is_clamped(self):
        self.assertEqual(sc.parse_header("# @nimbus.title T\n# @nimbus.timeout 99999\n", "t.sh").timeout, sc.MAX_TIMEOUT)
        self.assertEqual(sc.parse_header("# @nimbus.title T\n# @nimbus.timeout 0\n", "t.sh").timeout, 1.0)

    def test_args_order_and_shorthand(self):
        s = sc.parse_header("# @nimbus.title T\n# @nimbus.arg2 second\n# @nimbus.arg1 first\n# @nimbus.arg10 tenth\n", "t.sh")
        self.assertEqual([a.name for a in s.args], ["first", "second", "tenth"])

    def test_platform_filter(self):
        s = sc.parse_header("# @nimbus.title T\n# @nimbus.platform win, darwin\n", "t.sh")
        self.assertEqual(s.platforms, ["windows", "macos"])
        self.assertTrue(s.runs_here("windows"))
        self.assertFalse(s.runs_here("linux"))

    def test_mode_ai_tool_is_not_a_phrase(self):
        s = sc.parse_header("# @nimbus.title T\n# @nimbus.mode ai-tool\n", "t.sh")
        self.assertFalse(s.phrase)
        self.assertTrue(s.tool)


class RegistryTests(Base):
    def test_hot_reload(self):
        self.assertEqual(self.reg.refresh(), [])
        p = write(self.dir, "a.sh", "# @nimbus.title Alpha\necho a\n")
        self.assertEqual([s.title for s in self.reg.refresh()], ["Alpha"])
        write(self.dir, "a.sh", "# @nimbus.title Alpha two\necho a\n")
        os.utime(p, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
        self.assertEqual([s.title for s in self.reg.refresh()], ["Alpha two"])
        os.unlink(p)
        self.assertEqual(self.reg.refresh(), [])

    def test_broken_and_foreign_files(self):
        write(self.dir, "bad.sh", "# @nimbus.title T\n# @nimbus.mode loud\n")
        write(self.dir, "plain.sh", "echo no header\n")
        write(self.dir, "notes.txt", "# @nimbus.title Text file\n")
        write(self.dir, ".hidden.sh", "# @nimbus.title Hidden\n")
        write(self.dir, "ok.py", "# @nimbus.title Fine\nprint(1)\n")
        self.assertEqual([s.title for s in self.reg.refresh()], ["Fine"])
        self.assertIn("bad.sh", self.reg.errors)
        self.assertNotIn("plain.sh", self.reg.errors)

    def test_missing_folder(self):
        self.assertEqual(sc.Registry(os.path.join(self.dir, "nope")).refresh(), [])

    def test_other_platform_hidden(self):
        write(self.dir, "w.ps1", "# @nimbus.title Win only\n# @nimbus.platform windows\n")
        with mock.patch.object(sc, "current_platform", return_value="linux"):
            self.assertEqual(self.reg.refresh(), [])
        with mock.patch.object(sc, "current_platform", return_value="windows"):
            self.assertEqual(len(self.reg.refresh()), 1)

    def test_duplicate_ids_first_wins(self):
        write(self.dir, "a.sh", "# @nimbus.title One\n")
        write(self.dir, "a.py", "# @nimbus.title Two\n")
        self.assertEqual([s.title for s in self.reg.refresh()], ["Two"])  # a.py sorts before a.sh


class Phrases(Base):
    def setUp(self):
        super().setUp()
        write(self.dir, "backup-notes.sh", "# @nimbus.title Backup notes\n# @nimbus.aliases save my notes\necho x\n")
        write(self.dir, "greet.sh", "# @nimbus.title Greet\n# @nimbus.argument1 {\"name\":\"who\"}\necho x\n")
        write(self.dir, "two.sh", "# @nimbus.title Pair\n# @nimbus.arg1 a\n# @nimbus.arg2 b\n")
        write(self.dir, "tool.sh", "# @nimbus.title Tool only\n# @nimbus.mode ai-tool\n")

    def m(self, text):
        return sc.match(text, self.reg)

    def test_title_alias_and_prefixes(self):
        for t in ("backup notes", "Run backup notes", "nimbus, please run the backup notes script", "save my notes",
                  "Backup Notes."):
            r = self.m(t)
            self.assertEqual(r and r[1]["name"], "backup-notes", t)

    def test_no_arg_script_needs_whole_sentence(self):
        self.assertIsNone(self.m("backup notes to the cloud now"))

    def test_args_follow_phrase(self):
        self.assertEqual(self.m("greet Rahul Sharma")[1]["args"], ["Rahul Sharma"])
        self.assertEqual(self.m("run greet 'Big Bob'")[1]["args"], ["Big Bob"])
        self.assertEqual(self.m("pair x y z")[1]["args"], ["x", "y z"])

    def test_ai_tool_is_not_spoken(self):
        self.assertIsNone(self.m("tool only"))

    def test_unrelated_text(self):
        self.assertIsNone(self.m("what is the weather"))

    def test_longest_phrase_wins(self):
        write(self.dir, "b.sh", "# @nimbus.title Backup\n# @nimbus.arg1 what\n")
        self.assertEqual(self.m("backup notes")[1]["name"], "backup-notes")
        self.assertEqual(self.m("backup photos")[1]["name"], "b")

    def test_meta_phrases(self):
        self.assertEqual(sc.match_meta("list my scripts")[1]["do"], "script_list")
        r = sc.match_meta("Make a script that renames my screenshots by date")
        self.assertEqual(r[1], {"do": "script_new", "request": "renames my screenshots by date"})
        self.assertIsNone(sc.match_meta("make a sandwich"))

    def test_catalog(self):
        write(self.dir, "secret.sh", "# @nimbus.title Sec\n# @nimbus.arg1 {\"name\":\"k\",\"secure\":true}\n")
        names = {c["name"]: c for c in sc.catalog(self.reg)}
        self.assertIn("tool", names)
        self.assertNotIn("secret", names)
        self.assertEqual(names["greet"]["args"], {"who": "who"})


@unittest.skipUnless(POSIX and shutil.which("bash"), "needs bash on a POSIX system")
class Runner(Base):
    def script(self, body, header="# @nimbus.title T\n", name="t.sh"):
        write(self.dir, name, "#!/usr/bin/env bash\n" + header + body)
        return self.reg.get("t")

    def test_stdout_args_and_env(self):
        s = self.script('echo "got $1|$2|$NIMBUS_ARG_WHO|$NIMBUS"\n', "# @nimbus.title T\n# @nimbus.arg1 who\n# @nimbus.arg2 what\n")
        r = sc.run_script(s, ["Ann", "x y"])
        self.assertTrue(r.ok)
        self.assertEqual(r.out, "got Ann|x y|Ann|1")

    def test_failure_has_stderr_and_code(self):
        r = sc.run_script(self.script("echo oops >&2\nexit 3\n"), [])
        self.assertEqual((r.ok, r.code, r.err), (False, 3, "oops"))

    def test_timeout_kills_tree(self):
        marker = os.path.join(self.dir, "survivor")
        s = self.script(f"(sleep 3; touch {marker}) &\nsleep 30\n", "# @nimbus.title T\n# @nimbus.timeout 1\n")
        t0 = time.time()
        r = sc.run_script(s, [], timeout=1)
        self.assertTrue(r.timed_out)
        self.assertLess(time.time() - t0, 8)
        time.sleep(3.3)
        self.assertFalse(os.path.exists(marker), "the child process outlived the timeout")

    def test_output_is_capped(self):
        r = sc.run_script(self.script("head -c 300000 /dev/zero | tr '\\0' 'a'\n"), [])
        self.assertLess(len(r.out), sc.MAX_OUTPUT + 50)
        self.assertIn("[output cut]", r.out)

    def test_stdin_is_closed(self):
        r = sc.run_script(self.script("cat; echo done\n"), [])
        self.assertEqual(r.out, "done")

    def test_python_and_node_files(self):
        write(self.dir, "p.py", "# @nimbus.title P\nimport sys\nprint('py', sys.argv[1])\n")
        r = sc.run_script(self.reg.get("p"), ["arg"])
        self.assertEqual(r.out, "py arg")
        if shutil.which("node"):
            write(self.dir, "n.js", "// @nimbus.title N\nconsole.log('js', process.argv[2])\n")
            self.assertEqual(sc.run_script(self.reg.get("n"), ["z"]).out, "js z")

    def test_runs_in_script_folder(self):
        r = sc.run_script(self.script("pwd\n"), [])
        self.assertEqual(os.path.realpath(r.out), os.path.realpath(self.dir))

    def test_could_not_start(self):
        s = self.script("echo hi\n")
        with mock.patch.object(sc.subprocess, "Popen", side_effect=OSError("boom")):
            r = sc.run_script(s, [], popen=sc.subprocess.Popen)
        self.assertFalse(r.ok)
        self.assertIn("boom", r.note)


class Interpreters(unittest.TestCase):
    def test_python_uses_current_interpreter(self):
        self.assertEqual(sc.interpreter_for("/x/a.py"), [sys.executable])

    def test_unknown_extension(self):
        with self.assertRaises(sc.ScriptError):
            sc.interpreter_for("/definitely/not/there.xyz")

    def test_missing_tools_are_explained(self):
        with mock.patch.object(sc.shutil, "which", return_value=None), mock.patch.object(sc, "_which_bash", return_value=None):
            for f, word in (("a.sh", "bash"), ("a.js", "node"), ("a.ps1", "PowerShell")):
                with self.assertRaises(sc.ScriptError) as cm:
                    sc.interpreter_for("/x/" + f)
                self.assertIn(word, str(cm.exception))

    def test_powershell_flags_on_windows(self):
        with mock.patch.object(sc.shutil, "which", return_value="C:\\pwsh.exe"):
            argv = sc.interpreter_for("C:\\s\\a.ps1", windows=True)
        self.assertEqual(argv[0], "C:\\pwsh.exe")
        self.assertIn("Bypass", argv)
        self.assertEqual(argv[-1], "-File")

    def test_windows_ignores_wsl_bash(self):
        with mock.patch.object(sc, "WIN", True), mock.patch.object(sc.os.path, "isfile", return_value=False), \
                mock.patch.object(sc.shutil, "which", return_value="C:\\Windows\\System32\\bash.exe"):
            self.assertIsNone(sc._which_bash())


class Arguments(Base):
    def setUp(self):
        super().setUp()
        write(self.dir, "a.sh", "# @nimbus.title A\n# @nimbus.arg1 {\"name\":\"city\",\"placeholder\":\"City\"}\n# @nimbus.arg2 {\"name\":\"day\",\"optional\":true}\n")
        self.s = self.reg.get("a")

    def test_required_missing(self):
        with self.assertRaises(sc.ScriptError) as cm:
            sc.bind_args(self.s, [])
        self.assertIn("City", str(cm.exception))

    def test_dict_from_the_ai(self):
        self.assertEqual(sc.bind_args(self.s, {"city": "Pune"}), ["Pune"])
        self.assertEqual(sc.bind_args(self.s, {"city": "Pune", "day": "Mon"}), ["Pune", "Mon"])

    def test_extra_words_fold_into_last(self):
        self.assertEqual(sc.bind_args(self.s, ["Pune", "next", "Monday"]), ["Pune", "next Monday"])


@unittest.skipUnless(POSIX and shutil.which("bash"), "needs bash on a POSIX system")
class Execute(Base):
    def test_toast_card_silent_clipboard(self):
        clip = []
        for out, check in (("toast", lambda: self.assertEqual(self.says(), ["first line"])),
                           ("card", lambda: self.assertIn("second", self.cards()[0]["text"])),
                           ("silent", lambda: self.assertEqual((self.says(), self.cards()), ([], []))),
                           ("clipboard", lambda: self.assertEqual(clip[-1], "first line\nsecond"))):
            self.events.clear()
            write(self.dir, "t.sh", f"#!/usr/bin/env bash\n# @nimbus.title T\n# @nimbus.output {out}\necho first line\necho second\n")
            os.utime(os.path.join(self.dir, "t.sh"), ns=(time.time_ns(), time.time_ns() + 10**9))
            sc.execute("t", [], self.emit, registry=self.reg, clip=lambda t: clip.append(t) or True)
            check()

    def test_failure_is_always_shown_even_when_silent(self):
        write(self.dir, "t.sh", "#!/usr/bin/env bash\n# @nimbus.title T\n# @nimbus.output silent\necho bad >&2\nexit 1\n")
        sc.execute("t", [], self.emit, registry=self.reg)
        self.assertIn("failed", self.says()[0])
        self.assertIn("bad", self.cards()[0]["text"])

    def test_confirm_mode_asks_and_no_means_no(self):
        marker = os.path.join(self.dir, "ran")
        write(self.dir, "t.sh", f"#!/usr/bin/env bash\n# @nimbus.title T\n# @nimbus.mode confirm\ntouch {marker}\n")
        asked = []
        with self.assertRaises(PermissionError):
            sc.execute("t", [], self.emit, confirm=lambda s: asked.append(s) or False, registry=self.reg)
        self.assertEqual(len(asked), 1)
        self.assertFalse(os.path.exists(marker))
        sc.execute("t", [], self.emit, confirm=lambda s: True, registry=self.reg)
        self.assertTrue(os.path.exists(marker))

    def test_confirm_header_flag_and_no_confirm_callback(self):
        write(self.dir, "t.sh", "#!/usr/bin/env bash\n# @nimbus.title T\n# @nimbus.confirm true\necho hi\n")
        with self.assertRaises(PermissionError):
            sc.execute("t", [], self.emit, registry=self.reg)

    def test_unknown_script_and_missing_arg(self):
        with self.assertRaises(sc.ScriptError):
            sc.execute("nope", [], self.emit, registry=self.reg)

    def test_dropped_script_runs_by_phrase_and_as_tool(self):
        write(self.dir, "hello-world.sh", "#!/usr/bin/env bash\n# @nimbus.title Hello world\n# @nimbus.argument1 {\"name\":\"who\"}\necho \"hello $1\"\n")
        action = sc.match("run hello world Ana", self.reg)[1]          # by voice
        sc.execute(action["name"], action["args"], self.emit, registry=self.reg)
        tool = [c for c in sc.catalog(self.reg) if c["name"] == "hello-world"][0]  # as a tool
        sc.execute(tool["name"], {"who": "Bo"}, self.emit, registry=self.reg)
        self.assertEqual(self.says(), ["hello Ana", "hello Bo"])


class Writing(Base):
    GOOD = ("FILENAME: copy-ip.sh\n#!/usr/bin/env bash\n# @nimbus.title Copy IP\n# @nimbus.description Copies the IP\n"
            "# @nimbus.aliases copy my ip\n# @nimbus.output clipboard\ncurl -s ifconfig.me\n")

    def test_parse_generated_forces_confirm(self):
        d = sc.parse_generated("```bash\n" + self.GOOD + "```")
        self.assertEqual(d.filename, "copy-ip.sh")
        self.assertTrue(d.script.confirm)
        self.assertIn("@nimbus.confirm true", d.source)
        self.assertTrue(d.source.startswith("#!/usr/bin/env bash"))

    def test_parse_generated_rejects_junk(self):
        for bad in ("no filename line\necho hi", "FILENAME: a.sh\n", "FILENAME: a.sh\necho no header\n",
                    "FILENAME: a.sh\n# @nimbus.title T\x00\n", "FILENAME: a.sh\n# @nimbus.title T\n# @nimbus.mode wild\n"):
            with self.assertRaises(sc.ScriptError, msg=bad):
                sc.parse_generated(bad)

    def test_filenames_cannot_escape_the_folder(self):
        self.assertEqual(sc.safe_filename("../../.bashrc"), "bashrc.sh")
        self.assertEqual(sc.safe_filename("..\\evil\\x.ps1"), "x.ps1")
        self.assertEqual(sc.safe_filename("/etc/cron.d/job.py"), "job.py")
        with self.assertRaises(sc.ScriptError):
            sc.safe_filename("///")

    def test_create_installs_only_after_yes(self):
        asked = []
        self.assertIsNone(sc.create_from_request("copy my ip", lambda p: self.GOOD, lambda s: asked.append(s) or False, self.reg))
        self.assertEqual(os.listdir(self.dir), [])
        self.assertIn("curl -s ifconfig.me", asked[0])          # the user sees the code
        path, said = sc.create_from_request("copy my ip", lambda p: self.GOOD, lambda s: True, self.reg)
        self.assertEqual(os.path.dirname(path), self.dir)
        self.assertIn("copy ip", said.lower())
        self.assertEqual([s.id for s in self.reg.refresh()], ["copy-ip"])
        if POSIX:
            self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)
        # a second install with the same name does not overwrite
        p2, _ = sc.create_from_request("copy my ip", lambda p: self.GOOD, lambda s: True, self.reg)
        self.assertNotEqual(p2, path)
        self.assertTrue(os.path.exists(path))

    def test_prompt_mentions_request_and_os(self):
        seen = []
        sc.create_from_request("rename shots", lambda p: seen.append(p) or self.GOOD, lambda s: False, self.reg)
        self.assertIn("rename shots", seen[0])
        self.assertIn(sc.os_label(), seen[0])

    def test_empty_request(self):
        with self.assertRaises(sc.ScriptError):
            sc.create_from_request("  ", lambda p: self.GOOD, lambda s: True, self.reg)

    def test_new_template_for_each_language(self):
        for lang in ("bash", "python", "node", "powershell", "py", "ps1"):
            p = sc.new_template(f"demo {lang}", lang, self.reg)
            s = sc.load_script(p)
            self.assertIsNotNone(s, lang)
            self.assertTrue(s.title.lower().startswith("demo"))
        with self.assertRaises(sc.ScriptError):
            sc.new_template("x", "cobol", self.reg)

    @unittest.skipUnless(POSIX, "file modes")
    def test_template_is_executable_and_new_name_does_not_clobber(self):
        a = sc.new_template("same", "bash", self.reg)
        b = sc.new_template("same", "bash", self.reg)
        self.assertNotEqual(a, b)
        if os.name != "nt":   # no execute bit on NTFS
            self.assertTrue(os.stat(a).st_mode & stat.S_IXUSR)


class Cli(Base):
    def test_new_list_path(self):
        with mock.patch.object(sc, "REGISTRY", self.reg):
            buf = io.StringIO()
            self.assertEqual(sc.main(["new", "hello", "--lang", "python"], buf), 0)
            self.assertTrue(buf.getvalue().strip().endswith("hello.py"))
            buf = io.StringIO()
            self.assertEqual(sc.main(["list"], buf), 0)
            self.assertIn("Hello", buf.getvalue())
            buf = io.StringIO()
            sc.main(["path"], buf)
            self.assertEqual(buf.getvalue().strip(), self.dir)
            self.assertEqual(sc.main(["new"], io.StringIO()), 2)

    def test_list_card_empty_and_errors(self):
        said, card = sc.list_card(self.reg)
        self.assertIn("No scripts yet", card["text"])
        write(self.dir, "bad.sh", "# @nimbus.title T\n# @nimbus.mode loud\n")
        self.assertIn("bad.sh", sc.list_card(self.reg)[1]["text"])


if __name__ == "__main__":
    unittest.main()
