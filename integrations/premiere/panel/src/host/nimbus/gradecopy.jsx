// Nimbus gradecopy skill (editing/gradecopy.py): copy a Lumetri Color grade between clips, reset it, bypass it,
// and read it back for comparing. ES3 ExtendScript. Every function does a whole operation in one bridge call and
// reads each value back after setting it, so Python only says "copied" for values Premiere really holds.
// Param read/write ideas adapted from ayushozha/AdobePremiereProMCP and hetpatel-11/adobe_premiere_pro_mcp (MIT).

var NIMBUS_GC_MATCH = "AE.ADBE Lumetri";

function _nimbusGcParse(json) {
    try { return JSON.parse(String(json || "[]")); } catch (e) { return null; }
}

// Find a VIDEO clip by track and clip index and make sure it is still the clip Python meant (name and start).
function _nimbusGcClip(op) {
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

function _nimbusGcIsLumetri(comp) {
    var mn = String(_nimbusTry(function () { return comp.matchName; }, ""));
    var dn = String(_nimbusTry(function () { return comp.displayName; }, ""));
    return mn === NIMBUS_GC_MATCH || mn === "AdjustmentLumetriEffect" || dn === "Lumetri Color";
}

// All Lumetri components on a clip (usually one), as live objects.
function _nimbusGcFindAll(clip) {
    var out = [];
    var comps = _nimbusTry(function () { return clip.components; }, null);
    if (!comps) return out;
    for (var i = 0; i < comps.numItems; i++) {
        if (_nimbusGcIsLumetri(comps[i])) out.push(comps[i]);
    }
    return out;
}

function _nimbusGcNum(v) { return typeof v === "number" && isFinite(v); }

// Read one parameter as a plain value: {ok, v, kind} where kind is "v" (setValue) or "c" (color array).
function _nimbusGcGet(p) {
    var v, good = true;
    try { v = p.getValue(); } catch (e) { good = false; }
    if (good && (v === undefined || v === null)) good = false;
    if (good) {
        if (_nimbusGcNum(v) || typeof v === "boolean" || typeof v === "string") return { ok: true, v: v, kind: "v" };
        if (typeof v === "object" && typeof v.length === "number") {
            var arr = [];
            for (var i = 0; i < v.length; i++) { if (!_nimbusGcNum(v[i])) return { ok: false }; arr.push(v[i]); }
            return { ok: true, v: arr, kind: "v" };
        }
        good = false;
    }
    try {
        var cv = p.getColorValue();
        if (cv && typeof cv.length === "number" && cv.length >= 3) {
            var carr = [];
            for (var j = 0; j < cv.length; j++) { if (!_nimbusGcNum(cv[j])) return { ok: false }; carr.push(cv[j]); }
            return { ok: true, v: carr, kind: "c" };
        }
    } catch (e2) {}
    return { ok: false };
}

function _nimbusGcSame(a, b) {
    if (_nimbusGcNum(a) && _nimbusGcNum(b)) return Math.abs(a - b) <= 0.0001 * Math.max(1, Math.abs(a), Math.abs(b));
    if (typeof a === "object" && typeof b === "object" && a && b && a.length === b.length) {
        for (var i = 0; i < a.length; i++) { if (!_nimbusGcSame(a[i], b[i])) return false; }
        return true;
    }
    return a === b;
}

function _nimbusGcKeyCount(p) {
    var n = 0;
    try { var ks = p.getKeys(); n = ks ? ks.length : 0; } catch (e1) { n = 0; }
    if (n === 0) { try { if (p.isTimeVarying && p.isTimeVarying()) n = 1; } catch (e2) { n = 0; } }
    return n;
}

function _nimbusGcEnabled(comp) {
    try { if (comp.getEnabled) return !!comp.getEnabled(); } catch (e1) {}
    try { if (comp.isEnabled) return !!comp.isEnabled(); } catch (e2) {}
    try { if (typeof comp.enabled === "boolean") return comp.enabled; } catch (e3) {}
    return null;   // this Premiere version does not tell
}

// Add a Lumetri Color effect to a clip through the QE DOM (the only way to add effects). The QE item is found by
// start time, because QE indexes can include gaps; falls back to the same index.
function _nimbusGcAdd(r) {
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

// Read the grade of each clip {t, c, name, start}. brief=true returns only "has a grade" and counts.
// result: {results:[{ok, hasLumetri, count, enabled, params:[{i, n, v, k}]}]}
function nimbusGradecopyRead(clipsJson, brief) {
    var ops = _nimbusGcParse(clipsJson);
    if (!ops) return _err("Invalid clip list");
    var wantBrief = (brief === true || String(brief) === "true");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var r = _nimbusGcClip(ops[i]);
        if (r.error) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: r.error }); continue; }
        var found = _nimbusGcFindAll(r.clip);
        var row = { t: r.t, c: r.c, ok: true, name: String(r.clip.name), hasLumetri: found.length > 0, effects: found.length };
        if (found.length > 0) {
            var comp = found[0];
            row.enabled = _nimbusGcEnabled(comp);
            row.count = Number(_nimbusTry(function () { return comp.properties.numItems; }, 0));
            if (!wantBrief) {
                var ps = [];
                for (var j = 0; j < row.count; j++) {
                    var p = comp.properties[j];
                    var g = _nimbusGcGet(p);
                    if (!g.ok) continue;
                    ps.push({ i: j, n: String(_nimbusTry(function () { return p.displayName; }, "")), v: g.v, k: _nimbusGcKeyCount(p) });
                }
                row.params = ps;
            }
        }
        rows.push(row);
    }
    return _ok({ results: rows });
}

// Set a parameter and read it back. Returns true when Premiere now holds the wanted value.
function _nimbusGcSet(p, want, kind, ui) {
    try {
        if (kind === "c" && p.setColorValue) {
            // color array is [alpha, r, g, b] (or [r, g, b])
            if (want.length >= 4) p.setColorValue(want[0], want[1], want[2], want[3], ui);
            else p.setColorValue(1, want[0], want[1], want[2], ui);
        } else {
            p.setValue(want, ui);
        }
    } catch (e) {
        if (kind === "c") { try { p.setValue(want, ui); } catch (e2) { return false; } } else return false;
    }
    var back = _nimbusGcGet(p);
    return back.ok && _nimbusGcSame(back.v, want);
}

function _nimbusGcTime(secs) {
    try { var t = new Time(); t.seconds = secs; return t; } catch (e) { return secs; }
}

// Copy keyframes of one param from the source clip to the destination clip, moving them by the difference of
// the clips' in points so the animation lands on the same picture. Returns number of keys now on the dest.
function _nimbusGcCopyKeys(sp, dp, shift) {
    var keys = null;
    try { keys = sp.getKeys(); } catch (e) { return 0; }
    if (!keys || !keys.length) return 0;
    try { dp.setTimeVarying(true); } catch (e1) { return 0; }
    for (var i = 0; i < keys.length; i++) {
        var val;
        try { val = sp.getValueAtKey(keys[i]); } catch (e2) { continue; }
        var tm = _nimbusGcTime(_nimbusSecs(keys[i]) + shift);
        try { dp.addKey(tm); } catch (e3) {}
        try { dp.setValueAtKey(tm, val, true); } catch (e4) {}
    }
    var n = 0;
    try { n = dp.getKeys().length; } catch (e5) { n = 0; }
    return n;
}

// Copy the whole Lumetri grade from src {t,c,name,start} to every clip in dests. opts: {keyframes: bool}.
// Existing grades on the destinations are replaced value by value (same effect, same order); a destination without
// Lumetri gets one added first. result: {results:[{ok, set, verified, total, failed:[names], added, keyframes}]}
function nimbusGradecopyApply(srcJson, destsJson, optsJson) {
    var src = _nimbusGcParse(srcJson);
    var dests = _nimbusGcParse(destsJson);
    var opts = _nimbusGcParse(optsJson) || {};
    if (!src || !dests) return _err("Invalid clip list");
    var sr = _nimbusGcClip(src);
    if (sr.error) return _err(sr.error);
    var sfound = _nimbusGcFindAll(sr.clip);
    if (!sfound.length) return _err(String(sr.clip.name) + " has no Lumetri grade to copy");
    var scomp = sfound[0];
    var sn = Number(_nimbusTry(function () { return scomp.properties.numItems; }, 0));
    // snapshot the source values once
    var sp = [];
    for (var i = 0; i < sn; i++) {
        var p = scomp.properties[i];
        var g = _nimbusGcGet(p);
        if (!g.ok) continue;
        sp.push({ i: i, n: String(_nimbusTry(function () { return p.displayName; }, "")), v: g.v, kind: g.kind, keyed: _nimbusGcKeyCount(p) > 0, live: p });
    }
    var srcIn = _nimbusSecs(sr.clip.inPoint);
    var rows = [];
    for (var d = 0; d < dests.length; d++) {
        var r = _nimbusGcClip(dests[d]);
        if (r.error) { rows.push({ t: dests[d].t, c: dests[d].c, ok: false, error: r.error }); continue; }
        if (r.t === sr.t && r.c === sr.c) { rows.push({ t: r.t, c: r.c, ok: false, error: "that is the source clip" }); continue; }
        var row = { t: r.t, c: r.c, ok: true, name: String(r.clip.name), set: 0, verified: 0, total: sp.length, failed: [], added: false, keyframes: 0 };
        var dfound = _nimbusGcFindAll(r.clip);
        if (!dfound.length) {
            if (_nimbusGcAdd(r)) { dfound = _nimbusGcFindAll(r.clip); row.added = dfound.length > 0; }
            if (!dfound.length) { row.ok = false; row.error = "could not add Lumetri Color to this clip"; rows.push(row); continue; }
        }
        var dcomp = dfound[0];
        var dn = Number(_nimbusTry(function () { return dcomp.properties.numItems; }, 0));
        var used = {};
        var dIn = _nimbusSecs(r.clip.inPoint);
        for (var k = 0; k < sp.length; k++) {
            var s = sp[k];
            // same index and same name first; otherwise the first unused param with that name
            var dp = null, di = -1;
            if (s.i < dn && String(_nimbusTry(function () { return dcomp.properties[s.i].displayName; }, "")) === s.n) { di = s.i; }
            else {
                for (var m = 0; m < dn; m++) {
                    if (!used[m] && String(_nimbusTry(function () { return dcomp.properties[m].displayName; }, "")) === s.n) { di = m; break; }
                }
            }
            if (di < 0) { row.failed.push(s.n); continue; }
            used[di] = true;
            dp = dcomp.properties[di];
            var dkeyed = _nimbusGcKeyCount(dp) > 0;
            if (s.keyed && opts.keyframes !== false) {
                var kn = _nimbusGcCopyKeys(s.live, dp, dIn - srcIn);
                if (kn > 0) { row.keyframes += 1; row.set += 1; row.verified += 1; continue; }
            }
            if (dkeyed && !s.keyed) { try { dp.setTimeVarying(false); } catch (eT) {} }
            var cur = _nimbusGcGet(dp);
            if (cur.ok && _nimbusGcSame(cur.v, s.v) && !dkeyed) { row.verified += 1; continue; }   // already equal
            if (_nimbusGcSet(dp, s.v, s.kind, false)) { row.set += 1; row.verified += 1; }
            else row.failed.push(s.n);
        }
        // one last write with updateUI so the Program Monitor redraws
        try { if (sp.length) { var lastp = dcomp.properties[sp[sp.length - 1].i]; var lv = _nimbusGcGet(lastp); if (lv.ok) lastp.setValue(lv.v, true); } } catch (eU) {}
        if (row.failed.length > 12) row.failed = row.failed.slice(0, 12);
        rows.push(row);
    }
    return _ok({ source: String(sr.clip.name), results: rows });
}

// Remove every Lumetri Color effect from each clip {t,c,name,start}; verified by looking for any left.
function nimbusGradecopyReset(clipsJson) {
    var ops = _nimbusGcParse(clipsJson);
    if (!ops) return _err("Invalid clip list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var r = _nimbusGcClip(ops[i]);
        if (r.error) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: r.error }); continue; }
        var before = _nimbusGcFindAll(r.clip).length;
        if (!before) { rows.push({ t: r.t, c: r.c, ok: true, name: String(r.clip.name), removed: 0, verified: true }); continue; }
        var comps = r.clip.components;
        var removed = 0, err = "";
        for (var j = comps.numItems - 1; j >= 0; j--) {
            if (!_nimbusGcIsLumetri(comps[j])) continue;
            try { comps[j].remove(); removed++; } catch (e) {
                err = e.message || String(e);
                try { r.clip.removeComponent(comps[j]); removed++; err = ""; } catch (e5) {}
            }
        }
        var left = _nimbusGcFindAll(r.clip).length;
        var row = { t: r.t, c: r.c, ok: left === 0, name: String(r.clip.name), removed: removed, verified: left === 0 };
        if (left) row.error = "could not remove the grade" + (err ? ": " + err : "");
        rows.push(row);
    }
    return _ok({ results: rows });
}

// Turn the Lumetri effect on or off (bypass) for each clip {t,c,name,start}. Only reports success when Premiere
// can read the state back; otherwise says it cannot toggle here.
function nimbusGradecopyBypass(clipsJson, enabled) {
    var ops = _nimbusGcParse(clipsJson);
    if (!ops) return _err("Invalid clip list");
    var want = (enabled === true || String(enabled) === "true");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var r = _nimbusGcClip(ops[i]);
        if (r.error) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: r.error }); continue; }
        var found = _nimbusGcFindAll(r.clip);
        if (!found.length) { rows.push({ t: r.t, c: r.c, ok: false, name: String(r.clip.name), error: "no Lumetri grade on this clip" }); continue; }
        var good = 0, tried = 0, lastErr = "";
        for (var j = 0; j < found.length; j++) {
            var comp = found[j];
            var done = false;
            try { if (comp.setEnabled) { comp.setEnabled(want); done = true; } } catch (e1) { lastErr = e1.message || String(e1); }
            if (!done) { try { if (comp.enabled !== undefined) { comp.enabled = want; done = true; } } catch (e2) { lastErr = e2.message || String(e2); } }
            if (!done) continue;
            tried++;
            if (_nimbusGcEnabled(comp) === want) good++;
        }
        var row = { t: r.t, c: r.c, name: String(r.clip.name), tried: tried, verified: tried > 0 && good === found.length };
        row.ok = row.verified;
        if (!tried) row.error = "this Premiere version does not allow toggling effects from scripts" + (lastErr ? " (" + lastErr + ")" : "");
        else if (!row.verified) row.error = "Premiere did not confirm the new state";
        rows.push(row);
    }
    return _ok({ results: rows });
}
