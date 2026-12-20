"""Settings > Integrations > Services: connect, test, disconnect, status. Fake servers only; secrets never come back."""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import homeassistant as ha  # noqa: E402
import mediacreds  # noqa: E402
import mediahttp  # noqa: E402
import services_settings as ss  # noqa: E402

HA_TOKEN = "eyJhbGciOiJIUzI1NiJ9.testtokentesttokentesttoken.sig123"
KEY = "jellykey0123456789abcdef"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        for p in (mock.patch.object(ha, "CONFIG_DIR", os.path.join(t, "cfg")), mock.patch.object(ha, "STATE_DIR", os.path.join(t, "st")),
                  mock.patch.object(mediacreds, "config_dir", lambda: os.path.join(t, "cfg"))):
            p.start()
            self.addCleanup(p.stop)
        self.seen = []

        def opener(req, timeout):
            self.seen.append((req.full_url, dict(req.header_items())))
            if req.full_url.endswith("/System/Info"):
                return Resp(json.dumps({"ServerName": "Den"}).encode())
            if req.full_url.endswith(":32400/"):
                return Resp(json.dumps({"MediaContainer": {"friendlyName": "Plexy"}}).encode())
            raise AssertionError(req.full_url)
        p = mock.patch.object(mediahttp, "opener", opener)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ha, "_urlopen", lambda req, timeout=0: Resp(json.dumps({"location_name": "Home"}).encode()))
        p.start()
        self.addCleanup(p.stop)
        ha._cache.update(at=0.0, entities=None)


class Services(Base):
    def test_empty_by_default(self):
        self.assertEqual(ss.state(), [])

    def test_jellyfin_connect_tests_and_never_returns_the_key(self):
        ev, st = ss.handle("service_set", {"id": "jellyfin", "patch": {"url": "192.168.0.62", "secret": KEY}})
        self.assertEqual(ev, {"ok": True, "message": "Connected to Den.", "id": "jellyfin"})
        self.assertEqual(st[0]["url"], "http://192.168.0.62:8096")
        self.assertTrue(st[0]["has_secret"])
        self.assertNotIn(KEY, json.dumps([ev, st]))
        self.assertEqual(mediacreds.get("jellyfin")["api_key"], KEY)
        mode = os.stat(mediacreds.path()).st_mode & 0o777
        if os.name == "posix":
            self.assertEqual(mode, 0o600)

    def test_url_only_needs_a_secret(self):
        ev, st = ss.handle("service_set", {"id": "plex", "patch": {"url": "http://nas:32400"}})
        self.assertTrue(ev["ok"])
        self.assertEqual((st[0]["status"], st[0]["has_secret"]), ("needs_secret", False))
        self.assertEqual(self.seen, [])   # nothing to test yet

    def test_plex_test_and_disconnect(self):
        ss.handle("service_set", {"id": "plex", "patch": {"url": "http://nas:32400", "secret": "plextoken12345"}})
        ev, _ = ss.handle("service_test", {"id": "plex"})
        self.assertEqual(ev["message"], "Connected to Plexy.")
        ev, st = ss.handle("service_remove", {"id": "plex"})
        self.assertTrue(ev["ok"])
        self.assertEqual(st, [])
        self.assertEqual(mediacreds.get("plex"), {})

    def test_home_assistant_connect_and_disconnect(self):
        ev, st = ss.handle("service_set", {"id": "homeassistant", "patch": {"url": "homeassistant.local", "secret": HA_TOKEN}})
        self.assertEqual(ev["message"], "Connected to Home.")
        self.assertEqual(st[0]["url"], "http://homeassistant.local:8123")
        self.assertNotIn(HA_TOKEN, json.dumps([ev, st]))
        self.assertTrue(ha.configured())
        ev, st = ss.handle("service_remove", {"id": "homeassistant"})
        self.assertEqual((ev["ok"], st), (True, []))
        self.assertFalse(ha.configured())

    def test_clear_secret_keeps_the_address(self):
        ss.handle("service_set", {"id": "homeassistant", "patch": {"url": "ha:8123", "secret": HA_TOKEN}})
        _, st = ss.handle("service_set", {"id": "homeassistant", "patch": {"clear_secret": True}})
        self.assertEqual((st[0]["url"], st[0]["has_secret"]), ("http://ha:8123", False))
        ss.handle("service_set", {"id": "jellyfin", "patch": {"url": "j:8096", "secret": KEY, "test": False}})
        _, st = ss.handle("service_set", {"id": "jellyfin", "patch": {"clear_secret": True}})
        self.assertFalse([s for s in st if s["id"] == "jellyfin"][0]["has_secret"])

    def test_bad_input_is_a_clear_failure_and_saves_nothing(self):
        ev, st = ss.handle("service_set", {"id": "homeassistant", "patch": {"url": "ha", "secret": "short"}})
        self.assertFalse(ev["ok"])
        self.assertNotIn("short", ev["message"].replace("long-lived", ""))
        self.assertEqual(st, [])
        ev, _ = ss.handle("service_set", {"id": "nope", "patch": {}})
        self.assertFalse(ev["ok"])

    def test_unreachable_reports_without_the_secret(self):
        def boom(req, timeout):
            raise ConnectionError("cannot reach nas:8096: refused")
        with mock.patch.object(mediahttp, "opener", boom):
            ev, st = ss.handle("service_set", {"id": "jellyfin", "patch": {"url": "nas", "secret": KEY}})
        self.assertFalse(ev["ok"])
        self.assertNotIn(KEY, json.dumps(ev))
        self.assertTrue(st[0]["has_secret"])   # saved, so Test can be retried


if __name__ == "__main__":
    unittest.main()
