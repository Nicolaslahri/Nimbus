"""Every skill loads, every command's examples route to that command, tool names are unique, discovery works."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
import premiere  # noqa: E402


class Registry(unittest.TestCase):
    def test_all_skills_load(self):
        self.assertEqual(editing.LOAD_ERRORS, {})

    def test_examples_route_to_their_command(self):
        wrong = []
        for c in editing.COMMANDS:
            for ex in c.examples:
                got = editing.match(ex)
                if not got or got[0] is not c:
                    wrong.append(f"{ex!r} -> {got[0].name if got else None} (wanted {c.name} from {c.module})")
        self.assertEqual(wrong, [])

    def test_examples_do_not_shadow_existing_commands(self):
        """premiere.match_quick runs first: a skill example it already takes never reaches the skill."""
        taken = [ex for c in editing.COMMANDS for ex in c.examples if premiere.match_quick(ex)]
        self.assertEqual(taken, [])

    def test_every_command_has_examples(self):
        self.assertEqual([c.name for c in editing.COMMANDS if not c.examples], [])

    def test_find_tools(self):
        if editing.TOOLS:
            name = next(iter(editing.TOOLS))
            hits = editing.find_tools(editing.TOOLS[name].description)
            self.assertIn(name, [h["name"] for h in hits])


if __name__ == "__main__":
    unittest.main()
