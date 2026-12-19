"""Spotify through its Web API, signed in as the user (Authorization Code with PKCE, so no client secret is needed).

What it adds on top of playing a song in the desktop app: add to the queue, like (save) the current track, and make or
play a playlist for a mood. Setup is once: create a free app at developer.spotify.com, add the redirect address
http://127.0.0.1:8898/callback to it, put its client id in config.json as "spotify": {"client_id": "..."} and say
"connect Spotify". The refresh token is kept in media-credentials.json (mode 600). Queue and playback control need
Spotify Premium and an open Spotify player, as Spotify requires; liking and playlists work on any account.

Nothing here deletes anything: there is no unlike or playlist removal, on purpose.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser

import mediacreds
import mediahttp

API = "https://api.spotify.com/v1"
AUTH = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
REDIRECT_PORT = 8898
REDIRECT = f"http://127.0.0.1:{REDIRECT_PORT}/callback"
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing user-library-read "
          "user-library-modify playlist-modify-private playlist-modify-public")

# mood -> search phrases; Spotify no longer offers recommendations or audio features to new apps, so a mood is a set
# of searches, mixed and de-duplicated.
MOODS: dict[str, list[str]] = {
    "focus": ["deep focus", "lofi beats study", "instrumental concentration"],
    "chill": ["chill vibes", "lofi chill", "relaxing acoustic"],
    "workout": ["workout motivation", "gym hits", "high energy running"],
    "happy": ["feel good hits", "happy upbeat pop", "good mood"],
    "sad": ["sad songs", "melancholy indie", "heartbreak ballads"],
    "party": ["party hits", "dance floor", "club bangers"],
    "sleep": ["sleep ambient", "calm piano sleep", "peaceful night"],
    "romantic": ["romantic love songs", "date night", "slow love ballads"],
    "energetic": ["high energy", "adrenaline rush", "hype playlist"],
    "road trip": ["road trip anthems", "driving songs", "windows down classics"],
    "morning": ["morning acoustic", "wake up happy", "sunny morning"],
    "relax": ["relax and unwind", "calm evening", "spa music"],
}
MOOD_ALIASES = {"studying": "focus", "study": "focus", "concentrate": "focus", "concentration": "focus", "work": "focus",
                "working": "focus", "calm": "relax", "relaxing": "relax", "relaxed": "relax", "gym": "workout",
                "running": "workout", "exercise": "workout", "upbeat": "happy", "cheerful": "happy", "melancholy": "sad",
                "dance": "party", "dancing": "party", "bedtime": "sleep", "sleeping": "sleep", "love": "romantic",
                "driving": "road trip", "roadtrip": "road trip", "hype": "energetic", "lofi": "chill", "lo-fi": "chill"}


class SpotifyError(Exception):
    """Something Spotify refused or could not do; the message is meant to be spoken."""


class NotConnected(SpotifyError):
    pass


def canonical_mood(word: str) -> str | None:
    w = re.sub(r"\s+", " ", word.strip().lower())
    w = MOOD_ALIASES.get(w, w)
    return w if w in MOODS else None


def mood_queries(mood: str) -> list[str]:
    """Search phrases for a known mood, or for any word the user made up ("make me a rainy day playlist")."""
    return MOODS.get(mood) or [f"{mood} music", f"{mood} songs", f"{mood} vibes"]


def client_id() -> str:
    c = mediacreds.get("spotify").get("client_id") or mediacreds.app_config().get("spotify", {}).get("client_id")
    if not c:
        raise NotConnected("Spotify needs a client id: create a free app at developer.spotify.com, put its client_id "
                           "in config.json under \"spotify\", then say connect Spotify")
    return str(c)


# ------------------------------------------------------------------ sign in (PKCE)

def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def auth_url(cid: str, challenge: str, state: str) -> str:
    return AUTH + "?" + urllib.parse.urlencode({
        "client_id": cid, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state})


def _store_tokens(tok: dict) -> None:
    fields = {"access_token": tok["access_token"], "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60}
    if tok.get("refresh_token"):
        fields["refresh_token"] = tok["refresh_token"]
    mediacreds.save("spotify", fields)


def exchange_code(cid: str, code: str, verifier: str) -> None:
    _store_tokens(mediahttp.request("POST", TOKEN, form={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": cid,
        "code_verifier": verifier}))


def login(open_browser=webbrowser.open, timeout: float = 180) -> str:
    """Open Spotify's consent page and wait for the redirect on 127.0.0.1. Returns a sentence to say."""
    cid = client_id()
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if urllib.parse.urlsplit(self.path).path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            if q.get("state") == state:  # ignore stray local requests (a port scan or a web page poking at us)
                got.update(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Nimbus is connected to Spotify. You can close this tab.")

        def log_message(self, *a):  # silence
            pass

    srv = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
    srv.timeout = 1
    open_browser(auth_url(cid, challenge, state))
    end = time.time() + timeout
    try:
        while time.time() < end and not got:
            srv.handle_request()
    finally:
        srv.server_close()
    if got.get("state") != state or "code" not in got:
        raise SpotifyError("Spotify sign-in did not finish" + (f" ({got['error']})" if got.get("error") else ""))
    exchange_code(cid, got["code"], verifier)
    return "Spotify is connected"


def access_token() -> str:
    c = mediacreds.get("spotify")
    if not c.get("refresh_token") and not c.get("access_token"):
        raise NotConnected("Spotify is not connected yet: say connect Spotify")
    if c.get("access_token") and float(c.get("expires_at", 0)) > time.time():
        return c["access_token"]
    if not c.get("refresh_token"):
        raise NotConnected("Spotify sign-in ran out: say connect Spotify")
    try:
        _store_tokens(mediahttp.request("POST", TOKEN, form={
            "grant_type": "refresh_token", "refresh_token": c["refresh_token"], "client_id": client_id()}))
    except mediahttp.HttpError as e:
        if e.status in (400, 401):
            mediacreds.save("spotify", {"access_token": None, "refresh_token": None, "expires_at": None})
            raise NotConnected("Spotify sign-in ran out: say connect Spotify") from None
        raise
    return mediacreds.get("spotify")["access_token"]


# ------------------------------------------------------------------ API

def api(method: str, path: str, **kw):
    try:
        return mediahttp.request(method, API + path, headers={"Authorization": "Bearer " + access_token()}, **kw)
    except mediahttp.HttpError as e:
        if e.status == 401:  # token revoked early: refresh once
            mediacreds.save("spotify", {"expires_at": 0})
            return mediahttp.request(method, API + path, headers={"Authorization": "Bearer " + access_token()}, **kw)
        if e.status == 403:
            raise SpotifyError("Spotify says this needs Premium, or a permission Nimbus does not have: say connect "
                               "Spotify again") from None
        if e.status == 404 and path.startswith("/me/player"):
            raise SpotifyError("no Spotify player is open: start Spotify somewhere first") from None
        if e.status == 429:
            raise SpotifyError("Spotify is rate limiting; try again in a moment") from None
        raise SpotifyError(f"Spotify said {e}") from None


def uri_id(uri: str) -> str:
    m = re.match(r"^spotify:(?:track|album|playlist|artist):([A-Za-z0-9]{22})$", uri)
    if not m:
        raise SpotifyError("that is not a Spotify link")
    return m.group(1)


def search(query: str, kind: str = "track", limit: int = 10) -> list[dict]:
    r = api("GET", "/search", params={"q": query, "type": kind, "limit": limit}) or {}
    return [x for x in (r.get(kind + "s") or {}).get("items", []) if x]


def describe(item: dict) -> str:
    who = ", ".join(a["name"] for a in item.get("artists", []) if a.get("name"))
    return f"{item.get('name', 'Unknown')}" + (f" by {who}" if who else "")


def current_track() -> dict | None:
    r = api("GET", "/me/player/currently-playing", params={"additional_types": "track"})
    item = (r or {}).get("item")
    return item if item and item.get("type") == "track" else None


def queue_add(uri: str) -> None:
    uri_id(uri)
    api("POST", "/me/player/queue", params={"uri": uri})


def queue_search(query: str) -> str:
    """Find the best track for the words and add it to the queue. Returns what was added."""
    hits = search(query, "track", 5)
    if not hits:
        raise SpotifyError(f"no Spotify track found for {query}")
    queue_add(hits[0]["uri"])
    return describe(hits[0])


def like_current() -> str:
    t = current_track()
    if not t:
        raise SpotifyError("Spotify is not playing a track")
    save_tracks([t["id"]])
    return describe(t)


def save_tracks(ids: list[str]) -> None:
    for i in ids:
        if not re.fullmatch(r"[A-Za-z0-9]{22}", i):
            raise SpotifyError("bad track id")
    try:
        api("PUT", "/me/library", params={"uris": ",".join("spotify:track:" + i for i in ids)})
    except SpotifyError:
        api("PUT", "/me/tracks", json_body={"ids": ids})  # the older route, still live for most apps


def is_liked(track_id: str) -> bool:
    try:
        r = api("GET", "/me/tracks/contains", params={"ids": track_id})
        return bool(r and r[0])
    except SpotifyError:
        return False


def mood_tracks(mood: str, want: int = 30) -> list[dict]:
    seen: dict[str, dict] = {}
    for q in mood_queries(mood):
        for t in search(q, "track", 10):
            seen.setdefault(t["uri"], t)
    return list(seen.values())[:want]


def _post_first(paths: list[str], body: dict):
    last: SpotifyError | None = None
    for p in paths:
        try:
            return api("POST", p, json_body=body)
        except SpotifyError as e:
            last = e
    raise last or SpotifyError("Spotify refused")


def make_mood_playlist(mood: str) -> tuple[str, int]:
    """Create a private playlist named for the mood and fill it. Returns (playlist uri, track count)."""
    tracks = mood_tracks(mood)
    if not tracks:
        raise SpotifyError(f"Spotify found nothing for a {mood} playlist")
    name = f"Nimbus {mood.title()} " + time.strftime("%b %d")
    pl = _post_first(["/me/playlists"], {"name": name, "public": False,
                                          "description": f"Made by Nimbus for a {mood} mood"})
    pid = pl["id"]
    uris = [t["uri"] for t in tracks]
    _post_first([f"/playlists/{pid}/items", f"/playlists/{pid}/tracks"], {"uris": uris})
    return pl.get("uri") or f"spotify:playlist:{pid}", len(uris)


def play_context(uri: str) -> None:
    uri_id(uri)
    body = {"uris": [uri]} if ":track:" in uri else {"context_uri": uri}
    api("PUT", "/me/player/play", json_body=body)


def play_mood(mood: str) -> str:
    """Start a ready-made Spotify playlist for the mood (no playlist is created)."""
    hits = search(mood_queries(mood)[0], "playlist", 5)
    if not hits:
        raise SpotifyError(f"no {mood} playlist found")
    play_context(hits[0]["uri"])
    return hits[0].get("name") or f"a {mood} playlist"
