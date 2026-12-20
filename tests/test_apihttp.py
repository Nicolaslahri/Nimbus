import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from tests import tmp_profile  # noqa: E402
tmp_profile.install()   # usage.jsonl / history.db must not land in the real profile

import apihttp  # noqa: E402
from fake_openai import Server  # noqa: E402


def body(**kw):
    return json.dumps({"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}], **kw}).encode()


class Pooling(unittest.TestCase):
    def setUp(self):
        apihttp.close_all()
        self.srv = Server(token_ms=1).start()

    def tearDown(self):
        self.srv.stop()
        apihttp.close_all()

    def test_reuses_one_connection(self):
        for _ in range(5):
            with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
                got = b"".join(r)
            self.assertIn(b"[DONE]", got)
        self.assertEqual(self.srv.connections, 1)
        self.assertEqual(len(self.srv.requests), 5)

    def test_early_break_at_done_still_pools(self):
        for _ in range(3):
            with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
                for raw in r:
                    if raw.strip() == b"data: [DONE]":
                        break
        self.assertEqual(self.srv.connections, 1)

    def test_non_stream_json(self):
        with apihttp.post(self.srv.url + "/chat/completions", body(stream=False)) as r:
            self.assertEqual(json.loads(r.read())["choices"][0]["message"]["content"], "ok")

    def test_stale_connection_is_retried(self):
        with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
            list(r)
        # the server drops every idle connection
        for lst in apihttp._pool.values():
            for c, _t in lst:
                c.sock.close()
        with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
            self.assertIn(b"[DONE]", b"".join(r))

    def test_http_error_has_code_and_body(self):
        self.srv.refuse_images = True
        with self.assertRaises(apihttp.HttpError) as cm:
            apihttp.post(self.srv.url + "/chat/completions",
                         json.dumps({"stream": True, "messages": [{"content": [{"type": "image_url"}]}]}).encode())
        self.assertEqual(cm.exception.code, 400)
        self.assertIn("image", cm.exception.body)
        # the connection is not left half-used in the pool
        with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
            self.assertIn(b"[DONE]", b"".join(r))

    def test_server_closing_connection_not_pooled(self):
        self.srv.keepalive = False
        with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
            list(r)
        self.assertEqual(apihttp.pooled(), 0)

    def test_prewarm(self):
        apihttp.prewarm(self.srv.url + "/chat/completions")
        for _ in range(50):
            if self.srv.connections:
                break
            time.sleep(0.02)
        time.sleep(0.05)
        with apihttp.post(self.srv.url + "/chat/completions", body()) as r:
            list(r)
        self.assertEqual(self.srv.connections, 1)

    def test_stall_timeout(self):
        slow = Server(token_ms=600).start()
        try:
            with self.assertRaises(OSError):
                with apihttp.post(slow.url + "/chat/completions", body(), read_timeout=5, stall_timeout=0.3) as r:
                    list(r)
        finally:
            slow.stop()

    def test_timeouts_by_host(self):
        self.assertTrue(apihttp.is_local("192.168.0.62"))
        self.assertTrue(apihttp.is_local("localhost"))
        self.assertFalse(apihttp.is_local("api.openai.com"))
        self.assertLess(apihttp.default_timeouts("http://192.168.0.62:8090/v1", 40)[0],
                        apihttp.default_timeouts("https://api.openai.com/v1", 40)[0])


class ApiBrainPath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global nimbusd
        import nimbusd  # noqa: F401

    def setUp(self):
        apihttp.close_all()
        nimbusd._NO_VISION.clear()

    def brain(self, srv, **kw):
        prov = {"id": "t", "name": "t", "url": srv.url, "model": "m", "vision": True, **kw}
        return nimbusd.ApiBrain(prov, None, system="SYS")

    IMG = {"type": "image", "source": {"media_type": "image/jpeg", "data": "AAAA"}}

    def test_actions_stream_and_connection_reused(self):
        srv = Server(token_ms=1).start()
        try:
            b = self.brain(srv)
            for _ in range(3):
                got = []
                r = b.ask([{"type": "text", "text": "do it"}], got.append)
                self.assertEqual([a["do"] for a in got], ["click", "type", "press"])
                self.assertTrue(r["done"])
            self.assertEqual(srv.connections, 1)
            self.assertTrue(srv.requests[0]["cache_prompt"])  # local server
        finally:
            srv.stop()

    def test_first_action_before_reply_ends(self):
        srv = Server(token_ms=20).start()
        try:
            b = self.brain(srv)
            t0, first = time.time(), []
            b.ask([{"type": "text", "text": "x"}], lambda a: first.append(time.time()) if not first else None)
            total = time.time() - t0
            self.assertLess(first[0] - t0, total * 0.7)
        finally:
            srv.stop()

    def test_prompt_order_text_before_image(self):
        srv = Server(token_ms=1).start()
        try:
            b = self.brain(srv)
            b.ask([self.IMG, {"type": "text", "text": "note"}])
            msgs = srv.requests[0]["messages"]
            self.assertEqual(msgs[0]["role"], "system")
            self.assertEqual([c["type"] for c in msgs[1]["content"]], ["text", "image_url"])
        finally:
            srv.stop()

    def test_vision_refused_is_remembered_across_brains(self):
        srv = Server(token_ms=1, refuse_images=True).start()
        try:
            b = self.brain(srv)
            b.ask([self.IMG, {"type": "text", "text": "note"}])
            n = len(srv.requests)
            self.assertFalse(b.prov["vision"])
            b2 = self.brain(srv)  # a later task: no image is even sent
            b2.ask([self.IMG, {"type": "text", "text": "note"}])
            self.assertNotIn("image_url", json.dumps(srv.requests[n:]))
            self.assertEqual(len(srv.requests) - n, 1)
        finally:
            srv.stop()

    def test_no_vision_never_sends_image(self):
        srv = Server(token_ms=1).start()
        try:
            self.brain(srv, vision=False).ask([self.IMG, {"type": "text", "text": "note"}])
            self.assertNotIn("image_url", json.dumps(srv.requests))
        finally:
            srv.stop()

    def test_cache_prompt_dropped_if_server_rejects(self):
        srv = Server(token_ms=1, refuse_fields=("cache_prompt",)).start()
        try:
            b = self.brain(srv)
            r = b.ask([{"type": "text", "text": "x"}])
            self.assertTrue(r["done"])
            self.assertNotIn("cache_prompt", srv.requests[-1])
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main()
