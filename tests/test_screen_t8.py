"""Hyprland open / focus / launch: the user's workspace is the context (fake hyprctl, no real desktop)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest.mock import Mock, patch

import nimbusd


def client(addr, cls, ws, hist, title=""):
    return {"address": addr, "class": cls, "initialClass": cls, "title": title or cls, "mapped": True, "hidden": False,
            "at": [0, 0], "size": [800, 600], "workspace": {"id": ws, "name": str(ws)}, "focusHistoryID": hist}


class Fake:
    """hyprctl answers + a log of every dispatch / launch."""
    def __init__(self, clients, active_ws=1, other_ws=None):
        self.clients, self.active_ws, self.other_ws = clients, active_ws, other_ws
        self.dispatched, self.launched = [], []

    def hypr(self, what):
        if what == "clients":
            return self.clients
        if what == "activeworkspace":
            return {"id": self.active_ws, "name": str(self.active_ws)}
        if what == "monitors":
            mons = [{"activeWorkspace": {"id": self.active_ws}}]
            return mons + ([{"activeWorkspace": {"id": self.other_ws}}] if self.other_ws else [])
        if what == "activewindow":
            return next((c for c in self.clients if c["focusHistoryID"] == 0), {})
        raise ValueError(what)

    def windows(self):
        return [{"address": c["address"], "class": c["class"], "title": c["title"], "at": c["at"], "size": c["size"],
                 "workspace": c["workspace"]["name"], "recent": c["focusHistoryID"]} for c in self.clients]

    def focus(self, addr):
        self.dispatched.append(f'hl.dsp.focus({{window="address:{addr}"}})')

    def patches(self):
        return [patch.object(nimbusd, "WIN", False), patch.object(nimbusd, "hypr", self.hypr),
                patch.object(nimbusd, "dispatch", self.dispatched.append),
                patch.object(nimbusd, "hypr_exec", self.launched.append),
                patch.object(nimbusd.desktop, "list_windows", self.windows),
                patch.object(nimbusd.desktop, "focus_window", self.focus),
                patch.object(nimbusd.Task, "wait_window", lambda *a, **k: None),
                patch.object(nimbusd.time, "sleep", lambda *_: None),
                patch.object(nimbusd, "open_command", lambda t: nimbusd.desktop.open_command(t))]

    def __enter__(self):
        for p in self.patches():
            p.start()
        return self

    def __exit__(self, *a):
        patch.stopall()

    def task(self, text="open discord"):
        t = nimbusd.Task(Mock(), text, False)
        t.hands = Mock()
        return t


class OpenHere(unittest.TestCase):
    def test_app_window_prefers_the_current_workspace(self):
        with Fake([client("0xa", "discord", 4, 0), client("0xb", "discord", 1, 3)]) as f:
            self.assertEqual(nimbusd.Task.app_window("discord", "gtk-launch 'discord'")["address"], "0xb")

    def test_app_window_then_visible_monitor_then_elsewhere(self):
        with Fake([client("0xa", "discord", 4, 0), client("0xb", "discord", 2, 5)], other_ws=2):
            self.assertEqual(nimbusd.Task.app_window("discord", "gtk-launch 'discord'")["address"], "0xb")

    def test_open_discord_comes_to_the_user(self):
        with patch.object(nimbusd.desktop, "open_command", return_value="gtk-launch 'discord'"):
            with Fake([client("0xa", "discord", 4, 1), client("0xz", "kitty", 1, 0)]) as f:
                r = f.task().act({"do": "open", "target": "discord"}, [])
        self.assertIn("brought", r)
        self.assertTrue(any("window.move" in d and 'workspace="1"' in d and "0xa" in d for d in f.dispatched), f.dispatched)
        self.assertFalse(any("workspace=\"4\"" in d for d in f.dispatched), f.dispatched)
        self.assertEqual(f.launched, [])

    def test_running_app_on_this_workspace_is_just_focused(self):
        with patch.object(nimbusd.desktop, "open_command", return_value="gtk-launch 'discord'"):
            with Fake([client("0xa", "discord", 1, 2), client("0xz", "kitty", 1, 0)]) as f:
                f.task().act({"do": "open", "target": "discord"}, [])
        self.assertEqual(f.launched, [])
        self.assertFalse(any("window.move" in d for d in f.dispatched))
        self.assertTrue(any("0xa" in d for d in f.dispatched))

    def test_message_task_puts_the_user_back(self):
        with Fake([client("0xa", "discord", 4, 1), client("0xz", "kitty", 1, 0)]) as f:
            t = f.task("message Rahul on Discord hi")
            # focusing Discord drags the user to ws4, as the real focus does
            def drag(addr):
                f.dispatched.append(f"focus {addr}")
                f.active_ws = next(c["workspace"]["id"] for c in f.clients if c["address"] == addr)
            with patch.object(nimbusd.desktop, "focus_window", drag), patch.object(nimbusd.Task, "discord_message",
                                                                                 lambda s, to, text: drag("0xa") or "ok"):
                t.run_actions([{"do": "discord", "to": "Rahul", "text": "hi"}], [])
        self.assertIn('hl.dsp.focus({workspace="1"})', f.dispatched)
        self.assertEqual(f.dispatched[-1], "focus 0xz")

    def test_going_there_is_not_undone(self):
        with Fake([client("0xa", "discord", 4, 1), client("0xz", "kitty", 1, 0)]) as f:
            t = f.task("open discord and message Rahul hi")
            with patch.object(nimbusd.Task, "discord_message", lambda s, to, text: "ok"):
                t.run_actions([{"do": "discord", "to": "Rahul", "text": "hi"}], [])
        self.assertEqual(f.dispatched, [])


class Folders(unittest.TestCase):
    CMD = 'xdg-open "$(xdg-user-dir DOWNLOAD)"'

    def run_open(self, clients):
        with patch.object(nimbusd.desktop, "open_command", return_value=self.CMD), \
                patch.object(nimbusd.Task, "folder_target", staticmethod(lambda c: "/home/u/Downloads")):
            with Fake(clients) as f:
                t = f.task("open downloads")
                r = t.act({"do": "open", "target": "downloads"}, [])
        return f, t, r

    def test_visible_file_manager_navigates_in_place(self):
        f, t, r = self.run_open([client("0xd", "org.kde.dolphin", 1, 1), client("0xz", "kitty", 1, 0)])
        self.assertEqual([c.args[0] for c in t.hands.keys.call_args_list], ["ctrl+l", "enter"])
        t.hands.type.assert_called_once_with("/home/u/Downloads")
        self.assertEqual(f.launched, [])

    def test_file_manager_elsewhere_gets_one_xdg_open(self):
        f, t, r = self.run_open([client("0xd", "org.kde.dolphin", 3, 1), client("0xz", "kitty", 1, 0)])
        self.assertEqual(f.launched, [self.CMD])
        t.hands.keys.assert_not_called()

    def test_no_file_manager_opens_one(self):
        f, t, r = self.run_open([client("0xz", "kitty", 1, 0)])
        self.assertEqual(f.launched, [self.CMD])


class Wallpaper(unittest.TestCase):
    def test_runs_caelestia_directly(self):
        bridge = Mock(up=False)
        with patch.object(nimbusd.shutil, "which", return_value="/usr/bin/caelestia"):
            got = nimbusd.fast_path("change the wallpaper", bridge)
        self.assertEqual(got[1], [{"do": "run", "cmd": "caelestia wallpaper -r"}])


if __name__ == "__main__":
    unittest.main()
