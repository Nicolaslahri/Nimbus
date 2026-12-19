"""Sandboxed code runner: Nimbus solves data and conversion tasks by writing a small script and running it here.

Isolation per OS (an adapter each; tests mock them):
  Linux    bubblewrap (read-only root, private /tmp, home hidden, new PID/IPC/UTS/net namespaces); fallback docker or
           podman (--read-only, --network none, --cap-drop ALL, memory and pid limits).
  Windows  a temp-dir jail plus a Job Object (memory cap, one-process-tree kill, no UI access). Windows cannot cut the
           network for one process, so network "off" is NOT enforced there; the result says so and the guard card warns.
  macOS    no sandbox adapter: refuses to run unless the config opts in (sandbox.allow_unsandboxed).
Every run has a wall-clock timeout (the whole process tree is killed), an address-space cap, a file-size cap and
capped output. The caller must show the code to the user and get a yes first (see guard_summary).
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"

DEFAULTS = {
    "enabled": True,
    "timeout_s": 20,          # wall clock per run
    "max_timeout_s": 120,     # the model cannot ask for more than this
    "memory_mb": 512,
    "file_mb": 64,            # biggest single file a run may write
    "max_output_chars": 20000,
    "max_out_files": 20,
    "max_in_mb": 50,
    "allow_network": True,    # whether the model may even ask for network (the user still confirms each run)
    "allow_unsandboxed": False,
    "image": "python:3.12-slim",
    "runtime": "auto",        # auto | bwrap | docker | podman | jobobject
}

LANGS = {
    "python": {"ext": "py", "cmd": ["python3", "{f}"], "win": [sys.executable or "python", "{f}"]},
    "bash": {"ext": "sh", "cmd": ["bash", "{f}"], "win": ["bash", "{f}"]},
}
ALIASES = {"py": "python", "python3": "python", "sh": "bash", "shell": "bash"}

# Things worth a loud line in the confirmation card. Informational only: the sandbox is the real protection.
RISKY = [
    (re.compile(r"\b(rm\s+-[a-z]*[rf]|shutil\.rmtree|os\.remove|os\.unlink|\.unlink\()"), "deletes files (only inside the scratch folder)"),
    (re.compile(r"\b(curl|wget|requests|urllib|socket|http\.client|aiohttp|httpx|ftplib|smtplib)\b"), "talks to the network"),
    (re.compile(r"\b(subprocess|os\.system|os\.popen|eval|exec)\b"), "starts other programs or runs generated code"),
    (re.compile(r"(/etc/|/home/|~/|\.ssh|\.aws|\.config|id_rsa|\.env\b|/proc/|/sys/)"), "touches paths outside the scratch folder"),
]


class SandboxError(Exception):
    pass


@dataclass
class Result:
    ok: bool
    rc: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    truncated: bool = False
    seconds: float = 0.0
    backend: str = ""
    network: bool = False
    network_enforced: bool = True
    files: list = field(default_factory=list)   # [{"name","size","path"}] copied to out_dir
    out_dir: str = ""
    error: str = ""

    def summary(self) -> str:
        """One short line for the model and for logs."""
        if self.error:
            return "FAILED: " + self.error
        bits = [f"exit {self.rc}" if not self.timed_out else "timed out", f"{self.seconds:.1f}s", self.backend]
        return ", ".join(bits)

    def as_text(self, limit: int = 6000) -> str:
        parts = [self.summary()]
        if self.stdout:
            parts.append("stdout:\n" + self.stdout[:limit])
        if self.stderr:
            parts.append("stderr:\n" + self.stderr[:limit // 2])
        if self.files:
            parts.append("files: " + ", ".join(f"{f['name']} ({f['size']} B) -> {f['path']}" for f in self.files))
        return "\n".join(parts)


# ---- config -------------------------------------------------------------------------------------------------------

def settings(cfg: dict | None = None) -> dict:
    s = dict(DEFAULTS)
    s.update((cfg or {}).get("sandbox") or {})
    return s


def norm_lang(lang: str) -> str:
    lang = (lang or "python").strip().lower()
    lang = ALIASES.get(lang, lang)
    if lang not in LANGS:
        raise SandboxError(f"unsupported language {lang!r}; use python or bash")
    return lang


# ---- backends ------------------------------------------------------------------------------------------------------

def detect(cfg: dict | None = None) -> str:
    """The isolation backend that would be used: bwrap | docker | podman | jobobject | none."""
    want = settings(cfg)["runtime"]
    if IS_WIN:
        return "jobobject" if want in ("auto", "jobobject") else "none"
    if IS_MAC:
        return "none"
    order = ["bwrap", "docker", "podman"] if want == "auto" else [want]
    for name in order:
        if name in ("bwrap", "docker", "podman") and shutil.which(name) and (name != "bwrap" or _bwrap_works()):
            return name
    return "none"


_bwrap_ok: bool | None = None


def _bwrap_works() -> bool:
    """bwrap can be installed yet blocked (no user namespaces); try a no-op once."""
    global _bwrap_ok
    if _bwrap_ok is None:
        try:
            r = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True, timeout=10)
            _bwrap_ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            _bwrap_ok = False
    return _bwrap_ok


def _limits_preexec(mem_mb: int, file_mb: int):
    def fn():
        import resource
        os.setsid()
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 2**20, mem_mb * 2**20))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_mb * 2**20, file_mb * 2**20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return fn


def bwrap_argv(work: str, inner: list[str], network: bool) -> list[str]:
    a = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all"]
    if network:
        a.append("--share-net")
    a += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/run",
          "--tmpfs", os.path.expanduser("~"), "--bind", work, "/tmp/work", "--chdir", "/tmp/work",
          "--clearenv", "--setenv", "TMPDIR", "/tmp",
          "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8",
          "--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--setenv", "HOME", "/tmp/work"]
    return a + inner


def container_argv(rt: str, work: str, inner: list[str], network: bool, name: str, image: str, mem_mb: int) -> list[str]:
    a = [rt, "run", "--rm", "--name", name, "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
         "--memory", f"{mem_mb}m", "--memory-swap", f"{mem_mb}m", "--pids-limit", "128", "--tmpfs", "/tmp:size=64m",
         "-v", f"{work}:/work", "-w", "/work", "-e", "HOME=/work"]
    a += [] if network else ["--network", "none"]
    return a + [image] + inner


def _kill_tree(p: subprocess.Popen) -> None:
    try:
        if IS_WIN:
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        p.kill()
    except OSError:
        pass


# ---- Windows Job Object (ctypes; only touched on Windows) --------------------------------------------------------

def _job_for(proc: subprocess.Popen, mem_mb: int):
    """Put the process in a Job Object that kills the tree on close, caps memory and processes, blocks UI access."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class EXT(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class UI(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise SandboxError("could not create a Job Object")
    info = EXT()
    # KILL_ON_JOB_CLOSE | ACTIVE_PROCESS | PROCESS_MEMORY | JOB_MEMORY | DIE_ON_UNHANDLED_EXCEPTION
    info.Basic.LimitFlags = 0x2000 | 0x8 | 0x100 | 0x200 | 0x400
    info.Basic.ActiveProcessLimit = 32
    info.ProcessMemoryLimit = info.JobMemoryLimit = mem_mb * 2**20
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise SandboxError("could not set Job Object limits")
    ui = UI()
    ui.UIRestrictionsClass = 0xFF  # desktop, display settings, exit windows, global atoms, handles, clipboard...
    k32.SetInformationJobObject(job, 4, ctypes.byref(ui), ctypes.sizeof(ui))
    if not k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
        raise SandboxError("could not assign the process to the Job Object")
    return job


def _close_job(job) -> None:
    if job:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(job)


# ---- running -------------------------------------------------------------------------------------------------------

def _copy_inputs(files, work: str, max_mb: int) -> list[str]:
    names = []
    total = 0
    for src in files or []:
        src = os.path.abspath(os.path.expanduser(str(src)))
        if not os.path.isfile(src):
            raise SandboxError(f"input is not a file: {src}")
        total += os.path.getsize(src)
        if total > max_mb * 2**20:
            raise SandboxError(f"inputs are over {max_mb} MB")
        dst = os.path.join(work, os.path.basename(src))
        shutil.copyfile(src, dst)
        names.append(os.path.basename(src))
    return names


def _collect(work: str, skip: set[str], out_dir: str, cfg: dict) -> list[dict]:
    """Copy new regular files (no symlinks) from the scratch dir to out_dir, capped in count and size."""
    found = []
    cap = cfg["max_out_files"]
    for root, dirs, names in os.walk(work):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for n in names:
            p = os.path.join(root, n)
            rel = os.path.relpath(p, work)
            if rel in skip or os.path.islink(p) or not os.path.isfile(p):
                continue
            size = os.path.getsize(p)
            if len(found) >= cap or size > cfg["file_mb"] * 2**20:
                continue
            os.makedirs(out_dir, exist_ok=True)
            dst = os.path.join(out_dir, rel.replace(os.sep, "_"))
            shutil.copyfile(p, dst)
            found.append({"name": rel, "size": size, "path": dst})
    return found


def _read_capped(stream, limit: int, sink: list, flag: list) -> None:
    n = 0
    while True:
        chunk = stream.read(4096)
        if not chunk:
            return
        if n < limit:
            sink.append(chunk[: limit - n])
        else:
            flag[0] = True
        n += len(chunk)
        if n > limit:
            flag[0] = True


def run(code: str, lang: str = "python", *, network: bool = False, timeout: float | None = None,
        files: list | None = None, cfg: dict | None = None, out_root: str | None = None,
        backend: str | None = None) -> Result:
    """Run code in the sandbox. Never raises for a failing script; raises SandboxError only for setup problems."""
    s = settings(cfg)
    if not s["enabled"]:
        raise SandboxError("code running is turned off in the config (sandbox.enabled)")
    lang = norm_lang(lang)
    if not isinstance(code, str) or not code.strip():
        raise SandboxError("no code to run")
    if len(code) > 200_000:
        raise SandboxError("the script is too long")
    if network and not s["allow_network"]:
        raise SandboxError("network for code runs is disabled in the config (sandbox.allow_network)")
    timeout = max(1.0, min(float(timeout or s["timeout_s"]), float(s["max_timeout_s"])))
    be = backend or detect(cfg)
    if be == "none" and not s["allow_unsandboxed"]:
        raise SandboxError("no sandbox available on this system (install bubblewrap, docker or podman); "
                           "running unsandboxed is off")
    run_id = uuid.uuid4().hex[:8]
    work = tempfile.mkdtemp(prefix="nimbus-sbx-")
    os.chmod(work, 0o700)
    t0 = time.time()
    job = None
    name = f"nimbus-sbx-{run_id}"
    try:
        spec = LANGS[lang]
        script = f"nimbus_run.{spec['ext']}"
        with open(os.path.join(work, script), "w", encoding="utf-8", newline="\n") as f:
            f.write(code)
        skip = {script} | set(_copy_inputs(files, work, s["max_in_mb"]))
        if be in ("bwrap", "none") or IS_WIN:
            inner = [(x.format(f=os.path.join("/tmp/work", script) if be == "bwrap" else os.path.join(work, script)))
                     for x in (spec["win"] if IS_WIN else spec["cmd"])]
        else:
            inner = [x.format(f=f"/work/{script}") for x in spec["cmd"]]
        popen = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=work)
        enforced = be in ("bwrap", "docker", "podman")
        if be == "bwrap":
            argv = bwrap_argv(work, inner, network)
            popen["preexec_fn"] = _limits_preexec(s["memory_mb"], s["file_mb"])
        elif be in ("docker", "podman"):
            argv = container_argv(be, work, inner, network, name, s["image"], s["memory_mb"])
            popen["start_new_session"] = True
        elif be == "jobobject":
            argv = inner
            popen["creationflags"] = 0x08000000  # CREATE_NO_WINDOW; assigned to the job right after start
            popen["env"] = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "PATHEXT", "COMSPEC")}
            popen["env"].update({"TEMP": work, "TMP": work, "USERPROFILE": work, "HOME": work})
            enforced = False  # Windows cannot cut the network for one process
        else:  # unsandboxed, explicitly allowed
            argv = inner
            popen["preexec_fn"] = None if IS_WIN else _limits_preexec(s["memory_mb"], s["file_mb"])
            enforced = False
        if popen.get("preexec_fn") is None:
            popen.pop("preexec_fn", None)
        try:
            p = subprocess.Popen(argv, **popen)
        except OSError as e:
            raise SandboxError(f"could not start {argv[0]}: {e}") from e
        if be == "jobobject":
            try:
                job = _job_for(p, s["memory_mb"])
            except SandboxError:
                _kill_tree(p)
                raise
        out, err, trunc = [], [], [False]
        cap = s["max_output_chars"] * 4
        th = [threading.Thread(target=_read_capped, args=(p.stdout, cap, out, trunc), daemon=True),
              threading.Thread(target=_read_capped, args=(p.stderr, cap, err, trunc), daemon=True)]
        for t in th:
            t.start()
        timed_out = False
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if be in ("docker", "podman"):
                subprocess.run([be, "kill", name], capture_output=True, timeout=15)
            _kill_tree(p)
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for t in th:
            t.join(timeout=3)
        dec = lambda parts: b"".join(parts).decode("utf-8", "replace")[: s["max_output_chars"]]
        so, se = dec(out), dec(err)
        if timed_out:
            se = (se + f"\n[nimbus] stopped after {timeout:.0f} s").strip()
        files_out = []
        out_dir = ""
        if out_root is not False:
            out_dir = os.path.join(out_root or os.path.join(tempfile.gettempdir(), "nimbus-sandbox-out"), run_id)
            files_out = _collect(work, skip, out_dir, s)
            if not files_out:
                out_dir = ""
        rc = p.returncode
        return Result(ok=(rc == 0 and not timed_out), rc=rc, stdout=so, stderr=se, timed_out=timed_out,
                      truncated=trunc[0], seconds=time.time() - t0, backend=be, network=network,
                      network_enforced=enforced,
                      files=files_out, out_dir=out_dir)
    finally:
        _close_job(job)
        shutil.rmtree(work, ignore_errors=True)


# ---- the guard card ------------------------------------------------------------------------------------------------

def risks(code: str) -> list[str]:
    return [why for rx, why in RISKY if rx.search(code)]


def guard_summary(code: str, lang: str, network: bool, cfg: dict | None = None, files: list | None = None,
                  timeout: float | None = None, backend: str | None = None) -> str:
    """Text for the confirm card: what will run, where, with what limits. The user sees this before anything runs."""
    s = settings(cfg)
    be = backend or detect(cfg)
    lines = [f"Run this {norm_lang(lang)} script?",
             f"Sandbox: {be if be != 'none' else 'NONE (runs unprotected)'}"
             f" · limit {int(min(float(timeout or s['timeout_s']), s['max_timeout_s']))} s, {s['memory_mb']} MB"]
    if network:
        lines.append("NETWORK: ON for this run; the script can reach the internet.")
    elif be == "jobobject":
        lines.append("Network: asked off, but Windows cannot block it here. Deny if the script talks to the internet.")
    else:
        lines.append("Network: off.")
    if files:
        lines.append("Gets copies of: " + ", ".join(os.path.basename(str(f)) for f in files[:6]))
    r = risks(code)
    if r:
        lines.append("Heads up: " + "; ".join(r) + ".")
    lines += ["", code.strip()[:3500] + ("\n…" if len(code.strip()) > 3500 else "")]
    return "\n".join(lines)


def card(res: Result, title: str = "Code result") -> dict:
    """An info card for the bar (same shape nimbusd already emits)."""
    text = (res.stdout.strip() or res.stderr.strip() or "(no output)")[:600]
    if res.files:
        text += "\n" + "\n".join(f"{f['name']} · {f['size']} B" for f in res.files[:5])
    return {"type": "info", "icon": "terminal", "title": title if res.ok else (
        "Timed out" if res.timed_out else f"Script failed (exit {res.rc})"), "text": text}
