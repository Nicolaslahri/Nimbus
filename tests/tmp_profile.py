"""One place that points every per-user location at a temp folder, so a test can never read or write the real
profile on any OS (Linux ~/.config, macOS, Windows %APPDATA%, %LOCALAPPDATA%, %USERPROFILE%).

    class T(unittest.TestCase):
        def setUp(self):
            self.profile = tmp_profile.isolate(self)        # temp root, env patched, cleaned up after the test
            self.d = self.profile                             # config lands in <root>/nimbus on every OS

`isolate(case, root=None, data=False)`:
  root   use this folder (default: a fresh temp dir removed by addCleanup).
  data   True: also set NIMBUS_DATA=<root>/data, the "second install" layout (config/state/venv under it).
         False: classic per-OS layout, config at <root>/nimbus (APPDATA and XDG_CONFIG_HOME both = root).
Returns the root path. Works with unittest.TestCase and plain objects exposing addCleanup."""
import os
import tempfile
from unittest import mock

# every variable the product, or the code it shells out to, derives a per-user path from
_CLEARED = ("NIMBUS_CONFIG", "NIMBUS_CONFIG_DIR", "NIMBUS_DATA", "NIMBUS_VENV", "NIMBUS_STATE", "NIMBUS_CACHE",
            "XDG_RUNTIME_DIR", "XDG_PICTURES_DIR", "XDG_VIDEOS_DIR")


def profile_env(root: str, data: bool = False) -> dict:
    """The environment overrides for a profile rooted at `root` (all values are paths under it)."""
    j = os.path.join
    env = {
        "HOME": root, "USERPROFILE": root, "HOMEDRIVE": os.path.splitdrive(root)[0] or "", "HOMEPATH": os.path.splitdrive(root)[1] or root,
        "APPDATA": root, "LOCALAPPDATA": j(root, "local"),
        "XDG_CONFIG_HOME": root, "XDG_STATE_HOME": j(root, "state"), "XDG_CACHE_HOME": j(root, "cache"),
        "XDG_DATA_HOME": j(root, "share"), "NIMBUS_NOTES_DIR": j(root, "notes"),
    }
    # git: ignore the user's and the machine's config (core.autocrlf on Windows rewrites fixture blobs, hooks, identity)
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"})
    if data:
        env["NIMBUS_DATA"] = j(root, "data")
    return env


def patch(root: str, data: bool = False):
    """A started mock.patch.dict over os.environ; call .stop() (or addCleanup) to restore."""
    p = mock.patch.dict(os.environ, profile_env(root, data))
    p.start()
    for k in _CLEARED:
        if k == "NIMBUS_DATA" and data:
            continue
        os.environ.pop(k, None)
    return p


def isolate(case, root=None, data: bool = False) -> str:
    """Point the process at a temp profile for the duration of `case`; returns the root."""
    if root is None:
        td = tempfile.TemporaryDirectory(prefix="nimbus-profile-")
        case.addCleanup(td.cleanup)
        root = td.name
    p = patch(root, data)
    case.addCleanup(p.stop)
    return root


_installed = None


def install() -> str:
    """Point the whole process at one throwaway profile (idempotent; removed at exit). Call it before importing product
    modules that compute a per-user path at import time. Returns the root. NIMBUS_TEST_REAL_PROFILE=1 turns it off."""
    global _installed
    if _installed is None:
        if os.environ.get("NIMBUS_TEST_REAL_PROFILE") == "1":
            _installed = ""
            return _installed
        import atexit
        import shutil
        _installed = tempfile.mkdtemp(prefix="nimbus-test-profile-")
        atexit.register(shutil.rmtree, _installed, True)
        os.environ.update(profile_env(_installed))
    return _installed
