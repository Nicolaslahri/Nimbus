"""updater.py: the file swap, rollback and Windows lock handling, with a fake GitHub zip and a fake locked file."""
import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import updater  # noqa: E402


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr("Nimbus-abc/" + k, v)
    return buf.getvalue()


class Resp:
    def __init__(self, data): self.data = data
    def read(self): return self.data
    def __enter__(self): return self
    def __exit__(self, *a): return False


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        for name, val in (("ROOT", root), ("VERSION_FILE", root / ".version"), ("MANIFEST", root / ".files")):
            p = mock.patch.object(updater, name, val)
            p.start()
            self.addCleanup(p.stop)
        (root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (root / ".version").write_text("old\n")

    def tearDown(self):
        self.tmp.cleanup()

    def apply(self, files):
        with mock.patch("urllib.request.urlopen", return_value=Resp(make_zip(files))):
            updater._apply_copy("newsha", "x/y")

    def test_swap_and_version_last(self):
        self.apply({"a.py": "x = 2\n", "sub/b.py": "y = 1\n", "naïve/ü.txt": "é"})
        self.assertEqual((self.root / "a.py").read_text(), "x = 2\n")
        self.assertTrue((self.root / "sub" / "b.py").exists())
        self.assertEqual(updater.version(), "newsha")
        self.assertIn("naïve/ü.txt", (self.root / ".files").read_text(encoding="utf-8"))
        self.assertFalse((self.root / updater.BACKUP).exists())
        self.assertEqual([p for p in self.root.rglob("*.new")], [])

    def test_bad_python_aborts_before_touching_anything(self):
        with self.assertRaises(SyntaxError):
            self.apply({"a.py": "x = 2\n", "b.py": "def (:\n"})
        self.assertEqual((self.root / "a.py").read_text(), "x = 1\n")
        self.assertEqual(updater.version(), "old")

    def test_locked_file_rolls_back(self):
        (self.root / "b.py").write_text("b = 1\n")
        real = updater._replace
        def flaky(src, dst, tries=6):
            if dst.name == "b.py" and dst.parent == self.root:
                raise PermissionError("locked")
            return real(src, dst, tries)
        with mock.patch.object(updater, "_replace", flaky):
            with self.assertRaises(PermissionError):
                self.apply({"a.py": "x = 2\n", "b.py": "b = 2\n", "c.py": "c = 1\n"})
        self.assertEqual((self.root / "a.py").read_text(), "x = 1\n")
        self.assertEqual((self.root / "b.py").read_text(), "b = 1\n")
        self.assertFalse((self.root / "c.py").exists())
        self.assertEqual(updater.version(), "old")
        self.assertFalse((self.root / updater.BACKUP).exists())

    def test_package_failure_rolls_back(self):
        (self.root / "windows").mkdir()
        (self.root / "windows" / "requirements.txt").write_text("a\n")
        with mock.patch.object(updater, "_sync_packages", return_value=False):
            with self.assertRaises(OSError):
                self.apply({"a.py": "x = 2\n", "windows/requirements.txt": "a\nb\n"})
        self.assertEqual((self.root / "windows" / "requirements.txt").read_text(), "a\n")
        self.assertEqual((self.root / "a.py").read_text(), "x = 1\n")

    def test_crashed_update_is_repaired_next_run(self):
        bk = self.root / updater.BACKUP
        bk.mkdir()
        (bk / "a.py").write_text("x = 1\n")
        (bk / ".created").write_text("c.py")
        (self.root / "a.py").write_text("half new\n")
        (self.root / "c.py").write_text("c\n")
        updater._cleanup()
        self.assertEqual((self.root / "a.py").read_text(), "x = 1\n")
        self.assertFalse((self.root / "c.py").exists())
        self.assertFalse(bk.exists())

    def test_replace_falls_back_to_moving_aside_on_windows(self):
        dst, src = self.root / "d.dll", self.root / "d.dll.new"
        dst.write_text("old"); src.write_text("new")
        calls = []
        real = os.replace
        def fake(a, b):
            calls.append((Path(a).name, Path(b).name))
            if Path(b).name == "d.dll" and Path(a).name == "d.dll.new" and len(calls) <= 6:
                raise PermissionError("in use")
            return real(a, b)
        with mock.patch.object(updater, "WIN", True), mock.patch("os.replace", fake), mock.patch("time.sleep"):
            updater._replace(src, dst)
        self.assertEqual(dst.read_text(), "new")
        self.assertEqual((self.root / "d.dll.old").read_text(), "old")
        (self.root / ".files").write_text("d.dll")
        updater._cleanup()
        self.assertFalse((self.root / "d.dll.old").exists())

    def test_non_windows_permission_error_is_not_retried(self):
        with mock.patch.object(updater, "WIN", False), mock.patch("os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                updater._replace(self.root / "x", self.root / "y")


if __name__ == "__main__":
    unittest.main()
