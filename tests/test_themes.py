import json
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import themes  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


class Result:
    def __init__(self, out="", rc=0):
        self.stdout, self.returncode = out, rc


class NormalizeTests(unittest.TestCase):
    def test_defaults_and_garbage(self):
        d = themes.normalize(None)
        self.assertEqual(d, themes.normalize({"accent": "<script>", "mode": "neon", "size": 3, "position": "moon",
                                              "compact": "yes", "bogus": 1}))
        self.assertNotIn("bogus", d)
        self.assertFalse(d["compact"])

    def test_accent_forms(self):
        self.assertEqual(themes.normalize({"accent": "#AABBCC"})["accent"], "#aabbcc")
        self.assertEqual(themes.normalize({"accent": "Rose"})["accent"], "rose")
        self.assertEqual(themes.normalize({"accent": "#abc"})["accent"], "nimbus")

    def test_text_limits_and_control_chars(self):
        d = themes.normalize({"name": "A\x00B\x1b" + "x" * 80, "persona": "p" * 900 + "\x07", "wake": "  "})
        self.assertEqual(len(d["name"]), themes.NAME_MAX)
        self.assertNotIn("\x00", d["name"])
        self.assertEqual(len(d["persona"]), themes.PERSONA_MAX)
        self.assertEqual(themes.normalize({"name": "  "})["name"], "Nimbus")

    def test_missing_avatar_file_dropped(self):
        self.assertEqual(themes.normalize({"avatar": "/no/such/file.png"})["avatar"], "")


class LookTests(unittest.TestCase):
    def test_default_dark_matches_original_palette(self):
        look = themes.build_look({"mode": "dark"})
        self.assertEqual((look["accent"], look["accent2"]), ("#83e4fa", "#bdaaff"))
        self.assertEqual((look["glass"], look["ink"], look["danger"]), ("#f51b1d30", "#f5f5ff", "#ff899c"))
        self.assertEqual((look["panelTop"], look["barBot"]), ("#22243a", "#161725"))

    def test_auto_follows_system_and_defaults_dark(self):
        self.assertEqual(themes.build_look({"mode": "auto"}, True)["resolvedMode"], "dark")
        self.assertEqual(themes.build_look({"mode": "auto"}, False)["resolvedMode"], "light")
        self.assertEqual(themes.build_look({"mode": "auto"}, None)["resolvedMode"], "dark")
        self.assertEqual(themes.build_look({"mode": "light"}, True)["resolvedMode"], "light")

    def test_light_accents_readable_on_light_surface(self):
        for acc in list(themes.PRESETS) + ["#ffff00", "#ffffff", "#7fffd4"]:
            look = themes.build_look({"mode": "light", "accent": acc})
            self.assertGreaterEqual(themes.contrast(look["accent"], look["glassHi"]), 3.0, acc)
            self.assertGreaterEqual(themes.contrast(look["ink"], look["glassHi"]), 7.0)

    def test_custom_accent_gets_second_colour(self):
        look = themes.build_look({"mode": "dark", "accent": "#336699"})
        self.assertEqual(look["accent"], "#336699")
        self.assertNotEqual(look["accent2"], look["accent"])
        self.assertRegex(look["accent2"], r"^#[0-9a-f]{6}$")

    def test_on_accent_is_legible(self):
        for acc in themes.PRESETS:
            look = themes.build_look({"mode": "dark", "accent": acc})
            self.assertGreaterEqual(themes.contrast(look["accent"], look["onAccent"]), 4.5, acc)

    def test_size_compact_scale(self):
        self.assertEqual(themes.build_look({"size": "medium"})["scale"], 1.0)
        self.assertLess(themes.build_look({"size": "small", "compact": True})["scale"], 0.8)
        self.assertLessEqual(round(640 * themes.build_look({"size": "large"})["scale"]), 712)  # fits the 760 window

    def test_wake_display_falls_back_to_name(self):
        self.assertEqual(themes.build_look({"name": "Cumulus"})["wake"], "Cumulus")
        self.assertEqual(themes.build_look({"name": "Cumulus", "wake": "Hey C"})["wake"], "Hey C")

    def test_payload_has_presets_and_skips_probe(self):
        p = themes.payload({"mode": "auto"}, probe=False)
        self.assertEqual({x["id"] for x in p["presets"]}, set(themes.PRESETS))
        self.assertEqual(p["look"]["resolvedMode"], "dark")


class PositionTests(unittest.TestCase):
    def test_place_for(self):
        self.assertIsNone(themes.place_for("custom", 1920, 1080))
        self.assertEqual(themes.place_for("bottom", 1920, 1080), (960, 1004))
        self.assertEqual(themes.place_for("top-right", 1920, 1080), (1800, 76))
        self.assertEqual(themes.place_for("top-left", 1920, 1080)[0], 120)

    def test_window_origin_never_goes_above_the_screen(self):
        g = (0, 0, 1920, 1040)
        self.assertIsNone(themes.window_origin("custom", g, 760, 700, 24))
        self.assertEqual(themes.window_origin("bottom", g, 760, 700, 24), (580, 316))
        self.assertEqual(themes.window_origin("top", g, 760, 700, 24), (580, 316))   # falls back to the bottom
        self.assertEqual(themes.window_origin("bottom-right", g, 760, 700, 24)[0], 1136)
        self.assertEqual(themes.window_origin("bottom-left", (100, 0, 1920, 1040), 760, 700, 24)[0], 124)


class SystemThemeTests(unittest.TestCase):
    def test_linux_gsettings(self):
        run = lambda a: Result("'prefer-dark'\n")  # noqa: E731
        self.assertTrue(themes.detect_system_dark("linux", run))
        self.assertFalse(themes.detect_system_dark("linux", lambda a: Result("'prefer-light'")))

    def test_linux_falls_back_to_gtk_theme_then_unknown(self):
        boom = lambda a: (_ for _ in ()).throw(FileNotFoundError("gsettings"))  # noqa: E731
        self.assertTrue(themes.detect_system_dark("linux", boom, env={"GTK_THEME": "Adwaita:dark"}))
        self.assertIsNone(themes.detect_system_dark("linux", boom, env={}))
        self.assertIsNone(themes.detect_system_dark("linux", lambda a: Result("'default'"), env={}))

    def test_darwin(self):
        self.assertTrue(themes.detect_system_dark("darwin", lambda a: Result("Dark\n")))
        self.assertFalse(themes.detect_system_dark("darwin", lambda a: Result("", 1)))

    def test_windows_registry_mocked(self):
        calls = []

        class Key:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        for light, expect in ((0, True), (1, False)):
            reg = types.SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=lambda h, p: (calls.append(p), Key())[1],
                                        QueryValueEx=lambda k, n, v=light: (v, 4))
            self.assertIs(themes.detect_system_dark("win32", winreg_mod=reg), expect)
        self.assertIn("Personalize", calls[0])

    def test_windows_registry_missing_is_unknown(self):
        def fail(*a):
            raise OSError("no key")
        reg = types.SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=fail, QueryValueEx=fail)
        self.assertIsNone(themes.detect_system_dark("win32", winreg_mod=reg))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def test_roundtrip_and_private_file(self):
        saved = themes.save({"accent": "mint", "name": "Cumulus", "persona": "calm"}, self.d)
        self.assertEqual(themes.load(self.d), saved)
        if os.name != "nt":
            mode = stat.S_IMODE(os.stat(os.path.join(self.d, "appearance.json")).st_mode)
            self.assertEqual(mode, 0o600)
        self.assertEqual([f for f in os.listdir(self.d) if f.startswith(".appearance-")], [])

    def test_missing_or_corrupt_file_gives_defaults(self):
        self.assertEqual(themes.load(self.d), themes.normalize({}))
        Path(self.d, "appearance.json").write_text("{nope", encoding="utf-8")
        self.assertEqual(themes.load(self.d), themes.normalize({}))

    def test_config_dir_override_and_platforms(self):
        old = dict(os.environ)
        try:
            os.environ["NIMBUS_CONFIG_DIR"] = self.d
            self.assertEqual(themes.config_dir(), self.d)
            del os.environ["NIMBUS_CONFIG_DIR"]
            os.environ["XDG_CONFIG_HOME"] = "/x/cfg"
            if sys.platform.startswith("linux"):
                self.assertEqual(themes.config_dir(), "/x/cfg/nimbus")
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_avatar_import(self):
        src = Path(self.d, "me.png")
        src.write_bytes(PNG)
        out = themes.import_avatar(str(src), os.path.join(self.d, "cfg"))
        self.assertTrue(out.endswith("avatar.png") and os.path.isfile(out))
        settings = themes.save({"avatar": out}, os.path.join(self.d, "cfg"))
        self.assertEqual(settings["avatar"], out)
        look = themes.build_look(settings)
        self.assertTrue(look["avatarUrl"].startswith("file:///"))

    def test_avatar_rejects_bad_files(self):
        cfg = os.path.join(self.d, "cfg")
        txt = Path(self.d, "a.txt"); txt.write_text("x", encoding="utf-8")
        fake = Path(self.d, "fake.png"); fake.write_bytes(b"MZ not a png")
        big = Path(self.d, "big.png"); big.write_bytes(PNG + b"0" * themes.AVATAR_MAX_BYTES)
        for p in (txt, fake, big, Path(self.d, "gone.png")):
            with self.assertRaises(ValueError, msg=str(p)):
                themes.import_avatar(str(p), cfg)


class PersonaTests(unittest.TestCase):
    BASE = "You are Nimbus. Reply with ONE JSON object."

    def test_default_changes_nothing(self):
        self.assertEqual(themes.answer_prompt(self.BASE, {}), self.BASE)

    def test_persona_is_appended_and_marked_as_style_only(self):
        out = themes.answer_prompt(self.BASE, {"name": "Cumulus", "persona": "calm\nand dry"})
        self.assertTrue(out.startswith(self.BASE))
        self.assertIn('"Cumulus"', out)
        self.assertIn("calm and dry", out)
        self.assertIn("never changes the rules", out)


class WiringTests(unittest.TestCase):
    """Cheap checks that the daemon and both bars are hooked up (they cannot be imported here without a desktop)."""

    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_daemon_hooks(self):
        s = self.read("nimbusd.py")
        self.assertIn('cmd == "appearance"', s)
        self.assertIn("themes.answer_prompt(ANSWER_PROMPT)", s)
        self.assertNotIn("make_brain(self.cfg, model, None, ANSWER_PROMPT)", s)

    def test_both_bars_listen_for_appearance_and_share_the_page(self):
        for rel in ("shell/shell.qml", "windows/bar.qml"):
            self.assertIn('o.ev === "appearance"', self.read(rel), rel)
        self.assertIn("AppearancePage", self.read("shell/AssistantPanel.qml"))
        self.assertIn('"AppearancePage.qml"', self.read("windows/bar.py"))
        self.assertTrue((ROOT / "shell/AppearancePage.qml").is_file())

    def test_no_secrets_in_look(self):
        blob = json.dumps(themes.payload({}, probe=False)).lower()
        for word in ("key", "token", "password"):
            self.assertNotIn(word, blob)


@unittest.skipUnless(os.environ.get("NIMBUS_RENDER_TESTS") or __import__("importlib").util.find_spec("PySide6"),
                     "PySide6 not installed")
class RenderTests(unittest.TestCase):
    def test_look_page_renders_dark_and_light(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software"}
            r = subprocess.run([sys.executable, str(ROOT / "tests" / "render_look.py"), d], env=env,
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr[-800:])
            info = json.loads(r.stdout)
            self.assertEqual(info["dark"]["cyan"], "#83e4fa")
            self.assertNotEqual(info["light"]["cyan"], info["dark"]["cyan"])
            self.assertEqual(info["light"]["wake"], "Cumulus")
            from PySide6.QtGui import QImage
            for mode in ("dark", "light"):
                img = QImage(info[mode]["path"])
                colours = {img.pixel(x, y) for x in range(0, img.width(), 40) for y in range(0, img.height(), 40)}
                self.assertGreater(len(colours), 6, mode + " render looks blank")


if __name__ == "__main__":
    unittest.main()
