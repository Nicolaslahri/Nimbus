"""aftereffects.py: the transport (fake WebSocket panel), install, paths, config; plus the node tests of the host core
and the CEP panel. Nothing here talks to a real After Effects."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import aftereffects
from aftereffects import AEError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TOKEN = "t" * 64
NODE = shutil.which("node")


class FakePanel:
    """A tiny RFC 6455 server standing in for the CEP panel. behavior(msg, n) -> reply dict | None (silence) | "drop"."""

    def __init__(self, behavior=None, token=TOKEN):
        self.behavior = behavior or (lambda msg, n: {"requestId": msg["requestId"], "success": True, "result": {"echo": msg}})
        self.token, self.seen, self.connections = token, [], 0
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.port = self.srv.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.running = False
        self.srv.close()

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            text = head.decode(errors="replace")
            if f"Authorization: Bearer {self.token}" not in text:
                conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
                return
            key = re.search(r"Sec-WebSocket-Key: (\S+)", text).group(1).encode()
            accept = base64.b64encode(hashlib.sha1(key + GUID).digest())
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            while True:
                msg = json.loads(self._read_frame(conn))
                self.seen.append(msg)
                reply = self.behavior(msg, len(self.seen))
                if reply == "drop":
                    conn.close()
                    return
                if reply is not None:
                    self._send(conn, json.dumps(reply))
        except (OSError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _read(conn, n):
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise OSError("closed")
            buf += chunk
        return buf

    def _read_frame(self, conn):
        b1, b2 = self._read(conn, 2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._read(conn, 2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._read(conn, 8))[0]
        mask = self._read(conn, 4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read(conn, n)))
        if b1 & 0x0F == 0x8:
            raise OSError("close")
        return data.decode()

    @staticmethod
    def _send(conn, text):
        data = text.encode()
        head = bytes([0x81])
        if len(data) < 126:
            head += bytes([len(data)])
        elif len(data) < 65536:
            head += bytes([126]) + struct.pack(">H", len(data))
        else:
            head += bytes([127]) + struct.pack(">Q", len(data))
        conn.sendall(head + data)


class Base(unittest.TestCase):
    def setUp(self):
        aftereffects._conn["ws"] = None
        self.addCleanup(self._drop)
        p = patch.object(aftereffects, "token", return_value=TOKEN)
        p.start()
        self.addCleanup(p.stop)

    def _drop(self):
        ws, aftereffects._conn["ws"] = aftereffects._conn["ws"], None
        if ws:
            ws.close()

    def panel(self, behavior=None, token=TOKEN):
        fp = FakePanel(behavior, token)
        self.addCleanup(fp.close)
        for p in (patch.object(aftereffects, "PORT", fp.port), patch.object(aftereffects, "HOST", "127.0.0.1")):
            p.start()
            self.addCleanup(p.stop)
        return fp


class Transport(Base):
    def test_call_sends_evalcommand_and_returns_result(self):
        fp = self.panel()
        out = aftereffects.call("aeSetupProbe", {"deep": True})
        msg = fp.seen[0]
        self.assertEqual(msg["action"], "evalCommand")
        self.assertEqual(msg["params"], {"function_name": "aeSetupProbe", "args_json": '{"deep": true}'})
        self.assertEqual(out["echo"]["params"]["function_name"], "aeSetupProbe")
        self.assertEqual(aftereffects.last_call["fn"], "aeSetupProbe")
        self.assertTrue(aftereffects.last_call["ok"])

    def test_connection_is_kept(self):
        fp = self.panel()
        aftereffects.call("aePing")
        aftereffects.call("aePing")
        self.assertEqual(fp.connections, 1)

    def test_ping(self):
        fp = self.panel()
        self.assertTrue(aftereffects.ping())
        self.assertEqual(fp.seen[0]["action"], "ping")
        self.assertGreater(aftereffects.ping_ms(), 0)

    def test_ping_false_when_nothing_listens(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        with patch.object(aftereffects, "PORT", port):
            self.assertFalse(aftereffects.ping())
            with self.assertRaises(AEError):
                aftereffects.ping_ms(.3)

    def test_host_error_becomes_aeerror(self):
        self.panel(lambda m, n: {"requestId": m["requestId"], "success": False, "error": "open a composition"})
        with self.assertRaisesRegex(AEError, "open a composition"):
            aftereffects.call("aeSnapshot")

    def test_timeout_says_a_dialog_may_be_open(self):
        self.panel(lambda m, n: None)
        t = time.monotonic()
        with self.assertRaisesRegex(AEError, "After Effects did not answer: a dialog may be open"):
            aftereffects.call("aeSlow", timeout=.4)
        self.assertLess(time.monotonic() - t, 3)
        self.assertIsNone(aftereffects._conn["ws"])                      # the stuck connection is dropped
        self.assertFalse(aftereffects._lock.locked())

    def test_wrong_token_is_a_clear_error(self):
        self.panel(token="other" * 13)
        with self.assertRaisesRegex(AEError, "After Effects panel refused"):
            aftereffects.call("aePing")

    def test_bad_function_names(self):
        for bad in ("", "a b", "x);evil(", "1x"):
            with self.assertRaises(AEError):
                aftereffects.call(bad)

    def test_dropped_edit_is_never_replayed(self):
        fp = self.panel(lambda m, n: "drop")
        with self.assertRaisesRegex(AEError, "No confirmation from After Effects"):
            aftereffects.call("aeMoveLayer", {"layer": 1})
        self.assertEqual(len(fp.seen), 1)

    def test_dropped_read_is_retried_once(self):
        def behavior(m, n):
            return "drop" if n == 1 else {"requestId": m["requestId"], "success": True, "result": {"n": n}}
        fp = self.panel(behavior)
        self.assertEqual(aftereffects.call("aeSnapshot"), {"n": 2})
        self.assertEqual(len(fp.seen), 2)
        self.assertEqual(fp.connections, 2)

    def test_explicit_retry_flag(self):
        def behavior(m, n):
            return "drop" if n == 1 else {"requestId": m["requestId"], "success": True, "result": {"n": n}}
        self.panel(behavior)
        self.assertEqual(aftereffects.call("aeMoveLayer", retry=True), {"n": 2})

    def test_dead_kept_connection_reconnects_before_sending(self):
        fp = self.panel()
        aftereffects.call("aePing")
        aftereffects._conn["ws"].s.close()                                # the kept socket died with After Effects
        aftereffects._conn["ws"].disconnected.wait(2)
        self.assertEqual(aftereffects.call("aeMoveLayer")["echo"]["params"]["function_name"], "aeMoveLayer")
        self.assertEqual(fp.connections, 2)

    def test_one_command_at_a_time(self):
        gate = threading.Event()
        def behavior(m, n):
            if n == 1:
                gate.wait(3)
            return {"requestId": m["requestId"], "success": True, "result": n}
        self.panel(behavior)
        first = threading.Thread(target=lambda: aftereffects.call("aeA"), daemon=True)
        first.start()
        time.sleep(.2)
        with self.assertRaisesRegex(AEError, "still handling the previous command"):
            aftereffects.call("aeB", timeout=.3)
        self.assertTrue(aftereffects.ping())                              # a ping never queues behind a command
        gate.set()
        first.join(3)

    def test_cancel(self):
        self.panel(lambda m, n: None)
        with self.assertRaisesRegex(AEError, "Cancelled"):
            aftereffects.call("aeA", stopped=lambda: True)

    def test_observers_see_calls(self):
        self.panel()
        seen = []
        aftereffects.ON_CALL.append(lambda name, took, ok: seen.append((name, ok)))
        self.addCleanup(aftereffects.ON_CALL.clear)
        aftereffects.call("aePing")
        self.assertEqual(seen, [("aePing", True)])


class Config(unittest.TestCase):
    def test_resolve(self):
        self.assertEqual(aftereffects.resolve_config({}, {}), ("127.0.0.1", 9812))
        self.assertEqual(aftereffects.resolve_config({}, {"host": "192.168.0.9", "port": 9900}), ("192.168.0.9", 9900))
        self.assertEqual(aftereffects.resolve_config({"NIMBUS_AE_HOST": "h", "NIMBUS_AE_PORT": "1234"}, {"host": "x", "port": 5}), ("h", 1234))
        self.assertEqual(aftereffects.resolve_config({"NIMBUS_AE_PORT": "99999"}, {"port": "nope"}), ("127.0.0.1", 9812))

    def test_remote(self):
        for h, remote in (("127.0.0.1", False), ("localhost", False), ("::1", False), ("192.168.0.9", True), ("laptop.local", True)):
            self.assertEqual(aftereffects.is_remote(h), remote, h)
        with patch.object(aftereffects, "HOST", "10.0.0.5"):
            self.assertEqual(aftereffects.app_path(), "")
            self.assertFalse(aftereffects.ae_running())
            self.assertIn("not on this machine", aftereffects.install())

    def test_token_is_premieres(self):
        import premiere
        with patch.object(premiere, "token", return_value="shared") as t:
            self.assertEqual(aftereffects.token(), "shared")
            t.assert_called_once()

    def test_is_ae(self):
        for yes in ("Adobe After Effects 2026 - Untitled Project.aep *", "AfterFX.exe", "after effects"):
            self.assertTrue(aftereffects.is_ae(yes), yes)
        for no in ("", "Adobe Premiere Pro 2026", "Chrome"):
            self.assertFalse(aftereffects.is_ae(no), no)

    def test_defaults(self):
        self.assertEqual(aftereffects.DEFAULT_PORT, 9812)
        self.assertEqual(aftereffects.EXT_ID, "com.nimbus.aftereffects")


class FakeWinreg(types.ModuleType):
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, REG_SZ = "HKCU", "HKLM", 1

    def __init__(self, app_paths=None, fail=()):
        super().__init__("winreg")
        self.written, self.app_paths, self.fail = [], app_paths or {}, set(fail)

    def CreateKey(self, hive, sub):
        ver = int(sub.rsplit(".", 1)[1])
        if ver in self.fail:
            raise OSError("denied")
        outer = self
        class K:
            def __enter__(s): return (hive, sub)
            def __exit__(s, *a): return False
        outer.written.append((hive, sub))
        k = K()
        k.key = (hive, sub)
        return k

    def SetValueEx(self, key, name, _r, kind, value):
        self.written.append((key, name, kind, value))

    def OpenKey(self, hive, sub):
        if (hive, sub.rsplit("\\", 1)[-1]) not in self.app_paths:
            raise OSError("no key")
        outer = self
        class K:
            def __enter__(s): return (hive, sub)
            def __exit__(s, *a): return False
        return K()

    def QueryValueEx(self, key, name):
        return (self.app_paths[(key[0], key[1].rsplit("\\", 1)[-1])], 1)


class Paths(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def touch(self, *parts):
        p = os.path.join(self.dir, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
        return p

    def test_windows_picks_newest_install_and_finds_aerender(self):
        self.touch("Adobe", "Adobe After Effects 2025", "Support Files", "AfterFX.exe")
        newest = self.touch("Adobe", "Adobe After Effects 2026", "Support Files", "AfterFX.exe")
        aerender = self.touch("Adobe", "Adobe After Effects 2026", "Support Files", "aerender.exe")
        with patch.object(aftereffects, "WIN", True), patch.object(aftereffects, "MAC", False), \
             patch.dict(os.environ, {"ProgramFiles": self.dir, "ProgramW6432": self.dir}):
            self.assertEqual(aftereffects.app_path(), newest)
            self.assertEqual(aftereffects.aerender_path(), aerender)

    def test_windows_without_aerender(self):
        self.touch("Adobe", "Adobe After Effects 2026", "Support Files", "AfterFX.exe")
        with patch.object(aftereffects, "WIN", True), patch.object(aftereffects, "MAC", False), \
             patch.dict(os.environ, {"ProgramFiles": self.dir, "ProgramW6432": self.dir}):
            self.assertEqual(aftereffects.aerender_path(), "")

    def test_windows_registry_fallback(self):
        exe = self.touch("Elsewhere", "AfterFX.exe")
        reg = FakeWinreg({("HKLM", "AfterFX.exe"): exe})
        empty = os.path.join(self.dir, "none")
        with patch.object(aftereffects, "WIN", True), patch.object(aftereffects, "MAC", False), \
             patch.dict(os.environ, {"ProgramFiles": empty, "ProgramW6432": empty}), \
             patch.dict(sys.modules, {"winreg": reg}), patch("glob.glob", return_value=[]):
            self.assertEqual(aftereffects.app_path(), exe)
        with patch.object(aftereffects, "WIN", True), patch.object(aftereffects, "MAC", False), \
             patch.dict(sys.modules, {"winreg": FakeWinreg()}), patch("glob.glob", return_value=[]):
            self.assertEqual(aftereffects.app_path(), "")

    def test_mac(self):
        with patch.object(aftereffects, "WIN", False), patch.object(aftereffects, "MAC", True), \
             patch("glob.glob", return_value=["/Applications/Adobe After Effects 2025/Adobe After Effects 2025.app",
                                              "/Applications/Adobe After Effects 2026/Adobe After Effects 2026.app"]):
            self.assertEqual(aftereffects.app_path(), "/Applications/Adobe After Effects 2026/Adobe After Effects 2026.app")

    def test_ext_dir(self):
        with patch.object(aftereffects, "WIN", True), patch.dict(os.environ, {"APPDATA": self.dir}):
            self.assertEqual(aftereffects.ext_dir(), os.path.join(self.dir, "Adobe", "CEP", "extensions", "com.nimbus.aftereffects"))
        with patch.object(aftereffects, "WIN", False):
            self.assertTrue(aftereffects.ext_dir().endswith("Adobe/CEP/extensions/com.nimbus.aftereffects"))

    def test_player_debug_mode_keys_windows(self):
        reg = FakeWinreg(fail=(12,))
        with patch.object(aftereffects, "WIN", True), patch.dict(sys.modules, {"winreg": reg}):
            failed = aftereffects._allow_unsigned_panels()
        self.assertEqual(failed, [12])
        keys = [w[0][1] for w in reg.written if len(w) == 4]
        self.assertEqual(sorted(keys, key=lambda k: int(k.rsplit(".", 1)[1])), [rf"Software\Adobe\CSXS.{v}" for v in sorted(set(range(9, 17)) - {12})])
        self.assertTrue(all(w[1:] == ("PlayerDebugMode", 1, "1") for w in reg.written if len(w) == 4))

    def test_player_debug_mode_keys_mac(self):
        with patch.object(aftereffects, "WIN", False), patch.object(aftereffects, "MAC", True), \
             patch("subprocess.run") as run:
            aftereffects._allow_unsigned_panels()
        self.assertEqual([c.args[0][2] for c in run.call_args_list], [f"com.adobe.CSXS.{v}" for v in range(9, 17)])
        self.assertEqual(run.call_args_list[0].args[0][:2], ["defaults", "write"])

    def test_window_detection(self):
        with patch.object(aftereffects, "WIN", False):
            self.assertTrue(aftereffects.window_is_ae({"class": "AfterFX", "title": "x"}))
            self.assertFalse(aftereffects.window_is_ae({"class": "firefox", "title": "Premiere"}))
            self.assertFalse(aftereffects.window_is_ae(None))


class Install(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.src = os.path.join(self.dir, "panel")
        for rel, text in (("CSXS/manifest.xml", "<m/>"), ("src/index.html", "<html/>"),
                          ("src/host/core.jsx", "function ping(){}"),
                          ("src/host/nimbus/20_zoom.jsx", "function aeZoom(){}"),
                          ("src/host/nimbus/00_core.jsx", "function aeDispatch(){}"),
                          ("src/host/nimbus/10_state.jsx", "function aeSnapshot(){}"),
                          ("src/host/nimbus/notes.txt", "not a script")):
            p = os.path.join(self.src, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        self.dest = os.path.join(self.dir, "ext", "com.nimbus.aftereffects")
        self.unsigned = []
        for p in (patch.object(aftereffects, "PANEL_SRC", self.src),
                  patch.object(aftereffects, "HOST_EXTRAS", os.path.join(self.src, "src", "host", "nimbus")),
                  patch.object(aftereffects, "ext_dir", return_value=self.dest),
                  patch.object(aftereffects, "WIN", False), patch.object(aftereffects, "MAC", True),
                  patch.object(aftereffects, "HOST", "127.0.0.1"),
                  patch.object(aftereffects, "token", return_value=TOKEN),
                  patch.object(aftereffects, "_allow_unsigned_panels", side_effect=lambda: self.unsigned.append(1) or [])):
            p.start()
            self.addCleanup(p.stop)

    def read(self, *rel):
        with open(os.path.join(self.dest, *rel), encoding="utf-8") as f:
            return f.read()

    def test_install_bundles_host_files_in_name_order(self):
        self.assertEqual(aftereffects.install(), "installed")
        host = self.read("src", "host", "aftereffects.jsx")
        self.assertLess(host.index("aeDispatch"), host.index("aeSnapshot"))
        self.assertLess(host.index("aeSnapshot"), host.index("aeZoom"))
        self.assertIn("// ---- nimbus/00_core.jsx", host)
        self.assertNotIn("not a script", host)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "CSXS", "manifest.xml")))
        self.assertEqual(self.read(".nimbus-stamp"), aftereffects._panel_stamp(self.src))
        self.assertEqual(len(self.unsigned), 1)

    def test_current_until_the_panel_changes(self):
        self.assertEqual(aftereffects.install(), "installed")
        self.assertEqual(aftereffects.install(), "current")
        self.assertEqual(len(self.unsigned), 2)                             # PlayerDebugMode refreshed even when current
        self.assertEqual(aftereffects.install(force=True), "installed")
        with open(os.path.join(self.src, "src", "host", "nimbus", "10_state.jsx"), "w") as f:
            f.write("function aeSnapshot(){ return 2 }")
        self.assertEqual(aftereffects.install(), "installed")
        self.assertIn("return 2", self.read("src", "host", "aftereffects.jsx"))
        self.assertFalse(os.path.exists(self.dest + ".old") or os.path.exists(self.dest + ".new"))

    def test_stamp_ignores_itself(self):
        a = aftereffects._panel_stamp(self.src)
        with open(os.path.join(self.src, ".nimbus-stamp"), "w") as f:
            f.write("x")
        self.assertEqual(aftereffects._panel_stamp(self.src), a)

    def test_locked_folder_is_reported_not_raised(self):
        self.assertEqual(aftereffects.install(), "installed")
        with open(os.path.join(self.src, "src", "index.html"), "w") as f:
            f.write("<html>2</html>")
        with patch("os.replace", side_effect=PermissionError("locked")):
            self.assertIn("close After Effects", aftereffects.install())
        self.assertFalse(os.path.exists(self.dest + ".new"))

    def test_other_platforms_and_missing_panel(self):
        with patch.object(aftereffects, "MAC", False), patch.object(aftereffects, "WIN", False):
            self.assertIn("Windows and macOS only", aftereffects.install())
        with patch.object(aftereffects, "PANEL_SRC", os.path.join(self.dir, "nope")):
            self.assertIn("missing", aftereffects.install())

    def test_state(self):
        with patch.object(aftereffects, "app_path", return_value=""):
            self.assertEqual(aftereffects.state(), {"ae": False})
        with patch.object(aftereffects, "app_path", return_value="x"), patch.object(aftereffects, "ae_running", return_value=True), \
             patch.object(aftereffects, "ping", return_value=True):
            self.assertEqual(aftereffects.state(), {"ae": True, "ae_panel": False, "ae_connected": False, "ae_running": True})
            aftereffects.install()
            self.assertEqual(aftereffects.state(), {"ae": True, "ae_panel": True, "ae_connected": True, "ae_running": True})


class RealPanelFiles(unittest.TestCase):
    def test_real_panel_bundle_has_the_core(self):
        src = aftereffects.host_source()
        self.assertIn("function aeDispatch", src)
        self.assertIn("function aeSetupProbe", src)
        self.assertTrue(src.lstrip().startswith("// ---- nimbus/00_core.jsx"))

    def test_manifest(self):
        with open(os.path.join(aftereffects.PANEL_SRC, "CSXS", "manifest.xml"), encoding="utf-8") as f:
            xml = f.read()
        for needle in ('ExtensionBundleId="com.nimbus.aftereffects.bundle"', 'Extension Id="com.nimbus.aftereffects"',
                       'Host Name="AEFT" Version="[22.0,99.9]"', 'RequiredRuntime Name="CSXS" Version="11.0"',
                       "<Menu>Nimbus for After Effects</Menu>", "--enable-nodejs", "--mixed-context", "--allow-file-access-from-files"):
            self.assertIn(needle, xml)
        self.assertNotIn("PPRO", xml)

    def test_licenses_kept(self):
        for name in ("LICENSE", "LICENSE-hetpatel-11.md", "NOTICE"):
            self.assertTrue(os.path.isfile(os.path.join(aftereffects.PANEL_SRC, name)), name)
        self.assertTrue(os.path.isfile(os.path.join(aftereffects.PANEL_SRC, "node_modules", "ws", "LICENSE")))

    def test_no_premiere_command_table_in_the_panel(self):
        for rel in ("panel.js", "host-loader.js", "index.html"):
            with open(os.path.join(aftereffects.PANEL_SRC, "src", rel), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("mcpDispatch", text, rel)
            self.assertNotIn("getProjectState", text, rel)
            self.assertNotIn("premiere.jsx", text, rel)

    def test_host_files_are_es3(self):
        """No let/const/arrow functions/template strings/trailing commas in the ExtendScript this task owns."""
        for rel in ("core.jsx", os.path.join("nimbus", "00_core.jsx")):
            with open(os.path.join(aftereffects.PANEL_SRC, "src", "host", rel), encoding="utf-8") as f:
                code = f.read()
            code = re.sub(r"//[^\n]*", "", code)
            code = re.sub(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'', '""', code)
            code = re.sub(r"/(?![/*])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[gimy]*", "/re/", code)
            self.assertIsNone(re.search(r"\b(?:let|const)\b|=>|`", code), rel)
            self.assertIsNone(re.search(r",\s*[}\]]", code), rel)
            self.assertTrue(all(ord(c) < 127 for c in code), rel + ": non-ASCII (use escapes)")


@unittest.skipUnless(NODE, "node is not installed")
class NodeTests(unittest.TestCase):
    def run_node(self, name):
        r = subprocess.run([NODE, os.path.join(ROOT, "tests", name)], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-3000:])

    def test_host_core(self):
        self.run_node("ae_core.cjs")

    def test_panel(self):
        self.run_node("ae_panel.cjs")


if __name__ == "__main__":
    unittest.main()
