// Nimbus B-roll skill (editing/broll.py): read the project's footage and lay B-roll clips onto a free video track.
// ES3 ExtendScript. Source-range handling follows mcpPlaceClip in premiere.jsx (ayushozha/AdobePremiereProMCP, MIT).

// ---------------------------------------------------------------- reading the project

// Text of every metadata field that tends to describe a shot (description, log comment, scene, tags...).
function _nimbusBrollMeta(item) {
    var xml = "";
    try { xml = String(item.getProjectMetadata() || ""); } catch (e) { return ""; }
    if (!xml) return "";
    var parts = [];
    var m;
    // containers that wrap their text in rdf:li entries
    var boxes = /<(?:dc:description|dc:subject|xmpDM:logComment|xmpDM:shotName|xmpDM:scene|xmpDM:comment)[^>]*>([\s\S]*?)<\/(?:dc:description|dc:subject|xmpDM:logComment|xmpDM:shotName|xmpDM:scene|xmpDM:comment)>/g;
    while ((m = boxes.exec(xml)) !== null) {
        var plain = String(m[1]).replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
        if (plain.length > 1) parts.push(plain);
        if (parts.length > 12) break;
    }
    // Premiere's own log columns (Column.Intrinsic.LogNote and friends) are leaf elements
    var leaf = /<[A-Za-z0-9_]+:Column\.(?:Intrinsic|PropertyText)\.(?:LogNote|Description|Comment|Scene|Shot|Tags|Label)[^>]*>([^<]*)</g;
    while ((m = leaf.exec(xml)) !== null) {
        if (m[1] && m[1].length > 1) parts.push(String(m[1]));
        if (parts.length > 20) break;
    }
    var out = parts.join(" ; ");
    return out.length > 500 ? out.substring(0, 500) : out;
}

// Walk the project tree. Each row: name, nodeId, mediaPath, bin ("Parent/Child"), duration seconds, offline, meta.
function _nimbusBrollWalk(parent, binPath, rows, opts) {
    for (var i = 0; i < parent.children.numItems; i++) {
        if (rows.length >= opts.limit) { opts.truncated = true; return; }
        var ch = parent.children[i];
        if (!ch) continue;
        if (ch.type === ProjectItemType.BIN) {
            var childPath = binPath === "" ? String(ch.name) : binPath + "/" + String(ch.name);
            opts.bins[childPath] = 0;
            _nimbusBrollWalk(ch, childPath, rows, opts);
            continue;
        }
        var isSeq = !!_nimbusTry(function () { return ch.isSequence(); }, false);
        if (isSeq) continue;
        var path = String(_nimbusTry(function () { return ch.getMediaPath(); }, ""));
        if (!path) continue;
        var dur = 0;
        try { dur = _timeToSeconds(ch.getOutPoint(1)) - _timeToSeconds(ch.getInPoint(1)); } catch (de) { dur = 0; }
        if (isNaN(dur) || dur < 0) dur = 0;
        rows.push({
            name: String(_nimbusTry(function () { return ch.name; }, "")),
            nodeId: String(_nimbusTry(function () { return ch.nodeId; }, "")),
            mediaPath: path,
            bin: binPath,
            duration: Math.round(dur * 1000) / 1000,
            offline: !!_nimbusTry(function () { return ch.isOffline(); }, false),
            meta: opts.meta ? _nimbusBrollMeta(ch) : ""
        });
        opts.bins[binPath] = (opts.bins[binPath] || 0) + 1;
    }
}

// Every footage item in the project (or under one bin) in one call: {items, bins:{path:count}, truncated}.
function nimbusBrollIndex(optionsJson) {
    try {
        if (!app.project) return _err("No project is open");
        var o = {};
        try { o = JSON.parse(String(optionsJson || "{}")); } catch (pe) { o = {}; }
        var opts = { limit: Number(o.limit) > 0 ? Number(o.limit) : 3000, meta: o.meta !== false, bins: {}, truncated: false };
        var rows = [];
        _nimbusBrollWalk(app.project.rootItem, "", rows, opts);
        return _ok({ items: rows, bins: opts.bins, truncated: opts.truncated });
    } catch (e) { return _err("nimbusBrollIndex failed: " + e.message); }
}

// ---------------------------------------------------------------- placing

function _nimbusBrollNorm(p) {
    return String(p || "").toLowerCase().replace(/\\/g, "/");
}

// Find a project item by node id, else by media path.
function _nimbusBrollFindItem(parent, nodeId, key) {
    for (var i = 0; i < parent.children.numItems; i++) {
        var ch = parent.children[i];
        if (!ch) continue;
        if (ch.type === ProjectItemType.BIN) {
            var inner = _nimbusBrollFindItem(ch, nodeId, key);
            if (inner) return inner;
            continue;
        }
        if (nodeId && String(_nimbusTry(function () { return ch.nodeId; }, "")) === nodeId) return ch;
        if (!nodeId && key && _nimbusBrollNorm(_nimbusTry(function () { return ch.getMediaPath(); }, "")) === key) return ch;
    }
    return null;
}

function _nimbusBrollEnsureTrack(seq, index) {
    var added = 0, guard = 0;
    while (seq.videoTracks.numTracks <= index && guard < 12) {
        var before = seq.videoTracks.numTracks;
        try { addVideoTrack(""); } catch (e) { return -1; }
        if (seq.videoTracks.numTracks <= before) return -1;
        added++;
        guard++;
    }
    return seq.videoTracks.numTracks > index ? added : -1;
}

// Does any clip on the track overlap [a, b]? Returns the first one found (as {start, end}) or null.
function _nimbusBrollBusy(track, a, b) {
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        var s = _nimbusSecs(c.start), e = _nimbusSecs(c.end);
        if (s < b - 0.001 && e > a + 0.001) return { start: s, end: e };
    }
    return null;
}

function _nimbusBrollAudioClips(seq) {
    var n = 0;
    for (var t = 0; t < seq.audioTracks.numTracks; t++) n += seq.audioTracks[t].clips.numItems;
    return n;
}

// The clip on a track that starts at about t, or null.
function _nimbusBrollClipAt(track, t, tol) {
    var best = null;
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - t) <= tol) best = { clip: c, index: i };
    }
    return best;
}

// Source marks on a project item (video side) so the overwrite brings only the part we want; restored afterwards.
function _nimbusBrollMarks(item, inSec, outSec) {
    if (typeof _mcpReadProjectItemRange !== "function" || typeof _mcpSetProjectItemRange !== "function") return { error: "source marks unavailable" };
    var cur = _mcpReadProjectItemRange(item, "video");
    if (cur.error) return cur;
    var set = _mcpSetProjectItemRange(item, inSec, outSec, "video");
    if (set && set.error) return { error: set.error };
    return { inPoint: cur.inPoint, outPoint: cur.outPoint };
}

function _nimbusBrollRestore(item, saved) {
    if (!saved || saved.error) return true;
    var r = _mcpSetProjectItemRange(item, saved.inPoint, saved.outPoint, "video");
    return !(r && r.error);
}

// Place one item; returns a result row. Never throws.
function _nimbusBrollPlaceOne(seq, spec, tol) {
    var row = { name: String(spec.name || ""), track: spec.track, start: spec.start, ok: false, verified: false };
    var item = _nimbusBrollFindItem(app.project.rootItem, String(spec.nodeId || ""), _nimbusBrollNorm(spec.mediaPath));
    if (!item) { row.error = "footage not found in the project"; return row; }
    var start = Number(spec.start), dur = Number(spec.duration), inSec = Number(spec.inSeconds || 0);
    var added = _nimbusBrollEnsureTrack(seq, spec.track);
    if (added < 0) { row.error = "could not add video track V" + (spec.track + 1); return row; }
    row.addedTracks = added;
    var tr = seq.videoTracks[spec.track];
    if (_nimbusTry(function () { return tr.isLocked(); }, false)) { row.error = "V" + (spec.track + 1) + " is locked"; return row; }
    if (_nimbusBrollBusy(tr, start, start + dur)) { row.error = "V" + (spec.track + 1) + " already has a clip there"; return row; }

    var isStill = !(Number(spec.sourceSeconds) > 0);
    var saved = null;
    var marksOk = true;
    if (!isStill) {
        saved = _nimbusBrollMarks(item, inSec, inSec + dur);
        if (saved.error) { marksOk = false; saved = null; }
    }
    var placeErr = null;
    try { tr.overwriteClip(item, _secondsToTime(start)); } catch (oe) { placeErr = oe.message; }
    var restored = saved ? _nimbusBrollRestore(item, saved) : true;
    if (placeErr) { row.error = "Premiere refused to place it: " + placeErr; return row; }

    var found = _nimbusBrollClipAt(tr, start, 0.06);
    if (!found) { row.error = "placed it but could not find it on V" + (spec.track + 1); return row; }
    var c = found.clip;
    var length = _nimbusSecs(c.end) - _nimbusSecs(c.start);
    // a still or an item whose marks were refused comes in at its own length: trim the end to what we planned
    if (Math.abs(length - dur) > tol) {
        try { c.end = _secondsToTime(start + dur); } catch (te) { /* older versions keep the length */ }
        length = _nimbusSecs(c.end) - _nimbusSecs(c.start);
    }
    row.ok = true;
    row.clipIndex = found.index;
    row.actualStart = _nimbusSecs(c.start);
    row.actualEnd = _nimbusSecs(c.end);
    row.length = Math.round(length * 1000) / 1000;
    row.marksRestored = restored;
    row.verified = Math.abs(row.actualStart - start) <= tol && Math.abs(length - dur) <= tol;
    if (!row.verified) row.note = "landed at " + row.actualStart + " s for " + row.length + " s, not the planned " + start + " s for " + dur + " s";
    return row;
}

// B-roll is video only, but overwriteClip also drops the clip's own audio onto the audio tracks and overwrites the
// dialogue there. Lock every unlocked audio track while placing, then put the locks back. Returns the tracks we locked.
function _nimbusBrollLockAudio(seq) {
    var locked = [];
    for (var t = 0; t < seq.audioTracks.numTracks; t++) {
        var tr = seq.audioTracks[t];
        if (_nimbusTry(function () { return tr.isLocked(); }, true)) continue;
        try { if (tr.setLocked) tr.setLocked(1); else if (tr.setLock) tr.setLock(1); else continue; } catch (e) { continue; }
        if (_nimbusTry(function () { return tr.isLocked(); }, false)) locked.push(t);
    }
    return locked;
}

function _nimbusBrollUnlockAudio(seq, locked) {
    for (var i = 0; i < locked.length; i++) {
        var tr = seq.audioTracks[locked[i]];
        try { if (tr.setLocked) tr.setLocked(0); else if (tr.setLock) tr.setLock(0); } catch (e) { /* leave it locked: the answer says so */ }
    }
}

// specJson = {items:[{nodeId, mediaPath, name, track, start, duration, inSeconds, sourceSeconds}], tolerance}
// sourceSeconds 0 means a still image (no source range to set). Does the whole job; the video side only.
function nimbusBrollPlace(specJson) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        var spec = JSON.parse(String(specJson));
        var tol = Number(spec.tolerance) > 0 ? Number(spec.tolerance) : 0.1;
        var audioBefore = _nimbusBrollAudioClips(seq);
        var rows = [];
        var placed = 0, added = 0;
        var lockedAudio = _nimbusBrollLockAudio(seq);
        try {
            for (var i = 0; i < spec.items.length; i++) {
                var r = _nimbusBrollPlaceOne(seq, spec.items[i], tol);
                rows.push(r);
                if (r.ok) { placed++; }
                if (r.addedTracks > 0) added += r.addedTracks;
            }
        } finally {
            _nimbusBrollUnlockAudio(seq, lockedAudio);
        }
        var audioAfter = _nimbusBrollAudioClips(seq);
        return _ok({ results: rows, placed: placed, total: spec.items.length, addedTracks: added,
            undoSteps: placed + added, audioUntouched: audioBefore === audioAfter });
    } catch (e) { return _err("nimbusBrollPlace failed: " + e.message); }
}
