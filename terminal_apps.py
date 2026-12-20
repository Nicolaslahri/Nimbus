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
import sys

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


def argv_for(term: str, app: str) -> list[str]:
    """The command line that runs `app` inside terminal `term`."""
    name = os.path.basename(term.split()[0])
    base = shlex.split(term)
    if name == "wezterm":
        return base + ["start", "--", app]
    if name in ("gnome-terminal", "kgx"):
        return base + ["--", app]
    if name in ("foot", "footclient", "kitty"):
        return base + [app]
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


def launch(app: str, cfg: dict | None = None, run=None) -> str:
    """Start `app` in the user's terminal. `run(cmd_string)` starts a command through the compositor (desktop.hypr_exec)."""
    app = str(app or "").strip()
    if app not in TUI_APPS or not shutil.which(app):
        raise ValueError(f"{app or 'that'} is not a terminal program I can open")
    term = detect_terminal(cfg)
    if not term:
        raise RuntimeError("no terminal found (kitty, foot, alacritty, ghostty, wezterm, konsole)")
    cmd = shlex.join(argv_for(term, app))
    if run is None:
        import desktop
        run = desktop.hypr_exec
    run(cmd)
    return f"opened {app} in {os.path.basename(term.split()[0])}"
