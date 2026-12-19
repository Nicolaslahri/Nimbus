// Nimbus social zoom and hook (editing/socialzoom.py): the whole zoom plan in ONE call, and the hook in one more.
// ES3 ExtendScript. Builds on host/nimbus/zoom.jsx (Motion lookups, key writing, read-back) and 01_razor.jsx (_nimbusRazorAt),
// both guarded with typeof so a missing piece is a clear error, never a crash. The bundle is concatenated, so load order does not matter.
//
// nimbusSocialZoomApply(planJson): {style: "cut"|"smooth"|"remove", clips: [item]}
//   cut     item {track, start, end, pieces: [{t0, t1, scale, position}], clear}: razor at every piece start (only the video track, so the
//           linked audio keeps playing: that is the look), then a static Motion Scale/Position on every piece; the pieces on the track are
//           read back (count and Scale each).
//   smooth  item {track, start, speed, origin, scaleKeys: [{t, v}], positionKeys, clear}: keys on the existing clip (t = seconds into the
//           clip; converted to Premiere's key clock by zoom.jsx), written linear (code from _nimbusCap("interp_codes")), read back.
//   remove  item {track, start, scale, position, clear}: keyframes cleared, static values restored.
// Returns {style, clips: [row], splits, undoSteps, verified}. Rows say ok/verified/reason; nothing is claimed that was not read back.
// UNVERIFIED on a real Premiere: that razor on a video track leaves the linked audio whole; setInterpolationTypeAtKey on Motion keys.

var NIMBUS_SOCIAL_TOL = 0.034;   // seconds: a clip start within this of the plan counts as that piece (about one frame at 30 fps)

function _nimbusSocialVideoTrack(seq, ti) {
    ti = Number(ti);
    if (isNaN(ti) || ti < 0 || ti >= seq.videoTracks.numTracks) return null;
    return seq.videoTracks[ti];
}

// {index, clip} of the video clip on track ti that starts at `start` (within tol), or null.
function _nimbusSocialFind(seq, ti, start, tol) {
    var tr = _nimbusSocialVideoTrack(seq, ti);
    if (!tr) return null;
    var best = null, bd = 1e9;
    for (var i = 0; i < tr.clips.numItems; i++) {
        var d = Math.abs(_nimbusSecs(tr.clips[i].start) - Number(start));
        if (d <= tol && d < bd) { best = { index: i, clip: tr.clips[i] }; bd = d; }
    }
    return best;
}

// Split the video track at t. _nimbusRazorAt (P02) when it exists, else the inherited razorClip. {ok, already, error}.
function _nimbusSocialSplit(seq, ti, t) {
    if (typeof _nimbusRazorAt === "function") {
        var r = _nimbusRazorAt(seq, "video", ti, t);
        return { ok: !!r.ok, already: !!r.already, error: r.error || "", form: r.form || null, undoSteps: r.undoSteps || 1, strayCuts: r.strayCuts || 0 };
    }
    var raw;
    try { raw = JSON.parse(String(razorClip("video", Number(ti), Number(t)))); } catch (e) { return { ok: false, already: false, error: "razorClip failed: " + (e.message || e) }; }
    return { ok: !!raw.success, already: false, error: raw.success ? "" : String(raw.error || "razorClip failed"), form: "razorClip", undoSteps: 1, strayCuts: 0 };
}

// The Motion read back for one video clip: {scale, position}.
function _nimbusSocialMotion(clip) {
    var comp = _nimbusZoomMotionComp(clip);
    var sc = _nimbusZoomProp(comp, "Scale"), po = _nimbusZoomProp(comp, "Position");
    return { scale: sc ? _nimbusZoomVal(sc) : null, position: po ? _nimbusZoomVal(po) : null };
}

// Every clip of the video track inside [a, b] (by start), oldest first, read back: [{index, start, end, scale, position}].
function _nimbusSocialPieces(seq, ti, a, b, tol) {
    var tr = _nimbusSocialVideoTrack(seq, ti), rows = [];
    if (!tr) return rows;
    for (var i = 0; i < tr.clips.numItems; i++) {
        var c = tr.clips[i], s = _nimbusSecs(c.start), e = _nimbusSecs(c.end);
        if (s >= a - tol && s < b - tol) {
            var m = _nimbusSocialMotion(c);
            rows.push({ index: i, start: s, end: e, scale: m.scale, position: m.position });
        }
    }
    rows.sort(function (x, y) { return x.start - y.start; });
    return rows;
}

// The interpolation code that means "linear": the capability table's, else Adobe's documented 0.
function _nimbusSocialLinearCode() {
    var c = null;
    try { if (typeof _nimbusCap === "function") c = _nimbusCap("interp_codes"); } catch (e) {}
    if (typeof c === "string") { try { c = JSON.parse(c); } catch (e2) { c = null; } }
    if (c && typeof c === "object" && c.linear !== undefined && c.linear !== null) {
        var n = Number(c.linear);
        if (!isNaN(n) && n >= 0 && !(n >= 1 && n <= 3)) return n;
    }
    return 0;
}

// Make every key of `prop` linear and read the code back. Uses the key times Premiere reports (getKeys) when their count matches the plan, else the
// planned times. -> {set, failed, confirmed, mismatch, code}: failed = a throw or a read-back that is not the code (mismatch = the read-back case); confirmed = read-back equals the code.
// A getter that always answers 0 (= linear) cannot prove the set worked: Nimbus's capability probe uses a decoy for that; here read-back only
// catches a clear mismatch. UNVERIFIED: setInterpolationTypeAtKey(time, code, true).
function _nimbusSocialLinear(clip, prop, keys, origin, speed) {
    var code = _nimbusSocialLinearCode(), set = 0, failed = 0, confirmed = 0, mismatch = 0, i, times = [];
    var have = _nimbusTry(function () { return prop.getKeys(); }, null);
    if (have && have.length === keys.length) { for (i = 0; i < have.length; i++) times.push(have[i]); }
    else { for (i = 0; i < keys.length; i++) times.push(_secondsToTime(_nimbusZoomKeyTime(clip, keys[i].t, origin, speed))); }
    for (i = 0; i < times.length; i++) {
        try { prop.setInterpolationTypeAtKey(times[i], code, true); set++; } catch (e) { failed++; continue; }
        var got = NaN;
        try { if (prop.getInterpolationTypeAtKey) got = Number(prop.getInterpolationTypeAtKey(times[i])); } catch (e2) { got = NaN; }
        if (!isNaN(got)) { if (got === code) confirmed++; else { failed++; mismatch++; } }
    }
    return { set: set, failed: failed, confirmed: confirmed, mismatch: mismatch, code: code };
}

function _nimbusSocialRowOf(it, row) {
    row.track = it.track; row.start = Number(it.start);
    if (row.ok === undefined) row.ok = false;
    if (row.verified === undefined) row.verified = false;
    return row;
}

function _nimbusSocialCut(seq, it, counts) {
    var row = _nimbusSocialRowOf(it, { splits: 0 }), tol = NIMBUS_SOCIAL_TOL;
    var pieces = it.pieces || [], k;
    if (typeof _nimbusZoomApplyOne !== "function") { row.reason = "zoom.jsx is not loaded"; return row; }
    if (!_nimbusSocialFind(seq, it.track, it.start, tol)) { row.reason = "clip not found at " + it.start + " s on V" + (Number(it.track) + 1); return row; }
    for (k = 1; k < pieces.length; k++) {
        var rz = _nimbusSocialSplit(seq, it.track, pieces[k].t0);
        if (!rz.ok) { row.reason = "could not split at " + pieces[k].t0 + " s: " + rz.error; return row; }
        if (rz.strayCuts) { row.strayCuts = (row.strayCuts || 0) + rz.strayCuts; counts.undo += rz.strayCuts; }
        if (!rz.already) { row.splits++; counts.undo += rz.undoSteps || 1; counts.splits++; }
    }
    row.notes = [];
    var all = true;
    if (row.strayCuts) { all = false; row.notes.push(row.strayCuts + " stray cut(s) landed off the planned times; Nimbus undo restores the snapshot"); }
    for (k = 0; k < pieces.length; k++) {
        var f = _nimbusSocialFind(seq, it.track, pieces[k].t0, tol);
        if (!f) { all = false; row.notes.push("no piece starts at " + pieces[k].t0 + " s"); continue; }
        var r = _nimbusZoomApplyOne({ track: it.track, clip: f.index, start: pieces[k].t0, clear: it.clear ? true : false,
                                      scale: pieces[k].scale, position: pieces[k].position });
        counts.undo += 2;
        if (!r.ok || !r.verified) { all = false; row.notes.push((r.reason || (r.notes && r.notes.join("; ")) || "not verified") + " (piece at " + pieces[k].t0 + " s)"); }
    }
    row.pieces = _nimbusSocialPieces(seq, it.track, it.start, it.end, tol);
    row.ok = true;
    row.verified = all && row.pieces.length === pieces.length;
    if (row.pieces.length !== pieces.length) row.notes.push("read back " + row.pieces.length + " piece(s), planned " + pieces.length);
    return row;
}

function _nimbusSocialSmooth(seq, it, counts) {
    var row = _nimbusSocialRowOf(it, {}), tol = NIMBUS_SOCIAL_TOL;
    if (typeof _nimbusZoomApplyOne !== "function") { row.reason = "zoom.jsx is not loaded"; return row; }
    var f = _nimbusSocialFind(seq, it.track, it.start, tol);
    if (!f) { row.reason = "clip not found at " + it.start + " s on V" + (Number(it.track) + 1); return row; }
    var r = _nimbusZoomApplyOne({ track: it.track, clip: f.index, start: it.start, clear: it.clear ? true : false, speed: it.speed, origin: it.origin,
                                  scaleKeys: it.scaleKeys, positionKeys: it.positionKeys,
                                  position: it.positionKeys ? undefined : (it.base ? it.base.position : undefined) });
    counts.undo += 2 + 2 * ((it.scaleKeys ? it.scaleKeys.length : 0) + (it.positionKeys ? it.positionKeys.length : 0));
    row.ok = !!r.ok;
    row.notes = r.notes ? r.notes.slice(0) : [];
    if (!r.ok) { row.reason = r.reason || "could not write the keyframes"; return row; }
    var comp = _nimbusZoomMotionComp(f.clip), sc = _nimbusZoomProp(comp, "Scale"), po = _nimbusZoomProp(comp, "Position");
    var lin = _nimbusSocialLinear(f.clip, sc, it.scaleKeys || [], it.origin, it.speed);
    if (it.positionKeys && it.positionKeys.length) { var lp = _nimbusSocialLinear(f.clip, po, it.positionKeys, it.origin, it.speed); lin.set += lp.set; lin.failed += lp.failed; lin.confirmed += lp.confirmed; lin.mismatch += lp.mismatch; }
    row.interpolation = lin;
    if (lin.failed) row.notes.push("linear interpolation not confirmed on " + lin.failed + " key(s) (Premiere's default for new keys is linear)");
    row.scaleKeys = r.scaleKeys;
    row.positionKeys = r.positionKeys || 0;
    row.after = r.after;
    row.keys = _nimbusZoomKeys(sc);
    row.verified = !!r.verified && !lin.mismatch;   // a set that threw leaves Premiere's default (linear) and a note; a read-back that says otherwise is a failure
    return row;
}

function _nimbusSocialRemove(seq, it, counts) {
    var row = _nimbusSocialRowOf(it, {});
    if (typeof _nimbusZoomApplyOne !== "function") { row.reason = "zoom.jsx is not loaded"; return row; }
    var f = _nimbusSocialFind(seq, it.track, it.start, NIMBUS_SOCIAL_TOL);
    if (!f) { row.reason = "clip not found at " + it.start + " s"; return row; }
    var r = _nimbusZoomApplyOne({ track: it.track, clip: f.index, start: it.start, clear: true, scale: it.scale, position: it.position });
    counts.undo += 4;
    row.ok = !!r.ok;
    row.verified = !!r.verified;
    row.after = r.after;
    if (r.reason) row.reason = r.reason;
    if (r.notes) row.notes = r.notes;
    return row;
}

function nimbusSocialZoomApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson || "{}")); } catch (e) { return _err("Invalid social zoom plan: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var style = String(plan.style || "cut");
    if (style !== "cut" && style !== "smooth" && style !== "remove") return _err("Unknown social zoom style: " + style);
    var list = (plan.clips || []).slice(0);
    list.sort(function (a, b) { return Number(b.start) - Number(a.start); });   // later clips first: splits never shift an earlier clip's index
    var counts = { undo: 0, splits: 0 }, rows = [], all = true;
    for (var i = 0; i < list.length; i++) {
        var row;
        try {
            row = style === "cut" ? _nimbusSocialCut(seq, list[i], counts) : (style === "smooth" ? _nimbusSocialSmooth(seq, list[i], counts) : _nimbusSocialRemove(seq, list[i], counts));
        } catch (e2) { row = _nimbusSocialRowOf(list[i], { ok: false, verified: false, reason: e2.message || String(e2) }); }
        if (!row.ok || !row.verified) all = false;
        rows.push(row);
    }
    return _ok({ style: style, clips: rows, splits: counts.splits, undoSteps: counts.undo, verified: all });
}

// ---------------------------------------------------------------------------------------------- the hook

function _nimbusSocialMarks(pi, kind, value) {
    // Set (value in seconds) or read the project item's source mark; returns the Time-like value read back, or null.
    try {
        if (value === undefined) return kind === "in" ? pi.getInPoint(4) : pi.getOutPoint(4);
        try { if (kind === "in") pi.setInPoint(_secondsToTime(value), 4); else pi.setOutPoint(_secondsToTime(value), 4); }
        catch (e1) { if (kind === "in") pi.setInPoint(String(Math.round(value * 254016000000)), 4); else pi.setOutPoint(String(Math.round(value * 254016000000)), 4); }
        return kind === "in" ? pi.getInPoint(4) : pi.getOutPoint(4);
    } catch (e) { return null; }
}

// [{track, kind, starts: [..]}] for every video and audio track: the clip starts before the insert.
function _nimbusSocialStarts(seq) {
    var out = [], k, t, c;
    for (k = 0; k < 2; k++) {
        var coll = k === 0 ? seq.videoTracks : seq.audioTracks;
        for (t = 0; t < coll.numTracks; t++) {
            var starts = [];
            for (c = 0; c < coll[t].clips.numItems; c++) starts.push(_nimbusSecs(coll[t].clips[c].start));
            starts.sort(function (a, b) { return a - b; });
            out.push({ kind: k === 0 ? "video" : "audio", track: t, starts: starts, locked: !!_nimbusTry(function () { return coll[t].isLocked(); }, false) });
        }
    }
    return out;
}

// nimbusSocialHookApply(planJson): {track, audioTrack|null, clipStart, srcIn, srcOut, seconds, at, marker}.
// Copies the source range [srcIn, srcOut] of the clip that starts at clipStart to sequence time `at` (insert: later clips ripple right),
// then verifies the new clip and that every other clip moved right by `seconds`. A track that did not ripple (not sync-locked) is moved
// by hand when clip start writes work. Adds a marker. Returns {ok, verified, problems, inserted, shifted, marker, undoSteps}.
// UNVERIFIED on a real Premiere: Sequence.insertClip(item, time, videoTrackIndex, audioTrackIndex) with source marks set on the item.
function nimbusSocialHookApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson || "{}")); } catch (e) { return _err("Invalid hook plan: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? 254016000000 / tb : 30;
    var tol = Math.max(0.001, 1.1 / fps);
    var at = Number(plan.at || 0), seconds = Number(plan.seconds), problems = [], undo = 0;
    if (!(seconds > 0)) return _err("The hook needs a length above 0 seconds");
    var found = _nimbusSocialFind(seq, plan.track, plan.clipStart, 0.05);
    if (!found) return _err("The source clip was not found at " + plan.clipStart + " s on V" + (Number(plan.track) + 1));
    var pi = _nimbusTry(function () { return found.clip.projectItem; }, null);
    if (!pi) return _err("The source clip has no project item to copy from");
    var before = _nimbusSocialStarts(seq);
    var oldIn = _nimbusSocialMarks(pi, "in"), oldOut = _nimbusSocialMarks(pi, "out");
    var gi = _nimbusSocialMarks(pi, "in", Number(plan.srcIn)), go = _nimbusSocialMarks(pi, "out", Number(plan.srcOut));
    if (!gi || !go || Math.abs(_nimbusSecs(gi) - Number(plan.srcIn)) > tol || Math.abs(_nimbusSecs(go) - Number(plan.srcOut)) > tol) {
        if (oldIn) _nimbusSocialMarks(pi, "in", _nimbusSecs(oldIn));
        if (oldOut) _nimbusSocialMarks(pi, "out", _nimbusSecs(oldOut));
        return _err("Could not set the source range for the hook");
    }
    var inserted = false, insErr = "";
    var aIdx = (plan.audioTrack === null || plan.audioTrack === undefined) ? 0 : Number(plan.audioTrack);
    try { seq.insertClip(pi, _secondsToTime(at), Number(plan.track), aIdx); inserted = true; undo++; } catch (ei) { insErr = ei.message || String(ei); }
    // put the user's source marks back whatever happened
    if (oldIn) _nimbusSocialMarks(pi, "in", _nimbusSecs(oldIn));
    if (oldOut) _nimbusSocialMarks(pi, "out", _nimbusSecs(oldOut));
    if (!inserted) return _err("insertClip failed: " + insErr);
    // the new clip: starts at `at`, lasts `seconds`, on the source's video track
    var vt = _nimbusSocialVideoTrack(seq, plan.track), fresh = null, i;
    for (i = 0; vt && i < vt.clips.numItems; i++) {
        var c = vt.clips[i], s = _nimbusSecs(c.start), d = _nimbusSecs(c.end) - s;
        if (Math.abs(s - at) <= tol && Math.abs(d - seconds) <= tol * 2) fresh = { start: s, end: s + d, index: i };
    }
    if (!fresh) problems.push("the inserted clip did not appear at " + at + " s with length " + seconds + " s");
    // everything else moved right?
    var after = _nimbusSocialStarts(seq), shifted = { moved: 0, byHand: 0, locked: 0 }, k, j;
    for (k = 0; k < before.length; k++) {
        var b = before[k], a = null;
        for (j = 0; j < after.length; j++) if (after[j].kind === b.kind && after[j].track === b.track) a = after[j];
        if (!a || !b.starts.length) continue;
        var ripples = true;
        // the clips that were at or after `at` must now start `seconds` later: compare the sorted lists from the end
        var off = a.starts.length - b.starts.length;
        if (off < 0) { problems.push(b.kind + " track " + (b.track + 1) + " lost clips"); continue; }
        for (j = 0; j < b.starts.length; j++) {
            if (b.starts[j] >= at - tol && Math.abs(a.starts[j + off] - (b.starts[j] + seconds)) > tol) ripples = false;
        }
        if (ripples) { shifted.moved++; continue; }
        if (off > 1) { problems.push(b.kind + " track " + (b.track + 1) + " did not ripple cleanly"); continue; }
        if (b.locked) { shifted.locked++; problems.push(b.kind + " track " + (b.track + 1) + " is locked and did not move right"); continue; }
        var wr = true;
        try { if (typeof _nimbusCap === "function" && _nimbusCap("clip_start_write") === false) wr = false; } catch (ew) {}
        if (!wr) { problems.push(b.kind + " track " + (b.track + 1) + " did not ripple and clip start cannot be written here"); continue; }
        var coll = b.kind === "video" ? seq.videoTracks : seq.audioTracks, tr = coll[b.track], n = tr.clips.numItems, moved = 0;
        var skipped = (off === 0);   // off 1: the track also got the inserted clip, which stays where it is
        for (i = n - 1; i >= 0; i--) {
            var cc = tr.clips[i], cs = _nimbusSecs(cc.start);
            if (!skipped && Math.abs(cs - at) <= tol && Math.abs(_nimbusSecs(cc.end) - cs - seconds) <= tol * 2) { skipped = true; continue; }
            if (cs >= at - tol) {
                try { cc.start = _secondsToTime(cs + seconds); moved++; undo++; } catch (es) { problems.push(b.kind + " track " + (b.track + 1) + ": could not move a clip (" + (es.message || es) + ")"); break; }
            }
        }
        if (moved) shifted.byHand++;
    }
    // the marker
    var marker = false, markerOk = false;
    try {
        var m = seq.markers.createMarker(at);
        if (m) {
            marker = true; undo++;
            try { m.name = String(plan.marker || "Hook"); } catch (en) {}
            try { m.end = _secondsToTime(at + seconds); } catch (ee) {}
            markerOk = String(_nimbusTry(function () { return m.name; }, "")) === String(plan.marker || "Hook");
        }
    } catch (em) { problems.push("could not add the marker: " + (em.message || em)); }
    if (marker && !markerOk) problems.push("the marker name did not read back");
    return _ok({ ok: !!fresh, verified: !!fresh && problems.length === 0, problems: problems, inserted: fresh, shifted: shifted,
                 marker: marker, markerVerified: markerOk, undoSteps: undo });
}
