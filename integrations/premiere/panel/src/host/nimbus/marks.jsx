// Nimbus marks skill: sequence In/Out points, range selection and "render In to Out". ES3 ExtendScript.
// Uses _ok/_err (premiere.jsx) and _nimbusSecs/_nimbusTry (nimbus/00_core.jsx).

var NIMBUS_MARKS_TICKS = 254016000000;

function _nimbusMarksSeq() {
    return app.project ? app.project.activeSequence : null;
}

function _nimbusMarksSeqEnd(seq) {
    return _nimbusSecs({ ticks: _nimbusTry(function () { return seq.end; }, 0) });
}

// Current In and Out in seconds. Premiere reports the whole sequence when nothing is marked.
function _nimbusMarksRead(seq) {
    var end = _nimbusMarksSeqEnd(seq);
    var i = _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, null));
    var o = _nimbusSecs(_nimbusTry(function () { return seq.getOutPointAsTime(); }, null));
    if (!(o > 0)) o = end;
    return { inPoint: i, outPoint: o, end: end };
}

function _nimbusMarksNear(a, b, tol) {
    return Math.abs(a - b) <= tol;
}

// Set one point and read it back. Different Premiere versions want seconds, ticks or a Time object, so try each
// until the value reads back right. which = "in" or "out". Returns true when it verified.
function _nimbusMarksApply(seq, which, seconds, tol) {
    var attempts = [String(seconds), String(Math.round(seconds * NIMBUS_MARKS_TICKS)), null];
    for (var k = 0; k < attempts.length; k++) {
        try {
            var arg = attempts[k];
            if (arg === null) { arg = new Time(); arg.seconds = seconds; }
            if (which === "in") seq.setInPoint(arg); else seq.setOutPoint(arg);
        } catch (e) { continue; }
        var now = _nimbusMarksRead(seq);
        if (_nimbusMarksNear(which === "in" ? now.inPoint : now.outPoint, seconds, tol)) return true;
    }
    return false;
}

// Set In and/or Out (seconds; omit or "" to leave one alone) and verify by reading them back.
function nimbusMarksSet(inSeconds, outSeconds) {
    try {
        var seq = _nimbusMarksSeq();
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var hasIn = !(inSeconds === undefined || inSeconds === null || inSeconds === "");
        var hasOut = !(outSeconds === undefined || outSeconds === null || outSeconds === "");
        if (!hasIn && !hasOut) return _err("Give an in time, an out time, or both");
        var before = _nimbusMarksRead(seq);
        var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
        var tol = tb > 0 ? (tb / NIMBUS_MARKS_TICKS) * 0.51 : 0.02; // half a frame
        var newIn = hasIn ? Number(inSeconds) : before.inPoint;
        var newOut = hasOut ? Number(outSeconds) : before.outPoint;
        if (isNaN(newIn) || isNaN(newOut)) return _err("In and out must be numbers of seconds");
        if (newIn < 0) newIn = 0;
        if (newOut > before.end) newOut = before.end;
        if (newOut <= newIn) return _err("The out point has to be after the in point");
        // Widen first so setting one end never lands past the other end and gets clamped.
        if (hasIn && newIn >= before.outPoint) _nimbusMarksApply(seq, "out", before.end, tol);
        if (hasOut && newOut <= before.inPoint) _nimbusMarksApply(seq, "in", 0, tol);
        var ok = true;
        if (hasIn) ok = _nimbusMarksApply(seq, "in", newIn, tol) && ok;
        if (hasOut) ok = _nimbusMarksApply(seq, "out", newOut, tol) && ok;
        var after = _nimbusMarksRead(seq);
        var verified = ok && _nimbusMarksNear(after.inPoint, newIn, tol) && _nimbusMarksNear(after.outPoint, newOut, tol);
        return _ok({ before: before, after: after, verified: verified });
    } catch (e) {
        return _err("nimbusMarksSet failed: " + e.message);
    }
}

// Clear In and/or Out back to the sequence start / end. which = "in", "out" or "both".
function nimbusMarksClear(which) {
    try {
        var seq = _nimbusMarksSeq();
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        which = String(which || "both");
        var before = _nimbusMarksRead(seq);
        var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
        var tol = tb > 0 ? (tb / NIMBUS_MARKS_TICKS) * 0.51 : 0.02;
        var ok = true;
        if (which === "in" || which === "both") ok = _nimbusMarksApply(seq, "in", 0, tol) && ok;
        if (which === "out" || which === "both") ok = _nimbusMarksApply(seq, "out", before.end, tol) && ok;
        var after = _nimbusMarksRead(seq);
        var verified = ok;
        if (which === "in" || which === "both") verified = verified && _nimbusMarksNear(after.inPoint, 0, tol);
        if (which === "out" || which === "both") verified = verified && _nimbusMarksNear(after.outPoint, before.end, tol);
        return _ok({ before: before, after: after, verified: verified });
    } catch (e) {
        return _err("nimbusMarksClear failed: " + e.message);
    }
}

// Select the clips that overlap [startSeconds, endSeconds). kind = "video" | "audio" | "both".
// add = true keeps the current selection; otherwise it is replaced. Locked tracks are skipped and counted.
// strict = true takes only clips that START inside the range.
function nimbusMarksSelect(startSeconds, endSeconds, kind, add, strict) {
    try {
        var seq = _nimbusMarksSeq();
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var s = Number(startSeconds), e = Number(endSeconds);
        if (isNaN(s) || isNaN(e) || e <= s) return _err("The end of the range has to be after its start");
        kind = String(kind || "both");
        var keep = (add === true || String(add) === "true");
        var onlyStarts = (strict === true || String(strict) === "true");
        var groups = [];
        if (kind === "video" || kind === "both") groups.push({ type: "video", tracks: seq.videoTracks });
        if (kind === "audio" || kind === "both") groups.push({ type: "audio", tracks: seq.audioTracks });
        var wanted = [], skippedLocked = 0, g, t, i, tr, c, cs, ce, hit;
        // Pass 1: drop the old selection (on every track, so a replace is a real replace).
        if (!keep) {
            for (var kk = 0; kk < 2; kk++) {
                var coll = kk === 0 ? seq.videoTracks : seq.audioTracks;
                for (t = 0; t < coll.numTracks; t++) {
                    tr = coll[t];
                    for (i = 0; i < tr.clips.numItems; i++) {
                        c = tr.clips[i];
                        if (_nimbusTry(function () { return c.isSelected(); }, false)) { try { c.setSelected(false, true); } catch (e1) {} }
                    }
                }
            }
        }
        // Pass 2: select what falls in range.
        for (g = 0; g < groups.length; g++) {
            for (t = 0; t < groups[g].tracks.numTracks; t++) {
                tr = groups[g].tracks[t];
                var locked = !!_nimbusTry(function () { return tr.isLocked(); }, false);
                for (i = 0; i < tr.clips.numItems; i++) {
                    c = tr.clips[i];
                    cs = _nimbusSecs(c.start); ce = _nimbusSecs(c.end);
                    hit = onlyStarts ? (cs >= s - 0.0005 && cs < e) : (ce > s + 0.0005 && cs < e - 0.0005);
                    if (!hit) continue;
                    if (locked) { skippedLocked++; continue; }
                    c.setSelected(true, true);
                    wanted.push(c);
                }
            }
        }
        // Read back: every clip we selected must say so.
        var got = 0;
        for (i = 0; i < wanted.length; i++) {
            if (_nimbusTry(function () { return wanted[i].isSelected(); }, false)) got++;
        }
        return _ok({ selected: got, wanted: wanted.length, skippedLocked: skippedLocked, verified: got === wanted.length });
    } catch (e) {
        return _err("nimbusMarksSelect failed: " + e.message);
    }
}

// Start rendering preview files for the current In to Out (whole sequence when nothing is marked).
// Does not change the points. Premiere keeps rendering in the background, so this only confirms the start.
function nimbusMarksRender() {
    try {
        var seq = _nimbusMarksSeq();
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var r = _nimbusMarksRead(seq);
        var how = "";
        try {
            app.enableQE();
            var q = qe.project.getActiveSequence();
            if (q && typeof q.renderWorkArea === "function") { q.renderWorkArea(); how = "renderWorkArea"; }
        } catch (e1) { how = ""; }
        if (!how) {
            try {
                if (typeof seq.renderPreviewArea === "function") {
                    var a = new Time(); a.seconds = r.inPoint;
                    var b = new Time(); b.seconds = r.outPoint;
                    seq.renderPreviewArea(a, b); how = "renderPreviewArea";
                }
            } catch (e2) { how = ""; }
        }
        if (!how) return _err("This Premiere version has no scriptable preview render: press Enter in the timeline to render In to Out");
        return _ok({ inPoint: r.inPoint, outPoint: r.outPoint, method: how, started: true });
    } catch (e) {
        return _err("nimbusMarksRender failed: " + e.message);
    }
}
