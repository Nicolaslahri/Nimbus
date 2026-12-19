// Nimbus fillers skill (editing/fillers.py). ES3 ExtendScript: no let/const/arrows/ES5 array methods.
// Two functions, one bridge round trip each:
//   nimbusFillersDuplicate  clone the active sequence, open the copy, check it is the active one
//   nimbusFillersApply      cut many ranges out of several tracks, close each hole (ripple), add short audio crossfades
// Plan = { ranges:[{start,end}], tracks:[{type,index}], fadeFrames:N }. Times are timeline seconds, ascending,
// not overlapping. Razor, remove, move and verify steps adapted from cuts.jsx / premiere.jsx (ayushozha/AdobePremiereProMCP, MIT).
//   1. razor every range edge on every listed track (QE razor, verified by counting clips)
//   2. delete the clips that now lie inside a range
//   3. move every later clip left by the total length of the ranges before it (each clip is written once and read back)
//   4. audio tracks only: a Constant Power crossfade at the start of each joined piece, when the pieces are long enough

var NIMBUS_FILLERS_TICKS = 254016000000;

function _nimbusFillersLabel(type, index) { return (type === "audio" ? "A" : "V") + (index + 1); }

function _nimbusFillersTrack(seq, type, index) {
    var tracks = (type === "audio") ? seq.audioTracks : seq.videoTracks;
    if (!tracks || index < 0 || index >= tracks.numTracks) return null;
    return tracks[index];
}

function _nimbusFillersFps(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return tb > 0 ? NIMBUS_FILLERS_TICKS / tb : 30;
}

// Half a frame: how close two times must be to count as "the same edit point".
function _nimbusFillersTol(seq) { return Math.max(0.001, 0.45 / _nimbusFillersFps(seq)); }

// Seconds -> tick string on the sequence frame grid (QE razor wants ticks).
function _nimbusFillersTicks(seq, time) {
    var ticks = Math.round(time * NIMBUS_FILLERS_TICKS);
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (tb > 0) ticks = Math.round(ticks / tb) * tb;
    return String(ticks);
}

function _nimbusFillersRows(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, index: i, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end) });
    }
    rows.sort(function (a, b) { return a.start - b.start; });
    return rows;
}

// Split the clip under `time` on one track. A time that already is an edit is fine.
function _nimbusFillersRazor(seq, type, index, time, tol, out) {
    var label = _nimbusFillersLabel(type, index);
    var track = _nimbusFillersTrack(seq, type, index);
    var rows = _nimbusFillersRows(track), i, hit = false;
    for (i = 0; i < rows.length; i++) { if (time > rows[i].start + tol && time < rows[i].end - tol) hit = true; }
    if (!hit) return true;
    var rz = _nimbusRazorAt(seq, type, index, time);
    if (!rz.ok) { out.problems.push(label + ": razor failed (" + rz.error + ")"); return false; }
    if (rz.form !== "none") out.razorForm = rz.form;
    out.undoSteps += (rz.undoSteps || 1) - 1;
    var after = _nimbusFillersRows(track), edge = false, snapped = _nimbusRazorSnapSeconds(seq, time);
    for (i = 0; i < after.length; i++) { if (Math.abs(after[i].start - snapped) <= tol) edge = true; }
    if (after.length !== rows.length + 1 || !edge) {
        out.problems.push(label + ": the cut at " + time + " s could not be verified");
        return false;
    }
    out.undoSteps++;
    return true;
}

// Delete (no ripple) every clip lying inside one range on one track; then check nothing is left inside.
function _nimbusFillersRemove(seq, type, index, range, tol, out) {
    var label = _nimbusFillersLabel(type, index);
    var track = _nimbusFillersTrack(seq, type, index);
    var guard = 0, i, rows, pick;
    while (guard++ < 2000) {
        rows = _nimbusFillersRows(track);
        pick = -1;
        for (i = rows.length - 1; i >= 0; i--) {
            if (rows[i].start >= range.start - tol && rows[i].end <= range.end + tol) { pick = i; break; }
        }
        if (pick < 0) break;
        try { rows[pick].clip.remove(false, true); } catch (e) { out.problems.push(label + ": delete failed (" + (e.message || e) + ")"); return false; }
        out.undoSteps++;
        if (_nimbusFillersRows(track).length >= rows.length) { out.problems.push(label + ": a clip would not delete"); return false; }
        out.removedClips++;
    }
    rows = _nimbusFillersRows(track);
    for (i = 0; i < rows.length; i++) {
        if (rows[i].start < range.end - tol && rows[i].end > range.start + tol) {
            out.problems.push(label + ": a clip still overlaps " + range.start + "-" + range.end + " s");
            return false;
        }
    }
    return true;
}

function _nimbusFillersRead(clip) {
    return { start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end), inPoint: _nimbusSecs(clip.inPoint), outPoint: _nimbusSecs(clip.outPoint) };
}

// Write all four timing fields (order chosen so start never passes end), like cuts.jsx does.
function _nimbusFillersWrite(clip, st) {
    var curOut = _nimbusSecs(clip.outPoint);
    if (st.inPoint >= curOut) { clip.outPoint = _secondsToTime(st.outPoint); clip.inPoint = _secondsToTime(st.inPoint); }
    else { clip.inPoint = _secondsToTime(st.inPoint); clip.outPoint = _secondsToTime(st.outPoint); }
    var curEnd = _nimbusSecs(clip.end);
    if (st.start >= curEnd) { clip.end = _secondsToTime(st.end); clip.start = _secondsToTime(st.start); }
    else { clip.start = _secondsToTime(st.start); clip.end = _secondsToTime(st.end); }
}

function _nimbusFillersMatches(clip, want, tol) {
    var got = _nimbusFillersRead(clip);
    var speed = Math.abs(Number(_nimbusTry(function () { return clip.getSpeed(); }, 1))) || 1;
    var srcTol = tol * Math.max(1, speed);
    return Math.abs(got.start - want.start) <= tol && Math.abs(got.end - want.end) <= tol &&
        Math.abs(got.inPoint - want.inPoint) <= srcTol && Math.abs(got.outPoint - want.outPoint) <= srcTol;
}

// How far a clip starting at `start` moves left: the total length of the ranges that end before it.
function _nimbusFillersDelta(ranges, start, tol) {
    var d = 0;
    for (var i = 0; i < ranges.length; i++) { if (ranges[i].end <= start + tol) d += ranges[i].end - ranges[i].start; }
    return d;
}

// Move every clip after the first range left, once each, left to right; each move is read back.
function _nimbusFillersShift(seq, type, index, ranges, tol, out) {
    var label = _nimbusFillersLabel(type, index);
    // Native ripple first (02_ripple.jsx, P04), right to left so earlier ranges keep their times. If one range
    // fails, the ranges to its right are already closed; the rewrite below handles only the rest.
    if (typeof _nimbusRippleClose === "function") {
        var k, natMoved = 0;
        for (k = ranges.length - 1; k >= 0; k--) {
            var rc = null;
            try { rc = _nimbusRippleClose(seq, type, index, ranges[k].start, ranges[k].end); } catch (eRc) { rc = null; }
            if (!rc || !rc.ok) break;
            natMoved += Number(rc.moved) || 0;
            out.undoSteps += Number(rc.moved) || 1;
            out.rippleMethod = rc.method;
        }
        out.movedClips += natMoved;
        if (k < 0) return true;
        ranges = ranges.slice(0, k + 1);
    }
    var rows = _nimbusFillersRows(_nimbusFillersTrack(seq, type, index));
    var moved = 0;
    for (var i = 0; i < rows.length; i++) {
        var delta = _nimbusFillersDelta(ranges, rows[i].start, tol);
        if (delta <= 0) continue;
        var old = _nimbusFillersRead(rows[i].clip);
        var want = { start: old.start - delta, end: old.end - delta, inPoint: old.inPoint, outPoint: old.outPoint };
        var ok = true;
        try { _nimbusFillersWrite(rows[i].clip, want); ok = _nimbusFillersMatches(rows[i].clip, want, tol); } catch (e) { ok = false; }
        if (!ok) {
            try { _nimbusFillersWrite(rows[i].clip, old); } catch (e2) {}
            out.problems.push(label + ": could not move the clip at " + old.start + " s up (restored it)");
            return false;
        }
        moved++;
        out.undoSteps++;
    }
    out.movedClips += moved;
    return true;
}

// Constant Power crossfade at the start of the piece that follows each join, working right to left so
// QE item numbers on the left stay valid. Failing here never undoes the cuts; it is reported.
function _nimbusFillersFades(seq, type, index, ranges, fadeFrames, tol, out) {
    var label = _nimbusFillersLabel(type, index);
    var fps = _nimbusFillersFps(seq);
    var want = fadeFrames / fps;
    var track = _nimbusFillersTrack(seq, type, index);
    var joins = [], acc = 0, k;
    for (k = 0; k < ranges.length; k++) { joins.push(ranges[k].start - acc); acc += ranges[k].end - ranges[k].start; }
    var qeTrack = null, tr = null;
    for (k = joins.length - 1; k >= 0; k--) {
        var rows = _nimbusFillersRows(track), at = -1, i;
        for (i = 1; i < rows.length; i++) {
            if (Math.abs(rows[i].start - joins[k]) <= tol && Math.abs(rows[i - 1].end - joins[k]) <= tol) { at = i; break; }
        }
        if (at < 0) { out.fades.skipped++; continue; }
        var room = Math.min(rows[at].end - rows[at].start, rows[at - 1].end - rows[at - 1].start) / 2;
        var dur = Math.min(want, room);
        if (dur < 1.0 / fps - 0.0005) { out.fades.skipped++; continue; }
        try {
            if (!qeTrack) {
                app.enableQE();
                var qeSeq = qe.project.getActiveSequence();
                qeTrack = qeSeq.getAudioTrackAt(index);
                tr = qe.project.getAudioTransitionByName("Constant Power");
            }
            if (!qeTrack || !tr) { out.fades.failed++; out.fades.note = "Premiere has no Constant Power audio transition to use"; continue; }
            var timing = _qeTransitionDurationSpec(seq, dur);
            if (timing.error) { out.fades.failed++; out.fades.note = timing.error; continue; }
            var before = track.transitions ? track.transitions.numItems : -1;
            qeTrack.getItemAt(rows[at].index).addTransition(tr, true, timing.qeDuration);
            var after = track.transitions ? track.transitions.numItems : -1;
            if (before >= 0 && after !== before + 1) { out.fades.failed++; continue; }
            out.fades.applied++;
            out.undoSteps++;
        } catch (e) { out.fades.failed++; out.fades.note = String(e.message || e); }
    }
    out.fades.tracks.push(label);
}

function nimbusFillersApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson)); } catch (e) { return _err("Invalid fillers plan: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var ranges = plan.ranges || [], tracks = plan.tracks || [], fadeFrames = Number(plan.fadeFrames) || 0;
    var out = { problems: [], undoSteps: 0, removedClips: 0, movedClips: 0, removedSeconds: 0, verified: false, razorForm: null, rippleMethod: null,
                fades: { applied: 0, skipped: 0, failed: 0, tracks: [], note: "" } };
    var tol = _nimbusFillersTol(seq), i, t, tk;
    if (!ranges.length) { out.problems.push("nothing to cut"); return _ok(out); }
    ranges.sort(function (a, b) { return a.start - b.start; });
    for (i = 0; i < ranges.length; i++) {
        if (!(ranges[i].end > ranges[i].start) || (i > 0 && ranges[i].start < ranges[i - 1].end - tol)) {
            out.problems.push("the ranges overlap or are empty"); return _ok(out);
        }
        out.removedSeconds += ranges[i].end - ranges[i].start;
    }
    // Every track must exist and be unlocked before anything changes.
    for (t = 0; t < tracks.length; t++) {
        tk = _nimbusFillersTrack(seq, tracks[t].type, Number(tracks[t].index));
        var lab = _nimbusFillersLabel(tracks[t].type, Number(tracks[t].index));
        if (!tk) out.problems.push(lab + " does not exist");
        else if (_nimbusTry(function () { return tk.isLocked(); }, false)) out.problems.push(lab + " is locked");
    }
    if (out.problems.length) return _ok(out);
    // 1. razor every edge, 2. delete what is inside, 3. close the holes
    for (t = 0; t < tracks.length; t++) {
        for (i = ranges.length - 1; i >= 0; i--) {
            if (!_nimbusFillersRazor(seq, tracks[t].type, Number(tracks[t].index), ranges[i].end, tol, out)) return _ok(out);
            if (!_nimbusFillersRazor(seq, tracks[t].type, Number(tracks[t].index), ranges[i].start, tol, out)) return _ok(out);
        }
    }
    for (t = 0; t < tracks.length; t++) {
        for (i = ranges.length - 1; i >= 0; i--) {
            if (!_nimbusFillersRemove(seq, tracks[t].type, Number(tracks[t].index), ranges[i], tol, out)) return _ok(out);
        }
    }
    for (t = 0; t < tracks.length; t++) {
        if (!_nimbusFillersShift(seq, tracks[t].type, Number(tracks[t].index), ranges, tol, out)) return _ok(out);
    }
    // 4. short audio crossfades on the joins
    if (fadeFrames > 0) {
        for (t = 0; t < tracks.length; t++) {
            if (tracks[t].type === "audio") _nimbusFillersFades(seq, "audio", Number(tracks[t].index), ranges, fadeFrames, tol, out);
        }
    }
    out.verified = out.problems.length === 0;
    return _ok(out);
}

// Clone the active sequence, name the copy, open it and check it really is the active one.
function nimbusFillersDuplicate(suffix) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var srcId = String(_nimbusTry(function () { return seq.sequenceID; }, ""));
    var srcName = String(seq.name), srcIndex = -1, i;
    for (i = 0; i < app.project.sequences.numSequences; i++) {
        if (String(app.project.sequences[i].sequenceID) === srcId) srcIndex = i;
    }
    if (srcIndex < 0) return _err("Could not find the active sequence in the project");
    var made;
    try { made = JSON.parse(duplicateSequence(srcIndex)); } catch (e) { return _err("Duplicating the sequence failed: " + e.message); }
    if (!made.success) return _err(made.error || "Duplicating the sequence failed");
    var newIndex = Number(made.data.newIndex), copy = app.project.sequences[newIndex];
    if (!copy) return _err("The copy of the sequence could not be found");
    var wanted = srcName + String(suffix || " - no fillers");
    try { copy.name = wanted; } catch (e2) {}
    var opened;
    try { opened = JSON.parse(setActiveSequence(newIndex)); } catch (e3) { return _err("Could not open the copy: " + e3.message); }
    if (!opened.success) return _err(opened.error || "Could not open the copy");
    var active = app.project.activeSequence;
    var newId = String(_nimbusTry(function () { return copy.sequenceID; }, ""));
    if (!active || String(active.sequenceID) !== newId || newId === srcId) return _err("The copy did not become the active sequence");
    return _ok({ sourceName: srcName, sourceId: srcId, name: String(active.name), id: newId, index: newIndex, active: true });
}
