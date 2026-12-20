"""The docs must match the code: the generated command reference, the README's links, flags and config keys."""
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
README = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()


class CommandReference(unittest.TestCase):
    def test_commands_md_is_current(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gen_commands.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_every_quick_rule_is_documented(self):
        import quick
        import tools.gen_commands as g
        self.assertEqual(set(g.rule_names()), set(g.QUICK_DOCS))

    def test_calendar_is_not_a_conversion(self):
        import quick
        self.assertEqual(quick.match("add dentist to my calendar tomorrow")[1]["do"], "add_event")
        self.assertEqual(quick.match("a mile in km")[1]["do"], "convert")
        self.assertEqual(quick.match("convert an hour to minutes")[1]["do"], "convert")


class Readme(unittest.TestCase):
    def test_local_links_and_images_exist(self):
        for target in re.findall(r"(?:src=\"|\]\()((?!https?:|#|mailto:)[^\")\s]+)", README):
            self.assertTrue(os.path.exists(os.path.join(ROOT, target.split("#")[0])), target)

    def test_install_flags_exist(self):
        script = open(os.path.join(ROOT, "install.sh"), encoding="utf-8").read()
        for flag in re.findall(r"`(--[a-z-]+)", re.split(r"\n## (?:Brains|Everything it does)", README.split("## Install")[1])[0]):
            self.assertIn(flag, script, flag)

    def test_documented_config_keys_are_read_by_the_code(self):
        code = "".join(open(os.path.join(ROOT, f), encoding="utf-8").read()
                       for f in ("nimbusd.py", "quick.py", "updater.py", "integrations.py"))
        table = README.split("### Config options")[1].split("Environment variables")[0]
        for key in re.findall(r"^\| `([a-z_]+)`", table, re.M):
            self.assertRegex(code, r"[\"']" + key + r"[\"']", key)

    def test_documented_env_vars_are_read_by_the_code(self):
        code = "".join(open(os.path.join(ROOT, f), encoding="utf-8").read()
                       for f in ("nimbusd.py", "video.py", "voice/listen.py", "windows/bar.py"))
        env = README.split("Environment variables")[1].split("## ")[0]
        for var in re.findall(r"`(NIMBUS_[A-Z_]+)", env):
            self.assertIn(var, code, var)

    def test_commands_reference_is_linked(self):
        self.assertIn("docs/COMMANDS.md", README)


if __name__ == "__main__":
    unittest.main()
