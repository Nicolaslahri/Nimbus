// Nimbus editing core: one-call timeline snapshot and batched calls. ES3 ExtendScript (no let/const/arrows).
// Loaded after premiere.jsx (premiere.py host_source bundles host/nimbus/*.jsx in name order), so _ok/_err exist.

function _nimbusTry(f, fallback) {
    try { var v = f(); return (v === undefined || v === null) ? fallback : v; } catch (e) { return fallback; }
}

function _nimbusSecs(t) {
    if (!t) return 0;
    if (t.seconds !== undefined && t.seconds !== null && !isNaN(Number(t.seconds))) return Number(t.seconds);
    if (t.ticks !== undefined) return Number(t.ticks) / 254016000000;
    return Number(t) || 0;
}

function _nimbusTrackRows(collection, kind) {
    var rows = [];
    for (var t = 0; t < collection.numTracks; t++) {
        var tr = collection[t];
        var row = {
            index: t, name: String(_nimbusTry(function () { return tr.name; }, (kind === "video" ? "V" : "A") + (t + 1))),
            locked: !!_nimbusTry(function () { return tr.isLocked(); }, false),
            muted: !!_nimbusTry(function () { return tr.isMuted(); }, false),
            targeted: !!_nimbusTry(function () { return tr.isTargeted(); }, false),
            clips: []
        };
        for (var i = 0; i < tr.clips.numItems; i++) {
            var c = tr.clips[i];
            var item = _nimbusTry(function () { return c.projectItem; }, null);
            row.clips.push({
                index: i,
                name: String(_nimbusTry(function () { return c.name; }, "")),
                start: _nimbusSecs(c.start), end: _nimbusSecs(c.end),
                inPoint: _nimbusSecs(c.inPoint), outPoint: _nimbusSecs(c.outPoint),
                selected: !!_nimbusTry(function () { return c.isSelected(); }, false),
                enabled: !_nimbusTry(function () { return c.disabled; }, false),
                speed: Number(_nimbusTry(function () { return c.getSpeed(); }, 1)),
                mediaPath: String(_nimbusTry(function () { return item ? item.getMediaPath() : ""; }, "")),
                nodeId: String(_nimbusTry(function () { return item ? item.nodeId : ""; }, ""))
            });
        }
        rows.push(row);
    }
    return rows;
}

// The active sequence in one round trip (editing/core.py Context.timeline()).
function nimbusTimeline() {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var timebase = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = timebase > 0 ? 254016000000 / timebase : 30;
    var settings = _nimbusTry(function () { return seq.getSettings(); }, null);
    return _ok({
        name: String(seq.name), id: String(_nimbusTry(function () { return seq.sequenceID; }, "")),
        fps: Math.round(fps * 1000) / 1000,
        width: Number(_nimbusTry(function () { return settings.videoFrameWidth; }, _nimbusTry(function () { return seq.frameSizeHorizontal; }, 0))),
        height: Number(_nimbusTry(function () { return settings.videoFrameHeight; }, _nimbusTry(function () { return seq.frameSizeVertical; }, 0))),
        seconds: _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0)),
        playhead: _nimbusSecs(_nimbusTry(function () { return seq.getPlayerPosition(); }, 0)),
        inPoint: _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, 0)),
        outPoint: _nimbusSecs(_nimbusTry(function () { return seq.getOutPointAsTime(); }, 0)),
        tracks: { video: _nimbusTrackRows(seq.videoTracks, "video"), audio: _nimbusTrackRows(seq.audioTracks, "audio") }
    });
}

// Many calls, one round trip: stepsJson = [{fn, args}], each run through mcpDispatch (same argument mapping).
function nimbusBatch(stepsJson, stopOnError) {
    var steps;
    try { steps = JSON.parse(String(stepsJson || "[]")); } catch (e) { return _err("Invalid batch: " + e.message); }
    var results = [];
    for (var i = 0; i < steps.length; i++) {
        var raw, parsed;
        if (steps[i].fn === "nimbusBatch") { results.push({ ok: false, error: "no nested batches" }); break; }
        try { raw = mcpDispatch(String(steps[i].fn), JSON.stringify(steps[i].args || {})); }
        catch (e) { raw = _err(e.message || String(e)); }
        try { parsed = JSON.parse(raw); } catch (e2) { parsed = { success: false, error: "unreadable result" }; }
        results.push(parsed.success ? { ok: true, data: parsed.data } : { ok: false, error: parsed.error });
        if (!parsed.success && stopOnError !== false && String(stopOnError) !== "false") break;
    }
    return _ok({ results: results, done: results.length, total: steps.length });
}
