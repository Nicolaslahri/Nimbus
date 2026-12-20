"""winfix-r2:quoting - every PowerShell single-quoted literal survives ASCII and typographic apostrophes."""
import base64
import os
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "windows")]
import setup_checks  # noqa: E402
import win_bar_support  # noqa: E402
import win_files  # noqa: E402
import win_ps  # noqa: E402

QUOTES = "'\u2018\u2019\u201a\u201b"


def ps_parse_literal(text: str, start: int = 0):
    """Read one PowerShell single-quoted literal like the tokenizer: any quote char ends it unless doubled.
    Returns (value, index_after)."""
    assert text[start] in QUOTES or text[start] == "'"
    i, out = start + 1, []
    while i < len(text):
        c = text[i]
        if c in QUOTES:
            if i + 1 < len(text) and text[i + 1] in QUOTES:
                out.append(c)  # doubled quote = one literal quote
                i += 2
                continue
            return "".join(out), i + 1
        out.append(c)
        i += 1
    raise AssertionError("unterminated literal")


NASTY = ["it's", "O\u2019Brien", "\u2018x\u2019", "a\u201ab\u201bc", "'; Remove-Item C:\\ -Recurse; '",
         "\u2019; calc; \u2019", "''", "\u2019\u2019", "$env:X `n \"q\"", "C:\\Users\\O\u2019Neil\\AppData", "", "'", "\u201b"]


class PsQuote(unittest.TestCase):
    def test_nasty_roundtrip(self):
        for s in NASTY:
            q = win_ps.ps_quote(s)
            v, end = ps_parse_literal(q)
            self.assertEqual((v, end), (s, len(q)), s)

    def test_random_roundtrip(self):
        rnd = random.Random(7)
        alphabet = QUOTES + "ab $;`\"\\\u00e9\u4e2d"
        for _ in range(2000):
            s = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 12)))
            q = win_ps.ps_quote(s)
            self.assertEqual(ps_parse_literal(q), (s, len(q)))

    def test_old_helper_would_fail(self):
        old = "'" + "O\u2019Brien".replace("'", "''") + "'"
        self.assertNotEqual(ps_parse_literal(old)[0], "O\u2019Brien")

    def test_call_sites_share_helper(self):
        self.assertEqual(win_files._ps_quote("a\u2019b"), win_ps.ps_quote("a\u2019b"))
        self.assertEqual(win_bar_support._ps_quote("a\u2018b"), win_ps.ps_quote("a\u2018b"))

    def test_shortcut_script_curly_profile(self):
        lnk = Path("C:/Users/O\u2019Brien/AppData/Roaming/Startup/Nimbus.lnk")
        script = win_bar_support.shortcut_script(lnk, "C:\\O\u2019B\\pythonw.exe", "'a'", "C:\\O\u2018B", "C:\\i\u201bc.ico")
        i = script.index("CreateShortcut(") + len("CreateShortcut(")
        v, _ = ps_parse_literal(script, i)
        self.assertEqual(v, str(lnk))
        for field, want in (("TargetPath", "C:\\O\u2019B\\pythonw.exe"), ("WorkingDirectory", "C:\\O\u2018B"),
                            ("IconLocation", "C:\\i\u201bc.ico")):
            j = script.index("$s." + field + " = ") + len("$s." + field + " = ")
            self.assertEqual(ps_parse_literal(script, j)[0], want)

    def test_signin_argv_curly_path(self):
        have = "C:\\Users\\O\u2019Brien\\.local\\bin\\claude.exe"
        argv = setup_checks.signin_argv(have)
        script = base64.b64decode(argv[-1]).decode("utf-16-le")
        j = script.index("& ") + 2
        self.assertEqual(ps_parse_literal(script, j)[0], have)

    def test_win_pick_title_quoted(self):
        # the dialog scripts are built from ps_quote(title); same helper, so a curly title cannot escape
        t = "Pick O\u2019Brien's folder"
        v, end = ps_parse_literal(win_files._ps_quote(t))
        self.assertEqual(v, t)


if __name__ == "__main__":
    unittest.main()
