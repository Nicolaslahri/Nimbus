"""The Windows side of the PC phone UI (windows/phone_ui.py), run offscreen on Linux: events in, cards and banner
shown, real mouse clicks out as {"cmd": "phone", ...} lines. Also checks the Linux shell and the Windows bar mount it."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"   # no real window, ever
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "windows"))

try:
    from PySide6.QtCore import QCoreApplication, QObject, QPointF, Qt
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import phone_ui
    HAVE = True
except ImportError:
    HAVE = False

QR = ["".join("1" if (x * y + x) % 3 == 0 else "0" for x in range(21)) for y in range(21)]


def ev(name, data):
    return json.dumps({"ev": name, "data": data})


def pump(seconds=0.25):
    end = time.time() + seconds
    while time.time() < end:
        QCoreApplication.processEvents()


@unittest.skipUnless(HAVE, "PySide6 (Quick, Test, Widgets) not installed")
class WindowsPhoneUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.ui = phone_ui.PhoneUI(Path(self.tmp.name) / "qml")
        self.assertTrue(self.ui.ok)
        self.cmds = []
        self.ui.command.connect(lambda line: self.cmds.append(json.loads(line)))

    def tearDown(self):
        self.ui.shutdown()

    def find(self, view, name):
        """An item by objectName through the visual tree (list delegates are not QObject children)."""
        def walk(it):
            if it.objectName() == name:
                return it
            for kid in it.childItems():
                r = walk(kid)
                if r is not None:
                    return r
            return None
        return walk(view.rootObject())

    def click(self, view, name):
        pump()
        item = self.find(view, name)
        self.assertIsNotNone(item, name)
        self.assertTrue(item.isVisible(), name + " visible")
        p = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
        QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, p)
        pump(0.1)

    def sent(self, what):
        return [c for c in self.cmds if c.get("cmd") == "phone" and c.get("what") == what]

    # ---------------------------------------------------------------- recognising events
    def test_only_phone_events_are_ours(self):
        self.assertTrue(phone_ui.is_phone_line('{"ev": "phone_devices", "data": {}}'))
        self.assertTrue(phone_ui.is_phone_line('{"ev":"phone_indicator","data":{}}'))
        self.assertFalse(phone_ui.is_phone_line('{"ev": "say", "data": "phone_devices"}'))
        self.assertFalse(phone_ui.is_phone_line('{"ev": "status", "data": "hi"}'))
        self.assertFalse(self.ui.on_line('{"ev": "status", "data": "hi"}'))
        self.assertFalse(self.ui.on_line("not json phone_"))
        self.assertFalse(self.ui.on_line('{"ev": "phone_unknown", "data": {}}'))
        self.assertFalse(self.cards_open())

    def cards_open(self):
        return self.ui.cards.isVisible()

    # ---------------------------------------------------------------- pairing card
    def test_nothing_shows_until_the_daemon_says_so(self):
        pump()
        self.assertFalse(self.ui.cards.isVisible())
        self.assertFalse(self.ui.banner.isVisible())

    def test_pair_card_waiting_then_cancel(self):
        self.assertTrue(self.ui.on_line(ev("phone_pair_card", {
            "id": "p1", "state": "waiting", "url": "https://pc.tail1.ts.net/p", "qr": QR, "server_fp": "a1b2c3d4e5f60718",
            "expires_in_s": 300, "total_s": 300})))
        pump()
        self.assertTrue(self.ui.cards.isVisible())
        self.assertEqual(self.ui.cards.width(), 640)
        self.assertGreater(self.ui.cards.height(), 200)
        self.click(self.ui.cards, "cancelButton")
        self.assertEqual(len(self.sent("pair_cancel")), 1)
        self.assertEqual(self.sent("pair_cancel")[0]["id"], "p1")
        pump()
        self.assertFalse(self.ui.cards.isVisible())             # it closes with the answer

    def test_pair_request_approve_by_click(self):
        self.ui.on_line(ev("phone_pair_card", {"id": "p2", "state": "request", "expires_in_s": 120,
                                               "device": {"name": "Pixel 8", "fingerprint": "9f3ac71e04d2b685"}}))
        pump()
        self.click(self.ui.cards, "approveButton")
        d = self.sent("pair_decision")
        self.assertEqual(len(d), 1)
        self.assertTrue(d[0]["approve"])
        self.assertEqual(d[0]["id"], "p2")

    def test_pair_request_deny_by_click(self):
        self.ui.on_line(ev("phone_pair_card", {"id": "p3", "state": "request", "expires_in_s": 120,
                                               "device": {"name": "Pixel 8", "fingerprint": "9f3ac71e04d2b685"}}))
        pump()
        self.click(self.ui.cards, "denyButton")
        d = self.sent("pair_decision")
        self.assertEqual(len(d), 1)
        self.assertFalse(d[0]["approve"])

    def test_closed_state_removes_the_card(self):
        self.ui.on_line(ev("phone_pair_card", {"id": "p4", "state": "waiting", "expires_in_s": 300}))
        pump()
        self.assertTrue(self.ui.cards.isVisible())
        self.ui.on_line(ev("phone_pair_card", {"id": "p4", "state": "closed"}))
        pump()
        self.assertFalse(self.ui.cards.isVisible())

    # ---------------------------------------------------------------- Phone access card
    def devices(self, **kw):
        d = {"enabled": True, "allow_lan": False, "push": False, "screen_view": False, "max_devices": 5, "listening": "127.0.0.1:8443",
             "devices": [{"id": "a", "name": "Pixel 8", "platform": "Android", "last_seen": time.time() - 30, "online": True}]}
        d.update(kw)
        return d

    def test_phone_access_card_opens_from_the_tray_and_refreshes(self):
        self.ui.on_line(ev("phone_devices", self.devices()))
        pump()
        self.assertFalse(self.ui.cards.isVisible())            # state alone does not pop anything up
        self.ui.open()
        pump()
        self.assertTrue(self.ui.cards.isVisible())
        self.assertEqual(len(self.sent("refresh")), 1)

    def test_revoke_and_revoke_all_take_two_clicks(self):
        self.ui.on_line(ev("phone_devices", self.devices()))
        self.ui.open()
        pump()
        self.click(self.ui.cards, "revokeButton")
        self.assertEqual(self.sent("revoke"), [])
        self.click(self.ui.cards, "revokeButton")
        self.assertEqual([c["id"] for c in self.sent("revoke")], ["a"])
        self.click(self.ui.cards, "revokeAllButton")
        self.assertEqual(self.sent("revoke_all"), [])
        self.click(self.ui.cards, "revokeAllButton")
        self.assertEqual(len(self.sent("revoke_all")), 1)

    def test_switch_and_pair_button(self):
        self.ui.on_line(ev("phone_devices", self.devices(enabled=False, devices=[])))
        self.ui.open()
        pump()
        item = self.ui.cards.rootObject().findChild(QQuickItem, "prefEnabled")
        p = item.mapToScene(QPointF(item.width() - 20, item.height() / 2)).toPoint()
        QTest.mouseClick(self.ui.cards, Qt.LeftButton, Qt.NoModifier, p)
        pump(0.1)
        s = self.sent("setting")
        self.assertEqual((s[0]["key"], s[0]["value"]), ("enabled", True))
        self.ui.on_line(ev("phone_devices", self.devices(devices=[])))
        pump()
        self.click(self.ui.cards, "pairButton")
        self.assertEqual(len(self.sent("pair_start")), 1)

    def test_pairing_replaces_the_devices_card(self):
        self.ui.on_line(ev("phone_devices", self.devices()))
        self.ui.open()
        pump()
        self.ui.on_line(ev("phone_pair_card", {"id": "p5", "state": "waiting", "expires_in_s": 300}))
        pump()
        self.assertFalse(self.ui.get("showPhone"))
        self.assertFalse(self.find(self.ui.cards, "pairButton").isVisible())
        self.assertTrue(self.find(self.ui.cards, "cancelButton").isVisible())

    # ---------------------------------------------------------------- screen banner
    def test_banner_shows_while_streaming_and_stop_sends(self):
        self.ui.on_line(ev("phone_indicator", {"active": True, "device": "Pixel 8", "since_ms": int(time.time() * 1000)}))
        pump()
        self.assertTrue(self.ui.banner.isVisible())
        self.assertGreater(self.ui.banner.width(), 200)
        self.click(self.ui.banner, "stopButton")
        self.assertEqual(len(self.sent("stop_screen")), 1)
        self.assertTrue(self.ui.banner.isVisible())            # only the daemon ending the stream hides it

    def test_banner_goes_when_the_stream_ends(self):
        self.ui.on_line(ev("phone_indicator", {"active": True, "device": "Pixel 8"}))
        pump()
        self.assertTrue(self.ui.banner.isVisible())
        self.ui.on_line(ev("phone_indicator", {"active": False}))
        pump()
        self.assertFalse(self.ui.banner.isVisible())

    def test_banner_fails_closed_with_the_daemon(self):
        self.ui.on_line(ev("phone_indicator", {"active": True, "device": "Pixel 8"}))
        self.ui.on_line(ev("phone_pair_card", {"id": "p6", "state": "waiting", "expires_in_s": 300}))
        pump()
        self.assertTrue(self.ui.banner.isVisible())
        self.ui.reset()
        pump()
        self.assertFalse(self.ui.banner.isVisible())
        self.assertFalse(self.ui.cards.isVisible())

    def test_banner_never_takes_focus_or_is_capturable_as_a_card(self):
        self.assertTrue(self.ui.banner.flags() & Qt.WindowDoesNotAcceptFocus)
        self.assertTrue(self.ui.banner.flags() & Qt.WindowStaysOnTopHint)
        self.assertTrue(self.ui.cards.flags() & Qt.WindowStaysOnTopHint)


class Mounts(unittest.TestCase):
    """The shell and the Windows bar must wire the same three events, and the banner must have no way out but Stop."""

    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_linux_shell_mounts_all_three(self):
        s = self.read("shell/shell.qml")
        for needle in ('o.ev === "phone_pair_card"', 'o.ev === "phone_devices"', 'o.ev === "phone_indicator"',
                       "PhonePairCard {", "PhoneDevices {", "PhoneIndicator {", 'cmd: "phone"', "phoneReset()"):
            self.assertIn(needle, s)
        # the daemon exiting clears the banner (fail closed)
        self.assertIn("root.phoneReset()", s.split("onExited: (code, status) => {", 2)[2].split("}", 1)[0])

    def test_windows_bar_mounts_phone_ui(self):
        s = self.read("windows/bar.py")
        for needle in ("import phone_ui", "phone_ui.PhoneUI()", "phone.command.connect(bridge.send)",
                       "bridge.client.connect(phone.on_line)", "bridge.died.connect(phone.reset)"):
            self.assertIn(needle, s)

    def test_banner_has_only_stop(self):
        s = self.read("shell/PhoneIndicator.qml")
        self.assertNotIn("Keys.on", s)
        self.assertEqual(s.count("NimbusButton {"), 1)
        self.assertIn('phoneCmd("stop_screen"', s)

    def test_pair_card_never_approves_by_default(self):
        s = self.read("shell/PhonePairCard.qml")
        self.assertNotIn("Keys.onReturnPressed", s)
        self.assertNotIn("Keys.onEnterPressed", s)
        self.assertEqual(s.count("answer(true)"), 1)

    def test_components_use_the_shared_palette_only(self):
        for name in ("PhonePairCard", "PhoneDevices", "PhoneIndicator"):
            s = self.read(f"shell/{name}.qml")
            self.assertIn("ui.sans", s)
            self.assertNotIn('font.family: "Segoe', s)
            self.assertNotIn("Qt.application", s)


if __name__ == "__main__":
    unittest.main()
