"""Where Nimbus keeps its files on each OS, and safe ways to read and write them.

Linux:   config ~/.config/nimbus, cache ~/.cache, state ~/.local/state/nimbus
Windows: config %APPDATA%\\nimbus, cache and state under %LOCALAPPDATA%\\nimbus

Windows differences handled here: a file another program has open (antivirus, the bar tailing the log, an indexer)
makes os.replace raise PermissionError for a moment, so writes retry; Notepad and PowerShell 5 add a UTF-8 BOM, which
json.load rejects (and a rejected memory file used to be silently replaced by an empty one).

Also: `python win_store.py --import <folder>` copies a Linux ~/.config/nimbus folder into this machine's config
folder without overwriting anything already there.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")


def tf(fmt: str) -> str:
    """strftime format that also works on Windows, which spells "no leading zero" %# instead of %-. The one copy:
    quick.tf and integrations._tf both call it (this module imports neither, so no import cycle). Reads the platform
    at call time, so a test that fakes win32 sees the Windows spelling."""
    return fmt.replace("%-", "%#") if sys.platform.startswith("win") else fmt


def _override(name: str) -> str:
    v = os.environ.get(name, "").strip()
    return os.path.abspath(os.path.expanduser(v)) if v else ""


def data_root() -> str:
    """NIMBUS_DATA if set (a second, separate install: tests, a clone beside the real one), else ""."""
    return _override("NIMBUS_DATA")


def config_dir() -> str:
    """NIMBUS_CONFIG, else <NIMBUS_DATA>/config, else the OS default."""
    if _override("NIMBUS_CONFIG"):
        return _override("NIMBUS_CONFIG")
    if data_root():
        return os.path.join(data_root(), "config")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"), "nimbus")


def cache_dir() -> str:
    """Disposable files (places, transcripts). On Linux this is ~/.cache/nimbus."""
    if data_root():
        return data_root() if WIN else os.path.join(data_root(), "cache")
    if WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus")
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "nimbus")


def state_dir() -> str:
    """Timers and other state that survives restarts."""
    if data_root():
        return os.path.join(data_root(), "state")
    if WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local", "state"), "nimbus")


def log_path(name: str = "nimbus.log") -> str:
    """The daemon log (nimbus.log) or another log. Default: Windows %LOCALAPPDATA%\\nimbus\\<name>, Linux ~/.cache/<name>."""
    if _override("NIMBUS_LOG"):  # winfix-r4:overlay-tests  explicit beats derived: NIMBUS_LOG wins over NIMBUS_DATA for nimbus.log
        if name == "nimbus.log":
            return _override("NIMBUS_LOG")
        if not data_root():   # other logs sit beside it, unless a data root says where they live
            return os.path.join(os.path.dirname(_override("NIMBUS_LOG")), name)
    if data_root():
        return os.path.join(data_root(), name)
    if WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", name)
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), name)


def venv_dir() -> str:
    """The voice/packages venv: NIMBUS_VENV, else <NIMBUS_DATA>/venv, else the installer's default, or ""."""
    if os.environ.get("NIMBUS_VENV"):
        return os.environ["NIMBUS_VENV"]
    if data_root():
        return os.path.join(data_root(), "venv")
    return ""


def tools_dir() -> str:
    """Where media tools (ffmpeg, yt-dlp) are kept."""
    if data_root():
        return os.path.join(data_root(), "media-tools")
    if WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "media-tools")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share"), "nimbus", "media-tools")


def read_text(path: str) -> str:
    """The file as text; UTF-8 with or without a BOM. Raises OSError if it cannot be read."""
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return f.read()


def read_json(path: str, default=None):
    """Parsed JSON, or `default` when the file is missing, locked or not valid JSON."""
    try:
        return json.loads(read_text(path))
    except (OSError, ValueError):
        return default


def replace_file(src: str, dst: str, tries: int = 8) -> None:
    """os.replace that rides out Windows' short sharing violations (PermissionError) on the destination."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.03 * (i + 1))


def write_text_atomic(path: str, text: str, private: bool = False) -> None:
    """Write via a temp file next to `path` so a crash never leaves a half-written file."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"  # per thread: two saves at once must not share one
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if private and not WIN:  # on Windows the per-user %APPDATA% ACL is what protects it
            os.chmod(tmp, 0o600)
        replace_file(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def write_json_atomic(path: str, data, private: bool = False, **kw) -> None:
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, **kw), private)


def rotate_log(path: str, limit: int = 5_000_000) -> None:
    """Keep one old log (path.1). If Windows will not let the log be renamed (another program has it open), cut it
    down to its newest fifth instead so it cannot grow without bound."""
    try:
        if not os.path.exists(path) or os.path.getsize(path) <= limit:
            return
    except OSError:
        return
    try:
        replace_file(path, path + ".1", tries=3)
        return
    except OSError:
        pass
    try:
        with open(path, "rb") as f:
            f.seek(-limit // 5, os.SEEK_END)
            f.readline()  # drop the cut line
            tail = f.read()
        with open(path, "wb") as f:
            f.write(tail)
    except OSError:
        pass


# ---- copying a Linux config folder across

_PATH_KEYS = ("key_file", "password_file")


def _portable(value: str) -> str:
    """A Linux path into the config folder written as ~/.config/nimbus/<file>, which Nimbus maps to this OS's folder."""
    import re
    m = re.match(r"^(?:~|/home/[^/]+|/Users/[^/]+)/\.config/nimbus/(.+)$", value.replace("\\", "/"))
    return f"~/.config/nimbus/{m.group(1)}" if m else value


def import_config(src: str, dest: str | None = None) -> list[str]:
    """Copy config.json, memory.json and key/password files from a Linux ~/.config/nimbus folder at `src` into the
    config folder. Files already there are kept. Absolute Linux paths in config.json become portable ones.
    Returns what was copied."""
    dest = dest or config_dir()
    os.makedirs(dest, exist_ok=True)
    done: list[str] = []
    for name in sorted(os.listdir(src)):
        s, d = os.path.join(src, name), os.path.join(dest, name)
        if not os.path.isfile(s) or os.path.exists(d) or name.endswith((".tmp", ".lock")):
            continue
        if name == "config.json":
            cfg = read_json(s)
            if isinstance(cfg, dict):
                for k in _PATH_KEYS:
                    if isinstance(cfg.get(k), str):
                        cfg[k] = _portable(cfg[k])
                if isinstance(cfg.get("mail"), dict):
                    for k in _PATH_KEYS:
                        if isinstance(cfg["mail"].get(k), str):
                            cfg["mail"][k] = _portable(cfg["mail"][k])
                write_json_atomic(d, cfg, private=True, indent=1)
                done.append(name)
                continue
        shutil.copyfile(s, d)
        done.append(name)
    return done


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--import" and os.path.isdir(sys.argv[2]):
        got = import_config(sys.argv[2])
        print("Copied: " + (", ".join(got) if got else "nothing new") + f" -> {config_dir()}")
    else:
        print("usage: python win_store.py --import <copy of ~/.config/nimbus>")
        sys.exit(2)
