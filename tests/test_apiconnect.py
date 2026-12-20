import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from tests import tmp_profile

import apiconnect
from tests.winpaths import assert_mode  # noqa: E402

SPEC = {
    "openapi": "3.0.0", "info": {"title": "Pet Store"},
    "servers": [{"url": "http://BASE"}],
    "components": {
        "securitySchemes": {"k": {"type": "apiKey", "in": "header", "name": "X-Api-Key"}},
        "parameters": {"Lim": {"name": "limit", "in": "query", "schema": {"type": "integer"}}},
        "schemas": {"NewPet": {"type": "object", "required": ["name"],
                               "properties": {"name": {"type": "string"}, "tag": {"type": "string"}}}}},
    "paths": {
        "/health": {"get": {"operationId": "health", "summary": "Health"}},
        "/pets": {
            "get": {"operationId": "listPets", "summary": "List pets", "parameters": [{"$ref": "#/components/parameters/Lim"}]},
            "post": {"operationId": "addPet", "summary": "Add a pet", "requestBody": {"required": True, "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/NewPet"}}}}}},
        "/pets/{petId}": {
            "parameters": [{"name": "petId", "in": "path", "required": True, "schema": {"type": "string"}}],
            "get": {"operationId": "getPet", "summary": "One pet"},
            "delete": {"operationId": "deletePet", "summary": "Remove a pet"}},
    },
}


class Handler(BaseHTTPRequestHandler):
    log: list = []

    def _do(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        Handler.log.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
        if self.path.startswith("/oauth/token"):
            out = {"access_token": "tok-from-oauth", "expires_in": 3600}
        elif self.path.startswith("/redir"):
            self.send_response(302)
            self.send_header("Location", "http://other.invalid/steal")
            self.end_headers()
            return
        elif self.path.startswith("/pets") and self.command == "GET" and "/pets/" not in self.path:
            out = [{"id": i, "name": f"pet{i}", "echo": self.headers.get("X-Api-Key", "")} for i in range(10)]
        elif self.path.startswith("/bad"):
            self.send_response(401)
            self.end_headers()
            return
        else:
            out = {"ok": True, "got": self.headers.get("Authorization", ""), "key": self.headers.get("X-Api-Key", "")}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = _do

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp_profile.isolate(self, self.tmp.name)  # APPDATA/LOCALAPPDATA/USERPROFILE/XDG_* too, never the real profile
        Handler.log.clear()
        apiconnect._tokens.clear()
        self.spec = json.loads(json.dumps(SPEC).replace("http://BASE", self.base))


class SpecParsing(Base):
    def test_openapi3_ops_params_body_and_auth(self):
        p = apiconnect.parse_openapi(self.spec)
        ids = {o["id"]: o for o in p["ops"]}
        self.assertEqual(set(ids), {"health", "listpets", "addpet", "getpet", "deletepet"})
        self.assertEqual(p["auth"], {"type": "api_key", "in": "header", "name": "X-Api-Key"})
        self.assertEqual(p["base_url"], self.base)
        self.assertEqual(ids["listpets"]["params"][0]["name"], "limit")  # $ref parameter resolved
        self.assertTrue(any(x["name"] == "petId" and x["required"] for x in ids["getpet"]["params"]))  # path-level param
        self.assertEqual([b["name"] for b in ids["addpet"]["body"]["props"]], ["name", "tag"])

    def test_swagger2(self):
        sw = {"swagger": "2.0", "info": {"title": "Old"}, "host": "api.example.com", "basePath": "/v1", "schemes": ["https"],
              "securityDefinitions": {"b": {"type": "basic"}},
              "paths": {"/x": {"post": {"parameters": [{"in": "body", "name": "b", "required": True,
                                                       "schema": {"properties": {"a": {"type": "string"}}}}]}}}}
        p = apiconnect.parse_openapi(sw)
        self.assertEqual(p["base_url"], "https://api.example.com/v1")
        self.assertEqual(p["auth"]["type"], "basic")
        self.assertEqual(p["ops"][0]["body"]["props"][0]["name"], "a")

    def test_oauth_client_credentials_detected(self):
        s = {"openapi": "3.0.0", "info": {}, "paths": {"/a": {"get": {}}}, "components": {"securitySchemes": {"o": {
            "type": "oauth2", "flows": {"clientCredentials": {"tokenUrl": "https://x/token", "scopes": {"read": ""}}}}}}}
        self.assertEqual(apiconnect.parse_openapi(s, "https://x/spec.json")["auth"]["type"], "oauth_cc")

    def test_not_a_spec(self):
        with self.assertRaises(apiconnect.ApiError):
            apiconnect.parse_openapi({"hello": 1})
        with self.assertRaises(apiconnect.ApiError):
            apiconnect.load_spec_text("")

    def test_yaml_without_pyyaml_says_so(self):
        with mock.patch.dict(sys.modules, {"yaml": None}):
            with self.assertRaises(apiconnect.ApiError) as c:
                apiconnect.load_spec_text("openapi: 3.0.0\n")
            self.assertIn("PyYAML", str(c.exception))

    def test_recursive_ref_does_not_hang(self):
        s = {"openapi": "3.0.0", "paths": {"/a": {"post": {"requestBody": {"content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/A"}}}}}}},
            "components": {"schemas": {"A": {"$ref": "#/components/schemas/A"}}}}
        self.assertEqual(len(apiconnect.parse_openapi(s, "https://h/x")["ops"]), 1)


class CurlParsing(unittest.TestCase):
    def test_bearer_post_json(self):
        c = ("curl -X POST https://api.stripe-like.com/v1/charges \\\n  -H 'Authorization: Bearer sk_test_123456789' "
             "-H \"Content-Type: application/json\" -d '{\"amount\": 5}'")
        p = apiconnect.parse_curl(c)
        self.assertEqual(p["auth"], {"type": "bearer"})
        self.assertEqual(p["secret"], {"token": "sk_test_123456789"})
        op = p["ops"][0]
        self.assertEqual((op["method"], op["path"]), ("POST", "/v1/charges"))
        self.assertEqual(op["defaults"]["body"], {"amount": 5})
        self.assertEqual(p["base_url"], "https://api.stripe-like.com")
        self.assertNotIn("Content-Type", p["headers"])

    def test_basic_user_flag_and_default_get(self):
        p = apiconnect.parse_curl("curl -u bob:pw https://x.io/a?limit=3")
        self.assertEqual(p["auth"], {"type": "basic"})
        self.assertEqual(p["secret"], {"username": "bob", "password": "pw"})
        self.assertEqual(p["ops"][0]["method"], "GET")
        self.assertEqual(p["ops"][0]["defaults"]["query"], {"limit": "3"})

    def test_api_key_header_and_query(self):
        p = apiconnect.parse_curl("curl -H 'X-API-Key: abc123' https://h.com/z")
        self.assertEqual(p["auth"], {"type": "api_key", "in": "header", "name": "X-API-Key"})
        q = apiconnect.parse_curl("curl 'https://h.com/z?api_key=zzz&q=1'")
        self.assertEqual(q["auth"], {"type": "api_key", "in": "query", "name": "api_key"})
        self.assertEqual(q["ops"][0]["defaults"]["query"], {"q": "1"})  # the key is not kept as a default

    def test_basic_header_decoded(self):
        tok = base64.b64encode(b"u:p").decode()
        p = apiconnect.parse_curl(f"curl https://h.com -H 'Authorization: Basic {tok}'")
        self.assertEqual(p["secret"], {"username": "u", "password": "p"})

    def test_windows_caret_and_curl_exe(self):
        p = apiconnect.parse_curl('curl.exe https://h.com/a ^\n -H "Authorization: Bearer abcdefgh"')
        self.assertEqual(p["auth"]["type"], "bearer")

    def test_rejects_non_http_and_garbage(self):
        with self.assertRaises(apiconnect.ApiError):
            apiconnect.parse_curl("curl ftp://h/x")
        with self.assertRaises(apiconnect.ApiError):
            apiconnect.parse_curl("wget https://h/x")
        with self.assertRaises(apiconnect.ApiError):
            apiconnect.parse_curl("curl 'https://h/x")


class Storage(Base):
    def test_secret_in_private_file_not_in_index(self):
        r = apiconnect.add_api(json.dumps(self.spec), "pets", secret={"key": "SUPERSECRETVALUE"})
        self.assertTrue(r["ok"], r)
        self.assertNotIn("SUPERSECRETVALUE", open(apiconnect._index_path()).read())
        self.assertIn("SUPERSECRETVALUE", open(apiconnect._secrets_path()).read())
        if os.name == "posix":
            assert_mode(self, apiconnect._secrets_path(), 0o600)
            assert_mode(self, apiconnect._index_path(), 0o600)
        listed = apiconnect.list_apis()
        self.assertEqual(listed[0]["has_secret"], True)
        self.assertNotIn("SUPERSECRETVALUE", json.dumps(listed))
        self.assertNotIn("SUPERSECRETVALUE", apiconnect.prompt_section())
        self.assertEqual(os.listdir(apiconnect.apis_dir()).count(".tmp-"), 0)

    def test_remove_deletes_secret(self):
        apiconnect.add_api(json.dumps(self.spec), "pets", secret={"key": "SUPERSECRETVALUE"})
        self.assertTrue(apiconnect.remove_api("pets")["ok"])
        self.assertEqual(apiconnect.list_apis(), [])
        self.assertNotIn("SUPERSECRETVALUE", open(apiconnect._secrets_path()).read())
        self.assertFalse(apiconnect.remove_api("pets")["ok"])

    def test_add_from_file_and_bad_sources(self):
        f = os.path.join(self.tmp.name, "spec.json")
        json.dump(self.spec, open(f, "w"))
        self.assertTrue(apiconnect.add_api(f, "fromfile")["ok"])
        self.assertFalse(apiconnect.add_api("")["ok"])
        self.assertFalse(apiconnect.add_api("/no/such/file")["ok"])
        self.assertFalse(apiconnect.add_api("curl https://h.com", auth={"type": "wat"})["ok"])

    def test_spec_without_server_needs_base_url(self):
        s = {"openapi": "3.0.0", "paths": {"/a": {"get": {}}}}
        self.assertFalse(apiconnect.add_api(json.dumps(s), "x")["ok"])
        self.assertTrue(apiconnect.add_api(json.dumps(s), "x", base_url="https://h.com/")["ok"])
        self.assertEqual(apiconnect.get_api("x")["base_url"], "https://h.com")

    def test_http_with_credentials_warns(self):
        r = apiconnect.add_api("curl -H 'Authorization: Bearer abcdefgh' http://example.com/a")
        self.assertIn("http", r["warning"])
        r = apiconnect.add_api("curl -H 'Authorization: Bearer abcdefgh' http://localhost:9/a", "loc")
        self.assertNotIn("warning", r)

    def test_windows_adapter(self):
        """On Windows the folder is under %APPDATA% and the file is locked down with icacls (mocked)."""
        env = {"APPDATA": os.path.join(self.tmp.name, "Roaming"), "USERNAME": "Nick"}
        with mock.patch.object(apiconnect, "is_windows", lambda: True), mock.patch.dict(os.environ, env), \
                mock.patch("apiconnect.subprocess.run") as run:
            self.assertTrue(apiconnect.config_dir().endswith(os.path.join("Roaming", "nimbus")))
            self.assertTrue(apiconnect.add_api(json.dumps(self.spec), "w", secret={"key": "SECRETWIN"})["ok"])
            cmds = [c.args[0] for c in run.call_args_list]
            self.assertTrue(any(c[0] == "icacls" and "Nick:F" in c for c in cmds), cmds)
            self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "Roaming", "nimbus", "apis", "secrets.json")))

    def test_protect_failure_is_not_fatal(self):
        with mock.patch.object(apiconnect, "is_windows", lambda: True), \
                mock.patch("apiconnect.subprocess.run", side_effect=OSError("no icacls")):
            apiconnect._protect(os.path.join(self.tmp.name, "nothing"))


class Calling(Base):
    def add(self, **kw):
        r = apiconnect.add_api(json.dumps(self.spec), "pets", **kw)
        self.assertTrue(r["ok"], r)

    def test_get_with_key_and_summary(self):
        self.add(secret={"key": "KEYVALUE12345"})
        out = apiconnect.call("pets", "listPets", {"limit": 5})
        self.assertIn("HTTP 200", out)
        self.assertIn("(list of 10)", out)
        self.assertIn("…+7 more", out)
        self.assertNotIn("KEYVALUE12345", out)  # the server echoed it; it must not reach the model
        req = Handler.log[-1]
        self.assertEqual(req["headers"]["X-Api-Key"], "KEYVALUE12345")
        self.assertIn("limit=5", req["path"])

    def test_path_param_is_quoted_and_missing_is_reported(self):
        self.add(secret={"key": "k" * 8})
        apiconnect.call("pets", "getpet", {"petId": "a/b c"})
        self.assertEqual(Handler.log[-1]["path"], "/pets/a%2Fb%20c")
        with self.assertRaises(apiconnect.ApiError) as c:
            apiconnect.call("pets", "getpet", {})
        self.assertIn("petId", str(c.exception))

    def test_write_is_flagged_and_body_sent(self):
        self.add(secret={"key": "k" * 8})
        plan = apiconnect.describe_call("pets", "addPet", {"body": {"name": "Rex"}})
        self.assertTrue(plan["write"])
        self.assertTrue(apiconnect.describe_call("pets", "deletePet", {"petId": "1"})["write"])
        self.assertFalse(apiconnect.describe_call("pets", "listPets", {})["write"])
        self.assertEqual(len(Handler.log), 0)  # describing never calls
        apiconnect.call("pets", "addPet", {"name": "Rex", "tag": "dog"})  # leftover args become the body on a write
        r = Handler.log[-1]
        self.assertEqual((r["method"], json.loads(r["body"])), ("POST", {"name": "Rex", "tag": "dog"}))
        self.assertEqual(r["headers"]["Content-Type"], "application/json")

    def test_describe_hides_secret_looking_fields(self):
        self.add()
        d = apiconnect.describe_call("pets", "addPet", {"body": {"name": "x", "password": "hunter2"}})
        self.assertNotIn("hunter2", json.dumps(d))

    def test_bearer_basic_and_oauth(self):
        self.add(auth={"type": "bearer"}, secret={"token": "TOK123456"})
        apiconnect.call("pets", "health")
        self.assertEqual(Handler.log[-1]["headers"]["Authorization"], "Bearer TOK123456")
        apiconnect.set_secret("pets", {"type": "basic"}, {"username": "u", "password": "p"})
        apiconnect.call("pets", "health")
        self.assertEqual(Handler.log[-1]["headers"]["Authorization"], "Basic " + base64.b64encode(b"u:p").decode())
        apiconnect.set_secret("pets", {"type": "oauth_cc", "token_url": self.base + "/oauth/token", "scope": "read"},
                              {"client_id": "cid", "client_secret": "csecret"})
        out = apiconnect.call("pets", "health")
        self.assertEqual(Handler.log[-2]["path"], "/oauth/token")
        self.assertIn("grant_type=client_credentials", Handler.log[-2]["body"])
        self.assertEqual(Handler.log[-1]["headers"]["Authorization"], "Bearer tok-from-oauth")
        self.assertNotIn("tok-from-oauth", out)  # echoed by the server, scrubbed
        n = len(Handler.log)
        apiconnect.call("pets", "health")
        self.assertEqual(len(Handler.log), n + 1)  # token cached

    def test_api_key_in_query(self):
        self.add(auth={"type": "api_key", "in": "query", "name": "apikey"}, secret={"key": "QQQQ1234"})
        apiconnect.call("pets", "health")
        self.assertIn("apikey=QQQQ1234", Handler.log[-1]["path"])

    def test_missing_secret_is_a_clear_error(self):
        self.add()
        with self.assertRaises(apiconnect.ApiError) as c:
            apiconnect.call("pets", "health")
        self.assertIn("Settings", str(c.exception))

    def test_cross_host_redirect_is_not_followed(self):
        spec = {"openapi": "3.0.0", "servers": [{"url": self.base}], "paths": {"/redir": {"get": {"operationId": "r"}}}}
        apiconnect.add_api(json.dumps(spec), "r", auth={"type": "bearer"}, secret={"token": "TOKEN-NOT-TO-LEAK"})
        out = apiconnect.call("r", "r")
        self.assertIn("302", out)
        self.assertIn("another site", out)

    def test_unknown_api_and_op_suggest(self):
        self.add()
        with self.assertRaises(apiconnect.ApiError) as c:
            apiconnect.call("nope", "x")
        self.assertIn("pets", str(c.exception))
        with self.assertRaises(apiconnect.ApiError) as c:
            apiconnect.call("pets", "pet")
        self.assertIn("did you mean", str(c.exception))
        self.assertEqual(apiconnect.find_op(apiconnect.get_api("pets"), "GET /pets")["id"], "listpets")

    def test_unreachable_server(self):
        spec = {"openapi": "3.0.0", "servers": [{"url": "http://127.0.0.1:1"}], "paths": {"/a": {"get": {"operationId": "a"}}}}
        apiconnect.add_api(json.dumps(spec), "down")
        with self.assertRaises(apiconnect.ApiError) as c:
            apiconnect.call("down", "a", timeout=3)
        self.assertIn("Could not reach", str(c.exception))

    def test_curl_defaults_used_and_overridable(self):
        r = apiconnect.add_api(f"curl -X POST {self.base}/pets -H 'X-Api-Key: CURLKEY12' -d '{{\"name\":\"d\"}}'", "c")
        self.assertEqual((r["auth"], r["needs_secret"]), ("api_key", False))
        op = apiconnect.get_api("c")["ops"][0]["id"]
        apiconnect.call("c", op)
        self.assertEqual(json.loads(Handler.log[-1]["body"]), {"name": "d"})
        self.assertEqual(Handler.log[-1]["headers"]["X-Api-Key"], "CURLKEY12")
        apiconnect.call("c", op, {"body": {"name": "other"}})
        self.assertEqual(json.loads(Handler.log[-1]["body"]), {"name": "other"})

    def test_test_api(self):
        self.add(secret={"key": "k" * 8})
        r = apiconnect.test_api("pets")
        self.assertTrue(r["ok"], r)
        self.assertEqual(Handler.log[-1]["method"], "GET")
        bad = {"openapi": "3.0.0", "servers": [{"url": self.base}], "paths": {"/bad": {"get": {"operationId": "b"}}}}
        apiconnect.add_api(json.dumps(bad), "bad")
        r = apiconnect.test_api("bad")
        self.assertFalse(r["ok"])
        self.assertIn("refused", r["message"])
        apiconnect.set_secret("pets", {"type": "oauth_cc", "token_url": self.base + "/oauth/token"}, {"client_id": "a", "client_secret": "b"})
        self.assertTrue(apiconnect.test_api("pets")["ok"])
        self.assertFalse(apiconnect.test_api("ghost")["ok"])


class Summaries(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(apiconnect.summarize(204, "", b""), "HTTP 204 (empty)")
        self.assertIn("binary", apiconnect.summarize(200, "image/png", b"\x89PNG\x00\x00"))
        html = b"<html><script>x()</script><body><h1>Hi</h1> there</body></html>"
        self.assertEqual(apiconnect.summarize(200, "text/html", html), "HTTP 200 Hi there")
        big = json.dumps({"items": [{"id": i, "text": "x" * 500} for i in range(100)]}).encode()
        self.assertLessEqual(len(apiconnect.summarize(200, "application/json", big)), 1600)
        self.assertIn("HTTP 500", apiconnect.summarize(500, "text/plain", b"boom"))

    def test_prompt_section_lists_ops_or_points_to_find(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, tmp_profile.profile_env(d)):
            self.assertEqual(apiconnect.prompt_section(), "")
            spec = {"openapi": "3.0.0", "servers": [{"url": "https://h.com"}],
                    "paths": {f"/p{i}": {"get": {"operationId": f"op{i}", "summary": "thing"}} for i in range(5)}}
            apiconnect.add_api(json.dumps(spec), "many")
            self.assertIn("op3: GET /p3", apiconnect.prompt_section(max_ops=30))
            small = apiconnect.prompt_section(max_ops=2)
            self.assertNotIn("op3: GET", small)
            self.assertIn("api_find", small)
            self.assertIn("op3", apiconnect.find_ops("many", "p3"))


if __name__ == "__main__":
    unittest.main()
