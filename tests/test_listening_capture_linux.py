import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import signal
import subprocess
import threading
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening import capture_linux as CL

FB = C.FRAME_BYTES


class FakeProc:
    _next_pid = 5000

    def __init__(self, argv, die_on_term=True):
        self.argv = argv
        FakeProc._next_pid += 1
        self.pid = FakeProc._next_pid
        r, w = os.pipe()
        self.w = w
        self.stdout = os.fdopen(r, "rb", 0)
        self.die_on_term = die_on_term
        self.dead = threading.Event()
        self.signals = []

    def feed(self, data):
        os.write(self.w, data)

    def eof(self):
        if self.w is not None:
            os.close(self.w)
            self.w = None

    def die(self):
        self.eof()
        self.dead.set()

    def wait(self, timeout=None):
        if not self.dead.wait(timeout):
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return 0


class Factory:
    def __init__(self, **kw):
        self.procs = []
        self.kw = kw
        self.on_spawn = None
        self.killed = []

    def popen(self, argv, **_):
        p = FakeProc(argv, **self.kw)
        self.procs.append(p)
        if argv[0] == "parec" and self.on_spawn:
            self.on_spawn(p)
        return p

    def killpg(self, pid, sig):
        self.killed.append((pid, sig))
        for p in self.procs:
            if p.pid == pid:
                p.signals.append(sig)
                if sig == signal.SIGKILL or p.die_on_term:
                    p.die()

    def parec(self):
        return [p for p in self.procs if p.argv[0] == "parec"]


def frame(n):
    return bytes([n % 256]) * FB


class Base(unittest.TestCase):
    def mk(self, runner=None, source="default", track=False, **fk):
        cfg = C.Config()
        cfg.audio.source = source
        self.ctx = T.make_ctx(cfg=cfg)
        self.f = Factory(**fk)
        self.src = CL.ParecSource(self.ctx, popen=self.f.popen, runner=runner,
                                  killpg=self.f.killpg, poll_s=0.05, track=track,
                                  subscribe=False)
        self.addCleanup(self.src.close)
        return self.src


class Frames(Base):
    def test_normal_frames(self):
        src = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(1) + frame(2) + frame(3))
        g = src.frames()
        fr = [next(g) for _ in range(3)]
        self.assertEqual([f.seq for f in fr], [0, 1, 2])
        self.assertTrue(all(len(f.pcm) == FB for f in fr))
        self.assertEqual(fr[1].pcm[0], 2)
        self.assertEqual(fr[0].t, self.ctx.clock.now())
        self.assertEqual(self.ctx.beats.age("capture") if "capture" in self.ctx.beats.names() else 0, 0)
        self.assertEqual(self.f.parec()[0].argv[:2], ["parec", "--rate=16000"])
        self.assertIn("--latency-msec=40", self.f.parec()[0].argv)
        self.assertFalse(any(a.startswith("--device") for a in self.f.parec()[0].argv))

    def test_partial_reads_reassembled(self):
        src = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(7)[:300])
        g = src.frames()
        proc_holder = []

        def later():
            time.sleep(0.15)
            p = self.f.parec()[0]
            p.feed(frame(7)[300:] + frame(8)[:100])
            time.sleep(0.15)
            p.feed(frame(8)[100:])
        t = threading.Thread(target=later)
        t.start()
        a, b = next(g), next(g)
        t.join()
        self.assertEqual(a.pcm, frame(7))
        self.assertEqual(b.pcm, frame(8))

    def test_empty_poll_beats_and_stall(self):
        src = self.mk()
        self.ctx.beats.register("capture", 5.0)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        self.ctx.clock.advance(2.0)
        t0 = time.monotonic()
        with self.assertRaises(CL.CaptureStall):
            next(g)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(self.ctx.beats.age("capture"), 0)
        # stall closed the child
        self.assertTrue(self.f.parec()[0].dead.is_set())

    def test_no_stall_before_threshold(self):
        src = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        self.ctx.clock.advance(0.5)
        self.f.parec()[0].feed(frame(2))
        self.assertEqual(next(g).pcm, frame(2))

    def test_eof(self):
        src = self.mk()
        self.f.on_spawn = lambda p: (p.feed(frame(1)), p.eof())
        g = src.frames()
        next(g)
        with self.assertRaises(CL.CaptureEOF):
            next(g)

    def test_missing_parec(self):
        cfg = C.Config()
        ctx = T.make_ctx(cfg=cfg)

        def boom(argv, **kw):
            raise FileNotFoundError("parec")
        src = CL.ParecSource(ctx, popen=boom, runner=lambda a: None, track=False, subscribe=False)
        with self.assertRaises(CL.CaptureError):
            next(src.frames())

    def test_fault_hook_raises_not_hangs(self):
        src = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(1))
        self.ctx.fault.arm("capture.read", "raise")
        with self.assertRaises(C.InjectedFault):
            next(src.frames())
        self.assertTrue(self.f.parec()[0].dead.is_set())


class Close(Base):
    def test_close_kills_process_group_term(self):
        src = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        pid = self.f.parec()[0].pid
        src.close()
        self.assertEqual(self.f.killed[0], (pid, signal.SIGTERM))
        src.close()  # idempotent
        self.assertEqual(len(self.f.killed), 1)

    def test_close_escalates_to_kill_and_is_bounded(self):
        src = self.mk(die_on_term=False)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        t0 = time.monotonic()
        src.close()
        el = time.monotonic() - t0
        self.assertLess(el, 1.0)
        self.assertGreaterEqual(el, 0.25)
        self.assertEqual([s for _, s in self.f.killed], [signal.SIGTERM, signal.SIGKILL])

    def test_close_before_start_and_during_frames(self):
        src = self.mk()
        src.close()
        self.assertEqual(list(src.frames()), [])
        src2 = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(1))
        got = []
        g = src2.frames()
        next(g)
        th = threading.Thread(target=lambda: got.extend(list(g)))
        th.start()
        time.sleep(0.1)
        src2.close()
        th.join(2)
        self.assertFalse(th.is_alive())

    def test_real_popen_uses_new_session(self):
        # no process is started: just verify the flag via a patched Popen
        seen = {}
        orig = subprocess.Popen

        class P:
            def __init__(self, argv, **kw):
                seen.update(kw)
        subprocess.Popen = P
        try:
            CL.ParecSource._real_popen(["parec"])
        finally:
            subprocess.Popen = orig
        self.assertTrue(seen["start_new_session"])


class Tracking(Base):
    def runner_for(self, state):
        def run(argv):
            if argv[:2] == ["pactl", "get-default-source"]:
                return state["default"] + "\n"
            if argv[:3] == ["pactl", "list", "short"]:
                return "".join(f"{i}\t{n}\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n"
                               for i, n in enumerate(state["sources"]))
            if argv[:2] == ["pactl", "get-default-sink"]:
                return state["sink"] + "\n"
            return None
        return run

    def test_default_change_publishes_and_respawns(self):
        st = {"default": "mic_a", "sources": ["spk.monitor", "mic_a", "mic_b"], "sink": "spk"}
        src = self.mk(runner=self.runner_for(st), track=True)
        got = []
        self.ctx.bus.subscribe("device.changed", got.append)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        self.assertIn("--device=mic_a", self.f.parec()[0].argv)
        st["default"] = "mic_b"
        self.assertTrue(src.check_default())
        self.assertFalse(src.check_default())
        self.ctx.bus.drain()
        self.assertEqual([x["name"] for x in got], ["mic_b"])
        next(g)
        self.assertEqual(len(self.f.parec()), 2)
        self.assertIn("--device=mic_b", self.f.parec()[1].argv)
        self.assertTrue(self.f.parec()[0].dead.is_set())
        self.assertEqual(src.device, "mic_b")

    def test_background_poller_detects_change(self):
        st = {"default": "mic_a", "sources": ["mic_a", "mic_b"], "sink": "spk"}
        src = self.mk(runner=self.runner_for(st), track=True)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        st["default"] = "mic_b"
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and len(self.f.parec()) < 2:
            self.f.parec()[-1].feed(frame(2))
            try:
                next(g)
            except StopIteration:
                break
        self.assertEqual(len(self.f.parec()), 2)
        self.assertIn("--device=mic_b", self.f.parec()[1].argv)

    def test_monitor_never_chosen(self):
        st = {"default": "spk.monitor", "sources": ["spk.monitor", "mic_a"], "sink": "spk"}
        src = self.mk(runner=self.runner_for(st), track=True)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertIn("--device=mic_a", self.f.parec()[0].argv)
        self.assertFalse(any(a.endswith(".monitor") for a in self.f.parec()[0].argv))
        st["default"] = "other.monitor"
        self.assertFalse(src.check_default())

    def test_only_monitors_falls_back_to_parec_default(self):
        st = {"default": "spk.monitor", "sources": ["spk.monitor"], "sink": "spk"}
        src = self.mk(runner=self.runner_for(st), track=True)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertFalse(any(a.startswith("--device") for a in self.f.parec()[0].argv))

    def test_pactl_missing_falls_back(self):
        src = self.mk(runner=lambda a: None, track=True)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertFalse(any(a.startswith("--device") for a in self.f.parec()[0].argv))
        self.assertFalse(src.check_default())

    def test_fixed_source_not_tracked_and_monitor_config_ignored(self):
        src = self.mk(runner=lambda a: None, source="usb_mic", track=None)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertIn("--device=usb_mic", self.f.parec()[0].argv)
        src2 = self.mk(runner=lambda a: None, source="x.monitor", track=None)
        self.assertIsNone(src2._fixed)

    def test_helpers(self):
        st = {"default": "mic_a", "sources": ["a.monitor", "mic_a", "mic_b"], "sink": "spk"}
        r = self.runner_for(st)
        self.assertEqual(CL.list_sources(r), ["mic_a", "mic_b"])
        self.assertEqual(CL.list_sources(r, include_monitors=True)[0], "a.monitor")
        self.assertEqual(CL.monitor_of_default_sink(r), "spk.monitor")
        self.assertEqual(CL.monitor_of_default_sink(lambda a: None), "")
        self.assertEqual(CL.list_sources(lambda a: None), [])
        self.assertEqual(CL.default_source(r), "mic_a")



class Review(Base):
    SRC_LIST = "1\talsa_input.usb-mic\tPipeWire\n2\techo-cancel-source\tPipeWire\n3\tout.monitor\tPipeWire\n"

    def runner(self, default="alsa_input.usb-mic", sources=None):
        sources = self.SRC_LIST if sources is None else sources

        def run(argv):
            if argv[:2] == ["pactl", "get-default-source"]:
                return default + "\n"
            if argv[:3] == ["pactl", "list", "short"]:
                return sources
            return None
        return run

    def test_aec_source_preferred_when_present(self):
        self.assertEqual(CL._pick_mic(self.runner(), prefer_aec=True), "echo-cancel-source")
        self.assertEqual(CL._pick_mic(self.runner(), prefer_aec=False), "alsa_input.usb-mic")
        self.assertEqual(CL._pick_mic(self.runner(sources="1\talsa_input.usb-mic\tx\n"), prefer_aec=True),
                         "alsa_input.usb-mic")
        self.assertFalse(CL.is_aec_source("echo-cancel-source.monitor"))
        self.assertTrue(CL.is_aec_source("Nimbus Mic (AEC)"))

    def test_source_reads_the_aec_mic_so_the_f_aec_tag_is_true(self):
        src = self.mk(runner=self.runner(), track=True)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertIn("--device=echo-cancel-source", self.f.parec()[0].argv)

    def test_aec_off_keeps_the_plain_mic(self):
        cfg = C.Config()
        cfg.aec.mode = "off"
        self.ctx = T.make_ctx(cfg=cfg)
        self.f = Factory()
        src = CL.ParecSource(self.ctx, popen=self.f.popen, runner=self.runner(), killpg=self.f.killpg,
                             poll_s=0.05, track=True, subscribe=False)
        self.addCleanup(src.close)
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertIn("--device=alsa_input.usb-mic", self.f.parec()[0].argv)

    def test_unplugged_pinned_mic_falls_back_to_default(self):
        src = self.mk(runner=self.runner(sources="1\talsa_input.usb-mic\tx\n"),
                      source="alsa_input.gone-headset")
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        argv = self.f.parec()[0].argv
        self.assertIn("--device=alsa_input.usb-mic", argv)
        self.assertNotIn("--device=alsa_input.gone-headset", argv)
        self.assertEqual(src.counters["fixed_missing"], 1)

    def test_pinned_mic_kept_when_pactl_is_silent(self):
        src = self.mk(runner=lambda argv: None, source="alsa_input.pinned")
        self.f.on_spawn = lambda p: p.feed(frame(1))
        next(src.frames())
        self.assertIn("--device=alsa_input.pinned", self.f.parec()[0].argv)

    def test_monitor_tap_never_stalls_and_never_beats_capture(self):
        self.ctx = T.make_ctx(cfg=C.Config())
        self.f = Factory()
        src = CL.ParecSource(self.ctx, popen=self.f.popen, killpg=self.f.killpg, poll_s=0.05,
                             device="alsa_output.pci.monitor", monitor=True, subscribe=False)
        self.addCleanup(src.close)
        self.assertEqual(src._fixed, "alsa_output.pci.monitor")
        out = []
        t = threading.Thread(target=lambda: out.extend(src.frames()), daemon=True)
        t.start()
        time.sleep(0.2)
        self.ctx.clock.advance(30.0)                      # a suspended sink: nothing for 30 s
        time.sleep(0.8)
        self.assertTrue(t.is_alive())                     # no CaptureStall
        self.f.parec()[0].feed(frame(5))
        time.sleep(0.2)
        self.assertEqual(len(out), 1)
        src.close()
        t.join(2.0)
        self.assertFalse(t.is_alive())
        self.assertIn("--device=alsa_output.pci.monitor", self.f.parec()[0].argv)

    def test_close_from_another_thread_leaves_the_pipe_to_frames(self):
        src = self.mk()
        self.f.on_spawn = lambda p: p.feed(frame(1))
        g = src.frames()
        next(g)
        proc = self.f.parec()[0]
        src.close()
        self.assertFalse(proc.stdout.closed)              # fd could be reused under a reader otherwise
        g.close()
        self.assertTrue(proc.stdout.closed)


if __name__ == "__main__":
    unittest.main()
