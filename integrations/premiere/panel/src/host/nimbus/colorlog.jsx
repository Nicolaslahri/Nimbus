// Nimbus colorlog skill (editing/colorlog.py): read and set the Lumetri Color pieces that log and selective-colour
// work needs: white balance (Temperature, Tint) and the two LUT slots (Basic Correction > Input LUT, Creative > Look).
// ES3 ExtendScript. One bridge call does a whole operation and reads every value back, so Python only claims what
// Premiere really holds. Lumetri lookup ideas adapted from ayushozha/AdobePremiereProMCP (MIT).

var NIMBUS_CL_MATCH = "AE.ADBE Lumetri";

function _nimbusClParse(json) {
    try { return JSON.parse(String(json || "[]")); } catch (e) { return null; }
}

// Find a VIDEO clip by track and clip index and make sure it is still the clip Python meant (name and start).
function _nimbusClClip(op) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return { error: "No active sequence" };
    var t = Number(op.t), c = Number(op.c);
    if (!(t >= 0) || t >= seq.videoTracks.numTracks) return { error: "Video track V" + (t + 1) + " does not exist" };
    var tr = seq.videoTracks[t];
    if (!(c >= 0) || c >= tr.clips.numItems) return { error: "Clip " + c + " is not on V" + (t + 1) };
    var clip = tr.clips[c];
    if (op.name !== undefined && op.name !== null && String(clip.name) !== String(op.name)) {
        return { error: "The timeline changed: V" + (t + 1) + " clip " + c + " is now " + clip.name };
    }
    if (op.start !== undefined && op.start !== null && Math.abs(_nimbusSecs(clip.start) - Number(op.start)) > 0.05) {
        return { error: "The timeline changed: " + clip.name + " moved" };
    }
    return { seq: seq, track: tr, clip: clip, t: t, c: c };
}

function _nimbusClIsLumetri(comp) {
    var mn = String(_nimbusTry(function () { return comp.matchName; }, ""));
    var dn = String(_nimbusTry(function () { return comp.displayName; }, ""));
    return mn === NIMBUS_CL_MATCH || mn === "AdjustmentLumetriEffect" || dn === "Lumetri Color";
}

// The first Lumetri Color component on a clip, or null.
function _nimbusClFind(clip) {
    var comps = _nimbusTry(function () { return clip.components; }, null);
    if (!comps) return null;
    for (var i = 0; i < comps.numItems; i++) {
        if (_nimbusClIsLumetri(comps[i])) return comps[i];
    }
    return null;
}

// Add Lumetri Color through the QE DOM (the only way to add effects). The QE item is found by start time because
// QE indexes can include gaps; falls back to the same index.
function _nimbusClAdd(r) {
    try {
        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        if (!qeSeq) return false;
        var qeTrack = qeSeq.getVideoTrackAt(r.t);
        if (!qeTrack) return false;
        var want = _nimbusSecs(r.clip.start);
        var item = null;
        for (var i = 0; i < qeTrack.numItems; i++) {
            var it = _nimbusTry(function () { return qeTrack.getItemAt(i); }, null);
            if (!it) continue;
            var secs = _nimbusTry(function () { return Number(it.start.secs); }, -1);
            if (secs >= 0 && Math.abs(secs - want) < 0.05) { item = it; break; }
        }
        if (!item) item = qeTrack.getItemAt(r.c);
        if (!item) return false;
        var fx = qe.project.getVideoEffectByName("Lumetri Color");
        if (!fx) return false;
        item.addVideoEffect(fx);
        return true;
    } catch (e) { return false; }
}

// First property whose display name equals one of names (case-insensitive). The first match is the Basic
// Correction one: later copies of "Temperature"/"Tint" belong to the Secondary and Color Wheels sections.
function _nimbusClProp(comp, names) {
    var n = Number(_nimbusTry(function () { return comp.properties.numItems; }, 0));
    for (var i = 0; i < n; i++) {
        var p = comp.properties[i];
        var dn = String(_nimbusTry(function () { return p.displayName; }, "")).toLowerCase();
        for (var k = 0; k < names.length; k++) {
            if (dn === names[k]) return p;
        }
    }
    return null;
}

var NIMBUS_CL_SLOTS = { input: ["input lut", "lut"], look: ["look", "creative look"] };

function _nimbusClVal(p) {
    if (!p) return null;
    try { var v = p.getValue(); return (v === undefined) ? null : v; } catch (e) { return null; }
}

function _nimbusClBase(path) {
    var s = String(path || "").replace(/\\/g, "/");
    var i = s.lastIndexOf("/");
    return (i >= 0 ? s.substring(i + 1) : s).toLowerCase();
}

// What the LUT property shows, as text (Premiere may hold a path, a file name, or a list index).
function _nimbusClText(v) {
    if (v === null || v === undefined) return "";
    return String(v);
}

// Read white balance and both LUT slots for each clip {t,c,name,start}.
function nimbusColorlogRead(clipsJson) {
    var ops = _nimbusClParse(clipsJson);
    if (!ops) return _err("Invalid clip list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var r = _nimbusClClip(ops[i]);
        if (r.error) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: r.error }); continue; }
        var comp = _nimbusClFind(r.clip);
        var row = { t: r.t, c: r.c, ok: true, name: String(r.clip.name), hasLumetri: !!comp };
        if (comp) {
            var tp = _nimbusClProp(comp, ["temperature"]), np = _nimbusClProp(comp, ["tint"]);
            var ip = _nimbusClProp(comp, NIMBUS_CL_SLOTS.input), lp = _nimbusClProp(comp, NIMBUS_CL_SLOTS.look);
            row.temperature = _nimbusClVal(tp);
            row.tint = _nimbusClVal(np);
            row.inputLut = _nimbusClText(_nimbusClVal(ip));
            row.look = _nimbusClText(_nimbusClVal(lp));
            row.hasInputSlot = !!ip;
            row.hasLookSlot = !!lp;
        }
        rows.push(row);
    }
    return _ok({ results: rows });
}

// Set a number and read it back.
function _nimbusClSetNum(p, want) {
    var before = _nimbusClVal(p);
    try { p.setValue(want, true); } catch (e) { return { ok: false, before: before, error: e.message || String(e) }; }
    var after = _nimbusClVal(p);
    var good = typeof after === "number" && Math.abs(after - want) <= 0.01 + Math.abs(want) * 0.001;
    return { ok: good, before: before, after: after };
}

// Point a LUT slot at a file, then read it back. verified is true only when the property now names the file.
function _nimbusClSetLut(comp, slot, path) {
    var p = _nimbusClProp(comp, NIMBUS_CL_SLOTS[slot] || []);
    if (!p) return { ok: false, error: "this Lumetri Color has no " + (slot === "look" ? "Look" : "Input LUT") + " control" };
    var before = _nimbusClText(_nimbusClVal(p));
    var err = "";
    try { p.setValue(String(path), true); } catch (e) { err = e.message || String(e); }
    var after = _nimbusClText(_nimbusClVal(p));
    var base = _nimbusClBase(path);
    var baseNoExt = base.replace(/\.[a-z0-9]+$/, "");
    var low = after.toLowerCase().replace(/\\/g, "/");
    var good = after !== "" && (low.lastIndexOf(baseNoExt) >= 0 || low === String(path).toLowerCase().replace(/\\/g, "/"));
    var out = { ok: good, before: before, after: after };
    if (!good) out.error = err || "Premiere did not take the LUT path from a script";
    return out;
}

// For each op {t,c,name,start, temperature?, tint?, lut?: {slot: "input"|"look", path}} make sure the clip has
// Lumetri Color, set what was asked and read it back.
function nimbusColorlogApply(opsJson) {
    var ops = _nimbusClParse(opsJson);
    if (!ops) return _err("Invalid operation list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var r = _nimbusClClip(op);
        if (r.error) { rows.push({ t: op.t, c: op.c, ok: false, error: r.error }); continue; }
        var row = { t: r.t, c: r.c, ok: true, name: String(r.clip.name), added: false, steps: 0 };
        var comp = _nimbusClFind(r.clip);
        if (!comp) {
            if (_nimbusClAdd(r)) { comp = _nimbusClFind(r.clip); row.added = !!comp; }
            if (!comp) { row.ok = false; row.error = "could not add Lumetri Color to this clip"; rows.push(row); continue; }
            row.steps += 1;
        }
        if (op.temperature !== undefined && op.temperature !== null) {
            var tp = _nimbusClProp(comp, ["temperature"]);
            if (!tp) { row.ok = false; row.tempError = "no Temperature control"; }
            else {
                var tr = _nimbusClSetNum(tp, Number(op.temperature));
                row.tempBefore = tr.before; row.tempAfter = tr.after; row.tempVerified = tr.ok;
                if (tr.ok) row.steps += 1; else { row.ok = false; row.tempError = tr.error || "Premiere kept a different value"; }
            }
        }
        if (op.tint !== undefined && op.tint !== null) {
            var np = _nimbusClProp(comp, ["tint"]);
            if (!np) { row.ok = false; row.tintError = "no Tint control"; }
            else {
                var nr = _nimbusClSetNum(np, Number(op.tint));
                row.tintBefore = nr.before; row.tintAfter = nr.after; row.tintVerified = nr.ok;
                if (nr.ok) row.steps += 1; else { row.ok = false; row.tintError = nr.error || "Premiere kept a different value"; }
            }
        }
        if (op.lut && op.lut.path) {
            var lr = _nimbusClSetLut(comp, op.lut.slot === "look" ? "look" : "input", op.lut.path);
            row.lutSlot = op.lut.slot === "look" ? "look" : "input";
            row.lutVerified = lr.ok; row.lutBefore = lr.before; row.lutAfter = lr.after;
            if (lr.ok) row.steps += 1; else { row.ok = false; row.lutError = lr.error; }
        }
        rows.push(row);
    }
    return _ok({ results: rows });
}
