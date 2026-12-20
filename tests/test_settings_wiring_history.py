"""HistoryPage wired to the daemon: rows and settings bind to ui.history, search / export / clear / run again become
{cmd:"history"} messages.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_settings_wiring_history
"""
import unittest

from tests.wiring_scene import HAVE_QT, WiredPage, plain

PROPS = 'property var history: ({items: [], total: 0, privacy: "full", days: 90}); property string historyNote: ""'
ITEMS = [{"id": 7, "at": 1766200000, "when": "today", "request": "open the browser", "result": "done", "said": "Opened", "mode": "drive", "steps": ["open firefox"]},
         {"id": 6, "at": 1766100000, "when": "yesterday", "request": "play music", "result": "done", "said": "", "mode": "drive", "steps": []}]


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Wiring(unittest.TestCase):
    def scene(self, extra=""):
        return WiredPage("HistoryPage", "history.js", PROPS, extra)

    def test_attach_requests_the_list(self):
        s = self.scene()
        self.assertEqual(s.sent(), [{"cmd": "history", "what": "list", "q": ""}])
        self.assertTrue(s.get("loading"))

    def test_inputs_follow_the_history_event(self):
        s = self.scene()
        s.set("history", {"items": ITEMS, "q": "", "total": 120, "privacy": "requests", "days": 30})
        self.assertEqual([e["id"] for e in s.get("entries")], [7, 6])
        self.assertEqual(s.get("privacy"), "requests")
        self.assertEqual(s.get("days"), 30)
        self.assertEqual(s.get("total"), 120)
        self.assertFalse(s.get("loading"))
        self.assertEqual(s.get("count"), 2)

    def test_note_and_error_come_from_the_event(self):
        s = self.scene()
        s.set("historyNote", "Saved /home/x/Downloads/nimbus-history.json")
        self.assertEqual(s.get("note"), "Saved /home/x/Downloads/nimbus-history.json")
        s.set("history", {"items": [], "q": "", "total": 0, "privacy": "full", "days": 0, "error": "disk full"})
        self.assertEqual(s.get("error"), "disk full")
        self.assertEqual(s.get("note"), "")

    def test_outputs_become_daemon_commands(self):
        s = self.scene()
        s.set("history", {"items": ITEMS, "q": "", "total": 2, "privacy": "full", "days": 0})
        s.fire("history", "search", {"query": "  browser "})
        s.fire("history", "export", {"format": "csv", "query": "browser"})
        s.fire("history", "export", {"format": "md", "query": ""})
        s.fire("history", "export", {"format": "weird", "query": ""})
        s.fire("history", "clear", {})
        self.assertTrue(s.get("loading"))          # waiting for the daemon's answer
        self.assertEqual(s.sent()[1:], [
            {"cmd": "history", "what": "list", "q": "browser"},
            {"cmd": "history", "what": "export", "format": "csv", "q": "browser"},
            {"cmd": "history", "what": "export", "format": "md", "q": ""},
            {"cmd": "history", "what": "export", "format": "json", "q": ""},
            {"cmd": "history", "what": "clear"}])

    def test_run_again_sends_the_request_and_copy_goes_to_the_clipboard(self):
        s = self.scene()
        s.set("history", {"items": ITEMS, "q": "", "total": 2, "privacy": "full", "days": 0})
        s.fire("history", "run_again", {"id": "6"})
        s.fire("history", "run_again", {"id": "999"})
        s.fire("copied", "hello")
        self.assertEqual(s.extra(), [["send", "play music"], ["copy", "hello"]])

    def test_retention_and_privacy_mode_become_the_set_command(self):
        s = self.scene()
        s.fire("history", "set", {"privacy": "off"})
        s.fire("history", "set", {"days": 30})
        s.fire("history", "set", {"days": 0})
        s.fire("history", "set", {"privacy": "bogus", "days": -5})        # bad values never reach the daemon
        self.assertEqual(s.sent()[1:], [
            {"cmd": "history", "what": "set", "q": "", "privacy": "off"},
            {"cmd": "history", "what": "set", "q": "", "days": 30},
            {"cmd": "history", "what": "set", "q": "", "days": 0},
            {"cmd": "history", "what": "set", "q": ""}])

    def test_daemon_set_command_keeps_the_choice(self):
        import task_history
        self.assertEqual(task_history.valid_setting("requests", 30), {"history_privacy": "requests", "history_days": 30})
        self.assertEqual(task_history.valid_setting("off", 0), {"history_privacy": "off", "history_days": 0})
        self.assertEqual(task_history.valid_setting("bogus", -1), {})

    def test_open_settings_uses_the_navigator_when_given(self):
        s = self.scene()
        s.fire("openSettings", "privacy")
        self.assertEqual(s.extra(), [["open", "privacy"]])
        n = WiredPage("HistoryPage", "history.js", PROPS + '; property var nav: []', ", function (id) { ui.nav = ui.nav.concat([id]) }")
        n.fire("openSettings", "privacy")
        self.assertEqual(plain(n.ui.property("nav")), ["privacy"])
        self.assertEqual(n.extra(), [])


if __name__ == "__main__":
    unittest.main()
