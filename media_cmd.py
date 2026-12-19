"""Spoken and typed media commands that go beyond play/pause: the glue between Nimbus's command matcher and the
media modules.

    "queue bohemian rhapsody"            Spotify: add to the queue
    "like this song"                     Spotify: save the playing track to Liked Songs
    "make me a focus playlist"           Spotify: a private playlist filled from mood searches
    "play a chill playlist"              Spotify: start a ready-made one (nothing is created)
    "play x on youtube music"            YouTube Music: open the song in the browser
    "play the next episode of x on the TV"   Jellyfin / Plex: start it on the open TV app
    "connect Spotify"                    sign in once (opens Spotify's own page)

`match(text)` returns (label, args) or None; `run(args)` returns {"say", "card"} or raises RuntimeError with a message
meant to be spoken. Command line: `python3 media_cmd.py setup jellyfin|plex|spotify` saves credentials (asked with no
echo, kept in mode 600 media-credentials.json), `status` shows what is connected without printing any secret.
Nothing here sends a message, deletes anything or spends money.
"""
from __future__ import annotations

import getpass
import re
import subprocess
import sys
import threading
import webbrowser

import homemedia
import mediactl
import mediacreds
import spotify_api
import ytmusic

SERVICE_WORDS = r"(jellyfin|plex)"
_RULES: list = []


def _rule(pattern: str):
    def deco(fn):
        _RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@_rule(r"^(?:connect|link|sign in to|log in to|set up|setup)\s+(?:my\s+)?spotify(?:\s+account)?$")
def _connect(m):
    return "Connecting Spotify", {"do": "media_svc", "op": "spotify_connect"}


@_rule(r"^(?:(?:please\s+)?like|love|heart)\s+(?:this|the current|the playing|that)\s+(?:song|track)$"
       r"|^(?:add|save)\s+(?:this|the current|that)\s+(?:song|track)\s+to\s+(?:my\s+)?(?:liked songs|likes|library|favou?rites)$"
       r"|^(?:add|save)\s+(?:this|that)\s+to\s+(?:my\s+)?liked songs$")
def _like(m):
    return "Liking this song", {"do": "media_svc", "op": "like"}


@_rule(r"^queue(?:\s+up)?\s+(.+?)(?:\s+(?:on|in)\s+spotify)?$|^add\s+(.+?)\s+to\s+(?:the\s+|my\s+)?(?:spotify\s+)?queue$")
def _queue(m):
    q = next(x for x in m.groups() if x).strip()
    if re.match(r"^(?:this|it|that|the queue|my queue)$", q, re.I):
        return None
    return "Adding to the queue", {"do": "media_svc", "op": "queue", "query": q}


@_rule(r"^(?:make|create|build|start)\s+(?:me\s+)?(?:a|an|some)\s+(.+?)\s+playlist(?:\s+(?:on|in|for me on)\s+spotify)?$")
def _make_playlist(m):
    mood = spotify_api.canonical_mood(m.group(1)) or re.sub(r"^(?:new|good)\s+", "", m.group(1).strip().lower())
    if not mood or len(mood.split()) > 4:
        return None
    return f"Making a {mood} playlist", {"do": "media_svc", "op": "make_playlist", "mood": mood}


@_rule(r"^play\s+(?:me\s+)?(?:a|an|some|the)\s+(.+?)\s+playlist(?:\s+(?:on|in)\s+spotify)?$"
       r"|^play\s+(?:something|some music|some songs|music)\s+(?:for|to)\s+(?:my\s+|the\s+)?(.+?)$"
       r"|^play\s+(?:something|some\s+music|some)\s+(chill|relaxing|calm|happy|sad|energetic|upbeat|romantic|focus\w*)$"
       r"|^play\s+(?:some\s+)?(chill|relaxing|calm|happy|sad|energetic|upbeat|romantic|focus|party|workout|sleep)\s+(?:music|songs|vibes)$")
def _play_mood(m):
    word = next(x for x in m.groups() if x)
    word = re.sub(r"^(?:feel\s+|being\s+)", "", word.strip().lower())
    word = re.sub(r"\s+(?:time|session|mode|day)$", "", word)
    mood = spotify_api.canonical_mood(word)
    return (f"Playing {mood} music", {"do": "media_svc", "op": "play_mood", "mood": mood}) if mood else None


@_rule(r"^(?:play|open|search|put on)\s+(.+?)\s+(?:on|in|from)\s+(?:youtube music|yt music|ytmusic|youtubemusic)$"
       r"|^(?:youtube music|yt music)\s+(?:play\s+)?(.+)$")
def _ytm(m):
    q = next(x for x in m.groups() if x).strip()
    return "Playing on YouTube Music", {"do": "media_svc", "op": "ytmusic", "query": q}


@_rule(r"^(?:play|put on|start|resume|watch|continue)\s+(?:the\s+)?next\s+episode\s+of\s+(.+?)"
       r"(?:\s+(?:on|in|from)\s+" + SERVICE_WORDS + r")?(?:\s+(?:on|in|to)\s+(.+))?$"
       r"|^(?:continue|resume)\s+watching\s+(.+?)(?:\s+(?:on|in|from)\s+" + SERVICE_WORDS + r")?(?:\s+(?:on|in|to)\s+(.+))?$")
def _next_ep(m):
    g = m.groups()
    show, server, target = (g[0], g[1], g[2]) if g[0] else (g[3], g[4], g[5])
    server, target = (server or "").lower(), (target or "").strip()
    if target.lower() in ("jellyfin", "plex"):  # "...of X on plex"
        server, target = target.lower(), ""
    return f"Playing next episode of {show.strip()}", {"do": "media_svc", "op": "next_episode", "show": show.strip(),
                                                         "target": target, "server": server}


@_rule(r"^(?:play|watch|put on)\s+(.+?)\s+on\s+" + SERVICE_WORDS + r"(?:\s+(?:on|to)\s+(.+))?$")
def _title(m):
    return f"Playing {m.group(1)}", {"do": "media_svc", "op": "title", "title": m.group(1).strip(),
                                       "server": m.group(2).lower(), "target": (m.group(3) or "").strip()}


def match(text: str) -> tuple[str, dict] | None:
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    for rx, fn in _RULES:
        m = rx.match(t)
        if m:
            r = fn(m)
            if r:
                return r
    return None


# ================================================================ doing it

def open_url(url: str) -> None:
    """Open a web address in the user's browser on any OS."""
    if sys.platform.startswith("win"):
        import os
        os.startfile(url)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", url], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _info(icon: str, title: str, text: str = "") -> dict:
    return {"type": "info", "icon": icon, "title": title, "text": text}


def run(a: dict, opener=open_url) -> dict:
    op = a["op"]
    try:
        if op == "spotify_connect":
            spotify_api.client_id()  # fail now, in words, if the app's client id is missing
            threading.Thread(target=lambda: spotify_api.login(webbrowser.open), daemon=True).start()
            return {"say": "Finish signing in to Spotify in your browser",
                    "card": _info("music_note", "Connect Spotify", "Approve in the browser tab that opened")}
        if op == "like":
            name = spotify_api.like_current()
            return {"say": f"Liked {name}", "card": _info("favorite", "Liked", name)}
        if op == "queue":
            name = spotify_api.queue_search(a["query"])
            return {"say": f"Queued {name}", "card": _info("queue_music", "Up next", name)}
        if op == "make_playlist":
            uri, n = spotify_api.make_mood_playlist(a["mood"])
            try:
                spotify_api.play_context(uri)
            except spotify_api.SpotifyError:
                pass  # the playlist exists; starting it needs an open player
            return {"say": f"Made a {a['mood']} playlist with {n} songs",
                    "card": _info("playlist_add", f"{a['mood'].title()} playlist", f"{n} songs, private, in your library")}
        if op == "play_mood":
            name = spotify_api.play_mood(a["mood"])
            return {"say": f"Playing {name}", "card": _info("graphic_eq", name, f"{a['mood']} mood")}
        if op == "ytmusic":
            url, say = ytmusic.url_for(a["query"])
            opener(url)
            return {"say": say, "card": _info("music_note", "YouTube Music", a["query"])}
        if op in ("next_episode", "title"):
            if op == "next_episode":
                what = homemedia.play_next_episode(a["show"], a.get("target", ""), a.get("server", ""))
            else:
                what = homemedia.play_title(a["title"], a.get("target", ""), a.get("server", ""))
            return {"say": f"Playing {what}", "card": _info("tv", "Now on the TV", what)}
    except (spotify_api.SpotifyError, homemedia.HomeMediaError, ConnectionError, mediactl.NothingPlaying) as e:
        raise RuntimeError(str(e)) from None
    raise ValueError(f"unknown media op {op}")


# ================================================================ setup and status (command line)

FIELDS = {"jellyfin": [("url", "Jellyfin address, e.g. http://192.168.0.62:8096", False),
                       ("api_key", "API key (Dashboard > API Keys)", True), ("user", "User name (blank: first user)", False)],
          "plex": [("url", "Plex address, e.g. http://192.168.0.62:32400", False), ("token", "Plex token", True)],
          "spotify": [("client_id", "Spotify app client id", False)]}


def setup(service: str, ask=input, ask_secret=getpass.getpass) -> None:
    if service not in FIELDS:
        raise SystemExit(f"setup what? one of: {', '.join(FIELDS)}")
    got = {}
    for key, prompt, secret in FIELDS[service]:
        v = (ask_secret if secret else ask)(prompt + ": ").strip()
        if v:
            got[key] = v
    mediacreds.save(service, got)
    print(f"Saved {service} to {mediacreds.path()}")


def status() -> dict:
    return {s: {"configured": bool(mediacreds.get(s)), "fields": sorted(mediacreds.describe(s))} for s in FIELDS}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "setup":
        setup(sys.argv[2].lower())
    elif len(sys.argv) >= 2 and sys.argv[1] == "status":
        import json
        print(json.dumps(status(), indent=2))
    else:
        print("usage: media_cmd.py setup jellyfin|plex|spotify | status")
