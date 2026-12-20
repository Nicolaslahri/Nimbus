import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import calendar
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from repo_setup import finder
from repo_setup.model import RepoRef


def item(owner, name, stars=0, pushed="2026-12-01T00:00:00Z", archived=False, fork=False, desc="", lic="MIT"):
    return {"name": name, "full_name": f"{owner}/{name}", "html_url": f"https://github.com/{owner}/{name}",
            "owner": {"login": owner, "type": "User"}, "stargazers_count": stars, "forks_count": 1,
            "license": {"spdx_id": lic} if lic else None, "pushed_at": pushed, "created_at": "2020-01-01T00:00:00Z",
            "archived": archived, "fork": fork, "description": desc, "default_branch": "main", "topics": [], "size": 100}


class FakeGet:
    """Maps a URL substring to (status, headers, json). Records calls."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, url, headers, timeout=15):
        self.calls.append((url, headers))
        for key, (status, hdrs, body) in self.routes:
            if key in url:
                return status, hdrs, json.dumps(body).encode()
        return 404, {}, b"{}"


class Settings:
    github_token = ""


NOW = calendar.timegm(time.strptime("2026-12-19", "%Y-%m-%d"))


class Parsing(unittest.TestCase):
    def test_direct(self):
        self.assertEqual(finder.parse_direct("set up https://github.com/ggerganov/llama.cpp on my pc"), ("ggerganov", "llama.cpp"))
        self.assertEqual(finder.parse_direct("clone github.com/o/r.git"), ("o", "r"))
        self.assertEqual(finder.parse_direct("git@github.com:o/r.git"), ("o", "r"))
        self.assertEqual(finder.parse_direct("install junegunn/fzf"), ("junegunn", "fzf"))
        self.assertIsNone(finder.parse_direct("install a markdown editor and/or viewer please"))
        self.assertIsNone(finder.parse_direct("set up the best open source video editor"))

    def test_clean_query_and_variants(self):
        self.assertEqual(finder.clean_query("go to github and find open webui and set it up on my pc"), ["open", "webui"])
        self.assertEqual(finder.clean_query("please set up yt-dlp on my pc"), ["yt-dlp"])
        v = finder.query_variants("set up open webui")
        self.assertEqual(v[0], "open webui")
        self.assertTrue(any("in:name" in q for q in v))
        self.assertEqual(finder.query_variants("set it up on my pc"), [])


class Ranking(unittest.TestCase):
    def refs(self, *items):
        return [finder.ref_from_api(i) for i in items]

    def test_exact_name_beats_stars(self):
        c = self.refs(item("big", "huge-thing", 90000), item("me", "fzf", 300))
        r = finder.rank(c, "fzf", NOW)
        self.assertEqual(r[0].name, "fzf")

    def test_archived_and_forks_dropped_unless_exact(self):
        c = self.refs(item("a", "tool", 10, archived=True), item("b", "tool-ng", 50), item("c", "tool-fork", 5, fork=True))
        r = finder.rank(c, "tool ng", NOW)
        self.assertEqual([x.name for x in r], ["tool-ng"])
        c = self.refs(item("a", "tool", 10, archived=True), item("b", "other", 50))
        self.assertEqual(finder.rank(c, "tool", NOW)[0].name, "tool")  # named explicitly: kept

    def test_choose_autopick_when_dominant(self):
        c = finder.rank(self.refs(item("a", "ripgrep", 40000), item("b", "ripgrep-ui", 100)), "ripgrep", NOW)
        self.assertEqual(len(finder.choose(c, "ripgrep")), 1)

    def test_choose_asks_when_close(self):
        c = finder.rank(self.refs(item("a", "notes", 900), item("b", "notes", 500), item("c", "notes-app", 400)), "notes", NOW)
        out = finder.choose(c, "notes")
        self.assertGreater(len(out), 1)
        self.assertLessEqual(len(out), 5)

    def test_choose_caps_at_five(self):
        c = finder.rank(self.refs(*[item(f"o{i}", "same", 100 + i) for i in range(8)]), "same", NOW)
        self.assertEqual(len(finder.choose(c, "same")), 5)

    def test_weak_name_never_autopicks(self):
        c = finder.rank(self.refs(item("a", "zzz", 90000), item("b", "yyy", 10)), "video editor", NOW)
        self.assertEqual(len(finder.choose(c, "video editor")), 2)

    def test_lookalike(self):
        real = finder.ref_from_api(item("psf", "requests", 50000, desc="HTTP"))
        fake = finder.ref_from_api(item("evil", "requets", 2, desc="x"))
        self.assertIs(finder.find_lookalike(fake, [real, fake]), real)
        self.assertIsNone(finder.find_lookalike(real, [real, fake]))
        self.assertEqual(finder.edit_distance("kitten", "sitting"), 3)


class Resolve(unittest.TestCase):
    def test_url_fetches_one_repo(self):
        g = FakeGet([("/repos/o/r", (200, {}, item("o", "r", 5)))])
        out = finder.resolve("set up github.com/o/r", Settings(), get=g)
        self.assertEqual((out[0].owner, out[0].name, out[0].stars), ("o", "r", 5))
        self.assertEqual(len(g.calls), 1)

    def test_url_not_found(self):
        self.assertEqual(finder.resolve("github.com/o/missing", Settings(), get=FakeGet([])), [])

    def test_search_autopicks_and_sends_headers(self):
        s = Settings()
        s.github_token = "tok123"
        g = FakeGet([("/search/repositories", (200, {}, {"items": [item("a", "yt-dlp", 90000), item("b", "yt-dlp-gui", 200)]}))])
        out = finder.resolve("install yt-dlp", s, get=g)
        self.assertEqual([r.name for r in out], ["yt-dlp"])
        url, h = g.calls[0]
        self.assertIn("api.github.com/search/repositories", url)
        self.assertEqual(h["Authorization"], "Bearer tok123")
        self.assertEqual(h["User-Agent"], "Nimbus-repo-setup")

    def test_no_token_no_auth_header(self):
        g = FakeGet([("/search/", (200, {}, {"items": []}))])
        self.assertEqual(finder.resolve("find some-thing", Settings(), get=g), [])
        self.assertNotIn("Authorization", g.calls[0][1])

    def test_ambiguous_returns_list(self):
        g = FakeGet([("/search/", (200, {}, {"items": [item("a", "editor", 900), item("b", "editor", 700)]}))])
        self.assertEqual(len(finder.resolve("a video editor", Settings(), get=g)), 2)

    def test_merges_variants_without_duplicates(self):
        g = FakeGet([("/search/", (200, {}, {"items": [item("a", "x-y", 5)]}))])
        out = finder.search("x y", get=g)
        self.assertEqual(len(out), 1)
        self.assertGreater(len(g.calls), 1)

    def test_rate_limit_message_has_reset_time(self):
        reset = int(time.time()) + 600
        g = FakeGet([("/search/", (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}, {"message": "API rate limit exceeded"}))])
        with self.assertRaises(finder.RateLimited) as cm:
            finder.resolve("find stuff", Settings(), get=g)
        self.assertIn(time.strftime("%H:%M", time.localtime(reset)), str(cm.exception))
        self.assertIn("token", str(cm.exception))
        self.assertEqual(len(g.calls), 1)  # no retry loop

    def test_rate_limit_after_partial_results_uses_them(self):
        calls = []

        def get(url, headers, timeout=15):
            calls.append(url)
            if len(calls) == 1:
                return 200, {}, json.dumps({"items": [item("a", "abc", 3)]}).encode()
            return 429, {}, b"{}"
        out = finder.search("abc def", get=get)
        self.assertEqual(len(out), 1)

    def test_safe_wrapper(self):
        g = FakeGet([("/search/", (429, {}, {}))])
        self.assertEqual(finder.resolve_safe("find stuff", Settings(), get=g), [])
        self.assertIn("rate limiting", finder.resolve_safe.last_error)

    def test_only_filler_finds_nothing(self):
        self.assertEqual(finder.resolve("set it up on my pc", Settings(), get=FakeGet([])), [])

    def test_host_allowlist(self):
        with self.assertRaises(finder.FinderError):
            finder.http_get("https://evil.example.com/x", {})


class Card(unittest.TestCase):
    def test_pick_card_fields(self):
        c = [finder.ref_from_api(item("a", "n", 1234, desc="d" * 300, lic=None, pushed="2026-12-10T00:00:00Z"))]
        row = finder.pick_card(c, NOW)["candidates"][0]
        self.assertEqual((row["full_name"], row["stars"], row["license"], row["last_push"]), ("a/n", 1234, "none", "9 days ago"))
        self.assertEqual(len(row["description"]), 160)


class Meta(unittest.TestCase):
    def test_fetch_meta_best_effort(self):
        g = FakeGet([("/users/o", (200, {}, {"type": "Organization", "created_at": "2015-01-01T00:00:00Z"})),
                     ("/releases/latest", (200, {}, {"tag_name": "v1", "assets": [{"name": "app.AppImage"}]})),
                     ("/contents/", (404, {}, {}))])
        ref = RepoRef(owner="o", name="r")
        m = finder.fetch_meta(ref, get=g)
        self.assertEqual(m["release"]["assets"], ["app.AppImage"])
        self.assertEqual(m["contents"], [])
        self.assertEqual(ref.owner_type, "Organization")


def git(*a, cwd=None):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=cwd, check=True, capture_output=True)


class Clone(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.src.mkdir()
        git("init", "-q", cwd=self.src)
        for i in range(3):
            (self.src / f"f{i}.txt").write_text(str(i), encoding="utf-8")
            git("add", ".", cwd=self.src)
            git("commit", "-qm", f"c{i}", cwd=self.src)
        # a hook that would leave a marker if run
        hook = self.src / ".git" / "hooks" / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {self.tmp}/HOOK_RAN\n", encoding="utf-8")
        hook.chmod(0o755)
        self.ref = RepoRef(owner="o", name="src", url=self.src.as_uri())

    def test_shallow_clone_returns_sha(self):
        dest = self.tmp / "out" / "src"
        sha = finder.clone(self.ref, dest, allow_local=True)
        head = subprocess.run(["git", "-C", str(self.src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(sha, head)
        n = subprocess.run(["git", "-C", str(dest), "rev-list", "--count", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(n, "1")
        self.assertTrue((dest / "f2.txt").exists())

    def test_full_depth_and_unshallow(self):
        dest = self.tmp / "full"
        finder.clone(self.ref, dest, depth=0, allow_local=True)
        n = subprocess.run(["git", "-C", str(dest), "rev-list", "--count", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(n, "3")
        d2 = self.tmp / "sh"
        finder.clone(self.ref, d2, allow_local=True)
        self.assertTrue(finder.unshallow(d2))
        n = subprocess.run(["git", "-C", str(d2), "rev-list", "--count", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(n, "3")

    def test_hooks_never_run(self):
        finder.clone(self.ref, self.tmp / "h", allow_local=True)
        self.assertFalse((self.tmp / "HOOK_RAN").exists())

    def test_non_github_url_refused(self):
        for url in ("https://evil.example.com/o/r", "file:///etc", "ssh://git@github.com/o/r", "https://github.com.evil.com/o/r"):
            with self.assertRaises(finder.FinderError):
                finder.clone(RepoRef(owner="o", name="r", url=url), self.tmp / "x")
        self.assertFalse((self.tmp / "x").exists())

    def test_refuses_nonempty_dest(self):
        d = self.tmp / "busy"
        d.mkdir()
        (d / "keep").write_text("x", encoding="utf-8")
        with self.assertRaises(finder.FinderError):
            finder.clone(self.ref, d, allow_local=True)
        self.assertTrue((d / "keep").exists())

    def test_failed_clone_leaves_nothing(self):
        bad = RepoRef(owner="o", name="r", url=(self.tmp / "does-not-exist").as_uri())
        with self.assertRaises(finder.FinderError):
            finder.clone(bad, self.tmp / "gone", allow_local=True)
        self.assertFalse((self.tmp / "gone").exists())


if __name__ == "__main__":
    unittest.main()
