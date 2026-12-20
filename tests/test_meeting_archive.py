import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import integrations
import meeting_archive as ma
import quick
from tests.winpaths import assert_mode  # noqa: E402


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


PRICING_NOTES = """---
title: Pricing sync
attendees: Priya Shah, Tom Reed
---
# Pricing sync

## Decisions
- We decided to go with annual billing only, no monthly plan

## Action items
- [ ] Priya: send the pricing draft to finance
- [x] Tom: book the review room

## Discussion
Priya worried that the launch deadline is too tight.
"""
PRICING_TRANSCRIPT = """[00:01:05] Tom: Let's talk about pricing for the new tier.
[00:12:34] Priya: The deadline for the launch is the 20th, I think that is tight.
[00:13:10] Tom: Agreed, annual only is simpler.
"""
KICKOFF_TRANSCRIPT = """WEBVTT

00:00:10.000 --> 00:00:14.000
<v Priya Shah>Reminder, the deadline moved to Friday.

00:01:00.000 --> 00:01:04.000
Tom Reed: Understood.
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NIMBUS_MEETINGS_DIR": self.dir, "NIMBUS_NO_EMBEDDINGS": "1"})
        self.env.start()
        self.slot = mock.patch.object(ma.memory, "slot", return_value="")  # not the real user's memory
        self.slot.start()
        write(self.dir, "2026-12-10 pricing sync/notes.md", PRICING_NOTES)
        write(self.dir, "2026-12-10 pricing sync/transcript.txt", PRICING_TRANSCRIPT)
        write(self.dir, "2026-12-14 kickoff/transcript.vtt", KICKOFF_TRANSCRIPT)
        write(self.dir, "2026-12-14 kickoff/meta.json", json.dumps({"title": "Launch kickoff", "attendees": ["Priya Shah"]}))

    def tearDown(self):
        self.slot.stop()
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)


class Parsing(unittest.TestCase):
    def test_transcript_formats(self):
        t = ma.parse_transcript(PRICING_TRANSCRIPT)
        self.assertEqual([x["ts"] for x in t], [65, 754, 790])
        self.assertEqual(t[1]["speaker"], "Priya")
        v = ma.parse_transcript(KICKOFF_TRANSCRIPT)
        self.assertEqual((v[0]["ts"], v[0]["speaker"]), (10, "Priya Shah"))
        self.assertEqual(v[1]["speaker"], "Tom Reed")
        srt = ma.parse_transcript("1\n00:00:02,000 --> 00:00:03,000\nHello there\n")
        self.assertEqual((srt[0]["ts"], srt[0]["text"]), (2, "Hello there"))

    def test_notes_actions_and_front_matter(self):
        meta, items = ma.parse_notes(PRICING_NOTES)
        self.assertEqual(meta["title"], "Pricing sync")
        acts = [i for i in items if i["action"]]
        self.assertEqual([a["done"] for a in acts], [False, True])

    def test_timestamp_format(self):
        self.assertEqual(ma.fmt_ts(754), "12:34")
        self.assertEqual(ma.fmt_ts(3725), "1:02:05")

    def test_questions(self):
        q = ma.parse_question("what did we decide about pricing?")
        self.assertEqual((q["kind"], q["topic"]), ("decide", "pricing"))
        q = ma.parse_question("every time Priya mentioned the deadline")
        self.assertEqual((q["kind"], q["speaker"], q["topic"]), ("every", "Priya", "the deadline"))
        self.assertEqual(ma.parse_question("brief me for my next meeting")["kind"], "brief")
        self.assertIsNone(ma.parse_question("open spotify"))
        self.assertIsNone(ma.parse_question("every time we mentioned pricing"))


class Search(Base):
    def test_reindex_and_cited_decision(self):
        r = ma.ask("what did we decide about pricing")
        top = r["hits"][0]
        self.assertIn("annual billing", top["text"])
        self.assertEqual(top["title"], "Pricing sync")
        self.assertIn("Pricing sync", r["card"]["items"][0])
        self.assertIn("10 Dec 2026", r["say"])

    def test_every_time_speaker_with_timestamps(self):
        r = ma.ask("every time Priya mentioned the deadline")
        cites = [i for i in r["card"]["items"]]
        self.assertTrue(any("12:34" in c and "Pricing sync" in c for c in cites))
        self.assertTrue(any("0:10" in c and "Launch kickoff" in c for c in cites))
        dates = [h["start"] for h in r["hits"]]
        self.assertEqual(dates, sorted(dates))
        self.assertTrue(all("Tom" != h["speaker"] for h in r["hits"]))

    def test_no_match(self):
        r = ma.ask("what did we decide about helicopters")
        self.assertEqual(r["card"]["title"], "No match")

    def test_reindex_picks_up_new_and_removed_files(self):
        self.assertEqual(ma.reindex()["added"] > 0, True)
        self.assertEqual(ma.reindex()["added"], 0)  # nothing changed: nothing read
        p = write(self.dir, "2026-12-18 retro/notes.md", "# Retro\n- Budget overrun on hosting\n")
        self.assertEqual(ma.reindex()["added"], 1)
        self.assertTrue(ma.search("hosting budget"))
        shutil.rmtree(os.path.dirname(p))
        ma.reindex()
        self.assertFalse(ma.search("hosting budget"))
        con = sqlite3.connect(ma.db_path())
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH 'hosting'").fetchone()[0], 0)
        con.close()

    def test_edited_file_is_reindexed_without_duplicates(self):
        ma.reindex()
        before = len(ma.search("deadline", limit=50))
        p = os.path.join(self.dir, "2026-12-10 pricing sync/transcript.txt")
        write(self.dir, "2026-12-10 pricing sync/transcript.txt", PRICING_TRANSCRIPT + "[00:20:00] Tom: The deadline again.\n")
        os.utime(p, (1, 2e9))
        ma.reindex()
        self.assertEqual(len(ma.search("deadline", limit=50)), before + 1)

    def test_db_is_private(self):
        ma.reindex()
        if os.name == "posix":
            assert_mode(self, ma.db_path(), 0, mask=0o077)

    def test_embeddings_rerank(self):
        def fake(texts):  # the "meaning" of a text is whether it mentions the launch
            return [[1.0, 0.0] if "launch" in t.lower() or t == "deadline" else [0.0, 1.0] for t in texts]
        ma.reindex(fake)
        hits = ma.search("deadline", embed=fake)
        self.assertIn("launch", hits[0]["text"].lower())

    def test_quick_rule_only_fires_with_an_archive(self):
        self.assertEqual(quick.match("what did we decide about pricing")[1]["do"], "meeting_ask")
        shutil.rmtree(self.dir)
        os.makedirs(self.dir)
        self.assertIsNone(quick.match("what did we decide about pricing"))
        self.assertEqual(quick.match("brief me for my next meeting")[1]["do"], "meeting_brief")


NOW = dt.datetime(2026, 12, 19, 9, 55)


def event(**kw):
    e = {"title": "Pricing follow-up", "start": NOW + dt.timedelta(minutes=5), "end": NOW + dt.timedelta(minutes=35), "all_day": False,
         "where": "", "description": "Agenda\n- Review annual-only billing\n- Launch date\nJoin https://meet.example/abc",
         "attendees": [{"name": "Priya Shah", "email": "priya@example.com"}, {"name": "Dana Cho", "email": "dana@example.com"}]}
    e.update(kw)
    return e


class Briefing(Base):
    def test_assembly(self):
        b = ma.briefing_for(event(), NOW)
        self.assertEqual(b["attendees"], ["Priya Shah", "Dana Cho"])
        self.assertEqual(b["agenda"], ["Agenda", "Review annual-only billing", "Launch date"])
        self.assertEqual({m["title"] for m in b["past"]}, {"Pricing sync", "Launch kickoff"})
        self.assertEqual(len(b["actions"]), 1)  # Tom's done item and others' are left out
        self.assertEqual(b["actions"][0]["person"], "Priya Shah")
        self.assertIn("pricing draft", b["actions"][0]["text"])

    def test_card(self):
        card = ma.briefing_card(ma.briefing_for(event(), NOW), NOW)
        self.assertEqual(card["type"], "notes")
        self.assertIn("in 5 min", card["title"])
        text = "\n".join(card["items"])
        for needle in ("Priya Shah", "Launch date", "Last time", "Open: Priya Shah"):
            self.assertIn(needle, text)

    def test_unknown_people_say_so(self):
        e = event(title="Dentist", attendees=[{"name": "Zed Zimmer", "email": ""}])
        text = "\n".join(ma.briefing_card(ma.briefing_for(e, NOW), NOW)["items"])
        self.assertIn("No earlier meetings", text)

    def test_my_name_is_left_out(self):
        self.slot.stop()
        with mock.patch.object(ma.memory, "slot", return_value="priya"):
            b = ma.briefing_for(event(), NOW)
        self.slot.start()
        self.assertEqual(b["attendees"], ["Dana Cho"])

    def test_brief_next_uses_calendar(self):
        with mock.patch.object(integrations, "events", return_value=[event()]):
            r = ma.brief_next(NOW)
        self.assertIn("Pricing follow-up", r["say"])
        self.assertEqual(r["card"]["type"], "notes")

    def test_brief_next_without_calendar(self):
        with mock.patch.object(integrations, "events", side_effect=integrations.NotSetUp("calendar")):
            with self.assertRaises(integrations.NotSetUp):
                ma.brief_next(NOW)


class WatcherTests(Base):
    def test_fires_once_five_minutes_before(self):
        sent = []
        w = ma.Watcher(lambda ev, d: sent.append((ev, d)), {})
        with mock.patch.object(integrations, "events", return_value=[event()]):
            self.assertEqual(w.tick(NOW), 1)
            self.assertEqual(w.tick(NOW + dt.timedelta(seconds=30)), 0)
        self.assertEqual(sent[0][0], "card")
        self.assertIn("Pricing follow-up", sent[0][1]["title"])

    def test_not_too_early_and_not_all_day_and_can_be_off(self):
        sent = []
        w = ma.Watcher(lambda ev, d: sent.append(d), {})
        with mock.patch.object(integrations, "events", return_value=[event(start=NOW + dt.timedelta(minutes=20)), event(all_day=True)]):
            self.assertEqual(w.tick(NOW), 0)
        off = ma.Watcher(lambda ev, d: sent.append(d), {"meeting_briefing": False})
        with mock.patch.object(integrations, "events", return_value=[event()]):
            self.assertEqual(off.tick(NOW), 0)
        self.assertEqual(sent, [])

    def test_no_calendar_is_quiet(self):
        w = ma.Watcher(lambda *a: self.fail("should not emit"), {})
        with mock.patch.object(integrations, "events", side_effect=integrations.NotSetUp("calendar")):
            self.assertEqual(w.tick(NOW), 0)


class IcsAttendees(unittest.TestCase):
    def test_attendees_and_description_parsed(self):
        ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Sync\r\nDTSTART:20261219T100000\r\nDTEND:20261219T103000\r\n"
               "ORGANIZER;CN=Dana Cho:mailto:dana@example.com\r\nATTENDEE;CN=\"Priya Shah\";PARTSTAT=ACCEPTED:mailto:priya@example.com\r\n"
               "DESCRIPTION:Agenda\\n- pricing\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        with mock.patch.object(integrations, "calendar_urls", return_value=["https://x"]), mock.patch.object(integrations, "_fetch_ics", return_value=ics):
            ev = integrations.events(dt.datetime(2026, 12, 19), dt.datetime(2026, 12, 20))[0]
        self.assertEqual([a["name"] for a in ev["attendees"]], ["Dana Cho", "Priya Shah"])
        self.assertEqual(ev["description"], "Agenda\n- pricing")


if __name__ == "__main__":
    unittest.main()
