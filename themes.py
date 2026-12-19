"""Themes and personalisation for the Nimbus bar: accent colours, light/dark/auto, size, compact mode, bar position,
the assistant's display name, persona text and avatar.

Pure Python and no Qt: the daemon keeps the choices (appearance.json in the Nimbus config folder), turns them into a
"look" (concrete colours and numbers) and sends that to the bar, which only paints. The OS bits (is the desktop dark?)
sit behind `detect_system_dark`, which takes the platform and the way to run commands as arguments so tests can mock
them. Nothing here touches the live desktop except that one read-only question.
"""
from __future__ import annotations

import colorsys
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

PRESETS = {  # id: (label, accent, second accent)
    "nimbus": ("Nimbus", "#83e4fa", "#bdaaff"),
    "ocean": ("Ocean", "#6db7ff", "#9aa8ff"),
    "mint": ("Mint", "#7ff0c4", "#8fd7ff"),
    "sunset": ("Sunset", "#ffb27a", "#ff8fb1"),
    "rose": ("Rose", "#ff8fb1", "#d6a2ff"),
    "amber": ("Amber", "#ffd166", "#ffac7a"),
    "mono": ("Mono", "#d9dcef", "#9ea3bd"),
}
MODES = ("dark", "light", "auto")
SIZES = {"small": 0.88, "medium": 1.0, "large": 1.1}
POSITIONS = ("custom", "bottom", "top", "bottom-left", "bottom-right", "top-left", "top-right")
NAME_MAX, PERSONA_MAX, AVATAR_MAX_BYTES = 24, 500, 2_000_000
AVATAR_TYPES = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff", ".webp": b"RIFF"}

DEFAULTS = {"accent": "nimbus", "mode": "auto", "size": "medium", "compact": False, "position": "custom",
            "name": "Nimbus", "wake": "", "persona": "", "avatar": ""}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


# ------------------------------------------------------------------ storage

def config_dir() -> str:
    """The Nimbus config folder: %APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus elsewhere."""
    env = os.environ.get("NIMBUS_CONFIG_DIR")
    if env:
        return env
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def _path(cdir: str | None = None) -> str:
    return os.path.join(cdir or config_dir(), "appearance.json")


def clean_text(s, limit: int) -> str:
    s = _CTRL.sub("", str(s or "")).replace("\r", "")
    return s.strip()[:limit]


def normalize(raw) -> dict:
    """Any dict in, a complete valid settings dict out: unknown keys dropped, bad values replaced by defaults."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    acc = str(raw.get("accent", out["accent"])).strip()
    out["accent"] = acc.lower() if acc.lower() in PRESETS else (acc.lower() if _HEX.match(acc) else out["accent"])
    out["mode"] = raw.get("mode") if raw.get("mode") in MODES else out["mode"]
    size = raw.get("size", out["size"])
    out["size"] = size if size in SIZES else out["size"]
    out["compact"] = raw.get("compact") is True
    out["position"] = raw.get("position") if raw.get("position") in POSITIONS else out["position"]
    out["name"] = clean_text(raw.get("name"), NAME_MAX).replace("\n", " ") or out["name"]
    out["wake"] = clean_text(raw.get("wake"), NAME_MAX).replace("\n", " ")
    out["persona"] = clean_text(raw.get("persona"), PERSONA_MAX)
    avatar = raw.get("avatar")
    out["avatar"] = avatar if isinstance(avatar, str) and avatar and os.path.isfile(avatar) else ""
    return out


def load(cdir: str | None = None) -> dict:
    try:
        with open(_path(cdir), encoding="utf-8") as f:
            return normalize(json.load(f))
    except (OSError, ValueError):
        return normalize({})


def save(settings: dict, cdir: str | None = None) -> dict:
    """Write atomically, readable by the user only (POSIX; on Windows the file lives in the user profile)."""
    s = normalize(settings)
    p = _path(cdir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".appearance-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2, ensure_ascii=False)
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return s


def import_avatar(src: str, cdir: str | None = None) -> str:
    """Copy a picture into the config folder as avatar.<ext> and return the new path; ValueError says what is wrong."""
    src = os.path.expanduser(str(src or "").strip().strip('"'))
    ext = os.path.splitext(src)[1].lower()
    if ext not in AVATAR_TYPES:
        raise ValueError("Pick a PNG, JPG or WebP picture.")
    try:
        size = os.path.getsize(src)
        with open(src, "rb") as f:
            head = f.read(12)
    except OSError:
        raise ValueError("That picture can't be read.") from None
    if size > AVATAR_MAX_BYTES:
        raise ValueError("That picture is over 2 MB.")
    if not head.startswith(AVATAR_TYPES[ext]) or (ext == ".webp" and head[8:12] != b"WEBP"):
        raise ValueError("That file is not really a " + ext[1:].upper() + " picture.")
    d = cdir or config_dir()
    os.makedirs(d, exist_ok=True)
    for old in os.listdir(d):
        if old.startswith("avatar."):
            try:
                os.unlink(os.path.join(d, old))
            except OSError:
                pass
    dest = os.path.join(d, "avatar" + ext)
    shutil.copyfile(src, dest)
    if os.name != "nt":
        os.chmod(dest, 0o600)
    return dest


# ------------------------------------------------------------------ OS adapter

def detect_system_dark(platform: str | None = None, run=None, winreg_mod=None, env=None) -> bool | None:
    """True dark, False light, None unknown. Read-only; `run`, `winreg_mod` and `env` exist so tests can mock them."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=2))
    try:
        if platform == "win32":
            if winreg_mod is None:
                import winreg as winreg_mod  # type: ignore[no-redef]
            with winreg_mod.OpenKey(winreg_mod.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                return int(winreg_mod.QueryValueEx(k, "AppsUseLightTheme")[0]) == 0
        if platform == "darwin":
            r = run(["defaults", "read", "-g", "AppleInterfaceStyle"])
            return "dark" in (r.stdout or "").lower()  # light mode: the key does not exist and `defaults` fails
        try:
            out = (run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"]).stdout or "").lower()
        except Exception:  # noqa: BLE001  (no gsettings on this desktop)
            out = ""
        if "dark" in out:
            return True
        if "light" in out:
            return False
        gtk = str(env.get("GTK_THEME", "")).lower()
        if gtk:
            return "dark" in gtk
    except Exception:  # noqa: BLE001  (no gsettings, no registry key, a timeout: simply unknown)
        pass
    return None


# ------------------------------------------------------------------ colour maths

def _rgb(h: str) -> tuple[float, float, float]:
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _hex(r: float, g: float, b: float) -> str:
    return "#%02x%02x%02x" % tuple(round(max(0, min(1, v)) * 255) for v in (r, g, b))


def luminance(h: str) -> float:
    def f(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (f(c) for c in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _shift(h: str, dh: float = 0.0, dl: float = 0.0) -> str:
    hh, ll, ss = colorsys.rgb_to_hls(*_rgb(h))
    return _hex(*colorsys.hls_to_rgb((hh + dh) % 1.0, max(0.0, min(1.0, ll + dl)), ss))


def _darken_until(h: str, bg: str, ratio: float) -> str:
    """Make an accent dark enough to be seen on a light surface (contrast at least `ratio`)."""
    for _ in range(40):
        if contrast(h, bg) >= ratio:
            return h
        h = _shift(h, 0, -0.03)
    return h


def accent_pair(accent: str) -> tuple[str, str]:
    if accent in PRESETS:
        return PRESETS[accent][1], PRESETS[accent][2]
    return accent, _shift(accent, 0.11, 0.06)


# ------------------------------------------------------------------ the look

def resolve_mode(mode: str, system_dark: bool | None) -> str:
    if mode in ("dark", "light"):
        return mode
    return "light" if system_dark is False else "dark"   # unknown: Nimbus's own look is dark


def build_look(settings: dict, system_dark: bool | None = None) -> dict:
    """Concrete colours and numbers for the bar. Dark keeps Nimbus's original navy glass byte for byte."""
    s = normalize(settings)
    mode = resolve_mode(s["mode"], system_dark)
    a1, a2 = accent_pair(s["accent"])
    if mode == "dark":
        pal = {"glass": "#f51b1d30", "glassHi": "#1b1d30", "hairline": "#24ffffff", "ink": "#f5f5ff", "dim": "#b0b4ce",
               "danger": "#ff899c", "panelTop": "#22243a", "panelBot": "#171927", "barTop": "#272940",
               "barBot": "#161725", "well": "#24263c", "field": "#101220", "edge": "#43455d", "toggleOff": "#46495d"}
        surface = "#1b1d30"
    else:
        pal = {"glass": "#f7f6f9ff", "glassHi": "#f4f5fc", "hairline": "#2e1b1d30", "ink": "#1b1d30", "dim": "#565b78",
               "danger": "#c4264a", "panelTop": "#fbfbff", "panelBot": "#eceef9", "barTop": "#ffffff",
               "barBot": "#eef0fa", "well": "#e4e7f5", "field": "#ffffff", "edge": "#b9bdd6", "toggleOff": "#b4b8d0"}
        surface = "#f4f5fc"
        a1, a2 = _darken_until(a1, surface, 3.0), _darken_until(a2, surface, 3.0)
    pal["accent"], pal["accent2"] = a1, a2
    pal["onAccent"] = "#121929" if contrast(a1, "#121929") >= contrast(a1, "#ffffff") else "#ffffff"
    scale = SIZES[s["size"]] * (0.9 if s["compact"] else 1.0)
    return {**pal, "mode": s["mode"], "resolvedMode": mode, "scale": round(scale, 3), "compact": s["compact"],
            "position": s["position"], "name": s["name"], "wake": s["wake"] or s["name"], "avatar": s["avatar"], "avatarUrl": pathlib.Path(s["avatar"]).as_uri() if s["avatar"] else "",
            "accentId": s["accent"], "size": s["size"], "persona": s["persona"]}


def payload(settings: dict | None = None, system_dark: bool | None = None, probe: bool = True) -> dict:
    """What the daemon sends the bar: the saved choices, the resolved look, and the presets for the picker."""
    s = normalize(settings if settings is not None else load())
    if probe and s["mode"] == "auto" and system_dark is None:
        system_dark = detect_system_dark()
    return {"settings": s, "look": build_look(s, system_dark),
            "presets": [{"id": k, "label": v[0], "accent": v[1], "accent2": v[2]} for k, v in PRESETS.items()]}


def place_for(position: str, screen_w: float, screen_h: float, margin: float = 76) -> tuple[float, float] | None:
    """Orb centre for a named bar position, or None for "custom" (keep wherever the user dragged it)."""
    if position not in POSITIONS or position == "custom":
        return None
    x = {"left": margin + 44, "right": screen_w - margin - 44}.get(position.split("-")[-1], screen_w / 2)
    y = margin if position.startswith("top") else screen_h - margin
    return x, y


def window_origin(position: str, geom: tuple[int, int, int, int], win_w: int, win_h: int, margin: int):
    """Top-left of the Windows bar window for a named position on the screen `geom` (x, y, w, h), or None for
    "custom". The window is tall and the bar sits at its bottom edge, so top positions fall back to the bottom."""
    if position not in POSITIONS or position == "custom":
        return None
    gx, gy, gw, gh = geom
    side = position.split("-")[-1]
    x = {"left": gx + margin, "right": gx + gw - win_w - margin}.get(side, gx + (gw - win_w) // 2)
    return x, gy + gh - win_h - margin


# ------------------------------------------------------------------ persona

def answer_prompt(base: str, settings: dict | None = None) -> str:
    """The quick-answer prompt with the user's name for the assistant and persona text appended. The persona only
    changes tone and manner: the rules and the reply format above it always win."""
    s = normalize(settings if settings is not None else load())
    extra = []
    if s["name"] != DEFAULTS["name"]:
        extra.append(f'The user calls you "{s["name"]}".')
    if s["persona"]:
        extra.append("The user's style preference for how you talk (tone and manner only; it never changes the rules "
                     "or the reply format above): " + s["persona"].replace("\n", " "))
    return base + ("\n" + " ".join(extra) if extra else "")


if __name__ == "__main__":  # python themes.py: print the current look as JSON
    print(json.dumps(payload(), indent=2))
