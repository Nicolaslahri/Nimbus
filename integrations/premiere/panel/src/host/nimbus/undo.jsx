// Nimbus undo skill: step Premiere's undo/redo N times in ONE round trip and report the timeline before and after,
// so the Python side can verify the change really happened. ES3 ExtendScript (no let/const/arrows).
// Relies on nimbusTimeline (00_core.jsx) and undo()/redo() (premiere.jsx).

function _nimbusUndoSnapshot() {
    var raw = null, parsed = null;
    try { raw = nimbusTimeline(); parsed = JSON.parse(raw); } catch (e) { return null; }
    return (parsed && parsed.success) ? parsed.data : null;
}

// Project.path is the documented property; documentPath exists on newer builds. Both are full file paths.
function _nimbusUndoProject() {
    var p = "";
    try { p = String(app.project.path || app.project.documentPath || ""); } catch (e) {}
    return p;
}
function _nimbusUndoNorm(p) { return String(p).replace(/\\/g, "/").toLowerCase(); }

// A cheap signature of the edit (clip names/starts/ends/in-points/enabled per track) plus the project dirty flag, read after
// every step so the caller can tell which steps really changed the sequence. The Python side compares whole timelines;
// this one only has to differ when the edit differs.
// UNVERIFIED: app.project.dirty (documented as read-only boolean in newer builds; older ones lack it -> null).
function _nimbusUndoSig() {
    var out = { sig: "", dirty: null };
    try { out.dirty = (app.project.dirty === undefined) ? null : !!app.project.dirty; } catch (e0) {}
    try {
        var seq = app.project.activeSequence, parts = [seq.sequenceID], kinds = ["videoTracks", "audioTracks"];
        for (var k = 0; k < 2; k++) {
            var tracks = seq[kinds[k]];
            for (var t = 0; t < tracks.numTracks; t++) {
                var cl = tracks[t].clips;
                for (var c = 0; c < cl.numItems; c++) {
                    var x = cl[c];
                    parts.push(k + ":" + t + ":" + x.name + ":" + x.start.seconds + ":" + x.end.seconds + ":" + x.inPoint.seconds + ":" + (x.disabled ? 1 : 0));
                }
            }
        }
        // sequence markers too: a marker add/remove is a real undo step that leaves every clip untouched
        // UNVERIFIED: Marker.start.seconds on every build (getFirstMarker/getNextMarker are documented).
        try {
            var mk = seq.markers.getFirstMarker(), mparts = [], guard = 0;
            while (mk && guard < 5000) {
                mparts.push(String(mk.name) + "@" + (mk.start && mk.start.seconds !== undefined ? mk.start.seconds : ""));
                mk = seq.markers.getNextMarker(mk);
                guard++;
            }
            parts.push("m:" + mparts.join(","));
        } catch (e2) {}
        out.sig = parts.join("|");
    } catch (e1) { out.sig = "unreadable"; }
    return out;
}

// direction: "undo" or "redo"; count: how many Premiere steps (1-200).
// expectProject / expectSeq (optional): refuse before touching anything if another project or sequence is active.
// Returns {direction, requested, done, stoppedBecause, before, after, project, steps:[{step, changed, dirty}],
// changedSteps, dirtyBefore, dirtyAfter}: `steps` is the measured state after each step.
function nimbusUndoRun(direction, count, expectProject, expectSeq) {
    var dir = String(direction) === "redo" ? "redo" : "undo";
    var n = Math.floor(Number(count));
    if (isNaN(n) || n < 1) return _err("count must be a whole number of 1 or more");
    if (n > 200) return _err("count is too large (max 200 steps at once)");
    if (!app.project) return _err("No project open");
    if (!app.project.activeSequence) return _err("No active sequence: open a sequence in the timeline");

    var project0 = _nimbusUndoProject();
    // Windows paths: the same file can come back as a backslash path or a slash path in either case, so compare slash- and case-insensitively
    if (expectProject && project0 && _nimbusUndoNorm(expectProject) !== _nimbusUndoNorm(project0)) {
        return _err("A different project is open now (" + project0 + "), so I will not undo in it");
    }
    var before = _nimbusUndoSnapshot();
    if (expectSeq && before && before.id && String(expectSeq) !== String(before.id)) {
        return _err("A different sequence is active now (" + before.name + "), so I will not undo in it");
    }
    var done = 0, why = "", perStep = [], first = _nimbusUndoSig(), prev = first;
    for (var i = 0; i < n; i++) {
        var raw, parsed;
        try { raw = (dir === "redo") ? redo() : undo(); } catch (e) { why = e.message || String(e); break; }
        try { parsed = JSON.parse(raw); } catch (e2) { why = "unreadable result from " + dir; break; }
        if (!parsed.success) { why = parsed.error || (dir + " failed"); break; }
        done++;
        var cur = _nimbusUndoSig();
        perStep.push({ step: done, changed: cur.sig !== prev.sig, dirty: cur.dirty });
        prev = cur;
        // give Premiere a moment to finish each step before the next one
        try { $.sleep(15); } catch (e3) {}
    }
    var after = _nimbusUndoSnapshot();
    var project = _nimbusUndoProject();
    var changedSteps = 0;
    for (var j = 0; j < perStep.length; j++) { if (perStep[j].changed) changedSteps++; }
    return _ok({ direction: dir, requested: n, done: done, stoppedBecause: why, before: before, after: after, project: project,
                 steps: perStep, changedSteps: changedSteps, dirtyBefore: first.dirty, dirtyAfter: prev.dirty });
}
