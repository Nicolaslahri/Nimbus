"""scheduler.os_wake: unit/XML golden text, register/remove/reconcile with a mocked `run`, headless claim race."""
import os
import sys
import tempfile
import unittest
import xml.dom.minidom

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
try:
    import dateutil  # noqa: F401
    HAVE_DU = True
except ImportError:
    HAVE_DU = False

from scheduler import os_wake as ow  # noqa: E402
from scheduler.model import Job, RunResult, State, Trigger  # noqa: E402
from scheduler.store import JobStore  # noqa: E402
from scheduler.testing import FakeRunner  # noqa: E402

T0 = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC


def mk(i="a1", trig=None, **kw):
    kw.setdefault("os_wake", True)
    kw.setdefault("next_run", T0 + 3600)
    return Job(id=i, name="job " + i, request="do " + i, tz=kw.pop("tz", "UTC"),
               trigger=trig or Trigger(at=T0 + 3600), **kw)


class Rec:
    """Records external commands; never touches the real system."""

    def __init__(self, rc=0, out=""):
        self.calls, self.rc, self.out, self.script = [], rc, out, None

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if self.script:
            r = self.script(argv)
            if r is not None:
                return r
        return self.rc, self.out


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.run_ = Rec()
        self.units = os.path.join(self.td.name, "units")

    def lin(self, **kw):
        kw.setdefault("env", {})
        return ow.OsWake(platform="linux", run=self.run_, unit_dir=self.units, python="/usr/bin/python3",
                         script="/opt/nimbus/nimbusd.py", **kw)

    def win(self, **kw):
        kw.setdefault("env", {})
        return ow.OsWake(platform="windows", run=self.run_, python="C:\\Py\\python.exe",
                         script="C:\\Nimbus\\nimbusd.py", tmp_dir=self.td.name, **kw)


class Golden(Base):
    def test_timer_single(self):
        self.assertEqual(ow.render_timer(mk()),
                         ow.MARK + "\n[Unit]\nDescription=Nimbus scheduled job a1\n\n[Timer]\n"
                         "OnCalendar=2027-01-15 09:00:00 UTC\nPersistent=true\nAccuracySec=1s\n"
                         "Unit=nimbus-job-a1.service\n\n[Install]\nWantedBy=timers.target\n")

    def test_service(self):
        s = ow.render_service(mk(), ["/usr/bin/python3", "/opt/my dir/nimbusd.py", "--run-job", "a1"],
                              {"NIMBUS_STATE_DIR": "/tmp/s%x"})
        self.assertIn('ExecStart="/usr/bin/python3" "/opt/my dir/nimbusd.py" "--run-job" "a1"', s)
        self.assertIn('Environment="NIMBUS_STATE_DIR=/tmp/s%%x"', s)
        self.assertIn("Type=oneshot", s)

    def test_calendar_forms(self):
        wk = Trigger(rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0")
        self.assertEqual(ow.on_calendar(mk(trig=wk, tz="Asia/Kolkata")), ["Mon..Fri *-*-* 09:00:00 Asia/Kolkata"])
        self.assertEqual(ow.on_calendar(mk(trig=Trigger(rrule="FREQ=DAILY;BYHOUR=7;BYMINUTE=30"))),
                         ["*-*-* 07:30:00 UTC"])
        self.assertEqual(ow.on_calendar(mk(trig=Trigger(rrule="FREQ=HOURLY;BYMINUTE=15"))), ["*-*-* *:15:00 UTC"])
        self.assertEqual(ow.on_calendar(mk(trig=Trigger(rrule="FREQ=WEEKLY;BYDAY=SA,MO;BYHOUR=8;BYMINUTE=5"))),
                         ["Mon,Sat *-*-* 08:05:00 UTC"])

    def test_dtstart_supplies_time(self):
        t = Trigger(rrule="FREQ=DAILY", dtstart=T0)  # 08:00 UTC
        self.assertEqual(ow.on_calendar(mk(trig=t)), ["*-*-* 08:00:00 UTC"])

    def test_not_expressible_falls_back_to_next_occurrence(self):
        for r in ("FREQ=DAILY;INTERVAL=2;BYHOUR=9", "FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=9", "FREQ=DAILY;BYHOUR=9,10"):
            self.assertEqual(ow.on_calendar(mk(trig=Trigger(rrule=r))), ["2027-01-15 09:00:00 UTC"], r)
        self.assertEqual(ow.on_calendar(mk(trig=Trigger(rrule="FREQ=DAILY;BYHOUR=9", count=3))),
                         ["2027-01-15 09:00:00 UTC"])

    def test_interval_single(self):
        self.assertEqual(ow.on_calendar(mk(trig=Trigger(interval_s=600))), ["2027-01-15 09:00:00 UTC"])

    def test_task_xml_once(self):
        x = ow.render_task_xml(mk(), "C:\\Py\\pythonw.exe", ["C:\\Nimbus dir\\nimbusd.py", "--run-job", "a1"], "UTC")
        xml.dom.minidom.parseString(x.split("\n", 1)[1])
        self.assertIn("<StartBoundary>2027-01-15T09:00:00</StartBoundary>", x)
        self.assertIn("<StartWhenAvailable>true</StartWhenAvailable>", x)
        self.assertIn("<RunLevel>LeastPrivilege</RunLevel>", x)
        self.assertIn("<WakeToRun>false</WakeToRun>", x)
        self.assertIn('<Arguments>"C:\\Nimbus dir\\nimbusd.py" --run-job a1</Arguments>', x)
        self.assertNotIn("HighestAvailable", x)

    def test_task_xml_weekly_and_wake(self):
        t = Trigger(rrule="FREQ=WEEKLY;BYDAY=MO,WE;BYHOUR=9;BYMINUTE=0")
        j = mk(trig=t, next_run=T0 + 3600)
        x = ow.render_task_xml(j, "p.exe", ["s", "--run-job", "a1"], "UTC", wake_to_run=True)
        xml.dom.minidom.parseString(x.split("\n", 1)[1])
        self.assertIn("<DaysOfWeek><Monday /><Wednesday /></DaysOfWeek>", x)
        self.assertIn("<WakeToRun>true</WakeToRun>", x)

    def test_task_xml_tz_mismatch_uses_single(self):
        t = Trigger(rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0")
        x = ow.render_task_xml(mk(trig=t, tz="Asia/Kolkata"), "p", ["--run-job", "a1"], "Europe/London")
        self.assertIn("<TimeTrigger>", x)
        self.assertNotIn("CalendarTrigger", x)

    def test_task_xml_escapes(self):
        x = ow.render_task_xml(mk(), "C:\\a&b\\p.exe", ["--run-job", "a1"], "UTC")
        self.assertIn("a&amp;b", x)

    def test_unsafe_id_rejected(self):
        for bad in ("../x", "a b", "a;b", "", "a" * 70):
            with self.assertRaises(ValueError):
                ow.render_timer(mk(i=bad))


class Linux(Base):
    def test_needs(self):
        self.assertTrue(ow.needs_os(mk()))
        self.assertFalse(ow.needs_os(mk(os_wake=False)))
        self.assertFalse(ow.needs_os(mk(state=State.PAUSED)))
        self.assertFalse(ow.needs_os(mk(state=State.CANCELLED)))
        self.assertFalse(ow.needs_os(mk(next_run=None)))
        self.assertFalse(ow.needs_os(mk(trig=Trigger(event={"type": "x"}))))

    def test_not_default_no_files_no_commands(self):
        w = self.lin()
        self.assertEqual(w.sync(mk(os_wake=False)), "skipped")
        self.assertEqual(self.run_.calls, [])
        self.assertFalse(os.path.exists(self.units))

    def test_register_writes_and_enables(self):
        w = self.lin()
        self.assertEqual(w.sync(mk()), "registered")
        self.assertTrue(os.path.exists(os.path.join(self.units, "nimbus-job-a1.timer")))
        svc = open(os.path.join(self.units, "nimbus-job-a1.service")).read()
        self.assertIn('ExecStart="/usr/bin/python3" "/opt/nimbus/nimbusd.py" "--run-job" "a1"', svc)
        self.assertEqual(self.run_.calls, [["systemctl", "--user", "daemon-reload"],
                                           ["systemctl", "--user", "enable", "--now", "nimbus-job-a1.timer"]])
        for c in self.run_.calls:  # user scope only, never elevated
            self.assertNotIn("sudo", c)
            self.assertEqual(c[:2], ["systemctl", "--user"])

    def test_idempotent_and_update(self):
        w = self.lin()
        w.sync(mk())
        n = len(self.run_.calls)
        self.assertEqual(w.sync(mk()), "unchanged")
        self.assertEqual(len(self.run_.calls), n)
        self.assertEqual(self.lin().sync(mk()), "unchanged")  # fresh manager, same files on disk
        self.assertEqual(w.sync(mk(next_run=T0 + 7200, trig=Trigger(at=T0 + 7200))), "updated")
        self.assertIn(["systemctl", "--user", "restart", "nimbus-job-a1.timer"], self.run_.calls)

    def test_reregister_next_occurrence_after_run(self):
        w = self.lin()
        t = Trigger(rrule="FREQ=DAILY;INTERVAL=2;BYHOUR=9")
        w.sync(mk(trig=t))
        self.assertEqual(w.sync(mk(trig=t, next_run=T0 + 3600 + 2 * 86400)), "updated")
        self.assertIn("2027-01-17 09:00:00 UTC", open(os.path.join(self.units, "nimbus-job-a1.timer")).read())

    def test_cancel_removes(self):
        w = self.lin()
        w.sync(mk())
        self.assertEqual(w.sync(mk(state=State.CANCELLED)), "removed")
        self.assertEqual(os.listdir(self.units), [])
        self.assertIn(["systemctl", "--user", "disable", "--now", "nimbus-job-a1.timer"], self.run_.calls)
        self.assertEqual(w.remove("a1"), "skipped")

    def test_systemctl_failure_reported_not_raised(self):
        self.run_.rc, self.run_.out = 1, "boom"
        r = self.lin().sync(mk())
        self.assertTrue(r.startswith("error"))
        self.assertIn("boom", r)

    def test_refuses_unmanaged_unit(self):
        os.makedirs(self.units)
        p = os.path.join(self.units, "nimbus-job-a1.timer")
        open(p, "w").write("[Timer]\nmine\n")
        w = self.lin()
        self.assertTrue(w.sync(mk()).startswith("error"))
        self.assertTrue(w.remove("a1").startswith("error"))
        self.assertEqual(open(p).read(), "[Timer]\nmine\n")

    def test_sync_all_reconciles_stale(self):
        w = self.lin()
        w.sync(mk("a1"))
        w.sync(mk("b2"))
        open(os.path.join(self.units, "other.timer"), "w").write("keep")
        rep = self.lin().sync_all([mk("a1"), mk("c3"), mk("d4", os_wake=False)])
        self.assertEqual(sorted(rep["registered"]), ["c3"])
        self.assertEqual(rep["stale_removed"], ["b2"])
        self.assertEqual(sorted(self.lin().list_registered()), ["a1", "c3"])
        self.assertTrue(os.path.exists(os.path.join(self.units, "other.timer")))

    def test_disabled(self):
        w = self.lin(enabled=False)
        self.assertEqual(w.sync(mk()), "skipped")
        self.assertEqual(self.run_.calls, [])

    def test_env_passthrough(self):
        self.lin(env={"NIMBUS_STATE_DIR": "/x"}).sync(mk())
        self.assertIn('NIMBUS_STATE_DIR=/x', open(os.path.join(self.units, "nimbus-job-a1.service")).read())

    def test_linger_hint_never_enables(self):
        self.run_.script = lambda a: (0, "Linger=no") if a[0] == "loginctl" else None
        h = self.lin().linger_hint("bob")
        self.assertIn("loginctl enable-linger bob", h)
        self.assertEqual([c[:2] for c in self.run_.calls], [["loginctl", "show-user"]])
        self.run_.script = lambda a: (0, "Linger=yes")
        self.assertIn("linger is on", self.lin().linger_hint("bob"))

    def test_attach_follows_store(self):
        from scheduler.engine import Engine
        from scheduler.testing import FakeClock
        with tempfile.TemporaryDirectory() as d:
            clk = FakeClock(T0)
            st = JobStore(os.path.join(d, "jobs.json"), clock=clk.time)
            eng = Engine(st, FakeRunner(), lambda ev: None, clock=clk.time, mono=clk.monotonic)
            w = self.lin()
            w.attach(eng)
            eng.add(mk("z9", next_run=None))
            self.assertIn("z9", w.list_registered())
            eng.cancel("z9")
            self.assertNotIn("z9", w.list_registered())


class Windows(Base):
    def test_register_via_xml(self):
        seen = {}

        def script(a):
            if a[:2] == ["schtasks", "/Create"]:
                with open(a[a.index("/XML") + 1], "rb") as fh:
                    seen["raw"] = fh.read()
                seen["argv"] = a
            return None
        self.run_.script = script
        w = self.win(local_tz="UTC")
        self.assertEqual(w.sync(mk()), "registered")
        self.assertEqual(seen["argv"][:5], ["schtasks", "/Create", "/TN", "\\Nimbus\\job-a1", "/XML"])
        self.assertEqual(seen["argv"][-1], "/F")
        self.assertTrue(seen["raw"].startswith(b"\xff\xfe"))
        self.assertIn("--run-job a1", seen["raw"][2:].decode("utf-16-le"))
        self.assertEqual(os.listdir(self.td.name), [])  # temp xml removed
        self.assertEqual(w.sync(mk()), "unchanged")

    def test_remove_on_cancel(self):
        w = self.win(local_tz="UTC")
        w.sync(mk())
        self.assertEqual(w.sync(mk(state=State.CANCELLED)), "removed")
        self.assertEqual(self.run_.calls[-1], ["schtasks", "/Delete", "/TN", "\\Nimbus\\job-a1", "/F"])

    def test_missing_task_on_delete_is_ok(self):
        self.run_.rc, self.run_.out = 1, "ERROR: The system cannot find the file specified."
        self.assertEqual(self.win().remove("a1"), "skipped")

    def test_failure_reported(self):
        self.run_.rc, self.run_.out = 1, "Access is denied"
        self.assertTrue(self.win().sync(mk()).startswith("error"))

    def test_list_registered_parses_query(self):
        self.run_.out = '"\\Nimbus\\job-a1","N/A","Ready"\n"\\Other\\job-z","N/A","Ready"\n"\\Nimbus\\job-b2","x","Ready"\n'
        self.assertEqual(self.win().list_registered(), ["a1", "b2"])

    def test_no_admin_no_shell(self):
        self.win(local_tz="UTC").sync(mk())
        for c in self.run_.calls:
            self.assertNotIn("/RU", c)
            self.assertEqual(c[0], "schtasks")

    def test_command_prefers_pythonw_if_present(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "pythonw.exe"), "w").close()
            w = ow.OsWake(platform="windows", run=self.run_, python=os.path.join(d, "python.exe"), script="s.py")
            self.assertEqual(os.path.basename(w.command("a1")[0]), "pythonw.exe")


class Headless(Base):
    def store(self, clk=None):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return JobStore(os.path.join(d.name, "jobs.json"))

    def test_runs_due_job_and_claims(self):
        st = self.store()
        st.add(mk(next_run=T0))
        r = FakeRunner()
        said = []
        out = ow.run_job_headless("a1", store=st, runner=r, notify=said.append, clock=lambda: T0 + 2)
        self.assertEqual(out["status"], "ran")
        self.assertEqual(len(r.calls), 1)
        self.assertEqual(st.get("a1").last_claim, T0)
        self.assertTrue(said)

    def test_claim_race_loser_skips(self):
        st = self.store()
        st.add(mk(next_run=T0))
        self.assertTrue(st.claim("a1", T0))  # the daemon got there first
        r = FakeRunner()
        out = ow.run_job_headless("a1", store=st, runner=r, clock=lambda: T0 + 1)
        self.assertEqual(out["status"], "claimed")
        self.assertEqual(r.calls, [])

    def test_two_headless_runs_one_executes(self):
        st = self.store()
        st.add(mk(next_run=T0))
        r = FakeRunner()
        a = ow.run_job_headless("a1", store=st, runner=r, clock=lambda: T0 + 1)
        b = ow.run_job_headless("a1", store=st, runner=r, clock=lambda: T0 + 1)
        self.assertEqual(sorted([a["status"], b["status"]]), ["not_due", "ran"])
        self.assertEqual(len(r.calls), 1)

    def test_not_due_and_missing(self):
        st = self.store()
        st.add(mk(next_run=T0 + 5000))
        r = FakeRunner()
        self.assertEqual(ow.run_job_headless("a1", store=st, runner=r, clock=lambda: T0)["status"], "not_due")
        self.assertEqual(ow.run_job_headless("nope", store=st, runner=r, clock=lambda: T0)["status"], "missing")
        self.assertEqual(r.calls, [])

    def test_risky_job_held_not_run(self):
        st = self.store()
        st.add(mk(next_run=T0, needs_confirm=True, risk=["send"]))
        r = FakeRunner()
        said = []
        out = ow.run_job_headless("a1", store=st, runner=r, notify=said.append, clock=lambda: T0 + 1)
        self.assertEqual(out["status"], "held")
        self.assertEqual(st.get("a1").state, State.HELD)
        self.assertEqual(r.calls, [])
        self.assertIn("confirmation", said[0])

    @unittest.skipUnless(HAVE_DU, "needs python-dateutil for repeat rules")
    def test_recurring_advances_next_run(self):
        st = self.store()
        st.add(mk(trig=Trigger(rrule="FREQ=DAILY;BYHOUR=8;BYMINUTE=0"), next_run=T0))
        out = ow.run_job_headless("a1", store=st, runner=FakeRunner(), clock=lambda: T0 + 1)
        self.assertEqual(out["status"], "ran")
        self.assertGreater(st.get("a1").next_run, T0)

    def test_runner_unavailable_fails_loudly(self):
        st = self.store()
        st.add(mk(next_run=T0))
        out = ow.run_job_headless("a1", store=st, clock=lambda: T0 + 1)
        self.assertEqual(out["status"], "ran")
        self.assertEqual(out["outcome"], "failed")

    def test_never_raises(self):
        class Bad:
            def get(self, i):
                raise RuntimeError("x")
        self.assertEqual(ow.run_job_headless("a1", store=Bad())["status"], "error")


if __name__ == "__main__":
    unittest.main()
