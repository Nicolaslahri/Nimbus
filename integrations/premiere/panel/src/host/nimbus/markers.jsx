// Nimbus markers skill (editing/markers.py): list, add, edit and delete sequence markers, one bridge call each.
// Each function takes one argument, paramsJson: the bridge hands it the whole args object as JSON text.
// ES3 ExtendScript (no let/const/arrows). Needs _ok/_err/_timeToSeconds/_secondsToTime from premiere.jsx and _nimbusTry from 00_core.jsx.
// Colour indexes (Premiere): 0 green, 1 red, 2 purple, 3 orange, 4 yellow, 5 white, 6 blue, 7 cyan.

// Marker kinds -> the Premiere method that switches a marker to that kind.
function _nimbusMarkersTypeMethod(kind) {
    var table = { comment: "setTypeAsComment", chapter: "setTypeAsChapter", segmentation: "setTypeAsSegmentation",
                  weblink: "setTypeAsWebLink", cue: "setTypeAsCuePoint" };
    return table[kind] || "";
}

// Premiere reports types like "Comment", "Chapter", "FLVCuePoint", "WebLink", "Segmentation".
function _nimbusMarkersKindOf(m) {
    var t = String(_nimbusTry(function () { return m.type; }, "")).toLowerCase();
    if (t === "") return "";
    if (/cue/.test(t)) return "cue";
    if (/web/.test(t)) return "weblink";
    if (/chap/.test(t)) return "chapter";
    if (/seg/.test(t)) return "segmentation";
    return "comment";
}

function _nimbusMarkersColorOf(m) {
    return Number(_nimbusTry(function () {
        if (typeof m.getColorByIndex === "function") return m.getColorByIndex();
        if (m.colorIndex !== undefined && m.colorIndex !== null) return m.colorIndex;
        return -1;
    }, -1));
}

function _nimbusMarkersEach(seq) {
    var out = [];
    var m = seq.markers.getFirstMarker();
    while (m) {
        out.push(m);
        m = seq.markers.getNextMarker(m);
    }
    return out;
}

function _nimbusMarkersRow(m, index) {
    var start = _nimbusTry(function () { return _timeToSeconds(m.start); }, 0);
    var end = _nimbusTry(function () { return _timeToSeconds(m.end); }, start);
    return {
        index: index,
        name: String(_nimbusTry(function () { return m.name; }, "")),
        comment: String(_nimbusTry(function () { return m.comments; }, "")),
        start: start,
        end: end,
        duration: end > start ? end - start : 0,
        color: _nimbusMarkersColorOf(m),
        type: _nimbusMarkersKindOf(m)
    };
}

function _nimbusMarkersSeq() {
    if (!app.project) return null;
    var seq = app.project.activeSequence;
    if (!seq || !seq.markers) return null;
    return seq;
}

function _nimbusMarkersFps(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return tb > 0 ? 254016000000 / tb : 30;
}

// Set the colour with the method when there is one, else the property; true only when the readback matches.
function _nimbusMarkersSetColor(m, color) {
    try { if (typeof m.setColorByIndex === "function") m.setColorByIndex(color); } catch (e1) { /* try the property */ }
    if (_nimbusMarkersColorOf(m) !== color) {
        try { m.colorIndex = color; } catch (e2) { /* reported by the readback */ }
    }
    return _nimbusMarkersColorOf(m) === color;
}

// Switch the kind. Returns true / false, or null when this Premiere does not report types (cannot verify).
function _nimbusMarkersSetKind(m, kind) {
    var method = _nimbusMarkersTypeMethod(kind);
    if (!method) return false;
    try {
        if (typeof m[method] !== "function") return false;
        m[method]();
    } catch (e) { return false; }
    var got = _nimbusMarkersKindOf(m);
    if (got === "") return null;
    return got === kind;
}

// nimbusMarkersList({}) -> {fps, count, markers:[{index,name,comment,start,end,duration,color,type}]}
function nimbusMarkersList(paramsJson) {
    try {
        var seq = _nimbusMarkersSeq();
        if (!seq) return _err("No active sequence with markers");
        var list = _nimbusMarkersEach(seq);
        var rows = [];
        for (var i = 0; i < list.length; i++) rows.push(_nimbusMarkersRow(list[i], i));
        return _ok({ fps: _nimbusMarkersFps(seq), count: rows.length, markers: rows, sequence: String(seq.name) });
    } catch (e) {
        return _err("nimbusMarkersList failed: " + e.message);
    }
}

// nimbusMarkersAdd({markers:[{time,duration,name,comment,color,kind}]}) adds them all and reads each one back.
function nimbusMarkersAdd(paramsJson) {
    try {
        var seq = _nimbusMarkersSeq();
        if (!seq) return _err("No active sequence with markers");
        var p = JSON.parse(String(paramsJson || "{}"));
        var wanted = p.markers || [];
        if (!wanted.length) return _err("No markers to add");
        var tol = Math.max(0.001, 1.1 / _nimbusMarkersFps(seq));
        var before = _nimbusMarkersEach(seq).length;
        var results = [];
        var created = 0, allOk = true;
        for (var i = 0; i < wanted.length; i++) {
            var w = wanted[i];
            var time = Number(w.time), dur = Number(w.duration || 0);
            var color = (w.color === undefined || w.color === null) ? 0 : Number(w.color);
            var kind = String(w.kind || "comment");
            var row = { ok: false, time: time, name: String(w.name || "") };
            if (!isFinite(time) || time < 0) { row.error = "bad time"; results.push(row); allOk = false; continue; }
            if (!isFinite(color) || color < 0 || color > 7 || Math.floor(color) !== color) { row.error = "colour must be 0 to 7"; results.push(row); allOk = false; continue; }
            var m = null;
            try { m = seq.markers.createMarker(time); } catch (ce) { row.error = "createMarker failed: " + ce.message; }
            if (!m) { if (!row.error) row.error = "Premiere did not create the marker"; results.push(row); allOk = false; continue; }
            created++;
            try {
                if (w.name) m.name = String(w.name);
                if (w.comment) m.comments = String(w.comment);
                if (dur > 0) m.end = _secondsToTime(time + dur);
            } catch (se) { row.error = "could not set text: " + se.message; }
            row.colorOk = _nimbusMarkersSetColor(m, color);
            row.kindOk = (kind === "comment" && _nimbusMarkersKindOf(m) !== "") ? (_nimbusMarkersKindOf(m) === "comment") : _nimbusMarkersSetKind(m, kind);
            var back = _nimbusMarkersRow(m, -1);
            row.start = back.start; row.duration = back.duration; row.color = back.color; row.type = back.type;
            row.ok = Math.abs(back.start - time) <= tol
                && (!w.name || back.name === String(w.name))
                && (dur <= 0 || Math.abs(back.duration - dur) <= tol)
                && row.colorOk && !row.error;   // a kind Premiere would not set is reported in kindOk, not as a failure
            if (!row.ok) allOk = false;
            results.push(row);
        }
        var after = _nimbusMarkersEach(seq).length;
        return _ok({ before: before, after: after, created: created, results: results,
                     verified: allOk && after === before + wanted.length });
    } catch (e) {
        return _err("nimbusMarkersAdd failed: " + e.message);
    }
}

// nimbusMarkersEdit({targets:[{index,start}], set:{name,comment,color,kind}, remove:true|false})
// Each target must still sit at the same index and start time as when Python listed it, so nothing else is touched.
function nimbusMarkersEdit(paramsJson) {
    try {
        var seq = _nimbusMarkersSeq();
        if (!seq) return _err("No active sequence with markers");
        var p = JSON.parse(String(paramsJson || "{}"));
        var targets = p.targets || [];
        if (!targets.length) return _err("No markers chosen");
        var all = _nimbusMarkersEach(seq);
        var tol = Math.max(0.005, 0.6 / _nimbusMarkersFps(seq));
        var set = p.set || {};
        var results = [], picked = [];
        var allOk = true;
        for (var i = 0; i < targets.length; i++) {
            var t = targets[i];
            var m = all[t.index];
            var row = { index: t.index, ok: false };
            if (!m) { row.error = "marker " + t.index + " no longer exists"; results.push(row); allOk = false; continue; }
            var cur = _nimbusMarkersRow(m, t.index);
            if (Math.abs(cur.start - Number(t.start)) > tol) { row.error = "marker moved since it was listed"; results.push(row); allOk = false; continue; }
            if (p.remove) { picked.push(m); row.ok = true; results.push(row); continue; }
            try {
                if (set.name !== undefined && set.name !== null) m.name = String(set.name);
                if (set.comment !== undefined && set.comment !== null) m.comments = String(set.comment);
            } catch (se) { row.error = "could not set text: " + se.message; }
            if (set.color !== undefined && set.color !== null) row.colorOk = _nimbusMarkersSetColor(m, Number(set.color));
            if (set.kind) row.kindOk = _nimbusMarkersSetKind(m, String(set.kind));
            var back = _nimbusMarkersRow(m, t.index);
            row.name = back.name; row.color = back.color; row.type = back.type;
            row.ok = !row.error
                && (set.name === undefined || set.name === null || back.name === String(set.name))
                && (set.comment === undefined || set.comment === null || back.comment === String(set.comment))
                && row.colorOk !== false;   // a kind Premiere would not set is reported in kindOk
            if (!row.ok) allOk = false;
            results.push(row);
        }
        var before = all.length;
        if (p.remove) {
            for (var d = picked.length - 1; d >= 0; d--) {   // last to first, so earlier handles stay valid
                try { seq.markers.deleteMarker(picked[d]); } catch (de) { /* counted by the recount below */ }
            }
            var after = _nimbusMarkersEach(seq).length;
            var removed = before - after;
            return _ok({ before: before, after: after, removed: removed, results: results,
                         verified: allOk && removed === picked.length });
        }
        return _ok({ before: before, after: before, results: results, verified: allOk });
    } catch (e) {
        return _err("nimbusMarkersEdit failed: " + e.message);
    }
}
