"""YouTube Music: find a song and open it, and tell whether a browser tab is playing it.

YouTube Music has no public API, so Nimbus does the two honest things. Search uses the optional `ytmusicapi` package
(pip install ytmusicapi; signed-out search needs no account) to get the exact song, then opens its music.youtube.com
page. Without the package it opens YouTube Music's own search page for the words. Pause, skip, volume and the
now-playing card come from the browser's media session (MPRIS on Linux, system media controls on Windows), in
mediactl.py, so they work the same as for any other player. Nothing is signed in or stored.
"""
from __future__ import annotations

import urllib.parse

BASE = "https://music.youtube.com"


def search_url(query: str) -> str:
    return f"{BASE}/search?q={urllib.parse.quote_plus(query.strip())}"


def watch_url(video_id: str, playlist: str | None = None) -> str:
    u = f"{BASE}/watch?v={urllib.parse.quote(video_id)}"
    return u + (f"&list={urllib.parse.quote(playlist)}" if playlist else "")


def _client():
    from ytmusicapi import YTMusic  # optional dependency
    return YTMusic()


def find(query: str, client_factory=_client) -> dict | None:
    """{'title', 'artist', 'url'} for the best song match, or None (no package, no match, or offline)."""
    try:
        yt = client_factory()
        hits = yt.search(query, filter="songs", limit=5)
    except Exception:  # noqa: BLE001  (ImportError, network, a changed response shape: all mean "use the search page")
        return None
    for h in hits or []:
        vid = h.get("videoId")
        if vid:
            artists = ", ".join(a.get("name", "") for a in h.get("artists") or [] if a.get("name"))
            return {"title": h.get("title", ""), "artist": artists, "url": watch_url(vid)}
    return None


def url_for(query: str, client_factory=_client) -> tuple[str, str]:
    """(url to open, sentence to say)."""
    hit = find(query, client_factory)
    if hit:
        return hit["url"], f"Playing {hit['title']}" + (f" by {hit['artist']}" if hit["artist"] else "") + " on YouTube Music"
    return search_url(query), f"Searching YouTube Music for {query}"
