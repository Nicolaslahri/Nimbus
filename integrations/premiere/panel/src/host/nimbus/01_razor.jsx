// Nimbus razor ladder: the ONE place that splits a clip (editing/cuts.py and every skill that cuts).
// ES3 ExtendScript. Loaded after premiere.jsx and 00_core.jsx; razorClip/razorAllTracks below are re-declared
// here so the last declaration wins (mcpDispatch looks names up with eval).
//
// Why a ladder: on Premiere 26.x the QE tick form qt.razor("<ticks>") is reported dead, and the one form seen
// working is track.razor("HH;MM;SS;FF", true, true) (timecode string + two booleans). executeCommand(2368) is gone.
// So _nimbusRazorAt tries, in the order _nimbusCap("razor_form") gives (default timecode, ticks, clone_trim):
//   timecode   qt.razor(timecode, true, true)                         UNVERIFIED on every version except the 26.x report
//   ticks      qt.razor(ticksString)                                   the old form (works on older builds)
//   clone_trim insert a second instance of the clip, trim both halves  UNVERIFIED (only when clip_start_write is not bad)
// Every rung is verified by reading the track back: clip count +1 AND a clip edge within half a frame of the target.
// A rung that throws or does not verify is skipped. The winner is remembered for the session ($.global) and
// returned as `form` so Python can capabilities.report("razor_form", form, True).

var NIMBUS_RAZOR_TICKS = 254016000000;
var NIMBUS_RAZOR_DEFAULT_ORDER = ["timecode", "ticks", "clone_trim"];
// TIMEDISPLAY constants of sequence settings videoDisplayFormat (Premiere scripting guide, Time object; the numbers are
// remembered, not read off a live app, so the smoke script prints displayFormat): 100 = 29.97 drop, 101 = 29.97 non-drop,
// 102 = 25, 103 = 24, 104 = 30, 105 = 50, 106 = 59.94 drop, 107 = 59.94 non-drop, 108 = 60, 109 = frames, 110 = 23.976,
// 111/112 = feet+frames, 113 = 48. Same mapping as 00_caps.jsx (100 = drop). Only 100 and 106 are drop-frame.
var NIMBUS_RAZOR_DF_CODES = { "100": true, "106": true };
var NIMBUS_RAZOR_NDF_CODES = { "101": true, "102": true, "103": true, "104": true, "105": true, "107": true, "108": true, "109": true, "110": true, "111": true, "112": true, "113": true };

function _nimbusRazorGlobal() {
    try { if (typeof $ !== "undefined" && $ && $.global) return $.global; } catch (e) {}
    return null;
}

function _nimbusRazorRemembered() {
    var g = _nimbusRazorGlobal();
    if (g && g.__nimbusRazorForm) return String(g.__nimbusRazorForm);
    if (typeof __nimbusRazorFormLocal !== "undefined" && __nimbusRazorFormLocal) return String(__nimbusRazorFormLocal);
    return null;
}

var __nimbusRazorFormLocal = null;
function _nimbusRazorRemember(form) {
    var g = _nimbusRazorGlobal();
    if (g) g.__nimbusRazorForm = form;
    __nimbusRazorFormLocal = form;
}

var __nimbusRazorForceLocal = null;

function _nimbusRazorCap(key) {
    try { if (typeof _nimbusCap === "function") return _nimbusCap(key); } catch (e) {}
    return null;
}

// Rung order: the session winner, then what the capability table says (string or ordered array), then the defaults.
function _nimbusRazorOrder() {
    var want = [], seen = {}, out = [], i;
    if (__nimbusRazorForceLocal) return [String(__nimbusRazorForceLocal)];   // smoke script: test one rung alone
    var mem = _nimbusRazorRemembered();
    if (mem) want.push(mem);
    var cap = _nimbusRazorCap("razor_form");
    if (cap && typeof cap === "object" && cap.length !== undefined) { for (i = 0; i < cap.length; i++) want.push(String(cap[i])); }
    else if (cap) want.push(String(cap));
    for (i = 0; i < NIMBUS_RAZOR_DEFAULT_ORDER.length; i++) want.push(NIMBUS_RAZOR_DEFAULT_ORDER[i]);
    var startWriteBad = (_nimbusRazorCap("clip_start_write") === false);
    for (i = 0; i < want.length; i++) {
        var f = want[i];
        if (seen[f]) continue;
        if (f !== "timecode" && f !== "ticks" && f !== "clone_trim") continue;
        if (f === "clone_trim" && startWriteBad) continue;
        seen[f] = true;
        out.push(f);
    }
    return out;
}

// ---------------------------------------------------------------------------------------------- timecode

function _nimbusRazorFps(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return tb > 0 ? NIMBUS_RAZOR_TICKS / tb : 30;
}

function _nimbusRazorTol(seq) { return Math.max(0.001, 0.5 / _nimbusRazorFps(seq)); }

// videoDisplayFormat of the sequence (a TIMEDISPLAY code) or null when it cannot be read.
function _nimbusRazorDisplayFormat(seq) {
    var v = _nimbusTry(function () { return seq.getSettings().videoDisplayFormat; }, null);
    if (v === null) v = _nimbusTry(function () { return seq.videoDisplayFormat; }, null);
    if (v === null || isNaN(Number(v))) return null;
    return Number(v);
}

// Frame-snapped sequence time in seconds, and its frame number.
function _nimbusRazorFrame(seq, seconds) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (!(tb > 0)) tb = NIMBUS_RAZOR_TICKS / 30;
    var s = Number(seconds);
    if (!(s > 0)) s = 0;
    return Math.round(s * NIMBUS_RAZOR_TICKS / tb);
}

function _nimbusRazorSnapSeconds(seq, seconds) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    if (!(tb > 0)) tb = NIMBUS_RAZOR_TICKS / 30;
    return _nimbusRazorFrame(seq, seconds) * tb / NIMBUS_RAZOR_TICKS;
}

function _nimbusRazorPad(n, w) { var s = String(n); while (s.length < w) s = "0" + s; return s; }

// Is the timecode drop-frame? Only 29.97 / 59.94 can be; the display format decides when it is readable,
// otherwise Premiere's default for those rates (drop-frame) is assumed.
function _nimbusRazorIsDrop(seq) {
    var exact = _nimbusRazorFps(seq), nominal = Math.round(exact);
    if (nominal !== 30 && nominal !== 60) return false;
    if (Math.abs(exact - nominal) < 0.01) return false;
    var code = _nimbusRazorDisplayFormat(seq);
    if (code !== null) {
        if (NIMBUS_RAZOR_DF_CODES[String(code)]) return true;
        if (NIMBUS_RAZOR_NDF_CODES[String(code)]) return false;
    }
    return true;
}

// 'HH;MM;SS;FF' (drop-frame) or 'HH:MM:SS:FF' (non-drop) for a sequence time, snapped to the frame grid.
// Handles 23.976 / 24 / 25 / 29.97 / 30 / 50 / 59.94 / 60. A non-zero sequence start (zeroPoint) is added, since
// the timecode ruler shows it. UNVERIFIED that razor() wants the ruler timecode; the verify step decides.
// opts (all optional): sep ";" or ":" forces the separator (the capability table's razor_tc_sep, or the retry with the other
// one); noZero leaves the sequence start offset out (retry when the ruler-time form did not cut).
function _nimbusRazorTimecode(seq, seconds, opts) {
    opts = opts || {};
    var exact = _nimbusRazorFps(seq), nominal = Math.round(exact);
    var n = _nimbusRazorFrame(seq, seconds);
    var zp = opts.noZero ? 0 : Number(_nimbusTry(function () { return seq.zeroPoint; }, 0));
    if (zp > 0) n += Math.round(zp / (NIMBUS_RAZOR_TICKS / exact));
    var drop = _nimbusRazorIsDrop(seq);
    if (drop) {
        var dropPer = (nominal >= 60) ? 4 : 2;
        var per10 = nominal * 600 - dropPer * 9, perMin = nominal * 60 - dropPer;
        var d = Math.floor(n / per10), m = n % per10;
        n += dropPer * 9 * d;
        if (m >= dropPer) n += dropPer * Math.floor((m - dropPer) / perMin);
    }
    var ff = n % nominal, total = Math.floor(n / nominal);
    var ss = total % 60, mm = Math.floor(total / 60) % 60, hh = Math.floor(total / 3600);
    var sep = (opts.sep === ";" || opts.sep === ":") ? opts.sep : (drop ? ";" : ":");
    return _nimbusRazorPad(hh, 2) + sep + _nimbusRazorPad(mm, 2) + sep + _nimbusRazorPad(ss, 2) + sep + _nimbusRazorPad(ff, 2);
}

function _nimbusRazorTicksString(seq, seconds) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var ticks = Math.round(Number(seconds) * NIMBUS_RAZOR_TICKS);
    if (tb > 0) ticks = Math.round(ticks / tb) * tb;
    return String(ticks);
}

// ---------------------------------------------------------------------------------------------- reading

function _nimbusRazorTrack(seq, type, index) {
    var tracks = (type === "audio") ? seq.audioTracks : seq.videoTracks;
    if (!tracks || index < 0 || index >= tracks.numTracks) return null;
    return tracks[index];
}

function _nimbusRazorRows(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end) });
    }
    return rows;
}

function _nimbusRazorHasEdge(rows, t, tol) {
    for (var i = 0; i < rows.length; i++) { if (Math.abs(rows[i].start - t) <= tol) return true; }
    return false;
}

function _nimbusRazorQeTrack(type, index) {
    app.enableQE();
    var qeSeq = qe.project.getActiveSequence();
    if (!qeSeq) return null;
    return (type === "audio") ? qeSeq.getAudioTrackAt(index) : qeSeq.getVideoTrackAt(index);
}

// ---------------------------------------------------------------------------------------------- rungs

// Timecode variants, tried in order inside the one rung until one adds a clip: the separator the capability probe saw
// cutting (razor_tc_sep) or the natural one, then the other separator (same frame count, so it can only be accepted or
// ignored, never land elsewhere), then, for a sequence that does not start at 0, the same without the start offset.
function _nimbusRazorTcVariants(seq) {
    var natural = _nimbusRazorIsDrop(seq) ? ";" : ":", cap = _nimbusRazorCap("razor_tc_sep");
    var first = (cap === ";" || cap === ":") ? cap : natural, other = (first === ";") ? ":" : ";";
    var list = [{ sep: first }, { sep: other }];
    if (Number(_nimbusTry(function () { return seq.zeroPoint; }, 0)) > 0) list.push({ sep: first, noZero: true });
    return list;
}

function _nimbusRazorRungTimecode(seq, type, index, t, tol) {
    var qt = _nimbusRazorQeTrack(type, index);
    if (!qt || !qt.razor) throw new Error("QE razor is not available");
    var track = _nimbusRazorTrack(seq, type, index), n0 = track.clips.numItems, vars = _nimbusRazorTcVariants(seq), i, lastErr = null;
    for (i = 0; i < vars.length; i++) {
        try { qt.razor(_nimbusRazorTimecode(seq, t, vars[i]), true, true); lastErr = null; }
        catch (e) { lastErr = e; }
        if (track.clips.numItems !== n0) return;        // something was cut (even if the call threw): the caller verifies where
    }
    if (lastErr) throw lastErr;
}

function _nimbusRazorRungTicks(seq, type, index, t) {
    var qt = _nimbusRazorQeTrack(type, index);
    if (!qt || !qt.razor) throw new Error("QE razor is not available");
    qt.razor(_nimbusRazorTicksString(seq, t));
}

// Set the four timing fields of a clip, ordered so start never passes end.
function _nimbusRazorWrite(clip, st) {
    var curOut = _nimbusSecs(clip.outPoint);
    if (st.inPoint >= curOut) { clip.outPoint = _secondsToTime(st.outPoint); clip.inPoint = _secondsToTime(st.inPoint); }
    else { clip.inPoint = _secondsToTime(st.inPoint); clip.outPoint = _secondsToTime(st.outPoint); }
    var curEnd = _nimbusSecs(clip.end);
    if (st.start >= curEnd) { clip.end = _secondsToTime(st.end); clip.start = _secondsToTime(st.start); }
    else { clip.start = _secondsToTime(st.start); clip.end = _secondsToTime(st.end); }
}

// ProjectItem.setInPoint/setOutPoint: a Time object first, a ticks string when that throws (the docs and the other Nimbus
// skills disagree on which one the build wants).
function _nimbusRazorMark(pi, kind, secs) {
    var t = _secondsToTime(secs);
    try { if (kind === "in") pi.setInPoint(t, 4); else pi.setOutPoint(t, 4); }
    catch (e) {
        var tk = String(Math.round(Number(secs) * NIMBUS_RAZOR_TICKS));
        if (kind === "in") pi.setInPoint(tk, 4); else pi.setOutPoint(tk, 4);
    }
}

// UNVERIFIED: no QE at all. Shorten the clip to [start, t], then place a second instance of the same project item
// at t whose source range is [in + (t-start)*speed, out]; the project item's own marks are put back afterwards.
// overwriteClip fills exactly the room the trim made, so neighbours are not touched.
function _nimbusRazorRungCloneTrim(seq, type, index, t, tol) {
    var track = _nimbusRazorTrack(seq, type, index), rows = _nimbusRazorRows(track), hit = null, i;
    for (i = 0; i < rows.length; i++) { if (t > rows[i].start + tol && t < rows[i].end - tol) hit = rows[i]; }
    if (!hit) throw new Error("no clip under the time");
    var clip = hit.clip, pi = _nimbusTry(function () { return clip.projectItem; }, null);
    if (!pi || !track.overwriteClip) throw new Error("clip has no project item to clone");
    var speed = Math.abs(Number(_nimbusTry(function () { return clip.getSpeed(); }, 1))) || 1;
    // The second half is a fresh instance at 100 % speed; on a retimed clip it would be the wrong length and lose the speed.
    if (Math.abs(speed - 1) > 0.0001) throw new Error("clip runs at " + speed + "x; clone_trim only splits clips at normal speed");
    var st = { start: hit.start, end: hit.end, inPoint: _nimbusSecs(clip.inPoint), outPoint: _nimbusSecs(clip.outPoint) };
    var cut = st.inPoint + (t - st.start) * speed;
    var oldIn = _nimbusTry(function () { return pi.getInPoint(4); }, null);
    var oldOut = _nimbusTry(function () { return pi.getOutPoint(4); }, null);
    try {
        _nimbusRazorWrite(clip, { start: st.start, end: t, inPoint: st.inPoint, outPoint: cut });
        _nimbusRazorMark(pi, "in", cut);
        _nimbusRazorMark(pi, "out", st.outPoint);
        track.overwriteClip(pi, _secondsToTime(t));
    } catch (e) {
        try { _nimbusRazorWrite(clip, st); } catch (e2) {}
        throw e;
    } finally {
        try { if (oldIn) _nimbusRazorMark(pi, "in", _nimbusSecs(oldIn)); } catch (e3) {}
        try { if (oldOut) _nimbusRazorMark(pi, "out", _nimbusSecs(oldOut)); } catch (e4) {}
    }
}

// ---------------------------------------------------------------------------------------------- the entry point

// Split the clip under `seconds` on one track. Returns {ok, form, error} (+ already:true when it already was an
// edit point, tried:[...] with what each rung did). `form` is the rung that verified.
function _nimbusRazorAt(seq, trackType, trackIndex, seconds) {
    var res = { ok: false, form: null, error: "", tried: [], undoSteps: 0, strayCuts: 0 };
    try {
        trackType = (String(trackType || "video").toLowerCase() === "audio") ? "audio" : "video";
        trackIndex = Number(trackIndex);
        var track = _nimbusRazorTrack(seq, trackType, trackIndex);
        if (!track) { res.error = "track does not exist"; return res; }
        if (_nimbusTry(function () { return track.isLocked(); }, false)) { res.error = "track is locked"; return res; }
        var tol = _nimbusRazorTol(seq);
        var t = _nimbusRazorSnapSeconds(seq, seconds);
        var rows = _nimbusRazorRows(track), hit = false, i;
        for (i = 0; i < rows.length; i++) { if (t > rows[i].start + tol && t < rows[i].end - tol) hit = true; }
        if (!hit) {
            if (_nimbusRazorHasEdge(rows, t, tol)) { res.ok = true; res.form = "none"; res.already = true; return res; }
            res.error = "no clip at " + t + " s"; return res;
        }
        var order = _nimbusRazorOrder(), r, before = rows.length;
        for (r = 0; r < order.length; r++) {
            var form = order[r], err = "";
            try {
                if (form === "timecode") _nimbusRazorRungTimecode(seq, trackType, trackIndex, t, tol);
                else if (form === "ticks") _nimbusRazorRungTicks(seq, trackType, trackIndex, t);
                else _nimbusRazorRungCloneTrim(seq, trackType, trackIndex, t, tol);
            } catch (e) { err = "threw: " + String((e && e.message) || e); }
            var after = _nimbusRazorRows(track);
            // Verify by reading the track back even when the call threw: some builds cut and then report an error.
            if (after.length === before + 1 && _nimbusRazorHasEdge(after, t, tol)) {
                res.ok = true; res.form = form; res.tried.push({ form: form, ok: true, note: err });
                // QE razor is one Premiere undo entry; clone_trim is four timing writes + one overwrite (estimate, UNVERIFIED).
                res.undoSteps = (form === "clone_trim") ? 5 : 1;
                _nimbusRazorRemember(form);
                return res;
            }
            if (!err) err = (after.length === before) ? "no split happened" : "split not verified (" + before + " -> " + after.length + " clips)";
            res.tried.push({ form: form, ok: false, error: err });
            // a rung that added a clip but not at the target left a stray edit behind; the caller must know (snapshot restore)
            if (after.length > before && !_nimbusRazorHasEdge(after, t, tol)) res.strayCuts++;
            before = after.length;
            if (_nimbusRazorHasEdge(after, t, tol) && after.length > rows.length) {
                // an earlier rung did split here but failed another check; do not cut twice
                res.error = form + ": " + err; return res;
            }
        }
        var parts = [];
        for (i = 0; i < res.tried.length; i++) parts.push(res.tried[i].form + " " + res.tried[i].error);
        res.error = "no razor form worked (" + parts.join("; ") + ")";
        return res;
    } catch (eAll) { res.error = String((eAll && eAll.message) || eAll); return res; }
}

// ---------------------------------------------------------------------------------------------- re-declared inherited tools

function razorClip(trackType, trackIndex, time) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        trackType = String(trackType || "video").toLowerCase();
        if (trackType !== "video" && trackType !== "audio") return _err("trackType must be video or audio");
        trackIndex = parseInt(trackIndex, 10);
        if (isNaN(trackIndex) || trackIndex < 0) return _err("trackIndex must be a non-negative integer");
        time = parseFloat(time);
        if (isNaN(time) || time < 0) return _err("time must be a non-negative number");
        var track = _nimbusRazorTrack(seq, trackType, trackIndex);
        if (!track) return _err("Track not found: " + trackType + "[" + trackIndex + "]");
        var tol = _nimbusRazorTol(seq), rows = _nimbusRazorRows(track), i, found = false;
        for (i = 0; i < rows.length; i++) { if (time > rows[i].start && time < rows[i].end) found = true; }
        if (!found) return _err("No clip found at time " + time + " on " + trackType + " track " + trackIndex);
        var rz = _nimbusRazorAt(seq, trackType, trackIndex, time);
        if (!rz.ok) return _err("Razor split could not be verified: " + rz.error);
        var after = _nimbusRazorRows(track), t = _nimbusRazorSnapSeconds(seq, time), left = -1, right = -1;
        for (i = 0; i < after.length; i++) {
            if (Math.abs(after[i].end - t) <= tol) left = i;
            if (Math.abs(after[i].start - t) <= tol) right = i;
        }
        return _ok({ action: "razor", trackType: trackType, trackIndex: trackIndex, time: time, leftClipIndex: left,
                     rightClipIndex: right, verified: true, form: rz.form });
    } catch (e) { return _err("razorClip failed: " + e.message); }
}

// Every unlocked track that has a clip under `time`; one result with the form each track used.
function razorAllTracks(time) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        time = parseFloat(time) || 0;
        var kinds = ["video", "audio"], k, t, tracks = [], razored = 0, form = null, failed = [];
        for (k = 0; k < kinds.length; k++) {
            var coll = (kinds[k] === "audio") ? seq.audioTracks : seq.videoTracks;
            for (t = 0; coll && t < coll.numTracks; t++) {
                var label = (kinds[k] === "audio" ? "A" : "V") + (t + 1), row = { type: kinds[k], index: t, label: label };
                if (_nimbusTry(function () { return coll[t].isLocked(); }, false)) { row.skipped = "locked"; tracks.push(row); continue; }
                var rz = _nimbusRazorAt(seq, kinds[k], t, time);
                if (rz.ok && rz.already) row.skipped = "already an edit";
                else if (rz.ok) { row.ok = true; row.form = rz.form; razored++; form = rz.form; }
                else if (/^no clip/.test(rz.error)) row.skipped = "no clip";
                else { row.ok = false; row.error = rz.error; failed.push(label); }
                tracks.push(row);
            }
        }
        if (failed.length && !razored) return _err("razorAllTracks failed on " + failed.join(", ") + ": " + tracks[0].error);
        return _ok({ action: "razorAll", time: time, tracksRazored: razored, videoTrackCount: seq.videoTracks ? seq.videoTracks.numTracks : 0,
                     audioTrackCount: seq.audioTracks ? seq.audioTracks.numTracks : 0, form: form, failed: failed, tracks: tracks });
    } catch (e) { return _err("razorAllTracks failed: " + e.message); }
}

// ---------------------------------------------------------------------------------------------- smoke helper

// Used by tools/smoke_checks/pr_razor.py on a SCRATCH sequence: puts a clip on V1 when the track is empty (first footage
// item of the project, overwriteClip at 0), then razors at fractions of the track length and times every cut.
// options: {fractions:[0.25,0.5,0.75], force:"timecode"|"ticks"|"clone_trim"|null, trackIndex:0}
function nimbusRazorSmoke(optionsJson) {
    try {
        var opts = {};
        try { opts = JSON.parse(String(optionsJson || "{}")); } catch (pe) { opts = {}; }
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        var ti = Number(opts.trackIndex) || 0, track = _nimbusRazorTrack(seq, "video", ti);
        if (!track) return _err("V" + (ti + 1) + " does not exist");
        var placed = false, i;
        if (track.clips.numItems === 0) {
            var kids = _nimbusTry(function () { return app.project.rootItem.children; }, null), item = null;
            for (i = 0; kids && i < kids.numItems && !item; i++) {
                var k = kids[i];
                if (_nimbusTry(function () { return k.type; }, -1) === 1 && _nimbusTry(function () { return k.getMediaPath(); }, "")) item = k;
            }
            if (!item) return _ok({ ok: false, error: "V1 is empty and the project has no footage item to place" });
            track.overwriteClip(item, _secondsToTime(0));
            placed = true;
        }
        var clipsBefore = track.clips.numItems, total = 0;
        for (i = 0; i < track.clips.numItems; i++) { var e = _nimbusSecs(track.clips[i].end); if (e > total) total = e; }
        if (!(total > 1)) return _ok({ ok: false, error: "the clip on V1 is shorter than one second" });
        var fr = (opts.fractions && opts.fractions.length !== undefined) ? opts.fractions : [0.25, 0.5, 0.75];
        if (opts.force) __nimbusRazorForceLocal = String(opts.force);
        var results = [], n;
        try {
            for (n = 0; n < fr.length; n++) {
                var t = total * Number(fr[n]), t0 = new Date().getTime();
                var rz = _nimbusRazorAt(seq, "video", ti, t);
                var ms = new Date().getTime() - t0;
                results.push({ time: _nimbusRazorSnapSeconds(seq, t), timecode: _nimbusRazorTimecode(seq, t), ok: !!rz.ok, form: rz.form,
                               ms: ms, error: rz.error, tried: rz.tried });
            }
        } finally { __nimbusRazorForceLocal = null; }
        return _ok({ ok: true, fps: _nimbusRazorFps(seq), displayFormat: _nimbusRazorDisplayFormat(seq), drop: _nimbusRazorIsDrop(seq),
                     placed: placed, clipsBefore: clipsBefore, trackSeconds: total, clips: track.clips.numItems, results: results });
    } catch (e) {
        __nimbusRazorForceLocal = null;
        return _err("nimbusRazorSmoke failed: " + e.message);
    }
}
