"""Talkback output: sink, devices, ducking, self-voice signalling. Never plays audio."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from voice.talkback.core import Audio, SpeechQueue, TalkbackConfig
from voice.talkback.testing import FakeEngine
from voice.talkback.output import (FakeBackend, OutputDevice, PipeBackend, SpeakerSink, list_output_devices,
                                   resample_s16, resolve_device, scale_s16)
from voice.talkback.ducking import Ducker
from voice.talkback.selfvoice import SelfVoiceSignal, chain, is_speaking


def pcm(ms, rate=24000, val=1000):
    return (val.to_bytes(2, "little", signed=True)) * int(rate * ms / 1000)


class Helpers(unittest.TestCase):
    def test_scale(self):
        self.assertEqual(scale_s16(pcm(10), 1.0), pcm(10))
        self.assertEqual(scale_s16(pcm(10), 0.5), pcm(10, val=500))
        self.assertEqual(scale_s16(pcm(10), 0.0), pcm(10, val=0))
        self.assertEqual(scale_s16(pcm(10, val=30000), 2.0), pcm(10, val=32767))

    def test_resample(self):
        out = resample_s16(pcm(100, 24000), 24000, 48000)
        self.assertEqual(len(out), len(pcm(100, 48000)))
        self.assertEqual(resample_s16(b"", 1, 2), b"")

    def test_resolve_device(self):
        devs = [OutputDevice("0", "HDA Intel PCH", True), OutputDevice("3", "Razer USB Headset")]
        self.assertIsNone(resolve_device(None, devs))
        self.assertIsNone(resolve_device("default", devs))
        self.assertEqual(resolve_device("3", devs), "3")
        self.assertEqual(resolve_device("razer", devs), "3")
        self.assertEqual(resolve_device("hda intel pch", devs), "0")
        self.assertIsNone(resolve_device("missing", devs))

    def test_list_devices_pactl_fallback(self):
        class Boom:
            @property
            def default(self):
                raise RuntimeError

        def runner(cmd):
            if cmd[1] == "get-default-sink":
                return "sink_b\n"
            return "1\tsink_a\tx\ts16le\tSUSPENDED\n2\tsink_b\tx\ts16le\tRUNNING\n"
        if sys.platform != "win32":
            devs = list_output_devices(runner=runner, sd=Boom())
            self.assertEqual([d.id for d in devs], ["sink_a", "sink_b"])
            self.assertTrue(devs[1].default)

    def test_list_devices_sounddevice(self):
        class Sd:
            class default:
                device = (0, 1)
            @staticmethod
            def query_hostapis():
                return [{"name": "ALSA"}]
            @staticmethod
            def query_devices():
                return [{"name": "mic", "max_output_channels": 0, "hostapi": 0},
                        {"name": "speakers", "max_output_channels": 2, "hostapi": 0}]
        devs = list_output_devices(sd=Sd)
        self.assertEqual([(d.id, d.name, d.default) for d in devs], [("1", "speakers", True)])


class SinkTests(unittest.TestCase):
    def sink(self, **kw):
        b = FakeBackend(**kw)
        return SpeakerSink(backend=b, devices=lambda: [OutputDevice("7", "Headset")]), b

    def test_lazy_open_and_device(self):
        s, b = self.sink()
        s.open("headset")
        self.assertEqual(b.opened, [])
        s.write(Audio(pcm(100)))
        self.assertEqual(b.opened, [(24000, "7")])
        self.assertEqual(b.bytes_written, len(pcm(100)))
        self.assertTrue(all(len(w) <= int(24000 * 0.04) * 2 for w in b.writes))

    def test_unknown_device_uses_default(self):
        s, b = self.sink()
        s.open("nope")
        s.write(Audio(pcm(50)))
        self.assertEqual(b.opened[0][1], None)

    def test_volume(self):
        s, b = self.sink()
        s.set_volume(0.5)
        s.write(Audio(pcm(40)))
        self.assertEqual(b"".join(b.writes), pcm(40, val=500))
        s.set_volume(7)
        self.assertEqual(s._volume, 1.0)

    def test_resamples_when_device_rate_differs(self):
        s, b = self.sink(rate=48000)
        s.write(Audio(pcm(100, 24000)))
        self.assertEqual(b.bytes_written, len(pcm(100, 48000)))

    def test_instant_stop_and_reuse(self):
        s, b = self.sink(block_s=0.04)
        done = threading.Event()
        threading.Thread(target=lambda: (s.write(Audio(pcm(2000))), done.set()), daemon=True).start()
        time.sleep(0.15)
        t = time.monotonic()
        s.stop()
        self.assertTrue(done.wait(0.2))
        self.assertLess(time.monotonic() - t, 0.1)
        n = b.bytes_written
        self.assertLess(n, len(pcm(2000)) // 4)
        time.sleep(0.1)
        self.assertEqual(b.bytes_written, n)
        s.write(Audio(pcm(40)))                       # reusable after stop
        self.assertEqual(b.bytes_written, n + len(pcm(40)))

    def test_drain_waits_then_stop_releases(self):
        s, b = self.sink()
        s.write(Audio(pcm(300)))
        t = time.monotonic()
        s.drain()
        self.assertGreater(time.monotonic() - t, 0.15)
        s.write(Audio(pcm(3000)))
        threading.Timer(0.1, s.stop).start()
        t = time.monotonic()
        s.drain()
        self.assertLess(time.monotonic() - t, 0.5)

    def test_pcm_tap(self):
        s, b = self.sink()
        seen = []
        s.pcm_tap = lambda p, r, t: seen.append((len(p), r, t))
        s.write(Audio(pcm(100)))
        self.assertEqual(sum(x[0] for x in seen), len(pcm(100)))
        self.assertEqual(seen[0][1], 24000)
        self.assertTrue(all(b2[2] >= a[2] for a, b2 in zip(seen, seen[1:])))
        s.pcm_tap = lambda *a: 1 / 0                  # a broken tap never breaks playback
        s.write(Audio(pcm(40)))

    def test_open_failure_raises_then_retries(self):
        s, b = self.sink(fail_open=1)
        with self.assertRaises(RuntimeError):
            s.write(Audio(pcm(40)))
        s.write(Audio(pcm(40)))
        self.assertEqual(b.bytes_written, len(pcm(40)))

    def test_works_under_speech_queue(self):
        s, b = self.sink()
        q = SpeechQueue(FakeEngine(pieces=2, piece_ms=100), s, TalkbackConfig(enabled=True))
        q.start()
        q.say("Good evening, sir. All systems are running.")
        self.assertTrue(q.wait_idle(5))
        self.assertGreater(b.bytes_written, 0)
        q.close()


class FakePipe:
    def __init__(self):
        self.written = bytearray()
        self.killed = False
        self.pid = 4242
        self.stdin = self

    def write(self, d):
        if self.killed:
            raise BrokenPipeError
        self.written += d

    def close(self): pass
    def poll(self): return 1 if self.killed else None
    def kill(self): self.killed = True
    def wait(self, timeout=None): return 0


class PipeTests(unittest.TestCase):
    def mk(self, tool="pw-play"):
        procs, cmds = [], []

        def popen(cmd, **kw):
            cmds.append(cmd)
            p = FakePipe()
            procs.append(p)
            return p
        return PipeBackend(tool, popen=popen, which=lambda n: n), procs, cmds

    def test_pw_play_command(self):
        b, procs, cmds = self.mk()
        b.open(24000, "alsa_output.x")
        c = cmds[0]
        self.assertEqual(c[0], "pw-play")
        self.assertIn("--raw", c)
        self.assertEqual(c[c.index("--target") + 1], "alsa_output.x")
        self.assertEqual(c[-1], "-")
        self.assertEqual(b.pid, 4242)

    def test_paplay_command(self):
        b, procs, cmds = self.mk("paplay")
        b.open(24000, "sinkx")
        self.assertIn("--device=sinkx", cmds[0])

    def test_stop_kills_and_respawns(self):
        b, procs, cmds = self.mk()
        s = SpeakerSink(backend=b, devices=lambda: [])
        s.write(Audio(pcm(80)))
        self.assertEqual(bytes(procs[0].written), pcm(80))
        s.stop()
        self.assertTrue(procs[0].killed)
        s.write(Audio(pcm(40)))
        self.assertEqual(len(procs), 2)
        self.assertEqual(bytes(procs[1].written), pcm(40))

    def test_no_tool(self):
        b = PipeBackend(None, which=lambda n: None)
        with self.assertRaises(RuntimeError):
            b.open(24000, None)


PACTL = json.dumps([
    {"index": 5, "corked": False, "mute": False, "volume": {"fl": {"value": 40000}, "fr": {"value": 20000}},
     "properties": {"application.name": "Spotify", "application.process.id": "900"}},
    {"index": 6, "corked": True, "mute": False, "volume": {"fl": {"value": 65536}},
     "properties": {"application.name": "Paused", "application.process.id": "901"}},
    {"index": 7, "corked": False, "mute": False, "volume": {"fl": {"value": 65536}},
     "properties": {"application.name": "pw-play", "application.process.id": "4242"}},
    {"index": 8, "corked": False, "mute": False, "volume": {"fl": {"value": 65536}},
     "properties": {"application.name": "x", "application.process.id": str(os.getpid())}},
])


class DuckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cmds = []

    def runner(self, cmd):
        self.cmds.append(cmd)
        return PACTL if "list" in cmd else ""

    def ducker(self):
        class T:
            def __init__(s, *a): s.daemon = False; s.cancelled = False
            def start(s): pass
            def cancel(s): s.cancelled = True
        return Ducker(0.25, self.runner, os.path.join(self.tmp, "d.json"), own_pids=lambda: [4242], timer=T)

    def test_duck_and_restore_per_channel(self):
        d = self.ducker()
        if sys.platform == "win32":
            self.skipTest("pulse path")
        self.assertEqual(d.duck(), 1)
        self.assertIn(["pactl", "set-sink-input-volume", "5", "10000", "5000"], self.cmds)
        self.assertEqual(d.duck(), 1)                    # idempotent: no second set
        self.assertEqual(sum(1 for c in self.cmds if "set-sink-input-volume" in c), 1)
        self.assertTrue(os.path.exists(d.state_path))
        d.restore()
        self.assertIn(["pactl", "set-sink-input-volume", "5", "40000", "20000"], self.cmds)
        self.assertFalse(os.path.exists(d.state_path))
        self.assertFalse(d.active)

    def test_restore_stale_after_crash(self):
        if sys.platform == "win32":
            self.skipTest("pulse path")
        d = self.ducker()
        d.duck()
        self.cmds.clear()
        d2 = self.ducker()                               # a new process after a crash
        d2.restore_stale()
        self.assertEqual(self.cmds, [["pactl", "set-sink-input-volume", "5", "40000", "20000"]])
        self.assertFalse(os.path.exists(d2.state_path))

    def test_windows_sessions(self):
        class Vol:
            def __init__(s): s.v = 0.8
            def GetMasterVolume(s): return s.v
            def SetMasterVolume(s, v, ctx): s.v = v

        class Sess:
            def __init__(s, pid): s.ProcessId, s.SimpleAudioVolume = pid, Vol()
        ss = [Sess(10), Sess(4242), Sess(0)]
        d = Ducker(0.5, self.runner, os.path.join(self.tmp, "w.json"), own_pids=lambda: [4242], sessions=lambda: ss)
        self.assertEqual(d.duck(), 1)
        self.assertAlmostEqual(ss[0].SimpleAudioVolume.v, 0.4)
        self.assertAlmostEqual(ss[1].SimpleAudioVolume.v, 0.8)
        d.restore()
        self.assertAlmostEqual(ss[0].SimpleAudioVolume.v, 0.8)

    def test_bad_pactl_output(self):
        d = Ducker(0.3, lambda c: "not json", os.path.join(self.tmp, "b.json"))
        self.assertEqual(d.duck(), 0)


class Bus:
    def __init__(self):
        self.pub, self.subs = [], {}

    def publish(self, topic, payload=None):
        self.pub.append((topic, payload))
        for f in self.subs.get(topic, []):
            f(payload)

    def subscribe(self, topic, fn):
        self.subs.setdefault(topic, []).append(fn)
        return lambda: self.subs[topic].remove(fn)


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.flag = os.path.join(tempfile.mkdtemp(), "speaking.json")

    def test_start_end_everywhere(self):
        bus, lines = Bus(), []

        class D:
            calls = []
            def duck(s): s.calls.append("duck")
            def restore(s): s.calls.append("restore")
        d = D()
        sig = SelfVoiceSignal(bus, lines.append, self.flag, d, clock=lambda: 1.5)
        sig.note_text("Good evening,\nsir.")
        sig.on_event("speaking_started", id=1)
        self.assertEqual(bus.pub[0], ("tts.start", {"text": "Good evening,\nsir.", "t": 1.5}))
        self.assertEqual(lines, ["tts_start Good evening, sir."])
        self.assertTrue(is_speaking(self.flag))
        sig.on_event("speaking_stopped", interrupted=True)
        self.assertEqual(bus.pub[1][0], "tts.end")
        self.assertTrue(bus.pub[1][1]["interrupted"])
        self.assertEqual(lines[-1], "tts_end")
        self.assertFalse(is_speaking(self.flag))
        self.assertEqual(d.calls, ["duck", "restore"])

    def test_flag_stale_and_dead_pid(self):
        os.makedirs(os.path.dirname(self.flag), exist_ok=True)
        with open(self.flag, "w") as f:
            json.dump({"speaking": True, "pid": os.getpid(), "since": time.time() - 500}, f)
        self.assertFalse(is_speaking(self.flag))
        if sys.platform != "win32":
            with open(self.flag, "w") as f:
                json.dump({"speaking": True, "pid": 2 ** 22 + 12345, "since": time.time()}, f)
            self.assertFalse(is_speaking(self.flag))
        self.assertFalse(is_speaking(self.flag + ".none"))

    def test_broken_listener_is_harmless(self):
        class BadBus:
            def publish(self, *a): raise RuntimeError

        def bad(line): raise OSError
        sig = SelfVoiceSignal(BadBus(), bad, self.flag)
        sig.on_event("speaking_started", id=1)
        sig.on_event("speaking_stopped", interrupted=False)
        sig.pcm_tap(b"\0\0", 24000, 1.0)

    def test_pcm_tap_payload(self):
        bus = Bus()
        SelfVoiceSignal(bus, None, self.flag).pcm_tap(b"\x01\x00", 24000, 3.0)
        self.assertEqual(bus.pub[0], ("tts.pcm", {"pcm": b"\x01\x00", "sr": 24000, "channels": 1, "t0": 3.0}))

    def test_interrupt_stops_queue_and_close_clears(self):
        bus = Bus()
        sig = SelfVoiceSignal(bus, None, self.flag)
        stops = []
        sig.connect_interrupt(lambda: stops.append(1))
        bus.publish("tts.interrupt", {"word": "stop"})
        self.assertEqual(stops, [1])
        sig.on_event("speaking_started", id=1)
        sig.close()
        self.assertFalse(is_speaking(self.flag))
        bus.publish("tts.interrupt", {})
        self.assertEqual(stops, [1])

    def test_full_chain_with_queue(self):
        bus, lines = Bus(), []
        sig = SelfVoiceSignal(bus, lines.append, self.flag)
        s = SpeakerSink(backend=FakeBackend(), devices=lambda: [], pcm_tap=sig.pcm_tap)
        q = SpeechQueue(FakeEngine(pieces=2, piece_ms=80), s, TalkbackConfig(enabled=True),
                        on_event=chain(sig.on_event, None))
        q.start()
        sig.note_text("Right away.")
        q.say("Right away.")
        self.assertTrue(q.wait_idle(5))
        time.sleep(0.05)
        topics = [t for t, _ in bus.pub]
        self.assertEqual(topics[0], "tts.start")
        self.assertIn("tts.pcm", topics)
        self.assertEqual(topics[-1], "tts.end")
        self.assertEqual(lines, ["tts_start Right away.", "tts_end"])
        self.assertFalse(is_speaking(self.flag))
        q.close()


if __name__ == "__main__":
    unittest.main()
