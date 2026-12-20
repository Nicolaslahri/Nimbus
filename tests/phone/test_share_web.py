"""The phone pages for share and quick actions: their node logic tests, and that the JS tables match the PC's."""
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")


def slurp(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


sys.path.insert(0, ROOT)
from phone import quick_actions as qa  # noqa: E402
from phone import share  # noqa: E402

NODE = shutil.which("node")


def js(expr):
    code = ("const Q=await import('./phone/web/quick.js');const S=await import('./phone/web/share.js');"
            "console.log(JSON.stringify(%s))" % expr)
    p = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise AssertionError(p.stderr)
    return json.loads(p.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Web(unittest.TestCase):
    def test_logic_tests_pass(self):
        p = subprocess.run([NODE, os.path.join(HERE, "quick_share_logic.mjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("passed", p.stdout)

    def test_actions_table_matches_the_pc(self):
        got = js("{a:S.ACTIONS,s:S.SUGGEST}")
        self.assertEqual(got["a"], share.ACTIONS)
        self.assertEqual(got["s"], share.SUGGEST)

    def test_quick_tables_match_the_pc(self):
        got = js("{d:Q.DEFAULTS,h:Q.HUES,i:Q.ICON_NAMES,m:Q.MAX_ACTIONS,l:Q.LIMITS}")
        self.assertEqual(got["d"], qa.DEFAULTS)
        self.assertEqual(got["h"], qa.HUES)
        self.assertEqual(got["i"], qa.ICONS)
        self.assertEqual(got["m"], qa.MAX_ACTIONS)
        self.assertEqual(got["l"], {"label": qa.MAX_LABEL, "prompt": qa.MAX_PROMPT})

    def test_limits_match_the_pc(self):
        got = js("S.LIMITS")
        self.assertEqual(got["files"], share.MAX_FILES)
        self.assertEqual(got["file"], share.MAX_FILE_BYTES)
        self.assertEqual(got["text"], share.MAX_TEXT_CHARS)
        self.assertEqual(got["total"] + 2 * 1024 * 1024, share.MAX_REQUEST_BYTES)   # headroom for the form framing
        self.assertEqual(share.ACCEPT, js("S.ACCEPT.split(',')"))

    def test_every_icon_the_actions_use_is_drawn(self):
        names = set(js("Object.keys(Q.EXTRA_ICONS)"))
        shell = {"bolt", "bell", "link", "mic", "download", "info", "add", "check", "close", "back", "trash", "share", "chevron", "refresh"}
        for a in share.ACTIONS.values():
            self.assertIn(a["icon"], names | shell, a)
        for n in qa.ICONS:
            self.assertIn(n, names | shell, n)


class Files(unittest.TestCase):
    def test_no_inline_styles_or_html_injection_in_the_pages(self):
        web = os.path.join(ROOT, "phone", "web")
        for name in ("share.js", "quick.js", "share-sw.js"):
            src = slurp(os.path.join(web, name))
            self.assertNotIn("innerHTML", src, name)          # the shell's CSP has no inline styles; and text goes in text nodes
            self.assertNotIn("insertAdjacentHTML", src, name)
            self.assertNotIn('setAttribute("style"', src, name)
            self.assertNotIn("eval(", src, name)

    def test_css_uses_tokens_not_new_hues(self):
        import re
        css = slurp(os.path.join(ROOT, "phone", "web", "quick.css"))
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", css), [])


if __name__ == "__main__":
    unittest.main()
