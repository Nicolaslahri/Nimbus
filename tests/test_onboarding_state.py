"""onboarding.json, the flow resolver and the daemon-side service: no real OS calls, temporary folders only."""
import copy
import json
import os
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests import tmp_profile  # noqa: E402
import nimbus_onboarding as ob  # noqa: E402
from nimbus_onboarding import detect, state, steps  # noqa: E402

SECRET = "sk-live-9f8e7d6c5b4a39281716SECRETKEY"
FIXTURE = Path(__file__).parent / "fixtures" / "onboarding" / "daemon.json"


def chk(status="ok", detail="", checked=True, fix=None, **data):
    r = {"status": status, "detail": detail, "fix": fix, "checked": checked}
    if data:
        r["data"] = data
    return r


def checks(**over):
    """A healthy machine; override any check by id."""
    base = {i: chk() for i in detect.ALL_IDS}
    base.update(os=chk(name="linux"), desktop=chk(name="hyprland"), claude_cli=chk(found=True, signed_in=True),
                local_servers=chk("todo", servers=[]), premiere=chk("na"), brain=chk(detail="Claude, signed in", via=["claude"]))
    base.update(over)
    return base


def missing():
    """Nothing but the built-ins: what a fresh machine without any other part loaded reports."""
    c = {i: chk("todo", "not checked", checked=False) for i in detect.PART_CHECKS}
    c.update(brain=chk("fail", "No AI brain yet", via=[]), claude_cli=chk("todo", found=False, signed_in=False),
             local_servers=chk("todo", servers=[]), os=chk(name="linux"), desktop=chk(name="hyprland"),
             python=chk(), install_log=chk())
    return c


def by_id(obj):
    return {s["id"]: s for s in obj["steps"]}


class FakeDaemon:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def emit(self, ev, data):
        with self.lock:
            self.events.append((ev, copy.deepcopy(data)))

    def named(self, ev):
        return [d for e, d in self.events if e == ev]


class StateFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def test_path_follows_the_config_folder(self):
        with mock.patch.dict(os.environ, tmp_profile.profile_env(self.d)):
            self.assertEqual(state.config_dir(), os.path.join(self.d, "nimbus"))
            self.assertEqual(state.path(), os.path.join(self.d, "nimbus", "onboarding.json"))

    def test_roundtrip_fields_exactly_as_planned(self):
        s = state.fresh()
        self.assertEqual(set(s), {"version", "phase", "current", "steps", "nudgeDismissals", "welcomeShownAt", "firstWinAt",
                                  "timeToWinMs", "winsCount", "talkback", "tips", "persona"})
        self.assertEqual(set(s["tips"]), {"seen", "dismissed", "lastOfferAt", "sessionOffered"})
        self.assertEqual(set(s["persona"]), {"os", "desktop", "hasClaude", "hasPremiere", "localServers"})
        s["current"] = "mic"
        self.assertTrue(state.save(s, self.d))
        self.assertEqual(state.load(self.d)["current"], "mic")

    def test_missing_or_corrupt_file_is_none(self):
        self.assertIsNone(state.load(self.d))
        Path(self.d, "onboarding.json").write_text("{nope", encoding="utf-8")
        self.assertIsNone(state.load(self.d))
        Path(self.d, "onboarding.json").write_text("[1]", encoding="utf-8")
        self.assertIsNone(state.load(self.d))

    def test_load_fills_missing_fields(self):
        Path(self.d, "onboarding.json").write_text(json.dumps({"version": 1, "phase": "incomplete", "tips": {"seen": ["a"]}}), encoding="utf-8")
        s = state.load(self.d)
        self.assertEqual(s["tips"]["seen"], ["a"])
        self.assertIn("dismissed", s["tips"])
        self.assertEqual(s["winsCount"], 0)

    def test_write_is_atomic(self):
        state.save(state.fresh(), self.d)
        before = Path(self.d, "onboarding.json").read_text(encoding="utf-8")
        with mock.patch.object(state.os, "replace", side_effect=OSError("disk")):
            self.assertFalse(state.save({**state.fresh(), "phase": "done"}, self.d))
        self.assertEqual(Path(self.d, "onboarding.json").read_text(encoding="utf-8"), before)  # old file untouched
        self.assertEqual([f for f in os.listdir(self.d) if f.endswith(".tmp")], [])  # no litter

    def test_concurrent_saves_never_leave_a_torn_file(self):
        def w(i):
            for n in range(30):
                state.save({**state.fresh(), "winsCount": i * 100 + n}, self.d)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]  # noqa: E702
        self.assertIsNotNone(state.load(self.d))

    def test_unwritable_folder_returns_false(self):
        f = Path(self.d, "file")
        f.write_text("x", encoding="utf-8")
        self.assertFalse(state.save(state.fresh(), str(f)))  # a file where the folder should be

    def test_never_writes_secrets(self):
        s = state.fresh()
        s["steps"]["brain"] = {"status": "ok", "apiKey": SECRET, "token": SECRET}
        s["api_key"] = SECRET
        s["tips"]["seen"].append("fine")
        state.save(s, self.d)
        raw = Path(self.d, "onboarding.json").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, raw)
        self.assertIn("fine", raw)

    def test_migrate_existing_user(self):
        m = state.migrate_existing(True, True, now_ms=5)
        self.assertEqual((m["phase"], m["offerTryCard"]), ("done", True))
        self.assertEqual({k: v["status"] for k, v in m["steps"].items()}, {"welcome": "ok", "brain": "ok"})
        self.assertIsNone(state.migrate_existing(False, True))   # no brain: a real first run
        self.assertIsNone(state.migrate_existing(True, False))   # brain but Nimbus never used here: first run

    def test_prior_use_is_config_or_memory(self):
        self.assertFalse(state.has_prior_use(self.d))
        Path(self.d, "config.json").write_text("{}", encoding="utf-8")
        self.assertTrue(state.has_prior_use(self.d))

    def test_record_win_sets_first_once_and_times_it(self):
        s = state.fresh()
        s["welcomeShownAt"] = 1000
        self.assertTrue(state.record_win(s, 61000))
        self.assertEqual((s["firstWinAt"], s["timeToWinMs"], s["winsCount"]), (61000, 60000, 1))
        self.assertFalse(state.record_win(s, 99000))
        self.assertEqual((s["firstWinAt"], s["winsCount"]), (61000, 2))
        s2 = state.fresh()
        state.record_win(s2, 5)
        self.assertIsNone(s2["timeToWinMs"])  # welcome never shown: nothing to measure from


class Flow(unittest.TestCase):
    def test_first_run_all_missing(self):
        o, s = steps.resolve(missing(), state.fresh())
        self.assertEqual((o["phase"], o["current"]), ("first_run", "welcome"))
        st = by_id(o)
        self.assertEqual([x["id"] for x in o["steps"]], ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"])
        self.assertEqual(st["brain"]["status"], "fail")
        self.assertTrue(st["brain"]["required"])
        self.assertEqual([x["id"] for x in o["steps"] if x["required"]], ["brain"])
        self.assertFalse(st["try"]["applies"])           # nothing to try without a brain
        self.assertEqual(st["mic"]["msg"], "not checked")
        self.assertEqual(o["repair"], [])                # a part that is not loaded is never a "repair"
        self.assertEqual(o["persona"]["kind"], "newcomer")

    def test_first_run_typical_machine_shows_few_screens(self):
        """Brain already fine and the rest detected: only welcome and try are left to show."""
        o, _ = steps.resolve(checks(), state.fresh())
        open_ = [x["id"] for x in o["steps"] if x["status"] not in ("ok", "skip") and x["applies"]]
        self.assertEqual(open_, ["welcome", "try"])
        self.assertEqual(o["current"], "welcome")

    def test_ok_and_na_steps_are_done(self):
        o, _ = steps.resolve(checks(talkback=chk("na")), state.fresh())
        self.assertEqual(by_id(o)["voicereply"]["status"], "ok")
        self.assertEqual(by_id(o)["mic"]["status"], "ok")

    def test_resume_where_the_user_left_off(self):
        c = checks(mic=chk("todo"), hotkeys=chk("todo"))
        s = state.fresh()
        steps.apply_op(s, "shown", "welcome", 1)
        steps.apply_op(s, "complete", "welcome", 2)
        steps.apply_op(s, "shown", "hotkey", 3)
        o, s2 = steps.resolve(c, s)
        self.assertEqual((o["phase"], o["current"]), ("incomplete", "hotkey"))   # not the earlier open mic step
        # the saved step is fixed meanwhile: resume at the first open one instead
        o, _ = steps.resolve(checks(mic=chk("todo")), s2)
        self.assertEqual(o["current"], "mic")

    def test_skip_stays_skipped_even_if_it_would_pass_or_fail(self):
        s = state.fresh()
        steps.apply_op(s, "skip", "mic", 10)
        for c in (checks(mic=chk("todo")), checks(mic=chk("ok")), checks(mic=chk("fail"))):
            o, s = steps.resolve(c, s)
            self.assertEqual(by_id(o)["mic"]["status"], "skip")
            self.assertNotEqual(o["current"], "mic")
        self.assertEqual(o["repair"], [])
        steps.apply_op(s, "unskip", "mic", 11)
        o, _ = steps.resolve(checks(mic=chk("todo")), s)
        self.assertEqual(by_id(o)["mic"]["status"], "todo")

    def test_skipping_everything_optional_finishes(self):
        s = state.fresh()
        for sid in ("welcome", "mic", "hotkey", "voicereply", "connect", "try"):
            steps.apply_op(s, "skip", sid)
        o, _ = steps.resolve(checks(mic=chk("todo"), hotkeys=chk("todo"), talkback=chk("todo"), browser=chk("todo")), s)
        self.assertEqual((o["phase"], o["current"]), ("done", None))

    def test_brain_is_the_only_required_step(self):
        s = state.fresh()
        for sid in ("welcome", "mic", "hotkey", "voicereply", "connect", "try"):
            steps.apply_op(s, "skip", sid)
        o, _ = steps.resolve(checks(brain=chk("fail")), s)
        self.assertEqual((o["phase"], o["current"], o["nudge"]), ("incomplete", "brain", True))

    def test_repair_after_update(self):
        s = state.fresh()
        o, s = steps.resolve(checks(), s, now_ms=100)                       # everything fine: mic recorded ok
        self.assertEqual(s["steps"]["mic"]["status"], "ok")
        o, s = steps.resolve(checks(mic=chk("fail", "Microphone is busy")), s, now_ms=200)   # an update broke it
        self.assertEqual(o["repair"], [])                                   # not yet: a restart must not raise it
        o, s = steps.resolve(checks(mic=chk("fail", "Microphone is busy")), s, now_ms=60_200)  # still broken a minute on
        self.assertEqual([r["id"] for r in o["repair"]], ["mic"])
        self.assertEqual(o["repair"][0]["detail"], "Microphone is busy")
        self.assertEqual(o["repair"][0]["since"], 200)
        self.assertEqual(by_id(o)["mic"]["status"], "fail")
        self.assertNotEqual(o["current"], "mic")                            # a repair card, never a wizard replay
        o, s = steps.resolve(checks(mic=chk("fail")), s, now_ms=60_300)
        self.assertEqual(o["repair"][0]["since"], 200)                      # stable while it stays broken
        steps.apply_op(s, "dismiss_repair", "mic", 400)
        o, s = steps.resolve(checks(mic=chk("fail")), s)
        self.assertEqual(o["repair"], [])                                   # dismissed
        o, s = steps.resolve(checks(), s)                                   # healed
        o, s = steps.resolve(checks(mic=chk("fail")), s, now_ms=500)
        o, s = steps.resolve(checks(mic=chk("fail")), s, now_ms=60_500)
        self.assertEqual([r["id"] for r in o["repair"]], ["mic"])           # breaks again: a fresh repair

    def test_unloaded_part_after_update_is_not_a_repair(self):
        s = state.fresh()
        o, s = steps.resolve(checks(), s)
        o, _ = steps.resolve(checks(mic=chk("todo", "not checked", checked=False)), s)
        self.assertEqual(o["repair"], [])

    def test_steps_new_in_a_later_version_never_replay(self):
        flow = steps.FLOW + [{"id": "wallet", "since": 2, "required": False, "checks": ["wallet"]}]
        old = state.fresh()
        old["version"] = 1
        old["phase"] = "done"
        with mock.patch.object(state, "VERSION", 2):
            o, s = steps.resolve({**checks(), "wallet": chk("todo", "Not set up")}, old, flow=flow)
        w = by_id(o)["wallet"]
        self.assertTrue(w["new"])
        self.assertEqual((o["phase"], o["current"], s["version"]), ("done", None, 2))
        self.assertEqual(o["repair"], [])
        self.assertTrue(all(not x["new"] for x in o["steps"] if x["id"] != "wallet"))
        # a fresh user on the new version gets it as a normal step
        o, _ = steps.resolve({**checks(), "wallet": chk("todo")}, state.fresh() | {"version": 2}, flow=flow)
        self.assertFalse(by_id(o)["wallet"]["new"])

    def test_persona(self):
        c = checks(premiere=chk("ok", detected=True), local_servers=chk(servers=[{"name": "Ollama", "port": 11434}]))
        o, s = steps.resolve(c, state.fresh())
        self.assertEqual(o["persona"]["kind"], "creator")
        self.assertEqual(s["persona"], {"os": "linux", "desktop": "hyprland", "hasClaude": True, "hasPremiere": True,
                                        "localServers": ["Ollama"]})
        p = steps.persona(checks(premiere=chk("na"), claude_cli=chk("todo", found=False)))
        self.assertEqual((p["kind"], p["hasClaude"]), ("newcomer", False))
        self.assertEqual(steps.persona(checks(premiere=chk("na")))["kind"], "developer")

    def test_premiere_only_matters_with_premiere(self):
        o, _ = steps.resolve(checks(premiere=chk("todo", "not checked", checked=False)), state.fresh())
        self.assertEqual(by_id(o)["connect"]["status"], "ok")
        o, _ = steps.resolve(checks(premiere=chk("warn", "Panel not installed")), state.fresh())
        self.assertEqual(by_id(o)["connect"]["status"], "warn")

    def test_first_win_finishes_try(self):
        s = state.fresh()
        for sid in ("welcome",):
            steps.apply_op(s, "complete", sid)
        o, s = steps.resolve(checks(), s)
        self.assertEqual(o["current"], "try")
        state.record_win(s, 9)
        o, s = steps.resolve(checks(), s)
        self.assertEqual((o["phase"], by_id(o)["try"]["status"], o["firstWinAt"]), ("done", "ok", 9))

    def test_checking_is_not_done_and_not_a_repair(self):
        o, _ = steps.resolve(checks(brain=chk("checking")), state.fresh())
        self.assertEqual(by_id(o)["brain"]["status"], "checking")
        self.assertEqual(o["repair"], [])

    def test_ops(self):
        s = state.fresh()
        self.assertTrue(steps.apply_op(s, "nudge_later"))
        self.assertEqual(s["nudgeDismissals"], 1)
        self.assertFalse(steps.apply_op(s, "explode", "x"))
        s["talkback"]["voice"] = "amy"
        s["winsCount"] = 3
        steps.apply_op(s, "skip", "mic")
        steps.apply_op(s, "complete")
        self.assertEqual(s["phase"], "done")
        steps.apply_op(s, "reset")
        self.assertEqual((s["phase"], s["steps"], s["talkback"]["voice"], s["winsCount"]), ("first_run", {}, "amy", 3))

    def test_resolve_does_not_modify_its_input(self):
        s = state.fresh()
        before = copy.deepcopy(s)
        steps.resolve(checks(), s)
        self.assertEqual(s, before)


class ServiceCase(unittest.TestCase):
    """The package as nimbusd drives it, against a temp config folder and mocked detection."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.logs = []
        self.daemon = FakeDaemon()
        self.addCleanup(self.tmp.cleanup)
        detect.invalidate()
        self.keys = []
        self.signed_in = False
        p = mock.patch.object(detect, "find_claude", lambda: "/bin/claude" if self.signed_in else None)
        p.start(); self.addCleanup(p.stop)  # noqa: E702
        p = mock.patch.object(detect, "claude_login", lambda *a, **k: {"valid": self.signed_in, "reason": "ok"})
        p.start(); self.addCleanup(p.stop)  # noqa: E702
        p = mock.patch.object(detect, "probe_ports", lambda *a, **k: [])
        p.start(); self.addCleanup(p.stop)  # noqa: E702
        p = mock.patch.object(detect.shutil, "which", lambda n: None)
        p.start(); self.addCleanup(p.stop)  # noqa: E702
        ob.register(self.daemon, {"config_dir": self.d, "log": self.logs.append, "api_keys": lambda: self.keys,
                                  "servers": lambda: 0, "signin": lambda: "ok", "log_path": os.path.join(self.d, "x.log")}, load=False)
        self.addCleanup(lambda: (detect.EXTERNAL.clear(), detect.invalidate()))

    def wait_for(self, pred, t=3.0):
        end = time.time() + t
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.01)
        return False

    def snap(self):
        return ob.SERVICE.compute(detect.run_all(force=True))


class Service(ServiceCase):
    def test_first_run_creates_state_with_welcome_first(self):
        o = self.snap()
        self.assertEqual((o["phase"], o["current"]), ("first_run", "welcome"))
        self.assertEqual(by_id(o)["brain"]["status"], "fail")
        self.assertEqual(state.load(self.d)["phase"], "first_run")

    def test_migrate_existing_user_silently(self):
        self.signed_in = True
        Path(self.d, "config.json").write_text("{}", encoding="utf-8")
        o = self.snap()
        self.assertEqual((o["phase"], o["current"], o["offerTryCard"]), ("done", None, True))
        self.assertEqual(by_id(o)["welcome"]["status"], "ok")
        self.assertEqual(by_id(o)["brain"]["status"], "ok")
        self.assertTrue(state.load(self.d)["offerTryCard"])
        self.assertEqual(self.daemon.events, [])  # silent: nothing announced by migrating

    def test_new_install_with_claude_already_signed_in_is_still_a_first_run(self):
        self.signed_in = True   # no config.json: Nimbus was never used here
        o = self.snap()
        self.assertEqual((o["phase"], o["current"], o["offerTryCard"]), ("first_run", "welcome", False))

    def test_resume_after_restart(self):
        self.signed_in = True
        self.snap()
        ob.SERVICE.cmd_onboarding_set({"op": "shown", "id": "welcome"})
        ob.SERVICE.cmd_onboarding_set({"op": "complete", "id": "welcome"})
        ob.SERVICE.cmd_onboarding_set({"op": "shown", "id": "try"})
        ob.register(self.daemon, dict(ob._hooks), load=False)       # a new daemon process: state comes back from the file
        detect.invalidate()
        o = self.snap()
        self.assertEqual((o["phase"], o["current"]), ("incomplete", "try"))
        self.assertEqual(by_id(o)["welcome"]["status"], "ok")

    def test_onboarding_set_emits_and_persists(self):
        self.snap()
        ob.SERVICE.cmd_onboarding_set({"op": "skip", "id": "mic"})
        ev = self.daemon.named("onboarding")
        self.assertEqual(by_id(ev[-1])["mic"]["status"], "skip")
        self.assertEqual(state.load(self.d)["steps"]["mic"]["status"], "skip")
        n = len(ev)
        ob.SERVICE.cmd_onboarding_set({"op": "skip", "id": "mic"})
        self.assertEqual(len(self.daemon.named("onboarding")), n)          # unchanged: not re-sent
        ob.SERVICE.cmd_onboarding_set({"op": "bogus"})
        self.assertEqual(self.daemon.named("error")[-1]["code"], "unknown")

    def test_onboarding_command_always_answers(self):
        self.snap()
        for _ in range(2):
            ob.SERVICE.cmd_onboarding({})
        self.assertEqual(len(self.daemon.named("onboarding")), 2)

    def test_threaded_rescan_emits_diagnose_and_onboarding(self):
        ob.dispatch(self.daemon, {"cmd": "rescan", "ids": ["os", "brain"]})
        self.assertTrue(self.wait_for(lambda: self.daemon.named("diagnose")))
        d = self.daemon.named("diagnose")[0]
        self.assertEqual({c["id"] for c in d["checks"]}, {"os", "brain"})
        self.assertIn("ok", d["summary"])
        self.assertTrue(self.daemon.named("onboarding"))

    def test_a_check_changing_emits_onboarding(self):
        self.snap()
        self.daemon.events.clear()
        self.signed_in = True
        ob.dispatch(self.daemon, {"cmd": "rescan"})
        self.assertTrue(self.wait_for(lambda: self.daemon.named("onboarding")))
        self.assertEqual(by_id(self.daemon.named("onboarding")[-1])["brain"]["status"], "ok")

    def test_daemon_events_trigger_a_refresh(self):
        self.snap()
        self.daemon.events.clear()
        self.signed_in = True
        ob.on_event("setup", {})
        self.assertTrue(self.wait_for(lambda: self.daemon.named("onboarding"), 3))

    def test_first_win_event_records_and_finishes(self):
        self.signed_in = True
        self.snap()
        ob.SERVICE.cmd_onboarding_set({"op": "shown", "id": "welcome"})
        ob.on_event("first_win", {"id": "time", "ms": 1200})
        s = state.load(self.d)
        self.assertIsNotNone(s["firstWinAt"])
        self.assertEqual(s["winsCount"], 1)
        self.assertEqual(s["steps"]["try"]["status"], "ok")
        self.assertEqual(self.daemon.named("onboarding")[-1]["firstWinAt"], s["firstWinAt"])

    def test_setup_fix(self):
        ob.dispatch(self.daemon, {"cmd": "setup_fix", "id": "signin"})
        self.assertTrue(self.wait_for(lambda: self.daemon.named("setup_fix")))
        self.assertEqual(self.daemon.named("setup_fix")[0], {"id": "signin", "ok": True})
        ob.dispatch(self.daemon, {"cmd": "setup_fix", "id": "nope"})
        self.assertTrue(self.wait_for(lambda: len(self.daemon.named("setup_fix")) == 2))
        self.assertEqual(self.daemon.named("setup_fix")[1], {"id": "nope", "ok": False, "code": "unknown"})

    def test_snapshot_never_waits_longer_than_asked(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        detect.EXTERNAL["mic"] = lambda: (gate.wait(5), chk())[1]
        detect.invalidate()
        t = time.time()
        o = ob.snapshot(wait=0.1)
        self.assertLess(time.time() - t, 0.5)
        self.assertEqual(by_id(o)["mic"]["status"], "checking")

    def test_provisional_state_is_not_saved_while_brain_is_checking(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        with mock.patch.object(detect, "check_local_servers", lambda: (gate.wait(5), detect.result("todo"))[1]), \
                mock.patch.dict(detect.BUILTIN, {"local_servers": lambda: (gate.wait(5), detect.result("todo"))[1]}), \
                mock.patch.object(detect, "BUDGET", 0.1):
            detect.invalidate()
            o = ob.snapshot(wait=0.05)
            self.assertEqual(by_id(o)["brain"]["status"], "checking")
            self.assertIsNone(state.load(self.d))
            gate.set()

    def test_nothing_loaded_still_works(self):
        o = self.snap()
        self.assertEqual(o["version"], 1)
        self.assertEqual(ob.COMMANDS, {})


class CommandModules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pkg = "fakeonb%d" % int(time.time() * 1000)
        root = Path(self.tmp.name, self.pkg)
        root.mkdir()
        (root / "__init__.py").write_text("", encoding="utf-8")
        self.root = root
        sys.path.insert(0, self.tmp.name)
        self.logs = []
        ob._hooks["log"] = self.logs.append
        def cleanup():
            sys.path.remove(self.tmp.name)
            for m in [m for m in sys.modules if m.startswith(self.pkg)]:
                del sys.modules[m]
            ob.load_modules()
            self.tmp.cleanup()
        self.addCleanup(cleanup)

    def write(self, name, body):
        (self.root / name).write_text(textwrap.dedent(body), encoding="utf-8")

    def test_merges_commands_checks_and_fixes(self):
        self.write("cmd_a.py", "def go(d, p): pass\nCOMMANDS = {'a_go': go}\nCHECKS = {'mic': lambda: {'status': 'ok', 'detail': 'm', 'fix': None}}\nFIXES = {'mic': lambda d: None}\n")
        self.write("cmd_b.py", "def go(d, p): pass\nCOMMANDS = {'b_go': go}\n")
        self.write("notacmd.py", "COMMANDS = {'zzz': 1}\n")
        loaded = ob.load_modules(str(self.root), self.pkg)
        self.assertEqual(loaded, ["cmd_a", "cmd_b"])
        self.assertEqual(sorted(ob.COMMANDS), ["a_go", "b_go"])
        self.assertIn("mic", ob.CHECKS)
        self.assertIn("mic", ob.FIXES)
        self.assertIn("mic", detect.EXTERNAL)
        self.assertTrue(ob.handles("a_go") and ob.handles("rescan") and not ob.handles("zzz"))

    def test_duplicate_command_name_is_refused_and_logged(self):
        self.write("cmd_a.py", "def one(d, p): pass\nCOMMANDS = {'dup': one}\n")
        self.write("cmd_b.py", "def two(d, p): pass\nCOMMANDS = {'dup': two, 'ok_cmd': two}\n")
        ob.load_modules(str(self.root), self.pkg)
        self.assertEqual(ob.COMMANDS["dup"].__name__, "one")     # first (alphabetical) wins
        self.assertIn("ok_cmd", ob.COMMANDS)                     # the rest of the module still loads
        self.assertTrue(any("duplicate command 'dup'" in l for l in self.logs), self.logs)

    def test_cannot_take_over_daemon_or_builtin_commands(self):
        self.write("cmd_a.py", "def f(d, p): pass\nCOMMANDS = {'signin': f, 'rescan': f, 'fine': f}\n")
        ob.load_modules(str(self.root), self.pkg)
        self.assertEqual(sorted(ob.COMMANDS), ["fine"])
        self.assertEqual(len([l for l in self.logs if "refused" in l]), 2)

    def test_broken_module_does_not_stop_the_others(self):
        self.write("cmd_a.py", "raise RuntimeError('x')\n")
        self.write("cmd_b.py", "def f(d, p): pass\nCOMMANDS = {'fine': f}\n")
        ob.load_modules(str(self.root), self.pkg)
        self.assertEqual(list(ob.COMMANDS), ["fine"])
        self.assertTrue(any("import failed" in l for l in self.logs))

    def test_duplicate_check_id_and_builtin_override_refused(self):
        self.write("cmd_a.py", "C = lambda: {'status': 'ok', 'detail': '', 'fix': None}\nCHECKS = {'mic': C, 'brain': C, 'os': C}\n")
        self.write("cmd_b.py", "C = lambda: {'status': 'fail', 'detail': '', 'fix': None}\nCHECKS = {'mic': C}\n")
        ob.load_modules(str(self.root), self.pkg)
        self.assertEqual(list(ob.CHECKS), ["mic"])
        self.assertEqual(ob.CHECKS["mic"]()["status"], "ok")

    def test_dispatch_runs_a_part_command_off_the_main_thread_and_survives_errors(self):
        self.write("cmd_a.py", textwrap.dedent("""
            import threading
            seen = []
            def good(d, p): seen.append((threading.current_thread().name, p['x'])); d.emit('thing', {'ok': True})
            def bad(d, p): raise ValueError('secret detail')
            COMMANDS = {'good': good, 'bad': bad}
        """))
        ob.load_modules(str(self.root), self.pkg)
        d = FakeDaemon()
        ob.dispatch(d, {"cmd": "good", "x": 1})
        ob.dispatch(d, {"cmd": "bad"})
        end = time.time() + 2
        while len(d.events) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertIn(("thing", {"ok": True}), d.events)
        err = d.named("error")[0]
        self.assertEqual((err["cmd"], err["code"], err["detail"]), ("bad", "unknown", "ValueError"))
        self.assertNotIn("secret detail", json.dumps(d.events))
        mod = sys.modules[f"{self.pkg}.cmd_a"]
        self.assertNotEqual(mod.seen[0][0], threading.main_thread().name)


class Secrets(ServiceCase):
    def test_a_configured_api_key_never_appears_in_events_logs_or_state(self):
        os.environ["NIMBUS_TEST_KEY"] = SECRET
        self.addCleanup(os.environ.pop, "NIMBUS_TEST_KEY", None)
        self.keys = ["OpenAI"]
        # the key lives in the daemon's hooks; make it as reachable as it can be
        ob._hooks["secret_probe"] = lambda: SECRET
        Path(self.d, "config.json").write_text(json.dumps({"providers": [{"id": "x", "key": SECRET}]}), encoding="utf-8")
        detect.EXTERNAL["mic"] = lambda: {"status": "fail", "detail": f"upstream said: bad key {SECRET}", "fix": None}
        detect.EXTERNAL["talkback"] = mock.Mock(side_effect=RuntimeError(f"auth {SECRET}"))
        detect.invalidate()
        o = self.snap()
        ob.SERVICE.cmd_onboarding({})
        ob.dispatch(self.daemon, {"cmd": "rescan"})
        ob.dispatch(self.daemon, {"cmd": "setup_fix", "id": "signin"})
        ob.dispatch(self.daemon, {"cmd": "onboarding_set", "op": "skip", "id": "mic"})
        ob.dispatch(self.daemon, {"cmd": "onboarding_set", "op": "unknown_op"})
        time.sleep(0.6)
        ob._log(f"a part logged the key {SECRET}")
        every = json.dumps(self.daemon.events) + "\n".join(self.logs) + json.dumps(o)
        for f in Path(self.d).iterdir():
            every += f.read_text(encoding="utf-8") if f.name == "onboarding.json" else ""
        self.assertTrue(self.daemon.events)
        self.assertNotIn(SECRET, every)
        self.assertNotIn("SECRETKEY", every)
        self.assertIn("OpenAI", json.dumps(self.daemon.events))   # provider names are fine, keys are not


class Fixture(unittest.TestCase):
    """tests/fixtures/onboarding/daemon.json holds the `onboarding` objects the QML parts render. It is generated from
    the real resolver: if this fails, run `python3 tests/test_onboarding_state.py --regen`."""

    def test_fixture_matches_the_resolver(self):
        self.assertEqual(json.loads(FIXTURE.read_text(encoding="utf-8")), build_fixture())


def build_fixture():
    def st(**kw):
        s = state.fresh()
        s.update(kw)
        return s
    out = {}

    def add(name, c, s, note):
        o, _ = steps.resolve(c, s, now_ms=1_000)
        out[name] = {"note": note, "checks": {k: {"status": v["status"], "detail": v["detail"]} for k, v in c.items()},
                     "onboarding": o}
    add("first_run_no_brain", missing(), st(), "Brand new machine, nothing detected: welcome, then brain.")
    add("first_run_claude_ready", checks(), st(), "Claude Code signed in, everything else detected: welcome and try left.")
    s = st()
    steps.apply_op(s, "shown", "welcome", 1)
    steps.apply_op(s, "complete", "welcome", 2)
    steps.apply_op(s, "shown", "hotkey", 3)
    add("resume_hotkey", checks(mic=chk("todo", "Microphone not tested"),
                                hotkeys=chk("warn", "Super+Space is taken by another app")), s, "Closed the wizard on the hotkey step.")
    s = st()
    steps.apply_op(s, "skip", "mic", 5)
    add("skipped_mic", checks(mic=chk("todo")), s, "Mic skipped; stays skipped.")
    done = steps.resolve(checks(), st(phase="done"), now_ms=1)[1]
    _, s2 = steps.resolve(checks(mic=chk("fail", "Microphone is busy: another app is using it")), done, now_ms=2_000)
    o, _ = steps.resolve(checks(mic=chk("fail", "Microphone is busy: another app is using it")), s2, now_ms=62_000)   # still broken a minute later
    out["repair_mic"] = {"note": "Set up before; an update left the mic busy.", "onboarding": o}
    o, _ = steps.resolve(checks(), state.migrate_existing(True, True, now_ms=1), now_ms=1_000)
    out["migrated_existing_user"] = {"note": "Existing user: no wizard, one try card.", "onboarding": o}
    add("premiere_creator", checks(premiere=chk("warn", "Premiere panel not installed", detected=True)), st(),
        "Premiere found: the connect step covers it.")
    return json.loads(json.dumps(out))


if __name__ == "__main__":
    if "--regen" in sys.argv:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(build_fixture(), indent=1) + "\n", encoding="utf-8")
        print("wrote", FIXTURE)
    else:
        unittest.main()
