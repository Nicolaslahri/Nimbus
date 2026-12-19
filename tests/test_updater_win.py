"""updater.py: Windows lock handling (retry, move aside, leftovers). The swap/rollback/recovery flow is in test_updater.py."""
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
        updater._cleanup_leftovers()
        self.assertFalse((self.root / "d.dll.old").exists())

    def test_non_windows_permission_error_is_not_retried(self):
        with mock.patch.object(updater, "WIN", False), mock.patch("os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                updater._replace(self.root / "x", self.root / "y")


if __name__ == "__main__":
    unittest.main()
