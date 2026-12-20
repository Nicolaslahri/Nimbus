import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

import memory
import quick
import win_store


class Store(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = mock.patch.dict(os.environ)  # winfix-r2: ambient NIMBUS_* of a real install must not leak in
        p.start()
        self.addCleanup(p.stop)
        for k in ("NIMBUS_DATA", "NIMBUS_CONFIG", "NIMBUS_STATE", "NIMBUS_CACHE", "NIMBUS_VENV"):
            os.environ.pop(k, None)

    def test_windows_dirs(self):
        env = {"APPDATA": r"C:\Roam", "LOCALAPPDATA": r"C:\Loc"}
        with mock.patch.object(win_store, "WIN", True), mock.patch.dict(os.environ, env):
            self.assertEqual(win_store.config_dir(), os.path.join(r"C:\Roam", "nimbus"))
            self.assertEqual(win_store.cache_dir(), os.path.join(r"C:\Loc", "nimbus"))

    def test_linux_dirs(self):
        with mock.patch.object(win_store, "WIN", False), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x"}):
            self.assertEqual(win_store.config_dir(), os.path.join("/x", "nimbus"))

    def test_nimbus_data_override(self):
        for win in (True, False):
            env = {"NIMBUS_DATA": self.d, "NIMBUS_CONFIG": "", "NIMBUS_LOG": "",  # winfix-r4:overlay-tests explicit log beats data root
                    "APPDATA": r"C:\Roam", "LOCALAPPDATA": r"C:\Loc"}
            with mock.patch.object(win_store, "WIN", win), mock.patch.dict(os.environ, env):
                self.assertEqual(win_store.config_dir(), os.path.join(self.d, "config"))
                self.assertEqual(win_store.state_dir(), os.path.join(self.d, "state"))
                self.assertEqual(win_store.log_path(), os.path.join(self.d, "nimbus.log"))
                self.assertEqual(win_store.tools_dir(), os.path.join(self.d, "media-tools"))
                self.assertEqual(win_store.venv_dir(), os.path.join(self.d, "venv"))
                self.assertTrue(win_store.cache_dir().startswith(self.d))
                os.environ["NIMBUS_CONFIG"] = os.path.join(self.d, "cfg")
                self.assertEqual(win_store.config_dir(), os.path.join(self.d, "cfg"))

    def test_bom_json(self):
        p = os.path.join(self.d, "a.json")
        open(p, "wb").write(b"\xef\xbb\xbf" + json.dumps({"a": 1}).encode())
        self.assertEqual(win_store.read_json(p), {"a": 1})
        self.assertEqual(win_store.read_json(p + "x", 5), 5)

    def test_memory_survives_bom_and_roundtrips(self):
        p = os.path.join(self.d, "memory.json")
        open(p, "wb").write(b"\xef\xbb\xbf" + json.dumps({"facts": [{"text": "Likes tea"}], "slots": {}}).encode())
        with mock.patch.object(memory, "PATH", p):
            self.assertEqual(memory.facts(), ["Likes tea"])
            memory.remember("Prefers Celsius")
            self.assertIn("Prefers Celsius", memory.facts())

    def test_replace_retries_permission_error(self):
        calls = []
        real = os.replace

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError
            real(a, b)
        p = os.path.join(self.d, "f.json")
        with mock.patch("os.replace", flaky), mock.patch("time.sleep"):
            win_store.write_json_atomic(p, {"k": 1})
        self.assertEqual(json.load(open(p)), {"k": 1})
        self.assertEqual(len(calls), 3)
        self.assertEqual(os.listdir(self.d), ["f.json"])

    def test_concurrent_writes_do_not_collide(self):
        p = os.path.join(self.d, "c.json")
        errs = []

        def go(i):
            try:
                for _ in range(30):
                    win_store.write_json_atomic(p, {"i": i})
            except OSError as e:
                errs.append(e)
        ts = [threading.Thread(target=go, args=(i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(os.listdir(self.d), ["c.json"])

    def test_rotate_falls_back_to_truncate_when_locked(self):
        p = os.path.join(self.d, "n.log")
        open(p, "w").write("".join(f"line {i}\n" for i in range(1000)))
        with mock.patch("os.replace", side_effect=PermissionError), mock.patch("time.sleep"):
            win_store.rotate_log(p, limit=1000)
        self.assertLess(os.path.getsize(p), 400)
        self.assertTrue(open(p).read().endswith("line 999\n"))

    def test_rotate_renames(self):
        p = os.path.join(self.d, "n.log")
        open(p, "w").write("x" * 50)
        win_store.rotate_log(p, limit=10)
        self.assertTrue(os.path.exists(p + ".1"))

    def test_import_linux_config(self):
        src, dst = os.path.join(self.d, "src"), os.path.join(self.d, "dst")
        os.makedirs(src)
        json.dump({"key_file": "/home/nick/.config/nimbus/7-key", "mail": {"password_file": "~/.config/nimbus/mp"},
                   "port": 1}, open(os.path.join(src, "config.json"), "w"))
        open(os.path.join(src, "memory.json"), "w").write("{}")
        os.makedirs(dst)
        open(os.path.join(dst, "memory.json"), "w").write('{"keep": 1}')
        done = win_store.import_config(src, dst)
        self.assertEqual(done, ["config.json"])
        cfg = json.load(open(os.path.join(dst, "config.json")))
        self.assertEqual(cfg["key_file"], "~/.config/nimbus/7-key")
        self.assertEqual(cfg["port"], 1)
        self.assertEqual(open(os.path.join(dst, "memory.json")).read(), '{"keep": 1}')


class Notes(unittest.TestCase):
    def test_note_after_file_without_trailing_newline(self):
        # Notes moved into notes.py (daily files in a notes folder); the single-file layout is only read as a fallback.
        # Keep the intent: a new note is one clean line, and an old single file without a final newline still reads.
        import notes
        d = tempfile.mkdtemp()
        p = os.path.join(d, "n.md")
        with open(p, "wb") as f:
            f.write(b"- 2026-01-01 10:00  old")
        with mock.patch.dict(os.environ, {"NIMBUS_NOTES_DIR": os.path.join(d, "vault")}), \
                mock.patch.object(notes, "legacy_file", return_value=p):
            notes._cache.clear()
            quick.add_note("new\nline")
            got = quick.read_notes(5)
            notes._cache.clear()
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].endswith("· New line"), got)
        self.assertEqual(got[1], "2026-01-01 10:00 · old")


if __name__ == "__main__":
    unittest.main()
