import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import os
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

import media_jobs
import media_tools
import video


class WindowsInstaller(unittest.TestCase):
    def test_settle_retries_locked_rename_on_windows(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            return "ok"
        with mock.patch.object(video, "WIN", True), mock.patch("time.sleep"):
            self.assertEqual(media_tools.settle(flaky), "ok")
        self.assertEqual(len(calls), 3)

    def test_settle_does_not_retry_on_linux(self):
        with mock.patch.object(video, "WIN", False):
            with self.assertRaises(PermissionError):
                media_tools.settle(mock.Mock(side_effect=PermissionError))

    def test_zip_unpack_case_insensitive_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            archive = tmp/"f.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("ffmpeg-x/bin/FFmpeg.EXE", b"exe")
            out = tmp/"out"
            out.mkdir()
            media_tools.unpack(archive, out)
            self.assertEqual((out/media_tools.TOOLS["ffmpeg"]).read_bytes(), b"exe")
            self.assertFalse(archive.exists())

    def test_offline_refresh_keeps_installed_copy(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(media_tools, "ROOT", Path(tmp)):
            version = "a"*64
            exe = Path(tmp)/"yt-dlp"/version/media_tools.TOOLS["yt-dlp"]
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"x")
            pointer = Path(tmp)/"yt-dlp"/"current"
            pointer.write_text(version, encoding="utf-8")
            old = 1
            os.utime(pointer, (old, old))
            with mock.patch.object(media_tools, "release", side_effect=urllib.error.URLError("offline")):
                self.assertEqual(media_tools.ensure("yt-dlp", mock.Mock()), exe)

    def test_low_disk_space_blocks_download(self):
        entry = ("https://github.com/yt-dlp/yt-dlp/releases/download/d/yt-dlp", "yt-dlp", 10**9, "sha256:"+"0"*64)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(media_tools, "ROOT", Path(tmp)), \
             mock.patch.object(media_tools, "release", return_value=[entry]), \
             mock.patch("shutil.disk_usage", return_value=mock.Mock(free=10**6)), \
             mock.patch("urllib.request.urlopen") as get:
            with self.assertRaisesRegex(video.VideoError, "disk space"):
                media_tools.ensure("yt-dlp", mock.Mock())
            get.assert_not_called()

    def test_metadata_retried_once(self):
        with mock.patch.object(media_tools, "metadata", side_effect=[urllib.error.URLError("x"), {"a": 1}]), \
             mock.patch("time.sleep"):
            self.assertEqual(media_tools.fetch("https://x"), {"a": 1})


class WindowsJobs(unittest.TestCase):
    def test_cleanup_survives_locked_file(self):
        job = media_jobs.Job(mock.Mock(), "grade", {}, "", "")
        self.assertTrue(job.work._ignore_cleanup_errors)
        job.work.cleanup()

    def test_unlink_reports_open_file(self):
        with mock.patch("os.unlink", side_effect=PermissionError):
            with self.assertRaisesRegex(video.VideoError, "open in another program"):
                media_jobs.Job.unlink("x.mp4")


if __name__ == "__main__":
    unittest.main()
