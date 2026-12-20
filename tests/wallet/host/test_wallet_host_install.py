# SPDX-License-Identifier: MIT
"""Installers: manifests for Chrome, Chromium, Brave, Edge, Firefox on Linux and Windows (fake registry), pinning,
uninstall, self-check (including a real launcher ping)."""
import io
import json
import os
import stat
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from wallet.host import install as I  # noqa: E402
from wallet.host.nimbus_native_host import HOST_NAME  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

CID = "abcdefghijklmnopabcdefghijklmnop"
FID = "nimbus-hands@example.org"


class FakeReg:
    HKEY_CURRENT_USER = "HKCU"
    REG_SZ = 1

    def __init__(self):
        self.keys = {}

    def CreateKey(self, root, path):
        self.keys.setdefault((root, path), None)
        return (root, path)

    def SetValue(self, key, sub, typ, value):
        self.keys[key] = value

    def QueryValue(self, root, path):
        if (root, path) not in self.keys or self.keys[(root, path)] is None:
            raise FileNotFoundError(path)
        return self.keys[(root, path)]

    def DeleteKey(self, root, path):
        if (root, path) not in self.keys:
            raise FileNotFoundError(path)
        del self.keys[(root, path)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.home)

    def linux(self, **kw):
        return I.Env(platform="linux", home=self.home, data_dir=os.path.join(self.tmp.name, "data"), **kw)

    def win(self, reg):
        return I.Env(platform="win32", home=self.home, data_dir=os.path.join(self.tmp.name, "winapp"), winreg=reg,
                     python=os.path.join(self.tmp.name, "py", "python.exe"), script=os.path.join(self.tmp.name, "host.py"))


class Manifests(Base):
    def test_chromium_family_pinned_to_one_origin(self):
        for b in I.CHROMIUM_FAMILY:
            m = I.build_manifest(b, "/x/launcher", CID, None)
            self.assertEqual(m["allowed_origins"], [f"chrome-extension://{CID}/"])
            self.assertNotIn("allowed_extensions", m)
            self.assertEqual((m["name"], m["type"]), (HOST_NAME, "stdio"))

    def test_firefox_pinned_to_one_addon(self):
        m = I.build_manifest("firefox", "/x/launcher", None, FID)
        self.assertEqual(m["allowed_extensions"], [FID])
        self.assertNotIn("allowed_origins", m)

    def test_no_wildcards_ever(self):
        for cid in ("*", "chrome-extension://*/", "a" * 31, "A" * 32, "a" * 33, "q" * 32, CID + "/"):
            with self.assertRaises(I.InstallError):
                I.check_ids(cid, None)
        for fid in ("*", "x", "a b@c", "@x", "x@", "{bad}"):
            with self.assertRaises(I.InstallError):
                I.check_ids(None, fid)

    def test_missing_id_raises(self):
        with self.assertRaises(I.InstallError):
            I.build_manifest("chrome", "/x", None, None)
        with self.assertRaises(I.InstallError):
            I.build_manifest("firefox", "/x", CID, None)

    def test_linux_locations(self):
        env = self.linux()
        want = {"chrome": ".config/google-chrome/NativeMessagingHosts", "chromium": ".config/chromium/NativeMessagingHosts",
                "brave": ".config/BraveSoftware/Brave-Browser/NativeMessagingHosts",
                "edge": ".config/microsoft-edge/NativeMessagingHosts", "firefox": ".mozilla/native-messaging-hosts"}
        for b, rel in want.items():
            self.assertEqual(I.manifest_path(env, b), os.path.join(self.home, rel, HOST_NAME + ".json"))

    def test_launcher_pin_and_quoting(self):
        env = self.linux()
        env.python, env.script = "/opt/my python/bin/python3", "/srv/it's/host.py"
        text = I.build_launcher(env, "chrome", CID, None)
        self.assertIn(f"--chrome-origin chrome-extension://{CID}/", text)
        self.assertIn("exec '/opt/my python/bin/python3'", text)
        self.assertIn("\"$@\"", text)
        text = I.build_launcher(env, "firefox", None, FID)
        self.assertIn(f"--firefox-id {FID}", text)

    def test_unsafe_paths_refused(self):
        env = self.linux()
        for bad in ('/a/"b', "/a/%PATH%", "relative/py", "/a\nb"):
            env.python = bad
            with self.assertRaises(I.InstallError):
                I.build_launcher(env, "chrome", CID, None)


class LinuxInstall(Base):
    def test_install_only_detected_browsers(self):
        for d in (".config/google-chrome", ".mozilla"):
            os.makedirs(os.path.join(self.home, d))
        res = I.install(self.linux(), None, CID, FID)
        self.assertEqual({r["browser"] for r in res}, {"chrome", "firefox"})
        self.assertTrue(all(r["ok"] for r in res))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config", "chromium")))

    def test_install_writes_manifest_launcher_modes(self):
        env = self.linux()
        res = I.install(env, ["brave"], CID, None)
        r = res[0]
        m = json.load(open(r["manifest"]))
        self.assertEqual(m["path"], r["launcher"])
        self.assertEqual(m["allowed_origins"], [f"chrome-extension://{CID}/"])
        assert_mode(self, r["launcher"], 0o700)

    def test_skipped_without_id_and_nothing_written(self):
        res = I.install(self.linux(), ["chrome", "firefox"], None, FID)
        by = {r["browser"]: r for r in res}
        self.assertFalse(by["chrome"]["ok"])
        self.assertEqual(by["chrome"]["reason"], "no_extension_id")
        self.assertTrue(by["firefox"]["ok"])
        self.assertFalse(os.path.exists(I.manifest_path(self.linux(), "chrome")))

    def test_env_vars_supply_ids(self):
        os.environ["NIMBUS_CHROME_EXTENSION_ID"] = CID
        try:
            res = I.install(self.linux(), ["chrome"])
        finally:
            os.environ.pop("NIMBUS_CHROME_EXTENSION_ID")
        self.assertTrue(res[0]["ok"])

    def test_dry_run_writes_nothing(self):
        env = self.linux()
        res = I.install(env, ["chrome"], CID, None, dry_run=True)
        self.assertEqual(res[0]["action"], "would_install")
        self.assertFalse(os.path.exists(env.base()))
        self.assertFalse(os.path.exists(res[0]["manifest"]))

    def test_reinstall_is_idempotent_and_updates_pin(self):
        env = self.linux()
        I.install(env, ["chrome"], CID, None)
        other = "p" * 32
        I.install(env, ["chrome"], other, None)
        m = json.load(open(I.manifest_path(env, "chrome")))
        self.assertEqual(m["allowed_origins"], [f"chrome-extension://{other}/"])

    def test_uninstall_removes_ours_only(self):
        env = self.linux()
        I.install(env, ["chrome", "firefox"], CID, FID)
        foreign = os.path.join(self.home, ".config", "chromium", "NativeMessagingHosts")
        os.makedirs(foreign)
        fpath = os.path.join(foreign, HOST_NAME + ".json")
        json.dump({"name": "someone.else", "path": "/bin/true"}, open(fpath, "w"))
        I.uninstall(env)
        self.assertFalse(os.path.exists(I.manifest_path(env, "chrome")))
        self.assertFalse(os.path.exists(I.manifest_path(env, "firefox")))
        self.assertFalse(os.path.exists(I.launcher_path(env, "chrome")))
        self.assertFalse(os.path.exists(I.launcher_path(env, "firefox")))
        self.assertTrue(os.path.exists(fpath))

    def test_uninstall_keeps_launcher_while_family_member_remains(self):
        env = self.linux()
        I.install(env, ["chrome", "brave"], CID, None)
        I.uninstall(env, ["chrome"])
        self.assertTrue(os.path.exists(I.launcher_path(env, "brave")))
        I.uninstall(env, ["brave"])
        self.assertFalse(os.path.exists(I.launcher_path(env, "brave")))


class WindowsInstall(Base):
    def test_registry_and_files(self):
        reg = FakeReg()
        env = self.win(reg)
        res = I.install(env, list(I.BROWSERS), CID, FID)
        self.assertTrue(all(r["ok"] for r in res))
        keys = {k[1] for k in reg.keys}
        self.assertEqual(keys, {p + "\\" + HOST_NAME for p in I._WIN_KEYS.values()})
        for b in I.BROWSERS:
            key = ("HKCU", I._WIN_KEYS[b] + "\\" + HOST_NAME)
            self.assertEqual(reg.keys[key], I.manifest_path(env, b))
            self.assertTrue(os.path.exists(reg.keys[key]))
        cmd = open(I.launcher_path(env, "edge"), newline="").read()
        self.assertTrue(cmd.startswith("@echo off\r\n"))
        self.assertIn(f"--chrome-origin chrome-extension://{CID}/", cmd)
        self.assertTrue(cmd.rstrip().endswith("%*"))

    def test_uninstall_clears_registry(self):
        reg = FakeReg()
        env = self.win(reg)
        I.install(env, ["chrome", "firefox"], CID, FID)
        I.uninstall(env)
        self.assertEqual(reg.keys, {})
        self.assertFalse(os.path.exists(I.manifest_path(env, "chrome")))

    def test_check_detects_registry_problems(self):
        reg = FakeReg()
        env = self.win(reg)
        I.install(env, ["chrome"], CID, None)
        self.assertEqual(I.self_check(env, ["chrome"], ping=False)[0]["problems"], [])
        reg.keys[("HKCU", I._WIN_KEYS["chrome"] + "\\" + HOST_NAME)] = r"C:\evil.json"
        self.assertIn("registry_points_elsewhere", I.self_check(env, ["chrome"], ping=False)[0]["problems"])
        del reg.keys[("HKCU", I._WIN_KEYS["chrome"] + "\\" + HOST_NAME)]
        self.assertIn("registry_missing", I.self_check(env, ["chrome"], ping=False)[0]["problems"])


class SelfCheck(Base):
    def test_not_installed(self):
        r = I.self_check(self.linux(), ["chrome"])[0]
        self.assertEqual((r["installed"], r["ok"]), (False, None))

    def test_healthy_install_with_real_ping(self):
        if sys.platform == "win32":
            self.skipTest("posix launcher")
        env = self.linux()
        I.install(env, ["chrome", "firefox"], CID, FID)
        for r in I.self_check(env, ["chrome", "firefox"], ping=True):
            self.assertEqual(r["problems"], [], r)
            self.assertTrue(r["ok"])

    def test_tampering_is_detected(self):
        env = self.linux()
        I.install(env, ["chrome"], CID, None)
        mp = I.manifest_path(env, "chrome")
        base = json.load(open(mp))

        def probs():
            return I.self_check(env, ["chrome"], ping=False)[0]["problems"]

        def put(m):
            json.dump(m, open(mp, "w"))

        put({**base, "allowed_origins": ["chrome-extension://*/"]})
        self.assertIn("pin_not_exactly_one_extension", probs())
        put({**base, "allowed_origins": [f"chrome-extension://{CID}/", "chrome-extension://" + "p" * 32 + "/"]})
        self.assertIn("pin_not_exactly_one_extension", probs())
        put({**base, "allowed_origins": ["chrome-extension://" + "p" * 32 + "/"]})
        self.assertIn("launcher_pin_mismatch", probs())
        put({**base, "path": "/bin/sh"})
        self.assertIn("path_not_our_launcher", probs())
        put({**base, "allowed_extensions": [FID]})
        self.assertIn("wrong_pin_key", probs())
        put(base)
        os.chmod(base["path"], 0o777)
        self.assertIn("launcher_permissions", probs())
        os.chmod(base["path"], 0o700)
        os.remove(base["path"])
        self.assertIn("launcher_missing", probs())
        open(mp, "w").write("{not json")
        self.assertEqual(probs(), ["manifest_unreadable"])

    def test_ping_fails_when_pin_in_launcher_is_wrong_caller(self):
        if sys.platform == "win32":
            self.skipTest("posix launcher")
        env = self.linux()
        res = I.install(env, ["chrome"], CID, None)
        # a launcher that pins a different extension than the manifest says is a mismatch, caught before the ping
        text = open(res[0]["launcher"]).read().replace(CID, "p" * 32)
        open(res[0]["launcher"], "w").write(text)
        self.assertIn("launcher_pin_mismatch", I.self_check(env, ["chrome"], ping=True)[0]["problems"])


class Cli(Base):
    def run_cli(self, *args, env=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = I.main(list(args), env or self.linux())
        return code, out.getvalue(), err.getvalue()

    def test_install_check_uninstall(self):
        if sys.platform == "win32":
            self.skipTest("posix launcher")
        code, out, _ = self.run_cli("install", "--browser", "chrome", "--chrome-extension-id", CID)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.splitlines()[0])["action"], "installed")
        code, out, _ = self.run_cli("check", "--browser", "chrome")
        self.assertEqual(code, 0, out)
        code, out, _ = self.run_cli("uninstall")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("check", "--browser", "chrome")
        self.assertEqual(code, 1)

    def test_bad_id_exit_2(self):
        code, _, err = self.run_cli("install", "--browser", "chrome", "--chrome-extension-id", "nope")
        self.assertEqual(code, 2)
        self.assertIn("error", err)

    def test_install_without_ids_exits_1(self):
        os.environ.pop("NIMBUS_CHROME_EXTENSION_ID", None)
        code, out, _ = self.run_cli("install", "--browser", "chrome")
        self.assertEqual(code, 1)
        self.assertIn("no_extension_id", out)


class HostProcess(Base):
    """The launcher really starts the host and it enforces the pin on its own."""

    def test_wrong_caller_exits_2_silently(self):
        if sys.platform == "win32":
            self.skipTest("posix launcher")
        import subprocess
        env = self.linux()
        res = I.install(env, ["chrome"], CID, None)
        ping = struct.pack("=I", 15) + b'{"type":"ping"}'
        p = subprocess.run(["/bin/sh", res[0]["launcher"], "chrome-extension://" + "p" * 32 + "/"], input=ping, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, b"")
        p = subprocess.run(["/bin/sh", res[0]["launcher"], f"chrome-extension://{CID}/"], input=ping, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0)
        self.assertIn(b"pong", p.stdout)


if __name__ == "__main__":
    unittest.main()
