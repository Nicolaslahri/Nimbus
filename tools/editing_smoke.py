"""Nimbus editing smoke test: runs every real-app check against the LIVE Premiere Pro (or After Effects) and reports.

On the Windows laptop, from the Nimbus folder, with Premiere open and a project loaded:

    python tools\\editing_smoke.py                      # everything, Premiere
    python tools\\editing_smoke.py --read-only          # no scratch sequence, mutating checks are skipped
    python tools\\editing_smoke.py --only razor         # checks whose file or name contains "razor"
    python tools\\editing_smoke.py --install            # install or refresh the panel first
    python tools\\editing_smoke.py --list               # list the checks, touch nothing
    python tools\\editing_smoke.py --app ae|all         # After Effects (needs the aftereffects module) or both
    python tools\\editing_smoke.py --json out.json      # where the report goes (default editing-smoke-<date>.json)
    python tools\\editing_smoke.py --no-record          # do not write tests/fixtures/real/<app>/*.json
    python tools\\editing_smoke.py --host H --port P    # a panel on another machine

What it does, in order: environment checks (platform, Premiere found, panel installed and current, token present (its value
is never printed), ffmpeg/ffprobe, Media Encoder); connect + ping; load tools/smoke_checks/*.py (a broken file is one FAIL
row, never a crash); build the scratch sequence "Nimbus Smoke" (a bin "Nimbus Smoke" with generated ffmpeg clips at 23.976,
25 and 29.97 fps); run the checks; print name | PASS/FAIL/SKIP | ms | detail, a per-feature summary and a latency table
(p50/p95 of ping, nimbusTimeline and a marker add at 10, 100 and 500 clips); write the one-file report; exit 1 on any FAIL.

SAFETY: checks that edit run ONLY on the scratch sequence (the runner makes it active first and skips the check when it
cannot); your own sequences are never touched. The single delete this tool performs: at the end it removes the scratch
sequences ("Nimbus Smoke*" that did not exist before the run) and the scratch bin it created, from the PROJECT. No media file
on disk is deleted (only its own temp folder of generated clips). Nothing is saved unless a check saves the project.

Every bridge call is timed and recorded as {fn, args, ms, ok, response|error} in tests/fixtures/real/<app>/<check>.json with
the user name scrubbed out of paths and names; send those files and the report back, they become CI contract tests
(tests/test_editing_contract_replay.py). Stdlib only.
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
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHECKS_DIR = os.path.join(HERE, "smoke_checks")
FIXTURES_DIR = os.path.join(ROOT, "tests", "fixtures", "real")
VERSION = 1

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
SCRATCH_NAME = "Nimbus Smoke"
LATENCY_FNS = ("ping", "nimbusTimeline", "addSequenceMarker")
MAX_RECORDED_CALLS = 24          # per check; the rest are counted, not stored
MAX_RESPONSE_CHARS = 60000       # one response, longer ones are cut and marked
RATES = (("23976", "24000/1001", 23.976), ("25", "25/1", 25.0), ("2997", "30000/1001", 29.97))
CLIP_SECONDS = 2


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


def scrub(obj, names=None):
    """Recursive copy of a JSON-like value with the user name, user folders and token-looking strings removed."""
    names = _user_names() if names is None else names
    if isinstance(obj, str):
        return scrub_text(obj, names)
    if isinstance(obj, dict):
        return {scrub_text(str(k), names): ("<redacted>" if str(k).lower() in ("token", "secret", "password") else scrub(v, names))
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub(v, names) for v in obj]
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


class Caller:
    """The `call` handed to a check: times and records every call; see tools/smoke_checks/__init__.py."""

    def __init__(self, raw, recorder: Recorder, scratch=None):
        self.raw, self.rec, self._scratch, self.scratch_info = raw, recorder, scratch, {}
        self._tag = None

    def __call__(self, fn, args=None, timeout=30):
        started = time.perf_counter()
        row = {"fn": fn, "args": args or {}, "tag": self._tag}
        try:
            out = self.raw(fn, args or {}, timeout=timeout)
        except BaseException as e:  # noqa: BLE001  (recorded, then re-raised for the check to fail on)
            row.update(ms=round((time.perf_counter() - started) * 1000, 2), ok=False, error=f"{e.__class__.__name__}: {e}")
            self.rec.add(row)
            raise
        row.update(ms=round((time.perf_counter() - started) * 1000, 2), ok=True, response=_clip_response(out))
        self.rec.add(row)
        return out

    @property
    def scratch(self) -> dict:
        return self.scratch_info

    def tag(self, label) -> None:
        self._tag = label

    def script(self, op: str, **payload):
        if self._scratch is None:
            raise RuntimeError("no helper script on this backend")
        return self._scratch.script(self, op, **payload)


# ================================================================ the helper script that runs inside Premiere

# Runs through the existing host function executeScriptWithArgs (eval of a file; args in $.global._scriptArgs). ES3 only.
# UNVERIFIED until the first laptop run (each is listed by op "probe" and the "scratch API probe" check in pr_core.py):
# createBin returning the bin, importFiles(paths, true, bin, false), createNewSequenceFromClips(name, items, bin),
# openSequence(id) making it active, deleteSequence(seq), ProjectItem.deleteBin() (what ingest.jsx uses; Project.deleteAsset is the
# fallback), Time().seconds assignment, track.overwriteClip(item, Time) (the form the host already uses).
SCRATCH_JSX = r"""
(function () {
    var a = $.global._scriptArgs || {};
    function fail(m) { return { ok: false, error: String(m) }; }
    function typeName(v) { try { return typeof v; } catch (e) { return "error"; } }
    try {
        if (!app.project) return fail("no project is open");
        var P = app.project, R = P.rootItem, i, k;
        function seqMap() { var o = {}; for (i = 0; i < P.sequences.numSequences; i++) o[String(P.sequences[i].sequenceID)] = String(P.sequences[i].name); return o; }
        function seqById(id) { for (var j = 0; j < P.sequences.numSequences; j++) if (String(P.sequences[j].sequenceID) === String(id)) return P.sequences[j]; return null; }
        function binByNode(id) { for (var j = 0; j < R.children.numItems; j++) if (String(R.children[j].nodeId) === String(id)) return R.children[j]; return null; }
        function binByName(n) { for (var j = 0; j < R.children.numItems; j++) if (R.children[j].type === ProjectItemType.BIN && String(R.children[j].name) === n) return R.children[j]; return null; }
        function active() { var s = P.activeSequence; return s ? { name: String(s.name), id: String(s.sequenceID) } : null; }
        function secs(s) { var t = new Time(); t.seconds = s; return t; }
        function base(p) { var q = String(p).toLowerCase().replace(/\\/g, "/"); return q.substring(q.lastIndexOf("/") + 1); }
        function footage(bin, file) {
            // full path first; Premiere may hand back the long form of an 8.3 temp path, so fall back to the file name
            var names = file ? String(file).toLowerCase().replace(/\\/g, "/") : "", nb = file ? base(file) : "", byName = null;
            for (var j = 0; j < bin.children.numItems; j++) {
                var c = bin.children[j], mp = "";
                try { mp = String(c.getMediaPath()).toLowerCase().replace(/\\/g, "/"); } catch (e) {}
                if (!mp) continue;
                if (!names || mp === names) return c;
                if (!byName && base(mp) === nb) byName = c;
            }
            return byName;
        }
        var op = a.op;
        if (op === "state") {
            var ids = seqMap(), list = [];
            for (k in ids) if (ids.hasOwnProperty(k)) list.push({ id: k, name: ids[k] });
            return { ok: true, project: String(P.name), active: active(), sequences: list };
        }
        if (op === "probe") {
            var seq = P.activeSequence, has = {};
            has.createNewSequenceFromClips = typeName(P.createNewSequenceFromClips);
            has.importFiles = typeName(P.importFiles);
            has.openSequence = typeName(P.openSequence);
            has.deleteSequence = typeName(P.deleteSequence);
            has.deleteBin = typeName(R.deleteBin);
            has.deleteAsset = typeName(P.deleteAsset);
            has.createBin = typeName(R.createBin);
            has.enableQE = typeName(app.enableQE);
            has.overwriteClip = seq ? typeName(seq.videoTracks[0].overwriteClip) : "no active sequence";
            has.markers = seq ? typeName(seq.markers) : "no active sequence";
            has.createMarker = seq && seq.markers ? typeName(seq.markers.createMarker) : "no active sequence";
            has.getSelection = seq ? typeName(seq.getSelection) : "no active sequence";
            has.Time = typeName(Time);
            return { ok: true, version: String(app.version), build: String(app.build), has: has };
        }
        if (op === "qe") {
            var r = String(app.enableQE());
            return { ok: true, result: r, qe: typeName(qe), project: typeName(qe.project) };
        }
        if (op === "build") {
            var before = seqMap();
            var bin = R.createBin(a.bin);
            if (!bin || !bin.nodeId) bin = binByName(a.bin);
            if (!bin) return fail("could not create the bin " + a.bin);
            var prev = active();
            var imp = P.importFiles(a.files, true, bin, false);
            var items = [], tries;
            // importFiles can return before the items show up in the bin: poll up to 10 s
            for (tries = 0; tries < 40; tries++) {
                items = [];
                for (i = 0; i < a.files.length; i++) { var it = footage(bin, a.files[i]); if (it) items.push(it); }
                if (items.length === a.files.length) break;
                $.sleep(250);
            }
            if (!items.length) return fail("importFiles returned " + imp + " and the bin has no footage");
            P.createNewSequenceFromClips(a.seq, items, bin);
            var made = null, after = seqMap();
            for (k in after) if (after.hasOwnProperty(k) && !before.hasOwnProperty(k) && after[k] === a.seq) made = k;
            if (!made) for (k in after) if (after.hasOwnProperty(k) && !before.hasOwnProperty(k)) made = k;
            if (!made) return fail("createNewSequenceFromClips made no new sequence");
            P.openSequence(made);
            var act = active();
            return { ok: true, bin: { name: String(bin.name), nodeId: String(bin.nodeId) }, sequence: { name: after[made], id: made },
                     imported: items.length, active: act, before: before, prevActive: prev };
        }
        if (op === "activate") {
            var s2 = a.id ? seqById(a.id) : null;
            if (!s2) return fail("scratch sequence not found");
            P.openSequence(String(s2.sequenceID));
            return { ok: true, active: active() };
        }
        if (op === "fill") {
            var bin2 = binByNode(a.binNodeId);
            if (!bin2) return fail("scratch bin not found");
            var item = footage(bin2, a.file);
            if (!item) return fail("scratch footage not found");
            var old = seqMap(), name = a.name || "Nimbus Smoke Lat";
            for (k in old) if (old.hasOwnProperty(k) && old[k] === name) P.deleteSequence(seqById(k));
            var b4 = seqMap();
            P.createNewSequenceFromClips(name, [item], bin2);
            var id2 = null, af2 = seqMap();
            for (k in af2) if (af2.hasOwnProperty(k) && !b4.hasOwnProperty(k)) id2 = k;
            if (!id2) return fail("could not create the latency sequence");
            P.openSequence(id2);
            var ls = seqById(id2), v1 = ls.videoTracks[0], t0 = new Date().getTime();
            for (i = 1; i < Number(a.n); i++) v1.overwriteClip(item, secs(i * Number(a.dur)));
            return { ok: true, id: id2, name: name, clips: v1.clips.numItems, ms: new Date().getTime() - t0, active: active() };
        }
        if (op === "cleanup") {
            var keep = a.keepIds || {}, removed = [], now = seqMap();
            for (k in now) if (now.hasOwnProperty(k) && !keep.hasOwnProperty(k) && now[k].indexOf("Nimbus Smoke") === 0) {
                try { P.deleteSequence(seqById(k)); removed.push(now[k]); } catch (e1) {}
            }
            var gone = false, b3 = a.binNodeId ? binByNode(a.binNodeId) : null;
            if (b3) {
                try { b3.deleteBin(); gone = true; } catch (e2) {}
                if (!gone) { try { P.deleteAsset(b3); gone = true; } catch (e3) {} }
                if (gone && binByNode(a.binNodeId)) gone = false;
            }
            // put the user's own sequence back in the timeline
            var restored = false;
            if (a.prevId && seqById(a.prevId)) { try { P.openSequence(String(a.prevId)); restored = true; } catch (e4) {} }
            return { ok: true, removedSequences: removed, binRemoved: gone, restored: restored };
        }
        return fail("unknown op " + op);
    } catch (e) { return fail(e.message || e); }
})();
"""


class Scratch:
    """Builds, activates and removes the scratch sequence through the helper script. `raw` is the recorded Caller."""

    def __init__(self, tmp: str):
        self.tmp = tmp
        self.path = None
        self.info: dict = {}
        self.created = False

    def script(self, caller, op: str, **payload):
        if self.path is None:
            self.path = os.path.join(self.tmp, "nimbus_smoke_host.jsx")
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(SCRATCH_JSX)
        # ExtendScript File() takes forward slashes on Windows without escaping trouble
        script_path = self.path.replace("\\", "/")
        data = caller("executeScriptWithArgs", {"scriptPath": script_path, "argsJson": json.dumps(dict(payload, op=op))}, timeout=300 if op == "fill" else 60)
        res = data.get("result") if isinstance(data, dict) else data
        if isinstance(res, str):
            try:
                res = json.loads(res)
            except ValueError:
                raise RuntimeError(f"helper script returned text: {res[:120]}") from None
        if res is None:
            raise RuntimeError("helper script returned nothing (eval gave undefined: did the file run?)")
        if not isinstance(res, dict):
            raise RuntimeError(f"helper script returned {type(res).__name__}")
        if not res.get("ok"):
            raise RuntimeError(res.get("error") or "helper script failed")
        return res

    def build(self, caller, files: list):
        state = self.script(caller, "state")
        names = {s["name"] for s in state.get("sequences", [])}
        seq = SCRATCH_NAME if SCRATCH_NAME not in names else f"{SCRATCH_NAME} {time.strftime('%H%M%S')}"
        bin_name = seq
        r = self.script(caller, "build", bin=bin_name, seq=seq, files=[f["path"] for f in files])
        self.created = True
        self.info = {"sequence": r["sequence"]["name"], "sequenceId": r["sequence"]["id"], "bin": r["bin"]["name"],
                     "binNodeId": r["bin"]["nodeId"], "keepIds": r.get("before", {}), "prevId": (r.get("prevActive") or {}).get("id", ""),
                     "files": [f["path"] for f in files], "fps": {f["label"]: f["fps"] for f in files}, "clipSeconds": CLIP_SECONDS}
        return self.info

    def activate(self, caller) -> str:
        r = self.script(caller, "activate", id=self.info["sequenceId"])
        act = (r.get("active") or {})
        if act.get("id") != self.info["sequenceId"]:
            raise RuntimeError(f"scratch sequence is not active (active: {act.get('name')!r})")
        return act.get("name")

    def cleanup(self, caller) -> dict:
        if not self.created:
            return {}
        return self.script(caller, "cleanup", keepIds=self.info.get("keepIds", {}), binNodeId=self.info.get("binNodeId", ""),
                           prevId=self.info.get("prevId", ""))


# ================================================================ environment

def _row(name, status, detail="", ms=0.0, feature="environment"):
    return {"feature": feature, "name": name, "status": status, "ms": round(ms, 1), "detail": str(detail)}


def env_rows(premiere_mod, which=shutil.which, platform=None, glob_=glob.glob) -> list:
    """Environment checks; premiere_mod may be None (import failed)."""
    rows = []
    plat = platform or sys.platform
    rows.append(_row("platform", PASS if plat.startswith("win") or plat == "darwin" else SKIP,
                     plat if plat.startswith("win") or plat == "darwin" else f"{plat}: Premiere runs on Windows or macOS"))
    if premiere_mod is None:
        rows.append(_row("premiere module", FAIL, "cannot import premiere.py (run from the Nimbus folder)"))
        return rows
    pm = premiere_mod
    try:
        remote = pm.is_remote()
    except Exception:  # noqa: BLE001
        remote = False
    if remote:
        rows.append(_row("Premiere installed", SKIP, f"Premiere is on {pm.HOST}, not on this machine"))
        rows.append(_row("panel installed and current", SKIP, "remote Premiere"))
    else:
        app = pm.app_path()
        rows.append(_row("Premiere installed", PASS if app else FAIL, app or "Premiere Pro not found (Program Files or the App Paths registry key)"))
        rows.append(_panel_row(pm))
    try:
        with open(pm.TOKEN_PATH, encoding="utf-8") as f:
            tok = f.read().strip()
        rows.append(_row("token present", PASS if len(tok) >= 32 else FAIL, f"{len(tok)} characters (value not shown)" if len(tok) >= 32 else "token too short"))
    except OSError:
        rows.append(_row("token present", FAIL, "no token file (start Nimbus once, or run with --install)"))
    for tool in ("ffmpeg", "ffprobe"):
        p = which(tool)
        rows.append(_row(tool, PASS if p else FAIL, p or f"{tool} not on PATH (needed to generate the scratch clips)"))
    enc = []
    if plat.startswith("win"):
        for root in {os.environ.get("ProgramFiles", ""), os.environ.get("ProgramW6432", ""), r"C:\Program Files"}:
            if root:
                enc += glob_(os.path.join(root, "Adobe", "Adobe Media Encoder*", "Adobe Media Encoder.exe"))
    elif plat == "darwin":
        enc += glob_("/Applications/Adobe Media Encoder*/Adobe Media Encoder*.app")
    rows.append(_row("Media Encoder", PASS if enc else (SKIP if not plat.startswith(("win", "darwin")) else FAIL),
                     sorted(enc)[-1] if enc else "Adobe Media Encoder not found (export checks will skip)"))
    return rows


def _panel_row(pm) -> dict:
    d = pm.ext_dir()
    stamp = os.path.join(d, ".nimbus-stamp")
    if not os.path.isfile(stamp):
        return _row("panel installed and current", FAIL, f"panel not installed in {d} (run with --install)")
    try:
        with open(stamp, encoding="utf-8") as f:
            have = f.read().strip()
        want = pm._panel_stamp(pm.PANEL_SRC)
    except OSError as e:
        return _row("panel installed and current", FAIL, f"cannot read the panel files ({e.__class__.__name__})")
    if have != want:
        return _row("panel installed and current", FAIL, f"installed panel is out of date in {d} (run with --install, then restart Premiere)")
    return _row("panel installed and current", PASS, d)


# ================================================================ backends

class Backend:
    def __init__(self, app, call=None, ping=None, note="", scratch=True):
        self.app, self.call, self.ping, self.note, self.scratch = app, call, ping, note, scratch


def default_backend(app: str, host=None, port=None):
    """(Backend, premiere module or None). For ae: aftereffects.call when importable, else a Backend without a call."""
    sys.path.insert(0, ROOT)
    if app == "ae":
        try:
            import aftereffects  # type: ignore
        except ImportError:
            return Backend("ae", note="the aftereffects module is not importable here"), None
        ping = getattr(aftereffects, "ping_ms", None)
        return Backend("ae", call=aftereffects.call, ping=ping, scratch=False), None
    try:
        import premiere
    except Exception:  # noqa: BLE001
        return Backend("premiere", note="cannot import premiere.py"), None
    if host:
        premiere.HOST = host
    if port:
        premiere.PORT = int(port)
    return Backend("premiere", call=premiere.call, ping=premiere.ping_ms), premiere


# ================================================================ loading checks

def load_check_files(directory: str, apps) -> tuple:
    """-> (files, rows): files = [{file, stem, app, checks:[(name, fn, meta)]}]; rows = FAIL rows for broken files."""
    files, rows = [], []
    for path in sorted(glob.glob(os.path.join(directory, "*.py"))):
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem.startswith("_"):
            continue
        feature = re.sub(r"^(pr|ae)_", "", stem)
        try:
            spec = importlib.util.spec_from_file_location(f"nimbus_smoke_check_{stem}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            app = getattr(mod, "APP", "premiere")
            checks = list(getattr(mod, "CHECKS"))
            norm = []
            for entry in checks:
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
        if app in apps:
            files.append({"file": path, "stem": stem, "feature": feature, "app": app, "checks": norm})
    return files, rows


# ================================================================ generated media

def make_media(tmp: str, run=subprocess.run, which=shutil.which) -> list:
    """ffmpeg testsrc + sine clips at 23.976, 25 and 29.97 fps, 2 s each. -> [{path, label, fps}]"""
    ff = which("ffmpeg") or "ffmpeg"
    out = []
    for label, rate, fps in RATES:
        path = os.path.join(tmp, f"nimbus_smoke_{label}.mp4")
        cmd = [ff, "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=duration={CLIP_SECONDS}:size=640x360:rate={rate}",
               "-f", "lavfi", "-i", f"sine=frequency=440:duration={CLIP_SECONDS}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-shortest", path]
        r = run(cmd, capture_output=True, text=True, timeout=120)
        if getattr(r, "returncode", 0) != 0 or not os.path.isfile(path):
            raise RuntimeError(f"ffmpeg failed for {label}: {(getattr(r, 'stderr', '') or '')[-200:]}")
        out.append({"path": path, "label": label, "fps": fps})
    return out


# ================================================================ the run

def _fmt_ms(ms) -> str:
    return f"{ms:.0f}" if ms >= 10 else f"{ms:.1f}"


def _table(rows, out):
    out(f"{'name':<46} {'':<5} {'ms':>7}  detail")
    for r in rows:
        name = f"{r['feature']}: {r['name']}" if r["feature"] != "environment" else r["name"]
        out(f"{name[:46]:<46} {r['status']:<5} {_fmt_ms(r['ms']):>7}  {r['detail'][:110]}")


def summarize(rows) -> dict:
    feats: dict = {}
    for r in rows:
        f = feats.setdefault(r["feature"], {PASS: 0, FAIL: 0, SKIP: 0})
        f[r["status"]] += 1
    return feats


def latency_table(calls) -> list:
    """[{fn, tag, n, p50, p95, max}] for LATENCY_FNS, grouped by tag (None = untagged)."""
    groups: dict = {}
    for c in calls:
        if c["fn"] in LATENCY_FNS and c.get("ok"):
            groups.setdefault((c["fn"], c.get("tag")), []).append(c["ms"])
    out = []
    for (fn, tag), ms in sorted(groups.items(), key=lambda kv: (LATENCY_FNS.index(kv[0][0]), str(kv[0][1]))):
        out.append({"fn": fn, "tag": tag, "n": len(ms), "p50": round(percentile(ms, .5), 1), "p95": round(percentile(ms, .95), 1),
                    "max": round(max(ms), 1)})
    return out


def _write_fixtures(rec: Recorder, fixtures_dir: str, app: str, results: list, premiere_info: dict) -> int:
    folder = os.path.join(fixtures_dir, app)
    os.makedirs(folder, exist_ok=True)
    names = _user_names()
    n = 0
    for key, slot in rec.by_check.items():
        if not slot["calls"]:
            continue
        doc = {"app": app, "check": key, "recorded": datetime.datetime.now().strftime("%Y-%m-%d"), "runner": VERSION,
               "host": premiere_info, "callsTotal": slot["total"],
               "calls": [{k: v for k, v in c.items() if v is not None or k in ("response",)} for c in slot["calls"]]}
        with open(os.path.join(folder, slug(key) + ".json"), "w", encoding="utf-8") as f:
            json.dump(scrub(doc, names), f, indent=1, ensure_ascii=False)
            f.write("\n")
        n += 1
    return n


def main(argv=None, *, out=print, backend_factory=None, checks_dir=None, fixtures_dir=None, report_dir=None,
         which=shutil.which, run_cmd=subprocess.run, env_factory=env_rows, media_factory=None, clock=time.perf_counter) -> int:
    ap = argparse.ArgumentParser(prog="editing_smoke", description="Nimbus editing smoke test against the live app")
    ap.add_argument("--app", choices=("premiere", "ae", "all"), default="premiere")
    ap.add_argument("--only", default="", help="run only checks whose file or name contains this text")
    ap.add_argument("--read-only", action="store_true", help="no scratch sequence; checks that edit are skipped")
    ap.add_argument("--install", action="store_true", help="install or refresh the Premiere panel first")
    ap.add_argument("--list", action="store_true", help="list the checks and exit")
    ap.add_argument("--json", default="", help="report path (default editing-smoke-<date>.json)")
    ap.add_argument("--no-record", action="store_true", help="do not write fixtures")
    ap.add_argument("--host", default="")
    ap.add_argument("--port", default="")
    args = ap.parse_args(argv)
    checks_dir = checks_dir or CHECKS_DIR
    fixtures_dir = fixtures_dir or FIXTURES_DIR
    backend_factory = backend_factory or default_backend
    apps = ("premiere", "ae") if args.app == "all" else (args.app,)

    files, load_rows = load_check_files(checks_dir, apps)
    needle = args.only.lower()

    def wanted(f, name):
        return not needle or needle in f["stem"].lower() or needle in name.lower() or needle in f["feature"].lower()

    if args.list:
        for f in files:
            for name, _fn, meta in f["checks"]:
                if wanted(f, name):
                    flags = ("mutates " if meta.get("mutates") else "") + ("needs " + ",".join(meta["needs"]) if meta.get("needs") else "")
                    out(f"{f['app']:<9} {f['feature']:<14} {name}  {flags.strip()}")
        for r in load_rows:
            out(f"{'?':<9} {r['feature']:<14} {r['name']}  BROKEN: {r['detail']}")
        return 0

    started_at = time.time()
    rows: list = []
    report_apps: dict = {}
    latency: list = []
    out(f"Nimbus editing smoke test (runner {VERSION}), {datetime.datetime.now():%Y-%m-%d %H:%M}")
    rows.extend(load_rows)
    for app in apps:
        backend, pmod = backend_factory(app, args.host, args.port)
        app_rows: list = []
        if app == "premiere":
            if args.install and pmod is not None:
                try:
                    out("install: " + str(pmod.install(force=False)))
                except Exception as e:  # noqa: BLE001
                    app_rows.append(_row("panel install", FAIL, f"{e.__class__.__name__}: {e}"))
            app_rows += env_factory(pmod, which=which)
        app_files = [f for f in files if f["app"] == app]
        rec = Recorder()
        caller = Caller(backend.call, rec) if backend.call else None
        tmp = tempfile.mkdtemp(prefix="nimbus_smoke_")
        scratch = Scratch(tmp)
        if caller:
            caller._scratch = scratch
        connected = False
        info: dict = {}
        if backend.call is None:
            reason = backend.note or "no bridge for this app"
            app_rows.append(_row("connect", SKIP, reason))
        else:
            rec.start("_runner")
            try:
                caller._tag = "idle"
                pings = []
                for _ in range(20):
                    if backend.ping:
                        ms = backend.ping()
                        rec.all.append({"fn": "ping", "tag": "idle", "ms": round(ms, 2), "ok": True})
                    else:
                        ms = _timed_ping(caller)
                    pings.append(ms)
                caller._tag = None
                connected = True
                app_rows.append(_row("connect + ping", PASS, f"p50 {percentile(pings, .5):.1f} ms over {len(pings)} pings", ms=percentile(pings, .5)))
            except Exception as e:  # noqa: BLE001
                caller._tag = None
                app_rows.append(_row("connect + ping", FAIL, f"{e.__class__.__name__}: {e}"))
        if connected and app == "premiere":
            try:
                info = caller.script("probe")
            except Exception:  # noqa: BLE001
                info = {}
        mutating_possible = any(m.get("mutates") for f in app_files for (n, _fn, m) in f["checks"] if wanted(f, n))
        scratch_reason = ""
        if not connected:
            scratch_reason = "not connected"
        elif args.read_only:
            scratch_reason = "--read-only"
        elif not backend.scratch:
            scratch_reason = f"no scratch builder for {app}"
        elif not mutating_possible:
            scratch_reason = "no editing checks selected"
        else:
            scratch_reason = _build_scratch(app_rows, caller, scratch, tmp, which, run_cmd, media_factory, pmod)
        if scratch.created:
            caller.scratch_info = scratch.info

        for f in app_files:
            for name, fn, meta in f["checks"]:
                if not wanted(f, name):
                    continue
                key = f"{f['feature']}-{name}"
                rec.start(key)
                app_rows.append(_run_check(f, name, fn, meta, key, caller if connected else None, scratch, scratch_reason, clock))
        if app == "ae" and not app_files:
            app_rows.append(_row("ae checks", SKIP, "no After Effects check files found"))
        if not app_files and app == "premiere":
            app_rows.append(_row("check files", SKIP, "no smoke_checks/*.py for this app"))

        if connected and scratch.created:
            rec.start("_runner")
            try:
                r = scratch.cleanup(caller)
                app_rows.append(_row("scratch cleanup", PASS, f"removed {len(r.get('removedSequences', []))} scratch sequence(s); bin removed: {r.get('binRemoved')}"))
            except Exception as e:  # noqa: BLE001
                app_rows.append(_row("scratch cleanup", FAIL, f"{e.__class__.__name__}: {e} (delete 'Nimbus Smoke*' sequences and the bin by hand)"))
        shutil.rmtree(tmp, ignore_errors=True)

        recorded = 0
        if not args.no_record and connected:
            host_info = _host_info(info)
            try:
                recorded = _write_fixtures(rec, fixtures_dir, app, app_rows, host_info)
            except OSError as e:
                app_rows.append(_row("fixtures", FAIL, f"cannot write {fixtures_dir}: {e}"))
        lat = latency_table(rec.all)
        latency += [dict(r, app=app) for r in lat]
        report_apps[app] = {"fixtures": recorded}
        rows.extend(app_rows)

    out("")
    _table(rows, out)
    feats = summarize(rows)
    out("")
    out("per feature:")
    for feat, c in sorted(feats.items()):
        out(f"  {feat:<16} {c[PASS]} pass  {c[FAIL]} fail  {c[SKIP]} skip")
    if latency:
        out("")
        out(f"latency ({'ms'}):  call | tag | n | p50 | p95 | max")
        for r in latency:
            out(f"  {r['fn']:<18} {str(r['tag'] or '-'):<14} n={r['n']:<4} p50 {r['p50']:<8} p95 {r['p95']:<8} max {r['max']}")
    failed = sum(r["status"] == FAIL for r in rows)
    out("")
    out("RESULT: " + ("all good" if not failed else f"{failed} check(s) failed")
        + f"  ({sum(r['status'] == PASS for r in rows)} pass, {sum(r['status'] == SKIP for r in rows)} skip)")
    report = {"runner": VERSION, "date": datetime.datetime.now().isoformat(timespec="seconds"), "platform": sys.platform,
              "python": sys.version.split()[0], "apps": list(apps), "args": vars(args), "seconds": round(time.time() - started_at, 1),
              "rows": rows, "features": feats, "latency": latency, "recorded": report_apps, "failed": failed}
    path = args.json or os.path.join(report_dir or os.getcwd(), f"editing-smoke-{datetime.date.today().isoformat()}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(scrub(report), f, indent=1, ensure_ascii=False)
        out(f"report: {path}")
    except OSError as e:
        out(f"could not write the report {path}: {e}")
    return 1 if failed else 0


def _timed_ping(caller) -> float:
    t = time.perf_counter()
    caller("getPlayheadPosition", {}, timeout=10)
    return (time.perf_counter() - t) * 1000


def _host_info(info) -> dict:
    return {"version": info.get("version"), "build": info.get("build")} if info else {}


def _build_scratch(rows, caller, scratch: Scratch, tmp, which, run_cmd, media_factory, pmod) -> str:
    """-> "" when the scratch sequence is ready, else the reason the editing checks are skipped."""
    if pmod is not None:
        try:
            if pmod.is_remote():
                rows.append(_row("scratch sequence", SKIP, "Premiere is on another machine: the generated clips would be on the wrong disk"))
                return "Premiere is remote"
        except Exception:  # noqa: BLE001
            pass
    t = time.perf_counter()
    try:
        files = media_factory(tmp) if media_factory else make_media(tmp, run=run_cmd, which=which)
    except Exception as e:  # noqa: BLE001
        rows.append(_row("scratch media", FAIL, f"{e.__class__.__name__}: {e}"))
        return "scratch media could not be generated"
    try:
        caller.rec.start("_runner")
        info = scratch.build(caller, files)
        scratch.activate(caller)
    except Exception as e:  # noqa: BLE001
        rows.append(_row("scratch sequence", FAIL, f"{e.__class__.__name__}: {e}", ms=(time.perf_counter() - t) * 1000))
        return "scratch sequence could not be built"
    rows.append(_row("scratch sequence", PASS, f"'{info['sequence']}' with {len(files)} clips (23.976, 25, 29.97 fps) in bin '{info['bin']}'",
                     ms=(time.perf_counter() - t) * 1000))
    return ""


def _run_check(f, name, fn, meta, key, caller, scratch: Scratch, scratch_reason, clock) -> dict:
    base = {"feature": f["feature"], "name": name}
    if caller is None:
        return dict(base, status=SKIP, ms=0.0, detail="not connected")
    needs = set(meta.get("needs") or [])
    mutates = bool(meta.get("mutates"))
    if mutates or "scratch" in needs:
        if scratch_reason or not scratch.created:
            return dict(base, status=SKIP, ms=0.0, detail=f"edits only run on the scratch sequence ({scratch_reason or 'not built'})")
        try:
            caller._tag = None
            scratch.activate(caller)
        except Exception as e:  # noqa: BLE001
            return dict(base, status=SKIP, ms=0.0, detail=f"could not make the scratch sequence active ({e}); not editing")
    elif "open_sequence" in needs:
        try:
            st = caller.script("state")
        except Exception:  # noqa: BLE001
            st = None
        if st is not None and not st.get("active"):
            return dict(base, status=SKIP, ms=0.0, detail="no open sequence")
    started = clock()
    caller._tag = None
    try:
        res = fn(caller)
        ms = (clock() - started) * 1000
        if isinstance(res, tuple) and len(res) == 2 and res[0] == "skip":
            return dict(base, status=SKIP, ms=ms, detail=str(res[1]))
        return dict(base, status=PASS, ms=ms, detail="" if res is None else str(res))
    except AssertionError as e:
        return dict(base, status=FAIL, ms=(clock() - started) * 1000, detail=f"assertion: {e}")
    except Exception as e:  # noqa: BLE001
        return dict(base, status=FAIL, ms=(clock() - started) * 1000, detail=f"{e.__class__.__name__}: {e}")
    finally:
        caller._tag = None


if __name__ == "__main__":
    sys.exit(main())
