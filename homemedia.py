"""Jellyfin and Plex: "play the next episode of X on the TV".

Both servers can be asked for the next unwatched episode of a show and can start it on a client that is already open
(a TV app on the same network). Nimbus finds the show by name, asks the server which episode is next, finds the
client whose name matches the words after "on" (default: a client with "tv" in its name, or the only one active), and
tells that client to play. Nothing is downloaded and nothing is changed on the server.

Setup (`python3 media_cmd.py setup jellyfin|plex` asks for the values and saves them to media-credentials.json, mode
600): Jellyfin url + api_key (Dashboard > API Keys) + user (a user name or id); Plex url + token + optional name of the
server's user. The TV app must be open and signed in to the same server, which is how both servers decide a client can
be remote controlled.
"""
from __future__ import annotations

import re
import urllib.parse

import mediacreds
import mediahttp


class HomeMediaError(Exception):
    """Spoken to the user."""


class NotConfigured(HomeMediaError):
    pass


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"[-_.:]", " ", s.lower())).strip()


def best_match(items: list[dict], name: str, key: str = "Name") -> dict | None:
    """The item whose title best matches the spoken name: exact, then prefix, then containing every word."""
    want = _norm(name)
    if not want:
        return None
    scored = []
    for it in items:
        t = _norm(str(it.get(key, "")))
        if t == want:
            s = 0
        elif t.startswith(want):
            s = 1
        elif all(w in t.split() for w in want.split()):
            s = 2
        else:
            continue
        scored.append((s, len(t), it))
    return min(scored, key=lambda x: (x[0], x[1]))[2] if scored else None


def pick_client(clients: list[dict], target: str, name_key: str, extra_keys: tuple[str, ...] = ()) -> dict:
    """Choose the remote-controllable client: by the spoken target ("the TV", "living room"), else one called TV, else
    the only one."""
    if not clients:
        raise HomeMediaError("no TV or player is open on the server: open its app first")
    words = [w for w in _norm(target).split() if w not in ("the", "my", "on", "in")]
    if words:
        def hay(c):
            return _norm(" ".join(str(c.get(k, "")) for k in (name_key, *extra_keys)))
        hits = [c for c in clients if all(w in hay(c) for w in words)]
        if hits:
            return hits[0]
        raise HomeMediaError(f"no open player matches {target}: " + ", ".join(str(c.get(name_key)) for c in clients[:4]))
    tvs = [c for c in clients if re.search(r"\btv\b|television|chromecast|fire|roku|shield|webos|tizen|android tv",
                                           _norm(str(c.get(name_key, "")) + " " + str(c.get("Client", c.get("product", "")))))]
    if tvs:
        return tvs[0]
    if len(clients) == 1:
        return clients[0]
    raise HomeMediaError("which player: " + ", ".join(str(c.get(name_key)) for c in clients[:4]))


# ================================================================ Jellyfin

class Jellyfin:
    def __init__(self, url: str, api_key: str, user: str = "") -> None:
        self.url, self.key, self.user = url.rstrip("/"), api_key, user
        self._uid = ""

    @classmethod
    def from_creds(cls) -> "Jellyfin":
        c = mediacreds.get("jellyfin")
        if not (c.get("url") and c.get("api_key")):
            raise NotConfigured("Jellyfin is not set up: run python3 media_cmd.py setup jellyfin")
        return cls(c["url"], c["api_key"], c.get("user", ""))

    def get(self, path: str, **params):
        return self._req("GET", path, params)

    def _req(self, method: str, path: str, params: dict | None = None):
        try:
            return mediahttp.request(method, self.url + path, params=params, headers={"X-Emby-Token": self.key})
        except mediahttp.HttpError as e:
            raise HomeMediaError("Jellyfin refused the key" if e.status in (401, 403) else f"Jellyfin said {e}") from None
        except ConnectionError as e:
            raise HomeMediaError(str(e)) from None

    def user_id(self) -> str:
        if self._uid:
            return self._uid
        users = self.get("/Users") or []
        if self.user:
            u = next((u for u in users if self.user.lower() in (u["Name"].lower(), u["Id"].lower())), None)
            if not u:
                raise HomeMediaError(f"no Jellyfin user called {self.user}")
        else:
            u = next((u for u in users if not (u.get("Policy") or {}).get("IsDisabled")), users[0] if users else None)
        if not u:
            raise HomeMediaError("Jellyfin has no users")
        self._uid = u["Id"]
        return self._uid

    def find_series(self, name: str) -> dict:
        r = self.get("/Items", searchTerm=name, IncludeItemTypes="Series", Recursive="true", Limit=10,
                     userId=self.user_id())
        hit = best_match((r or {}).get("Items", []), name)
        if not hit:
            raise HomeMediaError(f"{name} is not in Jellyfin")
        return hit

    def next_episode(self, series: dict) -> dict:
        r = self.get("/Shows/NextUp", seriesId=series["Id"], userId=self.user_id(), Limit=1)
        items = (r or {}).get("Items", [])
        if items:
            return items[0]
        # nothing in progress: the first episode, found by index order
        r = self.get(f"/Shows/{series['Id']}/Episodes", userId=self.user_id())
        eps = [e for e in (r or {}).get("Items", []) if e.get("ParentIndexNumber", 0) >= 1] or (r or {}).get("Items", [])
        unplayed = [e for e in eps if not (e.get("UserData") or {}).get("Played")]
        if not (unplayed or eps):
            raise HomeMediaError(f"{series['Name']} has no episodes")
        return (unplayed or eps)[0]

    def clients(self) -> list[dict]:
        r = self.get("/Sessions", ControllableByUserId=self.user_id()) or []
        return [s for s in r if s.get("SupportsRemoteControl")]

    def play(self, item_id: str, session_id: str) -> None:
        self._req("POST", f"/Sessions/{session_id}/Playing", {"playCommand": "PlayNow", "itemIds": item_id})

    def play_next_episode(self, show: str, target: str = "") -> str:
        series = self.find_series(show)
        ep = self.next_episode(series)
        client = pick_client(self.clients(), target, "DeviceName", ("Client",))
        self.play(ep["Id"], client["Id"])
        return f"{series['Name']} S{ep.get('ParentIndexNumber', 0)}E{ep.get('IndexNumber', 0)} on {client.get('DeviceName', 'the player')}"

    def play_title(self, title: str, target: str = "") -> str:
        r = self.get("/Items", searchTerm=title, IncludeItemTypes="Movie,Episode", Recursive="true", Limit=10,
                     userId=self.user_id())
        hit = best_match((r or {}).get("Items", []), title)
        if not hit:
            raise HomeMediaError(f"{title} is not in Jellyfin")
        client = pick_client(self.clients(), target, "DeviceName", ("Client",))
        self.play(hit["Id"], client["Id"])
        return f"{hit['Name']} on {client.get('DeviceName', 'the player')}"


# ================================================================ Plex

class Plex:
    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    @classmethod
    def from_creds(cls) -> "Plex":
        c = mediacreds.get("plex")
        if not (c.get("url") and c.get("token")):
            raise NotConfigured("Plex is not set up: run python3 media_cmd.py setup plex")
        return cls(c["url"], c["token"])

    def get(self, path: str, headers: dict | None = None, **params):
        try:
            return mediahttp.request("GET", self.url + path, params=params,
                                     headers={"X-Plex-Token": self.token, **(headers or {})})
        except mediahttp.HttpError as e:
            raise HomeMediaError("Plex refused the token" if e.status in (401, 403) else f"Plex said {e}") from None
        except ConnectionError as e:
            raise HomeMediaError(str(e)) from None

    def _container(self, path: str, **params) -> dict:
        return ((self.get(path, **params) or {}).get("MediaContainer")) or {}

    def find_show(self, name: str) -> dict:
        items = self._container("/search", query=name, type=2, limit=10).get("Metadata", [])
        hit = best_match(items, name, "title")
        if not hit:
            raise HomeMediaError(f"{name} is not in Plex")
        return hit

    def next_episode(self, show: dict) -> dict:
        key = show["ratingKey"]
        deck = self._container(f"/library/metadata/{key}", includeOnDeck=1).get("OnDeck", {})
        od = deck.get("Metadata") if isinstance(deck, dict) else None
        if od:
            return od[0]
        eps = self._container(f"/library/metadata/{key}/allLeaves").get("Metadata", [])
        unwatched = [e for e in eps if not e.get("viewCount")]
        if not (unwatched or eps):
            raise HomeMediaError(f"{show['title']} has no episodes")
        return (unwatched or eps)[0]

    def machine_id(self) -> str:
        return self._container("/identity").get("machineIdentifier", "")

    def clients(self) -> list[dict]:
        return self._container("/clients").get("Server", [])

    def play(self, item: dict, client: dict) -> None:
        u = urllib.parse.urlsplit(self.url)
        self.get("/player/playback/playMedia",
                 headers={"X-Plex-Target-Client-Identifier": client["machineIdentifier"]},
                 key=f"/library/metadata/{item['ratingKey']}", offset=item.get("viewOffset", 0),
                 machineIdentifier=self.machine_id(), address=u.hostname, port=u.port or 32400,
                 protocol=u.scheme or "http", token=self.token)

    def play_title(self, title: str, target: str = "") -> str:
        items = [m for m in self._container("/search", query=title, limit=10).get("Metadata", [])
                 if m.get("type") in ("movie", "episode")]
        hit = best_match(items, title, "title")
        if not hit:
            raise HomeMediaError(f"{title} is not in Plex")
        client = pick_client(self.clients(), target, "name", ("product", "platform"))
        self.play(hit, client)
        return f"{hit['title']} on {client.get('name', 'the player')}"

    def play_next_episode(self, show: str, target: str = "") -> str:
        s = self.find_show(show)
        ep = self.next_episode(s)
        client = pick_client(self.clients(), target, "name", ("product", "platform"))
        self.play(ep, client)
        return f"{s['title']} S{ep.get('parentIndex', 0)}E{ep.get('index', 0)} on {client.get('name', 'the player')}"


def configured() -> list[str]:
    out = []
    if all(mediacreds.get("jellyfin").get(k) for k in ("url", "api_key")):
        out.append("jellyfin")
    if all(mediacreds.get("plex").get(k) for k in ("url", "token")):
        out.append("plex")
    return out


def play_next_episode(show: str, target: str = "", server: str = "") -> str:
    """Try the configured server(s); a show missing from one is tried on the other."""
    order = [server] if server else configured()
    if not order:
        raise NotConfigured("Jellyfin or Plex is not set up: run python3 media_cmd.py setup jellyfin")
    err: HomeMediaError | None = None
    for s in order:
        try:
            return (Jellyfin if s == "jellyfin" else Plex).from_creds().play_next_episode(show, target)
        except HomeMediaError as e:
            err = e
            if "is not in" not in str(e):
                raise
    raise err  # type: ignore[misc]


def play_title(title: str, target: str = "", server: str = "") -> str:
    order = [server] if server else configured()
    if not order:
        raise NotConfigured("Jellyfin or Plex is not set up: run python3 media_cmd.py setup jellyfin")
    err: HomeMediaError | None = None
    for s in order:
        try:
            return (Jellyfin if s == "jellyfin" else Plex).from_creds().play_title(title, target)
        except HomeMediaError as e:
            err = e
            if "is not in" not in str(e):
                raise
    raise err  # type: ignore[misc]
