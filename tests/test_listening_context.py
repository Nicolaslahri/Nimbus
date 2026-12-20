import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import socket
import tempfile
import time
import unittest

from voice.listening import core as C
from voice.listening import testing as T
from voice.listening import context as X
from voice.listening.context import FakeProbe, ProbeSample as PS


def sensor(script=None, **kw):
    clock = C.FakeClock()
    ctx = T.make_ctx(clock=clock)
    probe = FakeProbe(script)
    s = X.ContextSensor(ctx, probe, **kw)
    # no threads: tests drive poll_once; register heartbeat and bus by hand
    ctx.beats.register("context", 10.0)
    s._unsub.append(ctx.bus.subscribe("mute", s._on_mute))
    s.ctx = ctx
    s._started = True
    return s, ctx, clock, probe


class Hysteresis(unittest.TestCase):
    def test_call_enter_after_2s_exit_after_5s(self):
        call = PS(mic_other_apps=["zoom"])
        s, ctx, clock, probe = sensor([call])
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        clock.advance(1.9)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        clock.advance(0.2)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        probe.set(PS())
        self.assertEqual(s.poll_once(), C.Mode.CALL)      # exit timer starts here
        clock.advance(4.9)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        clock.advance(0.2)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)

    def test_call_blip_does_not_enter(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["zoom"])])
        s.poll_once()
        clock.advance(1.0)
        probe.set(PS())
        s.poll_once()
        clock.advance(1.5)
        probe.set(PS(mic_other_apps=["zoom"]))
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        clock.advance(1.0)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)

    def test_exit_timer_restarts_if_call_returns(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["discord"])])
        s.poll_once()
        clock.advance(2.5)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        probe.set(PS())
        s.poll_once()
        clock.advance(4)
        probe.set(PS(mic_other_apps=["discord"]))
        s.poll_once()
        clock.advance(3)
        probe.set(PS())
        s.poll_once()
        clock.advance(4)
        self.assertEqual(s.poll_once(), C.Mode.CALL)

    def test_published_mode_changed(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["teams"])])
        seen = []
        ctx.bus.subscribe("mode.changed", seen.append)
        s.tracker.on_change = s._publish
        s.poll_once()
        clock.advance(2.1)
        s.poll_once()
        ctx.bus.drain()
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["mode"], "call")
        self.assertTrue(seen[0]["reasons"][0].startswith("call:"))


class CallDetection(unittest.TestCase):
    def mode_for(self, sample, wait=2.5):
        s, ctx, clock, probe = sensor([sample])
        s.poll_once()
        clock.advance(wait)
        return s.poll_once()

    def test_call_app_list(self):
        for app in ("zoom", "Microsoft Teams", "Discord", "Skype", "WEBEX", "Slack huddle"):
            self.assertEqual(self.mode_for(PS(mic_other_apps=[app])), C.Mode.CALL, app)

    def test_dictation_app_is_not_a_call(self):
        self.assertEqual(self.mode_for(PS(mic_other_apps=["obs", "audacity"])), C.Mode.ACTIVE)

    def test_browser_on_mic_with_meet_title(self):
        m = self.mode_for(PS(mic_other_apps=["Firefox"], focus_title="Meet - abc-defg-hij"))
        self.assertEqual(m, C.Mode.CALL)

    def test_browser_on_mic_with_plain_title_is_active(self):
        m = self.mode_for(PS(mic_other_apps=["Firefox"], focus_title="Recipe blog"))
        self.assertEqual(m, C.Mode.ACTIVE)

    def test_call_app_without_mic_is_not_a_call(self):
        self.assertEqual(self.mode_for(PS(playing=True, playing_apps=["zoom"], headset=True,
                                          focus_title="Zoom Meeting")), C.Mode.ACTIVE)


class MediaGame(unittest.TestCase):
    def test_media_when_playing_on_speakers(self):
        s, ctx, clock, probe = sensor([PS(playing=True, playing_apps=["mpv"])])
        s.poll_once()
        clock.advance(1.1)
        self.assertEqual(s.poll_once(), C.Mode.MEDIA)

    def test_headset_suppresses_media(self):
        s, ctx, clock, probe = sensor([PS(playing=True, playing_apps=["mpv"], headset=True)])
        s.poll_once()
        clock.advance(5)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        fs = s.compute(T.make_evidence(text="hi"))
        self.assertEqual(fs.values["ctx.headset"], 1.0)
        self.assertEqual(fs.values["ctx.media"], 0.0)

    def test_media_track_gap_does_not_flap(self):
        s, ctx, clock, probe = sensor([PS(playing=True, playing_apps=["spotify"])])
        s.poll_once()
        clock.advance(1.5)
        s.poll_once()
        probe.set(PS())
        clock.advance(1.0)
        self.assertEqual(s.poll_once(), C.Mode.MEDIA)
        clock.advance(3.0)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)

    def test_game_steam_app(self):
        s, ctx, clock, probe = sensor([PS(focus_class="steam_app_1245620", fullscreen=True)])
        s.poll_once()
        clock.advance(1.1)
        self.assertEqual(s.poll_once(), C.Mode.GAME)

    def test_fullscreen_browser_video_is_media_not_game(self):
        s, ctx, clock, probe = sensor([PS(focus_class="firefox", fullscreen=True,
                                          playing=True, playing_apps=["Firefox"])])
        s.poll_once()
        clock.advance(1.1)
        self.assertEqual(s.poll_once(), C.Mode.MEDIA)

    def test_fullscreen_unknown_app_is_game(self):
        s, ctx, clock, probe = sensor([PS(focus_class="hl2_linux", fullscreen=True)])
        s.poll_once()
        clock.advance(1.1)
        self.assertEqual(s.poll_once(), C.Mode.GAME)

    def test_call_beats_game_and_media(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["discord"], playing=True,
                                          focus_class="steam_app_1", fullscreen=True)])
        s.poll_once()
        clock.advance(2.5)
        self.assertEqual(s.poll_once(), C.Mode.CALL)


class ProbeFailures(unittest.TestCase):
    def test_timeout_keeps_previous_state(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["zoom"])], probe_timeout_s=0.1)
        s.poll_once()
        clock.advance(2.5)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        probe.set(("sleep", 5.0))
        t0 = time.monotonic()
        clock.advance(1)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(s.timed.counters["probe_timeout"], 1)
        # next poll must not pile up another thread while the hung one lives
        clock.advance(1)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        self.assertEqual(s.timed.counters["probe_busy"], 1)
        probe.release.set()

    def test_exception_keeps_previous_state_and_counts(self):
        s, ctx, clock, probe = sensor([PS(playing=True, playing_apps=["mpv"])])
        s.poll_once()
        clock.advance(1.1)
        self.assertEqual(s.poll_once(), C.Mode.MEDIA)
        probe.set(RuntimeError("pactl died"))
        clock.advance(1)
        self.assertEqual(s.poll_once(), C.Mode.MEDIA)
        self.assertEqual(s.timed.counters["probe_error"], 1)
        self.assertEqual(s.counters["probe_failed"], 1)

    def test_dead_probe_decays_to_active(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["zoom"])])
        s.poll_once()
        clock.advance(2.5)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        probe.set(RuntimeError("gone"))
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        clock.advance(10)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        clock.advance(11)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        self.assertIn("probe_stale", s.tracker.reasons)
        probe.set(PS())
        clock.advance(1)
        s.poll_once()
        self.assertEqual(s.tracker.reasons, [])

    def test_fault_hook_does_not_kill_poll(self):
        s, ctx, clock, probe = sensor([PS()])
        ctx.fault.arm("context.poll", "raise", n=1)
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        self.assertEqual(s.counters["probe_error"], 1)

    def test_heartbeat_every_poll_even_on_failure(self):
        s, ctx, clock, probe = sensor([RuntimeError("x")])
        clock.advance(3)
        s.poll_once()
        self.assertEqual(ctx.beats.age("context"), 0.0)
        clock.advance(3)
        s.poll_once()
        self.assertEqual(ctx.beats.age("context"), 0.0)

    def test_probe_returning_garbage(self):
        s, ctx, clock, probe = sensor([lambda: "not a sample"])
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        self.assertEqual(s.timed.counters["probe_error"], 1)


class MutePrivacy(unittest.TestCase):
    def test_mute_expires(self):
        s, ctx, clock, probe = sensor([PS()])
        ctx.bus.publish("mute", {"secs": 30})
        ctx.bus.drain()
        self.assertEqual(s.get_mode(), C.Mode.PAUSED)
        clock.advance(29)
        self.assertEqual(s.get_mode(), C.Mode.PAUSED)
        clock.advance(1.5)
        self.assertEqual(s.get_mode(), C.Mode.ACTIVE)

    def test_mute_expires_even_if_probe_hung(self):
        s, ctx, clock, probe = sensor([("sleep", 5.0)], probe_timeout_s=0.05)
        ctx.bus.publish("mute", {"secs": 10})
        ctx.bus.drain()
        clock.advance(11)
        s.poll_once()
        self.assertEqual(s.get_mode(), C.Mode.ACTIVE)
        probe.release.set()

    def test_mute_capped(self):
        s, ctx, clock, probe = sensor([PS()])
        ctx.bus.publish("mute", {"secs": 10 ** 9})
        ctx.bus.drain()
        clock.advance(X.MAX_MUTE_S + 1)
        self.assertEqual(s.get_mode(), C.Mode.ACTIVE)

    def test_unmute(self):
        s, ctx, clock, probe = sensor([PS()])
        ctx.bus.publish("mute", {"secs": 60})
        ctx.bus.drain()
        ctx.bus.publish("mute", {"secs": 0})
        ctx.bus.drain()
        self.assertEqual(s.get_mode(), C.Mode.ACTIVE)

    def test_bad_mute_payload_ignored(self):
        s, ctx, clock, probe = sensor([PS()])
        ctx.bus.publish("mute", {"secs": "abc"})
        ctx.bus.drain()
        self.assertEqual(s.get_mode(), C.Mode.ACTIVE)

    def test_mute_overrides_call_then_returns_to_call(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["zoom"])])
        s.poll_once()
        clock.advance(2.5)
        s.poll_once()
        s.tracker.mute(10)
        self.assertEqual(s.get_mode(), C.Mode.PAUSED)
        clock.advance(10.5)
        s.poll_once()
        self.assertEqual(s.get_mode(), C.Mode.CALL)

    def test_privacy_explicit_until_cleared(self):
        s, ctx, clock, probe = sensor([PS()])
        ctx.bus.publish("mute", {"privacy": True})
        ctx.bus.drain()
        clock.advance(10_000)
        self.assertEqual(s.get_mode(), C.Mode.PRIVACY)
        s.set_privacy(False)
        self.assertEqual(s.get_mode(), C.Mode.ACTIVE)

    def test_privacy_beats_mute(self):
        s, ctx, clock, probe = sensor([PS()])
        s.tracker.mute(10)
        s.set_privacy(True)
        self.assertEqual(s.get_mode(), C.Mode.PRIVACY)


class Features(unittest.TestCase):
    def call_sensor(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["zoom"], headset=True)])
        s.poll_once()
        clock.advance(2.5)
        s.poll_once()
        return s

    def test_call_hard_ignore_without_wake(self):
        s = self.call_sensor()
        fs = s.compute(T.make_evidence(text="turn off the lights"))
        self.assertEqual(fs.hard, (C.Verdict.IGNORE, "call_mode"))
        self.assertEqual(fs.values["ctx.call"], 1.0)
        self.assertEqual([r.code for r in fs.reasons], ["call_mode"])

    def test_call_wake_with_matching_speaker_passes(self):
        s = self.call_sensor()
        fs = s.compute(T.make_evidence(text="nimbus mute", feats={
            "wake.text": 1.0, "spk.sim": 0.8, "spk.enrolled": 1.0}))
        self.assertIsNone(fs.hard)

    def test_call_wake_with_foreign_speaker_ignored(self):
        s = self.call_sensor()
        fs = s.compute(T.make_evidence(text="nimbus mute", feats={
            "wake.text": 1.0, "spk.sim": 0.1, "spk.enrolled": 1.0}))
        self.assertEqual(fs.hard, (C.Verdict.IGNORE, "call_mode"))

    def test_call_wake_unenrolled_passes(self):
        s = self.call_sensor()
        fs = s.compute(T.make_evidence(text="nimbus mute", feats={
            "wake.text": 1.0, "spk.enrolled": 0.0}))
        self.assertIsNone(fs.hard)

    def test_media_feature_and_reason(self):
        s, ctx, clock, probe = sensor([PS(playing=True, playing_apps=["mpv"])])
        s.poll_once()
        clock.advance(1.2)
        s.poll_once()
        fs = s.compute(T.make_evidence(text="hello"))
        self.assertEqual(fs.values["ctx.media"], 1.0)
        self.assertEqual([r.code for r in fs.reasons], ["media_mode"])
        self.assertIsNone(fs.hard)
        self.assertTrue(set(fs.values) <= C.FEATURE_SET)

    def test_active_has_no_reasons(self):
        s, ctx, clock, probe = sensor([PS()])
        s.poll_once()
        fs = s.compute(T.make_evidence(text="hello"))
        self.assertEqual(fs.reasons, ())
        self.assertIsNone(fs.hard)


PACTL_SINKS = '''Sink Input #41
\tDriver: PipeWire
\tCorked: no
\tSink: 60
\tProperties:
\t\tapplication.name = "Firefox"
\t\tapplication.process.id = "2222"
Sink Input #42
\tCorked: yes
\tProperties:
\t\tapplication.name = "Spotify"
\t\tapplication.process.id = "3333"
Sink Input #43
\tCorked: no
\tProperties:
\t\tapplication.name = "nimbus-tts"
\t\tapplication.process.id = "4444"
'''
PACTL_SOURCES = '''Source Output #7
\tCorked: no
\tProperties:
\t\tapplication.name = "ZOOM VoiceEngine"
\t\tapplication.process.id = "5555"
Source Output #8
\tCorked: no
\tProperties:
\t\tapplication.name = "python3"
\t\tapplication.process.id = "900"
Source Output #9
\tCorked: no
\tProperties:
\t\tapplication.name = "parec"
\t\tapplication.process.id = "901"
Source Output #10
\tCorked: no
\tProperties:
\t\tapplication.name = "PulseAudio Volume Control"
\t\tapplication.process.id = "6000"
'''


def fake_runner(table, calls=None):
    def run(cmd, timeout):
        if calls is not None:
            calls.append((tuple(cmd), timeout))
        for k, v in table.items():
            if " ".join(cmd).startswith(k):
                if isinstance(v, BaseException):
                    return None
                return v
        return None
    return run


class LinuxParsing(unittest.TestCase):
    def table(self, **over):
        t = {
            "pactl list sink-inputs": PACTL_SINKS,
            "pactl list source-outputs": PACTL_SOURCES,
            "busctl --user --no-legend list": "org.mpris.MediaPlayer2.mpv 1 mpv x\n:1.5 2 foo\n",
            "busctl --user get-property org.mpris.MediaPlayer2.mpv": 's "Paused"\n',
            "pactl get-default-sink": "alsa_output.pci-0000_00_1f.3.analog-stereo\n",
            "pactl get-default-source": "alsa_input.pci.analog-stereo\n",
            "hyprctl activewindow -j": '{"class":"firefox","title":"x","fullscreen":0}',
        }
        t.update(over)
        return t

    def probe(self, **over):
        return X.LinuxProbe(fake_runner(self.table(**over)), own_pids={900},
                            proc_ppid=lambda pid: {901: 900}.get(pid))

    def test_sink_inputs_exclude_corked_and_own(self):
        s = self.probe().sample()
        self.assertTrue(s.playing)
        self.assertEqual(s.playing_apps, ["Firefox"])

    def test_source_outputs_exclude_own_pid_child_and_meters(self):
        s = self.probe().sample()
        self.assertEqual(s.mic_other_apps, ["ZOOM VoiceEngine"])

    def test_mpris_playing(self):
        s = self.probe(**{"busctl --user get-property org.mpris.MediaPlayer2.mpv": 's "Playing"\n'}).sample()
        self.assertIn("mpv", s.playing_apps)

    def test_headset_by_sink_name(self):
        for name in ("bluez_output.AA_BB.1", "alsa_output.usb-Logitech_G435-00.analog-stereo",
                     "alsa_output.headphone-jack"):
            s = self.probe(**{"pactl get-default-sink": name + "\n"}).sample()
            self.assertTrue(s.headset, name)
        self.assertFalse(self.probe().sample().headset)

    def test_hyprland_fullscreen_and_focus(self):
        s = self.probe(**{"hyprctl activewindow -j": '{"class":"steam_app_730","title":"CS2","fullscreen":2}'}).sample()
        self.assertTrue(s.fullscreen)
        self.assertEqual((s.focus_class, s.focus_title), ("steam_app_730", "CS2"))

    def test_failed_piece_keeps_previous_value(self):
        t = self.table()
        p = X.LinuxProbe(fake_runner(t), own_pids={900}, proc_ppid=lambda pid: None)
        self.assertEqual(p.sample().playing_apps, ["Firefox"])
        t["pactl list sink-inputs"] = RuntimeError()     # runner returns None
        s = p.sample()
        self.assertEqual(s.playing_apps, ["Firefox"])
        self.assertEqual(p.piece_failures["sink_inputs"], 1)

    def test_garbage_hypr_json_does_not_raise(self):
        s = self.probe(**{"hyprctl activewindow -j": "{not json"}).sample()
        self.assertEqual(s.focus_class, "")

    def test_all_tools_missing_gives_empty_sample(self):
        p = X.LinuxProbe(lambda c, t: None)
        s = p.sample()
        self.assertFalse(s.playing)
        self.assertEqual(s.mic_other_apps, [])

    def test_per_command_timeout_bounded(self):
        calls = []
        X.LinuxProbe(fake_runner(self.table(), calls), budget_s=0.65).sample()
        self.assertTrue(calls)
        self.assertTrue(all(t <= 0.5 for _, t in calls))

    def test_default_runner_times_out_and_missing_binary(self):
        t0 = time.monotonic()
        self.assertIsNone(X._default_runner(["sleep", "5"], 0.2))
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIsNone(X._default_runner(["definitely-not-a-binary-xyz"], 0.2))

    def test_end_to_end_with_sensor(self):
        s, ctx, clock, _ = sensor([PS()])
        s.timed.probe = self.probe()
        s.poll_once()
        clock.advance(2.5)
        self.assertEqual(s.poll_once(), C.Mode.CALL)


class WindowsAndFactory(unittest.TestCase):
    def test_windows_probe_reports_unavailable_here(self):
        p = X.WindowsProbe()
        if os.name != "nt":
            self.assertFalse(p.available)
            with self.assertRaises(RuntimeError):
                p.sample()

    def test_unavailable_probe_is_harmless_in_sensor(self):
        s, ctx, clock, _ = sensor([PS()])
        s.timed.probe = X.WindowsProbe() if os.name != "nt" else FakeProbe([RuntimeError()])
        self.assertEqual(s.poll_once(), C.Mode.ACTIVE)
        self.assertEqual(s.timed.counters["probe_error"], 1)

    def test_make_probe(self):
        self.assertIsInstance(X.make_probe("linux"), X.LinuxProbe)
        self.assertIsInstance(X.make_probe("win"), X.WindowsProbe)


class Lifecycle(unittest.TestCase):
    def test_registered_and_is_stage(self):
        ctx = T.make_ctx()
        st = C.build("context", ctx)
        self.assertIsInstance(st, C.FeatureProvider)
        self.assertEqual(st.get_mode(), C.Mode.ACTIVE)

    def test_start_stop_real_thread_with_fake_probe(self):
        cfg = C.Config()
        cfg.context.poll_s = 0.02
        ctx = T.make_ctx(cfg)
        probe = FakeProbe([PS(playing=True, playing_apps=["mpv"])])
        s = X.ContextSensor(ctx, probe, hypr_events=None)
        s.start(ctx)
        try:
            deadline = time.monotonic() + 2
            while probe.calls < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(probe.calls, 3)
            self.assertTrue(s.health().ok)
            self.assertIn("context", ctx.beats.names())
        finally:
            s.stop()
        self.assertNotIn("context", ctx.beats.names())
        s._thread.join(1.0)
        self.assertFalse(s._thread.is_alive())

    def test_restart_respawns_dead_thread(self):
        cfg = C.Config()
        cfg.context.poll_s = 0.02
        ctx = T.make_ctx(cfg)
        s = X.ContextSensor(ctx, FakeProbe([PS()]))
        s.start(ctx)
        try:
            s._stop.set()
            s._thread.join(1.0)
            s._stop.clear()
            s.restart(1)
            self.assertTrue(s._thread.is_alive())
        finally:
            s.stop()

    def test_reset_clears_hysteresis(self):
        s, ctx, clock, probe = sensor([PS(mic_other_apps=["zoom"])])
        s.poll_once()
        clock.advance(2.5)
        self.assertEqual(s.poll_once(), C.Mode.CALL)
        probe.set(PS())
        s.reset()
        self.assertEqual(s.tracker.tick(), C.Mode.ACTIVE)


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "Hyprland event socket: Linux only, Python has no AF_UNIX on Windows")
class HyprEventsTest(unittest.TestCase):
    def test_event_stream_sets_changed_and_stops(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s2.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(1)
        srv.settimeout(3)
        h = X.HyprEvents(path)
        self.assertTrue(h.start())
        try:
            conn, _ = srv.accept()
            conn.sendall(b"openlayer>>x\nactivewindow>>firefox,Title\n")
            self.assertTrue(h.changed.wait(2.0))
            conn.close()
        finally:
            h.stop()
            srv.close()
        h._t.join(2.5)
        self.assertFalse(h._t.is_alive())

    def test_no_socket_is_harmless(self):
        h = X.HyprEvents(None)
        h.path = None
        self.assertFalse(h.start())
        h2 = X.HyprEvents("/nonexistent/sock")
        h2.start()
        time.sleep(0.1)
        h2.stop()
        h2._t.join(2.5)
        self.assertFalse(h2._t.is_alive())


if __name__ == "__main__":
    unittest.main()
