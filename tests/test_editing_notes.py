"""Client notes skill: parser table over tests/fixtures/notes, marker rows, the resolve loop on a fake marker store, export files."""
import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import notes as N  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

REAL_CLIPBOARD = N.read_clipboard
FIX = Path(__file__).parent / "fixtures" / "notes"


def rows(name, fps=25.0):
    r = N.parse_notes_ex(str(FIX / name), fps)
    return [(n["seconds"], n["end"], n["text"], n["kind"], n["author"]) for n in r["notes"]], r


class Parser(unittest.TestCase):
    def test_pasted_forms(self):
        got, r = rows("pasted.txt")
        want = [
            (42.0, None, "cut this", "cut", None),
            (42.0, None, "trim the pause", "cut", None),
            (42.0, 50.0, "remove this shot", "cut", None),
            (70.0, None, "logo bigger", "text", None),
            (70.0, None, "fix the caption spelling", "text", None),
            (70.0, None, "swap the title", "text", None),
            (70.2, None, "music too loud here", "audio", None),      # 00:01:10:05 at 25 fps
            (120.0, 125.0, "audio dips", "audio", None),
            (195.0, None, "the intro could be shorter", "general", None),
            (240.0, None, "lower third name is wrong", "text", None),
            (4205.0, None, "colour grade looks too warm", "color", None),   # 1:10:05 is H:MM:SS
        ]
        self.assertEqual(got, want)
        self.assertEqual([g["text"] for g in r["general"]], ["Hi Nick, notes on the cut below", "Please send the final by Friday"])
        self.assertEqual(r["format"], "text")

    def test_frames_use_sequence_fps(self):
        self.assertAlmostEqual(N.parse_notes("00:00:10:12 x", 24)[0]["seconds"], 10.5)
        self.assertAlmostEqual(N.parse_notes("00:00:10:15 x", 30)[0]["seconds"], 10.5)
        self.assertAlmostEqual(N.parse_notes("00:00:10;15 x", 30)[0]["seconds"], 10.5)

    def test_fps_only_asked_when_needed(self):
        asked = []
        N.parse_notes("0:42 cut\n1:10 logo", lambda: asked.append(1) or 25)
        self.assertEqual(asked, [])
        N.parse_notes("00:00:10:12 x", lambda: asked.append(1) or 25)
        self.assertEqual(asked, [1])

    def test_single_forms(self):
        for text, secs in [("0:42 cut", 42), ("1:10 - logo", 70), ("[0:42] cut", 42), ("(1:10) logo", 70), ("1m10s logo", 70),
                           ("1m 10s logo", 70), ("42s logo", 42), ("42 sec logo", 42), ("2h1m logo", 7260),
                           ("at one minute ten logo", 70), ("at 1 minute 10 logo", 70), ("at two minutes thirty seconds logo", 150),
                           ("at ten seconds logo", 10), ("at twenty five seconds logo", 25), ("0:42.5 logo", 42.5),
                           ("1. 0:42 logo", 42), ("- 0:42: logo", 42), ("* 5:00 logo", 300)]:
            got = N.parse_notes(text)
            self.assertEqual(len(got), 1, text)
            self.assertAlmostEqual(got[0]["seconds"], secs, msg=text)
            self.assertTrue(got[0]["text"], text)

    def test_ranges(self):
        for text in ("0:42-0:50 cut", "0:42 - 0:50 cut", "0:42–0:50 cut", "0:42 to 0:50 cut", "42s-50s cut"):
            n = N.parse_notes(text)[0]
            self.assertEqual((n["seconds"], n["end"], n["text"]), (42.0, 50.0, "cut"), text)
        n = N.parse_notes("0:42 - 5s trim")[0]            # the 5s is before 0:42, so not a range
        self.assertEqual((n["end"], n["text"]), (None, "5s trim"))

    def test_time_inside_the_line_and_inline_lists(self):
        self.assertEqual(N.parse_notes("logo bigger at 1:10")[0]["seconds"], 70.0)
        self.assertEqual(N.parse_notes("music loud at one minute ten")[0]["text"], "music loud")
        got = N.parse_notes("0:42 cut this, 1:10 logo bigger; 2:00 fix audio")
        self.assertEqual([(n["seconds"], n["text"]) for n in got], [(42, "cut this"), (70, "logo bigger"), (120, "fix audio")])
        self.assertEqual(N.parse_notes("the ratio 16:9 is wrong"), [])

    def test_no_time_goes_to_general(self):
        r = N.parse_notes_ex("0:42 cut\nmake it punchier overall\n   ")
        self.assertEqual(len(r["notes"]), 1)
        self.assertEqual([g["text"] for g in r["general"]], ["make it punchier overall"])

    def test_continuation_lines_join(self):
        got = N.parse_notes("0:42 cut this\n   and the next shot too\n1:00 logo")
        self.assertEqual(got[0]["text"], "cut this and the next shot too")
        self.assertEqual(len(got), 2)

    def test_hinglish(self):
        got, r = rows("hinglish.txt")
        self.assertEqual(got, [(42.0, None, "cut karo", "cut", None), (65.0, None, "yaha awaz kam hai", "audio", None),
                               (90.0, None, "logo bada karo", "text", None), (130.0, None, "colour thoda warm karo", "color", None),
                               (165.0, None, "text galat hai, spelling theek karo", "text", None),
                               (180.0, None, "ye part hatao", "cut", None)])
        self.assertEqual(N.parse_notes("0:42 pe cut karo")[0]["text"], "cut karo")

    def test_whatsapp(self):
        got, r = rows("whatsapp.txt")
        self.assertEqual(got, [(42.0, None, "cut this part", "cut", "Riya"), (70.0, None, "logo bigger", "text", "Riya"),
                               (125.0, None, "music louder", "audio", "Riya"), (180.0, None, "colour looks flat", "color", "Arjun")])
        self.assertEqual(r["general"], [{"text": "great work overall", "kind": "general", "author": "Arjun"}])

    def test_csv_semicolon_with_header_and_general(self):
        got, r = rows("notes.csv")
        self.assertEqual(r["format"], "csv")
        self.assertEqual(got, [(42.0, None, "cut this", "cut", "Riya"), (70.0, None, "logo bigger", "text", "Riya"),
                               (5412.0, None, "music too loud, lower it", "audio", "Arjun")])
        self.assertEqual(r["general"][0]["text"], "overall pacing is slow")

    def test_csv_headerless(self):
        got, r = rows("headerless.csv")
        self.assertEqual(r["format"], "csv")
        self.assertEqual(got, [(42.0, None, "cut this", "cut", None), (70.0, None, "logo bigger", "text", None),
                               (120.0, None, "audio dips", "audio", None)])

    def test_frameio_export(self):
        got, r = rows("frameio.csv", fps=25)
        self.assertEqual(r["format"], "csv")
        self.assertEqual(got, [(12.2, None, "Trim the pause here", "cut", "Riya"),
                               (70.0, None, "Logo bigger please and move it left", "text", "Riya"),
                               (150.6, None, "Colour grade is too cold", "color", "Arjun")])
        self.assertEqual(r["general"], [{"text": "Overall great, send final", "kind": "general", "author": "Arjun"}])

    def test_frameio_frames_follow_fps(self):
        got, _ = rows("frameio.csv", fps=30)
        self.assertAlmostEqual(got[0][0], 12 + 5 / 30, places=5)

    def test_premiere_marker_csv_columns(self):
        text = "Marker Name,Description,In,Out,Duration,Marker Type\nfix,pop here,0:10,0:12,0:02,Comment\n,,0:30,,,Comment\n"
        got = N.parse_notes_ex(text)["notes"]
        self.assertEqual((got[0]["seconds"], got[0]["end"], got[0]["text"]), (10.0, 12.0, "pop here"))
        self.assertEqual(len(got), 1)   # a row with no text is not a note

    def test_srt(self):
        got, r = rows("notes.srt")
        self.assertEqual(r["format"], "srt")
        self.assertEqual(got, [(42.0, 45.5, "cut this", "cut", None), (70.25, None, "logo bigger", "text", None),
                               (120.0, 125.0, "music too loud at the end", "audio", None)])

    def test_path_forms(self):
        for p in (str(FIX / "pasted.txt"), f'"{FIX / "pasted.txt"}"'):
            self.assertEqual(len(N.parse_notes(p)), 11)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "n.tsv"
            f.write_text("time\tcomment\n0:42\tcut this\n", encoding="utf-8")
            self.assertEqual(N.parse_notes(str(f))[0]["text"], "cut this")
            self.assertEqual(N.parse_notes_ex("not a file path 0:10 yes")["notes"][0]["seconds"], 10.0)

    def test_kinds_and_colors(self):
        for text, kind in [("cut this", "cut"), ("trim the end", "cut"), ("music too loud", "audio"), ("the sound pops", "audio"),
                           ("grade is too warm", "color"), ("color looks flat", "color"), ("fix caption spelling", "text"),
                           ("logo bigger", "text"), ("make it punchier", "general"), ("cut the music", "cut"),
                           ("music cut off early", "audio")]:
            self.assertEqual(N.classify(text), kind, text)
        self.assertEqual({k: N.color_for(k) for k in ("cut", "audio", "color", "text", "general")},
                         {"cut": 1, "audio": 6, "color": 2, "text": 4, "general": 0})

    def test_marker_row(self):
        n = N.parse_notes("0:42-0:50 " + "x" * 60 + " cut")[0]
        row = N.marker_row(n)
        self.assertEqual(len(row["name"]), 40)
        self.assertTrue(row["comment"].startswith(n["text"]))
        self.assertTrue(row["comment"].endswith("[nimbus-note open]"))
        self.assertEqual((row["time"], row["duration"], row["color"]), (42.0, 8.0, 1))
        row2 = N.marker_row(dict(N.parse_notes("1:00 logo")[0], author="Riya"))
        self.assertIn("[nimbus-from Riya]", row2["comment"])
        self.assertNotIn("duration", row2)

    def test_state_tags(self):
        row = N.marker_row(N.parse_notes("1:00 logo bigger")[0])
        m = {"comment": row["comment"], "name": row["name"]}
        self.assertEqual(N.note_state(m), "open")
        self.assertEqual(N.note_text(m), "logo bigger")
        done = N.retag(row["comment"], "done")
        self.assertEqual(N.note_state({"comment": done}), "done")
        self.assertEqual(N.note_state({"comment": "just a normal marker"}), None)
        self.assertEqual(N.retag("plain", "done"), "plain\n[nimbus-note done]")


# ---------------------------------------------------------------- a fake marker store (same shapes as notes.jsx / markers.jsx)

class FakeNotes(FakePremiere):
    def __init__(self, playhead=0.0, fail_after=None, **kw):
        super().__init__(timeline=make_timeline(video=[[("A", 0, 600)]], playhead=playhead, fps=25.0, name="Edit v3"), **kw)
        self.markers = []
        self.fail_after = fail_after
        self.on("nimbusNotesAdd", self._add).on("nimbusMarkersList", self._list).on("nimbusMarkersEdit", self._edit)

    def _sort(self):
        self.markers.sort(key=lambda m: m["start"])
        for i, m in enumerate(self.markers):
            m["index"] = i

    def _list(self, a):
        self._sort()
        return {"fps": 25.0, "count": len(self.markers), "markers": [dict(m) for m in self.markers], "sequence": "Edit v3"}

    def _add(self, a):
        p = json.loads(a["markersJson"])
        before = len(self.markers)
        created = skipped = 0
        failed = []
        strip = lambda c: N.FROM_RX.sub("", N.TAG_RX.sub("", c)).strip()  # noqa: E731
        for i, w in enumerate(p["markers"]):
            if p.get("skipDuplicates") and any(abs(m["start"] - w["time"]) < 0.05 and strip(m["comment"]) == strip(w["comment"]) for m in self.markers):
                skipped += 1
                continue
            if self.fail_after is not None and created >= self.fail_after:
                failed.append({"index": i, "time": w["time"], "error": "createMarker failed"})
                continue
            self.markers.append({"index": 0, "name": w["name"], "comment": w["comment"], "start": w["time"],
                                 "end": w["time"] + w.get("duration", 0), "duration": w.get("duration", 0),
                                 "color": w["color"], "type": "comment"})
            created += 1
        self._sort()
        return {"before": before, "after": len(self.markers), "created": created, "skipped": skipped, "failed": failed,
                "seqEnd": 600.0, "verified": not failed and len(self.markers) == before + created}

    def _edit(self, a):
        res, picked = [], []
        for t in a["targets"]:
            m = self.markers[t["index"]]
            assert abs(m["start"] - t["start"]) < 0.01
            if a.get("remove"):
                picked.append(m)
            else:
                for k in ("comment", "name", "color"):
                    if k in a.get("set", {}):
                        m[k] = a["set"][k]
            res.append({"index": t["index"], "ok": True})
        before = len(self.markers)
        for m in picked:
            self.markers.remove(m)
        self._sort()
        return {"before": before, "after": len(self.markers), "removed": len(picked), "results": res, "verified": True}


NOTES = "0:42 cut this\n1:10 logo bigger\n2:00 music too loud\n3:00 grade too warm\nplease send friday"


def make(playhead=0.0, text="", **kw):
    fake = FakeNotes(playhead=playhead, **kw)
    return fake, fake.context(text=text)


def say(ctx, phrase):
    got = match(phrase)
    assert got, phrase
    ctx.text = phrase
    return run_command(*got, ctx=ctx)


class Loop(unittest.TestCase):
    def test_import_text_is_one_call_and_one_undo_group(self):
        fake, ctx = make()
        out = N.import_notes(ctx, text=NOTES)
        self.assertEqual(len(fake.called("nimbusNotesAdd")), 1)
        self.assertEqual([f for f, _ in fake.calls if f not in ("nimbusNotesAdd", "nimbusTimeline", "nimbusSnapshotTake")], [])
        self.assertIn("Added 4 notes", out)
        self.assertIn("1 general note with no time", out)
        self.assertIn("please send friday", out)
        self.assertEqual([(m["start"], m["color"]) for m in fake.markers], [(42, 1), (70, 4), (120, 6), (180, 2)])
        self.assertTrue(all(N.note_state(m) == "open" for m in fake.markers))
        from editing.core import HISTORY
        self.assertEqual(HISTORY.items[-1][:2], ("Import client notes", 4))

    def test_reimport_skips_duplicates(self):
        fake, ctx = make()
        N.import_notes(ctx, text=NOTES)
        out = N.import_notes(ctx, text=NOTES)
        self.assertIn("Added 0 notes", out)
        self.assertIn("4 already there", out)
        self.assertEqual(len(fake.markers), 4)

    def test_import_failure_is_reported(self):
        fake, ctx = make(fail_after=2)
        with self.assertRaises(SkillError) as e:
            N.import_notes(ctx, text=NOTES)
        self.assertIn("Added 2 of 4", str(e.exception))

    def test_import_no_times(self):
        fake, ctx = make()
        out = N.import_notes(ctx, text="just words here\nand more words")
        self.assertIn("No times in those notes", out)
        self.assertEqual(fake.markers, [])
        N.read_clipboard = lambda: ""
        try:
            with self.assertRaises(SkillError):
                N.import_notes(ctx, text="  \n  ")
        finally:
            N.read_clipboard = REAL_CLIPBOARD

    def test_import_from_file_and_clipboard(self):
        fake, ctx = make()
        out = N.import_notes(ctx, path=str(FIX / "frameio.csv"))
        self.assertIn("Added 3 notes", out)
        fake2, ctx2 = make()
        old = N.read_clipboard
        N.read_clipboard = lambda: "0:10 cut\n0:20 logo"
        try:
            self.assertIn("Added 2 notes", N.import_notes(ctx2))
            N.read_clipboard = lambda: ""
            with self.assertRaises(SkillError):
                N.import_notes(ctx2)
        finally:
            N.read_clipboard = old
        with self.assertRaises(SkillError):
            N.resolve_path("definitely-not-a-file-xyz.txt")

    def test_notes_past_the_end_are_said(self):
        _, ctx = make()
        self.assertIn("past the end of the sequence (10:00)", N.import_notes(ctx, text="0:10 cut\n20:00 logo"))

    def test_next_previous_and_state(self):
        fake, ctx = make()
        N.import_notes(ctx, text=NOTES)
        out = N.goto_note(ctx, "next")
        self.assertEqual(fake.timeline["playhead"], 42)
        self.assertIn("Note 1 of 4 at 0:42: cut this", out)
        ctx = fake.context()
        N.goto_note(ctx, "next")
        self.assertEqual(fake.timeline["playhead"], 70)
        N.goto_note(fake.context(), "previous")
        self.assertEqual(fake.timeline["playhead"], 42)
        self.assertIn("No open notes before here", N.goto_note(fake.context(), "previous"))
        fake.timeline["playhead"] = 999
        self.assertIn("No open notes after here", N.goto_note(fake.context(), "next"))

    def test_done_recolours_and_loop_state_round_trips(self):
        fake, ctx = make()
        N.import_notes(ctx, text=NOTES)
        N.goto_note(fake.context(), "next")
        out = N.set_note_state(fake.context(), "done")
        self.assertIn("Done: cut this at 0:42. 3 left", out)
        m = fake.markers[0]
        self.assertEqual((N.note_state(m), m["color"]), ("done", 0))
        # next note skips the done one
        fake.timeline["playhead"] = 0
        N.goto_note(fake.context(), "next")
        self.assertEqual(fake.timeline["playhead"], 70)
        self.assertEqual(N.count_notes(fake.context()), "3 of 4 notes left")
        self.assertIn("3 open notes: 1:10 logo bigger; 2:00 music too loud; 3:00 grade too warm", N.list_notes(fake.context()))
        # reopen puts the kind colour back
        fake.timeline["playhead"] = 42
        out = N.set_note_state(fake.context(), "open")
        self.assertIn("Reopened: cut this", out)
        self.assertEqual((N.note_state(fake.markers[0]), fake.markers[0]["color"]), ("open", 1))
        self.assertEqual(N.count_notes(fake.context()), "4 of 4 notes left")

    def test_done_needs_a_note_at_the_playhead(self):
        fake, ctx = make(playhead=500)
        N.import_notes(ctx, text=NOTES)
        with self.assertRaises(SkillError):
            N.set_note_state(fake.context(), "done")
        self.assertIn("Marked 4 notes", N.set_note_state(fake.context(), "done", "all"))
        self.assertEqual(N.count_notes(fake.context()), "All 4 notes are done")
        self.assertIn("All 4 notes are done", N.goto_note(fake.context(), "next"))

    def test_done_by_number(self):
        fake, ctx = make()
        N.import_notes(ctx, text=NOTES)
        self.assertIn("Done: logo bigger", N.set_note_state(fake.context(), "done", "2"))
        self.assertIn("already done", N.set_note_state(fake.context(), "done", "2"))
        with self.assertRaises(SkillError):
            N.set_note_state(fake.context(), "done", "9")

    def test_clear_only_removes_done_nimbus_notes(self):
        fake, ctx = make()
        fake.markers.append({"index": 0, "name": "my own", "comment": "[nimbus-note-ish] not ours", "start": 5, "end": 5,
                             "duration": 0, "color": 1, "type": "comment"})
        N.import_notes(ctx, text=NOTES)
        N.set_note_state(fake.context(), "done", "all")
        self.assertIn("Cleared 4 notes that were done", N.clear_notes(fake.context(), "done"))
        self.assertEqual([m["name"] for m in fake.markers], ["my own"])
        self.assertIn("No done notes", N.clear_notes(fake.context(), "done"))
        N.import_notes(fake.context(), text="0:10 cut")
        self.assertEqual(N.clear_notes(fake.context(), "all"), "Cleared 1 note")
        self.assertEqual([m["name"] for m in fake.markers], ["my own"])

    def test_export_files(self):
        fake, ctx = make()
        N.import_notes(ctx, text="0:42-0:50 cut this\nRiya: 1:10 logo, bigger\n2:00 music too loud")
        N.set_note_state(fake.context(), "done", "3")
        with tempfile.TemporaryDirectory() as d:
            os.environ["NIMBUS_NOTES_DIR"] = d
            try:
                out = N.export_notes(fake.context())
                files = sorted(os.listdir(d))
                self.assertEqual([f.rsplit(".", 1)[1] for f in files], ["csv", "md"])
                self.assertIn("3 notes (2 open, 1 done)", out)
                rows_ = list(csv.reader(Path(d, files[0]).read_text(encoding="utf-8-sig").splitlines()))
                self.assertEqual(rows_[0], ["status", "timecode", "seconds", "end_seconds", "kind", "author", "note"])
                self.assertEqual(rows_[1], ["open", "00:00:42:00", "42.0", "50.0", "cut", "", "cut this"])
                self.assertEqual(rows_[2], ["open", "00:01:10:00", "70.0", "", "text", "Riya", "logo, bigger"])
                self.assertEqual(rows_[3][0], "done")
                md = Path(d, files[1]).read_text(encoding="utf-8")
                self.assertIn("## Open (2)", md)
                self.assertIn("- [ ] 0:42-0:50 [cut] cut this", md)
                self.assertIn("- [x] 2:00 [audio] music too loud", md)
                N.export_notes(fake.context())          # a second export never overwrites
                self.assertEqual(len(os.listdir(d)), 4)
            finally:
                os.environ.pop("NIMBUS_NOTES_DIR", None)

    def test_export_without_notes(self):
        _, ctx = make()
        with self.assertRaises(SkillError):
            N.export_notes(ctx)


class Commands(unittest.TestCase):
    def test_phrases(self):
        fake, ctx = make()
        self.assertIn("Added 2 notes", say(ctx, "import notes: 0:42 Cut This, 1:10 Logo Bigger"))
        self.assertEqual(fake.markers[0]["name"], "Cut This")             # raw text, not lower-cased
        self.assertIn("Note 1 of 2", say(fake.context(), "next note"))
        self.assertIn("Done: Cut This", say(fake.context(), "mark this note done"))
        self.assertIn("1 of 2 notes left", say(fake.context(), "how many notes left"))
        self.assertIn("1 open note", say(fake.context(), "list open notes"))
        self.assertIn("Reopened", say(fake.context(), "reopen this note"))
        say(fake.context(), "note done")
        self.assertIn("Cleared 1 note", say(fake.context(), "clear done notes"))
        self.assertEqual(len(fake.markers), 1)

    def test_import_from_file_phrase_keeps_case_and_path(self):
        fake, ctx = make()
        out = say(ctx, f"import notes from {FIX / 'whatsapp.txt'}")
        self.assertIn("Added 4 notes", out)
        self.assertEqual(match("import notes from the clipboard")[0].name, "notes_import")
        self.assertEqual(match("import these notes")[0].name, "notes_import")
        self.assertEqual(match("paste client notes")[0].name, "notes_import")
        self.assertEqual(match("previous note")[0].name, "notes_previous")
        self.assertEqual(match("export notes")[0].name, "notes_export")

    def test_tools_registered_and_run(self):
        for t in ("notes_import", "notes_next", "notes_done", "notes_export"):
            self.assertIn(t, editing.TOOLS)
        fake, ctx = make()
        self.assertIn("Added 2 notes", run_tool("notes_import", {"text": "0:10 cut\n0:20 logo"}, ctx=ctx))
        self.assertIn("Note 1 of 2", run_tool("notes_next", {"direction": "next"}, ctx=fake.context()))
        self.assertIn("2 open notes", run_tool("notes_next", {"direction": "list"}, ctx=fake.context()))
        self.assertIn("2 of 2", run_tool("notes_next", {"direction": "count"}, ctx=fake.context()))
        self.assertIn("Done: cut", run_tool("notes_done", {}, ctx=fake.context()))
        self.assertIn("Cleared 2", run_tool("notes_done", {"action": "clear_all"}, ctx=fake.context()))
        with self.assertRaises(SkillError):
            run_tool("notes_done", {"action": "burn"}, ctx=fake.context())


class Host(unittest.TestCase):
    def test_jsx_against_fake_marker_collection(self):
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.run(["node", os.path.join(root, "tests", "editing_notes.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
