// Nimbus tracks skill (editing/tracks.py): lock, mute, solo, target, rename, add/delete tracks, move clips between tracks.
// ES3 ExtendScript. Every function sets things, reads them back and reports verified true/false.
// Add/delete via the QE DOM follows the approach in hetpatel-11/adobe_premiere_pro_mcp (MIT).

function _nimbusTracksSeq() {
    return app.project ? app.project.activeSequence : null;
}

function _nimbusTracksColl(seq, kind) {
    return kind === "audio" ? seq.audioTracks : seq.videoTracks;
}

function _nimbusTracksGet(seq, kind, idx) {
    var coll = _nimbusTracksColl(seq, kind);
    idx = Number(idx);
    if (isNaN(idx) || idx < 0 || idx >= coll.numTracks) return null;
    return coll[idx];
}

// The QE (undocumented) twin of a track; needed for solo, sync lock and track add/delete. null when unavailable.
function _nimbusTracksQE(kind, idx) {
    try {
        app.enableQE();
        var q = qe.project.getActiveSequence();
        if (!q) return null;
        return kind === "audio" ? q.getAudioTrackAt(idx) : q.getVideoTrackAt(idx);
    } catch (e) { return null; }
}

function _nimbusTracksQESeq() {
    try {
        app.enableQE();
        return qe.project.getActiveSequence();
    } catch (e) { return null; }
}

function _nimbusTracksBool(v) {
    return v === true || v === "true" || v === 1 || v === "1";
}

function _nimbusTracksReadLock(tr, kind, idx) {
    var v = _nimbusTry(function () { return tr.isLocked() ? true : false; }, null);
    return v;
}

function _nimbusTracksReadSolo(kind, idx) {
    if (kind !== "audio") return null;
    var q = _nimbusTracksQE(kind, idx);
    if (!q) return null;
    return _nimbusTry(function () {
        if (typeof q.isSolo === "function") return q.isSolo() ? true : false;
        if (q.isSolo !== undefined) return q.isSolo ? true : false;
        return null;
    }, null);
}

// One track's flags as Premiere reports them now.
function _nimbusTracksState(seq, kind, idx) {
    var tr = _nimbusTracksGet(seq, kind, idx);
    if (!tr) return null;
    return {
        kind: kind, index: idx,
        name: String(_nimbusTry(function () { return tr.name; }, "")),
        locked: _nimbusTracksReadLock(tr, kind, idx),
        muted: _nimbusTry(function () { return tr.isMuted() ? true : false; }, null),
        targeted: _nimbusTry(function () { return tr.isTargeted() ? true : false; }, null),
        solo: _nimbusTracksReadSolo(kind, idx)
    };
}

function _nimbusTracksSetLock(tr, kind, idx, want) {
    var v = want ? 1 : 0;
    try { if (tr.setLocked) tr.setLocked(v); else if (tr.setLock) tr.setLock(v); } catch (e1) { }
    if (_nimbusTracksReadLock(tr, kind, idx) === want) return true;
    var q = _nimbusTracksQE(kind, idx);
    if (q) {
        try { if (q.setLock) q.setLock(want); } catch (e2) { }
    }
    return _nimbusTracksReadLock(tr, kind, idx) === want;
}

// ops: [{kind, index, locked?, muted?, targeted?, solo?, name?}]. One round trip for any mix of changes.
function nimbusTracksSet(opsJson) {
    var ops;
    try { ops = JSON.parse(String(opsJson || "[]")); } catch (e) { return _err("Invalid track ops: " + e.message); }
    var seq = _nimbusTracksSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var results = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var tr = _nimbusTracksGet(seq, op.kind, op.index);
        var res = { kind: op.kind, index: op.index, errors: [], verified: true };
        if (!tr) {
            res.errors.push("no such track");
            res.verified = false;
            results.push(res);
            continue;
        }
        if (op.locked !== undefined) {
            var wantLock = _nimbusTracksBool(op.locked);
            if (!_nimbusTracksSetLock(tr, op.kind, op.index, wantLock)) res.errors.push("lock did not change");
        }
        if (op.muted !== undefined) {
            var wantMute = _nimbusTracksBool(op.muted);
            try { tr.setMute(wantMute ? 1 : 0); } catch (e3) { res.errors.push("mute failed: " + e3.message); }
            if (_nimbusTry(function () { return tr.isMuted() ? true : false; }, null) !== wantMute) res.errors.push("mute did not change");
        }
        if (op.targeted !== undefined) {
            var wantTarget = _nimbusTracksBool(op.targeted);
            try { tr.setTargeted(wantTarget, true); } catch (e4) { res.errors.push("target failed: " + e4.message); }
            if (_nimbusTry(function () { return tr.isTargeted() ? true : false; }, null) !== wantTarget) res.errors.push("target did not change");
        }
        if (op.solo !== undefined) {
            var wantSolo = _nimbusTracksBool(op.solo);
            var q = _nimbusTracksQE(op.kind, op.index);
            if (op.kind !== "audio") res.errors.push("only audio tracks can be soloed");
            else if (!q || !q.setSolo) res.errors.push("solo is not available in this Premiere version");
            else {
                try { q.setSolo(wantSolo); } catch (e5) { res.errors.push("solo failed: " + e5.message); }
                var now = _nimbusTracksReadSolo(op.kind, op.index);
                if (now === null) res.errors.push("could not confirm solo");
                else if (now !== wantSolo) res.errors.push("solo did not change");
            }
        }
        if (op.name !== undefined) {
            try { tr.name = String(op.name); } catch (e6) { res.errors.push("rename failed: " + e6.message); }
            if (String(_nimbusTry(function () { return tr.name; }, "")) !== String(op.name)) res.errors.push("rename did not stick");
        }
        res.state = _nimbusTracksState(seq, op.kind, op.index);
        res.verified = res.errors.length === 0;
        results.push(res);
    }
    return _ok({ results: results });
}

// Add tracks: kind video|audio, count, position above (default) or below, optional name, channelType for audio.
function nimbusTracksAdd(kind, count, position, name, channelType) {
    var seq = _nimbusTracksSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    kind = kind === "audio" ? "audio" : "video";
    count = parseInt(count, 10) || 1;
    if (count < 1 || count > 20) return _err("Can add 1 to 20 tracks at a time");
    var coll = _nimbusTracksColl(seq, kind);
    var before = coll.numTracks;
    if (position === "below") return _err("Premiere can only add tracks above the existing ones");
    var at = before;
    var q = _nimbusTracksQESeq();
    if (!q || !q.addTracks) return _err("Adding tracks needs Premiere's QE interface, which is not available");
    var ct = 1;
    var cts = String(channelType || "stereo").toLowerCase();
    if (cts === "mono") ct = 0; else if (cts === "5.1") ct = 2; else if (cts === "adaptive") ct = 3;
    try {
        if (kind === "video") q.addTracks(count, at, 0, 1, 0, 0, 0);
        else q.addTracks(0, Number(seq.videoTracks.numTracks), count, ct, at, 0, 0);
    } catch (e) { return _err("Premiere refused to add tracks: " + e.message); }
    var after = coll.numTracks;
    var added = after - before;
    var named = [];
    if (name && added > 0) {
        for (var k = 0; k < added; k++) {
            var tr = _nimbusTracksGet(seq, kind, at + k);
            var nm = added > 1 ? String(name) + " " + (k + 1) : String(name);
            try { if (tr) tr.name = nm; } catch (e2) { }
            if (tr && String(_nimbusTry(function () { return tr.name; }, "")) === nm) named.push(nm);
        }
    }
    return _ok({ kind: kind, requested: count, added: added, firstIndex: at, total: after,
                 verified: added === count, named: named });
}

// Delete tracks (indexes high to low). Refuses non-empty tracks unless force, and never the last track of a kind.
function nimbusTracksDelete(kind, indexesJson, force) {
    var seq = _nimbusTracksSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    kind = kind === "audio" ? "audio" : "video";
    var idxs;
    try { idxs = JSON.parse(String(indexesJson || "[]")); } catch (e) { return _err("Invalid track list: " + e.message); }
    idxs.sort(function (a, b) { return b - a; });
    var coll = _nimbusTracksColl(seq, kind);
    var before = coll.numTracks;
    if (idxs.length >= before) return _err("A sequence needs at least one " + kind + " track");
    var names = [];
    for (var i = 0; i < idxs.length; i++) {
        var tr = _nimbusTracksGet(seq, kind, idxs[i]);
        if (!tr) return _err("No " + kind + " track at index " + idxs[i]);
        var n = _nimbusTry(function () { return tr.clips.numItems; }, 0);
        if (n > 0 && !_nimbusTracksBool(force)) return _err("Track " + String(tr.name) + " still has " + n + " clip(s)");
        if (_nimbusTracksReadLock(tr, kind, idxs[i]) === true) return _err("Track " + String(tr.name) + " is locked");
        names.push(String(_nimbusTry(function () { return tr.name; }, "")));
    }
    var q = _nimbusTracksQESeq();
    if (!q) return _err("Deleting tracks needs Premiere's QE interface, which is not available");
    for (var j = 0; j < idxs.length; j++) {
        try {
            if (kind === "video") q.removeVideoTrack(idxs[j]); else q.removeAudioTrack(idxs[j]);
        } catch (e2) { return _err("Premiere refused to delete track " + idxs[j] + ": " + e2.message); }
    }
    var removed = before - coll.numTracks;
    return _ok({ kind: kind, requested: idxs.length, removed: removed, total: coll.numTracks,
                 names: names, verified: removed === idxs.length });
}

function _nimbusTracksFindClip(tr, start, end, name) {
    var best = null;
    for (var i = 0; i < tr.clips.numItems; i++) {
        var c = tr.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - start) < 0.002 && Math.abs(_nimbusSecs(c.end) - end) < 0.002) {
            if (!name || String(c.name) === String(name)) return c;
            if (!best) best = c;
        }
    }
    return best;
}

// Everything on the sequence except one track, as "kind:track:start:end" keys; spots clips Premiere adds on its own.
function _nimbusTracksKeys(seq, skipKind, skipIdx) {
    var keys = {};
    var kinds = ["video", "audio"];
    for (var k = 0; k < kinds.length; k++) {
        var coll = _nimbusTracksColl(seq, kinds[k]);
        for (var t = 0; t < coll.numTracks; t++) {
            if (kinds[k] === skipKind && t === skipIdx) continue;
            for (var i = 0; i < coll[t].clips.numItems; i++) {
                var c = coll[t].clips[i];
                keys[kinds[k] + ":" + t + ":" + Math.round(_nimbusSecs(c.start) * 1000) + ":" + Math.round(_nimbusSecs(c.end) * 1000)] = true;
            }
        }
    }
    return keys;
}

// Names of effects on a clip beyond the built-in Motion/Opacity/Volume family: these do not survive a move.
function _nimbusTracksExtraEffects(clip) {
    var out = [];
    var base = { "Motion": 1, "Opacity": 1, "Time Remapping": 1, "Volume": 1, "Channel Volume": 1, "Panner": 1, "Mute": 1 };
    var n = _nimbusTry(function () { return clip.components.numItems; }, 0);
    for (var i = 0; i < n; i++) {
        var nm = String(_nimbusTry(function () { return clip.components[i].displayName; }, ""));
        if (nm && !base[nm]) out.push(nm);
    }
    return out;
}

// Move clips to another track, same time. moves: [{kind, from, to, start, end, name}]. Checks everything first,
// then re-places each clip with overwriteClip on the destination and removes the original, verifying each step.
function nimbusTracksMove(movesJson, allowLoss) {
    var moves;
    try { moves = JSON.parse(String(movesJson || "[]")); } catch (e) { return _err("Invalid moves: " + e.message); }
    var seq = _nimbusTracksSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var i, mv, src, dst, clip;
    var loss = [];
    // Pass 1: check every move before touching anything.
    for (i = 0; i < moves.length; i++) {
        mv = moves[i];
        src = _nimbusTracksGet(seq, mv.kind, mv.from);
        dst = _nimbusTracksGet(seq, mv.kind, mv.to);
        if (!src) return _err("No " + mv.kind + " track at index " + mv.from);
        if (!dst) return _err("No " + mv.kind + " track at index " + mv.to + ": add the track first");
        if (_nimbusTracksReadLock(dst, mv.kind, mv.to) === true) return _err("LOCKED: " + String(dst.name) + " is locked");
        if (_nimbusTracksReadLock(src, mv.kind, mv.from) === true) return _err("LOCKED: " + String(src.name) + " is locked");
        clip = _nimbusTracksFindClip(src, mv.start, mv.end, mv.name);
        if (!clip) return _err("Could not find '" + mv.name + "' where expected: the timeline changed");
        if (!_nimbusTry(function () { return clip.projectItem; }, null)) return _err("'" + mv.name + "' has no source item to re-place");
        for (var d = 0; d < dst.clips.numItems; d++) {
            var o = dst.clips[d];
            if (_nimbusSecs(o.start) < mv.end - 0.001 && _nimbusSecs(o.end) > mv.start + 0.001)
                return _err("OCCUPIED: " + String(dst.name) + " already has '" + String(o.name) + "' there");
        }
        var extra = _nimbusTracksExtraEffects(clip);
        if (extra.length) loss.push("'" + mv.name + "': " + extra.join(", "));
    }
    if (loss.length && !_nimbusTracksBool(allowLoss)) return _err("EFFECTS: " + loss.join("; "));

    var results = [];
    var dstKind = moves.length ? moves[0].kind : "video";
    var dstIdx = moves.length ? moves[0].to : 0;
    var before = _nimbusTracksKeys(seq, dstKind, dstIdx);
    for (i = 0; i < moves.length; i++) {
        mv = moves[i];
        src = _nimbusTracksGet(seq, mv.kind, mv.from);
        dst = _nimbusTracksGet(seq, mv.kind, mv.to);
        clip = _nimbusTracksFindClip(src, mv.start, mv.end, mv.name);
        var row = { name: mv.name, from: mv.from, to: mv.to, ok: false, error: "" };
        var item = clip.projectItem;
        var wasDisabled = !!_nimbusTry(function () { return clip.disabled; }, false);
        var oldIn = _nimbusTry(function () { return item.getInPoint(); }, null);
        var oldOut = _nimbusTry(function () { return item.getOutPoint(); }, null);
        try {
            item.setInPoint(String(_nimbusSecs(clip.inPoint)), 4);
            item.setOutPoint(String(_nimbusSecs(clip.outPoint)), 4);
        } catch (e1) { row.error = "could not set source range: " + e1.message; results.push(row); continue; }
        try { dst.overwriteClip(item, _secondsToTime(mv.start)); } catch (e2) { row.error = "place failed: " + e2.message; }
        try {
            if (oldIn) item.setInPoint(String(_nimbusSecs(oldIn)), 4);
            if (oldOut) item.setOutPoint(String(_nimbusSecs(oldOut)), 4);
        } catch (e3) { }
        if (row.error) { results.push(row); continue; }
        var placed = _nimbusTracksFindClip(dst, mv.start, mv.end, null);
        if (!placed) {
            row.error = "Premiere placed it, but not at the same time; original left untouched";
            results.push(row);
            continue;
        }
        if (wasDisabled) { try { placed.disabled = true; } catch (e4) { } }
        try { clip.remove(false, false); } catch (e5) { row.error = "copied, but could not remove the original: " + e5.message; results.push(row); continue; }
        if (_nimbusTracksFindClip(src, mv.start, mv.end, mv.name)) { row.error = "copied, but the original is still there"; results.push(row); continue; }
        row.ok = true;
        results.push(row);
    }
    // Did Premiere add anything on other tracks (linked audio) while placing?
    var after = _nimbusTracksKeys(seq, dstKind, dstIdx);
    var surprise = 0;
    for (var key in after) { if (!before[key]) surprise++; }
    return _ok({ results: results, sideEffects: surprise, verified: surprise === 0 });
}

// Sync lock per track, read from the DOM or QE. setJson: null/"" to just read, else [{kind, index, syncLocked}].
function nimbusTracksSync(setJson) {
    var seq = _nimbusTracksSeq();
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var sets = [];
    if (setJson) { try { sets = JSON.parse(String(setJson)); } catch (e) { return _err("Invalid sync request: " + e.message); } }
    function readSync(kind, idx) {
        var tr = _nimbusTracksGet(seq, kind, idx);
        var v = _nimbusTry(function () { return typeof tr.isSyncLocked === "function" ? (tr.isSyncLocked() ? true : false) : null; }, null);
        if (v !== null) return v;
        var q = _nimbusTracksQE(kind, idx);
        if (!q) return null;
        return _nimbusTry(function () {
            if (typeof q.isSyncLocked === "function") return q.isSyncLocked() ? true : false;
            if (q.isSyncLocked !== undefined) return q.isSyncLocked ? true : false;
            return null;
        }, null);
    }
    var errors = [];
    for (var s = 0; s < sets.length; s++) {
        var want = _nimbusTracksBool(sets[s].syncLocked);
        var tr = _nimbusTracksGet(seq, sets[s].kind, sets[s].index);
        if (!tr) { errors.push("no such track"); continue; }
        try { if (tr.setSyncLocked) tr.setSyncLocked(want ? 1 : 0); } catch (e1) { }
        if (readSync(sets[s].kind, sets[s].index) !== want) {
            var q = _nimbusTracksQE(sets[s].kind, sets[s].index);
            try { if (q && q.setSyncLock) q.setSyncLock(want); } catch (e2) { }
        }
        if (readSync(sets[s].kind, sets[s].index) !== want) errors.push(sets[s].kind + " " + (sets[s].index + 1) + ": sync lock did not change");
    }
    var rows = [];
    var available = false;
    var kinds = ["video", "audio"];
    for (var k = 0; k < kinds.length; k++) {
        var coll = _nimbusTracksColl(seq, kinds[k]);
        for (var t = 0; t < coll.numTracks; t++) {
            var v = readSync(kinds[k], t);
            if (v !== null) available = true;
            rows.push({ kind: kinds[k], index: t, syncLocked: v });
        }
    }
    return _ok({ available: available, tracks: rows, errors: errors });
}
