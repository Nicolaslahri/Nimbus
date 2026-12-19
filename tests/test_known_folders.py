"""Known folders under OneDrive redirection (winfix-r2:onedrive). Windows is mocked."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import known_folders  # noqa: E402


class Linux(unittest.TestCase):
    def test_xdg_user_dirs_file(self):
        with tempfile.TemporaryDirectory() as h:
            os.makedirs(h + "/.config")
            open(h + "/.config/user-dirs.dirs", "w").write('XDG_PICTURES_DIR="$HOME/Bilder"\nXDG_VIDEOS_DIR="$HOME/vids"\n')  # winfix-r3:tests absolute on any OS
            with mock.patch.dict(os.environ, {"HOME": h, "USERPROFILE": h}, clear=False), \
                    mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "XDG_PICTURES_DIR": "", "XDG_VIDEOS_DIR": ""}), \
                    mock.patch.object(sys, "platform", "linux"):
                self.assertEqual(known_folders.get("Pictures"), h + "/Bilder")
                self.assertEqual(known_folders.get("videos"), h + "/vids")
                self.assertEqual(known_folders.get("music"), os.path.join(h, "Music"))

    def test_fallback(self):
        with tempfile.TemporaryDirectory() as h, mock.patch.dict(os.environ, {"HOME": h, "USERPROFILE": h, "XDG_CONFIG_HOME": ""}), \
                mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(known_folders.get("pictures"), os.path.join(h, "Pictures"))


class Windows(unittest.TestCase):
    ONE = r"C:\Users\n\OneDrive\Pictures"

    def test_win_branch_used(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(known_folders, "_win", return_value=self.ONE):
            self.assertEqual(known_folders.get("pictures"), self.ONE)

    def test_win_failure_falls_back(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(known_folders, "_win", side_effect=OSError):
            self.assertEqual(known_folders.get("videos"), os.path.join(os.path.expanduser("~"), "Videos"))

    def test_consumers_follow_redirection(self):
        import video
        with mock.patch.object(known_folders, "_win", return_value=self.ONE), mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(video.user_folder("Pictures"), self.ONE)

    def test_open_command_maps_home_folder(self):
        import desktop
        with mock.patch.object(known_folders, "get", side_effect=lambda n: r"D:\OD\\" + n):
            cmd = desktop._win_open_command("~/Desktop/sub")
            self.assertIn(r"D:\OD\Desktop", cmd.replace("\\\\", "\\"))
            self.assertIn("xdg-open", cmd)
            self.assertNotIn("~", cmd)


if __name__ == "__main__":
    unittest.main()
