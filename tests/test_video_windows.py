import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os, sys, tempfile, unittest
from unittest import mock

import video


class TrimBounds(unittest.TestCase):  # winfix-r2:tests-premiere
    def _trim(self, start, end=None):
        with mock.patch.object(video, "probe", return_value={"duration": 60.0, "has_video": True, "has_audio": True}):
            return video.trim("/x/a.mp4", start, end)

    def test_start_past_the_end_says_how_long_the_video_is(self):
        for end in (None, "", 90):
            with self.assertRaises(video.VideoError) as c:
                self._trim(75, end)
            self.assertIn("only", str(c.exception))
            self.assertNotIn("before the start", str(c.exception))

    def test_end_before_start_still_reported(self):
        with self.assertRaises(video.VideoError) as c:
            self._trim(30, 10)
        self.assertIn("before the start", str(c.exception))


class WindowsPaths(unittest.TestCase):
    def setUp(self):
        video._ffmpeg_found.clear()
        self.addCleanup(video._ffmpeg_found.clear)

    def test_winget_package_folder_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg_x", "ffmpeg-7-full_build", "bin", "ffmpeg.exe")
            os.makedirs(os.path.dirname(exe))
            open(exe, "w").close()
            with mock.patch.object(video, "WIN", True), mock.patch.dict(os.environ, {"LOCALAPPDATA": d}), \
                    mock.patch("shutil.which", return_value=None), mock.patch("media_tools.installed", return_value=None):
                self.assertEqual(video.ffmpeg_path(), exe)

    def test_found_path_is_cached(self):
        with mock.patch("media_tools.installed", return_value=None), mock.patch("shutil.which", return_value=sys.executable) as w:
            video.ffmpeg_path(); video.ffmpeg_path()
            self.assertEqual(w.call_count, 1)

    def test_user_folder_uses_known_folder_on_windows(self):
        import known_folders  # winfix-r2:onedrive
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(known_folders, "_win", return_value=r"D:\OneDrive\Videos"):
            self.assertEqual(video.user_folder("Videos"), r"D:\OneDrive\Videos")

    def test_user_folder_linux(self):
        self.assertEqual(video.user_folder("Videos"), os.path.join(os.path.expanduser("~"), "Videos"))

    def test_pythonw_swapped_for_python(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("pythonw.exe", "python.exe"):
                open(os.path.join(d, n), "w").close()
            with mock.patch.object(video, "WIN", True), mock.patch.object(sys, "executable", os.path.join(d, "pythonw.exe")), \
                    mock.patch.dict(os.environ, {"NIMBUS_VENV": "", "LOCALAPPDATA": d, "APPDATA": d}):
                self.assertEqual(video.venv_python(), os.path.join(d, "python.exe"))


if __name__ == "__main__":
    unittest.main()
