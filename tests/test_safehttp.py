"""A redirect must not carry a token to another site: the rule in safehttp, and that every integration that sends one loads it."""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import safehttp  # noqa: E402

SECRET_HEADERS = {"Authorization": "Bearer tok-123456", "X-Plex-Token": "plex-abcdef", "X-Emby-Token": "emby-abcdef",
                  "X-Api-Key": "key-abcdef", "Cookie": "s=abcdef", "User-Agent": "Nimbus desktop assistant"}


class Recorder(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):
        type(self).seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        if self.path.startswith("/bounce"):
            self.send_response(302)
            self.send_header("Location", self.server.target + "/landed")
            self.send_header("Content-Length", "0")
        else:
            self.send_response(200)
            self.send_header("Content-Length", "2")
        self.end_headers()
        if not self.path.startswith("/bounce"):
            self.wfile.write(b"ok")

    do_POST = do_GET

    def log_message(self, *a):
        pass


def start(target=""):
    class H(Recorder):
        seen = []
    srv = HTTPServer(("127.0.0.1", 0), H)
    srv.target = target
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, H


class Redirects(unittest.TestCase):
    def setUp(self):
        self.dest, self.dest_h = start()
        self.src, self.src_h = start()
        for s in (self.dest, self.src):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)

    def get(self, url):
        req = urllib.request.Request(url, headers=SECRET_HEADERS)
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.read()

    def test_other_host_gets_the_request_but_not_the_tokens(self):
        # 127.0.0.1 and localhost are different sites to a browser and to this rule
        self.src.target = f"http://localhost:{self.dest.server_port}"
        self.assertEqual(self.get(f"http://127.0.0.1:{self.src.server_port}/bounce"), b"ok")
        path, headers = self.dest_h.seen[-1]
        self.assertEqual(path, "/landed")
        for k in ("authorization", "x-plex-token", "x-emby-token", "x-api-key", "cookie"):
            self.assertNotIn(k, headers)
        self.assertEqual(headers["user-agent"], "Nimbus desktop assistant")

    def test_same_site_redirect_keeps_the_token(self):
        self.src.target = f"http://127.0.0.1:{self.src.server_port}"
        self.get(f"http://127.0.0.1:{self.src.server_port}/bounce")
        path, headers = self.src_h.seen[-1]
        self.assertEqual(path, "/landed")
        self.assertEqual(headers["authorization"], "Bearer tok-123456")

    def test_same_port_other_host_name_is_another_site(self):
        self.assertFalse(safehttp.same_site("http://a.example/x", "http://b.example/x"))
        self.assertFalse(safehttp.same_site("http://a.example:8123/x", "http://a.example:9000/x"))
        self.assertTrue(safehttp.same_site("http://a.example:8123/x", "http://a.example:8123/y"))

    def test_https_to_http_is_refused_and_http_to_https_upgrade_keeps_headers(self):
        h = safehttp.SafeRedirect()
        req = urllib.request.Request("https://ha.example/api", headers=SECRET_HEADERS)
        self.assertIsNone(h.redirect_request(req, None, 302, "Found", {}, "http://ha.example/api"))
        self.assertIsNone(h.redirect_request(req, None, 302, "Found", {}, "http://evil.example/"))
        up = urllib.request.Request("http://ha.example/api", headers=SECRET_HEADERS)
        new = h.redirect_request(up, None, 301, "Moved", {}, "https://ha.example/api")
        self.assertEqual(new.get_header("Authorization"), "Bearer tok-123456")
        other = h.redirect_request(up, None, 301, "Moved", {}, "https://evil.example/api")
        self.assertIsNone(other.get_header("Authorization"))
        self.assertIsNone(other.get_header("X-plex-token"))

    def test_same_host_other_path_keeps_the_token(self):
        h = safehttp.SafeRedirect()
        req = urllib.request.Request("https://ha.example/a", headers=SECRET_HEADERS)
        new = h.redirect_request(req, None, 302, "Found", {}, "https://ha.example/login")
        self.assertEqual(new.get_header("Authorization"), "Bearer tok-123456")

    def test_installed_for_the_default_opener(self):
        self.assertTrue(any(isinstance(x, safehttp.SafeRedirect) for x in urllib.request._opener.handlers))
        safehttp.install()  # twice is fine
        self.assertEqual(sum(isinstance(x, safehttp.SafeRedirect) for x in urllib.request._opener.handlers), 1)


class EveryTokenModuleLoadsIt(unittest.TestCase):
    MODULES = ("mediahttp", "homeassistant", "mailcal", "messaging", "tasks_notes", "cloudfiles", "phonesend", "devtools")

    def test_modules_import_safehttp(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in self.MODULES:
            with open(os.path.join(root, name + ".py"), encoding="utf-8") as f:
                self.assertIn("import safehttp", f.read(), name)

    def test_media_request_does_not_leak_to_the_redirect_target(self):
        import mediahttp
        dest, dest_h = start()
        src, _ = start(f"http://localhost:{dest.server_port}")
        for s in (dest, src):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        out = mediahttp.request("GET", f"http://127.0.0.1:{src.server_port}/bounce",
                                headers={"X-Emby-Token": "emby-abcdef", "Authorization": "Bearer t0k3n-xyz"})
        self.assertIsNone(out)  # body "ok" is not JSON
        self.assertNotIn("x-emby-token", dest_h.seen[-1][1])
        self.assertNotIn("authorization", dest_h.seen[-1][1])

    def test_devtools_and_mailcal_helpers_do_not_leak_either(self):
        import devtools
        import mailcal
        dest, dest_h = start()
        src, _ = start(f"http://localhost:{dest.server_port}")
        for s in (dest, src):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        url = f"http://127.0.0.1:{src.server_port}/bounce"
        try:
            devtools._http_json(url, "ghp_tokentokentoken")
        except Exception:  # noqa: BLE001  (the body is not JSON; only the request matters)
            pass
        self.assertNotIn("authorization", dest_h.seen[-1][1])
        mailcal.http("GET", url, {"Authorization": "Basic dXNlcjpwYXNz"})
        self.assertNotIn("authorization", dest_h.seen[-1][1])


if __name__ == "__main__":
    unittest.main()
