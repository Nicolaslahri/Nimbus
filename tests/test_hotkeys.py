import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

import hotkeys as hk
from tests.winpaths import assert_mode, make_symlink  # noqa: E402


class Chords(unittest.TestCase):
    def test_shift_alone_is_refused(self):
        self.assertIn("Shift alone", hk.check_chord("Shift+A", "linux"))
        self.assertEqual(hk.check_chord("Shift+F5", "linux"), "")
        self.assertEqual(hk.check_chord("Ctrl+Shift+A", "linux"), "")

    def test_normalize(self):
        self.assertEqual(hk.normalize("ctrl + alt+space"), "Ctrl+Alt+Space")
        self.assertEqual(hk.normalize("alt+win+x"), "Super+Alt+X")
        self.assertEqual(hk.normalize("Ctrl+Return"), "Ctrl+Enter")
        self.assertEqual(hk.normalize("ctrl+f12"), "Ctrl+F12")
        self.assertEqual(hk.normalize(""), "")
        for bad in ("Ctrl++", "Ctrl+bogus", "bogus+X", "+", None, 5):
            self.assertIsNone(hk.normalize(bad))

    def test_needs_modifier_and_reserved(self):
        self.assertIn("modifier", hk.check_chord("X", "linux"))
        self.assertEqual(hk.check_chord("F9", "linux"), "")
        self.assertIn("locks", hk.check_chord("Super+L", "windows"))
        self.assertEqual(hk.check_chord("Super+L", "linux"), "")
        self.assertIn("copies", hk.check_chord("Ctrl+C", "windows"))
        self.assertEqual(hk.check_chord("Ctrl+Alt+Space", "windows"), "")

    def test_defaults_are_valid_and_distinct_everywhere(self):
        for plat in ("linux", "windows", "mac"):
            d = hk.defaults(plat)
            self.assertEqual(set(d), set(hk.ACTION_IDS))
            on = [v for v in d.values() if v]    # "" = no key by default (push to dictate on Windows, listen-only): not a clash
            self.assertEqual(len(set(on)), len(on))
            self.assertEqual(hk.find_conflicts(d, None, plat), {})
            for c in d.values():
                self.assertEqual(hk.normalize(c), c)


class Conflicts(unittest.TestCase):
    def test_duplicates_block_both(self):
        b = {**hk.defaults("linux"), "stop": "Super+Alt+X"}
        c = hk.find_conflicts(b, None, "linux")
        self.assertEqual(c["stop"]["level"], "block")
        self.assertEqual(c["toggle"]["level"], "block")

    def test_external_warns(self):
        c = hk.find_conflicts(hk.defaults("linux"), {"Super+Alt+R": "an existing Hyprland bind"}, "linux")
        self.assertEqual(c["repeat"]["level"], "warn")
        self.assertNotIn("toggle", c)

    def test_off_is_not_a_conflict(self):
        b = {**hk.defaults("linux"), "stop": "", "note": ""}
        self.assertEqual(hk.find_conflicts(b, None, "linux"), {})


class Store(unittest.TestCase):
    def test_roundtrip_private_and_only_changes(self):
        with tempfile.TemporaryDirectory() as d:
            b = {**hk.defaults("linux"), "stop": "Super+Alt+K", "note": ""}
            hk.save(b, d, "linux")
            p = hk.store_path(d)
            if os.name == "posix":
                assert_mode(self, p, 0o600)
            self.assertEqual(set(json.load(open(p))["bindings"]), {"stop", "note"})
            self.assertEqual(hk.load(d, "linux"), b)

    def test_bad_file_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            open(hk.store_path(d), "w").write("{nope")
            self.assertEqual(hk.load(d, "windows"), hk.defaults("windows"))
            open(hk.store_path(d), "w").write(json.dumps({"bindings": {"stop": "Ctrl+bogus", "zzz": "Ctrl+Q", "note": "ctrl+alt+j"}}))
            got = hk.load(d, "windows")
            self.assertEqual(got["stop"], hk.defaults("windows")["stop"])
            self.assertEqual(got["note"], "Ctrl+Alt+J")
            self.assertNotIn("zzz", got)


CONF = """monitor=,preferred,auto,1
bind = SUPER, Q, killactive
bind = SUPER ALT, R, exec, foot
# Nimbus (added by install.sh)
exec-once = qs -p /x/shell -n -d
bind = SUPER ALT, Z, global, nimbus:talk
bind = SUPER ALT, X, global, nimbus:toggle
bindn = , Escape, global, nimbus:esc
layerrule = blur, ^nimbus$
"""
LUA = """hl.bind("SUPER + Q", hl.dsp.window.close())
-- Nimbus (added by install.sh)
hl.on("hyprland.start", function() hl.exec_cmd("qs") end)
hl.bind("SUPER + ALT + Z", hl.dsp.global("nimbus:talk"))
hl.bind("Escape", hl.dsp.global("nimbus:esc"), { non_consuming = true, ignore_mods = true })
"""


class Hyprland(unittest.TestCase):
    def test_rewrite_conf_replaces_installer_lines_and_is_idempotent(self):
        out = hk.rewrite_config(CONF, False, hk.defaults("linux"))
        self.assertIn("bind = SUPER ALT, x, global, nimbus:toggle", out)
        self.assertIn("bind = SUPER ALT, c, global, nimbus:stop", out)
        self.assertEqual(out.count("nimbus:talk"), 1)
        self.assertEqual(out.count("nimbus:esc"), 1)
        for keep in ("monitor=", "bind = SUPER, Q, killactive", "exec-once", "layerrule"):
            self.assertIn(keep, out)
        self.assertEqual(hk.rewrite_config(out, False, hk.defaults("linux")), out)
        changed = hk.rewrite_config(out, False, {**hk.defaults("linux"), "stop": "", "talk": "Ctrl+Alt+F9"})
        self.assertNotIn("nimbus:stop", changed)
        self.assertIn("CTRL ALT, F9, global, nimbus:talk", changed)
        self.assertEqual(changed.count(hk.BLOCK_START), 1)

    def test_rewrite_lua(self):
        out = hk.rewrite_config(LUA, True, {**hk.defaults("linux"), "talk": "Ctrl+Super+Space"})
        self.assertIn('hl.bind("CTRL + SUPER + space", hl.dsp.global("nimbus:talk"))', out)
        self.assertIn('hl.on("hyprland.start"', out)
        self.assertEqual(out.count("nimbus:esc"), 1)
        self.assertEqual(hk.rewrite_config(out, True, {**hk.defaults("linux"), "talk": "Ctrl+Super+Space"}), out)

    def test_parse_external_ignores_nimbus(self):
        ext = hk.parse_hypr_binds(CONF, False)
        self.assertEqual(set(ext), {"Super+Q", "Super+Alt+R"})
        self.assertEqual(set(hk.parse_hypr_binds(LUA, True)), {"Super+Q"})
        self.assertEqual(hk.parse_hypr_binds(hk.rewrite_config(CONF, False, hk.defaults("linux")), False), ext)

    def test_backend_writes_backup_and_detects_conflicts(self):
        with tempfile.TemporaryDirectory() as home:
            d = os.path.join(home, ".config", "hypr")
            os.makedirs(d)
            p = os.path.join(d, "hyprland.conf")
            open(p, "w").write(CONF)
            be = hk.HyprlandBackend(home)
            self.assertIn("Super+Alt+R", be.external_binds())
            cdir = os.path.join(home, ".config", "nimbus")
            st = hk.set_binding("stop", "Super+Q", be, cdir=cdir, plat="linux")
            self.assertTrue(st["canForce"])
            self.assertIn("existing Hyprland bind", st["error"])
            self.assertEqual(hk.load(cdir, "linux")["stop"], "Super+Alt+C")  # nothing saved
            st = hk.set_binding("stop", "Super+Q", be, force=True, cdir=cdir, plat="linux")
            self.assertEqual(st["error"], "")
            text = open(p).read()
            self.assertIn("SUPER, q, global, nimbus:stop", text)
            self.assertEqual(open(p + ".bak-nimbus").read(), CONF)
            self.assertEqual({a["id"]: a for a in st["actions"]}["stop"]["level"], "warn")
            # a chord another Nimbus action has is refused even when forced
            st = hk.set_binding("note", "Super+Alt+R", be, force=True, cdir=cdir, plat="linux")
            self.assertIn("already used", st["error"])
            self.assertFalse(st["canForce"])

    def test_set_refuses_duplicates_reserved_and_garbage(self):
        be = hk.ManualBackend()
        with tempfile.TemporaryDirectory() as d:
            for chord, frag in (("Super+Alt+X", "already used"), ("Ctrl+C", "copies"), ("hello", "not a key"), ("Q", "modifier")):
                st = hk.set_binding("stop", chord, be, cdir=d, plat="linux")
                self.assertIn(frag, st["error"])
                self.assertFalse(st["canForce"])
            self.assertFalse(os.path.exists(hk.store_path(d)))
            st = hk.set_binding("stop", None, be, cdir=d, plat="linux")
            self.assertEqual(st["error"], "")
            self.assertEqual(hk.set_binding("nope", "Ctrl+Alt+Q", be, cdir=d, plat="linux")["error"], "Unknown action")

    def test_off_and_reset(self):
        be = hk.ManualBackend()
        with tempfile.TemporaryDirectory() as d:
            st = hk.set_binding("note", "", be, cdir=d, plat="linux")
            self.assertEqual({a["id"]: a for a in st["actions"]}["note"]["chord"], "")
            st = hk.set_binding("note", None, be, cdir=d, plat="linux")
            self.assertEqual({a["id"]: a for a in st["actions"]}["note"]["chord"], "Super+Alt+N")

    def test_symlinked_config_is_written_in_place(self):
        with tempfile.TemporaryDirectory() as home:
            d = os.path.join(home, ".config", "hypr")
            os.makedirs(d)
            real = os.path.join(home, "dotfiles.conf")
            open(real, "w").write(CONF)
            make_symlink(real, os.path.join(d, "hyprland.conf"))
            self.assertTrue(hk.HyprlandBackend(home).apply(hk.defaults("linux"))["ok"])
            self.assertTrue(os.path.islink(os.path.join(d, "hyprland.conf")))
            self.assertIn("nimbus:askscreen", open(real).read())


class FakeUser32:
    def __init__(self, taken=()):
        self.taken, self.reg, self.unreg = set(taken), {}, []

    def RegisterHotKey(self, hwnd, hid, mods, vk):
        if (mods & ~0x4000, vk) in self.taken:
            return 0
        self.reg[hid] = (mods, vk)
        return 1

    def UnregisterHotKey(self, hwnd, hid):
        self.unreg.append(hid)
        self.reg.pop(hid, None)
        return 1


class Windows(unittest.TestCase):
    def test_register_defaults(self):
        u = FakeUser32()
        be = hk.WindowsBackend(u)
        r = be.apply(hk.defaults("windows"))
        self.assertTrue(r["ok"])
        self.assertEqual(be.ids[1], "toggle")
        self.assertEqual(u.reg[1], (0x2 | 0x4000, 0x20))             # Ctrl+Space
        self.assertEqual(u.reg[2], (0x2 | 0x1 | 0x4000, 0x20))       # Ctrl+Alt+Space
        self.assertEqual(u.reg[3][1], ord("S"))
        self.assertEqual(len(be.ids), 12)  # the six core actions plus region, dictate, actions-on-selection, rewrite, read-selection and mute (push-to-dictate and listen-only have no default chord)

    def test_taken_chord_reported_and_reregister_releases_old(self):
        u = FakeUser32(taken={(0x2 | 0x1, ord("R"))})
        be = hk.WindowsBackend(u)
        r = be.apply(hk.defaults("windows"))
        self.assertEqual(r["failed"], ["repeat"])
        self.assertIn("Ctrl+Alt+R", r["note"])
        be.apply({**hk.defaults("windows"), "repeat": "", "note": "Super+Shift+F5"})
        self.assertIn(1, u.unreg)
        self.assertEqual(u.reg[6], (0x8 | 0x4 | 0x4000, 0x70 + 4))
        self.assertNotIn("repeat", be.ids.values())
        be.release()
        self.assertEqual(be.ids, {})

    def test_vk_codes(self):
        self.assertEqual(hk.WindowsBackend.vk("Space"), 0x20)
        self.assertEqual(hk.WindowsBackend.vk("F12"), 0x7B)
        self.assertEqual(hk.WindowsBackend.vk("7"), ord("7"))
        self.assertEqual(hk.WindowsBackend.vk("Grave"), 0xC0)

    def test_windows_set_binding_saves_but_bar_applies(self):
        be = hk.WindowsBackend(FakeUser32())
        with tempfile.TemporaryDirectory() as d:
            st = hk.set_binding("stop", "Ctrl+Alt+K", be, cdir=d, plat="windows")
            self.assertEqual(st["error"], "")
            self.assertEqual(hk.load(d, "windows")["stop"], "Ctrl+Alt+K")
            self.assertEqual(be.ids, {})  # the daemon does not register: the bar's thread does
            self.assertIn("locks", hk.set_binding("stop", "Win+L", be, cdir=d, plat="windows")["error"])


class Platforms(unittest.TestCase):
    def test_backend_choice_and_mac_degrades(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            self.assertIsInstance(hk.make_backend("windows"), hk.WindowsBackend)
            self.assertIsInstance(hk.make_backend("mac", home), hk.ManualBackend)
            self.assertIsInstance(hk.make_backend("linux", home), hk.ManualBackend)
            os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "x"
            self.assertIsInstance(hk.make_backend("linux", home), hk.HyprlandBackend)
        st = hk.state(hk.defaults("mac"), hk.make_backend("mac"), "mac")
        self.assertFalse(st["supported"])
        self.assertIn("ipc call nimbus hotkey stop", {a["id"]: a for a in st["actions"]}["stop"]["command"])

    def test_cli_show(self):
        with mock.patch("builtins.print") as p:
            self.assertEqual(hk.main([]), 0)
        self.assertEqual(p.call_count, len(hk.ACTIONS))


class Daemon(unittest.TestCase):
    def test_daemon_command_emits_state(self):
        import nimbusd
        with tempfile.TemporaryDirectory() as d, mock.patch.object(hk, "config_dir", return_value=d), \
                mock.patch.object(hk, "make_backend", return_value=hk.ManualBackend()), \
                mock.patch.object(nimbusd, "emit") as emit:
            dm = object.__new__(nimbusd.Daemon)
            dm._hotkeys_cmd({"cmd": "hotkeys_set", "action": "stop", "chord": "Ctrl+Alt+K"})
            ev, data = emit.call_args[0]
            self.assertEqual(ev, "hotkeys")
            self.assertEqual({a["id"]: a for a in data["actions"]}["stop"]["chord"], "Ctrl+Alt+K")
            dm._hotkeys_cmd({"cmd": "hotkeys"})
            self.assertEqual(emit.call_args[0][1]["error"], "")


if __name__ == "__main__":
    unittest.main()


class NoDuplicateDefaults(unittest.TestCase):
    """Round 20: Ctrl+Alt+T was both read-aloud and a talk alternative; Win+Space was a second push to talk."""

    def test_defaults_are_unique_on_both_platforms(self):
        for plat in ("windows", "linux"):
            chords = [c for c in hk.defaults(plat).values() if c]
            self.assertEqual(len(chords), len(set(chords)), plat)
            self.assertEqual(hk.find_conflicts(hk.defaults(plat), plat=plat), {}, plat)

    def test_windows_alternatives_and_ptt_default_are_free(self):
        import ptt
        from nimbus_onboarding import cmd_hotkey
        used = set(hk.defaults("windows").values())
        key = ptt.default("windows")["key"]
        self.assertNotIn(key, used)
        self.assertEqual(hk.check_chord(key, "windows"), "")
        self.assertEqual(hk.defaults("windows")["read_selection"], "Ctrl+Alt+E")
        alts = [a for a in cmd_hotkey._ALTERNATIVES["windows"] if a not in ("Ctrl+Alt+Space", "Ctrl+Shift+Space")]
        self.assertFalse(set(alts) & (used | {key}), alts)

    def test_talk_is_labelled_tap(self):
        self.assertEqual(next(a[1] for a in hk.ACTIONS if a[0] == "talk"), "Tap to talk")


class SwapOffer(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.cdir = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.cdir, True)
        self.be = hk.ManualBackend()

    def test_taken_chord_offers_swap_then_swaps(self):
        st = hk.set_binding("stop", "Ctrl+Alt+R", self.be, cdir=self.cdir, plat="windows", ptt_key="")
        self.assertIn("already used", st["error"])
        self.assertTrue(st["canSwap"])
        self.assertEqual((st["swapWith"], st["swapChord"]), ("repeat", "Ctrl+Alt+S"))
        self.assertEqual(hk.load(self.cdir, "windows")["stop"], "Ctrl+Alt+S")   # nothing saved yet
        st = hk.set_binding("stop", "Ctrl+Alt+R", self.be, cdir=self.cdir, plat="windows", swap=True, ptt_key="")
        self.assertEqual(st["error"], "")
        cur = hk.load(self.cdir, "windows")
        self.assertEqual((cur["stop"], cur["repeat"]), ("Ctrl+Alt+R", "Ctrl+Alt+S"))
        self.assertEqual(hk.find_conflicts(cur, plat="windows"), {})

    def test_swap_with_unbound_action_switches_other_off(self):
        hk.set_binding("stop", "", self.be, cdir=self.cdir, plat="windows", ptt_key="")
        st = hk.set_binding("note", "Ctrl+Alt+R", self.be, cdir=self.cdir, plat="windows", swap=True, ptt_key="")
        cur = hk.load(self.cdir, "windows")
        self.assertEqual((cur["note"], cur["repeat"]), ("Ctrl+Alt+R", "Ctrl+Alt+N"))
        st = hk.set_binding("stop", "Ctrl+Alt+R", self.be, cdir=self.cdir, plat="windows", swap=True, ptt_key="")
        cur = hk.load(self.cdir, "windows")
        self.assertEqual((cur["stop"], cur["note"]), ("Ctrl+Alt+R", ""))

    def test_hold_to_talk_key_is_not_reusable(self):
        st = hk.set_binding("stop", "Ctrl+Alt+H", self.be, cdir=self.cdir, plat="windows", ptt_key="Ctrl+Alt+H")
        self.assertIn("Hold to talk", st["error"])
        self.assertFalse(st.get("canSwap"))
