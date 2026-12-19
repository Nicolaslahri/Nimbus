import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice"))
import endpoint  # noqa: E402

RATE = 16000


def pcm(secs, amp):
    n = int(RATE * secs)
    t = np.arange(n) / RATE
    return (np.sin(2 * np.pi * 220 * t) * amp * 32767).astype(np.int16).tobytes() if amp else b"\0\0" * n


def tuning(**kw):
    os.environ.pop("NIMBUS_PROBE_MS", None)
    t = endpoint.Tuning()
    for k, v in kw.items():
        setattr(t, k, v)
    return t


class Run:
    """Feeds frames the way listen.py does and records what came out, with the time (s of audio) of each event."""

    def __init__(self, tun=None, answer=None):
        self.ep = endpoint.Endpointer(tun or tuning())
        self.t = 0.0
        self.events = []
        self.answer = answer  # text to report for the first probe, or None for no answer

    def play(self, secs, amp):
        for _ in range(int(round(secs * 50))):
            for kind, val in self.ep.feed(pcm(0.02, amp)):
                self.events.append((kind, val, round(self.t, 2)))
                if kind == "probe" and self.answer is not None:
                    self.ep.hint(val[0], self.answer)
            self.t += 0.02

    def kinds(self):
        return [e[0] for e in self.events]

    def end(self):
        return next((e for e in self.events if e[0] == "end"), None)


class Endpointing(unittest.TestCase):
    def test_default_waits_the_full_time(self):
        r = Run()
        r.play(0.5, 0.0); r.play(1.0, 0.3); r.play(2.0, 0.0)
        end = r.end()
        self.assertIsNotNone(end)
        self.assertAlmostEqual(end[2] - 1.5, 1.1, delta=0.05)
        self.assertEqual(end[1]["reason"], "silence")

    def test_short_noise_is_not_an_utterance(self):
        r = Run()
        r.play(0.5, 0.0); r.play(0.05, 0.3); r.play(2.0, 0.0)
        self.assertNotIn("start", r.kinds())

    def test_probe_sent_once_after_probe_ms(self):
        r = Run()
        r.play(0.2, 0.0); r.play(1.0, 0.3); r.play(0.5, 0.0)
        probes = [e for e in r.events if e[0] == "probe"]
        self.assertEqual(len(probes), 1)
        self.assertAlmostEqual(probes[0][2] - 1.2, 0.3, delta=0.05)
        token, audio = probes[0][1]
        self.assertEqual(audio.dtype, np.float32)
        self.assertGreater(audio.size, RATE)

    def test_finished_sentence_ends_early(self):
        r = Run(answer="Open Spotify.")
        r.play(0.2, 0.0); r.play(1.0, 0.3); r.play(2.0, 0.0)
        end = r.end()
        self.assertAlmostEqual(end[2] - 1.2, 0.8, delta=0.05)
        self.assertEqual(end[1]["reason"], "early")
        self.assertIsNotNone(end[1]["token"])

    def test_one_shot_command_ends_fastest(self):
        r = Run(answer="Pause.")
        r.play(0.2, 0.0); r.play(0.6, 0.3); r.play(2.0, 0.0)
        end = r.end()
        self.assertAlmostEqual(end[2] - 0.8, 0.45, delta=0.05)

    def test_unfinished_text_keeps_the_long_wait(self):
        for text in ("Open Spotify and", "Play", "turn the volume to,", "Hmm"):
            r = Run(answer=text)
            r.play(0.2, 0.0); r.play(1.0, 0.3); r.play(2.0, 0.0)
            self.assertAlmostEqual(r.end()[2] - 1.2, 1.1, delta=0.05, msg=text)

    def test_no_answer_falls_back(self):
        r = Run(answer=None)
        r.play(0.2, 0.0); r.play(1.0, 0.3); r.play(2.0, 0.0)
        self.assertAlmostEqual(r.end()[2] - 1.2, 1.1, delta=0.05)

    def test_speech_after_probe_invalidates_it(self):
        r = Run(answer="Open Spotify.")
        r.play(0.2, 0.0); r.play(1.0, 0.3)
        r.play(0.4, 0.0)       # past the probe point, then more speech before the 0.8 s
        r.play(1.0, 0.3)
        r.play(2.0, 0.0)
        ends = [e for e in r.events if e[0] == "end"]
        self.assertEqual(len(ends), 1)
        self.assertGreater(ends[0][1]["secs"], 2.5)  # both pieces of speech in one utterance
        self.assertEqual(len([e for e in r.events if e[0] == "probe"]), 2)

    def test_late_answer_after_speech_resumed_is_ignored(self):
        r = Run(answer=None)
        r.play(0.2, 0.0); r.play(1.0, 0.3); r.play(0.4, 0.0)
        token = [e for e in r.events if e[0] == "probe"][0][1][0]
        r.play(0.5, 0.3)
        r.ep.hint(token, "Pause.")  # stale
        r.play(2.0, 0.0)
        self.assertAlmostEqual(r.end()[1]["secs"], 0.3 + 1.0 + 0.4 + 0.5 + 1.1, delta=0.15)

    def test_probe_off(self):
        os.environ["NIMBUS_PROBE_MS"] = "0"
        try:
            t = endpoint.Tuning()
        finally:
            os.environ.pop("NIMBUS_PROBE_MS")
        r = Run(t, answer="Pause.")
        r.play(0.2, 0.0); r.play(1.0, 0.3); r.play(2.0, 0.0)
        self.assertNotIn("probe", r.kinds())
        self.assertAlmostEqual(r.end()[2] - 1.2, 1.1, delta=0.05)

    def test_long_speech_is_cut(self):
        t = tuning(max_bytes=RATE * 2 * 3)  # a tone this long would also become "the room" (the floor follows it)
        r = Run(t)
        r.play(0.2, 0.0); r.play(4.0, 0.3)
        end = r.end()
        self.assertEqual(end[1]["reason"], "max")
        self.assertAlmostEqual(end[1]["secs"], 3.0, delta=0.1)
        self.assertEqual(endpoint.Tuning().max_bytes, RATE * 2 * 12)

    def test_odd_chunk_sizes(self):
        ep = endpoint.Endpointer(tuning())
        data = pcm(0.3, 0.0) + pcm(1.0, 0.3) + pcm(2.0, 0.0)
        got = []
        for i in range(0, len(data), 1234):  # not a multiple of the frame size
            got += ep.feed(data[i:i + 1234])
        self.assertEqual([e[0] for e in got if e[0] in ("start", "end")], ["start", "end"])


class Classify(unittest.TestCase):
    def test_kinds(self):
        c = endpoint.classify
        self.assertEqual(c("Pause."), "safe")
        self.assertEqual(c("Nimbus, pause the music."), "safe")
        self.assertEqual(c("Next song"), "safe")
        self.assertEqual(c("Open Spotify."), "done")
        self.assertEqual(c("What's eating my GPU?"), "done")
        self.assertEqual(c("Play."), "open")
        self.assertEqual(c("Play some lo-fi and."), "open")
        self.assertEqual(c("Open"), "open")
        self.assertEqual(c(""), "open")
        self.assertEqual(c("Set a timer for ten minutes,"), "open")
        self.assertEqual(c("Hello."), "open")  # a single word that is not a command
        self.assertEqual(c("Good afternoon, this is Ashford, calling on behalf of Master Nicholas, and one more thing."), "open")
        self.assertEqual(c("Open Spotify. Then play lo-fi."), "open")  # two sentences: more may follow


class SafeListMatchesDaemon(unittest.TestCase):
    def test_every_safe_phrase_is_an_instant_command(self):
        try:
            sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            import nimbusd
        except Exception as e:  # noqa: BLE001  (no GUI libraries here)
            self.skipTest(f"nimbusd not importable: {e}")
        for p in endpoint.SAFE_PHRASES:
            self.assertIsNotNone(nimbusd.fast_path(p, nimbusd._NoBridge()), p)


if __name__ == "__main__":
    unittest.main()
