// Nimbus client-notes skill (editing/notes.py): add many note markers in ONE call and read them back.
// Reading and changing existing markers (next note, done, clear) goes through markers.jsx (nimbusMarkersList/Edit).
// ES3 ExtendScript (no let/const/arrows). Needs _ok/_err/_secondsToTime/_timeToSeconds from premiere.jsx and _nimbusTry from 00_core.jsx.
// Colour indexes (Premiere): 0 green, 1 red, 2 purple, 3 orange, 4 yellow, 5 white, 6 blue, 7 cyan.
// UNVERIFIED on real Premiere: sequence.markers.createMarker(seconds), marker.comments, marker.end (Time or number), setColorByIndex (1 or 2 args) / colorIndex.

function _nimbusNotesColorOf(m) {
    return Number(_nimbusTry(function () {
        if (typeof m.getColorByIndex === "function") return m.getColorByIndex();
        if (m.colorIndex !== undefined && m.colorIndex !== null) return m.colorIndex;
        return -1;
    }, -1));
}

// Adobe's ExtendScript reference lists setColorByIndex(colorIndex, markerIndex) with TWO arguments; markers.jsx calls it with one.
// So: one argument, then (colour, index of this marker in the collection), then the colorIndex property. true only when the
// readback shows the colour. UNVERIFIED which form real Premiere honours; the smoke script reports the winner.
function _nimbusNotesSetColor(m, color, seq) {
    try { if (typeof m.setColorByIndex === "function") m.setColorByIndex(color); } catch (e1) { /* next form */ }
    if (_nimbusNotesColorOf(m) !== color && typeof m.setColorByIndex === "function") {
        try {
            var all = _nimbusNotesEach(seq), idx = -1;
            for (var i = 0; i < all.length; i++) { if (all[i] === m) { idx = i; break; } }
            if (idx < 0) {   // object identity may not survive the collection walk: match by start time instead
                var st = _nimbusNotesSecs(m.start);
                for (var j = 0; j < all.length; j++) { if (Math.abs(_nimbusNotesSecs(all[j].start) - st) < 0.0005) { idx = j; break; } }
            }
            if (idx >= 0) m.setColorByIndex(color, idx);
        } catch (e3) { /* next form */ }
    }
    if (_nimbusNotesColorOf(m) !== color) {
        try { m.colorIndex = color; } catch (e2) { /* reported by the readback */ }
    }
    return _nimbusNotesColorOf(m) === color;
}

// Premiere may hand comments back with \r or \r\n (Windows) where we wrote \n; compare on one line-ending form.
function _nimbusNotesNorm(s) {
    return _nimbusNotesTrim(String(s === undefined || s === null ? "" : s).replace(/\r\n|\r/g, "\n"));
}

// Set the end: the documented Time object first, then a plain number of seconds (a community report says a Time object
// gave zero-length markers); true only when the readback shows the duration. UNVERIFIED which form real Premiere honours.
function _nimbusNotesSetEnd(m, time, dur, tol) {
    var want = time + dur;
    function good() {
        var s = _nimbusNotesSecs(_nimbusTry(function () { return m.start; }, 0));
        var e = _nimbusNotesSecs(_nimbusTry(function () { return m.end; }, s));
        return Math.abs((e - s) - dur) <= tol;
    }
    try { m.end = _secondsToTime(want); } catch (e1) { /* next form */ }
    if (good()) return true;
    try { m.end = want; } catch (e2) { /* reported by the readback */ }
    return good();
}

function _nimbusNotesTrim(s) {
    return String(s === undefined || s === null ? "" : s).replace(/^\s+|\s+$/g, "");
}

// The note text without our state tags, for duplicate detection (a done note still counts as "already there").
function _nimbusNotesStrip(c) {
    return _nimbusNotesTrim(String(c || "").replace(/\[nimbus-note (?:open|done)\]/g, "").replace(/\[nimbus-from [^\]]*\]/g, ""));
}

function _nimbusNotesEach(seq) {
    var out = [];
    var m = seq.markers.getFirstMarker();
    while (m) {
        out.push(m);
        m = seq.markers.getNextMarker(m);
    }
    return out;
}

function _nimbusNotesSecs(t) {
    if (!t) return 0;
    if (t.seconds !== undefined && t.seconds !== null && !isNaN(Number(t.seconds))) return Number(t.seconds);
    if (t.ticks !== undefined) return Number(t.ticks) / 254016000000;
    return Number(t) || 0;
}

// nimbusNotesAdd(markersJson): markersJson is a JSON array of {time, duration, name, comment, color}, or
// {markers:[...], skipDuplicates:true|false}. Creates every marker, then reads each one back.
// Returns {before, after, created, skipped, failed:[{index,time,error}], seqEnd, verified}.
function nimbusNotesAdd(markersJson) {
    try {
        if (!app.project) return _err("No project open");
        var seq = app.project.activeSequence;
        if (!seq || !seq.markers) return _err("No active sequence with markers");
        var p = JSON.parse(String(markersJson || "[]"));
        var wanted = (p instanceof Array) ? p : (p.markers || []);
        var skipDup = (p instanceof Array) ? true : (p.skipDuplicates !== false);
        if (!wanted.length) return _err("No notes to add");
        var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
        var fps = tb > 0 ? 254016000000 / tb : 30;
        var tol = Math.max(0.001, 1.1 / fps);
        var existing = _nimbusNotesEach(seq);
        var before = existing.length;
        var seen = [];
        if (skipDup) {
            for (var e = 0; e < existing.length; e++) {
                seen.push({ start: _nimbusNotesSecs(_nimbusTry(function () { return existing[e].start; }, 0)),
                            text: _nimbusNotesNorm(_nimbusNotesStrip(_nimbusTry(function () { return existing[e].comments; }, ""))) });
            }
        }
        var created = 0, skipped = 0, failed = [];
        for (var i = 0; i < wanted.length; i++) {
            var w = wanted[i];
            var time = Number(w.time), dur = Number(w.duration || 0);
            var color = (w.color === undefined || w.color === null) ? 0 : Number(w.color);
            var comment = String(w.comment || "");
            var name = String(w.name || "");
            if (!isFinite(time) || time < 0) { failed.push({ index: i, time: w.time, error: "bad time" }); continue; }
            if (!isFinite(color) || color < 0 || color > 7 || Math.floor(color) !== color) { failed.push({ index: i, time: time, error: "colour must be 0 to 7" }); continue; }
            var dup = false;
            if (skipDup) {
                var want = _nimbusNotesNorm(_nimbusNotesStrip(comment));
                for (var s = 0; s < seen.length; s++) {
                    if (Math.abs(seen[s].start - time) <= tol && seen[s].text === want) { dup = true; break; }
                }
            }
            if (dup) { skipped++; continue; }
            var m = null, err = "";
            try { m = seq.markers.createMarker(time); } catch (ce) { err = "createMarker failed: " + ce.message; }
            if (!m) { failed.push({ index: i, time: time, error: err || "Premiere did not create the marker" }); continue; }
            created++;
            try {
                if (name) m.name = name;
                if (comment) m.comments = comment;
            } catch (se) { err = "could not set text: " + se.message; }
            var endOk = dur > 0 ? _nimbusNotesSetEnd(m, time, dur, tol) : true;
            var colorOk = _nimbusNotesSetColor(m, color, seq);
            var gotStart = _nimbusNotesSecs(_nimbusTry(function () { return m.start; }, 0));
            var ok = !err && colorOk
                && Math.abs(gotStart - time) <= tol
                && (!name || _nimbusNotesTrim(_nimbusTry(function () { return m.name; }, "")) === _nimbusNotesTrim(name))
                && (!comment || _nimbusNotesNorm(_nimbusTry(function () { return m.comments; }, "")) === _nimbusNotesNorm(comment))
                && endOk;
            if (!ok) {
                failed.push({ index: i, time: time, error: err || (!colorOk ? "colour not set" : !endOk ? "duration not set" : "Premiere's readback differed") });
            } else if (skipDup) {
                seen.push({ start: time, text: _nimbusNotesNorm(_nimbusNotesStrip(comment)) });
            }
        }
        var after = _nimbusNotesEach(seq).length;
        var seqEnd = Number(_nimbusTry(function () { return seq.end; }, 0)) / 254016000000;
        return _ok({ before: before, after: after, created: created, skipped: skipped, failed: failed,
                     seqEnd: isFinite(seqEnd) ? seqEnd : 0,
                     verified: failed.length === 0 && after === before + created });
    } catch (e) {
        return _err("nimbusNotesAdd failed: " + e.message);
    }
}
