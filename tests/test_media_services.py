"""Media integrations: Spotify, YouTube Music, Jellyfin/Plex, the universal player layer and the now-playing card.

Everything outside the process is faked: HTTP goes through mediahttp.opener, players through injected runners and a
fake winsys, and the credentials file lives in a temp dir. No audio is played and no mic or window is touched."""
import io
import json
import os
import pathlib
import stat
import sys
import tempfile
import time
import unittest
from tests.winpaths import file_url, assert_mode
import urllib.error
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import homemedia
import media_cmd
import mediactl
import mediacreds
import mediahttp
import spotify_api
import ytmusic


class FakeHttp:
    """Replaces mediahttp.opener. routes: {(METHOD, path-suffix): json or callable(req)->json}. Records requests."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, req, timeout):
        url = req.full_url
        path = url.split("?")[0]
        self.calls.append((req.get_method(), url, req.data, dict(req.header_items())))
        for (m, suffix), resp in self.routes.items():
            if m == req.get_method() and path.endswith(suffix):
                if isinstance(resp, int):
                    raise urllib.error.HTTPError(url, resp, "err", {}, None)
                body = resp(req) if callable(resp) else resp
                return io.BytesIO(b"" if body is None else json.dumps(body).encode())
        raise urllib.error.HTTPError(url, 404, "no route", {}, None)

    def find(self, method, suffix):
        return [c for c in self.calls if c[0] == method and c[1].split("?")[0].endswith(suffix)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name, "APPDATA": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        for k in [k for k in os.environ if k.startswith("NIMBUS_")]:
            del os.environ[k]
        mock.patch.object(mediacreds, "HOME", self.tmp.name).start()
        self.addCleanup(mock.patch.stopall)

    def http(self, routes):
        fake = FakeHttp(routes)
        mock.patch.object(mediahttp, "opener", fake).start()
        return fake


class Credentials(Base):
    @unittest.skipIf(sys.platform.startswith("win"), "POSIX permission bits")
    def test_file_is_private_and_atomic(self):
        mediacreds.save("jellyfin", {"url": "http://x", "api_key": "SECRET"})
        assert_mode(self, mediacreds.path(), 0o600)
        self.assertEqual([f for f in os.listdir(mediacreds.config_dir()) if f.startswith(".media-")], [])

    def test_describe_hides_secrets_and_env_overrides(self):
        mediacreds.save("plex", {"url": "http://p", "token": "TOK"})
        self.assertEqual(mediacreds.describe("plex"), {"url": "http://p", "token": "set"})
        with mock.patch.dict(os.environ, {"NIMBUS_PLEX_TOKEN": "ENV"}):
            self.assertEqual(mediacreds.get("plex")["token"], "ENV")

    def test_save_merges_and_removes(self):
        mediacreds.save("spotify", {"a": 1, "b": 2})
        mediacreds.save("spotify", {"b": None, "c": 3})
        self.assertEqual(mediacreds.get("spotify"), {"a": 1, "c": 3})
        mediacreds.forget("spotify")
        self.assertEqual(mediacreds.get("spotify"), {})


class SpotifyTests(Base):
    def connect(self):
        mediacreds.save("spotify", {"client_id": "cid", "access_token": "AT", "refresh_token": "RT",
                                    "expires_at": time.time() + 3000})

    def test_pkce_pair_and_auth_url(self):
        v, c = spotify_api.pkce_pair()
        self.assertTrue(43 <= len(v) <= 128)
        self.assertNotIn("=", c)
        url = spotify_api.auth_url("cid", c, "st")
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("127.0.0.1%3A8898", url)
        self.assertNotIn(v, url)

    def test_not_connected_message(self):
        with self.assertRaises(spotify_api.NotConnected):
            spotify_api.access_token()

    def test_refresh_when_expired(self):
        mediacreds.save("spotify", {"client_id": "cid", "access_token": "OLD", "refresh_token": "RT", "expires_at": 1})
        fake = self.http({("POST", "/api/token"): {"access_token": "NEW", "expires_in": 3600}})
        self.assertEqual(spotify_api.access_token(), "NEW")
        self.assertIn(b"grant_type=refresh_token", fake.calls[0][2])
        self.assertEqual(mediacreds.get("spotify")["refresh_token"], "RT")  # kept when Spotify sends none

    def test_revoked_refresh_token_asks_to_reconnect(self):
        mediacreds.save("spotify", {"client_id": "cid", "refresh_token": "RT", "expires_at": 1})
        self.http({("POST", "/api/token"): 400})
        with self.assertRaises(spotify_api.NotConnected):
            spotify_api.access_token()
        self.assertNotIn("refresh_token", mediacreds.get("spotify"))

    def test_queue_search_adds_best_hit(self):
        self.connect()
        tid = "4u7EnebtmKWzUH433cf5Qv"
        fake = self.http({("GET", "/search"): {"tracks": {"items": [
            {"name": "Bohemian Rhapsody", "uri": f"spotify:track:{tid}", "artists": [{"name": "Queen"}]}]}},
            ("POST", "/me/player/queue"): None})
        self.assertEqual(spotify_api.queue_search("bohemian rhapsody"), "Bohemian Rhapsody by Queen")
        q = fake.find("POST", "/me/player/queue")[0]
        self.assertIn(f"uri=spotify%3Atrack%3A{tid}", q[1])
        self.assertEqual(q[3]["Authorization"], "Bearer AT")

    def test_no_player_is_spoken_plainly(self):
        self.connect()
        self.http({("GET", "/search"): {"tracks": {"items": [{"name": "x", "uri": "spotify:track:4u7EnebtmKWzUH433cf5Qv",
                                                              "artists": []}]}}, ("POST", "/me/player/queue"): 404})
        with self.assertRaisesRegex(spotify_api.SpotifyError, "no Spotify player"):
            spotify_api.queue_search("x")

    def test_like_current_saves_track(self):
        self.connect()
        tid = "4u7EnebtmKWzUH433cf5Qv"
        fake = self.http({("GET", "/me/player/currently-playing"): {"item": {"type": "track", "id": tid, "name": "Song",
                          "artists": [{"name": "A"}, {"name": "B"}]}}, ("PUT", "/me/library"): None})
        self.assertEqual(spotify_api.like_current(), "Song by A, B")
        self.assertIn("spotify%3Atrack%3A" + tid, fake.find("PUT", "/me/library")[0][1])

    def test_like_falls_back_to_older_route(self):
        self.connect()
        tid = "4u7EnebtmKWzUH433cf5Qv"
        fake = self.http({("PUT", "/me/library"): 404, ("PUT", "/me/tracks"): None})
        spotify_api.save_tracks([tid])
        self.assertEqual(json.loads(fake.find("PUT", "/me/tracks")[0][2]), {"ids": [tid]})

    def test_like_nothing_playing(self):
        self.connect()
        self.http({("GET", "/me/player/currently-playing"): None})
        with self.assertRaisesRegex(spotify_api.SpotifyError, "not playing"):
            spotify_api.like_current()

    def test_bad_track_id_never_reaches_the_api(self):
        self.connect()
        fake = self.http({})
        with self.assertRaises(spotify_api.SpotifyError):
            spotify_api.save_tracks(["x; drop"])
        self.assertEqual(fake.calls, [])

    def test_moods(self):
        self.assertEqual(spotify_api.canonical_mood("Studying"), "focus")
        self.assertEqual(spotify_api.canonical_mood("lo-fi"), "chill")
        self.assertIsNone(spotify_api.canonical_mood("banana"))
        self.assertEqual(len(spotify_api.mood_queries("rainy day")), 3)

    def test_mood_playlist_is_private_deduped_and_filled(self):
        self.connect()
        ids = [f"{i:022d}" for i in range(12)]
        items = [{"name": f"S{i}", "uri": "spotify:track:" + ids[i % 12], "artists": []} for i in range(10)]
        fake = self.http({("GET", "/search"): {"tracks": {"items": items + items[:3]}},
                          ("POST", "/me/playlists"): {"id": "P" * 22, "uri": "spotify:playlist:" + "P" * 22},
                          ("POST", f"/playlists/{'P' * 22}/items"): {"snapshot_id": "s"}})
        uri, n = spotify_api.make_mood_playlist("focus")
        self.assertEqual((uri, n), ("spotify:playlist:" + "P" * 22, 10))
        created = json.loads(fake.find("POST", "/me/playlists")[0][2])
        self.assertIs(created["public"], False)
        self.assertEqual(len(json.loads(fake.find("POST", f"/playlists/{'P' * 22}/items")[0][2])["uris"]), 10)

    def test_playlist_items_route_fallback(self):
        self.connect()
        pid = "P" * 22
        fake = self.http({("GET", "/search"): {"tracks": {"items": [{"name": "a", "uri": "spotify:track:" + "a" * 22, "artists": []}]}},
                          ("POST", "/me/playlists"): {"id": pid}, ("POST", f"/playlists/{pid}/tracks"): {"snapshot_id": "s"}})
        spotify_api.make_mood_playlist("sad")
        self.assertTrue(fake.find("POST", f"/playlists/{pid}/tracks"))

    def test_play_mood_starts_context(self):
        self.connect()
        pl = "spotify:playlist:" + "Q" * 22
        fake = self.http({("GET", "/search"): {"playlists": {"items": [None, {"name": "Deep Focus", "uri": pl}]}},
                          ("PUT", "/me/player/play"): None})
        self.assertEqual(spotify_api.play_mood("focus"), "Deep Focus")
        self.assertEqual(json.loads(fake.find("PUT", "/me/player/play")[0][2]), {"context_uri": pl})

    def test_login_flow_exchanges_code_without_secret(self):
        mediacreds.save("spotify", {"client_id": "cid"})
        fake = self.http({("POST", "/api/token"): {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600}})
        seen = {}

        def browser(url):  # play the browser: hit the redirect with the state Spotify was given
            import threading
            import urllib.parse
            import urllib.request
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            seen.update(q)

            def hit():
                time.sleep(0.2)
                urllib.request.urlopen(f"{spotify_api.REDIRECT}?code=CODE&state={q['state']}", timeout=3).read()
            threading.Thread(target=hit, daemon=True).start()
        try:
            self.assertEqual(spotify_api.login(browser, timeout=10), "Spotify is connected")
        except OSError as e:
            self.skipTest(f"cannot bind the loopback port here: {e}")
        form = fake.calls[0][2].decode()
        self.assertIn("code=CODE", form)
        self.assertIn("code_verifier=", form)
        self.assertNotIn("client_secret", form)
        self.assertEqual(mediacreds.get("spotify")["refresh_token"], "RT")


class YouTubeMusic(unittest.TestCase):
    def test_search_url(self):
        self.assertEqual(ytmusic.search_url("a b&c"), "https://music.youtube.com/search?q=a+b%26c")

    def test_find_uses_ytmusicapi_when_present(self):
        class YT:
            def search(self, q, filter=None, limit=5):
                return [{"title": "No ID"}, {"videoId": "abc123", "title": "Song", "artists": [{"name": "Band"}]}]
        url, say = ytmusic.url_for("song", lambda: YT())
        self.assertEqual(url, "https://music.youtube.com/watch?v=abc123")
        self.assertEqual(say, "Playing Song by Band on YouTube Music")

    def test_falls_back_to_search_page_without_package_or_network(self):
        def boom():
            raise ImportError("no ytmusicapi")
        url, say = ytmusic.url_for("some song", boom)
        self.assertTrue(url.startswith("https://music.youtube.com/search?q=some+song"))
        self.assertIn("Searching", say)


class HomeMedia(Base):
    def jf(self, extra=None):
        mediacreds.save("jellyfin", {"url": "http://jf:8096", "api_key": "KEY", "user": "nick"})
        routes = {
            ("GET", "/Users"): [{"Id": "u1", "Name": "nick"}],
            ("GET", "/Items"): {"Items": [{"Id": "s1", "Name": "Severance"}, {"Id": "s2", "Name": "Severance Extras"}]},
            ("GET", "/Shows/NextUp"): {"Items": [{"Id": "e5", "ParentIndexNumber": 1, "IndexNumber": 5}]},
            ("GET", "/Sessions"): [
                {"Id": "ph", "DeviceName": "Pixel", "Client": "Jellyfin Android", "SupportsRemoteControl": True},
                {"Id": "tv", "DeviceName": "Living room", "Client": "Jellyfin Android TV", "SupportsRemoteControl": True},
                {"Id": "web", "DeviceName": "Firefox", "Client": "Jellyfin Web", "SupportsRemoteControl": False}],
            ("POST", "/Sessions/tv/Playing"): None, ("POST", "/Sessions/ph/Playing"): None,
        }
        routes.update(extra or {})
        return self.http(routes)

    def test_next_episode_on_the_tv(self):
        fake = self.jf()
        said = homemedia.play_next_episode("severance", "the TV")
        self.assertEqual(said, "Severance S1E5 on Living room")
        post = fake.find("POST", "/Sessions/tv/Playing")[0]
        self.assertIn("itemIds=e5", post[1])
        self.assertIn("playCommand=PlayNow", post[1])
        self.assertEqual(post[3]["X-emby-token"], "KEY")

    def test_named_client_beats_tv_default(self):
        fake = self.jf()
        homemedia.play_next_episode("severance", "pixel")
        self.assertTrue(fake.find("POST", "/Sessions/ph/Playing"))

    def test_exact_title_beats_longer_match(self):
        self.assertEqual(homemedia.best_match([{"Name": "Severance Extras"}, {"Name": "Severance"}], "severance")["Name"], "Severance")

    def test_unknown_target_lists_players(self):
        self.jf()
        with self.assertRaisesRegex(homemedia.HomeMediaError, "no open player matches kitchen"):
            homemedia.play_next_episode("severance", "kitchen")

    def test_no_clients_open(self):
        self.jf({("GET", "/Sessions"): []})
        with self.assertRaisesRegex(homemedia.HomeMediaError, "open its app"):
            homemedia.play_next_episode("severance", "")

    def test_bad_key_message_has_no_secret(self):
        self.jf({("GET", "/Users"): 401})
        with self.assertRaises(homemedia.HomeMediaError) as cx:
            homemedia.play_next_episode("severance")
        self.assertNotIn("KEY", str(cx.exception))

    def test_not_configured(self):
        with self.assertRaises(homemedia.NotConfigured):
            homemedia.play_next_episode("x")

    def test_falls_through_to_plex_when_jellyfin_lacks_the_show(self):
        mediacreds.save("plex", {"url": "http://plex:32400", "token": "TOK"})
        fake = self.jf({("GET", "/Items"): {"Items": []}})
        fake.routes.update({
            ("GET", "/search"): {"MediaContainer": {"Metadata": [{"ratingKey": "10", "title": "Andor", "type": "show"}]}},
            ("GET", "/library/metadata/10"): {"MediaContainer": {"OnDeck": {"Metadata": [
                {"ratingKey": "99", "parentIndex": 2, "index": 3, "viewOffset": 5000}]}}},
            ("GET", "/identity"): {"MediaContainer": {"machineIdentifier": "SRV"}},
            ("GET", "/clients"): {"MediaContainer": {"Server": [{"name": "Bedroom TV", "machineIdentifier": "CLI", "product": "Plex for Android TV"}]}},
            ("GET", "/player/playback/playMedia"): None})
        self.assertEqual(homemedia.play_next_episode("andor", "tv"), "Andor S2E3 on Bedroom TV")
        play = fake.find("GET", "/player/playback/playMedia")[0]
        self.assertEqual(play[3]["X-plex-target-client-identifier"], "CLI")
        self.assertIn("key=%2Flibrary%2Fmetadata%2F99", play[1])
        self.assertIn("machineIdentifier=SRV", play[1])

    def test_plex_first_unwatched_when_nothing_on_deck(self):
        mediacreds.save("plex", {"url": "http://plex:32400", "token": "TOK"})
        self.http({("GET", "/library/metadata/10"): {"MediaContainer": {}},
                   ("GET", "/library/metadata/10/allLeaves"): {"MediaContainer": {"Metadata": [
                       {"ratingKey": "1", "viewCount": 2}, {"ratingKey": "2"}, {"ratingKey": "3"}]}}})
        self.assertEqual(homemedia.Plex.from_creds().next_episode({"ratingKey": "10", "title": "T"})["ratingKey"], "2")


class Commands(unittest.TestCase):
    def test_phrases(self):
        cases = {
            "queue bohemian rhapsody": ("queue", {"query": "bohemian rhapsody"}),
            "Add Hello by Adele to the queue": ("queue", {"query": "Hello by Adele"}),
            "like this song": ("like", {}),
            "add this song to my liked songs": ("like", {}),
            "make me a workout playlist": ("make_playlist", {"mood": "workout"}),
            "create a rainy day playlist": ("make_playlist", {"mood": "rainy day"}),
            "play a chill playlist": ("play_mood", {"mood": "chill"}),
            "play something for studying": ("play_mood", {"mood": "focus"}),
            "play some relaxing music": ("play_mood", {"mood": "relax"}),
            "play despacito on youtube music": ("ytmusic", {"query": "despacito"}),
            "play the next episode of Severance on the TV": ("next_episode", {"show": "Severance", "target": "the TV", "server": ""}),
            "play the next episode of The Office on plex": ("next_episode", {"show": "The Office", "server": "plex", "target": ""}),
            "continue watching Andor on jellyfin on the living room tv": ("next_episode", {"show": "Andor", "server": "jellyfin", "target": "the living room tv"}),
            "watch Dune on jellyfin": ("title", {"title": "Dune", "server": "jellyfin"}),
            "connect Spotify": ("spotify_connect", {}),
        }
        for text, (op, want) in cases.items():
            m = media_cmd.match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[1]["do"], "media_svc")
            self.assertEqual(m[1]["op"], op, text)
            for k, v in want.items():
                self.assertEqual(m[1][k], v, text)

    def test_leaves_other_commands_alone(self):
        for text in ("play bohemian rhapsody by queen", "pause", "next song", "what time is it", "play a playlist called gym",
                     "like it", "queue", "open youtube", "play the next song"):
            self.assertIsNone(media_cmd.match(text), text)

    def test_quick_routes_them(self):
        import quick
        m = quick.match("queue hello by adele")
        self.assertEqual(m[1]["do"], "media_svc")
        self.assertEqual(quick.match("hey nimbus, please like this song")[1]["op"], "like")

    def test_run_speaks_errors_not_tracebacks(self):
        with mock.patch.object(spotify_api, "like_current", side_effect=spotify_api.NotConnected("say connect Spotify")):
            with self.assertRaisesRegex(RuntimeError, "connect Spotify"):
                media_cmd.run({"op": "like"})

    def test_run_results(self):
        with mock.patch.object(spotify_api, "queue_search", return_value="Hello by Adele"):
            r = media_cmd.run({"op": "queue", "query": "hello"})
        self.assertEqual(r["say"], "Queued Hello by Adele")
        opened = []
        r = media_cmd.run({"op": "ytmusic", "query": "x"}, opener=opened.append)
        self.assertEqual(len(opened), 1)
        with mock.patch.object(homemedia, "play_next_episode", return_value="Severance S1E5 on TV") as p:
            r = media_cmd.run({"op": "next_episode", "show": "Severance", "target": "tv", "server": ""})
        p.assert_called_once_with("Severance", "tv", "")
        self.assertEqual(r["card"]["text"], "Severance S1E5 on TV")

    def test_make_playlist_survives_no_open_player(self):
        with mock.patch.object(spotify_api, "make_mood_playlist", return_value=("spotify:playlist:" + "a" * 22, 12)), \
             mock.patch.object(spotify_api, "play_context", side_effect=spotify_api.SpotifyError("no player")):
            self.assertIn("12 songs", media_cmd.run({"op": "make_playlist", "mood": "focus"})["say"])

    def test_status_never_contains_secrets(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d, "APPDATA": d}):
            mediacreds.save("plex", {"url": "http://p", "token": "TOPSECRET"})
            self.assertNotIn("TOPSECRET", json.dumps(media_cmd.status()))

    def test_setup_saves_without_echo(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d, "APPDATA": d}):
            media_cmd.setup("plex", ask=lambda p: "http://p:32400", ask_secret=lambda p: "TOK")
            self.assertEqual(mediacreds.get("plex"), {"url": "http://p:32400", "token": "TOK"})


MPRIS_NAMES = '''method return
   array [
      string "org.freedesktop.DBus"
      string "org.mpris.MediaPlayer2.spotify"
      string "org.mpris.MediaPlayer2.firefox.instance_1_2"
   ]'''


def fake_dbus(players):
    """A `run` for MprisBackend answering from a dict {bus: {status, title, artist, length_us, pos_us, art}}."""
    def run(*cmd, timeout=6):
        if "org.freedesktop.DBus.ListNames" in cmd:
            return "\n".join(f'   string "{b}"' for b in players)
        bus = next(c for c in cmd if c.startswith("--dest=")).split("=", 1)[1]
        p = players[bus]
        if "string:PlaybackStatus" in cmd:
            return f'   variant       string "{p["status"]}"'
        if "string:Position" in cmd:
            return f'   variant       int64 {p["pos_us"]}'
        if "string:Identity" in cmd:
            return f'   variant       string "{p["name"]}"'
        if "string:Metadata" in cmd:
            return (f'   variant       array [\n      dict entry(\n         string "xesam:title"\n         variant             string "{p["title"]}"\n      )\n'
                    f'      dict entry(\n         string "xesam:artist"\n         variant             array [\n               string "{p["artist"]}"\n            ]\n      )\n'
                    f'      dict entry(\n         string "mpris:length"\n         variant             int64 {p["length_us"]}\n      )\n'
                    f'      dict entry(\n         string "mpris:artUrl"\n         variant             string "{p.get("art", "")}"\n      )\n   ]')
        calls.append(cmd)
        return ""
    calls = []
    run.calls = calls
    return run


class Players(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(mediactl.classify("spotify"), "spotify")
        self.assertEqual(mediactl.classify("firefox.instance_1", "Song - YouTube Music"), "ytmusic")
        self.assertEqual(mediactl.classify("chrome", "Cats - YouTube"), "youtube")
        self.assertEqual(mediactl.classify("chrome", "Show - Jellyfin"), "jellyfin")
        self.assertEqual(mediactl.classify("mpv"), "other")
        self.assertEqual(mediactl.classify("AppleMusic"), "music")

    def players(self):
        return {"org.mpris.MediaPlayer2.spotify": dict(status="Paused", title="A", artist="X", length_us=200_000_000, pos_us=50_000_000, name="Spotify",
                                                        art="https://open.spotify.com/image/abc"),
                "org.mpris.MediaPlayer2.firefox.instance_1_2": dict(status="Playing", title="B - YouTube Music", artist="Y",
                                                                     length_us=100_000_000, pos_us=1_000_000, name="Mozilla Firefox")}

    def test_mpris_sessions_and_active_prefers_playing(self):
        be = mediactl.MprisBackend(run=fake_dbus(self.players()))
        ss = be.sessions()
        self.assertEqual({s["source"] for s in ss}, {"spotify", "ytmusic"})
        sp = next(s for s in ss if s["source"] == "spotify")
        self.assertEqual((sp["pos"], sp["len"], sp["art"]), (50.0, 200.0, "https://i.scdn.co/image/abc"))
        self.assertEqual(mediactl.active(ss)["source"], "ytmusic")

    def test_mpris_control_targets_the_active_player(self):
        run = fake_dbus(self.players())
        be = mediactl.MprisBackend(run=run)
        self.assertEqual(mediactl.control("next", be), "Mozilla Firefox")
        self.assertIn("--dest=org.mpris.MediaPlayer2.firefox.instance_1_2", run.calls[-1])
        self.assertTrue(run.calls[-1][-1].endswith("Player.Next"))
        mediactl.control("seek", be, 10)
        self.assertEqual(run.calls[-1][-1], "int64:10000000")

    def test_nothing_playing(self):
        with self.assertRaises(mediactl.NothingPlaying):
            mediactl.now_playing(mediactl.MprisBackend(run=fake_dbus({})))

    def test_card_has_source_and_like_only_when_connected(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d, "APPDATA": d}):
            players = {"org.mpris.MediaPlayer2.spotify": self.players()["org.mpris.MediaPlayer2.spotify"]}
            be = mediactl.MprisBackend(run=fake_dbus(players))
            c = mediactl.now_playing(be)["card"]
            self.assertEqual((c["source"], c["can_like"], c["playing"]), ("spotify", False, False))
            mediacreds.save("spotify", {"refresh_token": "RT"})
            self.assertTrue(mediactl.now_playing(be)["card"]["can_like"])

    def test_windows_backend_with_mocked_winsys(self):
        w = mock.Mock()
        w.media_sessions.return_value = [
            {"sid": "S1", "id": "chrome", "name": "Chrome", "status": "Playing", "title": "T - YouTube Music", "artist": "A",
             "art": "", "pos": 3, "len": 99},
            {"sid": "S2", "id": "spotify", "name": "Spotify", "status": "Paused", "title": "U", "artist": "B", "pos": 0, "len": 10}]
        be = mediactl.WindowsBackend(w)
        self.assertEqual(mediactl.control("toggle", be), "Chrome")
        w.media_command.assert_called_with("S1", "toggle")
        mediactl.control("seek", be, 30)
        w.media_command.assert_called_with("S1", "position", 30.0)
        self.assertEqual(mediactl.now_playing(be)["card"]["source"], "ytmusic")

    def test_windows_backend_without_winrt_reports_nothing(self):
        w = mock.Mock()
        w.media_sessions.side_effect = ImportError
        with self.assertRaises(mediactl.NothingPlaying):
            mediactl.now_playing(mediactl.WindowsBackend(w))

    def test_mac_backend_with_applescript(self):
        def run(*cmd, timeout=6):
            script = cmd[-1]
            if "is running" in script:
                return "true" if '"Spotify"' in script else "false"
            return "playing|Song|Artist|Album|12.5|180" if "Spotify" in script else ""
        be = mediactl.MacBackend(run=run)
        card = mediactl.now_playing(be)["card"]
        self.assertEqual((card["title"], card["source"], card["pos"], card["len"], card["playing"]),
                         ("Song", "spotify", 12.5, 180.0, True))
        sent = []
        mediactl.MacBackend(run=lambda *c, timeout=6: sent.append(c[-1]) or ("true" if "is running" in c[-1] else "playing|S|A|B|1|2")).command("Spotify", "toggle")
        self.assertIn('tell application "Spotify" to playpause', sent)

    def test_mac_with_no_players_degrades(self):
        be = mediactl.MacBackend(run=lambda *c, timeout=6: "false")
        with self.assertRaises(mediactl.NothingPlaying):
            mediactl.now_playing(be)

    def test_backend_choice_by_platform(self):
        self.assertIsInstance(mediactl.backend_for("win32"), mediactl.WindowsBackend)
        self.assertIsInstance(mediactl.backend_for("darwin"), mediactl.MacBackend)
        self.assertIsInstance(mediactl.backend_for("linux"), mediactl.MprisBackend)

    def test_decorate_existing_cards(self):
        c = mediactl.decorate({"type": "media", "player": "spotify", "title": "t"})
        self.assertEqual(c["source"], "spotify")
        self.assertEqual(mediactl.decorate({"type": "timer"}), {"type": "timer"})


@unittest.skipUnless(__import__("importlib").util.find_spec("PySide6"), "PySide6 not installed")
class NowPlayingCardRender(unittest.TestCase):
    """Renders shell/ResultCard.qml (the bar's card on Linux and Windows) offscreen with a media card."""

    WRAP = '''
import QtQuick
import "%(shell)s" as S
Item {
    id: host; width: 700; height: 260
    QtObject { id: ui
        readonly property string sans: "Sans"; readonly property color glass: "#f51b1d30"; readonly property color hairline: "#24ffffff"
        readonly property color cyan: "#83e4fa"; readonly property color violet: "#bdaaff"; readonly property color ink: "#f5f5ff"
        readonly property color dim: "#b0b4ce"; readonly property color danger: "#ff899c"
        readonly property color wash: Qt.rgba(1, 1, 1, 0.06); readonly property color washLine: Qt.rgba(1, 1, 1, 0.08)
        readonly property color glassHi: "#1b1d30"; property real fs: 1.0; property bool hc: false; property bool iconFont: false
        function toClient(x) {} }
    S.ResultCard { id: card; ui: ui; d: %(data)s; objectName: "card" }
    property var actions: []
    Connections { target: card; function onAction(w, a) { host.actions.push(w + ":" + a) } }
    function countHint(item, hint) {
        let n = (item.hint === hint && item.visible) ? 1 : 0
        for (let i = 0; i < item.children.length; i++) n += countHint(item.children[i], hint)
        return n
    }
    property int likeCount: -1
    property bool sourceShown: false
    function captionHas(item, text) {
        if (item.text !== undefined && String(item.text).indexOf(text) >= 0) return true
        for (let i = 0; i < item.children.length; i++) if (captionHas(item.children[i], text)) return true
        return false
    }
    function refresh() { likeCount = countHint(card, "Like this song"); sourceShown = captionHas(card, "Spotify") }
}
'''

    def render(self, data):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "wrap.qml"
            p.write_text(self.WRAP % {"shell": file_url(ROOT / "shell"), "data": json.dumps(data)}, encoding="utf-8")
            view = QQuickView()
            errors = []
            view.engine().warnings.connect(lambda ws: errors.extend(w.toString() for w in ws))
            view.setSource(QUrl.fromLocalFile(str(p)))
            self.assertEqual(view.status(), QQuickView.Ready, [e.toString() for e in view.errors()])
            view.setColor("#0d0e1a")
            view.show()
            end = time.time() + 0.8  # let the card's 300 ms appear animation finish
            while time.time() < end:
                app.processEvents()
                time.sleep(0.02)
            img = view.grabWindow()
            root = view.rootObject()
            root.refresh()
            like, cap = root.property("likeCount"), root.property("sourceShown")
            view.close()
            return img, errors, like, cap

    def test_spotify_card_shows_like_and_source(self):
        img, errors, like, cap = self.render({"type": "media", "title": "Song", "artist": "Artist", "art": "", "pos": 10,
                                              "len": 200, "playing": True, "player": "spotify", "source": "spotify", "can_like": True})
        self.assertFalse(img.isNull())
        self.assertEqual([e for e in errors if "ResultCard" in e or "wrap.qml" in e], [])
        self.assertEqual(like, 1)
        self.assertTrue(cap)

    def test_other_players_have_no_like_button(self):
        img, errors, like, cap = self.render({"type": "media", "title": "Song", "artist": "A", "art": "", "pos": 0,
                                              "len": 0, "playing": False, "player": "mpv", "source": "other", "can_like": False})
        self.assertFalse(img.isNull())
        self.assertEqual(like, 0)
        self.assertFalse(cap)


if __name__ == "__main__":
    unittest.main()
