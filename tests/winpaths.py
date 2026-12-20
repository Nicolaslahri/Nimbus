"""Path helpers that behave the same on Windows and POSIX, for test fixtures that build QML, URLs and shell text.

QML `import "file://C:\\x"` and `source: "file://C:\\x\\a.qml"` are not valid on Windows; the URL must be
file:///C:/x. Always build them with file_url()."""
import os
from pathlib import Path


def file_url(path) -> str:
    """A proper file: URL for a local path (file:///C:/x/y on Windows, file:///x/y on POSIX); `..` is resolved."""
    return Path(os.path.abspath(str(path))).as_uri()


def posix(path) -> str:
    """Forward-slash form of a path, for text that must not carry backslashes (QML strings, JSON, regex)."""
    return Path(str(path)).as_posix()


def assert_mode(case, path, expected, mask=0o777):
    """Assert a POSIX permission mask (0o600 files, 0o700 folders, ...). Skipped on Windows: NTFS has no mode bits
    (os.stat reports 0o666/0o777), the per-user profile ACL is what keeps the file private there."""
    if os.name == "nt":
        return
    import stat as _stat
    case.assertEqual(_stat.S_IMODE(os.stat(str(path)).st_mode) & mask, expected)


def make_symlink(target, link, target_is_directory=False):
    """os.symlink that skips the test, not fails it, where the OS refuses symlinks (Windows without Developer Mode
    or admin: WinError 1314)."""
    import unittest
    try:
        os.symlink(str(target), str(link), target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as e:
        raise unittest.SkipTest("cannot create symlinks here: %s" % e)


def wallet_endpoint(directory, name="wallet"):
    """Where a test wallet service listens: <dir>/<name>.sock (unix socket), or <dir>/<name>.port (loopback TCP, with
    the port in the file) where Python has no AF_UNIX (Windows). Pair with wallet.service.serve(svc, path)."""
    import socket
    try:
        from wallet import service
        tcp = service.use_tcp()   # also true when NIMBUS_WALLET_TCP=1 forces loopback TCP on Linux
    except (ImportError, AttributeError):
        tcp = not hasattr(socket, "AF_UNIX")
    return os.path.join(str(directory), name + (".port" if tcp else ".sock"))
