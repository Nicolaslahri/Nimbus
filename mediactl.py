"""One now-playing and transport-control layer over every player on the computer.

Linux: MPRIS over D-Bus (Spotify, browsers, mpv, VLC, Jellyfin and Plex desktop clients...).
Windows: the system media controls (SMTC) through winsys, which also see browsers and the Store apps.
macOS: AppleScript for Music and Spotify (the two players that expose themselves there); anything else is reported
as "nothing playing", never an error. Each backend turns its players into the same dict:

    {sid, id, name, source, status, title, artist, album, art, pos, len}

`source` says what is playing (spotify, ytmusic, jellyfin, plex, youtube, browser, music, other), so the bar can show
a like button only where one works. Every outside call goes through a function argument (`run`, the winsys module), so
tests exercise all three backends without touching a real player, and nothing here ever plays sound or opens a mic.
"""
from __future__ import annotations

import re
import subprocess
import sys

STATES = ("Playing", "Paused", "Stopped")
ACTIONS = ("play", "pause", "toggle", "next", "previous", "stop")


class NothingPlaying(RuntimeError):
    pass


def classify(player_id: str, title: str = "", name: str = "") -> str:
    """What is behind a player. Browsers are told apart by the page title when the tab names its site."""
    s = f"{player_id} {name}".lower()
    t = title.lower()
    for key, src in (("spotify", "spotify"), ("jellyfin", "jellyfin"), ("plex", "plex"), ("youtubemusic", "ytmusic"),
                     ("youtube-music", "ytmusic"), ("ytmusic", "ytmusic"), ("applemusic", "music"),
                     ("itunes", "music"), ("vlc", "other"), ("mpv", "other")):
        if key in s:
            return src
    if re.search(r"chrom|firefox|brave|edge|vivaldi|opera|zen|librewolf|msedge", s):
        if "youtube music" in t:
            return "ytmusic"
        if "youtube" in t:
            return "youtube"
        if "jellyfin" in t:
            return "jellyfin"
        if "plex" in t:
            return "plex"
        return "browser"
    return "other"


def _norm(sid: str, ident: str, name: str, status: str, title="", artist="", album="", art="", pos=0.0, length=0.0) -> dict:
    return {"sid": sid, "id": ident, "name": name or ident, "source": classify(ident, title, name),
            "status": status if status in STATES else "Stopped", "title": title, "artist": artist, "album": album,
            "art": art, "pos": float(pos or 0), "len": float(length or 0)}


def _sh(*cmd: str, timeout: float = 6) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8").stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


# ================================================================ Linux: MPRIS

class MprisBackend:
    name = "mpris"
    PLAYER = "org.mpris.MediaPlayer2.Player"

    def __init__(self, run=_sh) -> None:
        self.run = run

    def buses(self) -> list[str]:
        out = self.run("dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus",
                       "org.freedesktop.DBus.ListNames")
        return re.findall(r'"(org\.mpris\.MediaPlayer2\.[^"]+)"', out)

    def prop(self, bus: str, name: str, iface: str | None = None) -> str:
        return self.run("dbus-send", "--session", "--print-reply", f"--dest={bus}", "/org/mpris/MediaPlayer2",
                        "org.freedesktop.DBus.Properties.Get", f"string:{iface or self.PLAYER}", f"string:{name}")

    @staticmethod
    def field(md: str, key: str) -> str:
        m = re.search(rf'"{re.escape(key)}"\s+variant\s+(?:array \[\s+)?(?:string|int64|uint64|double) "?([^"\n]*)"?', md)
        return m.group(1).strip() if m else ""

    def sessions(self, art: bool = True) -> list[dict]:
        out = []
        for bus in self.buses():
            st = re.search(r'string "(\w+)"', self.prop(bus, "PlaybackStatus"))
            md = self.prop(bus, "Metadata")
            pos = re.search(r"int64 (-?\d+)", self.prop(bus, "Position"))
            ident = bus.split(".", 3)[3] if bus.count(".") >= 3 else bus
            name = re.search(r'string "([^"]*)"', self.prop(bus, "Identity", "org.mpris.MediaPlayer2"))
            url = self.field(md, "mpris:artUrl") if art else ""
            if url.startswith("https://open.spotify.com/image/"):
                url = url.replace("https://open.spotify.com/image/", "https://i.scdn.co/image/")
            out.append(_norm(bus, ident, name.group(1) if name else ident, st.group(1) if st else "Stopped",
                             self.field(md, "xesam:title"), self.field(md, "xesam:artist"), self.field(md, "xesam:album"),
                             url, int(pos.group(1)) / 1e6 if pos else 0, int(self.field(md, "mpris:length") or 0) / 1e6))
        return out

    def command(self, sid: str, what: str, arg=None) -> None:
        method = {"play": "Play", "pause": "Pause", "toggle": "PlayPause", "next": "Next", "previous": "Previous",
                  "stop": "Stop"}.get(what)
        if method:
            self.run("dbus-send", "--session", "--type=method_call", f"--dest={sid}", "/org/mpris/MediaPlayer2",
                     f"{self.PLAYER}.{method}")
        elif what == "seek":
            self.run("dbus-send", "--session", "--type=method_call", f"--dest={sid}", "/org/mpris/MediaPlayer2",
                     f"{self.PLAYER}.Seek", f"int64:{int(float(arg) * 1e6)}")
        else:
            raise ValueError(what)


# ================================================================ Windows: system media controls

class WindowsBackend:
    name = "smtc"

    def __init__(self, winsys_module=None) -> None:
        self._w = winsys_module

    @property
    def w(self):
        if self._w is None:
            import winsys  # noqa: PLC0415  (Windows only; importing it elsewhere is harmless but pointless)
            self._w = winsys
        return self._w

    def sessions(self, art: bool = True) -> list[dict]:
        try:
            raw = self.w.media_sessions(art)
        except ImportError:  # the winrt packages are not installed
            return []
        return [_norm(s["sid"], s.get("id", ""), s.get("name", ""), s.get("status", "Stopped"), s.get("title", ""),
                      s.get("artist", ""), s.get("album", ""), s.get("art", ""), s.get("pos", 0), s.get("len", 0))
                for s in raw]

    def command(self, sid: str, what: str, arg=None) -> None:
        if what in ("play", "pause", "toggle", "next", "previous"):
            self.w.media_command(sid, what)
        elif what == "stop":
            self.w.media_command(sid, "pause")
        elif what == "seek":
            self.w.media_command(sid, "position", max(0.0, float(arg)))
        else:
            raise ValueError(what)


# ================================================================ macOS: AppleScript

class MacBackend:
    name = "applescript"
    APPS = (("Spotify", "spotify"), ("Music", "applemusic"))

    def __init__(self, run=_sh) -> None:
        self.run = run

    def _running(self, app: str) -> bool:
        return self.run("osascript", "-e", f'application "{app}" is running') == "true"

    def sessions(self, art: bool = True) -> list[dict]:
        out = []
        for app, ident in self.APPS:
            if not self._running(app):
                continue
            # one script returning "state|title|artist|album|position|duration(ms or s)"
            dur = "(duration of current track) / 1000" if app == "Spotify" else "duration of current track"
            r = self.run("osascript", "-e", f'tell application "{app}" to if player state is stopped then return "stopped||||0|0" '
                         f'else return (player state as string) & "|" & (name of current track) & "|" & '
                         f'(artist of current track) & "|" & (album of current track) & "|" & player position & "|" & ({dur})')
            p = (r.split("|") + [""] * 6)[:6]
            state = {"playing": "Playing", "paused": "Paused"}.get(p[0].strip().lower(), "Stopped")
            if state == "Stopped":
                continue

            def num(x):
                try:
                    return float(x.replace(",", "."))
                except ValueError:
                    return 0.0
            out.append(_norm(app, ident, app, state, p[1], p[2], p[3], "", num(p[4]), num(p[5])))
        return out

    def command(self, sid: str, what: str, arg=None) -> None:
        verb = {"play": "play", "pause": "pause", "toggle": "playpause", "next": "next track",
                "previous": "previous track", "stop": "pause"}.get(what)
        if verb:
            self.run("osascript", "-e", f'tell application "{sid}" to {verb}')
        elif what == "seek":
            self.run("osascript", "-e", f'tell application "{sid}" to set player position to (player position + {float(arg)})')
        else:
            raise ValueError(what)


# ================================================================ choosing and using

def backend_for(platform: str | None = None):
    p = platform or sys.platform
    if p.startswith("win"):
        return WindowsBackend()
    if p == "darwin":
        return MacBackend()
    return MprisBackend()


def active(sessions: list[dict]) -> dict | None:
    for state in ("Playing", "Paused"):
        hit = [s for s in sessions if s["status"] == state]
        if hit:
            return hit[0]
    return sessions[0] if sessions else None


def can_like(session: dict) -> bool:
    """Only Spotify, and only once it is connected for the Web API: other players have no like we could press."""
    if session.get("source") != "spotify":
        return False
    try:
        import mediacreds
        c = mediacreds.get("spotify")
        return bool(c.get("refresh_token"))
    except Exception:  # noqa: BLE001
        return False


def card_for(s: dict) -> dict:
    say = f"{s['title']} by {s['artist']}" if s["artist"] else s["title"] or "Something with no title"
    return {"say": say, "card": {"type": "media", "title": s["title"], "artist": s["artist"], "art": s["art"],
                                 "pos": s["pos"], "len": s["len"], "playing": s["status"] == "Playing",
                                 "player": s["id"], "source": s["source"], "can_like": can_like(s)}}


def now_playing(backend=None) -> dict:
    s = active((backend or backend_for()).sessions(True))
    if not s:
        raise NothingPlaying("nothing is playing")
    return card_for(s)


def control(what: str, backend=None, arg=None) -> str:
    be = backend or backend_for()
    s = active(be.sessions(False))
    if not s:
        raise NothingPlaying("nothing is playing")
    be.command(s["sid"], what, arg)
    return s["name"]


def decorate(card: dict) -> dict:
    """Add the source and like flags to a card built elsewhere (quick.py's own Linux and Windows readers)."""
    if card.get("type") == "media" and "source" not in card:
        card["source"] = classify(str(card.get("player", "")), str(card.get("title", "")))
        card["can_like"] = can_like({"source": card["source"]})
    return card
