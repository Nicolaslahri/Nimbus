import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402
"""r31-design-3: the daemon data behind the design's Setup / Modes / Notices / Cards states (the beats are in tests/morph/*.test.js)."""
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import clipthat
import dictation
import focus
import homeassistant as ha
import journal
import meeting_capture
import notifications
import premiere_panel
import timeline
import updater
import webwatch

ROOT = Path(__file__).resolve().parent.parent


class DictationApp(unittest.TestCase):
    def test_display_names(self):
        self.assertEqual(dictation.app_display({"class": "org.gnome.Gedit"}), "Notes")
        self.assertEqual(dictation.app_display({"class": "Notepad.exe"}), "Notepad")
        self.assertEqual(dictation.app_display({"class": "kitty"}), "Kitty")
        self.assertEqual(dictation.app_display({"class": "org.kde.dolphin"}), "Dolphin")
        self.assertEqual(dictation.app_display(None), "")

    def test_the_start_event_already_names_the_app(self):
        events = []

        class T:
            def available(self): return True
        d = dictation.Dictation(typer=T(), window=lambda: {"class": "org.gnome.Gedit", "title": "x"}, emit=lambda ev, data: events.append((ev, data)))
        d.start()
        self.assertEqual(events[0][0], "dictation")
        self.assertTrue(events[0][1]["active"])
        self.assertEqual(events[0][1]["app"], "Notes")


class FocusHeld(unittest.TestCase):
    def test_ring_carries_seconds_and_held_count(self):
        t = [1_800_000_000.0]
        events = []
        with tempfile.TemporaryDirectory() as d:
            fo = focus.Focus(d, focus.Hooks(clock=lambda: t[0], emit=lambda ev, data: events.append((ev, data)),
                                            held_since=lambda ts: 3 if ts == 1_800_000_000.0 else 0), start_thread=False)
            fo.start(25 * 60, "")
            t[0] += 25 * 60 + 1
            fo.tick()
        ring = next(d for ev, d in events if ev == "card" and d.get("type") == "ring")
        self.assertEqual(ring["held"], 3)
        self.assertEqual(ring["secs"], 1500)

    def test_held_since_counts_held_notes_only(self):
        c = notifications.Center.__new__(notifications.Center)
        now = time.time()
        notes = [{"ts": now, "held": "do not disturb"}, {"ts": now, "held": "muted app"}, {"ts": now, "held": ""}, {"ts": now - 500, "held": "focus"}]
        c.since = lambda ts: [n for n in notes if n["ts"] >= ts]
        with mock.patch.object(notifications, "center", lambda: c):
            self.assertEqual(notifications.held_since(now - 10), 1)
            self.assertEqual(notifications.held_since(now - 1000), 2)


class MeetingAndVoice(unittest.TestCase):
    def test_saved_card_has_the_duration(self):
        m = meeting_capture.Manager.__new__(meeting_capture.Manager)
        m.session = None
        card = m.card({"lines": 212, "bookmarks": 6, "seconds": 2280.4, "folder": "/h/m/sync", "complete": True})
        self.assertEqual(card["seconds"], 2280)
        self.assertEqual(card["lines"], 212)

    def test_enroll_prompts_a_sentence_to_read(self):
        from voice.listening.pipeline import Pipeline
        self.assertEqual(len(Pipeline.ENROLL_SENTENCES), Pipeline.ENROLL_NEED)
        self.assertEqual(Pipeline.ENROLL_SENTENCES[0], "The harbour lights came on at dusk.")


class Journal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(journal, "PATH", os.path.join(self.tmp.name, "journal.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_change_event_for_a_batch_of_moves(self):
        with journal.task("tidy") as tid:
            for i in range(12):
                journal.record("move", {"src": f"/d/f{i}", "dst": f"/d/Archive/f{i}"}, f"Moved f{i}")
        ev = journal.change_event(tid)
        self.assertEqual(ev["summary"], "Moved 12 files to Archive")
        self.assertEqual(ev["undo_id"], "task:" + tid)
        self.assertFalse(ev["dry"])

    def test_one_change_says_what_it_was_and_none_says_nothing(self):
        with journal.task("one") as tid:
            journal.record("rename", {"src": "/d/a", "dst": "/d/b"}, "Renamed a to b")
        self.assertEqual(journal.change_event(tid)["summary"], "Renamed a to b")
        self.assertIsNone(journal.change_event("nope"))
        with journal.task("empty") as t2:
            pass
        self.assertIsNone(journal.change_event(t2))


class Updater(unittest.TestCase):
    def test_notes_url(self):
        self.assertEqual(updater.notes_url("a1b2c3d4e5f6a7b8"), "https://github.com/Nicolaslahri/Nimbus/commits/a1b2c3d4e5f6a7b8")
        self.assertEqual(updater.notes_url("0.9.4"), "")                                   # not a commit id
        self.assertEqual(updater.notes_url("abcdef1", {"update_repo": "../../x"}), "")     # not a plain owner/name
        self.assertEqual(updater.notes_url("abcdef1", {"update_repo": "me/fork"}), "https://github.com/me/fork/commits/abcdef1")


class Timeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tl = timeline.Timeline(os.path.join(self.tmp.name, "d"), os.path.join(self.tmp.name, "c"), clock=lambda: 1_800_000_000.0,
                                    grab=lambda: None, window=lambda: ("x", "y"), reader=lambda i: "")
        self.ids = [self.tl.add("excel", f"t{i}", f"text {i}") for i in range(4)]

    def test_delete_only_the_picked_moments(self):
        self.assertEqual(self.tl.count_ids(self.ids[:3]), 3)
        self.assertEqual(self.tl.delete_ids(self.ids[:3] + ["x", None, 9999]), 3)
        self.assertEqual(self.tl.count(), 1)
        self.assertEqual(self.tl.delete_ids([]), 0)

    def test_ask_then_delete_through_the_card_buttons(self):
        out = []
        emit = lambda ev, d: out.append((ev, d))  # noqa: E731
        self.assertTrue(timeline.card_action("timeline_ask_delete", self.ids[:3], emit, self.tl))
        confirm = out[0][1]
        self.assertEqual((confirm["type"], confirm["count"], confirm["ids"]), ("timeline_confirm", 3, self.ids[:3]))
        self.assertEqual(self.tl.count(), 4, "asking deletes nothing")
        timeline.card_action("timeline_purge", confirm["ids"], emit, self.tl)
        self.assertEqual(self.tl.count(), 1)

    def test_purge_without_ids_still_deletes_everything(self):
        timeline.card_action("timeline_purge", None, lambda *a: None, self.tl)
        self.assertEqual(self.tl.count(), 0)


class Cards(unittest.TestCase):
    def test_clip_card_has_size_and_height(self):
        with tempfile.NamedTemporaryFile(suffix=".mkv") as f:
            f.write(b"x" * 2048)
            f.flush()
            with mock.patch.object(clipthat, "probe_height", lambda p: 1080):
                c = clipthat.card_for({"path": f.name, "seconds": 30})
        self.assertEqual((c["bytes"], c["height"]), (2048, 1080))

    def test_week_change(self):
        now = 1_800_000_000.0
        h = [{"at": now - 6 * 86400, "value": 100.0}, {"at": now - 3 * 86400, "value": 95.0}, {"at": now, "value": 92.0}]
        self.assertEqual(webwatch.week_change(h, now), -8)
        self.assertIsNone(webwatch.week_change(h[-1:], now))
        self.assertIsNone(webwatch.week_change([{"at": now - 20 * 86400, "value": 100.0}, {"at": now, "value": 90.0}], now), "the old reading is outside the week")

    def test_home_levels_and_the_list_card(self):
        lamp = {"id": "light.lr", "name": "Living room lamp", "domain": "light", "state": "on", "area": "", "attrs": {"brightness": 153}}
        strip = {"id": "light.desk", "name": "Desk strip", "domain": "light", "state": "off", "area": "", "attrs": {}}
        lock = {"id": "lock.door", "name": "Front door", "domain": "lock", "state": "unlocked", "area": "", "attrs": {}}
        heat = {"id": "climate.t", "name": "Thermostat", "domain": "climate", "state": "heat", "area": "",
                "attrs": {"temperature": 22, "min_temp": 7, "max_temp": 37}}
        self.assertAlmostEqual(ha.level(lamp), 0.6)
        self.assertEqual(ha.level(strip), 0.0)
        self.assertAlmostEqual(ha.level(heat), 0.5)
        c = ha.list_card("Home", [lamp, strip, lock, heat])
        self.assertEqual(c["type"], "notes")
        self.assertEqual(len(c["devices"]), 4)
        self.assertEqual(c["all_off"], ["light.lr"], "locks and thermostats are never switched off by the button")

    def test_all_off_only_touches_what_is_on_and_safe(self):
        lamp = {"id": "light.lr", "name": "Lamp", "domain": "light", "state": "on", "area": "", "attrs": {}}
        lock = {"id": "lock.door", "name": "Door", "domain": "lock", "state": "unlocked", "area": "", "attrs": {}}
        posted = []
        with mock.patch.object(ha, "cached", lambda: [lamp, lock]), mock.patch.object(ha, "fresh", lambda e: e), \
                mock.patch.object(ha, "_request", lambda m, path, body=None, **k: posted.append((path, body))):
            r = ha.all_off(["light.lr", "lock.door", "not an id"])
        self.assertEqual(posted, [("/api/services/light/turn_off", {"entity_id": "light.lr"})])
        self.assertEqual(r["say"], "Turned off 1 device")

    def test_premiere_payload_has_the_selection_count(self):
        calls = []

        def call(name, args=None, timeout=0):
            calls.append(name)
            if name == "nimbusSelectionState":
                return {"count": 3}
            return {"fps": 25, "seconds": 60}
        pp = premiere_panel.Panel.__new__(premiere_panel.Panel) if hasattr(premiere_panel, "Panel") else None
        if pp is None:
            self.skipTest("no Panel class")
        pp._call = call
        with mock.patch.object(premiere_panel.premiere, "readiness", lambda: {"status": "ready", "project": "Coast", "sequence": "Final", "playhead_seconds": 1}):
            pp.tl, pp.tl_key, pp.bridge, pp.project, pp.sequence_name, pp.playhead, pp.error, pp.selected = {}, None, "", "", "", 0.0, "", 0
            pp._items = lambda: []
            pp._read()
        self.assertEqual(pp.selected, 3)


class Wiring(unittest.TestCase):
    """The QML is not run here (the offscreen suites do that); these pin the one-line wiring that is easy to lose in a merge."""
    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_windows_host_exposes_the_wizard_like_the_linux_shell(self):
        self.assertRegex(self.read("windows/bar.qml"), r"readonly property var onboardWizard: wizardHost\.item")
        self.assertRegex(self.read("shell/shell.qml"), r"readonly property var onboardWizard: wizard\b")

    def test_both_hosts_let_dismiss_close_folder_access(self):
        for rel in ("shell/shell.qml", "windows/bar.qml"):
            self.assertIn("else if (root.showGrants === true) root.showGrants = false", self.read(rel))

    def test_stage_routes_the_pick_actions(self):
        stage = self.read("shell/bloom/BloomStage.qml")
        for needle in ('a.k === "tsel"', 'a.k === "gsel"', 'a.k === "gadd"', "stage.beat.addFolder", "noteScene"):
            self.assertIn(needle, stage)
        self.assertIn('modelData.toggle === true', self.read("shell/bloom/StrandPill.qml"))


if __name__ == "__main__":
    unittest.main()
