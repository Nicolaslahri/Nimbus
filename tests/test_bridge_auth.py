import base64, hashlib, json, os, socket, struct, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LOGDIR = tempfile.mkdtemp(prefix="nimbus-test-log-")  # winfix-r3:isolation: never the real nimbus.log
os.environ["NIMBUS_LOG"] = os.path.join(_LOGDIR, "nimbus.log")
import bridge_auth  # noqa: E402
import nimbusd  # noqa: E402

GOOD = "chrome-extension://" + bridge_auth.EXTENSION_IDS[0]
ROGUE = "chrome-extension://" + "a" * 32


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def ws_open(port, origin):
    c = socket.create_connection(("127.0.0.1", port), timeout=3)
    key = base64.b64encode(os.urandom(16)).decode()
    c.sendall((f"GET /hands HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: {origin}\r\n\r\n").encode())
    return c, c.recv(4096)


def ws_send(c, obj):
    d = json.dumps(obj).encode(); m = os.urandom(4)
    c.sendall(bytes([0x81, 0x80 | len(d)]) + m + bytes(b ^ m[i & 3] for i, b in enumerate(d)))


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("NIMBUS_CONFIG")
        os.environ["NIMBUS_CONFIG"] = self.tmp.name
        self.ext = os.path.join(self.tmp.name, "ext"); os.makedirs(self.ext)
        self._ed = bridge_auth.EXT_DIR; bridge_auth.EXT_DIR = self.ext
        self._log = nimbusd.LOG; nimbusd.LOG = os.path.join(self.tmp.name, "nimbus.log")
        self.port = free_port()
        self.b = nimbusd.Bridge(self.port)
        time.sleep(0.3)

    def tearDown(self):
        bridge_auth.EXT_DIR = self._ed; nimbusd.LOG = self._log
        if self._old is None: os.environ.pop("NIMBUS_CONFIG", None)
        else: os.environ["NIMBUS_CONFIG"] = self._old
        self.tmp.cleanup()

    def test_secret_persisted_and_provisioned(self):
        s = bridge_auth.load_secret()
        self.assertGreaterEqual(len(s), 32)
        self.assertEqual(s, self.b.secret)
        self.assertEqual(json.load(open(os.path.join(self.ext, "nimbus-secret.json")))["token"], s)

    def test_manifest_key_matches_pinned_id(self):
        m = json.load(open(os.path.join(os.path.dirname(bridge_auth.__file__), "extension", "manifest.json")))
        h = hashlib.sha256(base64.b64decode(m["key"])).hexdigest()[:32]
        self.assertEqual("".join(chr(97 + int(ch, 16)) for ch in h), bridge_auth.EXTENSION_IDS[0])

    def test_web_page_and_rogue_extension_refused(self):
        for o in ("https://evil.example", ROGUE, "moz-extension://x"):
            c, r = ws_open(self.port, o)
            self.assertIn(b"403", r); c.close()
        self.assertFalse(self.b.up)

    def test_wrong_or_missing_token_never_registers(self):
        for hello in ({"hello": "nimbus-hands"}, {"hello": "nimbus-hands", "token": "nope"}):
            c, r = ws_open(self.port, GOOD)
            self.assertIn(b"101", r)
            ws_send(c, hello)
            time.sleep(0.3)
            self.assertFalse(self.b.up)
            self.assertEqual(c.recv(10), b"")   # closed
            c.close()

    def test_right_token_registers(self):
        c, r = ws_open(self.port, GOOD)
        self.assertIn(b"101", r)
        ws_send(c, {"hello": "nimbus-hands", "token": self.b.secret})
        for _ in range(20):
            if self.b.up: break
            time.sleep(0.1)
        self.assertTrue(self.b.up)
        c.close()



class LogIsolation(unittest.TestCase):  # winfix-r3:isolation
    def test_log_honours_env(self):
        import win_store
        self.assertEqual(win_store.log_path("nimbus.log"), os.environ["NIMBUS_LOG"])
        self.assertEqual(os.path.dirname(win_store.log_path("nimbus-voice.log")), os.path.dirname(os.environ["NIMBUS_LOG"]))



class ArtIsolation(unittest.TestCase):  # winfix-r3:isolation
    def test_cover_art_under_nimbus_data(self):
        import winsys
        with tempfile.TemporaryDirectory() as td:
            old = os.environ.get("NIMBUS_DATA"); os.environ["NIMBUS_DATA"] = td
            try:
                self.assertTrue(winsys._art_path("k").startswith(td))
            finally:
                if old is None: os.environ.pop("NIMBUS_DATA", None)
                else: os.environ["NIMBUS_DATA"] = old


if __name__ == "__main__":
    unittest.main()
