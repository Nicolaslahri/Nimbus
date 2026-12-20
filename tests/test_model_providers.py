import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error
from unittest import mock

from tests import tmp_profile
tmp_profile.install()   # usage.jsonl must not land in the real profile
import model_providers as mp
from tests.winpaths import assert_mode  # noqa: E402


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def js(obj):
    return Resp(json.dumps(obj).encode())


def sse(*events):
    return Resp(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events))


def fake_net(routes, seen=None):
    """routes: {url substring: response or exception}; the first matching one answers."""
    def opener(req, timeout=0):
        url = req.full_url
        if seen is not None:
            seen.append(req)
        for part, r in routes.items():
            if part in url:
                if isinstance(r, Exception):
                    raise r
                return r() if callable(r) else r
        raise urllib.error.URLError("no route " + url)
    return opener


def http_err(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b""))


class Urls(unittest.TestCase):
    def test_bases(self):
        self.assertEqual(mp.candidate_bases("openai", "box:8000"), ["https://box:8000/v1", "https://box:8000"])
        self.assertEqual(mp.candidate_bases("openai", "127.0.0.1:1234"), ["http://127.0.0.1:1234/v1", "http://127.0.0.1:1234"])
        self.assertEqual(mp.candidate_bases("openai", "https://h/api/paas/v4/"), ["https://h/api/paas/v4"])
        self.assertEqual(mp.candidate_bases("gemini", "https://generativelanguage.googleapis.com"),
                         ["https://generativelanguage.googleapis.com/v1beta"])

    def test_bad_urls(self):
        for bad in ("", "ftp://x", "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                mp.candidate_bases("openai", bad)


class Requests(unittest.TestCase):
    MSGS = [{"role": "system", "content": "be brief"},
            {"role": "user", "content": [{"type": "text", "text": "hi"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": [{"type": "text", "text": "a"}]},
            {"role": "user", "content": [{"type": "text", "text": "b"}]}]

    def test_anthropic(self):
        r = mp.build_request(mp.spec("anthropic", "https://gw.example/v1", "sk-test", "m"), self.MSGS, stream=True)
        b = json.loads(r.data)
        self.assertEqual(r.full_url, "https://gw.example/v1/messages")
        self.assertEqual(b["system"], "be brief")
        self.assertEqual([m["role"] for m in b["messages"]], ["user", "assistant", "user"])
        self.assertEqual(b["messages"][0]["content"][1]["source"], {"type": "base64", "media_type": "image/png", "data": "QUJD"})
        self.assertEqual(len(b["messages"][2]["content"]), 2)  # merged neighbours
        h = {k.lower(): v for k, v in r.header_items()}
        self.assertEqual(h["x-api-key"], "sk-test")
        self.assertIn("authorization", h)  # not api.anthropic.com: compatible gateways may want Bearer
        self.assertNotIn("sk-test", r.full_url)

    def test_anthropic_official_only_x_api_key(self):
        r = mp.build_request(mp.spec("anthropic", "https://api.anthropic.com/v1", "k", "m"), self.MSGS, stream=False)
        self.assertNotIn("Authorization", dict(r.header_items()))

    def test_gemini(self):
        r = mp.build_request(mp.spec("gemini", mp.GEMINI_BASE, "gk", "gemini-2.5-flash"), self.MSGS, stream=True)
        b = json.loads(r.data)
        self.assertTrue(r.full_url.endswith("/models/gemini-2.5-flash:streamGenerateContent?alt=sse"))
        self.assertNotIn("gk", r.full_url)  # the key goes in a header
        self.assertEqual(dict((k.lower(), v) for k, v in r.header_items())["x-goog-api-key"], "gk")
        self.assertEqual([c["role"] for c in b["contents"]], ["user", "model", "user"])
        self.assertIn("inlineData", b["contents"][0]["parts"][1])
        self.assertEqual(b["systemInstruction"]["parts"][0]["text"], "be brief")

    def test_openai(self):
        r = mp.build_request(mp.spec("openai", "http://h/v1", "k", "m"), self.MSGS, stream=False, extra={"x": 1})
        self.assertEqual(r.full_url, "http://h/v1/chat/completions")
        self.assertEqual(json.loads(r.data)["x"], 1)


class Streaming(unittest.TestCase):
    def read(self, kind, events):
        with mock.patch.object(mp, "_urlopen", fake_net({"": sse(*events)})):
            with mp.open_stream(mock.Mock(full_url="http://x/y"), kind, 5) as r:
                lines = [l.decode() for l in r]
        text = ""
        for l in lines:
            if l.startswith("data: {"):
                text += json.loads(l[6:])["choices"][0]["delta"]["content"]
        return text, lines

    def test_anthropic_stream(self):
        text, lines = self.read("anthropic", [
            {"type": "message_start"}, {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": '{"a"'}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": ": 1}"}}, {"type": "message_stop"}])
        self.assertEqual(text, '{"a": 1}')
        self.assertEqual(lines[-1].strip(), "data: [DONE]")

    def test_gemini_stream_drops_thoughts(self):
        text, _ = self.read("gemini", [{"candidates": [{"content": {"parts": [{"text": "plan", "thought": True}, {"text": "ans"}]}}]},
                                       {"candidates": [{"content": {"parts": [{"text": "wer"}]}}]}])
        self.assertEqual(text, "answer")

    def test_stream_error_event_raises_oserror(self):
        with self.assertRaises(OSError):
            self.read("anthropic", [{"type": "error", "error": {"message": "overloaded"}}])

    def test_openai_untouched(self):
        resp = Resp(b"data: x\n")
        with mock.patch.object(mp, "_urlopen", return_value=resp):
            self.assertIs(mp.open_stream(mock.Mock(), "openai", 5), resp)

    def test_apibrain_uses_native_path(self):
        import nimbusd
        prov = {"id": "key:c#m", "name": "m · C", "url": "https://gw/v1", "model": "m", "kind": "anthropic", "key": "kk"}
        brain = nimbusd.ApiBrain(prov, mock.Mock(iw=10, ih=10, layout_desc=lambda: ""), system="sys")
        events = [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": '{"say": "done"}'}},
                  {"type": "message_stop"}]
        seen = []
        with mock.patch.object(mp, "_urlopen", fake_net({"/messages": sse(*events)}, seen)):
            r = brain.ask([{"type": "text", "text": "go"}])
        self.assertEqual(r, {"say": "done"})
        self.assertTrue(seen[0].full_url.endswith("/v1/messages"))
        self.assertNotIn("reasoning_effort", seen[0].data.decode())


class Listing(unittest.TestCase):
    def test_gemini_filters_and_strips_prefix(self):
        d = {"models": [{"name": "models/gemini-x", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/embed-1", "supportedGenerationMethods": ["embedContent"]}]}
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": js(d)})):
            self.assertEqual([m["id"] for m in mp.list_models(mp.spec("gemini", mp.GEMINI_BASE, "k"))], ["gemini-x"])

    def test_pick_chat_drops_embeddings_and_sorts(self):
        got = mp.pick_chat([{"id": "text-embedding-3", "created": 9}, {"id": "a", "created": 1}, {"id": "b", "created": 5}])
        self.assertEqual(got, ["b", "a"])

    def test_explain_never_has_key(self):
        self.assertIn("refused", mp.explain(http_err(401)))
        self.assertIn("404", mp.explain(http_err(404), "X"))


class Store(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.d, True)

    def listing(self, ids):
        return js({"data": [{"id": i, "created": n} for n, i in enumerate(ids)]})

    def test_add_openai_compatible_saves_private_key(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/v1/models": self.listing(["m1", "m2", "text-embedding"])})):
            r = mp.add_provider(self.d, "My gateway", "openai", "http://box:8000", "sk-secret-123")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["models"], 2)
        rec = mp.load_custom(self.d)[0]
        self.assertEqual(rec["url"], "http://box:8000/v1")
        self.assertNotIn("sk-secret-123", open(os.path.join(self.d, mp.STORE)).read())  # no secret in the record file
        kp = mp.key_path(self.d, r["provider"])
        self.assertEqual(open(kp).read().strip(), "sk-secret-123")
        if os.name != "nt":
            assert_mode(self, kp, 0o600)
            assert_mode(self, os.path.join(self.d, mp.STORE), 0o600)

    def test_windows_has_no_chmod_but_still_saves(self):
        with mock.patch.object(mp.os, "name", "nt"), mock.patch.object(mp.os, "chmod", side_effect=AssertionError("no chmod")), \
                mock.patch.object(mp, "_urlopen", fake_net({"/models": self.listing(["m1"])})):
            self.assertTrue(mp.add_provider(self.d, "Win", "openai", "http://h/v1", "abcdefgh")["ok"])

    def test_key_over_plain_http_on_the_internet_is_refused(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": lambda: self.listing(["m1"])})):
            r = mp.add_provider(self.d, "Open", "openai", "http://api.example.com/v1", "abcdefgh")
            self.assertFalse(r["ok"])
            self.assertEqual(mp.load_custom(self.d), [])
            self.assertTrue(mp.add_provider(self.d, "Lan", "openai", "http://192.168.0.62:8090/v1", "abcdefgh")["ok"])
            self.assertTrue(mp.add_provider(self.d, "Tls", "openai", "https://api.example.com/v1", "abcdefgh")["ok"])

    def test_redirect_to_another_site_drops_the_key(self):
        h = mp._SafeRedirect()
        req = mp.urllib.request.Request("https://a.example/v1/models", headers={"Authorization": "Bearer k", "x-api-key": "k"})
        new = h.redirect_request(req, None, 302, "Found", {}, "https://b.example/steal")
        self.assertEqual([k.lower() for k in new.headers if k.lower() in ("authorization", "x-api-key")], [])
        same = h.redirect_request(req, None, 302, "Found", {}, "https://a.example/v1/other")
        self.assertIn("authorization", [k.lower() for k in same.headers])
        down = h.redirect_request(req, None, 302, "Found", {}, "http://a.example/v1/other")
        self.assertNotIn("authorization", [k.lower() for k in down.headers])

    def test_refused_key_is_not_saved(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": http_err(401)})):
            r = mp.add_provider(self.d, "Bad", "openai", "http://h/v1", "wrongkey1")
        self.assertFalse(r["ok"])
        self.assertEqual(mp.load_custom(self.d), [])
        self.assertNotIn("wrongkey1", r["error"])

    def test_no_model_list_needs_manual_models(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": http_err(404)})):
            r = mp.add_provider(self.d, "NoList", "openai", "http://h/v1", "")
            self.assertFalse(r["ok"])
            r = mp.add_provider(self.d, "NoList", "openai", "http://h/v1", "", "alpha, beta")
        self.assertTrue(r["ok"])
        self.assertEqual(mp.load_custom(self.d)[0]["models"], ["alpha", "beta"])

    def test_entries_rows_and_removal(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": self.listing(["m1", "m2"])})):
            pid = mp.add_provider(self.d, "Gw", "anthropic", "https://gw.example/v1", "tok-abcdefghijk")["provider"]
        ents = mp.custom_entries(self.d)
        self.assertEqual({e["model"] for e in ents}, {"m1", "m2"})
        self.assertTrue(all(e["kind"] == "anthropic" and e["id"].startswith(f"key:{pid}#") for e in ents))
        row = mp.key_rows(self.d)[0]
        self.assertTrue(row["custom"])
        self.assertNotIn("tok-abcdefghijk", json.dumps(row))
        self.assertTrue(mp.remove_provider(self.d, pid)["ok"])
        self.assertEqual(mp.custom_entries(self.d), [])
        self.assertFalse(os.path.exists(mp.key_path(self.d, pid)))

    def test_same_name_updates_not_duplicates(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": self.listing(["m1"])})):
            mp.add_provider(self.d, "Same", "openai", "http://h/v1", "")
            mp.add_provider(self.d, "same", "openai", "http://h/v1", "")
        self.assertEqual(len(mp.load_custom(self.d)), 1)

    def test_corrupt_store_is_ignored(self):
        open(os.path.join(self.d, mp.STORE), "w").write("{nope")
        self.assertEqual(mp.load_custom(self.d), [])


class TestButton(unittest.TestCase):
    def test_ok_openai(self):
        routes = {"/models": js({"data": [{"id": "m1"}]}), "/chat/completions": js({"choices": [{"message": {"content": "ok"}}]})}
        with mock.patch.object(mp, "_urlopen", fake_net(routes)):
            r = mp.test_provider(mp.spec("openai", "http://h/v1", "k", name="H"))
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["model"], r["reply"], r["models"]), ("m1", "ok", 1))

    def test_ok_anthropic_and_gemini(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": js({"data": [{"id": "c1"}]}),
                                                         "/messages": js({"content": [{"type": "text", "text": "ok"}]})})):
            self.assertTrue(mp.test_provider(mp.spec("anthropic", "https://gw/v1", "k"))["ok"])
        g = {"models": [{"name": "models/g1", "supportedGenerationMethods": ["generateContent"]}]}
        with mock.patch.object(mp, "_urlopen", fake_net({":generateContent": js({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}),
                                                         "/models": js(g)})):
            r = mp.test_provider(mp.spec("gemini", mp.GEMINI_BASE, "k"))
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["model"], "g1")

    def test_bad_key_stops_before_chat(self):
        with mock.patch.object(mp, "_urlopen", fake_net({"/models": http_err(401)})):
            r = mp.test_provider(mp.spec("openai", "http://h/v1", "k", name="H"))
        self.assertFalse(r["ok"])
        self.assertIn("refused", r["error"])

    def test_unreachable_never_raises(self):
        with mock.patch.object(mp, "_urlopen", fake_net({})):
            r = mp.test_provider(mp.spec("openai", "http://h/v1", "k", "m"))
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"])

    def test_list_missing_but_chat_works(self):
        routes = {"/models": http_err(404), "/chat/completions": js({"choices": [{"message": {"content": "ok"}}]})}
        with mock.patch.object(mp, "_urlopen", fake_net(routes)):
            self.assertTrue(mp.test_provider(mp.spec("openai", "http://h/v1", "", "m"))["ok"])


class Local(unittest.TestCase):
    def test_ollama_host_variants(self):
        f = lambda v: mp.local_servers({"OLLAMA_HOST": v})[0][1]
        self.assertEqual(f("0.0.0.0:11435"), "http://127.0.0.1:11435/v1")
        self.assertEqual(f(":11434"), "http://127.0.0.1:11434/v1")
        self.assertEqual(f("http://box"), "http://box:11434/v1")
        self.assertEqual(mp.local_servers({})[0][1], "http://127.0.0.1:11434/v1")

    def test_detect_only_running(self):
        routes = {":11434/": js({"data": [{"id": "qwen3:8b"}]}), ":1234/": js({"data": [{"id": "gemma"}, {"id": "x"}]})}
        with mock.patch.object(mp, "_urlopen", fake_net(routes)):
            got = mp.detect_local({})
        self.assertEqual([(g["name"], len(g["models"])) for g in got], [("Ollama", 1), ("LM Studio", 2)])

    def test_nothing_running(self):
        with mock.patch.object(mp, "_urlopen", fake_net({})):
            self.assertEqual(mp.detect_local({}), [])


class DaemonHooks(unittest.TestCase):
    def test_presets_still_work_and_custom_listed(self):
        import nimbusd
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        with mock.patch.object(nimbusd, "CONFIG_DIR", d), mock.patch.object(nimbusd, "CONFIG", os.path.join(d, "config.json")), \
                mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-preset-key-0000"}), \
                mock.patch.object(nimbusd, "found_providers", return_value=[]), \
                mock.patch.object(nimbusd.threading, "Thread"):
            with mock.patch.object(mp, "_urlopen", fake_net({"/models": js({"data": [{"id": "gpt-5"}]})})):
                mp.add_provider(d, "Mine", "gemini", "https://generativelanguage.googleapis.com", "gkey-12345")
            ids = [p["id"] for p in nimbusd.providers({})]
            self.assertTrue(any(i.startswith("key:custom-mine#") for i in ids), ids)
            rows = {r["id"]: r for r in nimbusd.api_keys({})}
            self.assertTrue(rows["openai"]["has"] and rows["custom-mine"]["custom"])
            self.assertNotIn("gkey-12345", json.dumps(list(rows.values())))
            r = nimbusd.provider_command("provider_test", {"provider": "groq"}, {})
            self.assertFalse(r["ok"])  # a preset with no key says so
            routes = {"/models": js({"data": [{"id": "gpt-5"}]}), "/chat/completions": js({"choices": [{"message": {"content": "ok"}}]})}
            with mock.patch.object(mp, "_urlopen", fake_net(routes)):
                self.assertTrue(nimbusd.provider_command("provider_test", {"provider": "openai"}, {})["ok"])


if __name__ == "__main__":
    unittest.main()
