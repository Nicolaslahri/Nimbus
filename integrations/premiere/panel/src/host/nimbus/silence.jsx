// Nimbus silence skill (editing/silence.py): cut pauses out of the timeline in sync on every track.
// ES3 ExtendScript. Three calls, all driven by a list of cuts [[startSec, endSec], ...] (frame-exact, non-overlapping):
//   nimbusSilenceDuplicate  copy the active sequence and open the copy (so the original is never touched)
//   nimbusSilenceCut        razor every unlocked track at each cut edge, then delete the clips inside the cuts (no ripple)
//   nimbusSilenceShift      close the holes on ONE track: every clip moves left by the total length of the cuts before it
// Razor + timing-write + verify ideas adapted from nimbus/cuts.jsx and premiere.jsx _mcpWriteClipTiming
// (ayushozha/AdobePremiereProMCP, MIT). Everything is read back; problems come back in `problems`, never silently.

var NIMBUS_SILENCE_TICKS = 254016000000;

function _nimbusSilenceLabel(type, index) { return (type === "audio" ? "A" : "V") + (index + 1); }

function _nimbusSilenceTracks(seq, type) { return type === "audio" ? seq.audioTracks : seq.videoTracks; }

// Half a frame: how close two times must be to count as "the same edit point".
function _nimbusSilenceTol(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? NIMBUS_SILENCE_TICKS / tb : 30;
    return Math.max(0.001, 0.45 / fps);
}

// Seconds -> tick string on the sequence frame grid (QE razor wants ticks).
function _nimbusSilenceTicks(seq, time) {
    var ticks = Math.round(time * NIMBUS_SILENCE_TICKS);
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (tb > 0) ticks = Math.round(ticks / tb) * tb;
    return String(ticks);
}

function _nimbusSilenceRows(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end) });
    }
    rows.sort(function (a, b) { return a.start - b.start; });
    return rows;
}

function _nimbusSilenceLocked(track) { return !!_nimbusTry(function () { return track.isLocked(); }, false); }

function _nimbusSilenceParse(cutsJson, out) {
    var cuts;
    try { cuts = JSON.parse(String(cutsJson)); } catch (e) { out.problems.push("Invalid cuts: " + e.message); return null; }
    var clean = [], i;
    for (i = 0; i < cuts.length; i++) {
        var a = Number(cuts[i][0]), b = Number(cuts[i][1]);
        if (isNaN(a) || isNaN(b) || b <= a) { out.problems.push("Bad cut " + (i + 1)); return null; }
        clean.push([a, b]);
    }
    clean.sort(function (x, y) { return x[0] - y[0]; });
    for (i = 1; i < clean.length; i++) {
        if (clean[i][0] < clean[i - 1][1] - 0.0005) { out.problems.push("Cuts overlap near " + clean[i][0] + " s"); return null; }
    }
    return clean;
}

function _nimbusSilenceInCut(cuts, start, end, tol) {
    for (var i = 0; i < cuts.length; i++) {
        if (start >= cuts[i][0] - tol && end <= cuts[i][1] + tol) return i;
    }
    return -1;
}

// Locked tracks that hold anything after the first cut would drift out of sync, so nothing is touched.
function _nimbusSilencePreflight(seq, cuts, out) {
    var kinds = ["video", "audio"], k, t, i, first = cuts[0][0];
    for (k = 0; k < kinds.length; k++) {
        var tracks = _nimbusSilenceTracks(seq, kinds[k]);
        for (t = 0; t < tracks.numTracks; t++) {
            if (!_nimbusSilenceLocked(tracks[t])) continue;
            var rows = _nimbusSilenceRows(tracks[t]);
            for (i = 0; i < rows.length; i++) {
                if (rows[i].end > first + 0.001) {
                    out.problems.push(_nimbusSilenceLabel(kinds[k], t) + " is locked and has clips after the first cut: unlock it first");
                    break;
                }
            }
        }
    }
    return out.problems.length === 0;
}

function nimbusSilenceDuplicate(sequenceID, newName) {
    if (!app.project) return _err("No project is open");
    var src = null, i, want = String(sequenceID || "");
    for (i = 0; i < app.project.sequences.numSequences; i++) {
        if (String(app.project.sequences[i].sequenceID || "") === want) { src = app.project.sequences[i]; break; }
    }
    if (!src) src = app.project.activeSequence;
    if (!src) return _err("No active sequence: open a sequence in the timeline");
    var srcID = String(src.sequenceID || "");
    var before = _mcpCaptureSequenceIds();
    var beforeCount = app.project.sequences.numSequences;
    var res;
    try { res = src.clone(); } catch (e) { return _err("Premiere could not duplicate the sequence: " + e.message); }
    if (res === false) return _err("Premiere refused to duplicate the sequence");
    if (app.project.sequences.numSequences !== beforeCount + 1) return _err("Duplicate did not add exactly one sequence");
    var copy = null;
    for (i = 0; i < app.project.sequences.numSequences; i++) {
        var id = String(app.project.sequences[i].sequenceID || "");
        if (id && !before[id]) { copy = app.project.sequences[i]; break; }
    }
    if (!copy || String(copy.sequenceID || "") === srcID) return _err("Could not find the duplicated sequence");
    var problems = [];
    newName = String(newName || "");
    if (newName) {
        try { copy.name = newName; } catch (e2) { problems.push("rename refused"); }
        if (String(copy.name || "") !== newName) problems.push("name not applied");
    }
    var act = _mcpActivateSequenceAndVerify(copy);
    if (act.error) problems.push(act.error);
    var active = app.project.activeSequence;
    var opened = !!active && String(active.sequenceID || "") === String(copy.sequenceID || "");
    if (!opened) problems.push("the copy is not the open sequence");
    return _ok({ id: String(copy.sequenceID || ""), name: String(copy.name || ""), sourceId: srcID, opened: opened,
        problems: problems, verified: problems.length === 0 });
}

// Razor every unlocked track at the cut edges, then delete what lies inside the cuts (no ripple).
function nimbusSilenceCut(cutsJson) {
    var out = { razored: 0, removed: 0, problems: [], verified: false };
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var cuts = _nimbusSilenceParse(cutsJson, out);
    if (!cuts || !cuts.length) return _ok(out);
    if (!_nimbusSilencePreflight(seq, cuts, out)) return _ok(out);
    var tol = _nimbusSilenceTol(seq);
    var edges = [], kinds = ["video", "audio"], k, t, i, c, e;
    for (i = 0; i < cuts.length; i++) { edges.push(cuts[i][0]); edges.push(cuts[i][1]); }
    for (k = 0; k < kinds.length; k++) {
        var tracks = _nimbusSilenceTracks(seq, kinds[k]);
        for (t = 0; t < tracks.numTracks; t++) {
            var tr = tracks[t];
            var label = _nimbusSilenceLabel(kinds[k], t);
            if (_nimbusSilenceLocked(tr)) continue;
            // 1. razor at every cut edge that falls inside a clip of this track
            for (e = 0; e < edges.length; e++) {
                var rows = _nimbusSilenceRows(tr), hit = false;
                for (i = 0; i < rows.length; i++) { if (edges[e] > rows[i].start + tol && edges[e] < rows[i].end - tol) hit = true; }
                if (!hit) continue;
                try {
                    app.enableQE();
                    var qeSeq = qe.project.getActiveSequence();
                    var qt = (kinds[k] === "audio") ? qeSeq.getAudioTrackAt(t) : qeSeq.getVideoTrackAt(t);
                    if (!qt || !qt.razor) { out.problems.push(label + ": Premiere's razor is not available"); return _ok(out); }
                    qt.razor(_nimbusSilenceTicks(seq, edges[e]));
                } catch (err) { out.problems.push(label + ": razor failed (" + (err.message || err) + ")"); return _ok(out); }
                var after = _nimbusSilenceRows(tr), edge = false;
                for (i = 0; i < after.length; i++) { if (Math.abs(after[i].start - edges[e]) <= tol) edge = true; }
                if (after.length !== rows.length + 1 || !edge) {
                    out.problems.push(label + ": the cut at " + edges[e] + " s could not be verified");
                    return _ok(out);
                }
                out.razored++;
            }
            // 2. delete the clips inside the cuts, rightmost first, re-reading after each delete
            var guard = 0;
            while (guard++ < 5000) {
                var cur = _nimbusSilenceRows(tr), pick = -1;
                for (i = cur.length - 1; i >= 0; i--) {
                    if (_nimbusSilenceInCut(cuts, cur[i].start, cur[i].end, tol) >= 0) { pick = i; break; }
                }
                if (pick < 0) break;
                try { cur[pick].clip.remove(false, true); } catch (err2) { out.problems.push(label + ": delete failed (" + (err2.message || err2) + ")"); return _ok(out); }
                var left = _nimbusSilenceRows(tr).length;
                if (left >= cur.length) { out.problems.push(label + ": a clip would not delete"); return _ok(out); }
                out.removed += cur.length - left;
            }
            // 3. nothing may still overlap a cut
            var fin = _nimbusSilenceRows(tr);
            for (i = 0; i < fin.length; i++) {
                for (c = 0; c < cuts.length; c++) {
                    if (fin[i].start < cuts[c][1] - tol && fin[i].end > cuts[c][0] + tol) {
                        out.problems.push(label + ": a clip still overlaps the cut at " + cuts[c][0] + " s");
                        return _ok(out);
                    }
                }
            }
        }
    }
    out.verified = true;
    return _ok(out);
}

// Write all four timing fields of a clip (order chosen so start never passes end), like premiere.jsx does.
function _nimbusSilenceWrite(clip, st) {
    var curOut = _nimbusSecs(clip.outPoint);
    if (st.inPoint >= curOut) { clip.outPoint = _secondsToTime(st.outPoint); clip.inPoint = _secondsToTime(st.inPoint); }
    else { clip.inPoint = _secondsToTime(st.inPoint); clip.outPoint = _secondsToTime(st.outPoint); }
    var curEnd = _nimbusSecs(clip.end);
    if (st.start >= curEnd) { clip.end = _secondsToTime(st.end); clip.start = _secondsToTime(st.start); }
    else { clip.start = _secondsToTime(st.start); clip.end = _secondsToTime(st.end); }
}

function _nimbusSilenceReadClip(clip) {
    return { start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end), inPoint: _nimbusSecs(clip.inPoint), outPoint: _nimbusSecs(clip.outPoint) };
}

// Close the holes on one track: each clip moves left once, by the total length of the cuts before it.
function nimbusSilenceShift(cutsJson, type, index) {
    var out = { moved: 0, problems: [], verified: false };
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var cuts = _nimbusSilenceParse(cutsJson, out);
    if (!cuts || !cuts.length) return _ok(out);
    var kind = (String(type) === "audio") ? "audio" : "video";
    var tracks = _nimbusSilenceTracks(seq, kind);
    var idx = Number(index);
    var label = _nimbusSilenceLabel(kind, idx);
    if (isNaN(idx) || idx < 0 || idx >= tracks.numTracks) { out.problems.push(label + " does not exist"); return _ok(out); }
    var tr = tracks[idx];
    if (_nimbusSilenceLocked(tr)) { out.verified = true; out.skipped = "locked"; return _ok(out); }
    var tol = _nimbusSilenceTol(seq);
    var rows = _nimbusSilenceRows(tr), i, c;
    for (i = 0; i < rows.length; i++) {
        for (c = 0; c < cuts.length; c++) {
            if (rows[i].start < cuts[c][1] - tol && rows[i].end > cuts[c][0] + tol) {
                out.problems.push(label + ": a clip still overlaps the cut at " + cuts[c][0] + " s");
                return _ok(out);
            }
        }
    }
    // Left to right so a clip only ever moves into space that is already empty.
    for (i = 0; i < rows.length; i++) {
        var shift = 0;
        for (c = 0; c < cuts.length; c++) { if (cuts[c][1] <= rows[i].start + tol) shift += cuts[c][1] - cuts[c][0]; }
        if (shift < tol) continue;
        var clip = rows[i].clip;
        var old = _nimbusSilenceReadClip(clip);
        var want = { start: old.start - shift, end: old.end - shift, inPoint: old.inPoint, outPoint: old.outPoint };
        var ok = true;
        try {
            _nimbusSilenceWrite(clip, want);
            var got = _nimbusSilenceReadClip(clip);
            var speed = Math.abs(Number(_nimbusTry(function () { return clip.getSpeed(); }, 1))) || 1;
            var srcTol = tol * Math.max(1, speed);
            ok = Math.abs(got.start - want.start) <= tol && Math.abs(got.end - want.end) <= tol &&
                Math.abs(got.inPoint - want.inPoint) <= srcTol && Math.abs(got.outPoint - want.outPoint) <= srcTol;
        } catch (e) { ok = false; }
        if (!ok) {
            try { _nimbusSilenceWrite(clip, old); } catch (e2) {}
            out.problems.push(label + ": could not move the clip at " + old.start + " s (restored it)");
            return _ok(out);
        }
        out.moved++;
    }
    out.verified = true;
    return _ok(out);
}
