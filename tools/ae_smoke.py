"""Nimbus After Effects smoke test: runs every real-app check against the LIVE After Effects and reports.

On the Windows laptop, from the Nimbus folder, with After Effects open (a project, saved or not) and the Nimbus panel loaded:

    python tools\\ae_smoke.py                       # everything except the aerender checks
    python tools\\ae_smoke.py --read-only           # no scratch comp, checks that edit are skipped
    python tools\\ae_smoke.py --only easing         # checks whose file or name contains "easing"
    python tools\\ae_smoke.py --render              # also the checks that need aerender (they render real frames)
    python tools\\ae_smoke.py --install             # install or refresh the panel first (then restart After Effects)
    python tools\\ae_smoke.py --list                # list the checks, touch nothing
    python tools\\ae_smoke.py --json out.json       # where the report goes (default ae-smoke-<date>.json)
    python tools\\ae_smoke.py --no-record           # do not write tests/fixtures/real/ae/*.json
    python tools\\ae_smoke.py --host H --port P     # a panel on another machine

What it does, in order: environment (platform, AfterFX.exe and aerender found, panel installed and current, PlayerDebugMode keys,
token present (its value is never printed), ffmpeg for the generated clip); connect + ping aftereffects.call; aeSetupProbe (version, the
"Allow Scripts to Write Files and Access Network" preference: when it is off the checks that need it are SKIPPED, not failed, and the
exact menu path is printed); load tools/smoke_checks/ae_*.py (a broken file is one FAIL row, never a crash); build the scratch
comp "Nimbus Smoke" (1920x1080, 30 fps, 10 s; two solids, a text layer, a shape layer, and a generated clip imported with its
own comp); run the checks; print name | PASS/FAIL/SKIP | ms | detail, a summary per feature and a latency table (p50/p95 of ping,
aeSnapshot light and full at 10, 100 and 300 layers, one batched 50-step aeBatch against 50 single calls); write one report file.

SAFETY
  * Checks that edit run ONLY while the scratch comp (or a comp named "Nimbus Smoke...") is the active comp: their call() asks
    After Effects for the active comp before every call that is not a read and REFUSES when it is anything else. Your own comps are
    never touched. Checks that only read run wherever you are.
  * The only delete this tool performs: at the end it removes the comps IT created (the scratch comp and the clip's comp, by id and
    only when the name starts with "Nimbus Smoke"). The generated clip file lives in ~/.nimbus/smoke and is kept (small, reused), so
    the footage item it imported stays in your project (folder "From Premiere"): delete it by hand if you mind. No media or project
    file is deleted. The project is never saved by this tool (a check may save a copy next to it when scripts may write files).

Every bridge call is timed and recorded as {fn, args, ms, ok, response|error} in tests/fixtures/real/ae/<check>.json with the user
name, user folders and your project's name scrubbed out. Send those files and ae-smoke-<date>.json back: they become CI contract
tests (tests/test_ae_contract_replay.py). See tests/fixtures/real/ae/README.md. Stdlib only.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHECKS_DIR = os.path.join(HERE, "smoke_checks")
FIXTURES_DIR = os.path.join(ROOT, "tests", "fixtures", "real")
MEDIA_DIR = os.path.join(os.path.expanduser("~"), ".nimbus", "smoke")
VERSION = 1

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
SCRATCH_NAME = "Nimbus Smoke"
LATENCY_FNS = ("ping", "aePing", "aeSnapshot", "aeBatch")
MAX_RECORDED_CALLS = 24          # per check; the rest are counted, not stored
MAX_RESPONSE_CHARS = 60000       # one response; longer ones are cut and marked
LAST_CHECK_FILES = ("ae_latency",)   # builds hundreds of layers: runs after everything else
PREF_PATH = ("Edit > Settings > Scripting & Expressions > Allow Scripts to Write Files and Access Network "
             "(older versions: Edit > Preferences > Scripting & Expressions; Mac: After Effects > Settings)")
DIALOG_HINT = ("a modal dialog may be open in After Effects: look for it (also behind other windows), close it, "
               "then run again")
CSXS_VERSIONS = range(9, 17)

# Calls that only read: never need the scratch guard (the same list aftereffects.call retries on).
READ_ONLY = re.compile(r"^(?:ae(?:Get|List|Read|Find|Snapshot|SetupProbe|Ping|Probe|Query|Describe|Info|Check|Which|Resolve|Peek)"
                       r"|aeBatchRead|ae\w*(?:Caps|Probe|Info|Read|List|Find)$)")
# Names the READ_ONLY prefixes match although they edit the active comp (a scratch solid, a probe layer, a selection change):
# these always go through the scratch guard.
NOT_READ = re.compile(r"Scratch|Select|^aeShapeProbe$")


def is_read_only(fn) -> bool:
    return bool(READ_ONLY.match(str(fn))) and not NOT_READ.search(str(fn))


PREF_TEXT = re.compile(r"(?i)may not write files|Allow Scripts to Write|write files and access network")
TIMEOUT_TEXT = re.compile(r"(?i)did not answer|timed out|timeout|dialog may be open|no confirmation")


# ================================================================ scrubbing and recording

def _user_names() -> set:
    names = set()
    for getter in (lambda: os.environ.get("USERNAME"), lambda: os.environ.get("USER"),
                   lambda: os.path.basename(os.path.expanduser("~")),
                   lambda: __import__("getpass").getuser()):
        try:
            n = getter()
        except Exception:  # noqa: BLE001
            n = None
        if n and len(n) >= 3 and n.lower() not in ("root", "user", "admin", "public", "default", "users"):
            names.add(n)
    return names


_PATH_RES = (re.compile(r"(?i)([A-Za-z]:[\\/]+Users[\\/]+)[^\\/\"'\s]+"), re.compile(r"(/home/|/Users/)[^/\"'\s]+"))
_HEX = re.compile(r"\b[0-9a-fA-F]{40,}\b")


def scrub_text(text: str, names=None) -> str:
    for rx in _PATH_RES:
        text = rx.sub(lambda m: m.group(1) + "USER", text)
    for n in (_user_names() if names is None else names):
        text = re.sub(re.escape(n), "USER", text, flags=re.I)
    return _HEX.sub("<hex>", text)


def _keep_name(value) -> bool:
    return isinstance(value, str) and value.startswith(SCRATCH_NAME)


def scrub(obj, names=None, key=""):
    """Recursive copy of a JSON-like value with the user name, user folders, token-looking strings and the user's own project and
    active-comp names removed (ours, "Nimbus Smoke...", stay)."""
    names = _user_names() if names is None else names
    if isinstance(obj, str):
        if key == "project" and obj:
            return "<project>"
        if key == "comp" and obj and not _keep_name(obj):
            return "<comp>"
        return scrub_text(obj, names)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            sk = scrub_text(str(k), names)
            if str(k).lower() in ("token", "secret", "password"):
                out[sk] = "<redacted>"
            elif str(k) == "comp" and isinstance(v, dict) and v.get("name") and not _keep_name(v.get("name")):
                out[sk] = dict(scrub(v, names, "x"), name="<comp>")
            elif str(k) == "project" and isinstance(v, dict):
                out[sk] = {pk: ("<project>" if pk == "name" and pv else "<path>" if pk == "path" and pv else scrub(pv, names, pk))
                           for pk, pv in v.items()}
            else:
                out[sk] = scrub(v, names, str(k))
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub(v, names, key) for v in obj]
    return obj


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "check"


def _clip_response(value):
    try:
        text = json.dumps(value, default=str)
    except (TypeError, ValueError):
        return {"_unserializable": repr(value)[:500]}
    if len(text) <= MAX_RESPONSE_CHARS:
        return json.loads(text)
    return {"_truncated": True, "bytes": len(text), "head": text[:2000]}


def percentile(values, q: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


class Recorder:
    """Every bridge call of the run: per-check lists for the fixtures, one flat list (with tags) for the latency table."""

    def __init__(self):
        self.current = None
        self.by_check: dict = {}
        self.all: list = []

    def start(self, key: str) -> None:
        self.current = key
        self.by_check.setdefault(key, {"calls": [], "total": 0})

    def add(self, row: dict) -> None:
        self.all.append(row)
        slot = self.by_check.setdefault(self.current or "_runner", {"calls": [], "total": 0})
        slot["total"] += 1
        if len(slot["calls"]) < MAX_RECORDED_CALLS:
            slot["calls"].append(row)


class GuardError(RuntimeError):
    """A mutating check tried to call while the scratch comp was not the active comp."""


class Caller:
    """The `call` handed to a check: call(fn, args=None, timeout=30) -> result. Times and records every call.
    call.last_ms = milliseconds of the newest bridge call itself (the guard's own question is not included).
    call.tag(label) groups the next calls for the latency table. call.scratch = what the runner built.
    While `mutating` is set, every call that is not a read first asks After Effects for the active comp and refuses
    unless it is the scratch comp (or another comp named "Nimbus Smoke...")."""

    def __init__(self, raw, recorder: Recorder):
        self.raw, self.rec = raw, recorder
        self.scratch: dict = {}
        self.mutating = False
        self.scratch_name = ""
        self.last_ms = 0.0
        self._tag = None

    def tag(self, label) -> None:
        self._tag = label

    def active_comp(self, timeout=10):
        info = self.raw("aePing", {}, timeout=timeout)
        return str(info.get("comp") or "") if isinstance(info, dict) else ""

    def _guard(self, fn: str) -> None:
        comp = self.active_comp()
        if not comp or not (comp == self.scratch_name or comp.startswith(SCRATCH_NAME)):
            raise GuardError(f"refused {fn}: the active comp is {scrub_text(comp) or '(none)'!r}, not the scratch comp "
                             f"{self.scratch_name!r}; nothing was sent")

    def __call__(self, fn, args=None, timeout=30):
        if self.mutating and not is_read_only(fn):
            self._guard(fn)
        started = time.perf_counter()
        row = {"fn": fn, "args": args or {}, "tag": self._tag}
        try:
            out = self.raw(fn, args or {}, timeout=timeout)
        except BaseException as e:  # noqa: BLE001  (recorded, then re-raised for the check to fail on)
            self.last_ms = (time.perf_counter() - started) * 1000
            row.update(ms=round(self.last_ms, 2), ok=False, error=f"{e.__class__.__name__}: {e}")
            self.rec.add(row)
            raise
        self.last_ms = (time.perf_counter() - started) * 1000
        row.update(ms=round(self.last_ms, 2), ok=True, response=_clip_response(out))
        self.rec.add(row)
        return out


# ================================================================ the scratch comp

def _id_of(value):
    if isinstance(value, dict):
        return value.get("id")
    return None


class Scratch:
    """Builds and removes the scratch comp with the host functions that exist (aeCompCreate, aeSolid, aeTextAdd, aeCompSafeZone,
    aeHandoffImport, aeCompRemove): no raw script can run through the bridge. `caller` is the recorded Caller (guard off)."""

    def __init__(self):
        self.name = ""
        self.comp_id = None
        self.created_ids: list = []
        self.notes: list = []
        self.info: dict = {}
        self.created = False

    def build(self, caller, media_path: str = "") -> dict:
        clip = {"imported": False}
        if media_path:
            manifest = {"version": 1, "id": f"smoke-{int(time.time())}", "created": datetime.datetime.now().isoformat(timespec="seconds"),
                        "premiereProject": "Nimbus Smoke",
                        "sequence": {"name": f"{SCRATCH_NAME} Clip", "fps": 30, "width": 640, "height": 360},
                        "clips": [{"name": f"{SCRATCH_NAME} clip", "mediaPath": media_path, "inPoint": 0, "outPoint": 2,
                                   "start": 0, "end": 2, "track": 1, "trackType": "video"}]}
            try:
                r = caller("aeHandoffImport", {"manifestJson": manifest}, timeout=120)
                comp = r.get("comp") if isinstance(r, dict) else None
                cid = _id_of(comp) if comp is not None else None
                if cid is not None:
                    self.created_ids.append(cid)
                clip = {"imported": bool(r.get("imported") or r.get("reused")) if isinstance(r, dict) else False,
                        "comp": comp.get("name") if isinstance(comp, dict) else comp, "missing": (r or {}).get("missing")}
                if not clip["imported"]:
                    self.notes.append(f"clip not imported: {(r or {}).get('missing') or (r or {}).get('skipped')}")
            except Exception as e:  # noqa: BLE001
                self.notes.append(f"clip not imported ({e.__class__.__name__}: {e})")
        info = caller("aeCompCreate", {"specJson": {"name": SCRATCH_NAME, "width": 1920, "height": 1080, "fps": 30,
                                                   "duration": 10, "open": True}}, timeout=60)
        if not isinstance(info, dict) or info.get("id") is None:
            raise RuntimeError(f"aeCompCreate returned {info!r}")
        self.name, self.comp_id = str(info.get("name") or SCRATCH_NAME), info.get("id")
        self.created_ids.append(self.comp_id)
        self.created = True
        if (info.get("width"), info.get("height")) != (1920, 1080) or abs(float(info.get("fps") or 0) - 30) > 0.01 \
                or abs(float(info.get("duration") or 0) - 10) > 0.05:
            self.notes.append(f"the scratch comp came back as {info.get('width')}x{info.get('height')} @ {info.get('fps')} fps, "
                              f"{info.get('duration')} s")
        steps = [
            {"fn": "aeSolid", "args": {"specJson": {"name": "Smoke solid A", "color": [0.8, 0.2, 0.2]}}},
            {"fn": "aeSolid", "args": {"specJson": {"name": "Smoke solid B", "color": [0.2, 0.3, 0.8]}}},
            {"fn": "aeTextAdd", "args": {"specJson": {"text": "Nimbus Smoke", "name": "Smoke text"}}},
            {"fn": "aeCompSafeZone", "args": {"specJson": {"show": True, "label": "Nimbus Smoke shape",
                                                           "safe": {"top": 0.1, "bottom": 0.1, "left": 0.1, "right": 0.1}}}},
        ]
        r = caller("aeBatch", {"steps": steps, "stopOnError": False, "groupLabel": "Nimbus smoke: scratch layers"}, timeout=120)
        for step, res in zip(steps, (r or {}).get("results") or []):
            if not res.get("ok"):
                self.notes.append(f"{step['fn']} failed: {res.get('error')}")
        final = caller("aeCompInfo", {"specJson": {"compId": self.comp_id}})
        layers = final.get("numLayers") if isinstance(final, dict) else None
        self.info = {"comp": self.name, "compId": self.comp_id, "layers": layers, "clip": clip, "notes": list(self.notes)}
        return self.info

    def cleanup(self, caller) -> dict:
        ids = [i for i in self.created_ids if i is not None]
        if not ids:
            return {}
        r = caller("aeCompRemove", {"specJson": {"ids": ids, "namePrefix": SCRATCH_NAME}}, timeout=60)
        return r if isinstance(r, dict) else {}


# ================================================================ environment

def _row(name, status, detail="", ms=0.0, feature="environment"):
    return {"feature": feature, "name": name, "status": status, "ms": round(ms, 1), "detail": str(detail)}


def read_player_debug(version: int, platform=None, run=subprocess.run):
    """PlayerDebugMode for CSXS.<version> as text, or None. Windows registry; a Mac through `defaults`."""
    plat = platform or sys.platform
    if plat.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Adobe\CSXS.{version}") as k:
                return str(winreg.QueryValueEx(k, "PlayerDebugMode")[0])
        except Exception:  # noqa: BLE001
            return None
    if plat == "darwin":
        try:
            r = run(["defaults", "read", f"com.adobe.CSXS.{version}", "PlayerDebugMode"], capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else None
        except Exception:  # noqa: BLE001
            return None
    return None


def env_rows(am, which=shutil.which, platform=None, debug_reader=None, want_render=False) -> list:
    """Environment checks; `am` is the aftereffects module (None when it cannot be imported)."""
    rows = []
    plat = platform or sys.platform
    supported = plat.startswith("win") or plat == "darwin"
    rows.append(_row("platform", PASS if supported else SKIP,
                     plat if supported else f"{plat}: After Effects runs on Windows or macOS"))
    if am is None:
        rows.append(_row("aftereffects module", FAIL, "cannot import aftereffects.py (run from the Nimbus folder)"))
        return rows
    try:
        remote = am.is_remote()
    except Exception:  # noqa: BLE001
        remote = False
    if remote:
        rows.append(_row("After Effects installed", SKIP, f"After Effects is on {am.HOST}, not on this machine"))
        rows.append(_row("aerender", SKIP, "remote After Effects"))
        rows.append(_row("panel installed and current", SKIP, "remote After Effects"))
        rows.append(_row("PlayerDebugMode", SKIP, "remote After Effects"))
    else:
        app = am.app_path()
        rows.append(_row("After Effects installed", PASS if app else FAIL,
                         app or "AfterFX.exe not found (Program Files\\Adobe\\Adobe After Effects *, or the App Paths registry key)"))
        ar = am.aerender_path() if app else ""
        rows.append(_row("aerender", PASS if ar else (FAIL if want_render else SKIP),
                         ar or "aerender not found beside AfterFX.exe (the --render checks need it)"))
        rows.append(_panel_row(am))
        rows.append(_debug_row(debug_reader or (lambda v: read_player_debug(v, plat)), supported))
    try:
        path = am.premiere.TOKEN_PATH
        with open(path, encoding="utf-8") as f:
            tok = f.read().strip()
        rows.append(_row("token present", PASS if len(tok) >= 32 else FAIL,
                         f"{len(tok)} characters (value not shown)" if len(tok) >= 32 else "token too short"))
    except (OSError, AttributeError):
        rows.append(_row("token present", FAIL, "no token file (start Nimbus once, or run with --install)"))
    p = which("ffmpeg")
    rows.append(_row("ffmpeg", PASS if p else SKIP, p or "ffmpeg not on PATH: the generated clip is skipped (the rest still runs)"))
    return rows


def _panel_row(am) -> dict:
    d = am.ext_dir()
    stamp = os.path.join(d, ".nimbus-stamp")
    if not os.path.isfile(stamp):
        return _row("panel installed and current", FAIL, f"panel not installed in {d} (run with --install, then restart After Effects)")
    try:
        with open(stamp, encoding="utf-8") as f:
            have = f.read().strip()
        want = am._panel_stamp(am.PANEL_SRC)
    except OSError as e:
        return _row("panel installed and current", FAIL, f"cannot read the panel files ({e.__class__.__name__})")
    if have != want:
        return _row("panel installed and current", FAIL, f"installed panel is out of date in {d} (run with --install, then restart After Effects)")
    return _row("panel installed and current", PASS, d)


def _debug_row(reader, supported) -> dict:
    if not supported:
        return _row("PlayerDebugMode", SKIP, "Windows and macOS only")
    on = [v for v in CSXS_VERSIONS if str(reader(v) or "").strip() == "1"]
    if not on:
        return _row("PlayerDebugMode", FAIL, "no CSXS.9..16 key has PlayerDebugMode=1: unsigned panels will not load (run with --install)")
    missing = [v for v in CSXS_VERSIONS if v not in on]
    return _row("PlayerDebugMode", PASS, f"on for CSXS {on[0]}..{on[-1]}" + (f" (not set: {missing})" if missing else ""))


# ================================================================ backend

class Backend:
    def __init__(self, call=None, ping=None, am=None, note=""):
        self.call, self.ping, self.am, self.note = call, ping, am, note


def default_backend(host=None, port=None) -> Backend:
    sys.path.insert(0, ROOT)
    try:
        import aftereffects  # type: ignore
    except Exception as e:  # noqa: BLE001
        return Backend(note=f"cannot import aftereffects.py ({e.__class__.__name__}: {e})")
    if host:
        aftereffects.HOST = host
    if port:
        aftereffects.PORT = int(port)
    return Backend(call=aftereffects.call, ping=getattr(aftereffects, "ping_ms", None), am=aftereffects)


# ================================================================ loading checks

def load_check_files(directory: str) -> tuple:
    """-> (files, rows): files = [{file, stem, feature, checks:[(name, fn, meta)]}] for tools/smoke_checks/ae_*.py whose APP is "ae";
    rows = FAIL rows for broken files. Loaded by path: no package file is needed."""
    files, rows = [], []
    paths = sorted(glob.glob(os.path.join(directory, "ae_*.py")),
                   key=lambda p: (os.path.splitext(os.path.basename(p))[0] in LAST_CHECK_FILES, os.path.basename(p)))
    for path in paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        feature = re.sub(r"^ae_", "", stem)
        try:
            spec = importlib.util.spec_from_file_location(f"nimbus_ae_smoke_check_{stem}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            app = getattr(mod, "APP", "ae")
            norm = []
            for entry in list(getattr(mod, "CHECKS")):
                name, fn = entry[0], entry[1]
                meta = dict(entry[2]) if len(entry) > 2 and entry[2] else {}
                if not callable(fn) or not isinstance(name, str):
                    raise TypeError(f"bad CHECKS entry {entry!r}")
                norm.append((name, fn, meta))
        except BaseException as e:  # noqa: BLE001  (SystemExit and friends too: a broken file is one row)
            if isinstance(e, KeyboardInterrupt):
                raise
            rows.append(_row(f"{stem}: load", FAIL, f"{e.__class__.__name__}: {e}", feature=feature))
            continue
        if app == "ae":
            files.append({"file": path, "stem": stem, "feature": feature, "checks": norm})
    return files, rows


# ================================================================ generated media

def make_media(folder: str, run=subprocess.run, which=shutil.which) -> str:
    """A 2 s 640x360 30 fps ffmpeg test clip with a sine tone, kept in `folder` and reused. -> path"""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "nimbus_smoke_30.mp4")
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    ff = which("ffmpeg") or "ffmpeg"
    cmd = [ff, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=640x360:rate=30",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-shortest", path]
    r = run(cmd, capture_output=True, text=True, timeout=120)
    if getattr(r, "returncode", 0) != 0 or not os.path.isfile(path):
        raise RuntimeError(f"ffmpeg failed: {(getattr(r, 'stderr', '') or '')[-200:]}")
    return path


# ================================================================ one check

def _classify(res) -> tuple:
    if isinstance(res, tuple) and len(res) == 2 and res[0] == "skip":
        return SKIP, str(res[1])
    return PASS, "" if res is None else str(res)


def _fail_detail(e: BaseException) -> str:
    text = f"assertion: {e}" if isinstance(e, AssertionError) else f"{e.__class__.__name__}: {e}"
    if isinstance(e, GuardError):
        return "guard " + str(e)
    if TIMEOUT_TEXT.search(str(e)) or isinstance(e, TimeoutError):
        text += f"  [{DIALOG_HINT}]"
    return text


def run_check(f, name, fn, meta, caller, ctx, clock=time.perf_counter) -> dict:
    """ctx: {connected, read_only, scratch_reason, probe, render}. Returns one row."""
    base = {"feature": f["feature"], "name": name}
    if caller is None or not ctx["connected"]:
        return dict(base, status=SKIP, ms=0.0, detail="not connected")
    needs = set(meta.get("needs") or [])
    mutates = bool(meta.get("mutates")) or "scratch" in needs
    probe = ctx.get("probe") or {}
    if (meta.get("render") or "render" in needs) and not ctx.get("render"):
        return dict(base, status=SKIP, ms=0.0, detail="needs aerender: run with --render")
    if "scripting_write" in needs and probe.get("scriptingFileNetworkKnown", True) and probe.get("scriptingFileNetwork") is False:
        return dict(base, status=SKIP, ms=0.0, detail="scripts may not write files: turn on " + PREF_PATH)
    if "saved_project" in needs and probe.get("projectOpen") is False:
        return dict(base, status=SKIP, ms=0.0, detail="save the project once first (File > Save As)")
    caller.mutating = False
    if mutates:
        if ctx["read_only"]:
            return dict(base, status=SKIP, ms=0.0, detail="--read-only: checks that edit are skipped")
        if ctx["scratch_reason"]:
            return dict(base, status=SKIP, ms=0.0, detail=f"edits only run on the scratch comp ({ctx['scratch_reason']})")
        try:
            comp = caller.active_comp()
        except Exception as e:  # noqa: BLE001
            return dict(base, status=SKIP, ms=0.0, detail=f"could not read the active comp ({e}); not editing")
        if not comp or not (comp == caller.scratch_name or comp.startswith(SCRATCH_NAME)):
            return dict(base, status=SKIP, ms=0.0,
                        detail=f"the scratch comp is not active (active: {scrub_text(comp) or 'none'!r}); open the comp "
                               f"'{caller.scratch_name}' in the viewer to run the editing checks; not editing")
        caller.mutating = True
    caller.tag(None)
    started = clock()
    try:
        status, detail = _classify(fn(caller))
        return dict(base, status=status, ms=(clock() - started) * 1000, detail=detail)
    except BaseException as e:  # noqa: BLE001  (a crashing check is one FAIL row, never a crash of the run)
        if isinstance(e, KeyboardInterrupt):
            raise
        ms = (clock() - started) * 1000
        if PREF_TEXT.search(str(e)) and probe.get("scriptingFileNetwork") is False:
            return dict(base, status=SKIP, ms=ms, detail="scripts may not write files: turn on " + PREF_PATH)
        return dict(base, status=FAIL, ms=ms, detail=_fail_detail(e))
    finally:
        caller.mutating = False
        caller.tag(None)


# ================================================================ output

def _fmt_ms(ms) -> str:
    return f"{ms:.0f}" if ms >= 10 else f"{ms:.1f}"


def _table(rows, out):
    out(f"{'name':<46} {'':<5} {'ms':>7}  detail")
    for r in rows:
        name = f"{r['feature']}: {r['name']}" if r["feature"] != "environment" else r["name"]
        out(f"{name[:46]:<46} {r['status']:<5} {_fmt_ms(r['ms']):>7}  {r['detail'][:140]}")


def summarize(rows) -> dict:
    feats: dict = {}
    for r in rows:
        f = feats.setdefault(r["feature"], {PASS: 0, FAIL: 0, SKIP: 0})
        f[r["status"]] += 1
    return feats


def latency_table(calls) -> list:
    """[{fn, tag, n, p50, p95, max}] for LATENCY_FNS grouped by tag (None = untagged); only successful calls."""
    groups: dict = {}
    for c in calls:
        if c["fn"] in LATENCY_FNS and c.get("ok"):
            groups.setdefault((c["fn"], c.get("tag")), []).append(c["ms"])
    out = []
    for (fn, tag), ms in sorted(groups.items(), key=lambda kv: (LATENCY_FNS.index(kv[0][0]), str(kv[0][1]))):
        out.append({"fn": fn, "tag": tag, "n": len(ms), "p50": round(percentile(ms, .5), 1), "p95": round(percentile(ms, .95), 1),
                    "max": round(max(ms), 1)})
    return out


def write_fixtures(rec: Recorder, fixtures_dir: str, host_info: dict) -> int:
    folder = os.path.join(fixtures_dir, "ae")
    os.makedirs(folder, exist_ok=True)
    names = _user_names()
    n = 0
    for key, slot in rec.by_check.items():
        if not slot["calls"]:
            continue
        doc = {"app": "ae", "check": key, "recorded": datetime.date.today().isoformat(), "runner": VERSION, "host": host_info,
               "callsTotal": slot["total"],
               "calls": [{k: v for k, v in c.items() if v is not None or k == "response"} for c in slot["calls"]]}
        with open(os.path.join(folder, slug(key) + ".json"), "w", encoding="utf-8") as f:
            json.dump(scrub(doc, names), f, indent=1, ensure_ascii=False)
            f.write("\n")
        n += 1
    return n


def _host_info(probe) -> dict:
    return {"version": probe.get("version"), "build": probe.get("build"), "os": probe.get("os")} if probe else {}


# ================================================================ the run

def main(argv=None, *, out=print, backend_factory=None, checks_dir=None, fixtures_dir=None, report_dir=None, which=shutil.which,
         run_cmd=subprocess.run, env_factory=env_rows, media_factory=None, media_dir=None, clock=time.perf_counter) -> int:
    ap = argparse.ArgumentParser(prog="ae_smoke", description="Nimbus After Effects smoke test against the live app")
    ap.add_argument("--only", default="", help="run only checks whose file or name contains this text")
    ap.add_argument("--read-only", action="store_true", help="no scratch comp; checks that edit are skipped")
    ap.add_argument("--render", action="store_true", help="also run the checks that need aerender (they render real frames)")
    ap.add_argument("--install", action="store_true", help="install or refresh the panel first")
    ap.add_argument("--list", action="store_true", help="list the checks and exit")
    ap.add_argument("--json", default="", help="report path (default ae-smoke-<date>.json)")
    ap.add_argument("--no-record", action="store_true", help="do not write fixtures")
    ap.add_argument("--host", default="")
    ap.add_argument("--port", default="")
    args = ap.parse_args(argv)
    if out is print:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")   # a cp1252 console must not crash on a layer name
            except Exception:  # noqa: BLE001
                pass
    checks_dir = checks_dir or CHECKS_DIR
    fixtures_dir = fixtures_dir or FIXTURES_DIR
    files, load_rows = load_check_files(checks_dir)
    needle = args.only.lower()

    def wanted(f, name):
        return not needle or needle in f["stem"].lower() or needle in name.lower() or needle in f["feature"].lower()

    if args.list:
        for f in files:
            for name, _fn, meta in f["checks"]:
                if wanted(f, name):
                    flags = ("mutates " if meta.get("mutates") else "") + ("render " if meta.get("render") else "") \
                        + ("needs " + ",".join(meta["needs"]) if meta.get("needs") else "")
                    out(f"{f['feature']:<14} {name}  {flags.strip()}")
        for r in load_rows:
            out(f"{r['feature']:<14} {r['name']}  BROKEN: {r['detail']}")
        return 0

    started_at = time.time()
    out(f"Nimbus After Effects smoke test (runner {VERSION}), {datetime.datetime.now():%Y-%m-%d %H:%M}")
    backend = (backend_factory or default_backend)(args.host, args.port)
    am = backend.am
    rows: list = list(load_rows)
    if args.install and am is not None:
        try:
            out("install: " + str(am.install(force=False)))
        except Exception as e:  # noqa: BLE001
            rows.append(_row("panel install", FAIL, f"{e.__class__.__name__}: {e}"))
    rows += env_factory(am, which=which, want_render=args.render)

    rec = Recorder()
    caller = Caller(backend.call, rec) if backend.call else None
    scratch = Scratch()
    connected, probe = False, {}
    if backend.call is None:
        rows.append(_row("connect", SKIP, backend.note or "no bridge"))
    else:
        rec.start("_runner")
        try:
            caller.tag("idle")
            pings = []
            for _ in range(20):
                if backend.ping:
                    ms = backend.ping()
                    rec.all.append({"fn": "ping", "tag": "idle", "ms": round(ms, 2), "ok": True})
                else:
                    t = time.perf_counter()
                    caller("aePing", {}, timeout=10)
                    ms = (time.perf_counter() - t) * 1000
                pings.append(ms)
            caller.tag(None)
            connected = True
            r = caller("aePing", {}, timeout=10)
            rows.append(_row("connect + ping", PASS, f"p50 {percentile(pings, .5):.1f} ms over {len(pings)} pings; After Effects "
                             f"{(r or {}).get('version', '?')}", ms=percentile(pings, .5)))
        except Exception as e:  # noqa: BLE001
            caller.tag(None)
            rows.append(_row("connect + ping", FAIL, _fail_detail(e) + ("" if TIMEOUT_TEXT.search(str(e)) else
                            "  [is After Effects open with the Nimbus panel loaded? Window > Extensions > Nimbus for After Effects]")))
    if connected:
        t = time.perf_counter()
        try:
            probe = caller("aeSetupProbe", {}, timeout=90) or {}
            known = probe.get("scriptingFileNetworkKnown", True)
            if known and probe.get("scriptingFileNetwork") is False:
                rows.append(_row("scripting write preference", SKIP,
                                 "OFF: checks that save or write files are skipped. Turn on " + PREF_PATH,
                                 ms=(time.perf_counter() - t) * 1000))
            else:
                rows.append(_row("aeSetupProbe", PASS, f"v{probe.get('version')} {str(probe.get('build') or '').strip()}; scripting write "
                                 f"{'unknown (VERIFY ON LAPTOP)' if not known else 'on'}", ms=(time.perf_counter() - t) * 1000))
        except Exception as e:  # noqa: BLE001
            rows.append(_row("aeSetupProbe", FAIL, _fail_detail(e), ms=(time.perf_counter() - t) * 1000))

    app_files = files
    mutating_possible = any((m.get("mutates") or "scratch" in (m.get("needs") or [])) for f in app_files
                            for (n, _fn, m) in f["checks"] if wanted(f, n))
    scratch_reason = ""
    if not connected:
        scratch_reason = "not connected"
    elif args.read_only:
        scratch_reason = "--read-only"
    elif not mutating_possible:
        scratch_reason = "no editing checks selected"
    else:
        rec.start("_runner")
        t = time.perf_counter()
        media = ""
        try:
            media = (media_factory or (lambda d: make_media(d, run=run_cmd, which=which)))(media_dir or MEDIA_DIR)
        except Exception as e:  # noqa: BLE001
            rows.append(_row("scratch clip", SKIP, f"{e}; the scratch comp is built without it"))
        try:
            info = scratch.build(caller, media)
            caller.scratch, caller.scratch_name = info, scratch.name
            clip = info["clip"]
            rows.append(_row("scratch comp", PASS if not scratch.notes else SKIP,
                             f"'{scratch.name}' 1920x1080 @ 30, 10 s, {info['layers']} layers"
                             + ("; clip " + ("imported" if clip.get("imported") else "NOT imported"))
                             + ("; " + " | ".join(scratch.notes) if scratch.notes else ""), ms=(time.perf_counter() - t) * 1000))
        except Exception as e:  # noqa: BLE001
            rows.append(_row("scratch comp", FAIL, _fail_detail(e), ms=(time.perf_counter() - t) * 1000))
            scratch_reason = "the scratch comp could not be built"
            if scratch.created_ids:   # half built (also just the clip's comp): remove what we made
                try:
                    scratch.cleanup(caller)
                except Exception:  # noqa: BLE001
                    pass
                scratch.created = False

    ctx = {"connected": connected, "read_only": args.read_only, "scratch_reason": scratch_reason, "probe": probe, "render": args.render}
    for f in app_files:
        for name, fn, meta in f["checks"]:
            if not wanted(f, name):
                continue
            rec.start(f"{f['feature']}-{name}")
            rows.append(run_check(f, name, fn, meta, caller if connected else None, ctx, clock))
    if not app_files:
        rows.append(_row("ae checks", SKIP, "no tools/smoke_checks/ae_*.py files found"))

    if connected and scratch.created:
        rec.start("_runner")
        caller.mutating = False
        try:
            r = scratch.cleanup(caller)
            rows.append(_row("scratch cleanup", PASS, f"removed comps {r.get('removed') or []}; skipped {r.get('skipped') or []}; the "
                             "imported clip's footage item stays in the project (folder 'From Premiere')"))
        except Exception as e:  # noqa: BLE001
            rows.append(_row("scratch cleanup", FAIL, f"{_fail_detail(e)} (delete the 'Nimbus Smoke*' comps by hand)"))

    recorded = 0
    if not args.no_record and connected:
        try:
            recorded = write_fixtures(rec, fixtures_dir, _host_info(probe))
        except OSError as e:
            rows.append(_row("fixtures", FAIL, f"cannot write {fixtures_dir}: {e}"))

    out("")
    _table(rows, out)
    feats = summarize(rows)
    out("")
    out("per feature:")
    for feat, c in sorted(feats.items()):
        out(f"  {feat:<16} {c[PASS]} pass  {c[FAIL]} fail  {c[SKIP]} skip")
    latency = latency_table(rec.all)
    if latency:
        out("")
        out("latency (ms):  call | tag | n | p50 | p95 | max")
        for r in latency:
            out(f"  {r['fn']:<12} {str(r['tag'] or '-'):<18} n={r['n']:<4} p50 {r['p50']:<8} p95 {r['p95']:<8} max {r['max']}")
    failed = sum(r["status"] == FAIL for r in rows)
    out("")
    out("RESULT: " + ("all good" if not failed else f"{failed} check(s) failed")
        + f"  ({sum(r['status'] == PASS for r in rows)} pass, {sum(r['status'] == SKIP for r in rows)} skip)")
    report = {"runner": VERSION, "date": datetime.datetime.now().isoformat(timespec="seconds"), "platform": sys.platform,
              "python": sys.version.split()[0], "args": vars(args), "seconds": round(time.time() - started_at, 1), "host": _host_info(probe),
              "rows": rows, "features": feats, "latency": latency, "recorded": recorded, "failed": failed}
    path = args.json or os.path.join(report_dir or os.getcwd(), f"ae-smoke-{datetime.date.today().isoformat()}.json")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(scrub(report), fh, indent=1, ensure_ascii=False)
        out(f"report: {path}  (send it back with tests/fixtures/real/ae/*.json)")
    except OSError as e:
        out(f"could not write the report {path}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
