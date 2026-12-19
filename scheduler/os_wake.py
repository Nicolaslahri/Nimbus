"""scheduler.os_wake: optional OS-level persistence so a job fires even when Nimbus is closed or after a reboot.

Only jobs with `os_wake=True` are registered (never the default). Everything is user scope, no elevation:
  Linux    ~/.config/systemd/user/nimbus-job-<id>.timer + .service  (systemctl --user)
  Windows  Task Scheduler task "\\Nimbus\\job-<id>" created from generated Task XML (schtasks /XML), least privilege
The OS entry runs `<python> nimbusd.py --run-job <id>`, which calls run_job_headless() below. The in-daemon engine and
the headless run both claim an occurrence through store.claim(), so an occurrence never runs twice.

Limits (documented, not hidden): user timers do not wake a suspended machine and need `loginctl enable-linger` to run
while logged out (linger_hint() offers it, nothing here ever runs it); recurrences that cannot be expressed natively are
registered as the next single occurrence and re-registered after every run.

Nothing here calls systemctl/schtasks directly: every external command goes through the injectable `run`.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable, Optional
from xml.sax.saxutils import escape as _xesc

from .model import Job, State

MARK = "# nimbus-managed: scheduler.os_wake (do not edit; removed with the job)"
PREFIX = "nimbus-job-"
WIN_FOLDER = "Nimbus"
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DAYS = {"MO": "Mon", "TU": "Tue", "WE": "Wed", "TH": "Thu", "FR": "Fri", "SA": "Sat", "SU": "Sun"}
_WIN_DAYS = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday",
             "SA": "Saturday", "SU": "Sunday"}
_WEEKDAYS = ["MO", "TU", "WE", "TH", "FR"]


def _is_windows() -> bool:
    return sys.platform.startswith("win")


# ---- helpers -------------------------------------------------------------------------------------------------
def needs_os(job: Job) -> bool:
    """True when this job should have an OS entry right now."""
    return bool(job.os_wake and job.state in (State.ACTIVE, State.RUNNING, State.HELD)
                and job.next_run is not None and job.trigger.kind != "event")


def _check_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not _ID.match(job_id):
        raise ValueError("unsafe job id")
    return job_id


def _fmt_utc(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_rule(rrule: str) -> dict:
    return {k.upper(): v.upper() for k, _, v in (p.partition("=") for p in rrule.replace("RRULE:", "").split(";") if p)}


def calendar_spec(job: Job) -> Optional[dict]:
    """Express a recurring job as {'days': [MO..], 'hour': int|None, 'minute': int} or None when not expressible.

    Expressible: FREQ=DAILY / WEEKLY(BYDAY) / HOURLY with INTERVAL 1 (or absent), one BYHOUR/BYMINUTE, no COUNT/UNTIL,
    no BYSETPOS/BYMONTH*. Time of day comes from BYHOUR/BYMINUTE or else from dtstart in the job's timezone.
    """
    t = job.trigger
    if not t.rrule or t.count is not None or t.until is not None:
        return None
    r = parse_rule(t.rrule)
    if any(k not in ("FREQ", "BYDAY", "BYHOUR", "BYMINUTE", "BYSECOND", "INTERVAL", "WKST") for k in r):
        return None
    if r.get("INTERVAL", "1") != "1" or r.get("BYSECOND", "0") not in ("0", "00"):
        return None
    freq = r.get("FREQ")
    start = None
    if t.dtstart is not None:
        try:
            from zoneinfo import ZoneInfo
            start = _dt.datetime.fromtimestamp(t.dtstart, ZoneInfo(job.tz))
        except Exception:
            return None
    try:
        minute = int(r["BYMINUTE"]) if "BYMINUTE" in r else (start.minute if start else 0)
        if freq == "HOURLY":
            if "BYHOUR" in r or "BYDAY" in r:
                return None
            return {"days": None, "hour": None, "minute": minute}
        if "," in r.get("BYHOUR", ""):
            return None
        hour = int(r["BYHOUR"]) if "BYHOUR" in r else (start.hour if start else None)
    except ValueError:
        return None
    if hour is None or not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    if freq == "DAILY" and "BYDAY" not in r:
        return {"days": None, "hour": hour, "minute": minute}
    if freq in ("WEEKLY", "DAILY"):
        days = [d for d in r.get("BYDAY", "").split(",") if d]
        if freq == "WEEKLY" and not days:
            if start is None:
                return None
            days = [list(_DAYS)[start.weekday()]]
        if not days or any(d not in _DAYS for d in days):
            return None
        order = list(_DAYS)
        days = sorted(set(days), key=order.index)
        return {"days": days, "hour": hour, "minute": minute}
    return None


def on_calendar(job: Job) -> list[str]:
    """systemd OnCalendar= lines for the job: native when expressible, else the next single occurrence in UTC."""
    spec = calendar_spec(job)
    if spec:
        tz = job.tz if re.match(r"^[A-Za-z0-9_+\-/]+$", job.tz or "") else "UTC"
        if spec["hour"] is None:
            return [f"*-*-* *:{spec['minute']:02d}:00 {tz}"]
        days = ""
        if spec["days"]:
            days = ("Mon..Fri " if spec["days"] == _WEEKDAYS else ",".join(_DAYS[d] for d in spec["days"]) + " ")
        return [f"{days}*-*-* {spec['hour']:02d}:{spec['minute']:02d}:00 {tz}"]
    return [f"{_fmt_utc(job.next_run)} UTC"]


def _sd_quote(arg: str) -> str:
    a = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"' + a + '"'


# ---- renderers (pure; golden-tested) -------------------------------------------------------------------------
def render_timer(job: Job) -> str:
    _check_id(job.id)
    lines = [MARK, "[Unit]", f"Description=Nimbus scheduled job {job.id}", "", "[Timer]"]
    lines += [f"OnCalendar={c}" for c in on_calendar(job)]
    lines += ["Persistent=true", "AccuracySec=1s", f"Unit={PREFIX}{job.id}.service", "", "[Install]", "WantedBy=timers.target", ""]
    return "\n".join(lines)


def render_service(job: Job, argv: list[str], env: Optional[dict] = None) -> str:
    _check_id(job.id)
    lines = [MARK, "[Unit]", f"Description=Nimbus job {job.id} (headless run)", "", "[Service]", "Type=oneshot"]
    for k, v in sorted((env or {}).items()):
        lines.append("Environment=" + _sd_quote(f"{k}={v}"))
    lines += ["ExecStart=" + " ".join(_sd_quote(a) for a in argv), "TimeoutStartSec=3600", ""]
    return "\n".join(lines)


def _win_start(ts: float, local_tz: Optional[str]) -> str:
    if local_tz:
        try:
            from zoneinfo import ZoneInfo
            return _dt.datetime.fromtimestamp(ts, ZoneInfo(local_tz)).strftime("%Y-%m-%dT%H:%M:%S")
        except Exception:
            pass
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")


def render_task_xml(job: Job, exe: str, args: list[str], local_tz: Optional[str] = None, wake_to_run: bool = False,
                    now: Optional[float] = None) -> str:
    """Windows Task Scheduler XML (1.2 schema). Least privilege, runs only when the user is logged on."""
    _check_id(job.id)
    spec = calendar_spec(job) if (local_tz and job.tz == local_tz) else None
    if spec:
        start_ref = job.next_run
        sb = _win_start(start_ref, local_tz)
        day0 = sb.split("T")[0]
        hhmm = f"{(spec['hour'] if spec['hour'] is not None else 0):02d}:{spec['minute']:02d}:00"
        if spec["hour"] is None:
            trig = (f"<TimeTrigger><StartBoundary>{sb}</StartBoundary><Repetition><Interval>PT1H</Interval></Repetition>"
                    f"<Enabled>true</Enabled></TimeTrigger>")
        elif spec["days"]:
            days = "".join(f"<{_WIN_DAYS[d]} />" for d in spec["days"])
            trig = (f"<CalendarTrigger><StartBoundary>{day0}T{hhmm}</StartBoundary><Enabled>true</Enabled>"
                    f"<ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>"
                    f"</CalendarTrigger>")
        else:
            trig = (f"<CalendarTrigger><StartBoundary>{day0}T{hhmm}</StartBoundary><Enabled>true</Enabled>"
                    f"<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    else:
        trig = (f"<TimeTrigger><StartBoundary>{_win_start(job.next_run, local_tz)}</StartBoundary>"
                f"<Enabled>true</Enabled></TimeTrigger>")
    arg_s = " ".join(win_quote(a) for a in args)
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        f'  <RegistrationInfo><Description>Nimbus scheduled job {job.id}</Description></RegistrationInfo>\n'
        f'  <Triggers>{trig}</Triggers>\n'
        '  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType>'
        '<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n'
        '  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>'
        '<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>'
        '<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable>'
        f'<WakeToRun>{"true" if wake_to_run else "false"}</WakeToRun><ExecutionTimeLimit>PT1H</ExecutionTimeLimit>'
        '<Enabled>true</Enabled></Settings>\n'
        '  <Actions Context="Author"><Exec>'
        f'<Command>{_xesc(exe)}</Command><Arguments>{_xesc(arg_s)}</Arguments></Exec></Actions>\n'
        '</Task>\n')


def win_quote(a: str) -> str:
    """One argument for a Windows command line (CommandLineToArgvW rules: backslashes before a quote are doubled)."""
    a = re.sub(r"[\x00-\x1f]", " ", a)
    if a and not re.search(r'[\s"]', a):
        return a
    out, bs = [], 0
    for ch in a:
        if ch == "\\":
            bs += 1
        elif ch == '"':
            out.append("\\" * (bs * 2 + 1) + '"')
            bs = 0
        else:
            out.append("\\" * bs + ch)
            bs = 0
    out.append("\\" * (bs * 2))
    return '"' + "".join(out) + '"'


# ---- the manager ---------------------------------------------------------------------------------------------
Run = Callable[..., "tuple[int, str]"]


def _default_run(argv: list[str], timeout: float = 30.0) -> "tuple[int, str]":
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, shell=False, encoding="utf-8")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, "not found: " + argv[0]
    except Exception as e:  # timeout etc.
        return 1, str(e)


class OsWake:
    """Registers/removes OS entries for jobs. Every method is safe to call from engine hooks: it never raises."""

    def __init__(self, platform: Optional[str] = None, run: Optional[Run] = None, unit_dir: Optional[str] = None,
                 python: Optional[str] = None, script: Optional[str] = None, env: Optional[dict] = None,
                 local_tz: Optional[str] = None, wake_to_run: bool = False, tmp_dir: Optional[str] = None,
                 enabled: bool = True) -> None:
        self.platform = platform or ("windows" if _is_windows() else "linux")
        self.run = run or _default_run
        self.unit_dir = unit_dir or os.path.join(
            os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "systemd", "user")
        self.python = python or sys.executable
        self.script = script or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nimbusd.py")
        self.env = env if env is not None else ({"NIMBUS_STATE_DIR": os.environ["NIMBUS_STATE_DIR"]}
                                                 if os.environ.get("NIMBUS_STATE_DIR") else {})
        self.local_tz = local_tz
        self.wake_to_run = wake_to_run
        self.tmp_dir = tmp_dir
        self.enabled = enabled
        self._lock = threading.RLock()
        self._sig: dict[str, str] = {}  # job id -> signature of what is registered (skip redundant work)
        self.errors: list[str] = []

    # -- commands --
    def command(self, job_id: str) -> list[str]:
        py = self.python
        if self.platform == "windows":
            w = os.path.join(os.path.dirname(py), "pythonw.exe")
            if os.path.basename(py).lower() == "python.exe" and os.path.exists(w):
                py = w
        return [py, self.script, "--run-job", _check_id(job_id)]

    def _err(self, msg: str) -> str:
        self.errors = (self.errors + [msg])[-20:]
        return "error: " + msg

    # -- public API --
    def sync(self, job: Job) -> str:
        """Make the OS entry match the job. Returns registered|updated|unchanged|removed|skipped|error: ..."""
        if not self.enabled:
            return "skipped"
        try:
            with self._lock:
                if not needs_os(job):
                    return self._remove(job.id) if (self._known(job.id) or job.id in self._sig) else "skipped"
                return self._register(job)
        except Exception as e:
            return self._err(f"{type(e).__name__}: {e}")

    def remove(self, job_id: str) -> str:
        try:
            with self._lock:
                return self._remove(job_id)
        except Exception as e:
            return self._err(f"{type(e).__name__}: {e}")

    def sync_all(self, jobs: Iterable[Job]) -> dict:
        """Reconcile: register what is needed, drop entries of jobs that are gone or no longer need one."""
        out: dict = {"registered": [], "removed": [], "stale_removed": [], "errors": []}
        if not self.enabled:
            return out
        jobs = list(jobs)
        keep = {j.id for j in jobs if needs_os(j)}
        for j in jobs:
            r = self.sync(j)
            if r in ("registered", "updated"):
                out["registered"].append(j.id)
            elif r == "removed":
                out["removed"].append(j.id)
            elif r.startswith("error"):
                out["errors"].append(r)
        try:
            for jid in sorted(set(self.list_registered()) - keep):
                r = self.remove(jid)
                (out["stale_removed"] if r == "removed" else out["errors"]).append(jid if r == "removed" else r)
        except Exception as e:
            out["errors"].append(self._err(str(e)))
        return out

    def list_registered(self) -> list[str]:
        """Job ids that have a Nimbus-managed OS entry."""
        if self.platform == "windows":
            rc, out = self.run(["schtasks", "/Query", "/FO", "CSV", "/NH"])
            if rc != 0:
                return []
            ids = []
            for line in out.splitlines():
                m = re.match(r'^"\\' + WIN_FOLDER + r'\\job-([A-Za-z0-9_-]+)"', line.strip())
                if m:
                    ids.append(m.group(1))
            return ids
        try:
            names = os.listdir(self.unit_dir)
        except OSError:
            return []
        ids = []
        for n in names:
            m = re.match(r"^" + PREFIX + r"([A-Za-z0-9_-]+)\.timer$", n)
            if m and self._managed(os.path.join(self.unit_dir, n)):
                ids.append(m.group(1))
        return ids

    def attach(self, engine: Any) -> None:
        """Keep OS entries in step with the engine: after every run (re-register next occurrence) and on store changes."""
        store = engine.store

        def resync(*_a: Any) -> None:
            self.sync_all(store.all())

        engine.add_hook("after_run", lambda job, result: self.sync(store.get(job.id) or job))
        engine.add_hook("changed", resync)
        resync()

    def available(self) -> bool:
        cmd = ["schtasks", "/?"] if self.platform == "windows" else ["systemctl", "--user", "--version"]
        return self.run(cmd)[0] == 0

    def linger_hint(self, user: Optional[str] = None) -> str:
        """Advice only; never runs anything that changes state."""
        if self.platform == "windows":
            return "Tasks run while you are logged on. Enable 'wake to run' in Nimbus settings to wake a sleeping PC."
        user = user or os.environ.get("USER") or "$USER"
        rc, out = self.run(["loginctl", "show-user", user, "-p", "Linger"])
        if rc == 0 and "Linger=yes" in out:
            return "linger is on: scheduled jobs also run while you are logged out."
        return (f"Jobs run while you are logged in. To also run them while logged out or right after boot, "
                f"run: loginctl enable-linger {user}  (not done automatically). A suspended machine is not woken.")

    # -- internals --
    def _known(self, job_id: str) -> bool:
        if self.platform == "windows":
            return job_id in self._sig
        return os.path.exists(os.path.join(self.unit_dir, f"{PREFIX}{job_id}.timer"))

    @staticmethod
    def _managed(path: str) -> bool:
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.readline().strip() == MARK
        except OSError:
            return False

    def _register(self, job: Job) -> str:
        return self._reg_win(job) if self.platform == "windows" else self._reg_linux(job)

    def _remove(self, job_id: str) -> str:
        _check_id(job_id)
        self._sig.pop(job_id, None)
        return self._rm_win(job_id) if self.platform == "windows" else self._rm_linux(job_id)

    # linux
    def _reg_linux(self, job: Job) -> str:
        timer, service = render_timer(job), render_service(job, self.command(job.id), self.env)
        tpath = os.path.join(self.unit_dir, f"{PREFIX}{job.id}.timer")
        spath = os.path.join(self.unit_dir, f"{PREFIX}{job.id}.service")
        sig = timer + "\0" + service
        existed = os.path.exists(tpath)
        if existed and not self._managed(tpath):
            return self._err(f"refusing to overwrite unmanaged unit {os.path.basename(tpath)}")
        if existed and self._sig.get(job.id) == sig:
            return "unchanged"
        if existed and self._read(tpath) == timer and self._read(spath) == service:
            self._sig[job.id] = sig
            return "unchanged"
        os.makedirs(self.unit_dir, exist_ok=True)
        for p, text in ((spath, service), (tpath, timer)):
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, p)
        for cmd in (["systemctl", "--user", "daemon-reload"],
                    ["systemctl", "--user", "enable", "--now", f"{PREFIX}{job.id}.timer"]):
            rc, out = self.run(cmd)
            if rc != 0:
                return self._err(f"{' '.join(cmd)} failed: {out.strip()[:200]}")
        if existed:  # a rewritten timer must be restarted to re-arm with the new OnCalendar
            self.run(["systemctl", "--user", "restart", f"{PREFIX}{job.id}.timer"])
        self._sig[job.id] = sig
        return "updated" if existed else "registered"

    @staticmethod
    def _read(p: str) -> Optional[str]:
        try:
            with open(p, encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return None

    def _rm_linux(self, job_id: str) -> str:
        tpath = os.path.join(self.unit_dir, f"{PREFIX}{job_id}.timer")
        spath = os.path.join(self.unit_dir, f"{PREFIX}{job_id}.service")
        if not os.path.exists(tpath) and not os.path.exists(spath):
            return "skipped"
        if os.path.exists(tpath) and not self._managed(tpath):
            return self._err(f"refusing to remove unmanaged unit {os.path.basename(tpath)}")
        self.run(["systemctl", "--user", "disable", "--now", f"{PREFIX}{job_id}.timer"])
        for p in (tpath, spath):
            try:
                os.remove(p)
            except OSError:
                pass
        self.run(["systemctl", "--user", "daemon-reload"])
        return "removed"

    # windows
    def task_name(self, job_id: str) -> str:
        return f"\\{WIN_FOLDER}\\job-{_check_id(job_id)}"

    def _reg_win(self, job: Job) -> str:
        cmd = self.command(job.id)
        xml = render_task_xml(job, cmd[0], cmd[1:], self.local_tz, self.wake_to_run)
        if self._sig.get(job.id) == xml:
            return "unchanged"
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".xml", prefix="nimbus-task-", dir=self.tmp_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(b"\xff\xfe" + xml.encode("utf-16-le"))  # schtasks wants UTF-16 LE with a BOM
            rc, out = self.run(["schtasks", "/Create", "/TN", self.task_name(job.id), "/XML", path, "/F"])
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        if rc != 0:
            return self._err(f"schtasks /Create failed: {out.strip()[:200]}")
        existed = job.id in self._sig
        self._sig[job.id] = xml
        return "updated" if existed else "registered"

    def _rm_win(self, job_id: str) -> str:
        rc, out = self.run(["schtasks", "/Delete", "/TN", self.task_name(job_id), "/F"])
        if rc != 0:
            if "cannot find" in out.lower() or "does not exist" in out.lower():
                return "skipped"
            return self._err(f"schtasks /Delete failed: {out.strip()[:200]}")
        return "removed"


# ---- singleton convenience -----------------------------------------------------------------------------------
_WAKE: Optional[OsWake] = None


def get() -> OsWake:
    global _WAKE
    if _WAKE is None:
        _WAKE = OsWake()
    return _WAKE


def sync(job: Job) -> str:
    return get().sync(job)


def remove(job_id: str) -> str:
    return get().remove(job_id)


def sync_all(jobs: Iterable[Job]) -> dict:
    return get().sync_all(jobs)


# ---- headless one-shot: `nimbusd.py --run-job <id>` ------------------------------------------------------------
def run_job_headless(job_id: str, store: Any = None, runner: Any = None, notify: Optional[Callable[[str], None]] = None,
                     clock: Callable[[], float] = time.time, early_s: float = 90.0, wait_s: float = 3600.0,
                     wake: Optional[OsWake] = None) -> dict:
    """Run one OS-triggered occurrence with no UI. Returns {"status": ..., "text": ...}; never raises.

    status: ran | not_due | claimed (the daemon or an earlier run already took it) | held | missing | error.
    No presence is available here, so a job that needed confirmation (needs_confirm / risk) is HELD and reported,
    never run silently.
    """
    from .engine import Engine, compute_next
    from .model import RunResult
    say = notify or (lambda _t: None)
    try:
        if store is None:
            from .store import JobStore
            store = JobStore()
        job = store.get(job_id)
        if job is None:
            return {"status": "missing", "text": "job not found"}
        if not job.live or job.state == State.PAUSED:
            return {"status": "not_due", "text": f"job is {job.state.value}"}
        now = clock()
        occ = job.next_run
        if occ is None or occ - now > early_s:
            return {"status": "not_due", "text": "not due yet"}
        if job.needs_confirm or job.risk:
            store.update(job_id, state=State.HELD)
            why = f"'{job.name}' needs your confirmation and nobody was there to give it"
            say(why)
            return {"status": "held", "text": why}
        if not store.claim(job_id, occ):
            return {"status": "claimed", "text": "this occurrence already ran"}
        if runner is None:
            from .protocols import UnavailableRunner
            runner = UnavailableRunner()
        eng = Engine(store, runner, lambda ev: None, clock=clock)
        fut = eng.fire_now(job_id)
        res = fut.result(timeout=wait_s) if fut is not None else RunResult("failed", "could not start")
        fresh = store.get(job_id)
        if fresh is not None and fresh.trigger.recurring:
            store.update(job_id, next_run=compute_next(fresh.trigger, fresh.tz, max(now, occ)))
        if wake is not None and fresh is not None:
            wake.sync(store.get(job_id) or fresh)
        text = (res.text or res.outcome) if res else "done"
        say(f"{job.name}: {text}")
        return {"status": "ran", "outcome": res.outcome, "text": text}
    except Exception as e:
        return {"status": "error", "text": f"{type(e).__name__}: {e}"}
