import os, sys, tempfile, unittest
from unittest import mock

import video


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
        fake = mock.Mock(known_folder=lambda n: r"D:\OneDrive\Videos")
        with mock.patch.object(video, "WIN", True), mock.patch.dict(sys.modules, {"winsys": fake}):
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
