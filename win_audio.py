"""Windows audio helpers that go beyond the master volume in winsys: per-app volume and mute (Core Audio
sessions, through pycaw), and pausing whatever is playing through the system media transport controls.

Everything imports its Windows-only packages lazily, so this module loads (and is tested) on Linux."""
from __future__ import annotations

import re

# Words a person says that mean "the app that plays music": matched against each session's program name.
ALIASES = {
    "music": ("spotify", "applemusic", "itunes", "musicbee", "foobar", "vlc", "tidal", "deezer", "amazonmusic", "zunemusic", "winamp"),
    "browser": ("chrome", "msedge", "firefox", "brave", "vivaldi", "opera", "arc"),
    "edge": ("msedge",),
    "youtube": ("chrome", "msedge", "firefox", "brave", "vivaldi", "opera", "arc"),
    "video": ("vlc", "mpv", "potplayer", "zunevideo", "wmplayer", "chrome", "msedge", "firefox"),
    "movies": ("vlc", "mpv", "potplayer", "zunevideo"),
    "game": ("steam",),
    "system sounds": ("systemsounds",),
    "notifications": ("systemsounds",),
}
# What a person types is not always what Windows calls it.
_NAME_FIXES = {"google chrome": "chrome", "microsoft edge": "msedge", "visual studio code": "code", "vs code": "code",
               "vscode": "code", "apple music": "applemusic", "windows media player": "wmplayer", "media player": "zunemusic"}
NOT_AN_APP = {"", "it", "this", "that", "volume", "sound", "sounds", "audio", "everything", "all", "the volume", "mic",
              "microphone", "brightness", "master", "system"}


def _clean(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _com() -> None:
    import winsys
    winsys._com()


def _raw_sessions() -> list:
    _com()
    from pycaw.pycaw import AudioUtilities
    return list(AudioUtilities.GetAllSessions())


def _session_name(s) -> tuple[str, str]:
    """(program name without .exe, text to show) for one Core Audio session."""
    proc = getattr(s, "Process", None)
    exe = ""
    if proc is not None:
        try:
            exe = proc.name()
        except Exception:  # noqa: BLE001  (the process ended while we looked)
            exe = ""
    exe = re.sub(r"(?i)\.exe$", "", exe)
    if not exe:
        disp = getattr(s, "DisplayName", "") or ""
        # The "System sounds" session has no process; its display name is a resource string like @%SystemRoot%\...
        return ("systemsounds", "System sounds") if (getattr(s, "ProcessId", 1) == 0 or disp.startswith("@")) else (_clean(disp), disp or "Unknown")
    return exe, exe[:1].upper() + exe[1:]


def sessions() -> list[dict]:
    """Every app that has an audio session: [{pid, exe, name, volume 0-100, muted}] (one row per session)."""
    out = []
    for s in _raw_sessions():
        try:
            exe, name = _session_name(s)
            sv = s.SimpleAudioVolume
            out.append({"pid": int(getattr(s, "ProcessId", 0) or 0), "exe": exe, "name": name,
                        "volume": round(float(sv.GetMasterVolume()) * 100), "muted": bool(sv.GetMute()), "_s": s})
        except Exception:  # noqa: BLE001  (a session that closes mid-read)
            continue
    return out


def find(app: str, rows: list[dict] | None = None) -> list[dict]:
    """The session rows that belong to what the person called `app` ("chrome", "spotify", "the music")."""
    a = re.sub(r"^(?:the|my)\s+", "", (app or "").strip().lower())
    a = _NAME_FIXES.get(a, a)
    if a in NOT_AN_APP:
        return []
    rows = sessions() if rows is None else rows
    keys = {_clean(a)} | {_clean(x) for x in ALIASES.get(a, ())}
    keys.discard("")
    hits = [r for r in rows if any(k == _clean(r["exe"]) or k in _clean(r["exe"]) or k in _clean(r["name"]) for k in keys)]
    if not hits and len(_clean(a)) >= 3:  # "spot" for Spotify
        hits = [r for r in rows if _clean(a) in _clean(r["exe"])]
    return hits


def app_volume(app: str, set: float | None = None, change: float | None = None, mute: bool | None = None) -> str:
    """Set (0-100), nudge (+/- points) or mute/unmute (True/False) one app's volume. Returns the sentence to say."""
    rows = sessions()
    try:
        return _app_volume(app, rows, set, change, mute)
    finally:  # winfix-r2:sys-com  drop the COM session pointers here, in order, not whenever the GC gets to them
        for r in rows:
            r.pop("_s", None)
        rows.clear()


def _app_volume(app: str, rows: list[dict], set: float | None, change: float | None, mute: bool | None) -> str:
    hits = find(app, rows)
    if not hits:
        playing = sorted({r["name"] for r in rows if r["exe"] != "systemsounds"})
        raise RuntimeError(f"no app called '{app}' is making sound" + (f" (have: {', '.join(playing)})" if playing else ""))
    name = hits[0]["name"]
    if set is not None or change is not None:
        for r in hits:
            now = r["volume"]
            pct = max(0, min(100, round(set if set is not None else now + change)))
            sv = r["_s"].SimpleAudioVolume
            sv.SetMasterVolume(pct / 100, None)
            if pct > 0 and sv.GetMute():
                sv.SetMute(0, None)  # turning something up that is muted means to hear it
            r["volume"] = pct
        return f"{name} at {hits[0]['volume']}%"
    if mute is None:  # winfix-r3:misc  nothing asked for: change nothing (it used to unmute)
        return f"{name} at {hits[0]['volume']}%"
    for r in hits:
        r["_s"].SimpleAudioVolume.SetMute(1 if mute else 0, None)
    return f"{name} {'muted' if mute else 'unmuted'}"


def pause_playing(keep_sid: str | None = None) -> list[str]:
    """Pause every media session that is playing (the Windows twin of Linux's quiet_others); returns their names."""
    import winsys
    paused = []
    for x in winsys.media_sessions():
        if x.get("status") == "Playing" and x.get("sid") != keep_sid:
            try:
                if winsys.media_command(x["sid"], "pause"):
                    paused.append(x["name"])
            except Exception:  # noqa: BLE001
                continue
    return paused
