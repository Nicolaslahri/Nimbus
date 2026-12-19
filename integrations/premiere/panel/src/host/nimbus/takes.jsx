// Nimbus takes skill (editing/takes.py): duplicate the active sequence, then ripple-delete the losing takes.
// ES3 ExtendScript. Razor / remove / shift logic adapted from nimbus/cuts.jsx (same Nimbus project, MIT).
//
// nimbusTakesDuplicate(newName)  clone the active sequence, name it, open it; returns {id, name, verified}.
// nimbusTakesApply(planJson)     plan = { ranges:[{start,end}] } in seconds, ascending and not overlapping.
//   For each range (done right to left so earlier times stay valid) on EVERY track: split at both edges,
//   delete the clips inside, then pull later clips left. Locked tracks stop the whole job before any change.

var NIMBUS_TAKES_TICKS = 254016000000;

function _nimbusTakesTol(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? NIMBUS_TAKES_TICKS / tb : 30;
    return Math.max(0.001, 0.45 / fps);
}

function _nimbusTakesTicks(seq, time) {
    var ticks = Math.round(time * NIMBUS_TAKES_TICKS);
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (tb > 0) ticks = Math.round(ticks / tb) * tb;
    return String(ticks);
}

function _nimbusTakesTracks(seq) {
    var list = [], t;
    for (t = 0; t < seq.videoTracks.numTracks; t++) list.push({ type: "video", index: t, track: seq.videoTracks[t] });
    for (t = 0; t < seq.audioTracks.numTracks; t++) list.push({ type: "audio", index: t, track: seq.audioTracks[t] });
    return list;
}

function _nimbusTakesLabel(row) { return (row.type === "audio" ? "A" : "V") + (row.index + 1); }

function _nimbusTakesRows(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end) });
    }
    return rows;
}

// The end of the last clip on any track (what "sequence length" means for the check).
function _nimbusTakesLength(seq) {
    var tracks = _nimbusTakesTracks(seq), best = 0, i, j, rows;
    for (i = 0; i < tracks.length; i++) {
        rows = _nimbusTakesRows(tracks[i].track);
        for (j = 0; j < rows.length; j++) if (rows[j].end > best) best = rows[j].end;
    }
    return best;
}

function nimbusTakesDuplicate(newName) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var before = {}, n = app.project.sequences.numSequences, i;
    for (i = 0; i < n; i++) before[String(app.project.sequences[i].sequenceID || "")] = true;
    var cloned;
    try { cloned = seq.clone(); } catch (e) { return _err("Premiere could not duplicate the sequence: " + (e.message || e)); }
    if (cloned !== true) return _err("Premiere refused to duplicate the sequence");
    var fresh = null;
    for (i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i], id = String(s.sequenceID || "");
        if (id && !before[id]) fresh = s;
    }
    if (!fresh) return _err("The duplicate was made but could not be found");
    var problems = [];
    var want = String(newName || "");
    if (want) { try { fresh.name = want; } catch (e2) { problems.push("could not rename the copy"); } }
    var act = _mcpActivateSequenceAndVerify(fresh);
    if (act.error) problems.push(act.error);
    var active = app.project.activeSequence;
    var okActive = !!active && String(active.sequenceID || "") === String(fresh.sequenceID || "");
    return _ok({
        id: String(fresh.sequenceID || ""), name: String(fresh.name || ""), source: String(seq.name || ""),
        verified: okActive && (!want || String(fresh.name) === want), problems: problems
    });
}

function _nimbusTakesRazor(seq, row, time, tol, out) {
    var rows = _nimbusTakesRows(row.track), hit = false, i;
    for (i = 0; i < rows.length; i++) if (time > rows[i].start + tol && time < rows[i].end - tol) hit = true;
    if (!hit) return true;
    try {
        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        var qt = (row.type === "audio") ? qeSeq.getAudioTrackAt(row.index) : qeSeq.getVideoTrackAt(row.index);
        if (!qt || !qt.razor) { out.problems.push(_nimbusTakesLabel(row) + ": Premiere's razor is not available"); return false; }
        qt.razor(_nimbusTakesTicks(seq, time));
    } catch (e) { out.problems.push(_nimbusTakesLabel(row) + ": razor failed (" + (e.message || e) + ")"); return false; }
    var after = _nimbusTakesRows(row.track), edge = false;
    for (i = 0; i < after.length; i++) if (Math.abs(after[i].start - time) <= tol) edge = true;
    if (after.length !== rows.length + 1 || !edge) {
        out.problems.push(_nimbusTakesLabel(row) + ": the cut at " + time + " s could not be verified");
        return false;
    }
    out.undoSteps++;
    return true;
}

function _nimbusTakesRemove(row, r, tol, out) {
    var guard = 0, i, rows, pick;
    while (guard++ < 2000) {
        rows = _nimbusTakesRows(row.track);
        pick = -1;
        for (i = rows.length - 1; i >= 0; i--) {
            if (rows[i].start >= r.start - tol && rows[i].end <= r.end + tol) { pick = i; break; }
        }
        if (pick < 0) break;
        try { rows[pick].clip.remove(false, true); } catch (e) { out.problems.push(_nimbusTakesLabel(row) + ": delete failed (" + (e.message || e) + ")"); return false; }
        if (_nimbusTakesRows(row.track).length >= rows.length) { out.problems.push(_nimbusTakesLabel(row) + ": a clip would not delete"); return false; }
        out.removedClips++;
        out.undoSteps++;
    }
    rows = _nimbusTakesRows(row.track);
    for (i = 0; i < rows.length; i++) {
        if (rows[i].start < r.end - tol && rows[i].end > r.start + tol) {
            out.problems.push(_nimbusTakesLabel(row) + ": a clip still overlaps " + r.start + "-" + r.end + " s");
            return false;
        }
    }
    return true;
}

function _nimbusTakesWrite(clip, st) {
    var curOut = _nimbusSecs(clip.outPoint);
    if (st.inPoint >= curOut) { clip.outPoint = _secondsToTime(st.outPoint); clip.inPoint = _secondsToTime(st.inPoint); }
    else { clip.inPoint = _secondsToTime(st.inPoint); clip.outPoint = _secondsToTime(st.outPoint); }
    var curEnd = _nimbusSecs(clip.end);
    if (st.start >= curEnd) { clip.end = _secondsToTime(st.end); clip.start = _secondsToTime(st.start); }
    else { clip.start = _secondsToTime(st.start); clip.end = _secondsToTime(st.end); }
}

function _nimbusTakesRead(clip) {
    return { start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end), inPoint: _nimbusSecs(clip.inPoint), outPoint: _nimbusSecs(clip.outPoint) };
}

function _nimbusTakesMatches(clip, want, tol) {
    var got = _nimbusTakesRead(clip);
    var speed = Math.abs(Number(_nimbusTry(function () { return clip.getSpeed(); }, 1))) || 1;
    var srcTol = tol * Math.max(1, speed);
    return Math.abs(got.start - want.start) <= tol && Math.abs(got.end - want.end) <= tol &&
        Math.abs(got.inPoint - want.inPoint) <= srcTol && Math.abs(got.outPoint - want.outPoint) <= srcTol;
}

// Pull every clip after the (now empty) span [start,end] left by its length; each move is read back.
function _nimbusTakesShift(row, r, tol, out) {
    var rows = _nimbusTakesRows(row.track), dur = r.end - r.start, moves = [], i;
    for (i = 0; i < rows.length; i++) {
        if (rows[i].start >= r.end - tol) moves.push(rows[i]);
        else if (rows[i].end > r.start + tol) { out.problems.push(_nimbusTakesLabel(row) + ": a clip is in the way of closing the gap at " + r.start + " s"); return false; }
    }
    moves.sort(function (a, b) { return a.start - b.start; });
    for (i = 0; i < moves.length; i++) {
        var old = _nimbusTakesRead(moves[i].clip);
        var want = { start: old.start - dur, end: old.end - dur, inPoint: old.inPoint, outPoint: old.outPoint };
        var ok = true;
        try { _nimbusTakesWrite(moves[i].clip, want); ok = _nimbusTakesMatches(moves[i].clip, want, tol); } catch (e) { ok = false; }
        if (!ok) {
            try { _nimbusTakesWrite(moves[i].clip, old); } catch (e2) {}
            out.problems.push(_nimbusTakesLabel(row) + ": could not move the clip at " + old.start + " s up (restored it)");
            return false;
        }
        out.undoSteps++;
    }
    return true;
}

function nimbusTakesApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson)); } catch (e) { return _err("Invalid takes plan: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var ranges = plan.ranges || [];
    var out = { done: 0, total: ranges.length, removedSeconds: 0, removedClips: 0, problems: [], undoSteps: 0,
                lengthBefore: 0, lengthAfter: 0, sequence: String(seq.name || ""), verified: false };
    if (!ranges.length) { out.verified = true; return _ok(out); }
    var tol = _nimbusTakesTol(seq), tracks = _nimbusTakesTracks(seq), i, j, k;
    out.lengthBefore = _nimbusTakesLength(seq);
    // Nothing changes if a locked track would fall out of sync.
    var first = ranges[0].start;
    for (j = 0; j < tracks.length; j++) {
        if (!_nimbusTry(function () { return tracks[j].track.isLocked(); }, false)) continue;
        var rows = _nimbusTakesRows(tracks[j].track);
        for (k = 0; k < rows.length; k++) {
            if (rows[k].end > first + tol) { out.problems.push(_nimbusTakesLabel(tracks[j]) + " is locked: unlock it first"); break; }
        }
    }
    if (out.problems.length) return _ok(out);
    var total = 0;
    for (i = ranges.length - 1; i >= 0; i--) {
        var r = { start: Number(ranges[i].start), end: Number(ranges[i].end) };
        for (j = 0; j < tracks.length; j++) {
            if (!_nimbusTakesRazor(seq, tracks[j], r.start, tol, out)) return _ok(out);
            if (!_nimbusTakesRazor(seq, tracks[j], r.end, tol, out)) return _ok(out);
        }
        for (j = 0; j < tracks.length; j++) {
            if (!_nimbusTakesRemove(tracks[j], r, tol, out)) return _ok(out);
            if (!_nimbusTakesShift(tracks[j], r, tol, out)) return _ok(out);
        }
        total += r.end - r.start;
        out.done++;
        out.removedSeconds = total;
    }
    out.lengthAfter = _nimbusTakesLength(seq);
    var fps = NIMBUS_TAKES_TICKS / Math.max(1, Number(_nimbusTry(function () { return seq.timebase; }, NIMBUS_TAKES_TICKS / 30)));
    var slack = Math.max(0.05, 2 * ranges.length / fps);
    out.verified = Math.abs((out.lengthBefore - out.lengthAfter) - total) <= slack;
    if (!out.verified) out.problems.push("the sequence is " + (out.lengthBefore - out.lengthAfter).toFixed(2) + " s shorter, expected " + total.toFixed(2) + " s");
    return _ok(out);
}
