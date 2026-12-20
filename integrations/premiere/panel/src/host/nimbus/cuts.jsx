// Nimbus cuts skill (editing/cuts.py): razor, lift/remove and ripple-close in ONE call, read back to verify.
// ES3 ExtendScript. Plan = { razors:[{type,index,time}], removes:[{type,index,start,end}], shifts:[{type,index,start,end}] }
//   razors  split the clip under `time` on that track (_nimbusRazorAt ladder, 01_razor.jsx), verified by counting clips.
//           out.razorForm is the form that worked (timecode | ticks | clone_trim) for capabilities.report.
//   removes delete every clip lying inside [start,end] on that track (no ripple).
//   shifts  close the empty span [start,end] on that track: later clips move left by (end-start). Give them right to left.
// Timing write/verify idea adapted from premiere.jsx _mcpWriteClipTiming (ayushozha/AdobePremiereProMCP, MIT).

var NIMBUS_CUTS_TICKS = 254016000000;

function _nimbusCutsLabel(type, index) { return (type === "audio" ? "A" : "V") + (index + 1); }

function _nimbusCutsTrack(seq, type, index) {
    var tracks = (type === "audio") ? seq.audioTracks : seq.videoTracks;
    if (!tracks || index < 0 || index >= tracks.numTracks) return null;
    return tracks[index];
}

// Half a frame: how close two times must be to count as "the same edit point".
function _nimbusCutsTol(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? NIMBUS_CUTS_TICKS / tb : 30;
    return Math.max(0.001, 0.45 / fps);
}

// Seconds -> tick string snapped to the sequence frame grid (QE razor wants ticks).
function _nimbusCutsTicks(seq, time) {
    var ticks = Math.round(time * NIMBUS_CUTS_TICKS);
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (tb > 0) ticks = Math.round(ticks / tb) * tb;
    return String(ticks);
}

function _nimbusCutsRows(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end) });
    }
    return rows;
}

function _nimbusCutsLocked(track) { return !!_nimbusTry(function () { return track.isLocked(); }, false); }

// Split the clip under r.time on one track. A time that is already an edit is not an error (status "none").
function _nimbusCutsRazor(seq, r, tol, out) {
    var label = _nimbusCutsLabel(r.type, r.index);
    var track = _nimbusCutsTrack(seq, r.type, r.index);
    var time = Number(r.time);
    var rows = _nimbusCutsRows(track);
    var hit = false, i;
    for (i = 0; i < rows.length; i++) {
        if (time > rows[i].start + tol && time < rows[i].end - tol) hit = true;
    }
    if (!hit) { out.razors.push({ type: r.type, index: r.index, time: time, status: "none" }); return true; }
    var rz = _nimbusRazorAt(seq, r.type, r.index, time);
    if (!rz.ok) { out.problems.push(label + ": razor failed (" + rz.error + ")"); return false; }
    if (rz.form !== "none") out.razorForm = rz.form;
    out.undoSteps += (rz.undoSteps || 1) - 1;
    var after = _nimbusCutsRows(track);
    var edge = false, snapped = _nimbusRazorSnapSeconds(seq, time);
    for (i = 0; i < after.length; i++) { if (Math.abs(after[i].start - snapped) <= tol) edge = true; }
    if (after.length !== rows.length + 1 || !edge) {
        out.problems.push(label + ": the cut at " + time + " s could not be verified");
        return false;
    }
    out.razors.push({ type: r.type, index: r.index, time: time, status: "cut" });
    out.undoSteps++;
    return true;
}

// Delete (no ripple) every clip inside [start,end] on one track, then check nothing is left in the span.
function _nimbusCutsRemove(seq, r, tol, out) {
    var label = _nimbusCutsLabel(r.type, r.index);
    var track = _nimbusCutsTrack(seq, r.type, r.index);
    var removed = 0, guard = 0, i, rows;
    while (guard++ < 2000) {
        rows = _nimbusCutsRows(track);
        var pick = -1;
        for (i = rows.length - 1; i >= 0; i--) {
            if (rows[i].start >= r.start - tol && rows[i].end <= r.end + tol) { pick = i; break; }
        }
        if (pick < 0) break;
        try { rows[pick].clip.remove(false, true); } catch (e) { out.problems.push(label + ": delete failed (" + (e.message || e) + ")"); return false; }
        var left = _nimbusCutsRows(track).length;
        if (left >= rows.length) { out.problems.push(label + ": a clip would not delete"); return false; }
        removed += rows.length - left;
    }
    rows = _nimbusCutsRows(track);
    for (i = 0; i < rows.length; i++) {
        if (rows[i].start < r.end - tol && rows[i].end > r.start + tol) {
            out.problems.push(label + ": a clip still overlaps " + r.start + "-" + r.end + " s");
            return false;
        }
    }
    out.removed.push({ type: r.type, index: r.index, count: removed });
    out.undoSteps += removed;
    return true;
}

// Write all four timing fields of a clip (order chosen so start never passes end), like premiere.jsx does.
function _nimbusCutsWrite(clip, st) {
    var curOut = _nimbusSecs(clip.outPoint);
    if (st.inPoint >= curOut) { clip.outPoint = _secondsToTime(st.outPoint); clip.inPoint = _secondsToTime(st.inPoint); }
    else { clip.inPoint = _secondsToTime(st.inPoint); clip.outPoint = _secondsToTime(st.outPoint); }
    var curEnd = _nimbusSecs(clip.end);
    if (st.start >= curEnd) { clip.end = _secondsToTime(st.end); clip.start = _secondsToTime(st.start); }
    else { clip.start = _secondsToTime(st.start); clip.end = _secondsToTime(st.end); }
}

function _nimbusCutsRead(clip) {
    return { start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end), inPoint: _nimbusSecs(clip.inPoint), outPoint: _nimbusSecs(clip.outPoint) };
}

function _nimbusCutsMatches(clip, want, tol) {
    var got = _nimbusCutsRead(clip);
    var speed = Math.abs(Number(_nimbusTry(function () { return clip.getSpeed(); }, 1))) || 1;
    var srcTol = tol * Math.max(1, speed);
    return Math.abs(got.start - want.start) <= tol && Math.abs(got.end - want.end) <= tol &&
        Math.abs(got.inPoint - want.inPoint) <= srcTol && Math.abs(got.outPoint - want.outPoint) <= srcTol;
}

// Close the empty span [start,end] on one track: clips after it move left by the span length, each one verified.
function _nimbusCutsShift(seq, r, tol, out) {
    var label = _nimbusCutsLabel(r.type, r.index);
    var track = _nimbusCutsTrack(seq, r.type, r.index);
    var rows = _nimbusCutsRows(track);
    var dur = r.end - r.start, moves = [], i;
    for (i = 0; i < rows.length; i++) {
        if (rows[i].start >= r.end - tol) moves.push(rows[i]);
        else if (rows[i].end > r.start + tol) { out.problems.push(label + ": a clip is in the way of closing the gap at " + r.start + " s"); return false; }
    }
    moves.sort(function (a, b) { return a.start - b.start; });
    // Native ripple first (02_ripple.jsx, P04) when it exists; the rewrite below is the fallback.
    if (typeof _nimbusRippleClose === "function") {
        var rc = null;
        try { rc = _nimbusRippleClose(seq, r.type, Number(r.index), r.start, r.end); } catch (eRc) { rc = null; }
        if (rc && rc.ok) {
            out.shifted.push({ type: r.type, index: r.index, count: moves.length, delta: dur, method: rc.method });
            out.undoSteps += Number(rc.moved) || (moves.length ? 1 : 0);
            out.rippleMethod = rc.method;
            return true;
        }
    }
    var done = [];
    for (i = 0; i < moves.length; i++) {
        var old = _nimbusCutsRead(moves[i].clip);
        var want = { start: old.start - dur, end: old.end - dur, inPoint: old.inPoint, outPoint: old.outPoint };
        var ok = true;
        try { _nimbusCutsWrite(moves[i].clip, want); ok = _nimbusCutsMatches(moves[i].clip, want, tol); } catch (e) { ok = false; }
        if (!ok) {
            try { _nimbusCutsWrite(moves[i].clip, old); } catch (e2) {}
            out.problems.push(label + ": could not move the clip at " + old.start + " s up (restored it)");
            return false;
        }
        done.push(moves[i]);
    }
    out.shifted.push({ type: r.type, index: r.index, count: moves.length, delta: dur });
    out.undoSteps += moves.length;
    return true;
}

// Does every track the plan touches exist and stay unlocked? Checked before anything changes.
function _nimbusCutsPreflight(seq, plan, out) {
    var groups = [plan.razors, plan.removes, plan.shifts], g, i;
    for (g = 0; g < groups.length; g++) {
        for (i = 0; i < groups[g].length; i++) {
            var r = groups[g][i];
            var track = _nimbusCutsTrack(seq, r.type, Number(r.index));
            var label = _nimbusCutsLabel(r.type, Number(r.index));
            if (!track) out.problems.push(label + " does not exist");
            else if (_nimbusCutsLocked(track)) out.problems.push(label + " is locked");
        }
    }
    return out.problems.length === 0;
}

function nimbusCutsApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson)); } catch (e) { return _err("Invalid cuts plan: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    plan.razors = plan.razors || []; plan.removes = plan.removes || []; plan.shifts = plan.shifts || [];
    var out = { razors: [], removed: [], shifted: [], problems: [], undoSteps: 0, verified: false, razorForm: null, rippleMethod: null };
    var tol = _nimbusCutsTol(seq), i;
    if (!_nimbusCutsPreflight(seq, plan, out)) return _ok(out);
    for (i = 0; i < plan.razors.length; i++) { if (!_nimbusCutsRazor(seq, plan.razors[i], tol, out)) return _ok(out); }
    for (i = 0; i < plan.removes.length; i++) { if (!_nimbusCutsRemove(seq, plan.removes[i], tol, out)) return _ok(out); }
    for (i = 0; i < plan.shifts.length; i++) { if (!_nimbusCutsShift(seq, plan.shifts[i], tol, out)) return _ok(out); }
    out.verified = out.problems.length === 0;
    return _ok(out);
}
