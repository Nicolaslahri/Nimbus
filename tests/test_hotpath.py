import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hotpath  # noqa: E402


class Counter:
    def __init__(self, value):
        self.n, self.value = 0, value

    def __call__(self):
        self.n += 1
        return list(self.value)


class Scope(unittest.TestCase):
    def setUp(self):
        hotpath.forget_recent()

    def test_one_call_per_request_scope(self):
        c = Counter([{"class": "kitty"}])
        f = hotpath.once_per_request("t1")(c)
        with hotpath.request_scope():
            f(), f(), f()
        self.assertEqual(c.n, 1)
        with hotpath.request_scope():
            f()
        self.assertEqual(c.n, 2)

    def test_outside_a_scope_always_live(self):
        c = Counter([])
        f = hotpath.once_per_request("t2")(c)
        f(), f()
        self.assertEqual(c.n, 2)

    def test_nested_scopes_share_the_outer_one(self):
        c = Counter([])
        f = hotpath.once_per_request("t3")(c)
        g = hotpath.scoped(lambda: (f(), f()))
        with hotpath.request_scope():
            f()
            g()
        self.assertEqual(c.n, 1)

    def test_callers_get_copies(self):
        f = hotpath.once_per_request("t4")(Counter([{"a": 1}]))
        with hotpath.request_scope():
            f()[0]["a"] = 99
            self.assertEqual(f()[0]["a"], 1)

    def test_scope_is_per_thread(self):
        c = Counter([])
        f = hotpath.once_per_request("t5")(c)
        with hotpath.request_scope():
            f()
            t = threading.Thread(target=f)
            t.start(), t.join()
        self.assertEqual(c.n, 2)  # the other thread has no scope: live

    def test_scope_cleared_after_exception(self):
        with self.assertRaises(ValueError):
            with hotpath.request_scope():
                raise ValueError
        self.assertIsNone(getattr(hotpath._local, "scope", None))

    def test_ttl_shares_between_two_requests_but_never_with_live_callers(self):
        c = Counter([{"x": 1}])
        f = hotpath.once_per_request("t6", ttl=5)(c)
        with hotpath.request_scope():
            f()
        with hotpath.request_scope():  # the task right after the voice check: no second call
            f()
        self.assertEqual(c.n, 1)
        f()  # an action running outside a scope looks live ...
        self.assertEqual(c.n, 2)
        hotpath.forget_recent()
        with hotpath.request_scope():
            f()
        self.assertEqual(c.n, 3)

    def test_ttl_expires(self):
        c = Counter([])
        f = hotpath.once_per_request("t7", ttl=0.05)(c)
        with hotpath.request_scope():
            f()
        time.sleep(0.08)
        with hotpath.request_scope():
            f()
        self.assertEqual(c.n, 2)

    def test_seed_answers_without_calling(self):
        c = Counter([{"x": 1}])
        f = hotpath.once_per_request("list_windows")(c)
        with hotpath.request_scope(hotpath.seed(list_windows=[])):
            self.assertEqual(f(), [])
        self.assertEqual(c.n, 0)


class DesktopApps(unittest.TestCase):
    def test_rescans_only_when_a_directory_changes(self):
        with tempfile.TemporaryDirectory() as home:
            apps = Path(home, "applications")
            apps.mkdir()
            (apps / "a.desktop").write_text("[Desktop Entry]\nName=Alpha\n", encoding="utf-8")
            calls = []

            def scan():
                calls.append(1)
                return [(f[:-8], [f[:-8]]) for f in sorted(os.listdir(apps)) if f.endswith(".desktop")]

            with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": home}), mock.patch("os.path.expanduser", lambda p: "/nonexistent"):
                f = hotpath.remember_while_unchanged(scan)
                self.assertEqual(f(), [("a", ["a"])])
                f(), f()
                self.assertEqual(len(calls), 1)
                (apps / "b.desktop").write_text("[Desktop Entry]\nName=Beta\n", encoding="utf-8")
                os.utime(apps, ns=(time.time_ns(), time.time_ns() + 10**9))  # a coarse filesystem clock must not hide it
                self.assertEqual([s for s, _ in f()], ["a", "b"])
                self.assertEqual(len(calls), 2)

    def test_result_is_a_copy(self):
        f = hotpath.remember_while_unchanged(lambda: [("a", ["x"])])
        f()[0][1].append("junk")
        self.assertEqual(f(), [("a", ["x"])])


class SpotifyDisk(unittest.TestCase):
    def test_flatpak_asked_once(self):
        hotpath._spotify_disk.update(t=-1e9, v=False)
        with mock.patch.object(hotpath.shutil, "which", lambda x: "/bin/flatpak" if x == "flatpak" else None), \
                mock.patch.object(hotpath.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(hotpath.spotify_on_disk())
            self.assertTrue(hotpath.spotify_on_disk())
        self.assertEqual(run.call_count, 1)


class WiredIn(unittest.TestCase):
    def test_nimbusd_uses_one_window_list_for_a_whole_request(self):
        import desktop
        import nimbusd
        hotpath.forget_recent()
        n = []
        clients = [{"address": "0x1", "class": "kitty", "title": "~", "at": [0, 0], "size": [1, 1], "workspace": {"name": "1"},
                    "focusHistoryID": 0, "mapped": True}]
        with mock.patch.object(desktop, "hypr", lambda *a: n.append(a) or list(clients)), \
                mock.patch.object(desktop, "SESSION", "hyprland"), mock.patch.object(nimbusd, "WIN", False):
            nimbusd.fast_path("tell claude to fix the build", nimbusd._NoBridge())
            self.assertEqual(len(n), 1)  # find_app_window and the later checks used to list twice
            hotpath.forget_recent()
            n.clear()
            nimbusd.looks_like_command("trim this from 0:10 to 0:45", nimbusd._NoBridge())
            self.assertEqual(len(n), 1)

    def test_fix_names_still_fixes(self):
        import nimbusd
        self.assertEqual(nimbusd.fix_names("tel clod to fix it"), "tell Claude to fix it")
        self.assertEqual(nimbusd.fix_names("open spotty fly"), "open Spotify")

    def test_warm_up_runs_clean_and_fast(self):
        import nimbusd
        took = hotpath.warm_up(nimbusd.fast_path, nimbusd.looks_like_command, nimbusd._NoBridge())
        self.assertLess(took, 2.0)


if __name__ == "__main__":
    unittest.main()
