"""Instant "open btop" / "open htop": a full-screen terminal program opens in the user's own terminal, no model.

`match(low)` is the speech/text rule (pure). `launch(app)` finds the terminal once (kitty, foot, alacritty, ghostty,
wezterm, konsole, gnome-terminal, xterm; the `terminal` config key wins), remembers it in a small cache file, and starts
the program through the compositor so the window opens where the user is. Nothing here asks a question: opening a
program is never a delete.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

WIN = sys.platform == "win32"

TUI_APPS = frozenset(
    "btop htop top btm bottom glances nvtop nvitop iotop atop bpytop gtop zenith s-tui powertop iftop nethogs bmon "
    "ncdu yazi ranger nnn lf mc vifm tmux zellij cmus ncmpcpp lazygit lazydocker k9s weechat irssi newsboat aerc "
    "neomutt mutt cava fastfetch-live nmtui vim nvim nano helix hx micro".split())
# a plain word that would also be a normal program or a spoken word: only these names are taken as terminal programs
# when they are said alone ("open top" is a terminal program here, "open mc" too)

TERMINALS = ("kitty", "foot", "alacritty", "ghostty", "wezterm", "konsole", "gnome-terminal", "xterm")
_CACHE_NAME = "terminal.json"
_cached: str | None = None


def _cache_path() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "nimbus", _CACHE_NAME)


def detect_terminal(cfg: dict | None = None) -> str | None:
    """The user's terminal program. Config `terminal` first, then the cached answer, then the first one installed
    (found once and remembered, in memory and in ~/.cache/nimbus/terminal.json)."""
    global _cached
    want = str((cfg or {}).get("terminal") or "").strip()
    if want and shutil.which(want.split()[0]):
        return want
    if _cached and shutil.which(_cached):
        return _cached
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            c = str(json.load(f).get("terminal") or "")
        if c and shutil.which(c):
            _cached = c
            return c
    except (OSError, ValueError):
        pass
    env = os.environ.get("TERMINAL", "").strip().split()
    for c in ([env[0]] if env else []) + list(TERMINALS):
        if shutil.which(c):
            _cached = os.path.basename(c)
            try:
                os.makedirs(os.path.dirname(_cache_path()), exist_ok=True)
                with open(_cache_path(), "w", encoding="utf-8") as f:
                    json.dump({"terminal": _cached}, f)
            except OSError:
                pass
            return _cached
    return None


def _utf8_locale() -> bool:
    v = os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE") or os.environ.get("LANG") or ""
    return "utf-8" in v.lower() or "utf8" in v.lower()


def argv_for(term: str, app: str) -> list[str]:
    """The command line that runs `app` inside terminal `term`. The window is titled (and, where the terminal allows,
    classed) with the program's name, so "close btop" finds it: a bare terminal window is just "foot"."""
    name = os.path.basename(term.split()[0])
    base = shlex.split(term)
    if name == "wezterm":
        return base + ["start", "--", app]
    if name in ("gnome-terminal", "kgx"):
        return base + [f"--title={app}", "--", app]
    if name == "foot":
        return base + ["-T", app, "-a", app, app]
    if name == "footclient":
        return base + ["-T", app, "-a", app, app]
    if name == "kitty":
        return base + ["--title", app, "--class", app, app]
    if name == "alacritty":
        return base + ["-T", app, "--class", app, "-e", app]
    if name == "ghostty":
        return base + [f"--title={app}", "-e", app]
    if name == "xterm":
        return base + ["-T", app, "-e", app]
    return base + ["-e", app]


def match(low: str) -> tuple[str, list[dict]] | None:
    """"open btop" -> (say, [open_tui action]). Only a bare program name from TUI_APPS, nothing else in the sentence."""
    if WIN:
        return None
    # speech-to-text splits the names: "B top", "bee top", "H top", "N v top"
    low = re.sub(r"\b(?:b|bee)\s+top\b", "btop", low.lower())
    low = re.sub(r"\b(?:h|aitch|age)\s+top\b", "htop", low)
    low = re.sub(r"\bn\s*v\s+top\b", "nvtop", low)
    low = re.sub(r"[.!?]+$", "", low.strip())
    low = low.strip()
    # "open my terminal with btop", "open a terminal and run htop", "launch terminal running top"
    low = re.sub(r"^((?:please\s+)?(?:open|launch|start|run))(?:\s+up)?\s+(?:a\s+|the\s+|my\s+)?(?:new\s+)?terminal\s+"
                 r"(?:with|and\s+(?:run|open|start)|running|and\s+then\s+(?:run|open))\s+(?:the\s+|my\s+)?([a-z][a-z0-9-]*)(?:\s+please)?$",
                 r"\1 \2", low)
    m = re.fullmatch(r"(?:please\s+)?(?:open|launch|start|run|show(?:\s+me)?)(?:\s+up)?\s+(?:the\s+|my\s+)?([a-z][a-z0-9-]*)"
                     r"(?:\s+(?:in|on|inside|with)\s+(?:a\s+|the\s+|my\s+)?(?:new\s+)?terminal|\s+please)?", low)
    if not m:  # "open my terminal with btop", "open a terminal and run btop", "in my terminal open btop"
        m = re.fullmatch(r"(?:please\s+)?(?:open|launch|start|run)(?:\s+up)?\s+(?:a\s+|the\s+|my\s+)?terminal"
                         r"(?:\s+window)?\s+(?:with|and\s+(?:then\s+)?(?:open|run|start|launch)|then\s+(?:open|run|start|launch)|"
                         r"running|and\s+show(?:\s+me)?)\s+(?:the\s+|my\s+)?([a-z][a-z0-9-]*)(?:\s+please)?", low) \
            or re.fullmatch(r"(?:please\s+)?(?:in|inside)\s+(?:a\s+|the\s+|my\s+)?terminal,?\s+(?:open|launch|start|run)\s+"
                            r"(?:the\s+|my\s+)?([a-z][a-z0-9-]*)(?:\s+please)?", low)
    if not m or m.group(1) not in TUI_APPS:
        return None
    app = m.group(1)
    if not shutil.which(app):
        return None   # not installed: the normal route says so (and offers the install)
    return f"Opening {app}", [{"do": "open_tui", "app": app}]


def _clients() -> list[dict] | None:
    """The compositor's window list, or None where it cannot be asked (not Hyprland): then an open cannot be checked."""
    if WIN or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    try:
        p = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=4)
        return json.loads(p.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _is_it(c: dict, app: str) -> bool:
    want = re.sub(r"[^a-z0-9]", "", app.lower())
    return any(want in re.sub(r"[^a-z0-9]", "", str(c.get(k, "")).lower())
               for k in ("class", "title", "initialClass", "initialTitle"))


# terminals whose argv_for() names the window after the program; for any other the window class is the terminal's own
_TITLED = ("foot", "footclient", "kitty", "alacritty", "ghostty", "xterm", "gnome-terminal", "kgx")


def launch(app: str, cfg: dict | None = None, run=None, clients=None, wait: float = 4.0, settle: float = 0.5) -> str:
    """Start `app` in the user's terminal. `run(cmd_string)` starts a command through the compositor (desktop.hypr_exec).
    Where the window list can be read, a window for `app` must appear within `wait` seconds: a program that exits at once
    or a terminal that never opens is an error with a plain reason, never "done"."""
    app = str(app or "").strip()
    if app not in TUI_APPS or not shutil.which(app):
        raise ValueError(f"{app or 'that'} is not a terminal program I can open")
    term = detect_terminal(cfg)
    if not term:
        raise RuntimeError("no terminal found (kitty, foot, alacritty, ghostty, wezterm, konsole)")
    tname = os.path.basename(term.split()[0])
    argv = argv_for(term, app)
    # btop and other TUIs quit at once without a UTF-8 locale. The program starts from Hyprland's environment, not
    # ours (live 2026-12-21: LANG=en_IN there, not UTF-8, so btop exited 1), so set it unless it is already UTF-8 here.
    if os.name != "nt" and not (_utf8_locale() and os.environ.get("NIMBUS_TRUST_LOCALE")):
        argv = ["env", "LC_ALL=C.UTF-8", "LANG=C.UTF-8"] + argv
    cmd = shlex.join(argv)
    get = clients or _clients
    before = get()
    seen = {c.get("address") for c in before} if before is not None else None
    if run is None:
        import desktop
        run = desktop.hypr_exec
    run(cmd)
    if seen is None:
        return f"opened {app} in {tname}"
    end = time.monotonic() + wait
    while True:
        now = get() or []
        hit = [c for c in now if c.get("address") not in seen
               and (_is_it(c, app) or (tname not in _TITLED and _is_it(c, tname.replace("-", ""))))]
        if hit:
            # a program that quits at once can still flash a window: it must still be there a moment later
            time.sleep(settle)
            if any(c.get("address") == hit[0].get("address") for c in (get() or [])):
                return f"opened {app} in {tname}"
            raise RuntimeError(f"{app} opened in {tname} but quit at once")
        if time.monotonic() >= end:
            break
        time.sleep(0.2)
    raise RuntimeError(f"{app} did not open a window in {tname}; it may have quit at once or {tname} would not start")
