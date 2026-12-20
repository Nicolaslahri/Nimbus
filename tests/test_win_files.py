import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quick
import win_files


def make_lnk(target: str, unicode_path: bool = False) -> bytes:
    """A minimal MS-SHLLINK: header, no ID list, LinkInfo with a local base path."""
    header = bytearray(0x4C)
    struct.pack_into("<I", header, 0, 0x4C)
    struct.pack_into("<I", header, 0x14, 2)  # HasLinkInfo
    base = target.encode("cp1252") + b"\0"
    hsize = 0x24 if unicode_path else 0x1C
    uni = target.encode("utf-16-le") + b"\0\0"
    info = bytearray(hsize)
    struct.pack_into("<III", info, 0, 0, hsize, 1)
    struct.pack_into("<I", info, 16, hsize)
    body = bytes(info) + base
    if unicode_path:
        struct.pack_into("<I", info, 28, len(body))
        body = bytes(info) + base + uni
    struct.pack_into("<I", body_ := bytearray(body), 0, len(body))
    return bytes(header) + bytes(body_)


class WinFilesTests(unittest.TestCase):
    def test_hdrop_roundtrip(self):
        paths = [r"C:\Users\a b\one.txt", r"D:\é\two.png"]
        data = win_files.hdrop_bytes(paths)
        self.assertEqual(struct.unpack("<I", data[:4])[0], 20)
        self.assertEqual(struct.unpack("<I", data[16:20])[0], 1)  # wide
        self.assertTrue(data.endswith(b"\0\0\0\0"))
        with mock.patch.object(win_files.os.path, "abspath", side_effect=lambda p: p):
            self.assertEqual(win_files.parse_hdrop(win_files.hdrop_bytes(paths)), paths)

    def test_lnk_ansi_and_unicode(self):
        with tempfile.TemporaryDirectory() as d:
            for uni in (False, True):
                p = os.path.join(d, f"x{uni}.lnk")
                open(p, "wb").write(make_lnk(r"C:\Docs\report.pdf", uni))
                self.assertEqual(win_files.lnk_target(p), r"C:\Docs\report.pdf")
            junk = os.path.join(d, "junk.lnk")
            open(junk, "wb").write(b"nope")
            self.assertIsNone(win_files.lnk_target(junk))
            self.assertIsNone(win_files.lnk_target(os.path.join(d, "missing.lnk")))

    def test_lnk_base_plus_suffix(self):
        hsize = 0x1C
        info = bytearray(hsize)
        base, suf = b"C:\\Docs\\\0", b"report.pdf\0"
        struct.pack_into("<III", info, 0, 0, hsize, 1)
        struct.pack_into("<I", info, 16, hsize)
        struct.pack_into("<I", info, 24, hsize + len(base))
        body = bytearray(bytes(info) + base + suf)
        struct.pack_into("<I", body, 0, len(body))
        hdr = bytearray(0x4C)
        struct.pack_into("<I", hdr, 0, 0x4C)
        struct.pack_into("<I", hdr, 0x14, 2)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.lnk")
            open(p, "wb").write(bytes(hdr) + bytes(body))
            self.assertEqual(win_files.lnk_target(p), "C:\\Docs\\report.pdf")

    def test_trash_long_path_refused(self):
        with mock.patch.object(win_files, "WIN", True):
            with self.assertRaises(RuntimeError):
                win_files._win_trash("C:\\" + "a" * 300)

    def test_recent_files_windows(self):
        with tempfile.TemporaryDirectory() as d:
            real = os.path.join(d, "real.txt")
            open(real, "w").write("x")
            rec = os.path.join(d, "Recent")
            os.makedirs(rec)
            open(os.path.join(rec, "real.txt.lnk"), "wb").write(make_lnk(real))
            open(os.path.join(rec, "gone.txt.lnk"), "wb").write(make_lnk(os.path.join(d, "gone.txt")))
            with mock.patch.object(win_files, "WIN", True), mock.patch.object(win_files, "recent_dir", return_value=rec):
                got = win_files.recent_files(5)
            self.assertEqual([g["name"] for g in got], ["real.txt"])

    def test_recent_files_linux_xbel(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "my file.txt")
            open(f, "w").write("x")
            os.makedirs(os.path.join(d, "x"))
            xbel = ('<xbel><bookmark href="file://%s" added="a" modified="2026-01-02T00:00:00Z"/>'
                    '<bookmark href="file:///nope/zzz" added="a" modified="2026-01-03T00:00:00Z"/></xbel>'
                    % f.replace(" ", "%20"))
            open(os.path.join(d, "recently-used.xbel"), "w").write(xbel)
            with mock.patch.object(win_files, "WIN", False), mock.patch.dict(os.environ, {"XDG_DATA_HOME": d}):
                got = win_files.recent_files(5)
            self.assertEqual([g["path"] for g in got], [f])

    def test_reveal_windows_command_line(self):
        with tempfile.NamedTemporaryFile(suffix=".txt") as t, mock.patch.object(win_files, "WIN", True), \
                mock.patch.object(win_files.subprocess, "Popen") as pop:
            win_files.reveal(t.name)
        cmd = pop.call_args[0][0]
        self.assertIsInstance(cmd, str)
        self.assertEqual(cmd, f'explorer.exe /select,"{t.name}"')

    def test_reveal_missing(self):
        with self.assertRaises(RuntimeError):
            win_files.reveal("/nonexistent/zzz")

    def test_open_with(self):
        with tempfile.NamedTemporaryFile() as t, mock.patch.object(win_files, "_app_path", return_value=r"C:\x\app.exe"), \
                mock.patch.object(win_files.subprocess, "Popen") as pop:
            win_files.open_with(t.name, "app")
        self.assertEqual(pop.call_args[0][0], [r"C:\x\app.exe", os.path.abspath(t.name)])
        with tempfile.NamedTemporaryFile() as t, mock.patch.object(win_files, "_app_path", return_value=None):
            with self.assertRaises(RuntimeError):
                win_files.open_with(t.name, "nothing")
        with tempfile.NamedTemporaryFile() as t, mock.patch.object(win_files, "WIN", True), \
                mock.patch.object(win_files.subprocess, "Popen") as pop:
            win_files.open_with(t.name)
        self.assertEqual(pop.call_args[0][0][:2], ["rundll32.exe", "shell32.dll,OpenAs_RunDLL"])

    def test_trash_prefers_send2trash(self):
        fake = mock.Mock()
        with tempfile.NamedTemporaryFile() as t, mock.patch.dict(sys.modules, {"send2trash": mock.Mock(send2trash=fake)}):
            win_files.trash(t.name)
        fake.assert_called_once_with(os.path.abspath(t.name))

    def test_trash_fallback_windows(self):
        with tempfile.NamedTemporaryFile() as t, mock.patch.dict(sys.modules, {"send2trash": None}), \
                mock.patch.object(win_files, "WIN", True), mock.patch.object(win_files, "_win_check_bin"), \
                mock.patch.object(win_files, "_win_trash") as w:
            self.assertEqual(win_files.trash(t.name), "SHFileOperation")
        w.assert_called_once()

    def test_trash_missing(self):
        with self.assertRaises(RuntimeError):
            win_files.trash("/nonexistent/zzz")

    def test_ps_quote(self):
        self.assertEqual(win_files._ps_quote("it's"), "'it''s'")

    def test_rules(self):
        def route(t):
            for pat, fn in quick.RULES:
                m = pat.match(t)
                if m:
                    r = fn(m)
                    if r:   # a rule that declines (voice_click's "pick one" outside a grid) falls through to the next
                        return r
        self.assertEqual(route("show my recent files"), {"do": "recent", "first": False})
        self.assertEqual(route("open my most recent file"), {"do": "recent", "first": True})
        self.assertEqual(route("show the last download in the folder"), {"do": "reveal", "name": ""})
        self.assertEqual(route("show report.pdf in explorer"), {"do": "reveal", "name": "report.pdf"})
        self.assertEqual(route("move the last download to the recycle bin"), {"do": "trash_download"})
        self.assertEqual(route("open the last download"), {"do": "last_download"})

    def test_clipboard_card_files(self):
        with mock.patch.object(quick, "clipboard", return_value=""), \
                mock.patch.object(win_files, "clipboard_files", return_value=["/a/b.txt", "/a/c.txt"]):
            say, text = quick.clipboard_card()
        self.assertIn("2 files copied", say)
        self.assertIn("/a/b.txt", text)
        with mock.patch.object(quick, "clipboard", return_value="hello"):
            self.assertEqual(quick.clipboard_card()[0], "hello")


if __name__ == "__main__":
    unittest.main()
