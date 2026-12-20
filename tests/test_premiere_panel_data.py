"""The Premiere companion panel's daemon side (premiere_panel.py): when it shows, what the premiere_ui event carries, and
what each panel button does. A fake Premiere connection answers the bridge (premiere._request), so the real premiere.readiness
and premiere.call run; nothing opens Premiere, a window or a socket.

Run:  PYTHONPATH=. XDG_STATE_HOME=$(mktemp -d) python3 -m unittest tests.test_premiere_panel_data
"""
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("XDG_STATE_HOME", tempfile.mkdtemp(prefix="premiere_panel_state_"))

import premiere
import premiere_panel
from editing.core import _History
from editing.testing import FakePremiere, make_timeline


class FakeWs:
    """Just enough of premiere._WS for premiere_panel.connected()."""
    def __init__(self):
        self.disconnected = threading.Event()

    def close(self):
        self.disconnected.set()


class FakeBridge:
    """The Premiere panel connection: evalCommand by function name, plus ping. `up=False` makes every request fail."""
    def __init__(self, tl=None):
        self.up = True
        self.busy = False
        self.project, self.sequence, self.playhead = "Spring ad.prproj", "Main cut", 12.5
        self.fake = FakePremiere(tl or make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], fps=25.0))
        self.fake.on("getSequenceMarkers", {"count": 1, "markers": [{"name": "Hook", "start": 3.0, "end": 3.0}]})
        self.requests = []

    def request(self, action, params, timeout, stopped=None):
        self.requests.append((action, params.get("function_name")))
        if not self.up:
            raise premiere.PremiereError("Premiere Pro is not running")
        if action == "ping":
            return {"pong": True}
        fn = params["function_name"]
        if fn == "nimbusReadiness":
            return {"status": "ready", "project": self.project, "sequence": self.sequence, "sequenceId": "seq-1",
                    "playhead_seconds": self.playhead, "version": "25.0"}
        return self.fake(fn, json.loads(params.get("args_json") or "{}"))


class PanelCase(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.events = []
        self.in_front = False
        self.history = _History()
        self.bridge = FakeBridge()
        self.undone = []
        self.ran = []
        patch.object(premiere, "_request", self.bridge.request).start()
        patch.dict(premiere._conn, ws=None).start()
        self.addCleanup(patch.stopall)
        self.panel = premiere_panel.Panel(lambda ev, d: self.events.append((ev, d)), front=lambda: self.in_front,
                                          clock=lambda: self.now, history=self.history, call=self.bridge.fake,
                                          run_edit=lambda p: self.ran.append(p) or self._push_history(p["label"]),
                                          undo=self._undo)

    def _push_history(self, label, ts=None):
        self.history.push(label, 1, ts=ts if ts is not None else self.now)

    def _undo(self, count):
        self.undone.append(count)
        for _ in range(count):
            self.history.pop()

    def last(self):
        return self.events[-1][1]


class WhenItShows(PanelCase):
    def test_hidden_until_premiere_is_in_front_then_quiet_again(self):
        self.panel.tick()
        self.assertEqual(self.events, [])
        self.assertEqual(self.bridge.requests, [], "no Premiere traffic while it is not the active app")
        self.in_front = True
        self.panel.tick()
        self.assertEqual(self.events[-1][0], "premiere_ui")
        self.assertTrue(self.last()["active"])
        self.in_front = False
        self.now += premiere_panel.GRACE_S - 1
        self.panel.tick()                           # the bar took focus for a moment: still up
        self.assertTrue(self.last()["active"])
        self.now += 5
        n = len(self.events)
        self.panel.tick()
        self.assertEqual(self.last(), {"active": False})
        self.assertEqual(len(self.events), n + 1)
        self.now += 5
        self.panel.tick()
        self.assertEqual(len(self.events), n + 1, "hidden once, not repeated")

    def test_a_connected_session_with_a_fresh_nimbus_edit_keeps_it_up(self):
        premiere._conn["ws"] = FakeWs()
        self._push_history("Cut silences", ts=self.now - 10)
        self.panel.tick()
        self.assertTrue(self.last()["active"])
        self.now += premiere_panel.RECENT_EDIT_S + 1
        self.panel.tick()
        self.assertEqual(self.last(), {"active": False})

    def test_a_dropped_connection_does_not_keep_it_up(self):
        self._push_history("Cut silences", ts=self.now - 10)        # an edit, but no live connection
        self.panel.tick()
        self.assertEqual(self.events, [])

    def test_a_failing_window_lookup_never_breaks_the_loop(self):
        self.panel.front = lambda: 1 / 0
        self.panel.tick()
        self.assertEqual(self.events, [])


class Payload(PanelCase):
    def test_sequence_playhead_markers_and_recent_ops(self):
        self.in_front = True
        self._push_history("Cut silences", ts=900.0)
        self._push_history("Add captions", ts=950.0)
        self.panel.tick()
        d = self.last()
        self.assertEqual(d["bridge"], "connected")
        self.assertEqual(d["project"], "Spring ad.prproj")
        self.assertEqual(d["sequence"], {"name": "Main cut", "fps": 25.0, "dur": 9.0})
        self.assertEqual(d["playhead"], 12.5)
        self.assertEqual(d["markers"], [{"t": 3.0, "label": "Hook"}])
        self.assertEqual([(o["label"], o["status"]) for o in d["ops"]], [("Cut silences", "applied"), ("Add captions", "applied")])
        self.assertEqual(len({o["id"] for o in d["ops"]}), 2)
        json.dumps(d)                                               # plain JSON, nothing odd

    def test_playhead_moves_without_rereading_the_timeline(self):
        self.in_front = True
        self.panel.tick()
        reads = len(self.bridge.fake.called("nimbusTimeline"))
        self.bridge.playhead = 20.0
        self.panel.tick()
        self.assertEqual(self.last()["playhead"], 20.0)
        self.assertEqual(len(self.bridge.fake.called("nimbusTimeline")), reads)
        self._push_history("New edit")
        self.panel.tick()
        self.assertEqual(len(self.bridge.fake.called("nimbusTimeline")), reads + 1, "a new edit re-reads the sequence")

    def test_unchanged_state_is_not_emitted_twice(self):
        self.in_front = True
        self.panel.tick()
        n = len(self.events)
        self.panel.tick()
        self.assertEqual(len(self.events), n)

    def test_premiere_not_answering_shows_disconnected(self):
        self.in_front = True
        self.bridge.up = False
        self.panel.tick()
        self.assertEqual(self.last()["bridge"], "disconnected")
        self.assertTrue(self.last()["active"])

    def test_a_timeline_read_failure_is_shown_as_an_error(self):
        self.in_front = True
        self.bridge.fake.on("nimbusTimeline", lambda a: (_ for _ in ()).throw(premiere.PremiereError("No active sequence")))
        self.panel.tick()
        self.assertEqual(self.last()["bridge"], "connected")
        self.assertIn("No active sequence", self.last()["error"])

    def test_busy_premiere_keeps_what_was_shown(self):
        self.in_front = True
        self.panel.tick()
        shown = self.last()
        with patch.object(premiere, "readiness", return_value={"status": "busy"}):
            self.panel.tick()
        self.assertEqual(self.last(), shown)


class Buttons(PanelCase):
    def setUp(self):
        super().setUp()
        self.in_front = True
        self.panel.tick()

    def test_state_answers_even_before_the_poll(self):
        n = len(self.events)
        self.panel.command({"cmd": "premiere_panel", "op": "state"})
        self.assertEqual(len(self.events), n + 1)

    def test_a_proposed_edit_shows_and_apply_runs_it_once(self):
        oid = self.panel.propose({"label": "Cut the silences", "name": "cut_silences", "slots": {"db": "-40"}, "range": [2, 8]})
        self.panel.command({"op": "state"})
        op = next(o for o in self.last()["ops"] if o["id"] == oid)
        self.assertEqual((op["status"], op["range"]), ("proposed", [2.0, 8.0]))
        self.assertNotIn("slots", op)
        self.panel.command({"op": "apply", "id": oid})
        self.assertEqual([p["name"] for p in self.ran], ["cut_silences"])
        self.assertEqual(self.ran[0]["slots"], {"db": "-40"})
        ops = self.last()["ops"]
        self.assertEqual([(o["label"], o["status"]) for o in ops], [("Cut the silences", "applied")], "its history entry is not listed twice")
        self.panel.command({"op": "apply", "id": oid})               # a second click on an applied edit does nothing
        self.assertEqual(len(self.ran), 1)

    def test_a_double_click_on_apply_runs_the_edit_once(self):
        oid = self.panel.propose({"label": "Cut the silences", "name": "cut_silences"})
        entered, release = threading.Event(), threading.Event()
        inner = self.panel._run_edit

        def slow(p):
            entered.set()
            release.wait(5)
            return inner(p)
        self.panel._run_edit = slow
        first = threading.Thread(target=self.panel.command, args=({"op": "apply", "id": oid},))
        first.start()
        self.assertTrue(entered.wait(5))
        self.panel.command({"op": "apply", "id": oid})               # the second click lands while the first still runs
        release.set()
        first.join(5)
        self.assertEqual(len(self.ran), 1)
        op = next(o for o in self.last()["ops"] if o["label"] == "Cut the silences")
        self.assertEqual(op["status"], "applied")

    def test_undo_takes_back_the_edit_and_the_newer_ones(self):
        self._push_history("First", ts=100.0)
        oid = self.panel.propose({"label": "Second", "name": "x"})
        self.panel.command({"op": "apply", "id": oid})
        self._push_history("Third", ts=self.now + 1)
        self.panel.command({"op": "undo", "id": oid})
        self.assertEqual(self.undone, [2], "Premiere's undo is in order: it and the newer one")
        ops = self.last()["ops"]
        self.assertEqual([(o["label"], o["status"]) for o in ops], [("First", "applied"), ("Second", "proposed")])

    def test_undo_of_a_plain_history_entry(self):
        self._push_history("Fade", ts=500.0)
        self.panel.command({"op": "state"})
        oid = self.last()["ops"][0]["id"]
        self.panel.command({"op": "undo", "id": oid})
        self.assertEqual(self.undone, [1])
        self.assertEqual(self.last()["ops"], [])

    def test_undo_of_something_not_in_history_fails_softly(self):
        self.panel.command({"op": "undo", "id": "h42"})
        self.assertEqual(self.undone, [])
        self.assertTrue(self.last()["error"])

    def test_a_failed_apply_marks_the_row_failed_with_the_reason(self):
        oid = self.panel.propose({"label": "Add captions", "name": "captions"})
        self.panel._run_edit = lambda p: (_ for _ in ()).throw(premiere.PremiereError("Premiere did not answer in time"))
        self.panel.command({"op": "apply", "id": oid})
        op = self.last()["ops"][0]
        self.assertEqual((op["status"], op["error"]), ("failed", "Premiere did not answer in time"))
        self.panel._run_edit = lambda p: self.ran.append(p)           # retry works
        self.panel.command({"op": "apply", "id": oid})
        self.assertEqual(self.last()["ops"][0]["status"], "applied")

    def test_rate_is_kept_locally_and_shown_back(self):
        self._push_history("Fade", ts=500.0)
        self.panel.command({"op": "state"})
        oid = self.last()["ops"][0]["id"]
        self.panel.command({"op": "rate", "id": oid, "verdict": "bad", "note": "too long"})
        self.assertEqual(self.last()["ops"][0]["rating"], "bad")
        with open(premiere_panel.ratings_path(), encoding="utf-8") as f:
            row = json.loads(f.readlines()[-1])
        self.assertEqual((row["id"], row["label"], row["verdict"], row["note"]), (oid, "Fade", "bad", "too long"))

    def test_a_bad_verdict_is_refused(self):
        self.panel.command({"op": "rate", "id": "h1", "verdict": "meh"})
        self.assertIn("verdict", self.last()["error"])

    def test_reconnect_drops_the_kept_connection_and_pings(self):
        ws = FakeWs()
        premiere._conn["ws"] = ws
        self.panel.command({"op": "reconnect"})
        self.assertTrue(ws.disconnected.is_set())
        self.assertIn(("ping", None), self.bridge.requests)
        self.assertEqual(self.last()["bridge"], "connected")

    def test_a_proposal_needs_a_label_and_a_name(self):
        with self.assertRaises(ValueError):
            self.panel.propose({"label": "", "name": "x"})
        self.panel.command({"op": "propose", "label": "", "name": "x"})   # through the command path: no crash, no event loss
        self.assertEqual(self.last()["active"], True)


class WithoutTheRealEditingStack(unittest.TestCase):
    """The default apply/undo go through editing.run_command / run_tool with a fresh Context."""

    def test_default_undo_uses_the_verified_undo_tool(self):
        import editing
        p = premiere_panel.Panel(lambda *a: None)
        with patch.object(editing, "run_tool", return_value="Undone") as run:
            p._default_undo(3)
        self.assertEqual(run.call_args.args[:2], ("undo_revert", {"scope": "count", "count": 3}))

    def test_default_apply_of_an_unknown_command_is_a_skill_error(self):
        import editing
        p = premiere_panel.Panel(lambda *a: None)
        with self.assertRaises(editing.SkillError):
            p._default_run_edit({"name": "no_such_command", "kind": "command"})


if __name__ == "__main__":
    unittest.main()
