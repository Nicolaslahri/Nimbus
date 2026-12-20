"""Batch deliverables: "export for youtube, reels and shorts" -> N files from one command.

Design
- One command -> N jobs (sequence, preset, output path). The plan is plain Python (platforms.py has the table):
  targets with the same frame size are merged (reels + shorts = one 1080x1920 file), names come from a template
  ('{project}_{sequence}_{ratio}_{date}' by default, config in ~/.nimbus/deliverables.json) and never overwrite
  (a taken name gets _v2, _v3).
- A platform whose shape differs from the sequence does NOT block: Nimbus makes a properly sized copy
  ('<name> 9x16') with host nimbusDeliverableSequence: autoReframeSequence when this Premiere has it (mode auto),
  else clone + resize + scale each clip to fill (or fit). reframe.py helpers are used read-only for the scale maths.
- Presets: your own .epr named after the platform wins; else an .epr is generated from an installed Match Source
  preset with the width, height and bitrate rewritten (Videos/Nimbus/Presets/nimbus_<key>_<w>x<h>.epr); else an
  installed preset matched by name. The generated file's field names are UNVERIFIED: when none can be rewritten we
  say so and fall back.
- Media Encoder: every job is queued with app.encoder.encodeSequence, then startBatch runs ONCE (nimbusExportBatch).
  No Media Encoder -> direct export, one after another, with progress and the same checks as export.py.
- Pre-flight per platform: length over the platform limit, loudness target note, disk space, offline media. After a
  finished file, editing.exportqc.check(path) runs when that module exists.
Creating the copies is one undo group (and a snapshot): ctx.group("Export deliverables"). Exporting changes no clips.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import time
from pathlib import Path

from . import export as ex
from . import platforms as pf
from .core import SkillError, command, tool

# Shared with tests so they can aim the config somewhere else.


def config_path() -> Path:
    return Path.home() / ".nimbus" / "deliverables.json"


DEFAULT_CONFIG = {
    "template": "{project}_{sequence}_{ratio}_{date}",
    "date_format": "%Y-%m-%d",
    "folder": None,
    "default_targets": ["youtube", "shorts", "square"],
    "reframe": "auto",          # auto | fill | fit
    "mode": "auto",             # auto | ame | direct
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG and v not in (None, "")})
            if "folder" in data:
                cfg["folder"] = data["folder"] or None
    except (OSError, ValueError):
        pass
    return cfg


# ================================================================ names

_FIELD = re.compile(r"\{(\w+)\}")


def build_stem(template: str, fields: dict) -> str:
    """'{project}_{sequence}_{ratio}_{date}' with each field made file-safe; unknown fields become empty."""
    clean = {k: ex.safe_name(str(v)) if str(v) else "" for k, v in fields.items()}
    out = _FIELD.sub(lambda m: clean.get(m.group(1), ""), template or DEFAULT_CONFIG["template"])
    out = re.sub(r"_{2,}", "_", out).strip("_ ")
    return ex.safe_name(out) or "export"


def unique_stem(folder: str, stem: str, ext: str, taken: set, exists=None) -> tuple[str, str]:
    """(stem, path): stem.ext, or stem_v2.ext, stem_v3.ext ... when the file exists or an earlier job in this batch has it."""
    exists = exists or os.path.exists
    n, name = 1, stem
    while True:
        path = os.path.join(folder, f"{name}.{ext}")
        if path.lower() not in taken and not exists(path):
            taken.add(path.lower())
            return name, path
        n += 1
        name = f"{stem}_v{n}"


# ================================================================ .epr rewrite (pure)

_WIDTH_ID, _HEIGHT_ID = "ADBEVideoWidth", "ADBEVideoHeight"
_BITRATE_IDS = ("ADBEVideoTargetBitrate", "ADBEVideoMaxBitrate", "ADBEVideoBitrate")


def _set_param(text: str, ident: str, fn) -> tuple[str, str | None]:
    """Rewrite the first <ParamIdentifier>ident</ParamIdentifier>..<ParamValue>v</ParamValue> (or <ident>v</ident>) with
    fn(v). (new text, old value or None when the field is not there). UNVERIFIED which form real presets use."""
    seen: list = []

    def sub(m):
        seen.append(m.group(2))
        return m.group(1) + str(fn(m.group(2))) + m.group(3)

    rx1 = re.compile(rf"(<ParamIdentifier>\s*{ident}\s*</ParamIdentifier>(?:(?!<ParamIdentifier>).)*?<ParamValue>)([^<]*)(</ParamValue>)", re.S)
    out = rx1.sub(sub, text, count=1)
    if not seen:
        out = re.compile(rf"(<{ident}>)([^<]*)(</{ident}>)").sub(sub, text, count=1)
    return out, (seen[0] if seen else None)


def epr_size(text: str) -> tuple[int, int] | None:
    """(width, height) written in an .epr, or None (a Match Source preset keeps none)."""
    vals = []
    for ident in (_WIDTH_ID, _HEIGHT_ID):
        _, old = _set_param(text, ident, lambda v: v)
        try:
            vals.append(int(float(old)))
        except (TypeError, ValueError):
            return None
    return (vals[0], vals[1]) if all(v > 0 for v in vals) else None


def rewrite_epr(text: str, width: int, height: int, bitrate_scale: float | None = None) -> tuple[str, list[str]]:
    """The .epr text with width, height and (scaled) bitrate fields rewritten, and which fields changed.
    Raises SkillError when width or height cannot be found: the caller falls back to an installed preset."""
    done: list[str] = []
    text, old = _set_param(text, _WIDTH_ID, lambda v: int(width))
    if old is not None:
        done.append("width")
    text, old = _set_param(text, _HEIGHT_ID, lambda v: int(height))
    if old is not None:
        done.append("height")
    if done != ["width", "height"]:
        raise SkillError("this preset has no width and height fields I can rewrite")
    if bitrate_scale and bitrate_scale > 0:
        def scale(v):
            try:
                return f"{float(v) * bitrate_scale:.0f}" if float(v) == int(float(v)) else f"{float(v) * bitrate_scale:.3f}"
            except ValueError:
                return v
        for ident in _BITRATE_IDS:
            text, old = _set_param(text, ident, scale)
            if old is not None:
                done.append(ident)
    return text, done


def bitrate_scale_for(text: str, width: int, height: int) -> float:
    """Target pixels / template pixels (template taken as 1920x1080 when it keeps no size), kept in 0.5..2.5."""
    base = epr_size(text) or (1920, 1080)
    return max(0.5, min(2.5, (width * height) / float(base[0] * base[1])))


# ================================================================ targets and plan (pure)

def make_targets(keys: list[str]) -> list[dict]:
    """Platform keys -> one target per distinct file: same frame size and shape merge (reels + shorts)."""
    out: list[dict] = []
    for key in keys:
        if key == "audio":
            if not any(t["kind"] == "audio" for t in out):
                out.append({"keys": ["audio"], "kind": "audio", "label": pf.AUDIO["label"], "ext": pf.AUDIO["ext"],
                            "width": 0, "height": 0, "ratio": "audio", "ratio_label": "audio", "tag": "audio"})
            continue
        if key not in pf.PLATFORMS:
            raise SkillError(f"I do not know the platform {key!r}: try {', '.join(pf.PLATFORMS)}")
        p = pf.PLATFORMS[key]
        same = next((t for t in out if t["kind"] == "video" and (t["width"], t["height"]) == (p["width"], p["height"])), None)
        if same:
            same["keys"].append(key)
            same["label"] += " + " + p["label"]
            same["tag"] += "-" + key
            continue
        out.append({"keys": [key], "kind": "video", "label": p["label"], "ext": p["ext"], "width": p["width"],
                    "height": p["height"], "ratio": pf.ratio(key), "ratio_label": pf.ratio_label(key), "tag": key})
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def user_override(keys: list[str], presets: list[dict]) -> dict | None:
    """Your own .epr in Videos/Nimbus/Presets named after a platform (shorts.epr, reels_hq.epr) beats everything.
    Files Nimbus generated (nimbus_*) never count as yours."""
    for key in keys:
        for p in presets:
            n = _norm(p["name"])
            if ex._is_user_preset(p["path"]) and not n.startswith("nimbus_") and (n == key or n.startswith(key + "_")):
                return dict(p, source="yours")
    return None


def installed_by_hint(keys: list[str], presets: list[dict]) -> dict | None:
    for key in keys:
        for hint in pf.PLATFORMS[key]["preset_hints"]:
            h = hint.lower()
            hits = sorted([p for p in presets if h in f"{p['name']} {p.get('dir', '')}".lower() and not _norm(p["name"]).startswith("nimbus_")],
                          key=lambda p: len(p["name"]))
            if hits:
                return dict(hits[0], source="installed")
    return None


def pick_video_preset(target: dict, presets: list[dict], make_epr) -> tuple[dict | None, list[str]]:
    """(preset, notes). make_epr(template_preset, width, height, key) -> path (raises SkillError on failure)."""
    notes: list[str] = []
    got = user_override(target["keys"], presets)
    if got:
        return got, notes
    template = ex.pick_preset("match_source", presets)
    if template and make_epr:
        try:
            path = make_epr(template, target["width"], target["height"], target["tag"])
            return {"name": Path(path).stem, "path": path, "source": "generated", "dir": "Nimbus"}, notes
        except SkillError as e:
            notes.append(f"could not make a {target['width']}x{target['height']} preset ({e})")
    got = installed_by_hint(target["keys"], presets) or (dict(template, source="installed") if template else None)
    if got:
        notes.append(f"using the installed preset '{got['name']}': size comes from the sequence copy (unverified)")
    return got, notes


def estimate(target: dict, seconds: float) -> int:
    if target["kind"] == "audio":
        return ex.estimate_bytes("wav", seconds)
    p = pf.PLATFORMS[target["keys"][0]]
    return int(p["mbps"] * 1e6 / 8 * max(0.0, seconds))


def preflight(target: dict, seconds: float) -> list[str]:
    """Per platform: length over the limit; loudness target note."""
    out: list[str] = []
    for key in target["keys"] if target["kind"] == "video" else []:
        p = pf.PLATFORMS[key]
        if p["max_seconds"] and seconds > p["max_seconds"] + 1e-6:
            out.append(f"{p['label']} allows {ex.fmt_dur(p['max_seconds'])}, this is {ex.fmt_dur(seconds)}")
    return out


def plan_jobs(tl: dict, prep: dict, targets: list[dict], cfg: dict, folder: str, start: float, end: float, kind: str,
              today: datetime.date | None = None, exists=None, make_epr=None, reframe: str = "auto") -> list[dict]:
    """The jobs for one command, in the order asked. Pure: the .epr writer and the file check are passed in."""
    exists = exists or os.path.exists
    presets = prep.get("presets", [])
    today = today or datetime.date.today()
    project = prep.get("project") or "Project"
    seq_name = tl.get("name") or prep.get("sequence", {}).get("name") or "Sequence"
    w, h = int(tl.get("width") or 0), int(tl.get("height") or 0)
    seconds = end - start
    taken: set = set()
    used_names = {n.lower() for n in prep.get("sequenceNames", [])}
    jobs: list[dict] = []
    for i, t in enumerate(targets):
        job = {"index": i, "target": t, "label": t["label"], "kind": t["kind"], "width": t["width"], "height": t["height"],
               "ratio": t["ratio"], "warnings": [], "range": kind, "newSequence": None, "sequenceID": None,
               "reframe": reframe, "need_copy": False}
        if t["kind"] == "video":
            shape_ok = pf.shape_matches(w, h, t["keys"][0])
            job["need_copy"] = not shape_ok
            if job["need_copy"]:
                base = f"{seq_name} {t['ratio_label']}"
                name, n = base, 2
                while name.lower() in used_names:
                    name, n = f"{base} {n}", n + 1
                used_names.add(name.lower())
                job["newSequence"] = name
            preset, notes = pick_video_preset(t, presets, make_epr)
            job["warnings"] += notes
            if preset and preset.get("source") != "generated" and shape_ok and (w, h) != (t["width"], t["height"]):
                job["warnings"].append(f"{t['label']} will come out at the sequence size {w}x{h}, not {t['width']}x{t['height']}")
        else:
            preset = ex.pick_preset("wav", presets)
        if not preset:
            raise SkillError(f"I can't find an export preset for {t['label']}: save one as {t['keys'][0]}.epr in {ex.user_presets_dir()} and try again")
        job["preset"] = preset
        job["warnings"] += preflight(t, seconds)
        fields = {"project": project, "sequence": seq_name, "ratio": t["ratio_label"], "platform": t["tag"],
                  "date": today.strftime(cfg.get("date_format") or "%Y-%m-%d"),
                  "width": t["width"] or "", "height": t["height"] or ""}
        stem = build_stem(cfg.get("template"), fields)
        job["stem"], job["path"] = unique_stem(folder, stem, t["ext"], taken, exists)
        job["est"] = estimate(t, seconds)
        jobs.append(job)
    return jobs


# ================================================================ running

def _make_epr_for(ctx):
    """make_epr(template, w, h, key): write Videos/Nimbus/Presets/nimbus_<key>_<w>x<h>.epr from a template preset.
    Python rewrites it when it can read the template; otherwise the host does (nimbusDeliverableEpr)."""
    def make(template: dict, width: int, height: int, key: str) -> str:
        dest = ex.user_presets_dir() / f"nimbus_{_norm(key)}_{width}x{height}.epr"
        try:
            text = Path(template["path"]).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = None
        if text is not None:
            new, _ = rewrite_epr(text, width, height, bitrate_scale_for(text, width, height))
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists() or dest.read_text(encoding="utf-8") != new:
                    dest.write_text(new, encoding="utf-8")
            except OSError as e:
                raise SkillError(f"cannot write {dest}: {e.strerror or e}") from e
            return str(dest)
        r = ctx.pp("nimbusDeliverableEpr", {"templatePath": template["path"], "outputPath": str(dest),
                                            "specJson": json.dumps({"width": width, "height": height,
                                                                    "bitrateScale": max(0.5, min(2.5, width * height / (1920 * 1080)))})})
        if not r.get("verified"):
            raise SkillError("the host could not write the preset")
        return r.get("outputPath") or str(dest)
    return make


def _qc(path: str) -> str:
    """editing.exportqc.check(path) when that module exists; never raises."""
    try:
        from . import exportqc  # type: ignore
    except ImportError:
        return ""
    try:
        r = exportqc.check(path)
    except Exception as e:  # noqa: BLE001
        return f"QC could not run ({e})"
    if isinstance(r, dict):
        r = r.get("summary") or r.get("text") or ""
    return str(r or "").strip()


def _pick_mode(mode, n_jobs: int, prep: dict) -> str:
    m = str(mode or "auto").lower()
    if m in ("ame", "media encoder", "queue", "encoder"):
        m = "ame"
    elif m in ("direct", "now", "premiere"):
        m = "direct"
    else:
        m = "ame" if (n_jobs > 1 and prep.get("ame")) else ("direct" if prep.get("direct") else "ame")
    if m == "ame" and not prep.get("ame"):
        if prep.get("direct") and str(mode or "auto").lower() == "auto":
            return "direct"
        raise SkillError("Adobe Media Encoder export is not available here: ask for a direct export instead")
    if m == "direct" and not prep.get("direct"):
        raise SkillError("direct export is not available in this Premiere version: ask for Media Encoder instead")
    return m


def run_deliverables(ctx, keys, scope="auto", mode="auto", folder=None, wait=False, force=False, reframe=None,
                     template=None, filename=None, today=None) -> str:
    keys = pf.parse_list(keys) if isinstance(keys, str) else [pf.canon(k) or k for k in (keys or [])]
    cfg = load_config()
    if template:
        cfg["template"] = str(template)
    if not keys:
        keys = list(cfg["default_targets"])
    reframe = str(reframe or cfg.get("reframe") or "auto").lower()
    if reframe not in ("auto", "fill", "fit"):
        raise SkillError("reframe must be auto, fill or fit")
    tl, prep = ex._prepare(ctx)
    if not (prep.get("direct") or prep.get("ame")):
        raise SkillError("this Premiere version has no scripted export: use File > Export > Media")
    kind, start, end = ex.pick_range(tl, scope)
    dest = ex._out_folder(folder or cfg.get("folder"), ex.out_root())
    targets = make_targets(keys)
    jobs = plan_jobs(tl, prep, targets, cfg, dest, start, end, kind, today=today, exists=ex._exists,
                     make_epr=_make_epr_for(ctx), reframe=reframe)
    if filename and len(jobs) == 1:
        ext = jobs[0]["target"]["ext"]
        stem = re.sub(rf"\.{ext}$", "", ex.safe_name(filename), flags=re.I)
        jobs[0]["stem"], jobs[0]["path"] = unique_stem(dest, stem, ext, set(), ex._exists)
    mode = _pick_mode(cfg.get("mode") if str(mode or "auto") == "auto" else mode, len(jobs), prep)

    # one pre-export check over the whole batch: offline media, empty range, gaps, disk space for everything
    total = sum(j["est"] for j in jobs)
    blockers: list[str] = []
    warnings: list[str] = []
    for vk in sorted({j["kind"] for j in jobs}):
        stub = {"key": "deliverable", "kind": vk, "label": "deliverables"}
        b, w = ex.check(tl, prep, stub, start, end, dest, exists=ex._exists, free=ex._free_bytes(dest), est=total)
        blockers += [x for x in b if x not in blockers]
        warnings += [x for x in w if x not in warnings]
    for j in jobs:
        warnings += [f"{j['label']}: {x}" for x in j["warnings"]]
    if any(j["kind"] == "video" for j in jobs):
        warnings.append("loudness: platforms normalise to about -14 LUFS (say 'measure loudness' to check the mix)")
    if blockers and not force:
        raise SkillError("Not exporting: " + "; ".join(blockers))
    if blockers:
        warnings = [f"forced past: {b}" for b in blockers] + warnings

    # copies for shapes that differ: one undo group
    copies: dict = {}
    failed_jobs: list[tuple[dict, str]] = []
    # no copy needed -> no group (a group takes a snapshot, which is itself a sequence clone)
    with (ctx.group("Export deliverables") if any(j["need_copy"] for j in jobs) else contextlib.nullcontext()):
        for j in jobs:
            if not j["need_copy"]:
                j["sequenceID"] = tl.get("id") or None
                continue
            ctx.progress(f"Making the {j['target']['ratio_label']} copy of {tl['name']}")
            args = {"ratio": j["ratio"], "mode": reframe, "name": j["newSequence"], "width": j["width"], "height": j["height"],
                    "sequenceID": tl.get("id") or ""}
            if kind == "inout":
                args.update(inSeconds=start, outSeconds=end)
            try:
                # undo_steps None: the host counts its own Premiere changes (clone/reframe, resize, each clip scale).
                # Auto Reframe analyses the footage, so it gets the same long timeout sequences.op_aspect_copy uses.
                r = ctx.change("nimbusDeliverableSequence", args, undo_steps=None, timeout=1800 if reframe == "auto" else 300)
            except SkillError as e:
                failed_jobs.append((j, str(e)))
                continue
            if not r.get("id") or (r.get("width"), r.get("height")) != (j["width"], j["height"]):
                failed_jobs.append((j, f"the copy came out {r.get('width')}x{r.get('height')}"))
                continue
            j["sequenceID"] = r["id"]
            j["copy"] = r
            copies[j["index"]] = r
            if r.get("problems"):
                j["warnings"].append("copy: " + "; ".join(r["problems"]))
                warnings.append(f"{j['label']} copy: " + "; ".join(r["problems"]))
            if r.get("method") in ("fill", "fit") and r.get("failed"):
                warnings.append(f"{len(r['failed'])} clip(s) kept their old scale in the {j['target']['ratio_label']} copy")
    runnable = [j for j in jobs if j not in [f[0] for f in failed_jobs]]
    if not runnable:
        raise SkillError("Nothing exported: " + "; ".join(f"{j['label']}: {why}" for j, why in failed_jobs))

    done: list[str] = []
    remembered: dict = {}
    queued_note = ""
    if mode == "ame":
        spec = {"startBatch": True, "jobs": [{"sequenceID": j["sequenceID"], "outputPath": j["path"], "presetPath": j["preset"]["path"],
                                              "range": kind, "removeOnDone": True} for j in runnable]}
        r = ctx.pp("nimbusExportBatch", {"specJson": json.dumps(spec)}, timeout=180)
        accepted = {q["index"]: q for q in r.get("queued", [])}
        for pos, j in enumerate(runnable):
            if pos in accepted:
                j["jobID"] = accepted[pos].get("jobID")
                remembered[j["path"]] = ex._remember({"path": j["path"], "mode": "ame", "key": "deliverable", "label": j["label"], "started": time.time(),
                              "est": j["est"], "seconds": end - start, "state": "queued", "last_size": None, "jobID": j["jobID"]})
                done.append(j["path"])
            else:
                why = next((f["error"] for f in r.get("failed", []) if f.get("index") == pos), "not queued")
                failed_jobs.append((j, why))
        if done and not r.get("started"):
            warnings.append("the jobs are queued but Media Encoder did not confirm the queue started: press Start in Media Encoder")
        if wait and done:
            for j in runnable:
                if j["path"] in done:
                    job = remembered[j["path"]]
                    ex._wait_for_ame(ctx, job, j["est"], j["label"])
                    job["state"] = "done"
                    q = _qc(j["path"])
                    if q:
                        warnings.append(f"QC {Path(j['path']).name}: {q}")
        queued_note = " It renders in Media Encoder in the background, so you can keep editing. Ask 'export status' to check."
    else:
        for j in runnable:
            s = {"mode": "direct", "outputPath": j["path"], "presetPath": j["preset"]["path"], "range": kind, "sequenceID": j["sequenceID"]}
            job = ex._remember({"path": j["path"], "mode": "direct", "key": "deliverable", "label": j["label"], "started": time.time(),
                                "est": j["est"], "seconds": end - start, "state": "running", "last_size": None})
            timeout = min(4 * 3600.0, max(300.0, (end - start) * 4 + 180))
            ctx.progress(f"Exporting {j['label']} ({len(done) + 1} of {len(runnable)})")
            try:
                r, _ = ex._watch(ctx, lambda s=s: ctx.pp("nimbusExportRun", {"specJson": json.dumps(s)}, timeout=timeout), j["path"], j["est"], j["label"])
            except SkillError as e:
                job["state"] = "failed"
                failed_jobs.append((j, str(e)))
                continue
            if not r.get("verified"):
                job["state"] = "failed"
                failed_jobs.append((j, "Premiere did not confirm the file"))
                continue
            job.update(state="done", last_size=r.get("bytes"))
            done.append(j["path"])
            q = _qc(j["path"])
            if q:
                warnings.append(f"QC {Path(j['path']).name}: {q}")

    verb = "Queued" if mode == "ame" else "Exported"
    lines = [f"{Path(j['path']).name} ({j['label']}, {j['width']}x{j['height']})" if j["kind"] == "video"
             else f"{Path(j['path']).name} ({j['label']})" for j in runnable if j["path"] in done]
    out = f"{verb} {len(done)} file{'s' if len(done) != 1 else ''} in {dest}: " + "; ".join(lines) + "."
    if mode == "ame":
        out += queued_note
    if copies:
        out += " New sequences: " + ", ".join(c["name"] for c in copies.values()) + f" (method: {', '.join(sorted({c['method'] for c in copies.values()}))})."
    if failed_jobs:
        out += " Not done: " + "; ".join(f"{j['label']}: {why}" for j, why in failed_jobs) + "."
    if warnings:
        out += " Heads-up: " + "; ".join(warnings) + "."
    return out


def single_vertical(ctx, scope="auto", mode="auto", filename=None, folder=None, wait=False, force=False) -> str:
    """export.py hands a vertical export on a horizontal sequence here instead of blocking."""
    return run_deliverables(ctx, ["shorts"], scope, mode, folder, wait, force, filename=filename)


# ================================================================ instant commands

_VERB = r"(?:export|render|deliver)"
_THIS = r"(?: this| it| the sequence| the video| the timeline)?"
_ITEM = (r"(?:you ?tube shorts?|yt shorts?|shorts?|insta(?:gram)? reels?|reels?|tik ?tok|insta(?:gram)? stor(?:y|ies)|stor(?:y|ies)"
         r"|insta(?:gram)? (?:square|portrait)|square|portrait|vertical|you ?tube|yt|16[:x]9|9[:x]16|1[:x]1|4[:x]5"
         r"|(?:also )?(?:an? )?(?:audio(?: only)?|wav|mp3)(?: version| file)?)")
_SEP = r"(?:\s*,\s*(?:and |plus )?|\s+and\s+|\s+plus\s+|\s*\+\s*|\s+and also\s+)"
_LIST = rf"{_ITEM}(?:{_SEP}{_ITEM})+"


@command("deliverables_list", rf"{_VERB}{_THIS}(?: (?:for|to|as|in))? (?P<what>{_LIST})(?: formats| versions)?", priority=5,
         examples=["export for youtube, reels and shorts", "export 16:9, 9:16, 1:1 and 4:5", "export youtube and also an audio only version",
                   "render for reels and tiktok"])
def deliverables_list(ctx, what=None):
    return run_deliverables(ctx, what or "")


@command("deliverables_all", rf"{_VERB}{_THIS}(?: (?:in|to|as|for))? all (?:the )?(?:formats|versions|sizes|platforms|ratios)",
         priority=5, examples=["export all formats", "render all versions"])
def deliverables_all(ctx):
    return run_deliverables(ctx, list(pf.ALL_FORMATS))


@command("deliverables_default", rf"{_VERB}{_THIS}(?: the| my)? deliverables?", priority=5,
         examples=["export deliverables", "render the deliverables"])
def deliverables_default(ctx):
    return run_deliverables(ctx, [])


@command("deliverables_square", rf"{_VERB}{_THIS}(?: (?:for|to|as|in))?(?: an?)? (?:insta(?:gram)? )?(?P<what>square|1[:x]1|4[:x]5|portrait)(?: version| video| format)?",
         priority=5, examples=["export square", "export as 1:1", "export for instagram portrait", "export 4:5"])
def deliverables_square(ctx, what="square"):
    return run_deliverables(ctx, pf.parse_list(what))


# ================================================================ tool for the AI

@tool("export_deliverables",
      "Export several versions of the active sequence in one go: platforms like youtube (1920x1080), shorts/reels/tiktok/story "
      "(1080x1920), square (1080x1080), portrait45 (1080x1350), plus an audio-only file. A sequence of a different shape is "
      "copied and reframed to the right size first (never blocks). All jobs are queued in Media Encoder and started once; "
      "files are named {project}_{sequence}_{ratio}_{date} and never overwritten.",
      {"platforms": "comma list or phrase: youtube, shorts, reels, tiktok, story, square, portrait45, audio, or 'all'; empty = your default list",
       "scope": "auto | all | inout", "mode": "auto | ame | direct", "folder": "optional output folder",
       "reframe": "auto (Premiere auto reframe when present) | fill (scale to cover) | fit",
       "template": "optional name template using {project} {sequence} {ratio} {date} {platform}",
       "wait": "true to wait for Media Encoder to finish", "force": "true to export despite blockers"},
      keywords=["deliverables", "batch export", "multiple formats", "reels", "shorts", "square", "4:5", "9:16", "vertical", "audio only version"])
def export_deliverables(ctx, platforms=None, scope="auto", mode="auto", folder=None, reframe=None, template=None, wait=False, force=False):
    keys = pf.parse_list(platforms) if platforms else []
    if platforms and not keys:
        raise SkillError(f"I do not know those platforms: {platforms!r}")
    return run_deliverables(ctx, keys, scope, mode, folder, ex._truthy(wait), ex._truthy(force), reframe, template)
