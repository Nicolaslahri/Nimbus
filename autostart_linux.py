"""Settings > General > Launch at login on Linux: read and toggle what install.sh's step_autostart created.

install.sh starts Nimbus one of two ways: a line in the Hyprland config (hyprland.lua / hypr-user.lua:
`hl.on("hyprland.start", function() hl.exec_cmd("qs -p DIR/shell -n -d") end)`, or hyprland.conf: `exec-once = qs -p ...`),
or ~/.config/autostart/nimbus.desktop on other desktops. This reads the same place and flips it:
  Hyprland line   off = the line is commented with a marker (`-- nimbus-off: ` or `# nimbus-off: `); on = the marker goes.
  XDG file        off = the file is deleted;                  on = it is written again.
Nothing else in those files is touched. Command line: `python3 autostart_linux.py status|on|off` prints {"on": bool}.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent
MARK = "nimbus-off: "
EXEC_LINE = re.compile(r'(exec-once\s*=|hyprland\.start|exec_cmd\s*\()')
IS_SHELL_CMD = re.compile(r'(qs|quickshell)\s+-p\s+\S*/shell\b')


def start_command(shell_dir: Path | None = None) -> str:
    qs = "qs" if shutil.which("qs") or not shutil.which("quickshell") else "quickshell"
    return f"{qs} -p {(shell_dir or DIR / 'shell')} -n -d"


def _configs(home: Path) -> list[Path]:
    """Same order as install.sh: Caelestia's user file, then hyprland.lua, hyprland.conf and the other .conf files."""
    c = home / ".config"
    out = [c / "caelestia" / "hypr-user.lua", c / "hypr" / "hyprland.lua", c / "hypr" / "hyprland.conf"]
    out += sorted((c / "hypr").glob("*.conf")) if (c / "hypr").is_dir() else []
    seen, res = set(), []
    for p in out:
        if p not in seen and p.is_file():
            seen.add(p)
            res.append(p)
    return res


def _find_line(home: Path):
    """(file, index, lines, on) of the line that starts Nimbus, or None."""
    for p in _configs(home):
        try:
            lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
        except OSError:
            continue
        for i, ln in enumerate(lines):
            body = ln.split(MARK, 1)[1] if MARK in ln else ln
            if not IS_SHELL_CMD.search(body) or not EXEC_LINE.search(body):
                continue
            if MARK in ln:
                return p, i, lines, False
            if ln.lstrip().startswith(("#", "--")):
                continue   # the user's own commented line: not ours to touch
            return p, i, lines, True
    return None


def _desktop(home: Path) -> Path:
    return home / ".config" / "autostart" / "nimbus.desktop"


def _desktop_on(p: Path) -> bool:
    try:
        t = p.read_text(encoding="utf-8")
    except OSError:
        return False
    return not re.search(r"^\s*Hidden\s*=\s*true", t, re.M | re.I) and not re.search(r"^\s*X-GNOME-Autostart-enabled\s*=\s*false", t, re.M | re.I)


def enabled(home: Path | None = None) -> bool:
    home = home or Path.home()
    f = _find_line(home)
    if f is not None:
        return f[3]
    return _desktop_on(_desktop(home))


def _write(p: Path, text: str) -> None:
    bak = p.with_name(p.name + ".bak-nimbus-autostart")
    if not bak.exists():
        try:
            shutil.copy2(p, bak)
        except OSError:
            pass
    tmp = p.with_name(p.name + ".nimbus-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def set_enabled(on: bool, home: Path | None = None, start: str | None = None) -> bool:
    """Flip it; returns the state afterwards (what the toggle should show)."""
    home = home or Path.home()
    f = _find_line(home)
    if f is not None:
        p, i, lines, now = f
        if now != on:
            ln = lines[i]
            if on:
                ln = re.sub(r"(--|#) " + re.escape(MARK), "", ln, count=1)
            else:
                indent = ln[:len(ln) - len(ln.lstrip())]
                lead = "-- " if p.suffix == ".lua" else "# "
                ln = indent + lead + MARK + ln[len(indent):]
            lines[i] = ln
            _write(p, "".join(lines))
        return enabled(home)
    d = _desktop(home)
    if on:
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_text("[Desktop Entry]\nType=Application\nName=Nimbus\nExec=%s\n" % (start or start_command()), encoding="utf-8")
    else:
        try:
            d.unlink()
        except FileNotFoundError:
            pass
    return enabled(home)


def main(argv: list[str]) -> int:
    op = argv[1] if len(argv) > 1 else "status"
    on = set_enabled(op == "on") if op in ("on", "off") else enabled()
    print(json.dumps({"on": bool(on)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
