// Nimbus transitions skill (editing/transitions.py). ES3 ExtendScript: no let/const/arrows/ES5 array methods.
// Three functions, each one bridge round trip:
//   nimbusTransitionsInspect  per clip: media left past each edge ("handles"); per track: existing transitions
//   nimbusTransitionsApply    add (optionally replacing) transitions, verified by reading the track back
//   nimbusTransitionsRemove   remove transitions, verified by count and identity
// Adapted from ppmcp / hetpatel premiere.jsx (MIT): the QE addTransition call, readback and identity checks.

var NIMBUS_TR_TICKS = 254016000000;
var NIMBUS_TR_STILL = /\.(png|jpe?g|gif|bmp|tiff?|psd|ai|webp|tga|svg|heic|exr|dpx)$/i;

function _nimbusTrParse(specJson) {
    try { return { spec: JSON.parse(String(specJson || "{}")) }; }
    catch (e) { return { error: "Invalid transitions request: " + e.message }; }
}

function _nimbusTrSecs(t) {
    if (t === undefined || t === null || t === "") return 0;
    if (typeof t === "number") return t;
    if (t.secs !== undefined) return Number(t.secs);
    if (t.seconds !== undefined && !isNaN(Number(t.seconds))) return Number(t.seconds);
    if (t.ticks !== undefined) return Number(t.ticks) / NIMBUS_TR_TICKS;
    return Number(t) || 0;
}

function _nimbusTrTracks(seq, kind) { return kind === "audio" ? seq.audioTracks : seq.videoTracks; }

function _nimbusTrFps(seq) {
    var fps = 0;
    try { fps = _mcpActualSequenceSpec(seq).fps; } catch (e) { fps = 0; }
    if (!fps || !isFinite(fps)) { var tb = Number(seq.timebase); if (tb > 0) fps = NIMBUS_TR_TICKS / tb; }
    return fps > 0 ? fps : 30;
}

function _nimbusTrMediaSeconds(item) {
    try {
        if (typeof _mcpProjectItemDurationSeconds === "function") return _mcpProjectItemDurationSeconds(item);
    } catch (e) {}
    return null;
}

// Timeline seconds of media left before the clip's source in point (head) and after its out point (tail).
function _nimbusTrClipHandles(clip) {
    var out = { head: null, tail: null, speed: 1, still: false };
    var item = null, path = "";
    try { item = clip.projectItem; } catch (e) {}
    try { if (item) path = String(item.getMediaPath() || ""); } catch (e2) {}
    if (path && NIMBUS_TR_STILL.test(path)) { out.still = true; out.head = 1000000; out.tail = 1000000; return out; }
    try { var sp = Number(clip.getSpeed()); if (isFinite(sp) && sp !== 0) out.speed = Math.abs(sp); } catch (e3) {}
    var inP = 0, outP = 0;
    try { inP = _nimbusTrSecs(clip.inPoint); outP = _nimbusTrSecs(clip.outPoint); } catch (e4) { return out; }
    out.head = Math.max(0, inP / out.speed);
    var dur = item ? _nimbusTrMediaSeconds(item) : null;
    if (dur !== null) out.tail = Math.max(0, (dur - outP) / out.speed);
    return out;
}

function _nimbusTrTransitionRows(track) {
    var rows = [];
    if (!track || !track.transitions) return rows;
    for (var i = 0; i < track.transitions.numItems; i++) {
        var t = track.transitions[i];
        var nm = "";
        try { nm = String(t.displayName || t.name || t.matchName || ""); } catch (e) {}
        rows.push({ index: i, name: nm, start: _nimbusTrSecs(t.start), end: _nimbusTrSecs(t.end) });
    }
    return rows;
}

// spec: {kinds: ["video","audio"]}  ->  {fps, qe, tracks:{video:[{index, locked, clips:[{head,tail,speed,still}], transitions:[]}], audio:[...]}}
function nimbusTransitionsInspect(specJson) {
    try {
        var p = _nimbusTrParse(specJson);
        if (p.error) return _err(p.error);
        if (!app.project || !app.project.activeSequence) return _err("No active sequence: open a sequence in the timeline");
        var seq = app.project.activeSequence;
        var kinds = p.spec.kinds || ["video"];
        var result = { fps: _nimbusTrFps(seq), tracks: { video: [], audio: [] } };
        for (var k = 0; k < kinds.length; k++) {
            var kind = kinds[k] === "audio" ? "audio" : "video";
            var tracks = _nimbusTrTracks(seq, kind);
            for (var ti = 0; ti < tracks.numTracks; ti++) {
                var tr = tracks[ti];
                var row = { index: ti, locked: false, clips: [], transitions: _nimbusTrTransitionRows(tr) };
                try { row.locked = !!tr.isLocked(); } catch (e) {}
                for (var ci = 0; ci < tr.clips.numItems; ci++) row.clips.push(_nimbusTrClipHandles(tr.clips[ci]));
                result.tracks[kind].push(row);
            }
        }
        var qeOk = false;
        try { app.enableQE(); qeOk = (typeof qe !== "undefined") && !!qe.project; } catch (e5) {}
        result.qe = qeOk;
        return _ok(result);
    } catch (e6) { return _err("nimbusTransitionsInspect failed: " + e6.message); }
}

// Names the QE catalog knows, for a case-insensitive match when the exact name is not found (localised installs).
function _nimbusTrCatalog(kind) {
    var list = kind === "audio" ? qe.project.getAudioTransitionList() : qe.project.getVideoTransitionList();
    var names = [];
    if (list === undefined || list === null) return names;
    if (typeof list === "string") {
        var parts = list.split("|");
        if (parts.length === 1 && /[\r\n]/.test(list)) parts = list.split(/\r?\n/);
        for (var i = 0; i < parts.length; i++) { var s = String(parts[i]).replace(/^\s+|\s+$/g, ""); if (s) names.push(s); }
        return names;
    }
    var n = typeof list.numItems === "number" ? list.numItems : list.length;
    for (var j = 0; j < n; j++) {
        var e = list[j];
        if (e === undefined || e === null) continue;
        names.push(String(typeof e === "string" ? e : (e.name || "")));
    }
    return names;
}

function _nimbusTrResolve(kind, name) {
    var tr = null;
    try { tr = kind === "audio" ? qe.project.getAudioTransitionByName(name) : qe.project.getVideoTransitionByName(name); } catch (e) {}
    if (tr) return { transition: tr, name: name };
    var want = String(name).toLowerCase();
    var names = [];
    try { names = _nimbusTrCatalog(kind); } catch (e2) {}
    for (var i = 0; i < names.length; i++) {
        if (String(names[i]).toLowerCase() === want) {
            try { tr = kind === "audio" ? qe.project.getAudioTransitionByName(names[i]) : qe.project.getVideoTransitionByName(names[i]); } catch (e3) {}
            if (tr) return { transition: tr, name: names[i] };
        }
    }
    return { error: "'" + name + "' is not installed in this Premiere (" + kind + " transitions). Ask for the installed list." };
}

// The DOM clip that starts at 'start' (within tol), preferring the same name.
function _nimbusTrFindClip(track, start, name, tol) {
    var found = null;
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        if (Math.abs(_nimbusTrSecs(c.start) - start) <= tol) {
            if (!found) found = c;
            if (name && String(c.name) === String(name)) return c;
        }
    }
    return found;
}

// The QE clip that starts at 'start' (QE lists transitions and gaps as items too, so indexes differ from the DOM).
function _nimbusTrFindQeClip(qeTrack, start, name, tol) {
    var found = null;
    var n = qeTrack.numItems;
    for (var i = 0; i < n; i++) {
        var it = qeTrack.getItemAt(i);
        if (!it) continue;
        var type = "";
        try { type = String(it.type || "").toLowerCase(); } catch (e) {}
        if (type && type !== "clip") continue;
        var s;
        try { s = _nimbusTrSecs(it.start); } catch (e2) { continue; }
        if (Math.abs(s - start) <= tol) {
            if (!found) found = it;
            if (name && String(it.name) === String(name)) return it;
        }
    }
    return found;
}

function _nimbusTrOverlapping(track, time, tol) {
    var rows = _nimbusTrTransitionRows(track);
    for (var i = 0; i < rows.length; i++) {
        if (rows[i].start <= time + tol && rows[i].end >= time - tol) return rows[i];
    }
    return null;
}

function _nimbusTrRemoveAt(track, row) {
    var before = track.transitions.numItems;
    var t = track.transitions[row.index];
    if (!t || typeof t.remove !== "function") return "this Premiere cannot remove transitions through scripting";
    var status = t.remove(false, false);
    if (status !== undefined && status !== null && status !== 0 && status !== true) return "Premiere rejected the removal (status " + status + ")";
    if (track.transitions.numItems !== before - 1) return "the transition count did not drop after removal";
    return "";
}

// spec: {items:[{kind, track, time, start, side:"end"|"start", name, frames, clipName, replace}]}
//   time = the cut (or clip edge) in seconds; start = start of the clip the transition hangs on (the outgoing clip for
//   a cut, the clip itself for an edge); side "end" = at the end of that clip, "start" = at its start.
// Items run from the end of the timeline backwards so earlier QE item indexes stay valid.
function nimbusTransitionsApply(specJson) {
    try {
        var p = _nimbusTrParse(specJson);
        if (p.error) return _err(p.error);
        if (!app.project || !app.project.activeSequence) return _err("No active sequence");
        var seq = app.project.activeSequence;
        var items = p.spec.items || [];
        if (!items.length) return _ok({ results: [], applied: 0, failed: 0 });
        app.enableQE();
        if (typeof qe === "undefined" || !qe.project) return _err("QE DOM is unavailable: this Premiere cannot add transitions by script");
        var qeSeq = qe.project.getActiveSequence();
        if (!qeSeq) return _err("QE: no active sequence");
        var fps = _nimbusTrFps(seq);
        var tol = 0.6 / fps;
        var order = [];
        for (var i = 0; i < items.length; i++) order.push(i);
        for (var a = 1; a < order.length; a++) {            // insertion sort, latest start first
            var cur = order[a], b = a - 1;
            while (b >= 0 && Number(items[order[b]].start) < Number(items[cur].start)) { order[b + 1] = order[b]; b--; }
            order[b + 1] = cur;
        }
        var results = [];
        for (var o = 0; o < order.length; o++) {
            var it = items[order[o]];
            var res = { id: order[o], kind: it.kind, track: it.track, time: it.time, ok: false };
            try {
                var kind = it.kind === "audio" ? "audio" : "video";
                var tracks = _nimbusTrTracks(seq, kind);
                if (it.track >= tracks.numTracks) throw new Error("track " + (it.track + 1) + " does not exist");
                var domTrack = tracks[it.track];
                try { if (domTrack.isLocked()) throw new Error("track is locked"); } catch (le) { if (String(le.message) === "track is locked") throw le; }
                var domClip = _nimbusTrFindClip(domTrack, Number(it.start), it.clipName, tol);
                if (!domClip) throw new Error("the clip at " + it.start + " s moved or is gone; read the timeline again");
                var resolved = _nimbusTrResolve(kind, it.name);
                if (resolved.error) throw new Error(resolved.error);
                if (it.replace) {
                    var old = _nimbusTrOverlapping(domTrack, Number(it.time), tol);
                    if (old) { var rerr = _nimbusTrRemoveAt(domTrack, old); if (rerr) throw new Error("could not replace the old transition: " + rerr); res.replaced = old.name; }
                }
                var qeTrack = kind === "audio" ? qeSeq.getAudioTrackAt(it.track) : qeSeq.getVideoTrackAt(it.track);
                if (!qeTrack) throw new Error("QE: track " + (it.track + 1) + " not found");
                var qeClip = _nimbusTrFindQeClip(qeTrack, Number(it.start), it.clipName, tol);
                if (!qeClip) throw new Error("QE could not find the clip at " + it.start + " s");
                var frames = Math.max(1, Math.round(Number(it.frames)));
                var timing = _qeTransitionDurationSpec(seq, frames / fps);
                if (timing.error) throw new Error(timing.error);
                var before = _captureTransitionState(domTrack);
                if (!before) throw new Error("Premiere does not expose transitions for verification");
                var status = qeClip.addTransition(resolved.transition, it.side === "start", timing.qeDuration);
                if (status === false) throw new Error("Premiere rejected the transition (not enough media past the edit, or the clip is too short)");
                var v = _verifiedTransitionData(domTrack, before, resolved.name, frames / fps);
                if (v.error) throw new Error("Premiere did not add a verifiable transition: " + v.error);
                var added = domTrack.transitions[v.data.transitionIndex];
                var tStart = _nimbusTrSecs(added.start), tEnd = _nimbusTrSecs(added.end);
                var mid = (tStart + tEnd) / 2, cut = Number(it.time), half = (tEnd - tStart) / 2;
                var align = Math.abs(mid - cut) <= 1.5 / fps ? "center" : (Math.abs(tEnd - cut) <= 1.5 / fps ? "ends at the cut" : (Math.abs(tStart - cut) <= 1.5 / fps ? "starts at the cut" : "off the cut"));
                res.ok = true; res.verified = true; res.edge = !!it.edge; res.side = it.side; res.name = v.data.transitionName;
                res.frames = Math.round((tEnd - tStart) * fps); res.duration = tEnd - tStart;
                res.start = tStart; res.end = tEnd; res.alignment = align; res.half = half;
                res.adjusted = Math.abs(res.frames - frames) > 0;
            } catch (e) { res.error = String(e.message || e) + (res.replaced ? " (the old " + res.replaced + " was already removed: use undo to get it back)" : ""); }
            results.push(res);
        }
        var applied = 0;
        for (var r = 0; r < results.length; r++) if (results[r].ok) applied++;
        return _ok({ results: results, applied: applied, failed: results.length - applied });
    } catch (e2) { return _err("nimbusTransitionsApply failed: " + e2.message); }
}

// spec: {items:[{kind, track, start, end}]}  (a transition's start/end in seconds, from the inspect call)
function nimbusTransitionsRemove(specJson) {
    try {
        var p = _nimbusTrParse(specJson);
        if (p.error) return _err(p.error);
        if (!app.project || !app.project.activeSequence) return _err("No active sequence");
        var seq = app.project.activeSequence;
        var items = p.spec.items || [];
        var fps = _nimbusTrFps(seq);
        var tol = 1.5 / fps;
        var order = [];
        for (var i = 0; i < items.length; i++) order.push(i);
        for (var a = 1; a < order.length; a++) {            // latest first: removing one never moves an earlier one
            var cur = order[a], b = a - 1;
            while (b >= 0 && Number(items[order[b]].start) < Number(items[cur].start)) { order[b + 1] = order[b]; b--; }
            order[b + 1] = cur;
        }
        var results = [];
        for (var o = 0; o < order.length; o++) {
            var it = items[order[o]];
            var res = { id: order[o], kind: it.kind, track: it.track, start: it.start, ok: false };
            try {
                var tracks = _nimbusTrTracks(seq, it.kind === "audio" ? "audio" : "video");
                if (it.track >= tracks.numTracks) throw new Error("track does not exist");
                var track = tracks[it.track];
                try { if (track.isLocked()) throw new Error("track is locked"); } catch (le) { if (String(le.message) === "track is locked") throw le; }
                var rows = _nimbusTrTransitionRows(track), row = null;
                for (var r = 0; r < rows.length; r++) {
                    if (Math.abs(rows[r].start - Number(it.start)) <= tol && Math.abs(rows[r].end - Number(it.end)) <= tol) { row = rows[r]; break; }
                }
                if (!row) throw new Error("that transition is no longer there");
                var err = _nimbusTrRemoveAt(track, row);
                if (err) throw new Error(err);
                res.ok = true; res.verified = true; res.name = row.name;
            } catch (e) { res.error = String(e.message || e); }
            results.push(res);
        }
        var removed = 0;
        for (var q = 0; q < results.length; q++) if (results[q].ok) removed++;
        return _ok({ results: results, removed: removed, failed: results.length - removed });
    } catch (e2) { return _err("nimbusTransitionsRemove failed: " + e2.message); }
}

// Installed video and audio transition names (QE catalog).
function nimbusTransitionsInstalled() {
    try {
        app.enableQE();
        if (typeof qe === "undefined" || !qe.project) return _err("QE DOM is unavailable");
        var out = { video: [], audio: [] };
        try { out.video = _nimbusTrCatalog("video"); } catch (e) { out.videoError = String(e.message || e); }
        try { out.audio = _nimbusTrCatalog("audio"); } catch (e2) { out.audioError = String(e2.message || e2); }
        return _ok(out);
    } catch (e3) { return _err("nimbusTransitionsInstalled failed: " + e3.message); }
}
