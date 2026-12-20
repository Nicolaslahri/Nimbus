"""Review pause on the Windows host: windows/bar.qml mounts ReviewPill, windows/overlay.qml mounts ReviewBadge.

Everything renders offscreen (software Qt Quick) against a mock `bridge`; nothing starts nimbusd, the voice
process, a real window or a real cursor, and nothing is sent anywhere. The shared pill/badge come from
shell/ReviewPill.qml and shell/ReviewBadge.qml (builder ui-linux). While those files are not in the tree yet, small
stubs with the same property contract (`ui.review`, `ui.reviewAnswer`) are dropped into a temporary copy, so this
suite tests the HOST wiring either way.
Run: QT_QPA_PLATFORM=offscreen python -m unittest tests.test_review_ui_windows
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"          # never open a real window
os.environ.pop("QT_QPA_PLATFORMTHEME", None)
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ["QT_SCALE_FACTOR"] = "1"

from PySide6.QtCore import QMetaObject, QObject, QPointF, Qt, QUrl, Property, Signal, Slot, Q_ARG   # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter                                                         # noqa: E402
from PySide6.QtQuick import QQuickItem, QQuickView                                                 # noqa: E402
from PySide6.QtTest import QTest                                                                  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REAL_PILL = (ROOT / "shell" / "ReviewPill.qml").exists() and (ROOT / "shell" / "ReviewBadge.qml").exists()

STUB_PILL = """import QtQuick
import QtQuick.Layouts
Rectangle {
    id: pill
    required property var ui
    Layout.fillWidth: true
    implicitHeight: 72
    radius: 22
    color: "#181a2b"; border.color: Qt.alpha(ui.cyan, 0.28)
    visible: ui.review !== null
    Text { x: 80; y: 14; color: ui.ink; text: pill.ui.review ? pill.ui.review.label : "" }
    NimbusButton { ui: pill.ui; x: 380; y: 18; selected: true; accent: pill.ui.danger; text: "Cancel  ·  Esc"; onClicked: pill.ui.reviewAnswer("cancel") }
    NimbusButton { ui: pill.ui; x: 520; y: 18; primary: true; text: "Send now"; onClicked: pill.ui.reviewAnswer("now") }
}
"""
STUB_BADGE = """import QtQuick
Rectangle {
    id: badge
    required property var ui
    readonly property var r: ui.review ? ui.review.rect : null
    visible: r !== null
    width: 38; height: 38; radius: 19
    x: r ? r[0] + r[2] + 12 : 0
    y: r ? r[1] + r[3] / 2 - 19 : 0
    color: "#f515182a"; border.color: Qt.alpha(ui.cyan, 0.55)
}
"""

_app = None
_bar_mod = None


def app():
    global _app
    if _app is None:
        _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    return _app


def bar_module():
    """windows/bar.py as a module (it only imports PySide6; main() is not called)."""
    global _bar_mod
    if _bar_mod is None:
        spec = importlib.util.spec_from_file_location("nimbus_windows_bar", ROOT / "windows" / "bar.py")
        _bar_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_bar_mod)
    return _bar_mod


def mirror(tmp: Path) -> Path:
    """A throw-away copy of the repo's QML (shell/ and windows/*.qml), plus stubs for what is not written yet."""
    root = tmp / "repo"
    shutil.copytree(ROOT / "shell", root / "shell", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "windows").mkdir()
    for f in (ROOT / "windows").glob("*.qml"):
        shutil.copy(f, root / "windows" / f.name)
    if not (root / "shell" / "ReviewPill.qml").exists():
        (root / "shell" / "ReviewPill.qml").write_text(STUB_PILL, encoding="utf-8")
    if not (root / "shell" / "ReviewBadge.qml").exists():
        (root / "shell" / "ReviewBadge.qml").write_text(STUB_BADGE, encoding="utf-8")
    return root


sys.path.insert(0, str(ROOT))
from tests.win_bloom_harness import MockBridge      # noqa: E402  the bar's bridge, with the bloom slots (screenInfo, setMask, ...)


class MockOverlayScreen(QObject):
    """What overlay.qml sees as `ov`: one monitor at desktop x 1000..2000, y 0..800 (physical), DPR 2."""

    def __init__(self, left=1000, top=0, right=2000, bottom=800, dpr=2.0):
        super().__init__()
        self.rect, self._dpr = (left, top, right, bottom), dpr
        self.active = []

    dpr = Property(float, lambda self: self._dpr, constant=True)

    @Slot(float, float, result="QVariantMap")
    def local(self, x, y):
        l, t, r, b = self.rect
        return {"x": (x - l) / self._dpr, "y": (y - t) / self._dpr, "on": l <= x < r and t <= y < b}

    @Slot(bool)
    def setActive(self, on):
        self.active.append(on)


def plain(v):
    """A QML var read from Python comes as a QJSValue; make it plain dict/list/number."""
    return v.toVariant() if hasattr(v, "toVariant") else v


def spin(ms=50):
    end = time.time() + ms / 1000
    while time.time() < end:
        app().processEvents()
        QTest.qWait(5)


def descendants(item):
    out = []
    for c in item.childItems():
        out.append(c)
        out.extend(descendants(c))
    return out


def find_text(root_item, text):
    """The visible item carrying `text` (a NimbusButton, or a label of the stage's pill)."""
    for it in descendants(root_item):
        if it.property("text") == text and it.property("visible") and it.property("width") > 0:
            return it
    return None


def click(view, item):
    p = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, p)
    spin(30)


def click_button(item):
    """The cards window is a window of its own (not the view), so press the button by its signal."""
    assert QMetaObject.invokeMethod(item, "clicked", Qt.DirectConnection)
    spin(30)


def call(root, name, *args):
    """Call a QML function on the root item by name."""
    ok = QMetaObject.invokeMethod(root, name, Qt.DirectConnection, *[Q_ARG("QVariant", a) for a in args])
    assert ok, f"no QML function {name}"


class BarHost(unittest.TestCase):
    """bar.qml loaded the way bar.py does: through build_qml, with the shared QML copied beside it."""

    @classmethod
    def setUpClass(cls):
        app()
        cls.tmp = Path(tempfile.mkdtemp(prefix="nimbus-review-win-"))
        cls.repo = mirror(cls.tmp)
        mod = bar_module()
        saved = mod.ROOT
        mod.ROOT = cls.repo
        try:
            cls.qml = mod.build_qml(cls.tmp / "qml")
        finally:
            mod.ROOT = saved

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.bridge = MockBridge()
        self.view = QQuickView()
        self.view.rootContext().setContextProperty("bridge", self.bridge)
        self.view.setSource(QUrl.fromLocalFile(str(self.qml)))
        self.assertEqual([e.toString() for e in self.view.errors()], [])
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.resize(1280, 680)
        self.view.show()
        self.root = self.view.rootObject()
        self.root.setProperty("loadingModel", False)      # "Getting ready" would be the beat otherwise
        self.root.setProperty("lstate", "listening")
        spin(80)
        self.bridge.sent.clear()

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()
        spin(10)

    def prop(self, name):
        return plain(self.root.property(name))

    def start_review(self, **kw):
        d = {"id": "r1", "category": "email", "label": "Sending to Rahul…", "short": "Send now", "seconds": 5,
             "t0_ms": int(time.time() * 1000), "kind": "pixel", "rect": [100, 200, 90, 30], "pointer": [145, 215],
             "can_mouse_cancel": True, "instant_hint": False}
        d.update(kw)
        self.bridge.feed("status", "Working…")
        self.bridge.feed("review", d)
        spin(60)
        return d

    def stage(self):
        return self.root.findChild(QObject, "stage")

    def pill(self):
        """The stage's pill: where the review pause's text and buttons are drawn."""
        return self.stage().property("pillItem")

    # -- packaging
    def test_copy_list_has_the_pill_and_badge(self):
        # the stage draws the pause (a beat of the strand pill); the on-target badge belongs to the overlay window
        names = {p.name for p in self.qml.parent.iterdir()}
        self.assertIn("WinBloomHost.qml", names)
        self.assertIn("bloom", names)
        self.assertIsNotNone(self.pill())

    # -- event handling
    def test_review_event_sets_state_and_shows_pill(self):
        self.assertEqual(plain(self.stage().property("beatId")), "resting")
        self.start_review()
        r = self.prop("review")
        self.assertEqual(r["id"], "r1")
        self.assertEqual(r["label"], "Sending to Rahul…")
        self.assertEqual(r["category"], "email")
        self.assertEqual(r["short"], "Send now")
        self.assertEqual(r["seconds"], 5)
        self.assertEqual(r["kind"], "pixel")
        self.assertEqual(list(r["rect"]), [100, 200, 90, 30])
        self.assertEqual(list(r["pointer"]), [145, 215])
        self.assertTrue(r["canMouseCancel"])
        self.assertFalse(self.prop("expanded"))         # the big orb stays alone: the pill shows beside it
        spin(200)
        self.assertEqual(plain(self.stage().property("beatId")), "review-pause")      # the stage's pill, beside the orb
        self.assertFalse(self.prop("showResults"))      # result card and tray step aside, like confirm

    def test_seconds_are_clamped_and_clock_skew_falls_back_to_arrival(self):
        self.start_review(seconds=99, t0_ms=1)
        r = self.prop("review")
        self.assertEqual(r["seconds"], 10)
        self.assertLess(abs(r["t0"] - time.time() * 1000), 3000)
        self.start_review(id="r2", seconds=-3, kind="keyboard", rect=None, pointer=None)
        r = self.prop("review")
        self.assertEqual(r["seconds"], 0)
        self.assertIsNone(r["rect"])
        self.assertIsNone(r["pointer"])
        self.assertEqual(r["kind"], "keyboard")

    def test_server_clock_is_kept_when_close(self):
        t0 = int(time.time() * 1000) - 700
        self.start_review(t0_ms=t0)
        self.assertEqual(int(self.prop("review")["t0"]), t0)

    def test_event_without_id_is_ignored(self):
        self.bridge.feed("review", {"label": "x", "seconds": 5})
        spin(30)
        self.assertIsNone(self.prop("review"))

    def test_end_fired_and_instant_clear_quietly(self):
        for outcome in ("fired", "instant"):
            self.start_review()
            self.bridge.feed("review_end", {"id": "r1", "outcome": outcome, "source": "timeout"})
            spin(30)
            self.assertEqual(self.prop("review")["ended"], outcome)    # the pill plays its ending (check, then fade)
            self.assertFalse(self.prop("reviewLive"))
            self.assertTrue(self.prop("showResults"))
            spin(500)
            self.assertIsNone(self.prop("review"))
            self.assertEqual(self.prop("sayText"), "")
            self.assertEqual(self.prop("errorText"), "")

    def test_end_cancelled_shows_the_receipt(self):
        self.start_review()
        self.bridge.feed("review_end", {"id": "r1", "outcome": "cancelled", "source": "voice"})
        spin(30)
        self.assertEqual(self.prop("review")["ended"], "cancelled")
        spin(500)
        self.assertIsNone(self.prop("review"))
        self.assertEqual(self.prop("sayText"), "Cancelled")     # TaskTray shows this exact word as a receipt header
        self.assertTrue(self.prop("trayShown"))

    def test_end_target_lost_says_what_happened(self):
        self.start_review()
        self.bridge.feed("review_end", {"id": "r1", "outcome": "target_lost", "source": "target_changed"})
        spin(30)
        self.assertEqual(self.prop("errorText"), "The button moved, so I stopped.")

    def test_end_for_another_id_does_not_clear(self):
        self.start_review()
        self.bridge.feed("review_end", {"id": "other", "outcome": "cancelled", "source": "esc"})
        spin(30)
        self.assertIsNotNone(self.prop("review"))

    def test_exit_event_clears_a_pause_that_never_ended(self):
        self.start_review()
        self.bridge.feed("exit", {"ok": False, "error": ""})
        spin(30)
        self.assertIsNone(self.prop("review"))

    def test_guard_timer_covers_the_pause_plus_four_seconds(self):
        guard = self.root.findChild(QObject, "reviewGuard")
        self.assertIsNotNone(guard)
        self.start_review(seconds=0)
        self.assertEqual(guard.property("interval"), 4000)
        self.start_review(id="r3", seconds=3)
        self.assertEqual(guard.property("interval"), 7000)
        self.assertTrue(guard.property("running"))
        self.bridge.feed("review_end", {"id": "r3", "outcome": "fired", "source": "timeout"})
        spin(30)
        self.assertFalse(guard.property("running"))        # the end arrived, the guard is not needed

    # -- answers
    def test_answer_cancel_and_now_write_the_command(self):
        self.start_review()
        call(self.root, "reviewAnswer", "cancel")
        call(self.root, "reviewAnswer", "now")
        self.assertEqual(self.bridge.sent, [{"cmd": "review", "id": "r1", "do": "cancel"},
                                            {"cmd": "review", "id": "r1", "do": "now"}])

    def test_answer_without_a_pause_sends_nothing(self):
        call(self.root, "reviewAnswer", "now")
        self.assertEqual(self.bridge.sent, [])

    def test_buttons_click_through_to_the_daemon(self):
        self.start_review()
        spin(500)
        cancel = find_text(self.pill(), "Cancel")
        now = find_text(self.pill(), "Send now")
        self.assertIsNotNone(cancel)
        self.assertIsNotNone(now)
        click(self.view, cancel)
        self.assertEqual(self.bridge.sent[-1], {"cmd": "review", "id": "r1", "do": "cancel"})
        self.bridge.feed("review_end", {"id": "r1", "outcome": "cancelled", "source": "button"})
        spin(550)
        self.start_review(id="r2")
        spin(500)
        now = find_text(self.pill(), "Send now")
        click(self.view, now)
        self.assertEqual(self.bridge.sent[-1], {"cmd": "review", "id": "r2", "do": "now"})

    def test_one_esc_cancels_the_pause_not_the_task(self):
        self.start_review()
        call(self.root, "pressEsc")
        self.assertEqual(self.bridge.sent, [{"cmd": "review", "id": "r1", "do": "cancel"}])
        # once the pause has ended an Esc is no longer a review cancel
        self.bridge.feed("review_end", {"id": "r1", "outcome": "cancelled", "source": "esc"})
        spin(30)
        self.bridge.sent.clear()
        call(self.root, "pressEsc")
        self.assertNotIn("review", [m.get("cmd") for m in self.bridge.sent])

    def test_a_new_pause_replaces_one_that_is_still_fading(self):
        self.start_review()
        self.bridge.feed("review_end", {"id": "r1", "outcome": "fired", "source": "timeout"})
        spin(30)
        self.start_review(id="r2", label="Posting…")
        spin(600)                                          # the old clear timer must not take the new pause down
        self.assertEqual(self.prop("review")["id"], "r2")
        self.assertTrue(self.prop("reviewLive"))

    def test_esc_without_a_pause_is_the_old_stop(self):
        self.root.setProperty("busy", True)
        spin(20)
        call(self.root, "pressEsc")
        self.assertEqual(self.bridge.sent, [{"cmd": "esc"}])

    # -- mask (click-through everywhere except visible rectangles)
    def test_pill_is_in_the_mask_while_up(self):
        self.start_review()
        spin(300)
        rects = self.bridge.masks[-1]
        box = self.pill().property("hitBox")
        p = box.mapToItem(self.root, QPointF(0, 0))
        want = [round(p.x()), round(p.y()), round(box.width()), round(box.height())]
        near = [r for r in rects if len(r) == 4 and all(abs(a - b) <= 2 for a, b in zip(r, want))]
        self.assertTrue(near, (want, rects))                 # the pill takes clicks: the buttons are in it
        self.bridge.feed("review_end", {"id": "r1", "outcome": "fired", "source": "timeout"})
        spin(900)
        self.assertNotIn(want, self.bridge.masks[-1])

    # -- settings
    def test_review_settings_event_is_cleaned(self):
        self.bridge.feed("review_settings", {"enabled": False, "seconds": 99,
                                             "categories": {"email": False, "post": "yes"}, "hover": False, "learn": 0})
        spin(30)
        s = self.prop("reviewSettings")
        self.assertFalse(s["enabled"])
        self.assertEqual(s["seconds"], 10)
        self.assertFalse(s["categories"]["email"])
        self.assertTrue(s["categories"]["post"])          # a non-bool is treated as the default (on)
        self.assertFalse(s["hover"])
        self.assertTrue(s["learn"])

    def test_set_review_settings_is_optimistic_and_sends_the_patch(self):
        call(self.root, "setReviewSettings", {"seconds": 3})
        self.assertEqual(self.prop("reviewSettings")["seconds"], 3)
        self.assertEqual(self.bridge.sent[-1], {"cmd": "review_settings", "settings": {"seconds": 3}})
        call(self.root, "setReviewSettings", {"enabled": False})
        self.assertFalse(self.prop("reviewSettings")["enabled"])
        self.assertEqual(self.prop("reviewSettings")["seconds"], 3)    # the rest is kept

    def test_forget_asks_the_daemon(self):
        call(self.root, "forgetReviewLearning")
        self.assertEqual(self.bridge.sent[-1], {"cmd": "review_settings", "settings": {"forget": True}})

    # -- learning offer
    def run_act(self, name):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC
        beat = plain(self.stage().property("beat"))
        a = [x for x in beat["acts"] if x["t"] == name][0]
        QMetaObject.invokeMethod(self.stage(), "runAct", QtC.DirectConnection, Q_ARG("QVariant", a))
        spin(60)

    def test_suggestion_is_a_permission_pill_and_both_answers(self):
        self.root.setProperty("expanded", True)
        self.bridge.feed("review_suggest", {"id": "s1", "category": "email",
                                            "text": "You usually skip the pause for emails. Shorten to 2 s?", "seconds": 2})
        spin(60)
        self.assertEqual(plain(self.stage().property("beatId")), "permission")
        self.assertIsNone(self.root.findChild(QQuickItem, "suggestCard"), "no corner card")
        self.run_act("Shorten")
        self.assertEqual(self.bridge.sent[-1], {"cmd": "review_suggest_answer", "id": "s1", "accept": True})
        self.assertIsNone(self.prop("reviewSuggest"))
        self.bridge.feed("review_suggest", {"id": "s2", "category": "message",
                                            "text": "Turn the pause off for messages?", "seconds": 0})
        spin(60)
        self.run_act("No thanks")
        self.assertEqual(self.bridge.sent[-1], {"cmd": "review_suggest_answer", "id": "s2", "accept": False})

    def test_suggestion_waits_while_a_pause_runs(self):
        self.root.setProperty("expanded", True)
        self.bridge.feed("review_suggest", {"id": "s1", "category": "email", "text": "Shorten to 2 s?", "seconds": 2})
        self.start_review()
        self.assertEqual(plain(self.stage().property("beatId")), "review-pause")

    # -- looks
    def test_render_pill_in_the_bar(self):
        self.view.setColor(QColor("#0d0e16"))               # stand-in wallpaper (the real window is transparent)
        self.start_review()
        spin(500)
        img = self.view.grabWindow()
        self.assertFalse(img.isNull())
        out = (ROOT / "docs" / "img" / "ui" / "review-pill-windows.png") if REAL_PILL else (self.tmp / "review-pill-windows.png")
        out.parent.mkdir(parents=True, exist_ok=True)
        pill = self.pill().property("hitBox")
        top = int(pill.mapToScene(QPointF(0, 0)).y())
        inside = img.pixelColor(int(pill.mapToScene(QPointF(pill.width() / 2, 12)).x()), top + 12)
        empty = img.pixelColor(5, 5)
        self.assertNotEqual(inside.name(), empty.name())      # the card is drawn over the backdrop
        self.assertTrue(img.copy(0, max(0, top - 30), img.width(), img.height() - max(0, top - 30)).save(str(out)))


class OverlayHost(unittest.TestCase):
    """overlay.qml: the badge shows on the monitor that holds the button, only while a pause runs."""

    @classmethod
    def setUpClass(cls):
        app()
        cls.tmp = Path(tempfile.mkdtemp(prefix="nimbus-review-ov-"))
        cls.repo = mirror(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def make(self, screen=None):
        self.bridge = MockBridge()
        self.ov = screen or MockOverlayScreen()
        self.view = QQuickView()
        ctx = self.view.rootContext()
        ctx.setContextProperty("bridge", self.bridge)
        ctx.setContextProperty("ov", self.ov)
        self.view.setSource(QUrl.fromLocalFile(str(self.repo / "windows" / "overlay.qml")))
        self.assertEqual([e.toString() for e in self.view.errors()], [])
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.resize(1000, 400)
        self.view.show()
        self.root = self.view.rootObject()
        spin(50)

    def tearDown(self):
        if getattr(self, "view", None):
            self.view.close()
            spin(10)

    def review(self, **kw):
        d = {"id": "r1", "category": "post", "label": "Posting…", "short": "Post now", "seconds": 5,
             "t0_ms": int(time.time() * 1000), "kind": "pixel", "rect": [1400, 300, 160, 60], "pointer": [1480, 330]}
        d.update(kw)
        self.bridge.feed("review", d)
        spin(40)

    def test_badge_appears_with_local_coordinates(self):
        self.make()
        self.assertFalse(self.root.property("badgeOn"))
        self.review()
        self.assertTrue(self.root.property("badgeOn"))
        r = plain(self.root.property("review"))
        # desktop (1400,300) on a monitor at x=1000 with DPR 2 is (200,150) here; the size scales too
        self.assertEqual([round(v) for v in r["rect"]], [200, 150, 80, 30])
        self.assertEqual(r["id"], "r1")
        self.assertEqual(r["seconds"], 5)
        self.assertIn(True, self.ov.active)               # the click-through window comes up for the badge

    def test_other_monitor_draws_nothing(self):
        self.make(MockOverlayScreen(left=0, top=0, right=1000, bottom=800))
        self.review(rect=[1400, 300, 160, 60])
        self.assertFalse(self.root.property("badgeOn"))
        self.assertNotIn(True, self.ov.active)

    def test_keyboard_pause_has_no_rect_and_no_badge(self):
        self.make()
        self.review(kind="keyboard", rect=None, pointer=None)
        self.assertFalse(self.root.property("badgeOn"))
        self.assertNotIn(True, self.ov.active)

    def test_end_and_exit_take_the_badge_down(self):
        self.make()
        self.review()
        self.bridge.feed("review_end", {"id": "r1", "outcome": "cancelled", "source": "esc"})
        spin(30)
        self.assertFalse(self.root.property("badgeOn"))
        self.assertEqual(self.ov.active[-1], False)
        self.review(id="r2")
        self.assertTrue(self.root.property("badgeOn"))
        self.bridge.feed("exit", {"ok": True})
        spin(30)
        self.assertFalse(self.root.property("badgeOn"))

    def test_end_for_another_id_keeps_the_badge(self):
        self.make()
        self.review()
        self.bridge.feed("review_end", {"id": "zzz", "outcome": "fired", "source": "timeout"})
        spin(30)
        self.assertTrue(self.root.property("badgeOn"))

    def test_window_size_is_given_for_the_flip(self):
        self.make()
        self.review()
        r = plain(self.root.property("review"))
        self.assertEqual(r["screenWidth"], 1000)
        self.assertEqual(r["screenHeight"], 400)

    def test_pointer_still_works(self):
        self.make()
        self.bridge.feed("step", {"id": "1", "label": "Click Send", "icon": "ads_click", "points": [[1100, 100]]})
        spin(40)
        self.assertTrue(self.root.property("pointerShown"))
        self.assertTrue(self.root.property("active"))


class Sources(unittest.TestCase):
    def test_bar_py_copies_the_review_files(self):
        # build_qml copies every top-level shell file (except shell.qml), so the review files must land beside bar.qml
        import tempfile
        sys.path.insert(0, str(ROOT / "windows"))
        import bar as winbar
        with tempfile.TemporaryDirectory() as d:
            winbar.build_qml(Path(d))
            self.assertTrue((Path(d) / "ReviewPill.qml").exists())
            self.assertTrue((Path(d) / "ReviewBadge.qml").exists())
        src = (ROOT / "windows" / "bar.py").read_text(encoding="utf-8")
        self.assertIn("shared_components()", src)   # every shell/*.qml that does not need Quickshell is copied
        for name in ("ReviewPill.qml", "ReviewBadge.qml"):
            f = ROOT / "shell" / name
            self.assertTrue(f.exists())
            self.assertNotIn("import Quickshell", f.read_text(encoding="utf-8"))

    def test_bar_qml_gives_the_pill_and_the_suggestion_a_place(self):
        src = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
        self.assertIn("BloomStage {", src)                 # the stage draws the pause and reports its own click area
        self.assertNotIn("suggestCard", src)               # the learning offer is the orb's Permission pill now (BloomBeats.js)

    def test_overlay_mounts_the_badge(self):
        src = (ROOT / "windows" / "overlay.qml").read_text(encoding="utf-8")
        self.assertIn("Nimbus.ReviewBadge", src)


if __name__ == "__main__":
    unittest.main()
