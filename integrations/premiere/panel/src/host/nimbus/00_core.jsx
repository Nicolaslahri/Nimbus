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

// The selection as Premiere itself reports it (Sequence.getSelection), as a lookup of keys, or null when this build cannot say.
// TrackItem.isSelected() answered true for clips that were not selected on Premiere 27.0.1 (a one-clip selection changed two clips),
// so when getSelection() works it is the truth and isSelected() only breaks a tie when getSelection() is missing.
function _nimbusSelKey(item, kind) {
    var k = kind || String(_nimbusTry(function () { return item.mediaType; }, "")).toLowerCase();
    if (k.indexOf("aud") === 0) k = "audio"; else if (k.indexOf("vid") === 0) k = "video";
    return k + "|" + String(_nimbusTry(function () { return item.nodeId; }, "")) + "|" + String(_nimbusTry(function () { return item.start.ticks; }, "")) +
        "|" + String(_nimbusTry(function () { return item.end.ticks; }, ""));
}

function _nimbusSelectionSet(seq) {
    var list = null;
    try { if (typeof seq.getSelection === "function") list = seq.getSelection(); } catch (e) { list = null; }
    if (list === null || list === undefined) return null;
    var n = _nimbusTry(function () { return list.numItems !== undefined ? list.numItems : list.length; }, -1);
    if (n < 0) return null;
    var set = {};
    for (var i = 0; i < n; i++) {
        var it = list[i];
        if (it) set[_nimbusSelKey(it, "")] = true;
    }
    return set;
}

function _nimbusTrackRows(collection, kind, selSet) {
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
            var flag = !!_nimbusTry(function () { return c.isSelected(); }, false);
            var isSel = flag;
            if (selSet) { isSel = selSet.hasOwnProperty(_nimbusSelKey(c, kind)); if (isSel) selSet.__matched = (selSet.__matched || 0) + 1; }
            row.clips.push({
                index: i,
                name: String(_nimbusTry(function () { return c.name; }, "")),
                start: _nimbusSecs(c.start), end: _nimbusSecs(c.end),
                inPoint: _nimbusSecs(c.inPoint), outPoint: _nimbusSecs(c.outPoint),
                selected: isSel, selFlag: flag,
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
    var selSet = _nimbusSelectionSet(seq);
    var rowsV = _nimbusTrackRows(seq.videoTracks, "video", selSet), rowsA = _nimbusTrackRows(seq.audioTracks, "audio", selSet);
    var from = selSet ? "getSelection" : "isSelected";
    if (selSet) {
        var wanted = 0, key;
        for (key in selSet) { if (selSet.hasOwnProperty(key) && key !== "__matched") wanted++; }
        if (wanted > 0 && !selSet.__matched) {
            // getSelection listed clips but none of them matched a timeline clip: its keys do not fit this build, use the clip flags
            from = "isSelected";
            var all = rowsV.concat(rowsA), a, b;
            for (a = 0; a < all.length; a++) for (b = 0; b < all[a].clips.length; b++) all[a].clips[b].selected = all[a].clips[b].selFlag;
        }
    }
    return _ok({
        name: String(seq.name), id: String(_nimbusTry(function () { return seq.sequenceID; }, "")),
        fps: Math.round(fps * 1000) / 1000,
        width: Number(_nimbusTry(function () { return settings.videoFrameWidth; }, _nimbusTry(function () { return seq.frameSizeHorizontal; }, 0))),
        height: Number(_nimbusTry(function () { return settings.videoFrameHeight; }, _nimbusTry(function () { return seq.frameSizeVertical; }, 0))),
        seconds: _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0)),
        playhead: _nimbusSecs(_nimbusTry(function () { return seq.getPlayerPosition(); }, 0)),
        inPoint: _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, 0)),
        outPoint: _nimbusSecs(_nimbusTry(function () { return seq.getOutPointAsTime(); }, 0)),
        selectionFrom: from,
        tracks: { video: rowsV, audio: rowsA }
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
