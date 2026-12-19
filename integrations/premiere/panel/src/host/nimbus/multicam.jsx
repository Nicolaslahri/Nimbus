// Nimbus multicam skill (editing/multicam.py): cut stacked camera tracks by a switch plan, in ONE call.
// ES3 ExtendScript. Plan = { cams:[videoTrackIndex,...], segments:[{start,end,cam}] }  (cam = video track index, 0-based)
//   1. razor every camera track where a switch happens (only the two cameras involved, and the range edges)
//   2. enable the clip of the chosen camera and disable the others in every segment (clip.disabled)
//   3. read it all back: each segment must show exactly its camera
// Razor + verify idea adapted from nimbus/cuts.jsx (this repo); stacked-track switching after hetpatel-11/adobe_premiere_pro_mcp (MIT).

var NIMBUS_MC_TICKS = 254016000000;

function _nimbusMcTrack(seq, index) {
    var tracks = seq.videoTracks;
    if (!tracks || index < 0 || index >= tracks.numTracks) return null;
    return tracks[index];
}

// Half a frame: how close two times must be to count as the same edit point.
function _nimbusMcTol(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? NIMBUS_MC_TICKS / tb : 30;
    return Math.max(0.001, 0.45 / fps);
}

function _nimbusMcTicks(seq, time) {
    var ticks = Math.round(time * NIMBUS_MC_TICKS);
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (tb > 0) ticks = Math.round(ticks / tb) * tb;
    return String(ticks);
}

function _nimbusMcRows(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end), off: !!_nimbusTry(function () { return c.disabled; }, false) });
    }
    return rows;
}

// Split the clip under `time` on one video track. Already an edit there: fine (returns "none").
function _nimbusMcRazor(seq, index, time, tol, out) {
    var label = "V" + (index + 1);
    var track = _nimbusMcTrack(seq, index);
    var rows = _nimbusMcRows(track), hit = false, i;
    for (i = 0; i < rows.length; i++) {
        if (time > rows[i].start + tol && time < rows[i].end - tol) hit = true;
    }
    if (!hit) return true;
    try {
        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        var qt = qeSeq.getVideoTrackAt(index);
        if (!qt || !qt.razor) { out.problems.push(label + ": Premiere's razor is not available"); return false; }
        qt.razor(_nimbusMcTicks(seq, time));
    } catch (e) { out.problems.push(label + ": razor failed (" + (e.message || e) + ")"); return false; }
    var after = _nimbusMcRows(track), edge = false;
    for (i = 0; i < after.length; i++) { if (Math.abs(after[i].start - time) <= tol) edge = true; }
    if (after.length !== rows.length + 1 || !edge) {
        out.problems.push(label + ": the cut at " + time + " s could not be verified");
        return false;
    }
    out.razors++;
    out.undoSteps++;
    return true;
}

// The segment a time falls in, or -1.
function _nimbusMcSegmentAt(segs, t) {
    for (var i = 0; i < segs.length; i++) {
        if (t >= segs[i].start && t < segs[i].end) return i;
    }
    return -1;
}

function nimbusMulticamApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson)); } catch (e) { return _err("Invalid multicam plan: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var segs = plan.segments || [], cams = plan.cams || [], i, j, k;
    var out = { razors: 0, enabled: 0, disabled: 0, switches: 0, uncovered: [], problems: [], undoSteps: 0, verified: false };
    if (!segs.length || cams.length < 2) return _err("The plan needs at least two cameras and one segment");
    var tol = _nimbusMcTol(seq);
    // Preflight: every camera track exists and is unlocked; segments are in order.
    for (i = 0; i < cams.length; i++) {
        var tr = _nimbusMcTrack(seq, Number(cams[i]));
        if (!tr) out.problems.push("V" + (Number(cams[i]) + 1) + " does not exist");
        else if (_nimbusTry(function () { return tr.isLocked(); }, false)) out.problems.push("V" + (Number(cams[i]) + 1) + " is locked");
    }
    for (i = 0; i < segs.length; i++) {
        segs[i].start = Number(segs[i].start); segs[i].end = Number(segs[i].end); segs[i].cam = Number(segs[i].cam);
        if (!(segs[i].end > segs[i].start)) out.problems.push("segment " + (i + 1) + " is empty");
        if (i > 0 && segs[i].start < segs[i - 1].end - tol) out.problems.push("segments overlap at " + segs[i].start + " s");
        var known = false;
        for (j = 0; j < cams.length; j++) { if (Number(cams[j]) === segs[i].cam) known = true; }
        if (!known) out.problems.push("segment " + (i + 1) + " uses a camera that is not in the plan");
    }
    if (out.problems.length) return _ok(out);

    // 1. razors: the first and last edge on the cameras there, and each switch on the two cameras involved.
    var want = {}, list = [];
    function need(cam, t) {
        var key = cam + "@" + Math.round(t * 1000);
        if (!want[key]) { want[key] = true; list.push({ cam: cam, time: t }); }
    }
    // Range edges on every camera, so a long clip is never switched off outside the cut range.
    for (j = 0; j < cams.length; j++) { need(Number(cams[j]), segs[0].start); need(Number(cams[j]), segs[segs.length - 1].end); }
    for (i = 0; i + 1 < segs.length; i++) {
        var edge = segs[i].end;
        need(segs[i].cam, edge); need(segs[i + 1].cam, edge);
        // A gap between segments: the cameras still need the cut at the start of the next one.
        if (segs[i + 1].start - segs[i].end > tol) { need(segs[i + 1].cam, segs[i + 1].start); }
    }
    for (i = 0; i < list.length; i++) {
        if (!_nimbusMcRazor(seq, list[i].cam, list[i].time, tol, out)) return _ok(out);
    }

    // 2. states: a clip is on when the segment at its middle uses this camera.
    for (j = 0; j < cams.length; j++) {
        var cam = Number(cams[j]);
        var rows = _nimbusMcRows(_nimbusMcTrack(seq, cam));
        for (k = 0; k < rows.length; k++) {
            var mid = (rows[k].start + rows[k].end) / 2;
            var si = _nimbusMcSegmentAt(segs, mid);
            if (si < 0) continue;                       // outside the cut range: leave it alone
            var wantOff = (segs[si].cam !== cam);
            if (rows[k].off === wantOff) continue;
            try { rows[k].clip.disabled = wantOff; } catch (e2) {
                out.problems.push("V" + (cam + 1) + ": could not " + (wantOff ? "disable" : "enable") + " the clip at " + rows[k].start + " s (" + (e2.message || e2) + ")");
                return _ok(out);
            }
            if (!!_nimbusTry(function () { return rows[k].clip.disabled; }, !wantOff) !== wantOff) {
                out.problems.push("V" + (cam + 1) + ": the clip at " + rows[k].start + " s would not " + (wantOff ? "switch off" : "switch on"));
                return _ok(out);
            }
            out.undoSteps++;
            if (wantOff) out.disabled++; else out.enabled++;
        }
    }

    // 3. read back: in every segment the chosen camera shows and no other camera does.
    for (i = 0; i < segs.length; i++) {
        var probe = (segs[i].start + segs[i].end) / 2;
        var shown = 0, covered = false;
        for (j = 0; j < cams.length; j++) {
            var cr = _nimbusMcRows(_nimbusMcTrack(seq, Number(cams[j])));
            for (k = 0; k < cr.length; k++) {
                if (probe >= cr[k].start && probe < cr[k].end) {
                    if (Number(cams[j]) === segs[i].cam) {
                        covered = true;
                        if (cr[k].off) out.problems.push("V" + (segs[i].cam + 1) + " is still off at " + segs[i].start + " s");
                        // The enabled clip must not run past the segment it was cut for.
                        else if (cr[k].start < segs[i].start - tol || cr[k].end > segs[i].end + tol) {
                            if (i + 1 < segs.length && segs[i + 1].cam === segs[i].cam) { /* same camera continues: fine */ }
                            else if (i > 0 && segs[i - 1].cam === segs[i].cam) { /* same camera before: fine */ }
                            else out.problems.push("V" + (segs[i].cam + 1) + " clip at " + cr[k].start + " s runs outside its segment");
                        }
                    } else if (!cr[k].off) { shown++; out.problems.push("V" + (Number(cams[j]) + 1) + " still shows at " + segs[i].start + " s"); }
                }
            }
        }
        if (!covered) out.uncovered.push({ start: segs[i].start, end: segs[i].end, cam: segs[i].cam });
        if (i > 0 && segs[i].cam !== segs[i - 1].cam) out.switches++;
    }
    out.verified = out.problems.length === 0 && out.uncovered.length === 0;
    return _ok(out);
}
