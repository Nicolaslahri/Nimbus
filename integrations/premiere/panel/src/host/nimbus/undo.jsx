// Nimbus undo skill: step Premiere's undo/redo N times in ONE round trip and report the timeline before and after,
// so the Python side can verify the change really happened. ES3 ExtendScript (no let/const/arrows).
// Relies on nimbusTimeline (00_core.jsx) and undo()/redo() (premiere.jsx).

function _nimbusUndoSnapshot() {
    var raw = null, parsed = null;
    try { raw = nimbusTimeline(); parsed = JSON.parse(raw); } catch (e) { return null; }
    return (parsed && parsed.success) ? parsed.data : null;
}

// direction: "undo" or "redo"; count: how many Premiere steps (1-200).
// expectProject / expectSeq (optional): refuse before touching anything if another project or sequence is active.
// Returns {direction, requested, done, stoppedBecause, before, after, project}.
function nimbusUndoRun(direction, count, expectProject, expectSeq) {
    var dir = String(direction) === "redo" ? "redo" : "undo";
    var n = Math.floor(Number(count));
    if (isNaN(n) || n < 1) return _err("count must be a whole number of 1 or more");
    if (n > 200) return _err("count is too large (max 200 steps at once)");
    if (!app.project) return _err("No project open");
    if (!app.project.activeSequence) return _err("No active sequence: open a sequence in the timeline");

    var project0 = "";
    try { project0 = String(app.project.documentPath || app.project.path || ""); } catch (e0) {}
    if (expectProject && project0 && String(expectProject) !== project0) {
        return _err("A different project is open now (" + project0 + "), so I will not undo in it");
    }
    var before = _nimbusUndoSnapshot();
    if (expectSeq && before && before.id && String(expectSeq) !== String(before.id)) {
        return _err("A different sequence is active now (" + before.name + "), so I will not undo in it");
    }
    var done = 0, why = "";
    for (var i = 0; i < n; i++) {
        var raw, parsed;
        try { raw = (dir === "redo") ? redo() : undo(); } catch (e) { why = e.message || String(e); break; }
        try { parsed = JSON.parse(raw); } catch (e2) { why = "unreadable result from " + dir; break; }
        if (!parsed.success) { why = parsed.error || (dir + " failed"); break; }
        done++;
        // give Premiere a moment to finish each step before the next one
        try { $.sleep(15); } catch (e3) {}
    }
    var after = _nimbusUndoSnapshot();
    var project = "";
    try { project = String(app.project.documentPath || app.project.path || ""); } catch (e4) {}
    return _ok({ direction: dir, requested: n, done: done, stoppedBecause: why, before: before, after: after, project: project });
}
