"""shell/settings_wiring/integrations.js wires IntegrationsPage to the host: inputs bind, signals become daemon commands.
Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_settings_wiring_integrations"""
from __future__ import annotations

import json
import os
import unittest

from tests.test_settings_entry import HAVE_QT, Scene, pump

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if HAVE_QT:
    pass

QML = """
import QtQuick
import "%(shell)s/ui"
import "%(shell)s/settings_wiring/integrations.js" as WI
Item {
    width: 800; height: 640
    QtObject {
        id: ui
        objectName: "ui"
        property var mcp: []
        property string mcpMsg: ""
        property var apis: []
        property string apiMsg: ""
        %(extra)s
        property string sent: "[]"
        function toClient(o) { sent = JSON.stringify(JSON.parse(sent).concat([o])) }
    }
    IntegrationsPage { id: page; objectName: "page"; anchors.fill: parent }
    Component.onCompleted: WI.attach(ui, page, Qt)
}
"""


def sent(s):
    return json.loads(s.find("ui").property("sent"))


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class IntegrationsWiring(unittest.TestCase):
    def scene(self, extra=""):
        return Scene(QML, extra=extra)

    def test_asks_for_fresh_data_on_attach(self):
        s = self.scene()
        got = sent(s)
        self.assertIn({"cmd": "mcp", "action": "list"}, got)
        self.assertIn({"cmd": "apis"}, got)

    def test_inputs_follow_the_host(self):
        s = self.scene()
        ui, page = s.find("ui"), s.find("page")
        ui.setProperty("mcp", [{"name": "fs", "type": "stdio", "enabled": True, "state": "ready", "tools": 3, "what": "npx"}])
        ui.setProperty("apis", [{"name": "petstore", "base_url": "https://x", "auth": "none", "has_secret": False}])
        ui.setProperty("mcpMsg", "Added fs: 3 tools")
        pump(0.05)
        self.assertEqual(page.property("mcpServers")[0]["name"], "fs")
        self.assertEqual(page.property("apis")[0]["name"], "petstore")
        self.assertEqual(page.property("mcpMessage"), "Added fs: 3 tools")

    def test_api_event_from_host_binds_when_present(self):
        s = self.scene(extra="property var apiEvent: ({})")
        ui, page = s.find("ui"), s.find("page")
        ui.setProperty("apiEvent", {"ok": True, "message": "Works", "name": "petstore"})
        pump(0.05)
        self.assertEqual(page.property("apiEvent")["name"], "petstore")

    def test_api_message_fallback_carries_the_last_name(self):
        s = self.scene()
        ui, page = s.find("ui"), s.find("page")
        page.apiTest.emit("petstore")
        ui.setProperty("apiMsg", "Could not reach it")
        pump(0.05)
        ev = page.property("apiEvent").toVariant()
        self.assertEqual((ev["name"], ev["ok"]), ("petstore", False))

    def test_mcp_ops_become_commands(self):
        s = self.scene()
        page = s.find("page")
        spec = {"name": "fs", "transport": "stdio", "type": "stdio", "command": "npx", "args": ["-y", "x"], "env": {}}
        page.mcp.emit("add", spec)
        page.mcp.emit("toggle", {"name": "fs", "on": False})
        page.mcp.emit("import", {})
        page.mcp.emit("remove", {"name": "fs"})
        page.mcp.emit("test", {"name": "fs"})
        pump(0.05)
        got = sent(s)
        self.assertIn({"cmd": "mcp", "action": "add", "spec": spec}, got)
        self.assertIn({"cmd": "mcp", "action": "toggle", "name": "fs", "on": False}, got)
        self.assertIn({"cmd": "mcp", "action": "import"}, got)
        self.assertIn({"cmd": "mcp", "action": "remove", "name": "fs"}, got)
        self.assertIn({"cmd": "mcp", "action": "test", "name": "fs"}, got)

    def test_api_signals_become_commands(self):
        s = self.scene()
        page = s.find("page")
        page.apiAdd.emit({"source": "https://x/openapi.json", "name": "pets", "base_url": "", "auth": {"type": "none"}, "secret": {}})
        page.apiTest.emit("pets")
        page.apiSecret.emit("pets", {"type": "bearer"}, {"token": "t"})
        page.apiRemove.emit("pets")
        pump(0.05)
        got = sent(s)
        self.assertIn({"cmd": "api_add", "source": "https://x/openapi.json", "name": "pets", "base_url": "", "auth": {"type": "none"}, "secret": {}}, got)
        self.assertIn({"cmd": "api_test", "name": "pets"}, got)
        self.assertIn({"cmd": "api_secret", "name": "pets", "auth": {"type": "bearer"}, "secret": {"token": "t"}}, got)
        self.assertIn({"cmd": "api_remove", "name": "pets"}, got)

    def test_browser_pairing_shows_the_code_and_forgets(self):
        s = self.scene(extra="property bool bridgeUp: false\n        property var bridgePair: null\n        property string copied: \"\"\n        function copyText(t) { copied = t }")
        ui, page = s.find("ui"), s.find("page")
        self.assertFalse(page.property("bridgeConnected"))
        self.assertEqual(page.property("pairCode"), "")
        page.pairRequested.emit()
        self.assertIn({"cmd": "bridge_pair"}, sent(s))
        ui.setProperty("bridgePair", {"code": "ABCD-1234", "ttl_s": 300})
        ui.setProperty("bridgeUp", True)
        pump(0.05)
        self.assertEqual((page.property("pairCode"), page.property("pairTtl"), page.property("bridgeConnected")), ("ABCD-1234", 300, True))
        page.copyText.emit("ABCD-1234")
        self.assertEqual(ui.property("copied"), "ABCD-1234")
        page.pairForget.emit()
        pump(0.05)
        self.assertIn({"cmd": "bridge_forget"}, sent(s))
        self.assertEqual(page.property("pairCode"), "")      # the old code is gone from the page at once

    def test_pairing_commands_are_local_only_in_the_daemon(self):
        import nimbusd
        src = open(nimbusd.__file__, encoding="utf-8").read()
        self.assertIn('cmd == "bridge_pair" and not remote_blocked(cmd, o.get("source"))', src)
        self.assertIn('cmd == "bridge_forget" and not remote_blocked(cmd, o.get("source"))', src)

    def test_tool_ops_and_services_become_commands(self):
        s = self.scene(extra="property var services: []\n        property var serviceEvent: ({})")
        ui, page = s.find("ui"), s.find("page")
        page.mcp.emit("tool", {"name": "fs", "tool": "write", "on": False})
        page.mcp.emit("tools_all", {"name": "fs", "on": True})
        page.serviceSet.emit("jellyfin", {"url": "http://j:8096", "secret": "k"})
        page.serviceTest.emit("plex")
        page.serviceRemove.emit("homeassistant")
        ui.setProperty("services", [{"id": "plex", "url": "http://p:32400", "has_secret": True}])
        ui.setProperty("serviceEvent", {"ok": True, "message": "Connected to Plexy.", "id": "plex"})
        pump(0.05)
        got = sent(s)
        self.assertIn({"cmd": "mcp", "action": "tool", "name": "fs", "tool": "write", "on": False}, got)
        self.assertIn({"cmd": "mcp", "action": "tools_all", "name": "fs", "on": True}, got)
        self.assertIn({"cmd": "service_set", "id": "jellyfin", "patch": {"url": "http://j:8096", "secret": "k"}}, got)
        self.assertIn({"cmd": "service_test", "id": "plex"}, got)
        self.assertIn({"cmd": "service_remove", "id": "homeassistant"}, got)
        self.assertIn({"cmd": "services"}, got)
        self.assertEqual(page.property("services")[0]["id"], "plex")
        self.assertEqual(page.property("serviceEvent")["message"], "Connected to Plexy.")

    def test_refresh_asks_again(self):
        s = self.scene()
        before = len(sent(s))
        s.find("page").refresh.emit()
        pump(0.05)
        self.assertEqual(len(sent(s)), before + 3)


class DaemonStructuredAdd(unittest.TestCase):
    def test_spec_add_is_read_by_the_daemon(self):
        import nimbusd
        self.assertIn('o.get("spec")', open(nimbusd.__file__, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
