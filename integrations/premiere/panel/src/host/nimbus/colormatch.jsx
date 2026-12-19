// Nimbus colormatch skill (editing/colormatch.py): put a per-clip .cube LUT on each clip's Lumetri "Input LUT",
// scan which clips carry one of our LUTs, clear them, and duplicate the sequence to work on a copy.
// ES3 ExtendScript. Relies on premiere.jsx (_ok, _err, _mcp* sequence helpers) and 00_core.jsx (_nimbusTry, _nimbusSecs).
// Every change is read back; results say verified:true/false per clip.
// The Lumetri Input LUT layout (path string two slots after "Basic Correction", menu four slots after, path must end
// in a separator) follows hetpatel-11/adobe_premiere_pro_mcp (MIT), which verified it on Premiere 23.4+.

var NIMBUS_CM_PREFIX = "nimbus_cm_";   // every LUT file Nimbus writes starts with this, so we never touch the user's own LUTs

function _nimbusCmHas(s, part) { return String(s).split(part).length > 1; }

function _nimbusCmParse(json) {
    try { return JSON.parse(String(json || "[]")); } catch (e) { return null; }
}

function _nimbusCmSep() {
    var win = false;
    try { win = _nimbusCmHas($.os, "Windows"); } catch (e) { win = false; }
    return win ? "\\" : "/";
}

function _nimbusCmTrimSep(p) {
    var s = String(p);
    while (s.length > 1 && (s.charAt(s.length - 1) === "/" || s.charAt(s.length - 1) === "\\")) s = s.substring(0, s.length - 1);
    return s;
}

// A VIDEO clip by track and index, checked against the name and start Python saw (the timeline may have moved).
function _nimbusCmClip(op) {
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
    return { seq: seq, clip: clip, t: t, c: c };
}

function _nimbusCmLumetri(clip) {
    var comps = _nimbusTry(function () { return clip.components; }, null);
    if (!comps) return null;
    for (var i = 0; i < comps.numItems; i++) {
        var mn = String(_nimbusTry(function () { return comps[i].matchName; }, ""));
        var dn = String(_nimbusTry(function () { return comps[i].displayName; }, ""));
        if (mn === "AE.ADBE Lumetri" || dn === "Lumetri Color") return comps[i];
    }
    return null;
}

// Add Lumetri Color through the QE DOM (the only way to add an effect). The QE item is matched by start time.
function _nimbusCmAddLumetri(r) {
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

// Index of the "Basic Correction" header in a Lumetri component, or -1.
function _nimbusCmBasic(comp) {
    for (var i = 0; i < comp.properties.numItems; i++) {
        if (String(comp.properties[i].displayName) === "Basic Correction") return i;
    }
    return -1;
}

// Read where this Premiere keeps the Input LUT: {basic, ok, path, menu} (path "" when none).
function _nimbusCmRead(comp) {
    var basic = _nimbusCmBasic(comp);
    if (basic < 0 || basic + 4 >= comp.properties.numItems) return { ok: false, basic: basic, error: "Lumetri Color has no Input LUT slot in this Premiere" };
    if (String(comp.properties[basic + 4].displayName) !== "Input LUT") return { ok: false, basic: basic, error: "Lumetri Input LUT is not where this Premiere keeps it" };
    var path = "", menu = 0;
    try { path = String(comp.properties[basic + 2].getValue() || ""); } catch (e1) { path = ""; }
    try { menu = Number(comp.properties[basic + 4].getValue()); } catch (e2) { menu = 0; }
    return { ok: true, basic: basic, path: path, menu: menu };
}

// Select a custom .cube as the Input LUT and read it back.
function _nimbusCmSetLut(comp, filePath) {
    var cur = _nimbusCmRead(comp);
    if (!cur.ok) return { ok: false, error: cur.error };
    var basic = cur.basic;
    var cleaned = _nimbusCmTrimSep(filePath);
    var f = new File(cleaned);
    if (!f.exists) return { ok: false, error: "LUT file not found: " + cleaned };
    var stored = cleaned + _nimbusCmSep();
    try { comp.properties[basic + 1].setValue(1, true); }
    catch (e1) { return { ok: false, error: "Could not enable Lumetri Basic Correction: " + e1 }; }
    try { comp.properties[basic + 2].setValue(stored, true); }
    catch (e2) { return { ok: false, error: "Could not set the LUT path: " + e2 }; }
    try { comp.properties[basic + 4].setValue(1, true); }
    catch (e3) { return { ok: false, error: "Could not select the custom Input LUT: " + e3 }; }
    var after = _nimbusCmRead(comp);
    var ok = after.ok && _nimbusCmTrimSep(after.path) === cleaned && after.menu === 1;
    var out = { ok: ok, path: after.path, menu: after.menu, previous: cur.path, previousMenu: cur.menu };
    if (!ok) out.error = after.path ? "Premiere did not keep the LUT" : "Premiere did not keep the LUT path";
    return out;
}

// Duplicate the active sequence, name the copy, open it. The original stays untouched and keeps its place in the project.
function nimbusColormatchDuplicate(newName) {
    if (!app.project) return _err("No project is open");
    var src = app.project.activeSequence;
    if (!src) return _err("No active sequence");
    var srcID = String(src.sequenceID || "");
    var before = _mcpCaptureSequenceIds();
    var beforeCount = app.project.sequences.numSequences;
    var res;
    try { res = src.clone(); } catch (e) { return _err("Premiere could not duplicate the sequence: " + e.message); }
    if (res === false) return _err("Premiere refused to duplicate the sequence");
    if (app.project.sequences.numSequences !== beforeCount + 1) return _err("Duplicate did not add exactly one sequence");
    var copy = null;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var id = String(app.project.sequences[i].sequenceID || "");
        if (id && !before[id]) { copy = app.project.sequences[i]; break; }
    }
    if (!copy || String(copy.sequenceID || "") === srcID) return _err("Could not find the duplicated sequence");
    var problems = [];
    newName = String(newName || "");
    if (newName) {
        // Keep the name unique among the other sequences (add " 2", " 3", ...).
        var taken = {};
        for (var k = 0; k < app.project.sequences.numSequences; k++) {
            var other = app.project.sequences[k];
            if (String(other.sequenceID || "") !== String(copy.sequenceID || "")) taken[String(other.name || "")] = true;
        }
        var unique = newName, n = 2;
        while (taken[unique]) { unique = newName + " " + n; n++; }
        try { copy.name = unique; } catch (e2) { problems.push("rename refused"); }
        if (String(copy.name || "") !== unique) problems.push("name not applied");
    }
    var act = _mcpActivateSequenceAndVerify(copy);
    if (act.error) problems.push(act.error);
    var now = app.project.activeSequence;
    var openNow = !!now && String(now.sequenceID || "") === String(copy.sequenceID || "");
    if (!openNow) problems.push("the copy is not the open sequence");
    return _ok({ id: String(copy.sequenceID || ""), name: String(copy.name || ""), sourceId: srcID, sourceName: String(src.name || ""),
        problems: problems, verified: problems.length === 0 });
}

// Put one LUT on each listed clip. ops: [{t, c, name, start, lut}]. One row back per clip, never throws.
function nimbusColormatchApply(opsJson) {
    var ops = _nimbusCmParse(opsJson);
    if (!ops) return _err("Invalid list of clips");
    var results = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var row = { t: op.t, c: op.c, name: op.name, ok: false, verified: false };
        try {
            var r = _nimbusCmClip(op);
            if (r.error) { row.error = r.error; results.push(row); continue; }
            var comp = _nimbusCmLumetri(r.clip);
            if (!comp) {
                if (!_nimbusCmAddLumetri(r)) { row.error = "Could not add Lumetri Color to " + r.clip.name; results.push(row); continue; }
                row.added = true;
                comp = _nimbusCmLumetri(r.clip);
                if (!comp) { row.error = "Lumetri Color did not appear on " + r.clip.name; results.push(row); continue; }
            }
            var s = _nimbusCmSetLut(comp, op.lut);
            row.ok = !!s.ok; row.verified = !!s.ok;
            row.path = s.path; row.menu = s.menu;
            // Name a LUT we replaced, unless it is one of ours (a re-run) or empty.
            if (s.previous && !_nimbusCmHas(s.previous, NIMBUS_CM_PREFIX)) row.replaced = s.previous;
            if (s.error) row.error = s.error;
        } catch (e) { row.error = "Failed: " + (e.message || e); }
        results.push(row);
    }
    return _ok({ results: results });
}

// Every video clip with its Input LUT state, one round trip: {t, c, name, start, end, hasLumetri, lut, ours}.
function nimbusColormatchScan() {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var clips = [];
    for (var t = 0; t < seq.videoTracks.numTracks; t++) {
        var tr = seq.videoTracks[t];
        for (var c = 0; c < tr.clips.numItems; c++) {
            var clip = tr.clips[c];
            var comp = _nimbusCmLumetri(clip);
            var lut = "", menu = 0, readable = false;
            if (comp) {
                var cur = _nimbusCmRead(comp);
                if (cur.ok) { readable = true; menu = cur.menu; lut = cur.menu === 1 ? cur.path : ""; }
            }
            clips.push({ t: t, c: c, name: String(clip.name), start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end),
                hasLumetri: !!comp, readable: readable, lut: lut, menu: menu,
                ours: lut !== "" && _nimbusCmHas(lut, NIMBUS_CM_PREFIX) });
        }
    }
    return _ok({ sequence: String(seq.name), clips: clips });
}

// Switch the Input LUT off on listed clips, only where it is one of ours (ops: [{t, c, name, start}]).
function nimbusColormatchClear(opsJson) {
    var ops = _nimbusCmParse(opsJson);
    if (!ops) return _err("Invalid list of clips");
    var results = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var row = { t: op.t, c: op.c, name: op.name, ok: false, verified: false };
        try {
            var r = _nimbusCmClip(op);
            if (r.error) { row.error = r.error; results.push(row); continue; }
            var comp = _nimbusCmLumetri(r.clip);
            if (!comp) { row.ok = true; row.verified = true; row.skipped = "no Lumetri"; results.push(row); continue; }
            var cur = _nimbusCmRead(comp);
            if (!cur.ok) { row.error = cur.error; results.push(row); continue; }
            if (cur.menu !== 1 || !_nimbusCmHas(cur.path, NIMBUS_CM_PREFIX)) {
                row.ok = true; row.verified = true; row.skipped = "not a Nimbus match"; results.push(row); continue;
            }
            comp.properties[cur.basic + 4].setValue(0, true);
            try { comp.properties[cur.basic + 2].setValue("", true); } catch (e1) { /* the menu is what matters */ }
            var after = _nimbusCmRead(comp);
            row.ok = after.ok && after.menu === 0; row.verified = row.ok;
            if (!row.ok) row.error = "Premiere kept the LUT switched on";
        } catch (e) { row.error = "Failed: " + (e.message || e); }
        results.push(row);
    }
    return _ok({ results: results });
}
