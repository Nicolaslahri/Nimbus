"""Onboarding error codes (nimbus_onboarding.errors) and their user-facing copy (OnboardingWizard/Copy.qml).

No OS calls. Copy.qml is read as text and parsed, so the lint runs on Linux CI without Qt.
"""
import json
import re
import sys
import unittest
from tests.winpaths import file_url
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nimbus_onboarding import errors  # noqa: E402

FIX = json.loads((ROOT / "tests" / "fixtures" / "onboarding" / "errors.json").read_text(encoding="utf-8"))
COPY = (ROOT / "shell" / "ui" / "OnboardingWizard" / "Copy.qml").read_text(encoding="utf-8")

EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿←-⇿️‍]")


def block(name: str) -> str:
    """The text of `readonly property var <name>: ({ ... })` in Copy.qml, found by brace matching."""
    m = re.search(r"readonly property var %s: \(\{" % re.escape(name), COPY)
    assert m, name
    i, depth = m.end() - 1, 0
    for j in range(i, len(COPY)):
        if COPY[j] == "{":
            depth += 1
        elif COPY[j] == "}":
            depth -= 1
            if depth == 0:
                return COPY[i:j + 1]
    raise AssertionError("unbalanced " + name)


def entries(name: str) -> dict:
    """{key: {field: value}} for a block whose entries look like  "key": { field: qsTr("..."), field: "raw", ... }"""
    text = block(name)
    out = {}
    for m in re.finditer(r'"(\w+)":\s*\{(.*?)\n\s{8}\}|"(\w+)":\s*\{([^{}]*)\}', text, re.S):
        key = m.group(1) or m.group(3)
        body = m.group(2) or m.group(4)
        fields = {}
        for f in re.finditer(r'(\w+):\s*(?:qsTr\("((?:[^"\\]|\\.)*)"\)|"((?:[^"\\]|\\.)*)")', body):
            fields[f.group(1)] = f.group(2) if f.group(2) is not None else f.group(3)
        out[key] = fields
    return out


ERRORS = entries("errors")
EMPTY = entries("empty")
STEPS = entries("steps")


def all_strings():
    return [m.group(1) for m in re.finditer(r'qsTr\("((?:[^"\\]|\\.)*)"\)', COPY)]


class CodeList(unittest.TestCase):
    def test_fixture_list_matches_errors_py(self):
        self.assertEqual(sorted(FIX["codes"]), sorted(errors.CODES))
        self.assertEqual(len(set(errors.CODES)), len(errors.CODES))

    def test_required_codes_from_the_plan(self):
        for c in ("no_claude", "signin_failed", "signin_timeout", "key_invalid", "key_forbidden", "no_network",
                  "rate_limited", "server_unreachable", "model_missing", "mic_denied", "mic_none", "mic_busy",
                  "voice_engine_failed", "model_download_failed", "no_gpu_cpu_fallback", "hotkey_conflict",
                  "hotkey_register_failed", "uinput_missing", "ydotool_missing", "screen_denied", "bridge_port_busy",
                  "pair_expired", "ext_not_connected", "premiere_missing", "premiere_install_failed",
                  "tts_unavailable", "daemon_down", "unknown"):
            self.assertIn(c, errors.CODES)


class Classify(unittest.TestCase):
    def test_cases(self):
        for case in FIX["cases"]:
            with self.subTest(input=case["input"], ctx=case["ctx"]):
                self.assertEqual(errors.classify(case["input"], case["ctx"]), case["code"])

    def test_every_code_has_a_case_that_reaches_it(self):
        reached = {c["code"] for c in FIX["cases"]}
        self.assertEqual(set(errors.CODES) - reached, set())

    def test_exception_types(self):
        import socket
        self.assertEqual(errors.classify(socket.gaierror(-2, "Name or service not known")), "no_network")
        self.assertEqual(errors.classify(ConnectionRefusedError(111, "Connection refused"), {"source": "local"}), "server_unreachable")
        self.assertEqual(errors.classify(ConnectionRefusedError(111, "Connection refused"), {"source": "daemon"}), "daemon_down")
        self.assertEqual(errors.classify(OSError(98, "Address already in use")), "bridge_port_busy")
        self.assertEqual(errors.classify(OSError(98, "Address already in use"), {"source": "hotkey"}), "hotkey_conflict")
        self.assertEqual(errors.classify(FileNotFoundError(2, "No such file", "claude")), "no_claude")
        self.assertEqual(errors.classify(FileNotFoundError(2, "No such file", "/usr/bin/ydotool")), "ydotool_missing")
        self.assertEqual(errors.classify(PermissionError(13, "Permission denied", "/dev/uinput")), "uinput_missing")
        self.assertEqual(errors.classify(PermissionError(13, "Permission denied"), {"source": "mic"}), "mic_denied")
        self.assertEqual(errors.classify(TimeoutError("timed out"), {"source": "signin"}), "signin_timeout")
        self.assertEqual(errors.classify(TimeoutError("timed out"), {"url": "http://localhost:8080"}), "server_unreachable")
        self.assertEqual(errors.classify(TimeoutError("timed out"), {"url": "https://api.anthropic.com"}), "no_network")

    def test_http_status_from_attributes(self):
        class E(Exception):
            def __init__(self, status):
                super().__init__("request failed")
                self.status_code = status
        self.assertEqual(errors.classify(E(401)), "key_invalid")
        self.assertEqual(errors.classify(E(401), {"source": "signin"}), "signin_failed")
        self.assertEqual(errors.classify(E(403)), "key_forbidden")
        self.assertEqual(errors.classify(E(429)), "rate_limited")
        self.assertEqual(errors.classify(E(502)), "server_unreachable")
        self.assertEqual(errors.classify(E(200), {"status": 429}), "rate_limited")
        self.assertEqual(errors.classify("failed", {"status": "401"}), "key_invalid")

    def test_dict_and_bytes_input(self):
        self.assertEqual(errors.classify({"error": "Address already in use"}), "bridge_port_busy")
        self.assertEqual(errors.classify(b"claude: command not found"), "no_claude")

    def test_unknown_never_raises_on_garbage(self):
        class Evil:
            def __str__(self):
                raise RuntimeError("no str for you")
            __repr__ = __str__

        class EvilExc(Exception):
            def __str__(self):
                raise RuntimeError("boom")

        junk = [None, 0, 1.5, True, [], {}, [None], (1, 2), b"\xff\xfe\x00", "\x00\x01\x02", "x" * 200000,
                {"a": {"b": None}}, object(), float("nan"), -1, Evil(), EvilExc(), [Evil()], {"k": Evil()},
                "\ud800", "\U0001F600" * 50, "%s %d {}", "\\", "'" * 1000]
        ctxs = [None, {}, "not a dict", 7, {"source": None}, {"status": "abc"}, {"errno": "x"}, {"url": 5}, {"secrets": None},
                {"secrets": [None, 1, "ab"]}, {"code": 5}, {"code": ["unknown"]}]
        for x in junk:
            for c in ctxs:
                with self.subTest(x=repr(type(x)), ctx=c):
                    out = errors.classify(x, c)
                    self.assertIn(out, errors.CODES)
                    ev = errors.describe(x, c)
                    self.assertIn(ev["code"], errors.CODES)
                    self.assertIsInstance(ev["detail"], str)

    def test_garbage_text_is_unknown(self):
        for t in (None, "", "   ", "\x00", "ok", "asdf qwer", 12345):
            self.assertEqual(errors.classify(t), "unknown", t)


class Secrets(unittest.TestCase):
    def test_stripped_from_sanitize(self):
        for case in FIX["secrets"]:
            with self.subTest(case["input"]):
                out = errors.sanitize(case["input"], case.get("secrets", ()))
                for bad in case["forbidden"]:
                    self.assertNotIn(bad, out)

    def test_stripped_from_describe(self):
        for case in FIX["secrets"]:
            with self.subTest(case["input"]):
                ev = errors.describe(case["input"], {"secrets": case.get("secrets", [])})
                for bad in case["forbidden"]:
                    self.assertNotIn(bad, ev["detail"])
                self.assertIn(ev["code"], errors.CODES)

    def test_stripped_from_exception_text(self):
        key = "sk-ant-api03-ZZZZ1111yyyy2222XXXX"
        ev = errors.describe(RuntimeError("HTTP 401 for key " + key), {})
        self.assertNotIn(key, ev["detail"])
        self.assertEqual(ev["code"], "key_invalid")

    def test_cause_chain_is_covered_too(self):
        key = "sk-live-abcdefghijklmnop123456"
        try:
            try:
                raise ValueError("bad key " + key)
            except ValueError as e:
                raise RuntimeError("request failed") from e
        except RuntimeError as exc:
            ev = errors.describe(exc)
        self.assertNotIn(key, ev["detail"])

    def test_ordinary_text_survives(self):
        for s in FIX["keep"]:
            self.assertEqual(errors.sanitize(s), s)

    def test_detail_is_short_and_single_line(self):
        out = errors.sanitize("line one\n\nline two\t" + "word " * 500)
        self.assertLessEqual(len(out), errors.MAX_DETAIL)
        self.assertNotIn("\n", out)
        self.assertEqual(errors.sanitize(None), "None")
        self.assertEqual(errors.sanitize(""), "")


class CopyCoverage(unittest.TestCase):
    def test_parser_found_everything(self):
        self.assertGreaterEqual(len(ERRORS), 28)
        self.assertGreaterEqual(len(EMPTY), 6)

    def test_every_code_has_a_copy_entry_and_nothing_extra(self):
        self.assertEqual(sorted(ERRORS), sorted(FIX["codes"]))

    def test_entry_fields(self):
        for code, e in ERRORS.items():
            with self.subTest(code):
                for f in ("title", "body", "fixLabel", "fixCommand", "detailsHint", "icon", "tone"):
                    self.assertTrue(e.get(f), "%s.%s missing" % (code, f))
                self.assertIn(e["tone"], ("danger", "caution"))

    def test_fix_commands_use_the_known_vocabulary(self):
        verbs = {"retry", "signin", "local_scan", "pair_rotate", "restart_daemon", "dismiss", "skip"}
        with_arg = {"setup_fix", "wizard", "perm_open_settings", "rescan", "open_url", "tts_set", "tips_set"}
        for src in (ERRORS, EMPTY):
            for code, e in src.items():
                cmd = e.get("fixCommand") or e.get("command")
                with self.subTest(code):
                    verb = cmd.split(":", 1)[0]
                    if ":" in cmd:
                        self.assertIn(verb, with_arg, cmd)
                    else:
                        self.assertIn(cmd, verbs)

    def test_setup_fix_targets_are_check_ids_from_the_plan(self):
        checks = {"brain", "claude_cli", "mic", "voice_engine", "hotkeys", "input_control", "screen_capture",
                  "talkback", "browser", "premiere", "local_servers"}
        for code, e in ERRORS.items():
            if e["fixCommand"].startswith("setup_fix:"):
                self.assertIn(e["fixCommand"].split(":", 1)[1], checks, code)

    def test_wizard_targets_are_real_steps(self):
        for src in (ERRORS, EMPTY):
            for code, e in src.items():
                cmd = e.get("fixCommand") or e.get("command")
                if cmd.startswith("wizard:"):
                    self.assertIn(cmd.split(":", 1)[1], FIX["setup_steps"], code)

    def test_empty_states_defined(self):
        self.assertEqual(sorted(EMPTY), sorted(FIX["empty_states"]))
        for k, e in EMPTY.items():
            for f in ("icon", "title", "help", "action", "command"):
                self.assertTrue(e.get(f), "%s.%s" % (k, f))

    def test_steps_defined(self):
        for s in FIX["setup_steps"]:
            self.assertIn(s, STEPS)
            for f in ("icon", "title", "short", "reason"):
                self.assertTrue(STEPS[s].get(f), "%s.%s" % (s, f))


class CopyLint(unittest.TestCase):
    def test_no_exclamation_no_emoji_no_markup(self):
        for s in all_strings():
            with self.subTest(s):
                self.assertNotIn("!", s)
                self.assertIsNone(EMOJI.search(s))
                self.assertNotIn("<", s)
                self.assertNotIn("`", s)

    def test_sentence_case_titles(self):
        for code, e in ERRORS.items():
            t = e["title"]
            with self.subTest(code):
                self.assertTrue(t[0].isupper(), t)
                self.assertFalse(t.endswith("."), t)
                self.assertLessEqual(len(t.split()), 8, t)
                # sentence case: no Title Case Words after the first, except names
                for w in t.split()[1:]:
                    if w in ("Claude", "Nimbus", "Premiere", "Pro", "Code"):
                        continue
                    self.assertFalse(w[0].isupper() and w.lower() != w and not w.isupper(), t)

    def test_body_is_one_short_sentence(self):
        for code, e in ERRORS.items():
            b = e["body"]
            with self.subTest(code):
                self.assertTrue(b.endswith("."), b)
                self.assertEqual(len(re.findall(r"[.?](?:\s|$)", b)), 1, "more than one sentence: " + b)
                self.assertLessEqual(len(b.split()), 24, b)
                self.assertGreaterEqual(len(b.split()), 4, b)

    def test_body_has_no_terminal_commands(self):
        for code, e in ERRORS.items():
            b = e["body"]
            with self.subTest(code):
                for bad in ("sudo ", "pip ", "apt ", "pacman ", "chmod", "usermod", " $", "~/", "--", "&&", "|"):
                    self.assertNotIn(bad, b)

    def test_fix_labels_name_one_action(self):
        for code, e in ERRORS.items():
            f = e["fixLabel"]
            with self.subTest(code):
                self.assertLessEqual(len(f.split()), 4, f)
                self.assertFalse(f.endswith("."), f)
                self.assertNotIn(" and ", f)
                self.assertNotIn(" or ", f)

    def test_second_person_not_first(self):
        for s in all_strings():
            with self.subTest(s):
                self.assertIsNone(re.search(r"\b(we|our|us)\b", s, re.I), s)

    def test_help_lines_are_one_sentence(self):
        for k, e in EMPTY.items():
            with self.subTest(k):
                self.assertEqual(len(re.findall(r"[.?](?:\s|$)", e["help"])), 1, e["help"])
                self.assertLessEqual(len(e["help"].split()), 24)

    def test_required_setup_strings_verbatim(self):
        self.assertIn('qsTr("Nimbus can\'t answer yet. Fix the brain.")', COPY)
        self.assertIn("Something stopped working since the update: %1.", COPY)
        for w in ("Ready", "Needs attention", "Skipped", "Not applicable", "Run full setup again", "Copy diagnostics"):
            self.assertIn('qsTr("%s")' % w, COPY)

    def test_qml_redact_mirrors_python_patterns(self):
        # Copy.redact is the last line of defence in the UI. It must name the same families sanitize() strips.
        for fragment in ("sk-", "AIza", "bearer", "x-api-key", "pairing", "[?&]"):
            self.assertIn(fragment, COPY, fragment)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(__import__("importlib").util.find_spec("PySide6"), "PySide6 not installed")
class QmlSmoke(unittest.TestCase):
    """Load the Setup page, ErrorPanel, EmptyHint and RepairCard offscreen with sample data; no window, no daemon."""

    def test_surfaces_load_and_read_copy(self):
        import os
        import tempfile
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
        from PySide6.QtCore import QObject, QTimer, QUrl, QEventLoop
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView

        app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        ui = file_url(ROOT / "shell" / "ui")
        host = """
import QtQuick
import "%s"
import "%s"
Item {
    width: 700; height: 1400
    SetupPage { id: page; objectName: "page"; width: 640
        ob: ({version: 1, phase: "done", steps: [
            {id: "brain", status: "todo", required: true, applies: true},
            {id: "mic", status: "ok", msg: "Using Blue Yeti.", applies: true},
            {id: "hotkey", status: "fail", code: "hotkey_conflict", applies: true},
            {id: "premiere", status: "na", applies: false}]})
        providerName: "Claude" }
    RepairCard { id: repair; objectName: "repair"; y: 800; width: 640; repair: ["mic", {id: "hotkey"}] }
    ErrorPanel { id: panel; objectName: "panel"; y: 950; width: 600; code: "key_invalid"; detail: "401 x-api-key: sk-ant-api03-SECRETSECRET0123" }
    EmptyHint { id: hint; objectName: "hint"; y: 1150; width: 400; kind: "no_servers" }
}
""" % (file_url(ROOT / "shell" / "ui" / "OnboardingWizard"), ui)  # ui last: RepairCard lives in shell/ui, not in OnboardingWizard
        with tempfile.NamedTemporaryFile("w", suffix=".qml", delete=False) as f:
            f.write(host)
            path = f.name
        try:
            view = QQuickView()
            msgs = []
            view.engine().warnings.connect(lambda ws: msgs.extend(w.toString() for w in ws))
            view.setSource(QUrl.fromLocalFile(path))
            self.assertEqual(view.status(), QQuickView.Status.Ready, [e.toString() for e in view.errors()])
            loop = QEventLoop()
            QTimer.singleShot(150, loop.quit)
            loop.exec()
            root = view.rootObject()
            find = lambda n: root.findChild(QObject, n)
            page = find("page")
            self.assertTrue(page.property("brainBroken"))
            rows = page.property("rows").toVariant() if hasattr(page.property("rows"), "toVariant") else page.property("rows")
            self.assertEqual([r["id"] for r in rows], ["brain", "mic", "hotkey", "premiere"])
            self.assertEqual(rows[2]["reason"], "Another app already uses this key combination.")
            diag = page.property("diagnosticsText")
            self.assertIn("hotkey: fail (hotkey_conflict)", diag)
            self.assertNotIn("sk-", diag)
            self.assertEqual(find("repair").property("message"),
                             "Something stopped working since the update: the microphone and the shortcut.")
            self.assertNotIn("SECRETSECRET", find("panel").property("safeDetail"))
            self.assertEqual(find("hint").property("titleShown"), "No servers found")
            bad = [m for m in msgs if "ReferenceError" in m or "TypeError" in m or "is not a type" in m]
            self.assertEqual(bad, [])
        finally:
            os.unlink(path)
