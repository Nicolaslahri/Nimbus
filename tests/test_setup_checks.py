"""Setup checklist on Windows, with a fake winreg and patched sys.platform."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import json
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import setup_checks as sc


class FakeKey:
    def __init__(self, tree, path):
        self.tree, self.path = tree, path

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_winreg(tree):
    """tree: {path: {value: data}}; subkeys are paths that start with the parent path + backslash."""
    m = types.SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", HKEY_CURRENT_USER="HKCU")

    def full(root, path):
        return root + "|" + path if isinstance(root, str) else root.path + "\\" + path

    def OpenKey(root, path):
        f = full(root, path)
        if f not in tree and not any(k.startswith(f + "\\") for k in tree):
            raise OSError("missing")
        return FakeKey(tree, f)

    def EnumKey(k, i):
        subs = sorted({x[len(k.path) + 1:].split("\\")[0] for x in tree if x.startswith(k.path + "\\")})
        if i >= len(subs):
            raise OSError("done")
        return subs[i]

    def QueryValueEx(k, name):
        try:
            return (tree[k.path][name], 1)
        except KeyError:
            raise OSError("no value")
    m.OpenKey, m.EnumKey, m.QueryValueEx = OpenKey, EnumKey, QueryValueEx
    return m


CAP = "HKLM|" + sc._CAPTURE


class Mic(unittest.TestCase):
    def run_state(self, tree, win=True):
        sc.forget()
        with patch.object(sys, "platform", "win32" if win else "linux"), \
                patch.dict(sys.modules, {"winreg": fake_winreg(tree)}):
            return sc.mic_state()

    def test_active_device(self):
        self.assertEqual(self.run_state({CAP + "\\{a}": {"DeviceState": 1}}), "ok")

    def test_only_disabled(self):
        self.assertEqual(self.run_state({CAP + "\\{a}": {"DeviceState": 4}, CAP + "\\{b}": {"DeviceState": 8}}), "none")

    def test_blocked_by_privacy(self):
        tree = {CAP + "\\{a}": {"DeviceState": 1}, "HKCU|" + sc._CONSENT: {"Value": "Deny"}}
        self.assertEqual(self.run_state(tree), "blocked")

    def test_allowed_consent(self):
        tree = {CAP + "\\{a}": {"DeviceState": 1}, "HKLM|" + sc._CONSENT: {"Value": "Allow"}}
        self.assertEqual(self.run_state(tree), "ok")

    def test_not_windows(self):
        self.assertIsNone(self.run_state({}, win=False))


class SignIn(unittest.TestCase):
    def test_env_and_files(self):
        with tempfile.TemporaryDirectory() as h, patch.dict(os.environ, {"HOME": h, "USERPROFILE": h}, clear=True):
            self.assertFalse(sc.claude_signed_in())
            with patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "x"}):
                self.assertTrue(sc.claude_signed_in())
            os.makedirs(os.path.join(h, ".claude"))
            open(os.path.join(h, ".claude", ".credentials.json"), "w").write("{}")
            self.assertFalse(sc.claude_signed_in())  # empty object is no login
            open(os.path.join(h, ".claude", ".credentials.json"), "w").write('{"claudeAiOauth":{"accessToken":"t"}}')
            self.assertTrue(sc.claude_signed_in())

    def test_claude_json_account(self):
        with tempfile.TemporaryDirectory() as h, patch.dict(os.environ, {"HOME": h, "USERPROFILE": h}, clear=True):
            json.dump({"oauthAccount": {"emailAddress": "a"}}, open(os.path.join(h, ".claude.json"), "w"))
            self.assertTrue(sc.claude_signed_in())

    def test_argv_survives_quotes(self):
        argv = sc.signin_argv(r"C:\Users\O'Neil\AppData\Roaming\npm\claude.cmd")
        script = base64.b64decode(argv[-1]).decode("utf-16-le")
        self.assertIn(r"& 'C:\Users\O''Neil\AppData\Roaming\npm\claude.cmd'", script)
        self.assertEqual(argv[argv.index("-EncodedCommand") - 1], "Bypass")

    def test_install_script(self):
        script = base64.b64decode(sc.signin_argv(None)[-1]).decode("utf-16-le")
        self.assertIn("Tls12", script)
        self.assertIn("claude.ai/install.ps1", script)


class Extras(unittest.TestCase):
    def test_premiere_error_only_when_failed(self):
        sc.forget()
        with patch.object(sc, "ffmpeg_ready", return_value=False), patch.object(sc, "voice_packages", return_value=False), \
                patch.object(sc, "mic_state", return_value="none"), patch.object(sc, "panel_result", "could not update"):
            e = sc.extras()
        self.assertEqual(e, {"ffmpeg": False, "voice_packages": False, "mic": "none", "premiere_error": "could not update"})
        with patch.object(sc, "ffmpeg_ready", return_value=None), patch.object(sc, "voice_packages", return_value=None), \
                patch.object(sc, "mic_state", return_value=None), patch.object(sc, "panel_result", "installed"):
            self.assertEqual(sc.extras(), {})

    def test_fix_mic_opens_right_page(self):
        opened = []
        with patch.object(sys, "platform", "win32"), patch.object(sc, "mic_state", return_value="blocked"):
            sc.fix("mic", opener=opened.append)
        with patch.object(sys, "platform", "win32"), patch.object(sc, "mic_state", return_value="none"):
            sc.fix("mic", opener=opened.append)
        self.assertEqual(opened, ["ms-settings:privacy-microphone", "ms-settings:sound"])

    def test_fix_premiere_records_result(self):
        import premiere
        with patch.object(premiere, "install", return_value="could not update the panel while Premiere is open"):
            msg = sc.fix("premiere")
        self.assertIn("Could not", msg)
        self.assertTrue(sc.extras().get("premiere_error"))
        with patch.object(premiere, "install", return_value="current"):
            self.assertEqual(sc.fix("premiere"), "")
        self.assertNotIn("premiere_error", sc.extras())


if __name__ == "__main__":
    unittest.main()
