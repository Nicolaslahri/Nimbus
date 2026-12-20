"""Round 21: a key box that records must see chords that are live Nimbus hotkeys (Ctrl+Alt+S = Stop)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows")) if _p not in _sys.path]  # noqa: E402,E702
import json
import types
import unittest
from unittest import mock

import hotkeys

ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))


def read(rel):
    with open(_os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class BarPause(unittest.TestCase):
    def test_hotkeys_record_goes_to_the_pause_hook_and_is_not_forwarded(self):
        import bar
        calls = []
        sent = []
        fake = types.SimpleNamespace(user32=object(), nimbusd=types.SimpleNamespace(write=sent.append), client=mock.Mock())
        with mock.patch.object(bar, "_hk_pause", [calls.append]):
            for on in (True, False):
                self.assertTrue(bar.Bridge.handle_hotkey_cmd(fake, {"cmd": "hotkeys_record", "on": on}))
        self.assertEqual(calls, [True, False])
        self.assertEqual(sent, [])

    def test_send_routes_the_command_to_the_bar_not_the_daemon(self):
        import bar
        sent, seen = [], []
        fake = types.SimpleNamespace(nimbusd=types.SimpleNamespace(write=sent.append))
        fake.handle_hotkey_cmd = lambda msg: seen.append(msg) or True
        bar.Bridge.send(fake, json.dumps({"cmd": "hotkeys_record", "on": True}))
        self.assertEqual(seen, [{"cmd": "hotkeys_record", "on": True}])
        self.assertEqual(sent, [])

    def test_bar_unregisters_and_registers_again(self):
        src = read("windows/bar.py")
        i = src.index("def pause_hotkeys(on: bool)")
        body = src[i:i + 1500]
        self.assertIn("backend.release()", body)            # every Nimbus chord given back while recording
        self.assertIn("UnregisterHotKey", body)             # prompt hotkeys too
        self.assertIn("pause_hotkeys(False)", body)         # the 60 s failsafe
        self.assertIn("applied.clear()", body)
        self.assertIn("register()", body)                   # and back afterwards
        self.assertIn("if paused[0]:", src)                 # a profile change or unlock must not re-register mid-recording


class Qml(unittest.TestCase):
    def test_every_key_box_reports_and_the_page_resumes_on_every_exit(self):
        kc = read("shell/ui/HotkeysPage/KeyCapture.qml")
        self.assertIn("onCapturingChanged: recordingChanged(capturing)", kc)   # begin, commit, Esc, Backspace, focus loss
        self.assertIn("Component.onDestruction: if (capturing)", kc)           # page closed mid-recording
        pg = read("shell/ui/HotkeysPage.qml")
        self.assertEqual(pg.count("onRecordingChanged: function (on) { root.boxRecording(on) }"), 2)   # shortcut rows + hold-to-talk
        self.assertIn("onVisibleChanged: if (!visible && recCount > 0)", pg)
        self.assertIn("interval: 30000", pg)                                   # timeout
        self.assertIn('hotkeys_record', read("shell/SettingsAppBody.qml"))
        self.assertIn('hotkeys_record', read("shell/AssistantPanel.qml"))


class Hyprland(unittest.TestCase):
    def test_pause_switches_to_an_empty_submap_and_back(self):
        be = hotkeys.HyprlandBackend(home="/nonexistent")
        with mock.patch("subprocess.run") as run:
            be.pause(True); be.pause(False)
        self.assertEqual([c.args[0] for c in run.call_args_list],
                         [["hyprctl", "dispatch", "submap", "nimbus_record"], ["hyprctl", "dispatch", "submap", "reset"]])

    def test_missing_hyprctl_is_ignored(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            hotkeys.HyprlandBackend(home="/nonexistent").pause(True)

    def test_other_backends_do_nothing(self):
        hotkeys.ManualBackend().pause(True)

    def test_daemon_answers_the_command(self):
        self.assertIn('cmd == "hotkeys_record"', read("nimbusd.py"))


if __name__ == "__main__":
    unittest.main()
