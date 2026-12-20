"""MCP client: stdio and HTTP transports against fakes, config import, write-tool approval, search, Windows paths mocked."""
import json
import os
import sys
import tempfile
import threading
import unittest
from tests import tmp_profile
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mcp_client as m  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_mcp_server.py")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {"NIMBUS_CONFIG_DIR": os.path.join(self.tmp.name, "nimbus"), "HOME": self.tmp.name,
                                         **tmp_profile.profile_env(self.tmp.name),
                                         "XDG_CONFIG_HOME": os.path.join(self.tmp.name, "xdg")})
        p.start()
        self.addCleanup(p.stop)
        self.hub = m.Hub()
        self.addCleanup(self.hub.close_all)

    def add_fake(self, name="fake"):
        return self.hub.add({"name": name, "type": "stdio", "command": sys.executable, "args": ["-u", FAKE], "enabled": True})


class Parse(Base):
    def test_url(self):
        s = m.parse_spec("https://mcp.example.com/mcp Bearer abc123")
        self.assertEqual((s["type"], s["url"], s["name"]), ("http", "https://mcp.example.com/mcp", "mcp"))
        self.assertEqual(s["headers"], {"Authorization": "Bearer abc123"})

    def test_command_with_name_and_env(self):
        s = m.parse_spec("files = TOKEN=x npx -y @modelcontextprotocol/server-filesystem /tmp")
        self.assertEqual((s["name"], s["command"], s["env"]), ("files", "npx", {"TOKEN": "x"}))
        self.assertEqual(s["args"][:2], ["-y", "@modelcontextprotocol/server-filesystem"])

    def test_guess_name(self):
        self.assertEqual(m.parse_spec("npx -y @modelcontextprotocol/server-github")["name"], "github")

    def test_empty_and_bad(self):
        with self.assertRaises(m.McpError):
            m.parse_spec("  ")
        with self.assertRaises(m.McpError):
            m.parse_spec("npx 'unclosed")

    def test_public_view_hides_secrets(self):
        v = m.public_view({"name": "x", "type": "stdio", "command": "c", "args": ["a"], "env": {"TOKEN": "sekrit"}})
        self.assertNotIn("sekrit", json.dumps(v))
        self.assertEqual(v["secrets"], ["TOKEN"])

    def test_expand_vars(self):
        self.assertEqual(m.expand_vars("${A}-${B:-dflt}", {"A": "1"}), "1-dflt")


class Classify(unittest.TestCase):
    def test_reads_and_writes(self):
        ro = lambda n, **a: m.is_read_only({"name": n, "annotations": a})  # noqa: E731
        self.assertTrue(ro("list_issues"))
        self.assertTrue(ro("searchFiles"))
        self.assertFalse(ro("create_issue"))
        self.assertFalse(ro("send_message"))
        self.assertFalse(ro("mystery_tool"))             # unknown: ask
        self.assertTrue(ro("mystery_tool", readOnlyHint=True))
        self.assertFalse(ro("get_x", destructiveHint=True))
        self.assertFalse(ro("delete_all", readOnlyHint=True))  # a hint cannot excuse a destructive name


class Import(Base):
    def test_claude_desktop_and_code_files(self):
        d = os.path.join(self.tmp.name, "xdg", "Claude")
        os.makedirs(d)
        desktop = {"mcpServers": {"fs": {"command": "npx", "args": ["-y", "x"], "env": {"K": "v"}},
                                  "web": {"url": "https://a.example/mcp", "headers": {"X": "1"}},
                                  "bad": {"foo": 1}}}
        code = {"mcpServers": {"gh": {"type": "http", "url": "https://g.example/mcp"}},
                "projects": {"/p": {"mcpServers": {"proj": {"command": "uvx", "args": ["thing"]}}}}}
        for path, data in ((os.path.join(d, "claude_desktop_config.json"), desktop),
                           (os.path.join(self.tmp.name, ".claude.json"), code)):
            with open(path, "w") as f:
                json.dump(data, f)
        with mock.patch.object(m, "WIN", False), mock.patch.object(m, "MAC", False):
            names = self.hub.import_all()
            self.assertEqual(sorted(names), ["fs", "gh", "proj", "web"])
            self.assertEqual(self.hub.import_all(), [])  # nothing twice

    def test_config_paths_per_os(self):
        with mock.patch.object(m, "WIN", True), mock.patch.dict(os.environ, {"APPDATA": "C:\\Users\\u\\AppData\\Roaming"}):
            paths = [p for _, p in m.claude_config_files()]
            self.assertIn(os.path.join("C:\\Users\\u\\AppData\\Roaming", "Claude", "claude_desktop_config.json"), paths)
        with mock.patch.object(m, "WIN", False), mock.patch.object(m, "MAC", True):
            self.assertTrue(any("Application Support" in p for _, p in m.claude_config_files()))

    def test_servers_file_is_private(self):
        self.add_fake()
        if os.name == "posix":
            assert_mode(self, m.servers_path(), 0o600)


class Stdio(Base):
    def test_connect_list_call(self):
        self.add_fake()
        c = self.hub.test("fake")
        self.assertEqual(c.state, "ready")
        self.assertEqual([t["name"] for t in c.tools], ["echo", "list_notes", "delete_note"])  # paged
        self.assertEqual(self.hub.call("fake", "echo", {"text": "hi"}), "echo: hi")
        self.assertIn("notes", self.hub.call("fake", "list_notes", {}))

    def test_write_tool_needs_approval(self):
        self.add_fake()
        self.hub.test("fake")
        with self.assertRaises(m.NeedsApproval) as cm:
            self.hub.call("fake", "delete_note", {"id": 3})
        self.assertIn("delete_note", cm.exception.summary)
        with self.assertRaises(m.McpError) as e:  # approved: runs, server says it failed
            self.hub.call("fake", "delete_note", {"id": 3}, approved=True)
        self.assertIn("no such note", str(e.exception))

    def test_find_top_k_with_schema(self):
        self.add_fake()
        self.hub.test("fake")
        hits = self.hub.find("please delete note 4", 2)
        self.assertEqual(hits[0]["tool"], "delete_note")
        self.assertTrue(hits[0]["changes_things"])
        self.assertIn("id", hits[0]["params"])
        self.assertEqual(self.hub.find("zzz qqq"), [])

    def test_missing_command(self):
        self.hub.add({"name": "ghost", "type": "stdio", "command": "definitely-not-installed-xyz", "args": [], "enabled": True})
        with self.assertRaises(m.McpError):
            self.hub.test("ghost")
        self.assertEqual(self.hub.status()[0]["state"], "failed")

    def test_server_dies_then_reconnects(self):
        self.add_fake()
        c = self.hub.test("fake")
        c.t.proc.kill()
        c.t.proc.wait()
        self.assertEqual(self.hub.call("fake", "list_notes", {}) != "", True)

    def test_remove_and_disable(self):
        self.add_fake()
        self.hub.test("fake")
        self.hub.set_enabled("fake", False)
        self.assertEqual(self.hub.entries(), [])
        self.assertTrue(self.hub.remove("fake"))
        self.assertFalse(self.hub.remove("fake"))

    def test_single_tools_can_be_switched_off(self):
        self.add_fake()
        self.hub.test("fake")
        c = self.hub.clients["fake"]
        st = self.hub.status()[0]
        self.assertEqual({t["name"]: t["enabled"] for t in st["tools"]}, {"echo": True, "list_notes": True, "delete_note": True})
        self.assertEqual(self.hub.set_tools("fake", {"delete_note": False}), 1)
        self.assertEqual(self.hub.clients["fake"], c)   # same running server, no reconnect
        self.assertEqual({e["tool"] for e in self.hub.entries()}, {"echo", "list_notes"})
        self.assertEqual([t["name"] for t in self.hub.status()[0]["tools"] if not t["enabled"]], ["delete_note"])
        with self.assertRaises(m.McpError):
            self.hub.call("fake", "delete_note", {"id": 1}, approved=True)
        self.assertEqual(m.load_servers()[0]["disabled_tools"], ["delete_note"])
        self.assertEqual(self.hub._client("fake"), c)   # a fresh read of the config keeps the connection
        self.assertEqual(self.hub.set_tools("fake", all_on=False), 3)
        self.assertEqual(self.hub.entries(), [])
        self.assertEqual(self.hub.set_tools("fake", all_on=True), 0)
        self.assertNotIn("disabled_tools", m.load_servers()[0])
        self.assertEqual(len(self.hub.entries()), 3)
        with self.assertRaises(m.McpError):
            self.hub.set_tools("nope", {"x": False})

    def test_windows_cmd_shim_goes_through_comspec(self):
        seen = {}

        class P:
            stdin = stdout = stderr = None
            pid = 1

            def poll(self):
                return None

        def fake_popen(argv, **kw):
            seen["argv"], seen["kw"] = argv, kw
            raise OSError(2, "stop here")
        with mock.patch.object(m, "WIN", True), mock.patch.object(m, "resolve_command", return_value="C:\\n\\npx.cmd"), \
                mock.patch.object(m.subprocess, "Popen", fake_popen), \
                mock.patch.object(m.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
                mock.patch.dict(os.environ, {"COMSPEC": "C:\\Windows\\cmd.exe"}):
            with self.assertRaises(m.McpError):
                m.StdioTransport("npx", ["-y", "pkg"], {})
        self.assertEqual(seen["argv"][:4], ["C:\\Windows\\cmd.exe", "/d", "/s", "/c"])
        self.assertTrue(seen["kw"]["creationflags"] & 0x08000000)


class FakeHttp(BaseHTTPRequestHandler):
    sse = False
    seen: list = []

    def log_message(self, *a):
        pass

    def do_DELETE(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeHttp.seen.append((msg.get("method"), self.headers.get("Mcp-Session-Id"), self.headers.get("Authorization")))
        method, i = msg.get("method"), msg.get("id")
        if i is None:
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            res = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "h"}}
        elif method == "tools/list":
            res = {"tools": [{"name": "get_weather", "description": "Weather for a city", "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}}, "annotations": {"readOnlyHint": True}}]}
        else:
            res = {"content": [{"type": "text", "text": "sunny in " + msg["params"]["arguments"]["city"]}]}
        body = json.dumps({"jsonrpc": "2.0", "id": i, "result": res})
        self.send_response(200)
        self.send_header("Mcp-Session-Id", "S1")
        if FakeHttp.sse:
            body = "event: message\ndata: " + body + "\n\n"
            self.send_header("Content-Type", "text/event-stream")
        else:
            self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())


class Http(Base):
    def run_case(self, sse):
        FakeHttp.sse, FakeHttp.seen = sse, []
        srv = HTTPServer(("127.0.0.1", 0), FakeHttp)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.hub.add({"name": "wx", "type": "http", "url": f"http://127.0.0.1:{srv.server_port}/mcp",
                      "headers": {"Authorization": "Bearer ${NIMBUS_TEST_TOKEN}"}, "enabled": True})
        with mock.patch.dict(os.environ, {"NIMBUS_TEST_TOKEN": "tok"}):
            self.hub.test("wx")
            out = self.hub.call("wx", "get_weather", {"city": "Pune"})
        self.assertEqual(out, "sunny in Pune")
        self.assertEqual(FakeHttp.seen[-1][1:], ("S1", "Bearer tok"))   # session id and header sent on later calls
        self.assertIn("notifications/initialized", [s[0] for s in FakeHttp.seen])

    def test_json_response(self):
        self.run_case(False)

    def test_sse_response(self):
        self.run_case(True)

    def test_refuses_non_http(self):
        with self.assertRaises(m.McpError):
            m.HttpTransport("file:///etc/passwd", {})


class Hardening(Base):
    def test_child_env_hides_other_secrets(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret", "PATH": "/bin", "LC_ALL": "C"}):
            env = m.child_env({"MY_TOKEN": "t"})
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual((env["PATH"], env["LC_ALL"], env["MY_TOKEN"]), ("/bin", "C", "t"))

    def test_cmd_line_quotes_shell_syntax(self):
        line = m.cmd_line([r"C:\bin\npx.cmd", "-y", "a&b", "plain", "two words"])
        self.assertIn('"a&b"', line)
        self.assertIn("plain", line)
        self.assertNotIn('"plain"', line)

    def test_no_unencrypted_sign_in_to_remote_hosts(self):
        with self.assertRaises(m.McpError):
            m.HttpTransport("http://example.com/mcp", {"Authorization": "Bearer x"})
        m.HttpTransport("http://127.0.0.1:9/mcp", {"Authorization": "Bearer x"})
        m.HttpTransport("http://example.com/mcp", {})


class Daemon(Base):
    """nimbusd's side: settings commands and the mcp action (confirm-first for writes)."""

    def setUp(self):
        super().setUp()
        import nimbusd
        self.nd = nimbusd
        p = mock.patch.object(m, "HUB", self.hub)
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(nimbusd.mcp_client, "HUB", self.hub)
        p2.start()
        self.addCleanup(p2.stop)

    def task(self, dry=False, answer=True):
        t = self.nd.Task.__new__(self.nd.Task)
        t.dry = dry
        t.hands, t.d, t.ask_deletes, t.page, t.win = mock.Mock(), mock.Mock(), False, None, None
        t.element = lambda n: None
        t.asked = []
        t.confirm = lambda s: (t.asked.append(s), answer)[1]
        return t

    def test_settings_add_remove(self):
        r = self.nd.mcp_command({"action": "add", "text": f"fake = {sys.executable} -u {FAKE}"})
        self.assertIn("Added fake: 3 tools", r["msg"])
        self.assertEqual(self.hub.status()[0]["state"], "ready")
        self.assertNotIn("env", json.dumps(self.hub.status()))
        self.assertIn("Removed", self.nd.mcp_command({"action": "remove", "name": "fake"})["msg"])
        self.assertIn("Type a command", self.nd.mcp_command({"action": "add", "text": ""})["msg"])

    def test_action_confirms_writes(self):
        self.add_fake()
        self.hub.test("fake")
        a = {"do": "mcp", "server": "fake", "tool": "delete_note", "args": {"id": 1}}
        t = self.task(answer=False)
        with self.assertRaises(PermissionError):
            t.act(a, [])
        self.assertEqual(len(t.asked), 1)
        t = self.task(answer=True)
        self.assertTrue(t.act(a, []).startswith("FAILED: no such note"))   # approved, the server reported the failure
        td = self.task(dry=True)
        self.assertEqual(td.act(a, []), "ok (dry run)")   # dry run never reaches the server
        self.assertEqual(td.asked, [])
        t = self.task()
        out = t.act({"do": "mcp", "server": "fake", "tool": "list_notes", "args": {}}, [])
        self.assertTrue(out.startswith("ok (data from the fake server"))
        self.assertEqual(t.asked, [])   # a read-only tool never asks

    def test_find_action(self):
        self.add_fake()
        self.hub.test("fake")
        out = self.task().act({"do": "mcp_find", "query": "delete a note"}, [])
        self.assertEqual(json.loads(out)[0]["tool"], "delete_note")


if __name__ == "__main__":
    unittest.main()
