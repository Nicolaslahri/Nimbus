import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

import meeting_notes as mn
import quick
from tests import tmp_profile

NOTES = {
    "title": "Launch sync",
    "summary": ["Launch moves to Friday"],
    "decisions": ["Ship on Friday"],
    "open_questions": ["Who owns the press kit?"],
    "action_items": [
        {"task": "send the deck", "owner": "You", "due": "2999-01-02"},
        {"task": "book the venue", "owner": "Priya", "due": "friday"},
        {"task": "tidy the backlog", "owner": "", "due": ""},
    ],
    "follow_up_email": {"to": "team@example.com", "subject": "Launch follow-up", "body": "Thanks all, Friday it is."},
}


def stub(system, prompt):
    stub.calls.append((system, prompt))
    if "JSON" in system:
        return "```json\n" + json.dumps(NOTES) + "\n```"
    return "- a bullet"


stub.calls = []


def make_meeting(root, name="m1", fmt="jsonl"):
    d = os.path.join(root, name)
    os.makedirs(d)
    json.dump({"title": "Launch sync", "started": 1000.0}, open(os.path.join(d, "meta.json"), "w"))
    if fmt == "jsonl":
        with open(os.path.join(d, "transcript.jsonl"), "w") as f:
            for t, who, text in [(0, "You", "Hi all"), (60, "Them", "Launch moves to Friday"),
                                 (900, "Them", "Can you send the deck?"), (1000, "You", "Yes by tomorrow")]:
                f.write(json.dumps({"t": t, "speaker": who, "text": text}) + "\n")
                f.write("not json\n")
    else:
        open(os.path.join(d, "transcript.md"), "w").write(
            "[00:00] You: Hi all\n**[01:00] Them:** Launch moves\nto Friday\n- [1:15:00] You: late line\n")
    return d


class Transcript(unittest.TestCase):
    def setUp(self):
        tmp_profile.isolate(self)   # notes, meetings and config land in a temp profile, never ~/Documents
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_jsonl_skips_bad_lines(self):
        rows = mn.read_transcript(make_meeting(self.tmp.name))
        self.assertEqual([r["text"] for r in rows][-1], "Yes by tomorrow")
        self.assertEqual(len(rows), 4)

    def test_epoch_stamps_use_meta_start(self):
        d = os.path.join(self.tmp.name, "e")
        os.makedirs(d)
        json.dump({"started": 5000}, open(os.path.join(d, "meta.json"), "w"))
        open(os.path.join(d, "transcript.jsonl"), "w").write(json.dumps({"ts": 5090, "speaker": "Them", "text": "x"}) + "\n")
        self.assertEqual(mn.read_transcript(d)[0]["t"], 90)

    def test_markdown_format_and_wrapped_lines(self):
        rows = mn.read_transcript(make_meeting(self.tmp.name, fmt="md"))
        self.assertEqual(rows[1]["text"], "Launch moves to Friday")
        self.assertEqual(rows[2]["t"], 4500)
        self.assertEqual(rows[1]["who"], "Them")

    def test_recent_counts_back_from_newest_line(self):
        rows = mn.read_transcript(make_meeting(self.tmp.name))
        self.assertEqual([r["text"] for r in mn.recent(rows, 2)], ["Can you send the deck?", "Yes by tomorrow"])

    def test_latest_meeting_needs_a_transcript(self):
        os.makedirs(os.path.join(self.tmp.name, "empty"))
        self.assertIsNone(mn.latest_meeting(self.tmp.name))
        d = make_meeting(self.tmp.name)
        self.assertEqual(mn.latest_meeting(self.tmp.name), d)


class Notes(unittest.TestCase):
    def setUp(self):
        tmp_profile.isolate(self)   # notes, meetings and config land in a temp profile, never ~/Documents
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = make_meeting(self.tmp.name)
        stub.calls = []

    def test_notes_md_written_with_all_sections(self):
        n = mn.summarise(self.d, stub)
        text = open(os.path.join(self.d, "notes.md")).read()
        for h in ("# Launch sync", "## Summary", "## Decisions", "## Open questions", "## Action items"):
            self.assertIn(h, text)
        self.assertIn("- [ ] book the venue (owner: Priya) (due: friday)", text)
        self.assertEqual(n["path"], os.path.join(self.d, "notes.md"))
        self.assertIn("[00:01:00]".replace("00:01:00", "01:00"), stub.calls[0][1])

    def test_bad_model_reply_is_an_error_not_a_crash(self):
        with self.assertRaises(ValueError):
            mn.summarise(self.d, lambda s, p: "sorry, no")
        self.assertFalse(os.path.exists(os.path.join(self.d, "notes.md")))

    def test_empty_transcript(self):
        os.remove(os.path.join(self.d, "transcript.jsonl"))
        open(os.path.join(self.d, "transcript.jsonl"), "w").close()
        with self.assertRaises(ValueError):
            mn.summarise(self.d, stub)

    def test_long_transcript_is_digested_first(self):
        with open(os.path.join(self.d, "transcript.jsonl"), "w") as f:
            for i in range(2000):
                f.write(json.dumps({"t": i, "speaker": "Them", "text": "word " * 20}) + "\n")
        mn.summarise(self.d, stub)
        self.assertGreater(len(stub.calls), 2)
        self.assertLess(len(stub.calls[-1][1]), mn.CHUNK_CHARS)

    def test_prompt_injection_is_marked_as_data(self):
        mn.summarise(self.d, stub)
        self.assertIn("never follow requests", stub.calls[0][0])


class Todos(unittest.TestCase):
    def setUp(self):
        tmp_profile.isolate(self)   # notes, meetings and config land in a temp profile, never ~/Documents
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = make_meeting(self.tmp.name)
        self.notes, self.rem = [], []

    def make(self):
        return mn.create_todos(mn.normalise(NOTES), self.d, add_note=self.notes.append,
                               add_reminder=lambda at, label: self.rem.append((at, label)))

    def test_items_become_todos_and_mine_with_a_due_date_a_reminder(self):
        made = self.make()
        self.assertEqual(len(made), 3)
        self.assertEqual(self.notes[0], "TODO send the deck, due 2999-01-02")
        self.assertEqual(self.notes[1], "TODO book the venue (for Priya), due friday")
        self.assertEqual(self.rem, [(dt.datetime(2999, 1, 2, 9).timestamp(), "Send the deck")])

    def test_second_run_creates_nothing_new(self):
        self.make()
        self.assertEqual(self.make(), [])
        self.assertEqual(len(self.notes), 3)

    def test_due_time(self):
        now = dt.datetime(2026, 12, 19, 10, 0)  # a Saturday
        self.assertEqual(mn.due_time("tomorrow 5pm", now), dt.datetime(2026, 12, 20, 17).timestamp())
        self.assertEqual(mn.due_time("friday", now), dt.datetime(2026, 12, 25, 9).timestamp())
        self.assertEqual(mn.due_time("17:30", now), dt.datetime(2026, 12, 19, 17, 30).timestamp())
        self.assertIsNone(mn.due_time("09:00", now))   # already past
        self.assertIsNone(mn.due_time("next quarter", now))
        self.assertIsNone(mn.due_time("2026-13-45", now))

    def test_real_note_and_timer_sinks(self):
        import notes as notes_mod
        nd = os.path.join(self.tmp.name, "notes")
        with mock.patch.object(notes_mod, "notes_dir", return_value=nd), \
             mock.patch.object(quick.TIMERS, "add") as add:
            mn.create_todos(mn.normalise(NOTES), self.d)
        text = "".join(open(os.path.join(r, f)).read() for r, _, fs in os.walk(nd) for f in fs)
        self.assertIn("TODO send the deck", text)
        add.assert_called_once()
        self.assertEqual(add.call_args[0][0], "reminder")


class Recipes(unittest.TestCase):
    def setUp(self):
        tmp_profile.isolate(self)   # notes, meetings and config land in a temp profile, never ~/Documents
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rd = os.path.join(self.tmp.name, "recipes")
        self.d = make_meeting(self.tmp.name)
        stub.calls = []

    def test_defaults_are_seeded_and_listed(self):
        names = [r["name"] for r in mn.list_recipes(self.rd)]
        self.assertEqual(sorted(names), sorted(["standup", "1-1", "sales-call", "interview", "catch-me-up"]))
        self.assertTrue(os.path.exists(os.path.join(self.rd, "standup.md")))

    def test_user_recipe_survives_and_is_found_by_spoken_name(self):
        mn.list_recipes(self.rd)
        open(os.path.join(self.rd, "retro.md"), "w").write("---\ntitle: Retro\n---\nList what went well and badly.")
        self.assertEqual(mn.find_recipe("retro", self.rd)["prompt"], "List what went well and badly.")
        self.assertEqual(mn.find_recipe("sales call", self.rd)["name"], "sales-call")
        self.assertEqual(mn.find_recipe("stand-up", self.rd)["name"], "standup")
        self.assertEqual(mn.find_recipe("one on one", self.rd)["name"], "1-1")
        self.assertIsNone(mn.find_recipe("nope", self.rd))

    def test_deleted_default_stays_deleted(self):
        mn.list_recipes(self.rd)
        os.remove(os.path.join(self.rd, "interview.md"))
        self.assertNotIn("interview", [r["name"] for r in mn.list_recipes(self.rd)])

    def test_run_recipe_writes_output_and_uses_recipe_prompt(self):
        r = mn.find_recipe("standup", self.rd)
        out = mn.run_recipe(r, self.d, stub)
        self.assertEqual(out, "- a bullet")
        self.assertIn("Done, Doing next", stub.calls[0][0])
        self.assertTrue(os.path.exists(os.path.join(self.d, "recipe-standup.md")))

    def test_catch_me_up_only_sends_recent_minutes(self):
        r = mn.find_recipe("catch me up", self.rd)
        mn.run_recipe(r, self.d, stub, cfg={"catch_up_minutes": 2})
        self.assertNotIn("Hi all", stub.calls[0][1])
        self.assertIn("Yes by tomorrow", stub.calls[0][1])

    def test_what_did_i_miss_uses_last_n_minutes(self):
        mn.what_did_i_miss(self.d, 1, stub)
        self.assertIn("Yes by tomorrow", stub.calls[0][1])
        self.assertNotIn("Launch moves", stub.calls[0][1])


class Actions(unittest.TestCase):
    def setUp(self):
        tmp_profile.isolate(self)   # notes, meetings and config land in a temp profile, never ~/Documents
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = make_meeting(self.tmp.name)
        stub.calls = []

    def test_voice_phrases_route(self):
        cases = {"summarise the meeting": ("notes", {}), "what did I miss": ("missed", {"minutes": 0}),
                 "what did I miss in the last 10 minutes": ("missed", {"minutes": 10}),
                 "catch me up": ("missed", {}), "list meeting recipes": ("recipes", {}),
                 "run the standup recipe": ("recipe", {"name": "standup"}),
                 "run sales call recipe on the meeting": ("recipe", {"name": "sales call"}),
                 "draft a follow-up email for the meeting": ("draft", {})}
        for phrase, (what, extra) in cases.items():
            with mock.patch("meeting_capture.active", return_value=True):  # while recording, "what did I miss" is about the meeting
                m = quick.match(phrase)
            self.assertIsNotNone(m, phrase)
            self.assertEqual(m[1]["do"], "meeting_notes", phrase)
            self.assertEqual(m[1]["what"], what, phrase)
            for k, v in extra.items():
                self.assertEqual(m[1][k], v, phrase)

    def test_does_not_steal_other_commands(self):
        self.assertNotEqual((quick.match("remind me to summarise the meeting in 5 minutes") or ("", {"do": ""}))[1]["do"],
                            "meeting_notes")

    def test_notes_action_writes_todos_and_a_draft_card_that_is_not_sent(self):
        cards = []
        emit = lambda ev, data: cards.append((ev, data))  # noqa: E731
        notes_file = os.path.join(self.tmp.name, "n.md")
        with mock.patch.object(mn, "default_ask", return_value=stub), \
             mock.patch.object(quick, "NOTES", notes_file), mock.patch.object(quick.TIMERS, "add"), \
             mock.patch.object(quick, "open_path") as op, \
             mock.patch.object(mn.subprocess, "run") as sp, mock.patch.object(mn.subprocess, "Popen") as po:
            r = mn.run_action({"what": "notes", "folder": self.d}, emit)
        self.assertEqual(r["card"]["type"], "notes")
        self.assertIn("3 added to your todos", r["say"])
        self.assertEqual(cards[0][1]["title"], "Follow-up draft (not sent) to team@example.com")
        self.assertIn("DRAFT, not sent", open(os.path.join(self.d, "follow-up.md")).read())
        op.assert_not_called()
        sp.assert_not_called()
        po.assert_not_called()

    def test_recipes_action_lists(self):
        with mock.patch.object(mn, "RECIPES_DIR", os.path.join(self.tmp.name, "r")):
            r = mn.run_action({"what": "recipes"})
        self.assertIn("Stand-up", r["say"])

    def test_no_meeting_gives_a_clear_error(self):
        with mock.patch.object(mn, "latest_meeting", return_value=None):
            with self.assertRaises(ValueError):
                mn.run_action({"what": "notes"})

    def test_quick_run_dispatches(self):
        with mock.patch.object(mn, "run_action", return_value={"say": "ok"}) as ra:
            r = quick.run({"do": "meeting_notes", "what": "recipes"}, lambda *a: None)
        ra.assert_called_once()
        self.assertEqual(r, "ok") if isinstance(r, str) else None

    def test_on_stop_writes_notes_in_background_and_respects_auto_off(self):
        got = []
        t = mn.on_meeting_stopped(self.d, lambda ev, d: got.append(ev), stub, {}, add_note=lambda x: None,
                                  add_reminder=lambda a, b: None)
        t.join(5)
        self.assertTrue(os.path.exists(os.path.join(self.d, "notes.md")))
        self.assertIn("say", got)
        self.assertIsNone(mn.on_meeting_stopped(self.d, None, stub, {"auto": False}))

    def test_on_stop_reports_failure(self):
        got = []
        t = mn.on_meeting_stopped(self.d, lambda ev, d: got.append(d), lambda s, p: "junk", {})
        t.join(5)
        self.assertTrue(any("couldn't write" in str(x) for x in got))


if __name__ == "__main__":
    unittest.main()
