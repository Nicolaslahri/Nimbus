// Nimbus captions skill (editing/captions.py): put rendered caption overlays on a free top video track, build a
// native caption track from an SRT, and remove our overlays. ES3 ExtendScript. Every function does one whole
// operation per bridge call and reads the result back, so Python only says "done" for what Premiere really holds.
// Idea for the caption track call follows hetpatel-11/adobe_premiere_pro_mcp (MIT): createCaptionTrack(item, seconds, format).

var NIMBUS_CAPTIONS_PREFIX = "nimbus-captions-";

// True for the name of one of our overlay clips.
function _nimbusCaptionsIsOurs(name) {
    return String(name).substring(0, NIMBUS_CAPTIONS_PREFIX.length) === NIMBUS_CAPTIONS_PREFIX;
}

function _nimbusCaptionsParse(json) {
    try { return JSON.parse(String(json || "[]")); } catch (e) { return null; }
}

function _nimbusCaptionsSameFile(a, b) {
    try { return String((new File(String(a))).fsName).toLowerCase() === String((new File(String(b))).fsName).toLowerCase(); }
    catch (e) { return String(a).toLowerCase() === String(b).toLowerCase(); }
}

// The bin called name at the top of the project; created when missing. null when Premiere refuses.
function _nimbusCaptionsBin(name) {
    var root = app.project.rootItem;
    for (var i = 0; i < root.children.numItems; i++) {
        var c = root.children[i];
        if (c && String(c.name) === name && c.type === ProjectItemType.BIN) return c;
    }
    try { return root.createBin(name); } catch (e) { return null; }
}

// The project item inside bin whose media file is path (searches the bin only; our overlays live there).
function _nimbusCaptionsFindItem(bin, path) {
    for (var i = 0; i < bin.children.numItems; i++) {
        var c = bin.children[i];
        if (!c || c.type === ProjectItemType.BIN) continue;
        var mp = _nimbusTry(function () { return c.getMediaPath(); }, "");
        if (mp && _nimbusCaptionsSameFile(mp, path)) return c;
    }
    return null;
}

// Import path into bin unless it is already there. Returns the project item or null.
function _nimbusCaptionsImport(bin, path) {
    var f = new File(String(path));
    if (!f.exists) return null;
    var have = _nimbusCaptionsFindItem(bin, f.fsName);
    if (have) return have;
    try { app.project.importFiles([f.fsName], true, bin, false); } catch (e) { return null; }
    return _nimbusCaptionsFindItem(bin, f.fsName);
}

// True when no clip on the track overlaps [a, b).
function _nimbusCaptionsTrackFree(tr, a, b) {
    for (var i = 0; i < tr.clips.numItems; i++) {
        var c = tr.clips[i];
        var s = _nimbusSecs(c.start), e = _nimbusSecs(c.end);
        if (s < b - 0.001 && e > a + 0.001) return false;
    }
    return true;
}

function _nimbusCaptionsLocked(tr) {
    return !!_nimbusTry(function () { return tr.isLocked(); }, false);
}

// Add one video track on top using Premiere's QE interface. Returns true when the count grew.
function _nimbusCaptionsAddTrack(seq) {
    var before = seq.videoTracks.numTracks;
    try {
        app.enableQE();
        var q = qe.project.getActiveSequence();
        q.addTracks(1, before, 0, 1, 0, 0, 0);
    } catch (e) { return false; }
    return seq.videoTracks.numTracks > before;
}

// The first video track at or above `from` that is unlocked and empty across [a, b); adds a track when none.
function _nimbusCaptionsPickTrack(seq, from, a, b) {
    var t = from > 0 ? from : 0;
    for (; t < seq.videoTracks.numTracks; t++) {
        var tr = seq.videoTracks[t];
        if (!_nimbusCaptionsLocked(tr) && _nimbusCaptionsTrackFree(tr, a, b)) return t;
    }
    if (_nimbusCaptionsAddTrack(seq)) return seq.videoTracks.numTracks - 1;
    return -1;
}

// A clip on the track that starts at `at` (within 0.05 s) and shows item `pi`.
function _nimbusCaptionsFindPlaced(tr, pi, at) {
    for (var i = 0; i < tr.clips.numItems; i++) {
        var c = tr.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - at) > 0.05) continue;
        var nm = String(_nimbusTry(function () { return c.name; }, ""));
        if (nm === String(pi.name) || _nimbusCaptionsIsOurs(nm)) return c;
    }
    return null;
}

// Import the rendered overlays into the "Nimbus Graphics" bin and lay them on one free video track.
// itemsJson = [{path, start, end}]. trackFrom = lowest track index we may use (0-based). Verifies each placement.
function nimbusCaptionsPlace(itemsJson, binName, trackFrom) {
    var items = _nimbusCaptionsParse(itemsJson);
    if (!items || !items.length) return _err("No caption files to place");
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var bin = _nimbusCaptionsBin(String(binName || "Nimbus Graphics"));
    if (!bin) return _err("Could not create the Nimbus Graphics bin");
    var first = 1e12, last = 0, i;
    for (i = 0; i < items.length; i++) {
        if (Number(items[i].start) < first) first = Number(items[i].start);
        if (Number(items[i].end) > last) last = Number(items[i].end);
    }
    var pis = [];
    for (i = 0; i < items.length; i++) {
        var pi = _nimbusCaptionsImport(bin, items[i].path);
        if (!pi) return _err("Premiere could not import " + items[i].path);
        pis.push(pi);
    }
    var t = _nimbusCaptionsPickTrack(seq, Number(trackFrom) || 0, first, last);
    if (t < 0) return _err("No free video track for the captions and Premiere would not add one");
    var tr = seq.videoTracks[t];
    var placed = [], ok = 0;
    for (i = 0; i < items.length; i++) {
        var at = Number(items[i].start), why = "";
        try {
            if (tr.overwriteClip) tr.overwriteClip(pis[i], _secondsToTime(at));
            else seq.overwriteClip(pis[i], _secondsToTime(at), t, 0);
        } catch (e) { why = e.message || String(e); }
        var clip = _nimbusCaptionsFindPlaced(tr, pis[i], at);
        var good = !!clip;
        if (good) ok++;
        placed.push({ start: at, verified: good, error: good ? "" : (why || "the clip did not appear on the track"),
                      end: clip ? _nimbusSecs(clip.end) : null });
    }
    return _ok({ track: t, trackName: String(_nimbusTry(function () { return tr.name; }, "V" + (t + 1))),
                 bin: String(bin.name), placed: placed, count: items.length, verifiedCount: ok, verified: ok === items.length });
}

// Sequence.createCaptionTrack(projectItem, startAtTime, captionFormat). The docs do not say whether startAtTime is a number of
// seconds or a Time object, so a call that THROWS is retried in the other form and without the format (a throw changes nothing;
// a normal return is never retried, so no duplicate track). Returns {ok, res, how, err}; "how" says which form worked.
function _nimbusCaptionsCreate(seq, pi, startSeconds, fmt) {
    var start = Number(startSeconds) || 0, tries = [], i, lastErr = "";
    if (fmt !== null) { tries.push(["seconds+format", [pi, start, fmt]]); tries.push(["time+format", [pi, _secondsToTime(start), fmt]]); }
    tries.push(["seconds", [pi, start]]);
    tries.push(["time", [pi, _secondsToTime(start)]]);
    for (i = 0; i < tries.length; i++) {
        try {
            var a = tries[i][1];
            var r = (a.length === 3) ? seq.createCaptionTrack(a[0], a[1], a[2]) : seq.createCaptionTrack(a[0], a[1]);
            return { ok: true, res: r, how: tries[i][0], err: "" };
        } catch (e) { lastErr = e.message || String(e); }
    }
    return { ok: false, res: null, how: "", err: lastErr };
}

// Import an SRT and build a native caption track from it. Reports how many caption tracks and cues exist after.
function nimbusCaptionsTrackFromSrt(srtPath, startSeconds, format) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    if (typeof seq.createCaptionTrack !== "function") return _err("This Premiere version cannot create caption tracks from a script (needs 22.0 or newer)");
    var bin = _nimbusCaptionsBin("Nimbus Graphics");
    if (!bin) return _err("Could not create the Nimbus Graphics bin");
    var pi = _nimbusCaptionsImport(bin, srtPath);
    if (!pi) return _err("Premiere could not import the caption file " + srtPath);
    var before = _nimbusTry(function () { return seq.captionTracks.numTracks; }, -1);
    var fmt = null;
    var fname = String(format || "subtitle").toLowerCase() === "708" ? "CAPTION_FORMAT_708" : "CAPTION_FORMAT_SUBTITLE";
    try { if (typeof Sequence !== "undefined" && Sequence[fname] !== undefined) fmt = Sequence[fname]; } catch (e0) { fmt = null; }
    var made = _nimbusCaptionsCreate(seq, pi, startSeconds, fmt), res = made.res;
    if (!made.ok) return _err("Premiere refused the caption track: " + made.err);
    var after = _nimbusTry(function () { return seq.captionTracks.numTracks; }, -1);
    var cues = -1;
    if (after > 0) cues = _nimbusTry(function () { return seq.captionTracks[after - 1].clips.numItems; }, -1);
    // verified only when Premiere lets us count the tracks and one more exists
    var verified = (before >= 0 && after > before);
    return _ok({ apiResult: String(res), how: made.how, tracksBefore: before, tracksAfter: after, cues: cues, verified: verified,
                 readable: before >= 0 });
}

// The caption format constant for "subtitle" or "708" when this Premiere defines it, else null (the call then runs without it).
function _nimbusCaptionsFormat(format) {
    var fname = String(format || "subtitle").toLowerCase() === "708" ? "CAPTION_FORMAT_708" : "CAPTION_FORMAT_SUBTITLE";
    try { if (typeof Sequence !== "undefined" && Sequence[fname] !== undefined) return Sequence[fname]; } catch (e0) { }
    return null;
}

// Number of caption tracks, -1 when this Premiere does not let a script count them.
function _nimbusCaptionsTrackCount(seq) {
    return _nimbusTry(function () { return seq.captionTracks.numTracks; }, -1);
}

// True when a caption track was made by us: its name, its first caption or that caption's project item starts with nimbus-captions-.
function _nimbusCaptionsTrackIsOurs(tr) {
    var names = [
        _nimbusTry(function () { return tr.name; }, ""),
        _nimbusTry(function () { return tr.clips[0].name; }, ""),
        _nimbusTry(function () { return tr.clips[0].projectItem.name; }, "")
    ];
    for (var i = 0; i < names.length; i++) if (_nimbusCaptionsIsOurs(names[i])) return true;
    return false;
}

// What this Premiere lets a script do with caption tracks. Every field is a typeof or a count, nothing is changed.
function nimbusCaptionsProbe() {
    var seq = app.project ? app.project.activeSequence : null;
    var out = { hasSequence: !!seq, appVersion: String(_nimbusTry(function () { return app.version; }, "")) };
    out.importFiles = typeof (app.project ? app.project.importFiles : undefined);
    out.sequenceClass = typeof Sequence;
    out.formatSubtitle = _nimbusTry(function () { return typeof Sequence.CAPTION_FORMAT_SUBTITLE; }, "undefined");
    out.format708 = _nimbusTry(function () { return typeof Sequence.CAPTION_FORMAT_708; }, "undefined");
    if (!seq) return _ok(out);
    out.createCaptionTrack = typeof seq.createCaptionTrack;
    out.captionTracks = typeof seq.captionTracks;
    out.captionTrackCount = _nimbusCaptionsTrackCount(seq);
    out.clipRemove = _nimbusTry(function () { return seq.captionTracks.numTracks > 0 ? typeof seq.captionTracks[0].clips[0].remove : "no-track"; }, "unreadable");
    out.supported = (out.createCaptionTrack === "function");
    return _ok(out);
}

// Import an SRT (a fresh file name each time, so Premiere never serves a stale item) and build a native caption track from it,
// replacing the previous Nimbus caption track when replace is true. One call, read back. UNVERIFIED on a real Premiere:
// createCaptionTrack is typeof-guarded, removing the old caption clips is best effort, and the result says exactly what happened.
function nimbusCaptionsApplySrt(srtPath, startSeconds, format, replace) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    if (typeof seq.createCaptionTrack !== "function") return _err("This Premiere cannot create caption tracks from a script (createCaptionTrack is missing; it needs 22.0 or newer)");
    var bin = _nimbusCaptionsBin("Nimbus Captions");
    if (!bin) return _err("Could not create the Nimbus Captions bin");
    var pi = _nimbusCaptionsImport(bin, srtPath);
    if (!pi) return _err("Premiere could not import the caption file " + srtPath);
    var before = _nimbusCaptionsTrackCount(seq);
    var doReplace = (replace === true || String(replace) === "true");
    var removedClips = 0, emptied = 0, staleLeft = 0, t, k;
    if (doReplace && before > 0) {
        for (t = before - 1; t >= 0; t--) {
            var tr = seq.captionTracks[t];
            if (!_nimbusCaptionsTrackIsOurs(tr)) continue;
            for (k = tr.clips.numItems - 1; k >= 0; k--) {
                try { tr.clips[k].remove(false, false); removedClips++; } catch (eRm) { }
            }
            if (tr.clips.numItems === 0) emptied++; else staleLeft++;
        }
    }
    var fmt = _nimbusCaptionsFormat(format);
    var made = _nimbusCaptionsCreate(seq, pi, startSeconds, fmt), res = made.res;
    if (!made.ok) return _err("Premiere refused the caption track: " + made.err);
    var after = _nimbusCaptionsTrackCount(seq);
    var cues = -1;
    if (after > 0) cues = _nimbusTry(function () { return seq.captionTracks[after - 1].clips.numItems; }, -1);
    var verified = (before >= 0 && after > before) || (before >= 0 && emptied > 0 && after >= before && cues > 0);
    return _ok({ apiResult: String(res), how: made.how, tracksBefore: before, tracksAfter: after, cues: cues, verified: verified,
                 readable: before >= 0, replaced: emptied, staleLeft: staleLeft, removedClips: removedClips,
                 undoSteps: removedClips + 1, bin: String(bin.name) });
}

// Our overlay clips (name starts with nimbus-captions-) on every video track, optionally only those touching
// [fromSec, toSec). remove=false only counts them.
function nimbusCaptionsRemove(remove, fromSec, toSec) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var doRemove = (remove === true || String(remove) === "true");
    var lo = (fromSec === undefined || fromSec === null || fromSec === "") ? -1e12 : Number(fromSec);
    var hi = (toSec === undefined || toSec === null || toSec === "") ? 1e12 : Number(toSec);
    var found = [], t, i;
    for (t = 0; t < seq.videoTracks.numTracks; t++) {
        var tr = seq.videoTracks[t];
        for (i = tr.clips.numItems - 1; i >= 0; i--) {
            var c = tr.clips[i];
            var nm = String(_nimbusTry(function () { return c.name; }, ""));
            if (!_nimbusCaptionsIsOurs(nm)) continue;
            var row = { t: t, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end), name: nm, removed: false };
            if (row.start >= hi - 0.001 || row.end <= lo + 0.001) continue;
            found.push(row);
            if (doRemove && !_nimbusCaptionsLocked(tr)) {
                try { c.remove(false, false); row.removed = true; } catch (e) { }
            }
        }
    }
    var gone = 0, left = 0, k, n;
    for (k = 0; k < found.length; k++) if (found[k].removed) gone++;
    // read back: count our clips still on the tracks (in range)
    for (t = 0; t < seq.videoTracks.numTracks; t++) {
        var track = seq.videoTracks[t];
        for (n = 0; n < track.clips.numItems; n++) {
            var cc = track.clips[n];
            if (!_nimbusCaptionsIsOurs(_nimbusTry(function () { return cc.name; }, ""))) continue;
            if (_nimbusSecs(cc.start) >= hi - 0.001 || _nimbusSecs(cc.end) <= lo + 0.001) continue;
            left++;
        }
    }
    return _ok({ found: found.length, removed: gone, remaining: left, clips: found });
}
