import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import layouts


class FakeEnv(layouts.Env):
    def __init__(self, wins, screen=(0, 0, 2560, 1440), launches=None):
        self.wins = [dict(w) for w in wins]
        self._screen = list(screen)
        self.launched = []
        self.placed = []
        self.cmds = launches or {}
        self.spawn = {}  # launch command -> window that appears after it
        self.fail_place = set()
        self.ws = "1"
        self.switched = None
        self.n = 100

    def windows(self):
        return [dict(w) for w in self.wins if not layouts.OWN.search(w["class"])]

    def screen(self):
        return self._screen

    def active_workspace(self):
        return self.ws

    def launch_command(self, win):
        return self.cmds.get(win["class"])

    def launch(self, cmd):
        self.launched.append(cmd)
        if cmd in self.spawn:
            self.n += 1
            self.wins.append({"address": f"0x{self.n}", **self.spawn[cmd]})

    def place(self, win, entry, box):
        self.placed.append((win["address"], entry["app"], entry.get("workspace"), box))
        return win["address"] not in self.fail_place

    def switch_workspace(self, ws):
        self.switched = ws

    def sleep(self, s):
        pass


def win(addr, cls, ws="1", at=(0, 0), size=(800, 600), floating=False, title=""):
    return {"address": addr, "class": cls, "title": title or cls, "workspace": ws, "at": list(at), "size": list(size),
            "floating": floating, "pid": 1, "exe": ""}


class Phrases(unittest.TestCase):
    def op(self, text):
        m = layouts.match(text)
        return m[1] if m else None

    def test_save(self):
        for t in ("save this layout as coding", "Save the current layout as my coding layout", "remember this as coding layout",
                  "hey nimbus, save my layout as coding"):
            self.assertEqual(self.op(t), {"do": "layout", "op": "save", "name": "coding"}, t)

    def test_restore(self):
        for t in ("set up my coding layout", "restore the coding layout", "switch to my coding layout", "load coding layout please"):
            self.assertEqual(self.op(t), {"do": "layout", "op": "restore", "name": "coding"}, t)

    def test_focus(self):
        self.assertEqual(self.op("focus mode for writing"), {"do": "layout", "op": "restore", "name": "focus writing", "focus": True})
        self.assertEqual(self.op("start writing focus mode")["name"], "focus writing")
        self.assertEqual(self.op("save this as focus mode for writing")["name"], "focus writing")
        self.assertEqual(self.op("save this layout as focus writing")["name"], "focus writing")
        self.assertEqual(self.op("end focus mode")["op"], "focus_off")
        self.assertEqual(self.op("focus mode")["name"], "focus")

    def test_other_ops(self):
        self.assertEqual(self.op("delete my coding layout"), {"do": "layout", "op": "delete", "name": "coding"})
        self.assertEqual(self.op("what layouts do I have")["op"], "list")
        self.assertEqual(self.op("list my layouts")["op"], "list")

    def test_not_layouts(self):
        for t in ("open youtube", "save this file as coding", "bring it into focus", "what time is it", "open my setup guide",
                  "set up a timer for 5 minutes", "open the terminal"):
            self.assertIsNone(self.op(t), t)


class CaptureRestore(unittest.TestCase):
    def setUp(self):
        self.env = FakeEnv([win("0x1", "kitty", "2", (10, 10), (1200, 900)),
                            win("0x2", "code", "2", (1300, 10), (1200, 900), floating=True),
                            win("0x3", "quickshell", "1"), win("0x4", "firefox", "3")],
                           launches={"kitty": "gtk-launch 'kitty'", "code": "gtk-launch 'code'", "firefox": "gtk-launch 'firefox'"})

    def test_capture_skips_own_and_scopes_focus(self):
        lay = layouts.capture(self.env)
        self.assertEqual([w["app"] for w in lay["windows"]], ["kitty", "code", "firefox"])
        self.assertEqual(lay["windows"][0]["launch"], "gtk-launch 'kitty'")
        self.env.ws = "2"
        foc = layouts.capture(self.env, focus=True)
        self.assertEqual([w["app"] for w in foc["windows"]], ["kitty", "code"])

    def test_restore_places_existing_and_launches_missing(self):
        lay = layouts.capture(self.env)
        self.env.wins = [win("0x9", "kitty", "1")]  # only a terminal is open, on the wrong workspace
        self.env.spawn = {"gtk-launch 'code'": {"class": "code", "title": "x", "workspace": "1", "at": [0, 0], "size": [1, 1],
                                                "floating": False, "pid": 2, "exe": ""}}
        self.env.n = 200
        r = layouts.restore(self.env, lay, wait=2)
        self.assertEqual(self.env.launched, ["gtk-launch 'code'", "gtk-launch 'firefox'"])
        self.assertEqual(r["launched"], ["code"])
        self.assertEqual(r["missing"], ["firefox"])  # launched, never showed a window
        self.assertEqual(r["placed"], 2)
        placed = {p[1]: p for p in self.env.placed}
        self.assertEqual(placed["kitty"][0], "0x9")
        self.assertEqual(placed["kitty"][2], "2")
        self.assertEqual(placed["code"][3], (1300, 10, 1200, 900))

    def test_nothing_launched_when_everything_open(self):
        lay = layouts.capture(self.env)
        r = layouts.restore(self.env, lay, wait=1)
        self.assertEqual(self.env.launched, [])
        self.assertEqual(r["placed"], 3)

    def test_two_windows_of_one_app_match_by_title(self):
        env = FakeEnv([win("0xa", "kitty", title="build"), win("0xb", "kitty", title="logs")])
        lay = layouts.capture(env)
        env.wins = [win("0xc", "kitty", title="logs"), win("0xd", "kitty", title="build")]
        layouts.restore(env, lay, wait=1)
        self.assertEqual({(p[0]) for p in env.placed}, {"0xc", "0xd"})
        self.assertEqual([p[0] for p in env.placed], ["0xd", "0xc"])  # saved order: build, logs

    def test_no_launch_command_is_reported(self):
        env = FakeEnv([win("0x1", "weirdapp")])
        lay = layouts.capture(env)
        env.wins = []
        r = layouts.restore(env, lay, wait=1)
        self.assertEqual(r["missing"], ["weirdapp"])
        self.assertEqual(r["placed"], 0)

    def test_misplaced_reported(self):
        lay = layouts.capture(self.env)
        self.env.fail_place = {"0x2"}
        r = layouts.restore(self.env, lay, wait=1)
        self.assertEqual(r["misplaced"], ["code"])
        self.assertEqual(r["placed"], 2)

    def test_scale_to_new_monitor(self):
        e = {"at": [1280, 720], "size": [640, 360]}
        self.assertEqual(layouts.scale_box(e, [0, 0, 2560, 1440], [0, 0, 1920, 1080]), (960, 540, 480, 270))
        self.assertEqual(layouts.scale_box(e, [0, 0, 2560, 1440], [0, 0, 2560, 1440]), (1280, 720, 640, 360))
        self.assertEqual(layouts.scale_box(e, [], []), (1280, 720, 640, 360))

    def test_workspace_switch_back(self):
        self.env.ws = "2"
        lay = layouts.capture(self.env)
        self.env.ws = "5"
        layouts.restore(self.env, lay, wait=1)
        self.assertEqual(self.env.switched, "2")


class Actions(unittest.TestCase):
    def setUp(self):
        self.env = FakeEnv([win("0x1", "kitty", "2"), win("0x2", "code", "2")], launches={"kitty": "k", "code": "c"})
        self.cfg, self.saved, self.events, self.asked, self.dnd = {}, [], [], [], []
        self.yes = True

    def go(self, **a):
        def confirm(s):
            self.asked.append(s)
            return self.yes
        return layouts.run(a, env=self.env, config=self.cfg, save=lambda v: (self.saved.append(v), self.cfg.update(layouts=v)),
                           emit=lambda ev, d: self.events.append((ev, d)), confirm=confirm, dnd=self.dnd.append)

    def test_save_then_list_then_restore(self):
        self.assertIn("Saved 2 windows", self.go(op="save", name="coding"))
        self.assertIn("coding", self.cfg["layouts"])
        self.assertIn("coding (2 windows)", self.go(op="list"))
        self.assertIn("2 windows in place", self.go(op="restore", name="coding"))
        self.assertEqual(self.dnd, [])

    def test_overwrite_asks(self):
        self.go(op="save", name="coding")
        self.yes = False
        self.assertIn("Kept the old", self.go(op="save", name="coding"))
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(len(self.asked), 1)

    def test_delete_asks(self):
        self.go(op="save", name="coding")
        self.yes = False
        self.go(op="delete", name="coding")
        self.assertIn("coding", self.cfg["layouts"])
        self.yes = True
        self.go(op="delete", name="coding")
        self.assertNotIn("coding", self.cfg["layouts"])

    def test_focus_layout_sets_dnd_and_focus_off(self):
        self.env.ws = "2"
        self.go(op="save", name="focus writing")
        self.assertTrue(self.cfg["layouts"]["focus writing"]["focus"])
        self.go(op="restore", name="focus writing", focus=True)
        self.assertEqual(self.dnd, [True])
        self.go(op="focus_off")
        self.assertEqual(self.dnd, [True, False])

    def test_focus_without_layout_only_silences(self):
        out = self.go(op="restore", name="focus writing", focus=True)
        self.assertEqual(self.dnd, [True])
        self.assertIn("No focus writing layout", out)

    def test_unknown_layout_hint(self):
        self.go(op="save", name="coding")
        self.assertIn("You have: coding", self.go(op="restore", name="gaming"))

    def test_nothing_to_save(self):
        self.env.wins = []
        self.assertIn("couldn't see any windows", self.go(op="save", name="x"))
        self.assertEqual(self.saved, [])


class Routing(unittest.TestCase):
    def test_fast_path(self):
        import nimbusd
        got = nimbusd.fast_path("set up my coding layout", mock.Mock(up=False))
        self.assertEqual(got[1], [{"do": "layout", "op": "restore", "name": "coding"}])
        got = nimbusd.fast_path("save this layout as coding", mock.Mock(up=False))
        self.assertEqual(got[1][0]["op"], "save")


class HyprDispatch(unittest.TestCase):
    def test_lua_then_classic(self):
        env = layouts.DesktopEnv.__new__(layouts.DesktopEnv)
        env.session = "hyprland"
        replies = iter(["error", "ok", "ok", "ok", "ok", "ok"])
        with mock.patch("layouts.subprocess.run", side_effect=lambda *a, **k: mock.Mock(stdout=next(replies))) as run:
            ok = env.place({"address": "0x1", "workspace": "1", "floating": True},
                           {"workspace": "2", "floating": True}, (10, 20, 300, 400))
        self.assertTrue(ok)
        calls = [c.args[0][2:] for c in run.call_args_list]
        self.assertEqual(calls[1][0], "movetoworkspacesilent")


if __name__ == "__main__":
    unittest.main()
