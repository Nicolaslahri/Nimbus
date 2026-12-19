import array
import json
import os
import stat
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import meeting_capture as mc  # noqa: E402

RATE = mc.RATE


def tone(secs: float, amp: int = 8000) -> bytes:
    n = int(RATE * secs)
    return b"".join(struct.pack("<h", amp if i % 2 else -amp) for i in range(n))


def quiet(secs: float) -> bytes:
    return b"\x00\x00" * int(RATE * secs)


def chunks(pcm: bytes, size: int = mc.CHUNK) -> list[bytes]:
    return [pcm[i:i + size] for i in range(0, len(pcm), size)]


class FakeSource(mc.Source):
    """Hands out prepared chunks, waits for release(), then ends (like a pipe that closes)."""

    def __init__(self, name, data, fail_start=None):
        self.name, self.data, self.fail_start = name, list(data), fail_start
        self.started = self.stopped = False
        self.ended = threading.Event()

    def start(self):
        if self.fail_start:
            raise mc.CaptureError(self.fail_start)
        self.started = True

    def read(self, n):
        if self.data:
            return self.data.pop(0)
        self.ended.wait(timeout=5)
        return b""

    def stop(self):
        self.stopped = True
        self.ended.set()


class FakeTranscriber(mc.Transcriber):
    """The words depend on how loud the clip is, so each track gets its own text."""

    def __init__(self):
        self.calls = 0

    def transcribe(self, pcm):
        self.calls += 1
        peak = max(array.array("h", pcm))
        return {8000: "hello from the mic", 12000: "hello from the call"}.get(peak, "?")


def text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def load(path):
    return json.loads(text(path))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def pcm_for(*parts) -> list[bytes]:
    return chunks(b"".join(parts))


class SegmenterTests(unittest.TestCase):
    def test_cuts_speech_between_silences(self):
        seg = mc.Segmenter()
        out = []
        for c in chunks(quiet(1.0) + tone(1.5) + quiet(1.0) + tone(0.8) + quiet(1.0)):
            out += seg.feed(c)
        self.assertEqual(len(out), 2)
        (s1, e1, p1), (s2, e2, p2) = out
        self.assertAlmostEqual(s1, 0.8, delta=0.15)  # 1.0 s of silence, 0.2 s pre-roll
        self.assertGreater(e1 - s1, 1.5)
        self.assertGreater(s2, e1)
        self.assertEqual(len(p1) // 2, round((e1 - s1) / 0.03) * 480)

    def test_blips_are_ignored_and_flush_finishes_open_utterance(self):
        seg = mc.Segmenter()
        out = []
        for c in chunks(quiet(0.5) + tone(0.06) + quiet(1.0)):
            out += seg.feed(c)
        self.assertEqual(out, [])
        for c in chunks(tone(1.0)):
            out += seg.feed(c)
        self.assertEqual(out, [])
        self.assertIsNotNone(seg.flush())

    def test_long_speech_is_split(self):
        seg = mc.Segmenter(max_s=2.0)
        out = []
        for c in chunks(tone(5.0)):
            out += seg.feed(c)
        self.assertGreaterEqual(len(out), 2)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def session(self, mic, system, **kw):
        srcs = {"mic": FakeSource("mic", mic)}
        if system is not None:
            srcs["system"] = FakeSource("system", system, fail_start=kw.pop("system_fail", None))
        return mc.Session(self.tmp.name, kw.pop("title", "Weekly sync"), kw.pop("kind", "meeting"), srcs,
                          kw.pop("transcriber", FakeTranscriber()), clock=kw.pop("clock", Clock()), **kw)

    def wait_lines(self, s, n):
        for _ in range(200):
            if s.status()["lines"] >= n:
                return
            threading.Event().wait(0.02)

    def test_two_tracks_labelled_and_files_written(self):
        mic = pcm_for(quiet(0.5), tone(1.0, 8000), quiet(1.0))
        system = pcm_for(quiet(2.0), tone(1.0, 12000), quiet(1.0))
        clock = Clock()
        s = self.session(mic, system, clock=clock)
        s.start()
        self.wait_lines(s, 2)
        clock.t += 75
        s.bookmark("budget question")
        clock.t += 45
        res = s.stop()
        self.assertTrue(res["complete"])
        doc = load(res["json"])
        self.assertEqual([(e["speaker"], e["text"]) for e in doc["entries"]],
                         [("You", "hello from the mic"), ("Them", "hello from the call")])
        self.assertLess(doc["entries"][0]["start"], doc["entries"][1]["start"])
        self.assertEqual(doc["speakers"], {"mic": "You", "system": "Them"})
        self.assertEqual(doc["bookmarks"][0]["at"], 75.0)
        self.assertEqual(doc["bookmarks"][0]["note"], "budget question")
        self.assertEqual(doc["duration"], 120.0)
        self.assertFalse(doc["recording"])
        md = text(res["md"])
        self.assertIn("**[00:00:00] You:** hello from the mic", md)
        self.assertIn("Them:** hello from the call", md)
        self.assertIn("- [00:01:15] budget question", md)
        self.assertIn("# Weekly sync", md)
        self.assertRegex(os.path.basename(res["folder"]), r"^\d{4}-\d{2}-\d{2}-weekly-sync$")
        self.assertEqual(res["audio"], [])  # no audio kept by default
        self.assertFalse(os.path.exists(os.path.join(res["folder"], "mic.wav")))

    @unittest.skipIf(sys.platform.startswith("win"), "POSIX permissions")
    def test_private_permissions(self):
        s = self.session(pcm_for(tone(1.0), quiet(1.0)), None)
        s.start()
        res = s.stop()
        self.assertEqual(stat.S_IMODE(os.stat(res["json"]).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(res["folder"]).st_mode), 0o700)

    def test_one_track_missing_still_records(self):
        s = self.session(pcm_for(tone(1.0), quiet(1.0)), pcm_for(quiet(1.0)), system_fail="no loopback")
        s.start()
        self.assertEqual(s.live, ["mic"])
        res = s.stop()
        doc = load(res["json"])
        self.assertEqual(doc["unavailable"], {"system": "no loopback"})
        self.assertIn("The system track was not recorded", text(res["md"]))

    def test_all_tracks_failing_raises(self):
        s = mc.Session(self.tmp.name, "x", "meeting", {"mic": FakeSource("mic", [], fail_start="no mic")}, None)
        with self.assertRaises(mc.CaptureError):
            s.start()

    def test_no_transcriber_keeps_audio(self):
        s = self.session(pcm_for(tone(1.0), quiet(1.0)), None, transcriber=None)
        s.start()
        res = s.stop()
        self.assertEqual(res["audio"], ["mic"])
        self.assertTrue(os.path.getsize(os.path.join(res["folder"], "mic.wav")) > 1000)
        doc = load(res["json"])
        self.assertTrue(any("No speech model" in n for n in doc["notes"]))

    def test_keep_audio_option(self):
        s = self.session(pcm_for(tone(1.0), quiet(1.0)), None, keep_audio=True)
        s.start()
        self.assertEqual(s.stop()["audio"], ["mic"])

    def test_folder_names_do_not_collide(self):
        a = self.session(pcm_for(quiet(0.2)), None)
        a.start()
        a.stop()
        b = self.session(pcm_for(quiet(0.2)), None)
        self.assertTrue(b.folder.endswith("-2"))

    def test_transcriber_error_is_reported_not_fatal(self):
        class Boom(mc.Transcriber):
            def transcribe(self, pcm):
                raise RuntimeError("model missing")
        s = self.session(pcm_for(tone(1.0), quiet(1.0)), None, transcriber=Boom())
        s.start()
        res = s.stop()
        self.assertEqual(res["lines"], 0)
        self.assertEqual(s.errors["speech"], "model missing")
        self.assertIn("Nothing was transcribed", text(res["md"]))

    def test_stop_twice_is_harmless(self):
        s = self.session(pcm_for(quiet(0.2)), None)
        s.start()
        self.assertIs(s.stop(), s.stop())


class MarkdownTests(unittest.TestCase):
    def test_bookmarks_interleave_with_lines(self):
        doc = {"title": "T", "date": "2026-01-02", "duration": 100, "speakers": {"mic": "You"}, "recording": False,
               "bookmarks": [{"at": 30, "note": "", "n": 1}], "notes": [], "unavailable": {},
               "entries": [{"start": 10, "speaker": "You", "text": "a"}, {"start": 50, "speaker": "You", "text": "b"}]}
        md = mc.to_markdown(doc)
        self.assertLess(md.index("a\n"), md.index("> Bookmark 1"))
        self.assertLess(md.index("> Bookmark 1"), md.index("**[00:00:50]"))


class SourceTests(unittest.TestCase):
    def test_pw_record_wav_header_is_dropped(self):
        header = b"RIFF" + b"\x00" * 4 + b"WAVEfmt " + b"\x00" * 20 + b"data" + b"\xff\xff\xff\xff"
        src = mc.ProcSource("mic", ["x"], wav=True)
        src.proc = mock.Mock()
        src.proc.stdout.read.return_value = header + b"\x01\x02\x03\x04"
        self.assertEqual(src.read(100), b"\x01\x02\x03\x04")

    def test_linux_uses_parec_with_monitor(self):
        with mock.patch.object(mc, "WIN", False), mock.patch.object(mc, "MAC", False), \
                mock.patch.object(mc, "_which", lambda t: t == "parec"), mock.patch.object(mc, "_default_sink", return_value="alsa_out.analog"):
            srcs, notes = mc.build_sources({})
        self.assertEqual(srcs["mic"].cmd[0], "parec")
        self.assertEqual(srcs["system"].cmd[-2:], ["-d", "alsa_out.analog.monitor"])
        self.assertEqual(notes, [])

    def test_linux_falls_back_to_pw_record_then_errors(self):
        with mock.patch.object(mc, "WIN", False), mock.patch.object(mc, "MAC", False), \
                mock.patch.object(mc, "_which", lambda t: t == "pw-record"):
            srcs, _ = mc.build_sources({"meeting_monitor": "bluez_sink"})
        self.assertIn("stream.capture.sink=true", srcs["system"].cmd)
        self.assertIn("bluez_sink", srcs["system"].cmd)
        with mock.patch.object(mc, "WIN", False), mock.patch.object(mc, "MAC", False), mock.patch.object(mc, "_which", lambda t: False):
            with self.assertRaises(mc.CaptureError):
                mc.build_sources({})

    def test_windows_and_mac_adapters(self):
        with mock.patch.object(mc, "WIN", True):
            srcs, _ = mc.build_sources({})
        self.assertIsInstance(srcs["mic"], mc.SoundDeviceMic)
        self.assertIsInstance(srcs["system"], mc.WinLoopback)
        with mock.patch.object(mc, "WIN", False), mock.patch.object(mc, "MAC", True):
            srcs, notes = mc.build_sources({})
        self.assertEqual(list(srcs), ["mic"])
        self.assertTrue(notes)

    def test_queue_source_ends_after_stop(self):
        q = mc.QueueSource("x")
        q.push(b"abcdef")
        self.assertEqual(q.read(4), b"abcd")
        q.stop()
        self.assertEqual(q.read(10), b"ef")
        self.assertEqual(q.read(10), b"")


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.srcs = {"mic": FakeSource("mic", pcm_for(tone(1.0, 8000), quiet(1.0))),
                     "system": FakeSource("system", pcm_for(quiet(0.5), tone(1.0, 12000), quiet(1.0)))}
        self.m = mc.Manager()
        self.m.configure({"meeting_dir": self.tmp.name})
        self.m.make_sources = lambda cfg: (self.srcs, [])
        self.m.make_transcriber = lambda cfg: FakeTranscriber()

    def test_start_mark_stop(self):
        r = self.m.handle({"what": "start", "kind": "lecture", "title": "Physics 101"})
        self.assertTrue(self.m.active())
        self.assertTrue(r["card"]["recording"])
        self.assertEqual(r["card"]["title"], "Recording lecture")
        self.assertEqual([a["what"] for a in r["card"]["actions"]], ["meeting_mark", "meeting_stop"])
        self.assertIn("Already", self.m.handle({"what": "start"})["say"])
        self.assertTrue(self.m.handle({"what": "mark", "note": "exam hint"})["say"].startswith("Marked"))
        done = self.m.handle({"what": "stop"})
        self.assertFalse(self.m.active())
        self.assertTrue(done["card"]["title"].startswith("Lecture saved"))
        self.assertEqual(done["card"]["actions"][0]["what"], "open")
        doc = load(os.path.join(self.m.session.folder, "transcript.json"))
        self.assertEqual(doc["title"], "Physics 101")
        self.assertEqual(len(doc["bookmarks"]), 1)
        self.assertEqual(len(doc["entries"]), 2)
        self.assertEqual(self.m.handle({"what": "stop"})["say"], "I'm not recording")
        self.assertEqual(self.m.handle({"what": "mark"})["say"], "I'm not recording")

    def test_toggle_and_card_action_emit(self):
        events = []
        emit = lambda ev, d: events.append((ev, d))  # noqa: E731
        mc.MANAGER, old = self.m, mc.MANAGER
        try:
            mc.card_action("meeting_toggle", None, emit)
            self.assertTrue(self.m.active())
            mc.card_action("meeting_toggle", None, emit)
            self.assertFalse(self.m.active())
        finally:
            mc.MANAGER = old
        kinds = [e[0] for e in events]
        self.assertIn("card", kinds)
        self.assertIn("say", kinds)

    def test_start_failure_is_a_spoken_error(self):
        self.m.make_sources = lambda cfg: ({"mic": FakeSource("mic", [], fail_start="no mic")}, [])
        r = self.m.handle({"what": "start"})
        self.assertIn("Couldn't record: no mic", r["say"])
        self.assertFalse(self.m.active())


class QuickPhraseTests(unittest.TestCase):
    def match(self, text, recording=False):
        import quick
        with mock.patch.object(mc, "active", return_value=recording):
            return quick.match(text)

    def test_start_phrases(self):
        for t, kind in [("start meeting notes", "meeting"), ("record lecture", "lecture"), ("Nimbus, take meeting notes", "meeting"),
                        ("start recording the meeting", "meeting"), ("record this lecture", "lecture"), ("record the call", "call")]:
            m = self.match(t)
            self.assertIsNotNone(m, t)
            self.assertEqual((m[1]["do"], m[1]["what"], m[1]["kind"]), ("meeting", "start", kind), t)
        self.assertEqual(self.match("start meeting notes called budget review")[1]["title"], "budget review")

    def test_stop_and_mark_only_while_recording(self):
        for t in ("stop recording", "end the meeting", "stop the lecture"):
            m = self.match(t)  # outside a recording "stop recording" may mean OBS, never a meeting
            self.assertTrue(m is None or m[1]["do"] != "meeting", t)
            self.assertEqual(self.match(t, True)[1]["what"], "stop", t)
        m = self.match("mark this")  # outside a recording it may mean a clip marker, never a meeting bookmark
        self.assertTrue(m is None or m[1]["do"] != "meeting")
        self.assertEqual(self.match("mark this", True)[1], {"do": "meeting", "what": "mark", "note": ""})
        self.assertEqual(self.match("bookmark: the deadline", True)[1]["note"], "the deadline")
        self.assertIsNone(self.match("mark thistle", True))

    def test_does_not_steal_other_commands(self):
        for t in ("record my screen", "what's my next meeting", "start a timer for 5 minutes"):
            m = self.match(t, True)
            self.assertTrue(m is None or m[1]["do"] != "meeting", t)

    def test_nimbusd_fast_path_routes_it(self):
        import nimbusd
        got = nimbusd.fast_path("start meeting notes", mock.Mock(up=False))
        self.assertEqual(got[1][0]["do"], "quick")
        self.assertEqual(got[1][0]["args"]["do"], "meeting")

    def test_quick_run_emits_card_and_say(self):
        import quick
        events = []
        with mock.patch.object(mc.MANAGER, "handle", return_value={"say": "Recording the meeting", "card": {"type": "info"}}):
            quick.run({"do": "meeting", "what": "start"}, lambda ev, d: events.append(ev))
        self.assertEqual(events, ["card", "say"])


class DetectionTests(unittest.TestCase):
    def test_detect_call(self):
        w = lambda cls, title: {"class": cls, "title": title}  # noqa: E731
        self.assertEqual(mc.detect_call([w("zoom", "Zoom Meeting")], []), "Zoom")
        self.assertEqual(mc.detect_call([w("firefox", "Meet - abc-defg-hij - Mozilla Firefox")], []), "Google Meet")
        self.assertIsNone(mc.detect_call([w("kitty", "Meet - notes.txt")], []))
        self.assertEqual(mc.detect_call([w("discord", "#general - Discord")], []), None)
        self.assertEqual(mc.detect_call([w("discord", "#general - Discord")], ["Discord"]), "Discord")
        self.assertIsNone(mc.detect_call([w("firefox", "YouTube")], []))

    def test_offerer_offers_once_per_call_and_respects_no(self):
        m = mc.Manager()
        seen = []
        calls = iter(["Zoom", "Zoom", None, None, "Zoom", "Zoom"])
        now = [0.0]
        o = mc.Offerer(lambda ev, d: seen.append(d), m, detect=lambda: next(calls), clock=lambda: now[0])
        self.assertEqual(o.step(), "Zoom")
        self.assertIsNone(o.step())  # same call: not again
        o.step(); o.step()  # the call ended
        self.assertEqual(o.step(), "Zoom")  # next call offered again
        self.assertEqual(len(seen), 2)
        self.assertEqual([a["what"] for a in seen[0]["actions"]], ["meeting_offer_no", "meeting_start"])
        self.assertTrue(seen[0]["text"].find("nothing is uploaded") > 0)

    def test_offerer_stays_quiet_while_recording_or_declined(self):
        m = mc.Manager()
        o = mc.Offerer(lambda ev, d: self.fail("offered"), m, detect=lambda: "Zoom", clock=lambda: 100.0)
        m.declined["Zoom"] = 50.0
        self.assertIsNone(o.step())
        m.declined.clear()
        m.session = mock.Mock(stop_ev=mock.Mock(is_set=lambda: False))
        self.assertIsNone(o.step())

    def test_auto_offer_is_off_by_default(self):
        self.assertIsNone(mc.start_offers({}, lambda *a: None))


if __name__ == "__main__":
    unittest.main()
