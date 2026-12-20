"""What works on THIS Premiere: the per-version capability table and the generic fallback ladder every skill uses.

    caps.get("razor_form")                          -> "timecode" | "ticks" | "clone_trim" | None (not known)
    caps.ladder("razor_form", ["timecode", "ticks", "clone_trim"])   -> rungs reordered: known-good first, known-bad dropped
    caps.report("razor_form", "ticks", ok=False)    -> a skill tells the table what really happened (persisted)
    caps.probe(ctx, force=False)                    -> runs host nimbusProbe once per Premiere version+build

Nothing here talks to Premiere at import or from get()/ladder()/report(): they read ~/.nimbus/premiere-caps.json, so an
instant command never waits for a probe. A key nobody has probed yet is unknown, and ladder() then returns the rungs in the
order the skill lists them (its documented default). The probe runs lazily: when you ask ("check what works on this premiere"),
or once in the background after the first successful Premiere command of the process (NIMBUS_CAPS_AUTOPROBE=0 turns that off).

Keys (table values; None = unknown / not working):
  qe (bool), razor_form, razor_tc_sep (";" | ":" the separator that cut), set_value, clip_start_write, speed_set (bool),
  ripple_remove ("remove_ripple" | "move" | "rewrite"), move_semantics ("delta" | "absolute"), interp_codes
  ({linear, hold, bezier, time: code or None}), time_varying_first (bool: setTimeVarying(true) before addKey keeps keys), keys_time_base ("media" = inPoint + offset |
  "clip" = offset: the base whose keys read back at the asked time),
  import_mgt, caption_track, encoder_batch (bool), lut_recipe ("path_index" | None), version, build.
Every bool key has one rung called "native" (ladder("speed_set", ["native", "x"]) drops "native" when it failed).

UNVERIFIED: nothing here has run on a real Premiere. Each probe row says whether its call form is in Adobe's docs
("unverified" rows are marked ? in the table); tools/smoke_checks/pr_capabilities.py measures them on the laptop."""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from .core import Context, SkillError, command, tool

log = logging.getLogger("nimbus.editing.capabilities")

# id, label, doc ("documented" | "unverified"): kept in step with NIMBUS_PR_PROBES in host/nimbus/00_caps.jsx (a test checks).
PROBES: list[tuple[str, str, str]] = [
    ("qe_enable", "app.enableQE() gives a qe object", "documented"),
    ("qe_sequence", "qe.project.getActiveSequence()", "unverified"),
    ("razor_timecode", "QE track.razor('HH;MM;SS;FF', true, true)", "unverified"),
    ("razor_ticks", "QE track.razor(ticks string)", "unverified"),
    ("clip_start_write", "trackItem.start = Time", "unverified"),
    ("set_value", "component param setValue + readback", "documented"),
    ("speed_set", "QE clip.setSpeed", "unverified"),
    ("ripple_remove", "trackItem.remove(true, true) closes the gap", "documented"),
    ("move", "trackItem.move(Time)", "unverified"),
    ("time_varying_first", "setTimeVarying(true) before addKey keeps keys", "unverified"),
    ("interp_0", "setInterpolationTypeAtKey code 0 (linear)", "documented"),
    ("interp_4", "setInterpolationTypeAtKey code 4 (hold)", "documented"),
    ("interp_5", "setInterpolationTypeAtKey code 5 (bezier)", "documented"),
    ("interp_6", "setInterpolationTypeAtKey code 6 (time)", "documented"),
    ("import_mgt", "sequence.importMGT exists", "documented"),
    ("caption_track", "sequence.createCaptionTrack exists", "unverified"),
    ("encoder_batch", "app.encoder.startBatch exists", "documented"),
    ("encoder_encode", "app.encoder.encodeSequence exists", "documented"),
    ("lut_recipe", "Lumetri Color 'Input LUT' property present", "unverified"),
]

# String-valued keys: the value is the first rung that works, in this order.
_RUNG_ORDER = {"razor_form": ["timecode", "ticks", "clone_trim"], "ripple_remove": ["remove_ripple", "move", "rewrite"],
               "lut_recipe": ["path_index"]}
_INTERP = {"linear": 0, "hold": 4, "bezier": 5, "time": 6}
FORMAT = 1
_LOCK = threading.RLock()
_MEM: dict = {"sig": None, "data": None}        # parsed file + (mtime, size) it came from
_PENDING: dict = {}                             # reports made before any probe: {key: {rung: ok}}
_PROC = {"tried": False, "failed_at": 0.0, "running": False}


# ================================================================ the cache file

def path() -> str:
    """~/.nimbus/premiere-caps.json (NIMBUS_PREMIERE_CAPS overrides, for tests)."""
    return os.environ.get("NIMBUS_PREMIERE_CAPS") or os.path.join(os.path.expanduser("~"), ".nimbus", "premiere-caps.json")


def _empty() -> dict:
    return {"format": FORMAT, "current": None, "entries": {}}


def _load() -> dict:
    p = path()
    try:
        st = os.stat(p)
        sig = (p, st.st_mtime_ns, st.st_size)
    except OSError:
        return _empty()
    with _LOCK:
        if _MEM["sig"] == sig and _MEM["data"] is not None:
            return _MEM["data"]
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("entries"), dict):
                raise ValueError("not a capability file")
        except (OSError, ValueError) as e:
            log.warning("ignoring unreadable %s: %s", p, e)
            return _empty()
        d.setdefault("current", None)
        _MEM["sig"], _MEM["data"] = sig, d
        return d


def _save(d: dict) -> None:
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    for i in range(6):                          # Windows scanners briefly lock fresh files
        try:
            os.replace(tmp, p)
            break
        except OSError:
            if i == 5:
                raise
            time.sleep(0.1 * (i + 1))
    try:
        st = os.stat(p)
        _MEM["sig"], _MEM["data"] = (p, st.st_mtime_ns, st.st_size), d
    except OSError:
        _MEM["sig"] = None


def _entry(d: dict | None = None) -> dict | None:
    d = d or _load()
    return (d.get("entries") or {}).get(d.get("current") or "")


def key_for(version, build) -> str:
    return f"{version}|{build}"


# ================================================================ reading the table

def _status(e: dict, key: str, rung: str):
    """True works / False failed / None unknown, for one rung of one key. A skill's report beats the probe."""
    rep = (e.get("reported") or {}).get(key) or {}
    if rung in rep:
        return bool(rep[rung])
    r = ((e.get("rungs") or {}).get(key) or {}).get(rung)
    return None if r is None else bool(r)


def _effective(e: dict) -> dict:
    caps = dict(e.get("caps") or {})
    for k, order in _RUNG_ORDER.items():
        if k not in (e.get("rungs") or {}):
            continue
        val = next((r for r in order if _status(e, k, r) is True), None)
        if val is None and k == "ripple_remove" and _status(e, k, "rewrite") is not False:
            val = "rewrite"                     # rewriting the clips by hand always exists as the last resort
        caps[k] = val
    for k, rungs in (e.get("rungs") or {}).items():
        if k in _RUNG_ORDER or k == "interp_codes":
            continue
        if "native" in rungs and k in caps:
            s = _status(e, k, "native")
            if s is not None:
                caps[k] = s
    if "interp_codes" in (e.get("rungs") or {}):
        codes = dict(caps.get("interp_codes") or {})
        for name, code in _INTERP.items():
            s = _status(e, "interp_codes", name)
            codes[name] = (code if s else None) if s is not None else codes.get(name)
        caps["interp_codes"] = codes
    return caps


def get(key: str, default=None):
    """One capability for the Premiere last probed, or `default` when unknown. Never calls Premiere."""
    e = _entry()
    if not e:
        return default
    v = _effective(e).get(key)
    return default if v is None else v


def known() -> bool:
    return _entry() is not None


def table() -> dict:
    """The whole effective table ({} before any probe)."""
    e = _entry()
    return _effective(e) if e else {}


def ladder(key: str, rungs: list[str]) -> list[str]:
    """`rungs` (the skill's default order, best first) reordered for this Premiere: rungs known to work first, untested
    ones next, rungs known to fail dropped. Unknown key or no probe yet: the skill's own order. If everything listed is
    known bad the list comes back unchanged (the table may be stale; report() corrects it as the skill tries them)."""
    e = _entry()
    if not e:
        return list(rungs)
    st = {r: _status(e, key, r) for r in rungs}
    out = [r for r in rungs if st[r] is True] + [r for r in rungs if st[r] is None]
    return out or list(rungs)


def report(key: str, rung: str, ok: bool) -> None:
    """A skill tells the table what really happened: rung `rung` of `key` worked (ok) or failed. Persisted, never raises."""
    try:
        with _LOCK:
            d = _load()
            e = _entry(d)
            if e is None:
                _PENDING.setdefault(key, {})[rung] = bool(ok)
                return
            rep = e.setdefault("reported", {}).setdefault(key, {})
            if rep.get(rung) == bool(ok):
                return
            rep[rung] = bool(ok)
            e["reportedAt"] = time.time()
            _save(d)
    except Exception as ex:  # noqa: BLE001  (a bookkeeping failure must never break an edit)
        log.warning("could not save capability report %s/%s: %s", key, rung, ex)


def forget() -> None:
    """Drop every cached table (tests and 'recheck everything')."""
    with _LOCK:
        _PENDING.clear()
        _MEM["sig"] = _MEM["data"] = None
        try:
            os.remove(path())
        except OSError:
            pass


# ================================================================ probing

def _store(res: dict, source: str = "probe") -> dict:
    with _LOCK:
        d = _load()
        k = res["key"]
        old = (d["entries"].get(k) or {})
        e = {"key": k, "version": res.get("version"), "build": res.get("build"), "probedAt": time.time(), "source": source,
             "caps": res.get("caps") or {}, "rungs": res.get("rungs") or {}, "rows": res.get("rows") or [],
             "scratch": res.get("scratch") or {}, "totalMs": res.get("totalMs"), "reported": {}}
        for pk, rungs in _PENDING.items():
            e["reported"].setdefault(pk, {}).update(rungs)
        _PENDING.clear()
        if old.get("reported") and not e["reported"]:
            e["reported"] = {}                  # a fresh probe supersedes old reports
        d["entries"][k] = e
        d["current"] = k
        _save(d)
        return e


def _push(ctx: Context, e: dict) -> None:
    """Give the host the table so .jsx code can read _nimbusCap(key) without a probe."""
    try:
        ctx.pp("nimbusCapsSet", {"capsJson": json.dumps(_effective(e))}, timeout=10)
    except Exception as ex:  # noqa: BLE001
        log.info("could not push capabilities to the host: %s", ex)


def probe(ctx: Context | None = None, force: bool = False) -> dict:
    """Run host nimbusProbe once per Premiere version+build (one bridge round trip) and cache the answer.
    Returns the cached entry {key, version, build, caps, rungs, rows, scratch, probedAt, cached}. With force the scratch
    sequence is built again even when this version is cached."""
    ctx = ctx or Context()
    with _LOCK:
        d = _load()
        # a probe that could not build its scratch sequence is incomplete: the host must run it again, not skip it
        have = [] if force else [k for k, e in d["entries"].items() if not (e.get("scratch") or {}).get("error")]
    res = ctx.pp("nimbusProbe", {"optionsJson": json.dumps({"known": have, "force": bool(force)})}, timeout=120)
    if not isinstance(res, dict) or "key" not in res:
        raise SkillError("the capability probe returned nothing readable")
    if res.get("skipped"):
        with _LOCK:
            d = _load()
            e = d["entries"].get(res["key"])
            if e is not None:
                d["current"] = res["key"]
                _save(d)
        if e is not None:
            _push(ctx, e)
            return dict(e, cached=True)
        return probe(ctx, force=True)           # the host thought we knew it, we do not
    e = _store(res)
    _push(ctx, e)
    return dict(e, cached=False)


def ensure(ctx: Context | None = None) -> dict:
    """The entry for the connected Premiere, probing only when this process has not looked yet."""
    e = _entry()
    if e and _PROC["tried"]:
        return dict(e, cached=True)
    r = probe(ctx)
    _PROC["tried"] = True
    return r


def _after_run(kind, name, args, ctx, result) -> None:
    """Once per process, after the first command that worked: probe in the background (host skips the scratch work when
    this Premiere version is already cached, so the usual cost is one small call)."""
    if _PROC["tried"] or _PROC["running"] or os.environ.get("NIMBUS_CAPS_AUTOPROBE", "1") == "0":
        return
    if name in ("caps_check", "caps_recheck", "premiere_capabilities") or time.time() - _PROC["failed_at"] < 120:
        return
    _PROC["tried"] = True
    _PROC["running"] = True                     # a cached version costs one tiny host call (no scratch sequence)

    def run():
        try:
            probe(Context())
        except Exception as ex:  # noqa: BLE001
            _PROC["failed_at"] = time.time()
            _PROC["tried"] = False
            log.info("background capability probe failed: %s", ex)
        finally:
            _PROC["running"] = False
    threading.Thread(target=run, name="premiere-caps-probe", daemon=True).start()


try:
    from . import core as _core
    if hasattr(_core, "AFTER_RUN") and _after_run not in _core.AFTER_RUN:
        _core.AFTER_RUN.append(_after_run)
except ImportError:  # pragma: no cover
    pass


# ================================================================ the plain table

def _rows(e: dict | None) -> list[dict]:
    """Probe rows in catalogue order; probes the entry does not have are untested."""
    have = {r["id"]: r for r in (e or {}).get("rows", [])}
    out = []
    for pid, label, doc in PROBES:
        r = have.get(pid)
        out.append(dict(r, doc=r.get("doc") or doc) if r else {"id": pid, "label": label, "doc": doc, "ok": None, "form": "",
                                                              "error": "not probed yet", "ms": 0})
    return out


def _mark(r: dict) -> str:
    return " ?" if r.get("doc") == "unverified" else ""


def render(e: dict | None = None) -> str:
    """Short plain table: works / fails / untested. '?' marks a call form that is not in Adobe's docs."""
    e = e if e is not None else _entry()
    rows = _rows(e)
    if not e:
        lines = ["Premiere capabilities: not probed yet. Every row is UNVERIFIED until it runs on a real Premiere "
                 "('check what works on this premiere').", "untested:"]
        lines += [f"  {r['label']}{_mark(r)}" for r in rows]
        return "\n".join(lines)
    ok = [r for r in rows if r.get("ok") is True]
    bad = [r for r in rows if r.get("ok") is False]
    un = [r for r in rows if r.get("ok") is None]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("probedAt") or 0))
    head = f"Premiere {e.get('version')} (build {e.get('build')}), probed {when}: {len(ok)} work, {len(bad)} fail, {len(un)} untested."
    lines = [head]
    sc = e.get("scratch") or {}
    if sc.get("error"):
        lines.append(f"scratch sequence: {sc['error']}")
    if sc.get("leftover"):
        lines.append(f"left behind: {sc['leftover']}")
    if ok:
        lines.append("works:")
        lines += [f"  {r['label']}{_mark(r)}  [{r.get('form') or 'ok'}] {r.get('ms', 0):.0f} ms" for r in ok]
    if bad:
        lines.append("fails:")
        lines += [f"  {r['label']}{_mark(r)}  {r.get('error') or 'failed'} ({r.get('ms', 0):.0f} ms)" for r in bad]
    if un:
        lines.append("untested:")
        lines += [f"  {r['label']}{_mark(r)}  {r.get('error') or 'not probed'}" for r in un]
    rep = [f"{k}/{r}={'ok' if v else 'failed'}" for k, rs in (e.get("reported") or {}).items() for r, v in rs.items()]
    if rep:
        lines.append("learned while editing: " + ", ".join(rep))
    if any(r.get("doc") == "unverified" for r in rows):
        lines.append("? = call form not confirmed in Adobe's docs; the table is only as good as this probe.")
    return "\n".join(lines)


# ================================================================ commands and tool

@command("caps_check", r"(?:check|show|list) what works (?:on|in|with) (?:this |my )?premiere(?: pro)?",
         r"what can you do (?:on|in|with) (?:this |my )?premiere(?: pro)?",
         examples=["check what works on this premiere", "what can you do in this premiere"])
def caps_check(ctx):
    return render(ensure(ctx))


@command("caps_recheck", r"re-?check (?:this |my )?premiere(?: pro)?(?: capabilities)?", r"re-?probe premiere(?: pro)?",
         examples=["recheck premiere"])
def caps_recheck(ctx):
    return render(probe(ctx, force=True))


@tool("premiere_capabilities", "Which Premiere call forms work on this version (razor, QE, setValue, speed, ripple remove, "
      "keyframe interpolation codes, MOGRT, captions, Media Encoder, Lumetri LUT). Probes once per version on a scratch "
      "sequence it deletes, caches the answer, and returns a short works / fails / untested table.",
      {"recheck": "true = probe again even when this version is cached (default false)"},
      keywords=["capabilities", "what works", "razor form", "qe", "version", "probe", "unsupported", "check premiere"])
def capabilities_tool(ctx, recheck=False):
    flag = str(recheck).lower() in ("1", "true", "yes", "on")
    return render(probe(ctx, force=True) if flag else ensure(ctx))
