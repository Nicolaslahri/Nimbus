"""ProfilesPage wired to the daemon: inputs bind to ui.profile / ui.models, outputs become {cmd:"profile"} messages,
and the daemon half (profiles.page_view / edit_config / Manager.edit) round-trips what the page sends.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_settings_wiring_profiles
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.wiring_scene import HAVE_QT, WiredPage  # noqa: E402
import profiles  # noqa: E402

PROPS = ('property var profile: null; property var models: [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-haiku-5-5", "bolt", "Haiku 5.5"]]')


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Wiring(unittest.TestCase):
    def scene(self):
        return WiredPage("ProfilesPage", "profiles.js", PROPS)

    def test_attach_asks_for_the_profile_event_silently(self):
        s = self.scene()
        self.assertEqual(s.sent(), [{"cmd": "profile", "what": "list"}])
        self.assertTrue(s.get("loading"))          # nothing from the daemon yet
        self.assertFalse(s.get("connected"))

    def test_inputs_bind_to_the_profile_event_and_models(self):
        s = self.scene()
        defs = [{"id": "work", "name": "Work", "builtin": True, "model": None, "listening": None, "dnd": None,
                 "widgets": None, "hotkeys": None, "allowedActions": None, "accentShift": None},
                {"id": "gaming", "name": "Gaming", "builtin": True, "model": "claude-haiku-5-5", "listening": "ptt", "dnd": True,
                 "widgets": ["media"], "hotkeys": None, "allowedActions": None, "accentShift": None}]
        s.set("profile", {"id": "gaming", "auto": True, "defs": defs, "profiles": []})
        self.assertEqual([p["id"] for p in s.get("profiles")], ["work", "gaming"])
        self.assertEqual(s.get("active"), "gaming")
        self.assertTrue(s.get("autoSwitch"))
        self.assertFalse(s.get("loading"))
        self.assertTrue(s.get("connected"))
        self.assertEqual(s.get("models"), [{"value": "claude-sonnet-5-5", "label": "Sonnet 5.5"}, {"value": "claude-haiku-5-5", "label": "Haiku 5.5"}])
        s.set("profile", {"id": "work", "auto": False, "profiles": [{"id": "work", "name": "Work"}]})   # an older daemon: no defs
        self.assertEqual([p["id"] for p in s.get("profiles")], ["work"])
        self.assertFalse(s.get("autoSwitch"))

    def test_a_refusal_on_the_event_reaches_the_page(self):
        s = self.scene()
        s.set("profile", {"id": "work", "defs": [], "error": {"what": "delete", "error": "Built-in profiles can't be deleted"}})
        self.assertEqual(s.get("error")["error"], "Built-in profiles can't be deleted")

    def test_page_signals_become_daemon_commands(self):
        s = self.scene()
        s.fire("profile", "select", {"id": "gaming"})
        s.fire("profile", "save", {"id": "gaming", "profile": {"name": "Gaming", "dnd": True}})
        s.fire("profile", "duplicate", {"id": "gaming"})
        s.fire("profile", "delete", {"id": "mine"})
        s.fire("profile", "bogus", {})
        s.fire("autoToggled", True)
        sent = s.sent()[1:]
        self.assertEqual(sent, [
            {"cmd": "profile", "op": "select", "data": {"id": "gaming"}},
            {"cmd": "profile", "op": "save", "data": {"id": "gaming", "profile": {"name": "Gaming", "dnd": True}}},
            {"cmd": "profile", "op": "duplicate", "data": {"id": "gaming"}},
            {"cmd": "profile", "op": "delete", "data": {"id": "mine"}},
            {"cmd": "profile", "what": "auto", "on": True}])


class Daemon(unittest.TestCase):
    def test_page_view_marks_what_a_profile_sets(self):
        v = {p["id"]: p for p in profiles.page_view({})}
        self.assertEqual(set(v), {"work", "gaming", "streaming", "focus"})
        self.assertIsNone(v["work"]["model"])
        self.assertIsNone(v["work"]["widgets"])
        self.assertEqual(v["gaming"]["listening"], "ptt")
        self.assertIs(v["gaming"]["dnd"], True)
        self.assertEqual(v["gaming"]["widgets"], ["media", "system"])
        self.assertEqual(v["gaming"]["hotkeys"], ["toggle_bar"])
        self.assertTrue(v["gaming"]["builtin"])

    def test_save_new_custom_then_edit_and_delete(self):
        cfg = {}
        pc = profiles.edit_config(cfg, "save", {"id": "", "profile": {"name": "Editing", "model": "m1", "listening": "always", "dnd": False,
                                                                     "widgets": ["news"], "hotkeys": ["stop"], "allowedActions": ["files"]}})
        self.assertEqual(pc["custom"]["editing"], {"name": "Editing", "model": "m1", "voice": "always", "dnd": False,
                                                   "widgets": {"hide": ["news"]}, "hotkeys": {"stop": False}})
        cfg = {"profiles": pc}
        v = {p["id"]: p for p in profiles.page_view(cfg)}["editing"]
        self.assertEqual((v["model"], v["listening"], v["dnd"], v["widgets"], v["hotkeys"]), ("m1", "always", False, ["news"], ["stop"]))
        pc = profiles.edit_config(cfg, "save", {"id": "editing", "profile": {"name": "Editing", "model": None, "listening": None, "dnd": None,
                                                                            "widgets": None, "hotkeys": None}})
        self.assertEqual(pc["custom"]["editing"], {"name": "Editing"})
        pc = profiles.edit_config({"profiles": pc}, "delete", {"id": "editing"})
        self.assertNotIn("custom", pc)

    def test_builtin_edit_is_an_override_and_cannot_be_deleted(self):
        pc = profiles.edit_config({}, "save", {"id": "gaming", "profile": {"name": "Gaming", "model": "haiku", "listening": None, "dnd": None,
                                                                          "widgets": None, "hotkeys": None}})
        built = profiles.build_profiles({"profiles": pc})["gaming"]
        self.assertEqual(built["model"], "haiku")
        self.assertIsNone(built["voice"])       # cleared: the built-in's push-to-talk no longer applies
        self.assertIsNone(built["dnd"])
        self.assertEqual(built["deny"], ["@heavy", "@screen"])    # what the page does not control is kept
        with self.assertRaises(ValueError):
            profiles.edit_config({}, "delete", {"id": "gaming"})

    def test_duplicate_and_name_rules(self):
        pc = profiles.edit_config({}, "duplicate", {"id": "gaming"})
        self.assertEqual(list(pc["custom"]), ["gaming_copy"])
        self.assertEqual(pc["custom"]["gaming_copy"]["name"], "Gaming copy")
        self.assertEqual(profiles.build_profiles({"profiles": pc})["gaming_copy"]["voice"], "ptt")
        with self.assertRaises(ValueError):
            profiles.edit_config({}, "save", {"id": "gaming", "profile": {"name": "Focus"}})
        with self.assertRaises(ValueError):
            profiles.edit_config({}, "save", {"id": "", "profile": {"name": "  "}})
        # two "New profile" clicks give two profiles
        a = profiles.edit_config({}, "save", {"id": "", "profile": {"name": "New profile"}})
        b = profiles.edit_config({"profiles": a}, "save", {"id": "", "profile": {"name": "New profile"}})
        self.assertEqual(sorted(p["name"] for p in b["custom"].values()), ["New profile", "New profile 2"])

    def test_manager_edit_saves_announces_and_reports_refusals(self):
        store = {}
        d = tempfile.mkdtemp()
        m = profiles.Manager(load_cfg=lambda: dict(store), state_path=os.path.join(d, "s.json"), save_cfg=lambda k, v: store.__setitem__(k, v))
        events = []
        m.effects = profiles.Effects(emit=lambda ev, data: events.append((ev, data)))
        m.edit("save", {"id": "", "profile": {"name": "Editing", "dnd": True}})
        self.assertIn("editing", store["profiles"]["custom"])
        ev, data = events[-1]
        self.assertEqual(ev, "profile")
        self.assertIn("editing", [p["id"] for p in data["defs"]])
        self.assertNotIn("error", data)
        m.edit("select", {"id": "editing"})
        self.assertEqual(events[-1][1]["id"], "editing")
        m.edit("delete", {"id": "gaming"})
        self.assertEqual(events[-1][1]["error"], {"what": "delete", "error": "Built-in profiles can't be deleted"})
        m.edit("delete", {"id": "editing"})              # deleting the profile in use falls back to the default
        self.assertEqual(events[-1][1]["id"], "work")
        events.clear()
        self.assertEqual(m.command({"what": "list"}), {})   # silent refresh for the page
        self.assertEqual(events[-1][0], "profile")


if __name__ == "__main__":
    unittest.main()
