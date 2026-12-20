"""Onboarding part 5: hotkey probe, conflicts, alternatives and the Hyprland bind diff. No real OS calls."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nimbus_onboarding import cmd_hotkey as hk  # noqa: E402
from tests.winpaths import make_symlink  # noqa: E402

USER_CONF = "# my config\nmonitor = , preferred, auto, 1\nbind = SUPER, Q, killactive\n"
USER_LUA = '-- my config\nhl.bind("SUPER + Q", hl.dsp.window.close())\n'


class FakeDaemon:
    def __init__(self):
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def last(self, ev):
        return [d for e, d in self.events if e == ev][-1]


def hypr_json(*rows):
    return json.dumps([{"modmask": m, "key": k, "dispatcher": d, "arg": a} for m, k, d, a in rows])


class Base(unittest.TestCase):
    plat = "linux"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"), "APPDATA": str(self.home / "AppData")}
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        for name, val in (("_plat", lambda: self.plat), ("_hk", lambda: None)):
            q = patch.object(hk, name, val)
            q.start()
            self.addCleanup(q.stop)
        self.d = FakeDaemon()

    def write_conf(self, text=USER_CONF, name="hyprland.conf"):
        p = self.home / ".config" / "hypr" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def hyprctl(self, out):
        a = patch.object(hk, "_which", lambda n: "/usr/bin/" + n if n == "hyprctl" else None)
        b = patch.object(hk, "_run", lambda *c, **k: (0, out) if c[:2] == ("hyprctl", "binds") else (127, ""))
        for x in (a, b):
            x.start()
            self.addCleanup(x.stop)


class Chords(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(hk.normalize("alt + ctrl+space"), "Ctrl+Alt+Space")
        self.assertEqual(hk.normalize("win+z"), "Super+Z")
        self.assertIsNone(hk.normalize("Ctrl+"))
        self.assertIsNone(hk.normalize(None))

    def test_usable(self):
        self.assertNotEqual(hk.usable("Space"), "")
        self.assertNotEqual(hk.usable("Shift+A"), "")
        self.assertEqual(hk.usable("F9"), "")
        self.assertEqual(hk.usable("Ctrl+Space"), "")


class WindowsProbe(Base):
    plat = "windows"

    def fake_user32(self, taken=()):
        u = MagicMock()
        u.RegisterHotKey.side_effect = lambda hwnd, hid, flags, vk: (flags, vk) not in taken
        return u

    def test_probe_registers_then_unregisters_same_combo(self):
        u = self.fake_user32()
        with patch.object(hk, "_user32", lambda: u):
            r = hk.probe("Ctrl+Alt+K")
        self.assertTrue(r["ok"])
        self.assertEqual(r["combo"], "Ctrl+Alt+K")
        (hwnd, hid, flags, vk), _ = u.RegisterHotKey.call_args
        self.assertEqual((flags & 0x7, vk), (0x2 | 0x1, ord("K")))
        u.UnregisterHotKey.assert_called_once_with(None, hid)

    def test_conflict_found_and_alternative_suggested(self):
        taken = {(0x2 | 0x4000, 0x20)}  # another program holds Ctrl+Space ... pick one that is not Nimbus's current
        u = self.fake_user32(taken={(0x2 | 0x1 | 0x4000, ord("K")), (0x2 | 0x1 | 0x4000, 0x20)})
        with patch.object(hk, "_user32", lambda: u), patch.object(hk, "_last_error", lambda: 1409):
            r = hk.probe("Ctrl+Alt+K", action="toggle")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflict_with"], "another program")
        self.assertEqual(r["code"], "hotkey_conflict")
        self.assertEqual(r["alternative"], "Ctrl+Shift+Space")  # Ctrl+Alt+Space is held too, next free candidate wins

    def test_reserved_windows_combo(self):
        with patch.object(hk, "_user32", lambda: self.fake_user32()):
            r = hk.probe("Super+L")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflict_with"], "Windows")
        self.assertIn("locks", r["detail"])
        self.assertTrue(r["alternative"])

    def test_own_current_key_is_not_a_conflict(self):
        u = self.fake_user32(taken={(0x2 | 0x1 | 0x4000, 0x20)})  # the bar holds Ctrl+Alt+Space
        with patch.object(hk, "_user32", lambda: u), patch.object(hk, "_last_error", lambda: 1409):
            r = hk.probe("Ctrl+Alt+Space", action="talk")
        self.assertTrue(r["ok"])
        self.assertIn("current", r["note"])

    def test_other_nimbus_action_is_a_conflict(self):
        with patch.object(hk, "_user32", lambda: self.fake_user32()):
            r = hk.probe("Ctrl+Space", action="talk")  # Ctrl+Space opens the bar
        self.assertFalse(r["ok"])
        self.assertIn("Open the bar", r["conflict_with"])
        self.assertNotEqual(r.get("alternative", "Ctrl+Space"), "Ctrl+Space")

    def test_register_failure_other_than_taken(self):
        u = self.fake_user32(taken={(0x2 | 0x1 | 0x4000, ord("K"))})
        with patch.object(hk, "_user32", lambda: u), patch.object(hk, "_last_error", lambda: 87):
            r = hk.probe("Ctrl+Alt+K", action="toggle")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "hotkey_register_failed")

    def test_invalid_combo_is_refused_not_silent(self):
        r = hk.probe("K")
        self.assertFalse(r["ok"])
        self.assertTrue(r["detail"])

    def test_no_binding_preview_on_windows(self):
        p = hk.build_preview()
        self.assertEqual(p["kind"], "windows")
        self.assertEqual(p["diff"], "")


class LinuxProbe(Base):
    def test_hyprland_bind_conflict_and_alternative(self):
        self.hyprctl(hypr_json((72, "space", "exec", "rofi"),     # SUPER+ALT+space
                               (64, "Z", "exec", "foo"),
                               (72, "Z", "global", "nimbus:talk")))  # Nimbus's own bind is ignored
        r = hk.probe("Super+Alt+Space")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflict_with"], "Hyprland")
        self.assertEqual(r["code"], "hotkey_conflict")
        self.assertEqual(r["alternative"], "Super+Alt+Z")  # first candidate that is free (the own bind does not count)

    def test_own_bind_is_not_a_conflict(self):
        self.hyprctl(hypr_json((72, "Z", "global", "nimbus:talk")))
        self.assertTrue(hk.probe("Super+Alt+Z")["ok"])

    def test_gnome_binding(self):
        out = "org.gnome.desktop.wm.keybindings switch-input-source ['<Super>space', 'XF86Keyboard']\n"
        with patch.object(hk, "_which", lambda n: "/usr/bin/gsettings" if n == "gsettings" else None), \
                patch.object(hk, "_run", lambda *c, **k: (0, out)):
            r = hk.probe("Super+Space")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflict_with"], "GNOME")

    def test_kde_binding(self):
        rc = self.home / ".config" / "kglobalshortcutsrc"
        rc.parent.mkdir(parents=True)
        rc.write_text("[kwin]\nShow Desktop=Meta+D,Meta+D,Peek at Desktop\nNone one=none,none,x\n", encoding="utf-8")
        with patch.object(hk, "_which", lambda n: None):
            r = hk.probe("Super+D")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflict_with"], "KDE")

    def test_unknown_desktop_is_ok_with_a_note(self):
        with patch.object(hk, "_which", lambda n: None):
            r = hk.probe("Super+Alt+Q")
        self.assertTrue(r["ok"])
        self.assertTrue(r["unknown"])
        self.assertTrue(r["note"])

    def test_reserved_linux(self):
        with patch.object(hk, "_which", lambda n: None):
            r = hk.probe("Ctrl+C")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflict_with"], "most apps")

    def test_command_emits_result(self):
        with patch.object(hk, "_which", lambda n: None):
            hk.COMMANDS["hotkey_probe"](self.d, {"combo": "ctrl+alt+q"})
        self.assertEqual(self.d.last("hotkey_result")["combo"], "Ctrl+Alt+Q")


@unittest.skipIf(os.name == "nt", "Hyprland config is Linux only")
class HyprBinds(Base):
    def setUp(self):
        super().setUp()
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "x"

    def test_preview_is_read_only_and_shows_the_lines(self):
        p = self.write_conf()
        before = (p.read_bytes(), p.stat().st_mtime_ns)
        hk.COMMANDS["hypr_bind_preview"](self.d, {})
        ev = self.d.last("hypr_binds")
        self.assertEqual(ev["kind"], "hyprland")
        self.assertTrue(ev["changed"])
        self.assertIn("+bind = SUPER ALT, z, global, nimbus:talk", ev["diff"])
        self.assertIn("bind = SUPER ALT, x, global, nimbus:toggle", ev["lines"])
        self.assertEqual((p.read_bytes(), p.stat().st_mtime_ns), before)
        self.assertEqual([x.name for x in p.parent.iterdir()], ["hyprland.conf"])
        self.assertEqual({a["id"] for a in ev["actions"]}, {"toggle", "talk"})

    def test_preview_with_proposed_combo(self):
        self.write_conf()
        hk.COMMANDS["hypr_bind_preview"](self.d, {"combo": "ctrl+alt+j", "action": "talk"})
        ev = self.d.last("hypr_binds")
        self.assertIn("bind = CTRL ALT, j, global, nimbus:talk", ev["lines"])
        talk = [a for a in ev["actions"] if a["id"] == "talk"][0]
        self.assertEqual(talk["chord"], "Super+Alt+Z")  # still the saved key until it is added

    def test_refuse_without_confirm(self):
        p = self.write_conf()
        before = p.read_bytes()
        for payload in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
            hk.COMMANDS["hypr_bind_apply"](self.d, payload)
            r = self.d.last("hypr_applied")
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "confirm_required")
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual([x.name for x in p.parent.iterdir()], ["hyprland.conf"])
        self.assertFalse((self.home / ".config" / "nimbus" / "hotkeys.json").exists())

    def test_declined_leaves_user_config_untouched(self):
        p = self.write_conf()
        before = p.read_bytes()
        hk.COMMANDS["hypr_bind_preview"](self.d, {"combo": "Ctrl+Alt+J"})  # the user saw it and tapped Not now
        self.assertEqual(p.read_bytes(), before)
        self.assertFalse((self.home / ".config" / "nimbus" / "hotkeys.json").exists())
        self.assertEqual(len(list(p.parent.iterdir())), 1)

    def test_apply_backs_up_then_appends_only_the_block(self):
        p = self.write_conf()
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        r = self.d.last("hypr_applied")
        self.assertTrue(r["ok"] and r["changed"])
        backup = Path(r["backup"])
        self.assertEqual(backup.read_text(encoding="utf-8"), USER_CONF)
        after = self.d.last("hypr_binds")
        self.assertTrue(after["applied"]["ok"])
        self.assertFalse(after["changed"])  # the block is in: nothing left to add
        self.assertTrue(after["short_path"].startswith("~/"))
        new = p.read_text(encoding="utf-8")
        self.assertTrue(new.startswith(USER_CONF))
        self.assertIn(hk.BLOCK_START, new)
        self.assertIn("bind = SUPER ALT, z, global, nimbus:talk", new)
        self.assertTrue(new.rstrip().endswith(hk.BLOCK_END))

    def test_apply_is_idempotent(self):
        p = self.write_conf()
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        once = p.read_bytes()
        n_files = len(list(p.parent.iterdir()))
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        r = self.d.last("hypr_applied")
        self.assertTrue(r["ok"])
        self.assertFalse(r["changed"])
        self.assertEqual(p.read_bytes(), once)
        self.assertEqual(len(list(p.parent.iterdir())), n_files)  # no second backup
        self.assertEqual(p.read_text(encoding="utf-8").count(hk.BLOCK_START), 1)

    def test_changed_combo_replaces_the_block_in_place(self):
        p = self.write_conf()
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True, "combo": "Ctrl+Alt+J", "action": "talk"})
        text = p.read_text(encoding="utf-8")
        self.assertEqual(text.count(hk.BLOCK_START), 1)
        self.assertIn("bind = CTRL ALT, j, global, nimbus:talk", text)
        self.assertNotIn("SUPER ALT, z", text)
        self.assertTrue(text.startswith(USER_CONF))
        saved = json.loads((self.home / ".config" / "nimbus" / "hotkeys.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["bindings"], {"talk": "Ctrl+Alt+J"})

    def test_lua_config(self):
        p = self.write_conf(USER_LUA, "hyprland.lua")
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        text = p.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(USER_LUA))
        self.assertIn('hl.bind("SUPER + ALT + Z", hl.dsp.global("nimbus:talk"))', text)

    def test_symlinked_config_writes_the_real_file(self):
        real = self.home / "dots" / "hyprland.conf"
        real.parent.mkdir()
        real.write_text(USER_CONF, encoding="utf-8")
        link = self.home / ".config" / "hypr" / "hyprland.conf"
        link.parent.mkdir(parents=True)
        make_symlink(real, link)
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        self.assertTrue(link.is_symlink())
        self.assertIn(hk.BLOCK_START, real.read_text(encoding="utf-8"))

    def test_no_config_means_no_write_and_a_clear_error(self):
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        r = self.d.last("hypr_applied")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "hotkey_register_failed")
        self.assertFalse((self.home / ".config" / "hypr").exists())

    def test_unwritable_config_reports_register_failed(self):
        p = self.write_conf()
        with patch.object(hk.shutil, "copy2", side_effect=PermissionError(13, "Permission denied")):
            hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        r = self.d.last("hypr_applied")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "hotkey_register_failed")
        self.assertEqual(p.read_text(encoding="utf-8"), USER_CONF)


class ManualDesktop(Base):
    def test_other_desktop_shows_bind_lines_and_writes_nothing(self):
        hk.COMMANDS["hypr_bind_preview"](self.d, {})
        ev = self.d.last("hypr_binds")
        self.assertEqual(ev["kind"], "manual")
        self.assertEqual(ev["diff"], "")
        self.assertTrue(any("ipc call nimbus hotkey talk" in ln for ln in ev["lines"]))
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        self.assertFalse(self.d.last("hypr_applied")["ok"])
        self.assertFalse((self.home / ".config" / "hypr").exists())


class Checks(Base):
    def test_check_windows_ok(self):
        with patch.object(hk, "_plat", lambda: "windows"):
            r = hk.CHECKS["hotkeys"]()
        self.assertEqual(r["status"], "ok")
        self.assertIn("Ctrl+Space", r["detail"])

    def test_check_windows_reserved_saved_chord_warns(self):
        with patch.object(hk, "_plat", lambda: "windows"):
            hk.save_binding("talk", "Super+L", "windows")
            r = hk.CHECKS["hotkeys"]()
        self.assertEqual(r["status"], "warn")
        self.assertEqual(r["fix"]["do"], "hotkey")

    def test_check_hyprland_todo_then_ok(self):
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "x"
        self.write_conf()
        self.assertEqual(hk.CHECKS["hotkeys"]()["status"], "todo")
        hk.COMMANDS["hypr_bind_apply"](self.d, {"confirm": True})
        self.assertEqual(hk.CHECKS["hotkeys"]()["status"], "ok")

    def test_check_manual_desktop_is_todo(self):
        r = hk.CHECKS["hotkeys"]()
        self.assertEqual(r["status"], "todo")
        self.assertTrue(r["fix"])

    def test_setup_fix_only_previews(self):
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "x"
        p = self.write_conf()
        before = p.read_bytes()
        hk.FIXES["hotkeys"](self.d)
        self.assertEqual(self.d.last("hypr_binds")["kind"], "hyprland")
        self.assertEqual(p.read_bytes(), before)

    def test_defaults_come_from_the_hotkeys_module_when_present(self):
        fake = MagicMock()
        fake.defaults.return_value = {"toggle": "Super+Alt+9", "talk": "Super+Alt+8"}
        with patch.object(hk, "_hk", lambda: fake):
            self.assertEqual(hk.defaults("linux")["talk"], "Super+Alt+8")


if __name__ == "__main__":
    unittest.main()
