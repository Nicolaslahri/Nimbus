// Nimbus ripple: close a stretch of timeline without rewriting every later clip. ES3 ExtendScript.
// Loaded after premiere.jsx and 00_*/01_* (bundle order), before the skill files that call it.
//
// Ladder (best first, capability table key "ripple_remove" says which rung is known good on this Premiere):
//   remove_ripple  trackItem.remove(true, true): Premiere's own ripple delete (UNVERIFIED signature, checked by reading
//                  every later clip back: it must sit exactly the removed length earlier)
//   move           trackItem.move(Time): one call per later clip, in/out untouched, transitions kept
//                  (UNVERIFIED: delta or absolute form; both are tried once and the one that lands is remembered)
//   rewrite        clip.start / clip.end writes (reported failing on 26.x; the last rung)
// Every rung is judged only by reading the clip positions back, never by "no error was thrown".
//
// Entry points:
//   _nimbusRippleClose(seq, trackType, trackIndex, startSec, endSec) -> {ok, method, moved, error}   one track
//   _nimbusRippleShift(seq, shifts, tol, rungs)  -> {ok, method, moved, done, error}                 explicit moves
//   nimbusRippleDelete(planJson)  whole clips and/or empty ranges, sync-locked tracks together, one call
//   rippleDeleteGap / rippleDeleteAllGaps / rippleDeleteEmptySpaces re-declared on top of it.

var _nimbusRippleMoveForm = null;   // "delta" | "absolute" once a move has landed

function _nimbusRippleFrame(seq) {
    var tb = 0;
    try { tb = Number(seq.timebase); } catch (e) { tb = 0; }
    if (!(tb > 0)) return 1 / 30;
    return tb / 254016000000;
}

function _nimbusRippleTol(seq) {
    var f = _nimbusRippleFrame(seq);
    return Math.max(0.0005, f * 0.5);
}

function _nimbusRippleTrack(seq, kind, index) {
    var tracks = (kind === "audio") ? seq.audioTracks : seq.videoTracks;
    if (index < 0 || index >= tracks.numTracks) return null;
    return tracks[index];
}

function _nimbusRippleLabel(kind, index) { return (kind === "audio" ? "A" : "V") + (index + 1); }

// Which rungs this Premiere is known to support, best first (remove_ripple is handled in nimbusRippleDelete).
function _nimbusRippleCap() {
    var cap = null;
    try { if (typeof _nimbusCap === "function") cap = _nimbusCap("ripple_remove"); } catch (e) { cap = null; }
    return cap ? String(cap) : "";
}

function _nimbusRippleRungs() {
    return (_nimbusRippleCap() === "rewrite") ? ["rewrite"] : ["move", "rewrite"];
}

function _nimbusRippleReadClip(clip) {
    return {
        s: _timeToSeconds(clip.start), e: _timeToSeconds(clip.end),
        i: _timeToSeconds(clip.inPoint), o: _timeToSeconds(clip.outPoint)
    };
}

// start/end write in the order that never makes a clip momentarily negative-length (last rung).
function _nimbusRippleWrite(clip, s, e) {
    var curEnd = _timeToSeconds(clip.end);
    if (s >= curEnd) { clip.end = _secondsToTime(e); clip.start = _secondsToTime(s); }
    else { clip.start = _secondsToTime(s); clip.end = _secondsToTime(e); }
}

function _nimbusRippleNear(a, b, tol) { return Math.abs(a - b) <= tol; }

// One clip via trackItem.move. Returns {ok, form, error, dirty}; dirty = the clip ended up somewhere wrong and
// could not be put back (caller must stop).
function _nimbusRippleMoveOne(clip, from, to, before, tol) {
    // form order: learned this session, else the probed capability (move_semantics, 00_caps.jsx), else delta first
    // (a delta read as a position lands at a small or negative time and is refused; the reverse would overwrite clips)
    var capForm = null;
    try { if (typeof _nimbusCap === "function") capForm = _nimbusCap("move_semantics"); } catch (ce) { capForm = null; }
    if (capForm !== "delta" && capForm !== "absolute") capForm = null;
    var forms = _nimbusRippleMoveForm ? [_nimbusRippleMoveForm] : (capForm ? [capForm] : ["delta", "absolute"]);
    var lastErr = "", cur = from, wrong = false;
    var dur = before.e - before.s;
    for (var f = 0; f < forms.length; f++) {
        var form = forms[f];
        try {
            // UNVERIFIED: move(Time) is a shift by that amount in the docs we have; some builds treat it as a position.
            // A call that lands elsewhere is corrected by the next form from where the clip now is, not by a rewrite.
            clip.move(_secondsToTime(form === "delta" ? (to - cur) : to));
        } catch (me) { lastErr = me.message || String(me); continue; }
        var now;
        try { now = _nimbusRippleReadClip(clip); } catch (re) { lastErr = "unreadable after move"; continue; }
        if (_nimbusRippleNear(now.s, to, tol) && _nimbusRippleNear(now.e, to + dur, tol) &&
            _nimbusRippleNear(now.i, before.i, tol) && _nimbusRippleNear(now.o, before.o, tol)) {
            _nimbusRippleMoveForm = form;
            return { ok: true, form: form };
        }
        if (_nimbusRippleNear(now.s, cur, tol)) { lastErr = "move(" + form + ") had no effect"; continue; }
        lastErr = "move(" + form + ") put the clip at " + now.s + " s";
        cur = now.s; wrong = true;
    }
    if (wrong) {
        // every form missed and the clip is somewhere else: put it back (last resort, may cost its transitions)
        var back = false;
        try {
            _nimbusRippleWrite(clip, before.s, before.e);
            back = _nimbusRippleNear(_nimbusRippleReadClip(clip).s, before.s, tol);
        } catch (we) { back = false; }
        if (!back) return { ok: false, dirty: true, error: lastErr + " and could not be put back" };
    }
    return { ok: false, error: lastErr || "move did nothing" };
}

// shifts: [{t:"video"|"audio", k:trackIndex, i:clipIndex (current), name, from, to}]. Moves each clip with the best
// rung that verifies. Order: leftward moves earliest first, rightward moves latest first, so a clip never lands on one
// still in the way. Returns {ok, method, moved, done:[the shifts completed], error}. method = worst rung used.
function _nimbusRippleShift(seq, shifts, tol, rungs) {
    if (!rungs || !rungs.length) rungs = _nimbusRippleRungs();
    var left = [], right = [], n;
    for (n = 0; n < shifts.length; n++) { (shifts[n].to < shifts[n].from ? left : right).push(shifts[n]); }
    left.sort(function (a, b) { return a.from - b.from; });
    right.sort(function (a, b) { return b.from - a.from; });
    var ordered = left.concat(right);
    var done = [], used = { move: 0, rewrite: 0 }, failed = [];
    for (n = 0; n < ordered.length; n++) {
        var sh = ordered[n];
        var tr = _nimbusRippleTrack(seq, sh.t, sh.k);
        if (!tr) return { ok: false, method: "", moved: done.length, done: done, error: "track " + _nimbusRippleLabel(sh.t, sh.k) + " no longer exists" };
        var clip = null;
        try { clip = (sh.i >= 0 && sh.i < tr.clips.numItems) ? tr.clips[sh.i] : null; } catch (ce) { clip = null; }
        if (!clip || String(clip.name) !== String(sh.name)) {
            return { ok: false, method: "", moved: done.length, done: done, error: "clip " + sh.name + " is not where it was read" };
        }
        var before = _nimbusRippleReadClip(clip);
        if (_nimbusRippleNear(before.s, sh.to, tol)) continue;         // already there
        if (!_nimbusRippleNear(before.s, sh.from, tol)) {
            return { ok: false, method: "", moved: done.length, done: done, error: "clip " + sh.name + " is at " + before.s + " s, expected " + sh.from + " s" };
        }
        var ok = false, why = "", rung = "";
        for (var r = 0; r < rungs.length && !ok; r++) {
            if (rungs[r] === "move") {
                var mv = _nimbusRippleMoveOne(clip, sh.from, sh.to, before, tol);
                if (mv.ok) { ok = true; rung = "move"; }
                else { why = mv.error; failed.push("move"); if (mv.dirty) break; }
            } else if (rungs[r] === "rewrite") {
                try {
                    _nimbusRippleWrite(clip, sh.to, sh.to + (before.e - before.s));
                    var aft = _nimbusRippleReadClip(clip);
                    if (_nimbusRippleNear(aft.s, sh.to, tol) && _nimbusRippleNear(aft.e, sh.to + (before.e - before.s), tol) &&
                        _nimbusRippleNear(aft.i, before.i, tol) && _nimbusRippleNear(aft.o, before.o, tol)) { ok = true; rung = "rewrite"; }
                    else {
                        why = "rewrite left " + sh.name + " at " + aft.s + " s";
                        failed.push("rewrite");
                        try { _nimbusRippleWrite(clip, before.s, before.e); } catch (ue) {}
                    }
                } catch (we) { why = "Premiere refused to rewrite " + sh.name + ": " + (we.message || String(we)); failed.push("rewrite"); }
            }
        }
        if (!ok) return { ok: false, method: "", moved: done.length, done: done, failed: failed, error: why || ("could not move " + sh.name) };
        used[rung]++;
        done.push(sh);
    }
    var method = used.rewrite > 0 ? "rewrite" : (used.move > 0 ? "move" : "none");
    return { ok: true, method: method, moved: done.length, done: done, failed: failed, error: "" };
}

// Put finished shifts back (newest first), best effort. Returns true when every clip is back.
function _nimbusRippleUndo(seq, done, tol) {
    var back = [];
    for (var n = 0; n < done.length; n++) {
        back.push({ t: done[n].t, k: done[n].k, i: done[n].i, name: done[n].name, from: done[n].to, to: done[n].from });
    }
    var r = _nimbusRippleShift(seq, back, tol, ["rewrite", "move"]);
    return r.ok;
}

// Close [startSec, endSec] on ONE track: every clip at or after endSec moves earlier by the gap length.
function _nimbusRippleClose(seq, trackType, trackIndex, startSec, endSec) {
    try {
        trackType = (String(trackType) === "audio") ? "audio" : "video";
        var tr = _nimbusRippleTrack(seq, trackType, trackIndex);
        if (!tr) return { ok: false, method: "", moved: 0, error: "track " + _nimbusRippleLabel(trackType, trackIndex) + " does not exist" };
        var locked = false;
        try { locked = !!tr.isLocked(); } catch (le) { locked = false; }
        if (locked) return { ok: false, method: "", moved: 0, error: "track " + _nimbusRippleLabel(trackType, trackIndex) + " is locked" };
        var tol = _nimbusRippleTol(seq);
        var gap = endSec - startSec;
        if (!(gap > 0)) return { ok: false, method: "", moved: 0, error: "the range to close is empty" };
        var shifts = [];
        for (var i = 0; i < tr.clips.numItems; i++) {
            var c = tr.clips[i];
            var cs = _timeToSeconds(c.start), ce = _timeToSeconds(c.end);
            if (cs < endSec - tol && ce > startSec + tol) {
                return { ok: false, method: "", moved: 0, error: "the range is not empty: " + c.name + " is in it" };
            }
            if (cs >= endSec - tol) shifts.push({ t: trackType, k: trackIndex, i: i, name: String(c.name), from: cs, to: cs - gap });
        }
        if (!shifts.length) return { ok: true, method: "none", moved: 0, error: "" };
        var r = _nimbusRippleShift(seq, shifts, tol, _nimbusRippleRungs());
        if (!r.ok) { _nimbusRippleUndo(seq, r.done, tol); return { ok: false, method: "", moved: 0, error: r.error }; }
        return { ok: true, method: r.method, moved: r.moved, error: "" };
    } catch (e) { return { ok: false, method: "", moved: 0, error: "ripple close failed: " + (e.message || String(e)) }; }
}

// ---------------------------------------------------------------- whole-plan ripple delete

function _nimbusRippleParseTrack(spec) {
    if (spec && typeof spec === "object") return { t: String(spec.type) === "audio" ? "audio" : "video", k: Number(spec.index) };
    var m = String(spec).match(/^\s*([VvAa])\s*(\d+)\s*$/);
    if (!m) return null;
    return { t: (m[1].toLowerCase() === "a") ? "audio" : "video", k: parseInt(m[2], 10) - 1 };
}

function _nimbusRippleMerge(ranges) {
    ranges.sort(function (a, b) { return a.s - b.s; });
    var out = [];
    for (var n = 0; n < ranges.length; n++) {
        var last = out.length ? out[out.length - 1] : null;
        if (last && ranges[n].s <= last.e + 0.0001) { if (ranges[n].e > last.e) last.e = ranges[n].e; }
        else out.push({ s: ranges[n].s, e: ranges[n].e });
    }
    return out;
}

function _nimbusRippleTransitions(seq) {
    var rows = [];
    for (var pass = 0; pass < 2; pass++) {
        var tracks = pass === 0 ? seq.videoTracks : seq.audioTracks;
        for (var k = 0; k < tracks.numTracks; k++) {
            var tr = tracks[k], count = -1;
            try { count = tr.transitions ? tr.transitions.numItems : -1; } catch (e) { count = -1; }
            if (count < 0) { rows.push({ t: pass, k: k, n: -1, spans: [] }); continue; }
            var spans = [];
            for (var x = 0; x < count; x++) {
                try { spans.push({ s: _timeToSeconds(tr.transitions[x].start), e: _timeToSeconds(tr.transitions[x].end) }); }
                catch (se) { spans.push({ s: -1, e: -1 }); }
            }
            rows.push({ t: pass, k: k, n: count, spans: spans });
        }
    }
    return rows;
}

// planJson = {items:[{type,index,clip,name?}], ranges:[{start,end,tracks:'all'|["V1","A2"]}], syncLocked:true}
function nimbusRippleDelete(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson || "{}")); } catch (pe) { return _err("Invalid ripple plan: " + pe.message); }
    try {
        if (!app.project || !app.project.activeSequence) return _err("No active sequence");
        var seq = app.project.activeSequence;
        var tol = _nimbusRippleTol(seq);
        var sync = (plan.syncLocked === false || String(plan.syncLocked) === "false") ? false : true;
        var items = plan.items || [], ranges = plan.ranges || [];
        if (!items.length && !ranges.length) return _err("Nothing to ripple delete");

        // ---- 1. read every track once
        var snap = [], byKey = {}, t, k, i;
        for (t = 0; t < 2; t++) {
            var kind = t === 0 ? "video" : "audio";
            var coll = t === 0 ? seq.videoTracks : seq.audioTracks;
            for (k = 0; k < coll.numTracks; k++) {
                var tr = coll[k], locked = false;
                try { locked = !!tr.isLocked(); } catch (le) { locked = false; }
                var row = { kind: kind, k: k, tr: tr, locked: locked, clips: [], removed: 0 };
                for (i = 0; i < tr.clips.numItems; i++) {
                    var c = tr.clips[i];
                    row.clips.push({ i: i, name: String(c.name), s: _timeToSeconds(c.start), e: _timeToSeconds(c.end), gone: false });
                }
                snap.push(row);
                byKey[kind + ":" + k] = row;
            }
        }

        // ---- 2. what is removed, and on which tracks it applies
        var removals = [];                       // {s, e, tracks: null (= shift set) | {key:true}}
        var removedItems = [];                   // {row, clip}
        var scope = {};                          // tracks that get shifted: key -> true
        var anyAll = false;
        for (n = 0; n < items.length; n++) {
            var it = items[n];
            var irow = byKey[(String(it.type) === "audio" ? "audio" : "video") + ":" + Number(it.index)];
            if (!irow) return _err("Track for item " + (n + 1) + " does not exist; nothing was changed");
            if (irow.locked) return _err("Track " + _nimbusRippleLabel(irow.kind, irow.k) + " is locked; unlock it first. Nothing was changed");
            var ic = irow.clips[Number(it.clip)];
            if (!ic || (it.name !== undefined && it.name !== null && String(it.name) !== ic.name)) {
                return _err("Clip " + (it.name || it.clip) + " is not where it was read; nothing was changed");
            }
            if (!ic.gone) { ic.gone = true; irow.removed++; removedItems.push({ row: irow, clip: ic }); }
            removals.push({ s: ic.s, e: ic.e, tracks: null, fromItem: true });
            scope[irow.kind + ":" + irow.k] = true;
        }
        var n;
        for (n = 0; n < ranges.length; n++) {
            var rg = ranges[n];
            var rs = Number(rg.start), re = Number(rg.end);
            if (!(re > rs)) return _err("Range " + (n + 1) + " is empty; nothing was changed");
            if (rg.tracks === undefined || rg.tracks === null || rg.tracks === "all") { removals.push({ s: rs, e: re, tracks: null }); anyAll = true; }
            else {
                var only = {};
                for (i = 0; i < rg.tracks.length; i++) {
                    var pt = _nimbusRippleParseTrack(rg.tracks[i]);
                    if (!pt || !byKey[pt.t + ":" + pt.k]) return _err("Track " + rg.tracks[i] + " does not exist; nothing was changed");
                    only[pt.t + ":" + pt.k] = true;
                    scope[pt.t + ":" + pt.k] = true;
                }
                removals.push({ s: rs, e: re, tracks: only });
            }
        }
        // sync lock (default) ripples every track; otherwise only the tracks named above
        var s2, key;
        for (s2 = 0; s2 < snap.length; s2++) {
            key = snap[s2].kind + ":" + snap[s2].k;
            if (sync && (items.length || anyAll)) scope[key] = true;
        }
        if (!sync && anyAll) { for (s2 = 0; s2 < snap.length; s2++) scope[snap[s2].kind + ":" + snap[s2].k] = true; }

        // ---- 3. expected position of every surviving clip, and the refusals
        var earliest = 1e12;
        for (n = 0; n < removals.length; n++) if (removals[n].s < earliest) earliest = removals[n].s;
        var plans = [];                          // per shifted clip: {row, clip, shift}
        var rowRemovals = {};
        for (s2 = 0; s2 < snap.length; s2++) {
            var srow = snap[s2];
            key = srow.kind + ":" + srow.k;
            var mine = [];
            for (n = 0; n < removals.length; n++) {
                if (removals[n].tracks === null ? !!scope[key] : !!removals[n].tracks[key]) mine.push({ s: removals[n].s, e: removals[n].e });
            }
            if (!mine.length) continue;
            var merged = _nimbusRippleMerge(mine);
            rowRemovals[key] = merged;
            var lbl = _nimbusRippleLabel(srow.kind, srow.k);
            for (i = 0; i < srow.clips.length; i++) {
                var cc = srow.clips[i];
                if (cc.gone) continue;
                var shift = 0, m;
                for (m = 0; m < merged.length; m++) {
                    if (cc.s < merged[m].e - tol && cc.e > merged[m].s + tol) {
                        if (srow.locked) {
                            return _err("Track " + lbl + " is locked and " + cc.name + " on it is in the removed part; " +
                                "unlock " + lbl + " (or unlink it). Nothing was changed");
                        }
                        return _err("Clip " + cc.name + " on " + lbl + " overlaps the part being removed; " +
                            "cut it first or ripple delete a range that is empty on that track. Nothing was changed");
                    }
                    if (cc.s >= merged[m].e - tol) shift += merged[m].e - merged[m].s;
                }
                if (shift > 0) {
                    if (srow.locked) {
                        return _err("Track " + lbl + " is locked and has clips after the removed part (" + cc.name + "); " +
                            "rippling would put it out of sync. Unlock " + lbl + " or turn sync lock off. Nothing was changed");
                    }
                    plans.push({ row: srow, clip: cc, shift: shift });
                }
            }
        }

        var before = _nimbusRippleTransitions(seq);
        var gapTotal = 0;
        var mergedAll = [];
        for (n = 0; n < removals.length; n++) mergedAll.push({ s: removals[n].s, e: removals[n].e });
        mergedAll = _nimbusRippleMerge(mergedAll);
        for (n = 0; n < mergedAll.length; n++) gapTotal += mergedAll[n].e - mergedAll[n].s;

        // ---- 4. remove the clips (native ripple first)
        var cap = _nimbusRippleCap();
        var force = plan.force ? String(plan.force) : "";          // diagnostics only (smoke script): one rung, no fallback
        var tryNative = (cap === "remove_ripple" || cap === "") && removedItems.length > 0;
        if (force) tryNative = (force === "remove_ripple") && removedItems.length > 0;
        var failedRungs = [], method = "", removedCount = 0;
        var order = removedItems.slice(0);
        order.sort(function (a, b) { return b.clip.s - a.clip.s; });        // latest first: earlier positions stay valid
        var rippled = [];
        var nativeThrew = false;
        for (n = 0; n < order.length; n++) {
            var ro = order[n];
            var live = _nimbusRippleFindLive(ro.row, ro.clip, tol);
            if (!live) { removedCount++; continue; }                         // a linked partner went with the first remove
            var overlap = false;
            for (m = 0; m < rippled.length; m++) if (ro.clip.s < rippled[m].e - tol && ro.clip.e > rippled[m].s + tol) overlap = true;
            var done = false;
            if (tryNative && !nativeThrew && !overlap) {
                try {
                    // UNVERIFIED signature: remove(inRipple, inShiftAllTracks)
                    live.remove(true, sync);
                } catch (xe) { nativeThrew = true; failedRungs.push("remove_ripple"); }
                if (!nativeThrew) { rippled.push({ s: ro.clip.s, e: ro.clip.e }); }
                var still = _nimbusRippleFindLive(ro.row, ro.clip, tol);
                done = !still;
            }
            if (!done) {
                var again = _nimbusRippleFindLive(ro.row, ro.clip, tol);
                if (again) {
                    try { again.remove(false, false); } catch (xe2) {
                        return _err("Premiere would not remove " + ro.clip.name + ": " + (xe2.message || String(xe2)) +
                            (removedCount ? "; " + removedCount + " clip(s) were already removed, use undo" : "; nothing was changed"));
                    }
                    if (_nimbusRippleFindLive(ro.row, ro.clip, tol)) {
                        return _err("Premiere did not remove " + ro.clip.name + "; " + (removedCount ? "use undo to take back the earlier removals" : "nothing was changed"));
                    }
                }
            }
            removedCount++;
        }

        // ---- 5. read back the survivors and settle any that are not where they should be
        var shifts = [], moved = 0, mismatched = 0;
        for (s2 = 0; s2 < snap.length; s2++) {
            var row2 = snap[s2];
            key = row2.kind + ":" + row2.k;
            if (!rowRemovals[key]) continue;
            var survivors = [];
            for (i = 0; i < row2.clips.length; i++) if (!row2.clips[i].gone) survivors.push(row2.clips[i]);
            var trk = row2.tr;
            if (trk.clips.numItems !== survivors.length) {
                return _err("After removing, " + _nimbusRippleLabel(row2.kind, row2.k) + " has " + trk.clips.numItems + " clips instead of " +
                    survivors.length + "; use undo and check the timeline");
            }
            for (i = 0; i < survivors.length; i++) {
                var sv = survivors[i], expect = sv.s, mm;
                for (mm = 0; mm < rowRemovals[key].length; mm++) {
                    if (sv.s >= rowRemovals[key][mm].e - tol) expect -= rowRemovals[key][mm].e - rowRemovals[key][mm].s;
                }
                var cur = trk.clips[i];
                if (String(cur.name) !== sv.name) {
                    return _err("After removing, " + _nimbusRippleLabel(row2.kind, row2.k) + " clip " + (i + 1) + " is " + cur.name + " instead of " +
                        sv.name + "; use undo and check the timeline");
                }
                var at = _timeToSeconds(cur.start);
                if (!_nimbusRippleNear(at, expect, tol)) {
                    mismatched++;
                    shifts.push({ t: row2.kind, k: row2.k, i: i, name: sv.name, from: at, to: expect });
                }
            }
        }
        method = "";
        if (removedItems.length && tryNative && mismatched && !nativeThrew) failedRungs.push("remove_ripple");
        var settle = { ok: true, method: "none", moved: 0, failed: [] };
        if (shifts.length) {
            if (force === "remove_ripple") {
                return _err("remove(ripple) removed the clips but " + mismatched + " later clip(s) did not move (forced rung, no fallback)");
            }
            settle = _nimbusRippleShift(seq, shifts, tol, force ? [force] : _nimbusRippleRungs());
            if (!settle.ok) {
                return _err("Premiere removed the clips but could not close the gap: " + settle.error + "; use undo and check the timeline");
            }
            moved = settle.moved;
            method = settle.method;
            for (n = 0; n < settle.failed.length; n++) failedRungs.push(settle.failed[n]);
        } else {
            method = (removedItems.length && tryNative && !nativeThrew && plans.length) ? "remove_ripple" : "none";
        }

        // ---- 6. final proof: every survivor, then transitions
        var wrong = [];
        for (s2 = 0; s2 < snap.length; s2++) {
            var row3 = snap[s2];
            key = row3.kind + ":" + row3.k;
            if (!rowRemovals[key]) continue;
            var j = 0;
            for (i = 0; i < row3.clips.length; i++) {
                if (row3.clips[i].gone) continue;
                var want = row3.clips[i].s;
                for (mm = 0; mm < rowRemovals[key].length; mm++) {
                    if (row3.clips[i].s >= rowRemovals[key][mm].e - tol) want -= rowRemovals[key][mm].e - rowRemovals[key][mm].s;
                }
                var got = _timeToSeconds(row3.tr.clips[j].start);
                if (!_nimbusRippleNear(got, want, tol)) wrong.push(row3.clips[i].name + " at " + got + " s, wanted " + want + " s");
                j++;
            }
        }
        if (wrong.length) return _err("The timeline does not match after the ripple (" + wrong.slice(0, 3).join("; ") + "); use undo and check");

        var after = _nimbusRippleTransitions(seq);
        var tBefore = 0, tAfter = 0, lost = 0, unknown = false, a;
        for (a = 0; a < before.length; a++) {
            if (before[a].n < 0 || !after[a] || after[a].n < 0) { unknown = true; continue; }
            tBefore += before[a].n; tAfter += after[a].n;
            for (var sp = 0; sp < before[a].spans.length; sp++) {
                var span = before[a].spans[sp];
                for (n = 0; n < removedItems.length; n++) {
                    var rc = removedItems[n].clip;
                    if (span.s >= 0 && span.s < rc.e + tol && span.e > rc.s - tol) { lost++; break; }
                }
            }
        }
        var transitions = { before: tBefore, after: tAfter, expectedLoss: lost, known: !unknown,
                            kept: unknown ? null : (tAfter >= tBefore - lost && tAfter <= tBefore) };
        var warnings = [];
        if (transitions.kept === false) warnings.push("transition count changed from " + tBefore + " to " + tAfter);

        return _ok({
            method: method, removed: removedCount, moved: moved, shifted: plans.length, closed: gapTotal, verified: true,
            moveForm: _nimbusRippleMoveForm, rungsFailed: failedRungs, transitions: transitions, warnings: warnings,
            undoSteps: removedCount + moved * (method === "rewrite" ? 2 : 1)
        });
    } catch (e) { return _err("nimbusRippleDelete failed: " + (e.message || String(e))); }
}

// The live TrackItem for a snapshot clip (by current index order, then by name and start).
function _nimbusRippleFindLive(row, snapClip, tol) {
    var tr = row.tr;
    for (var i = 0; i < tr.clips.numItems; i++) {
        var c = tr.clips[i];
        try {
            if (String(c.name) === snapClip.name && _nimbusRippleNear(_timeToSeconds(c.start), snapClip.s, tol) &&
                _nimbusRippleNear(_timeToSeconds(c.end), snapClip.e, tol)) return c;
        } catch (e) {}
    }
    return null;
}

// ---------------------------------------------------------------- re-declared inherited functions

function rippleDeleteGap(trackType, trackIndex, startTime, endTime) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        trackType = String(trackType || "video").toLowerCase();
        if (trackType !== "video" && trackType !== "audio") return _err("trackType must be video or audio");
        trackIndex = parseInt(trackIndex, 10);
        if (isNaN(trackIndex) || trackIndex < 0) return _err("trackIndex must be a non-negative integer");
        startTime = parseFloat(startTime); endTime = parseFloat(endTime);
        if (isNaN(startTime) || isNaN(endTime) || startTime < 0 || startTime >= endTime) return _err("startTime must be non-negative and less than endTime");
        var tracks = (trackType === "audio") ? seq.audioTracks : seq.videoTracks;
        if (trackIndex >= tracks.numTracks) return _err("Track index " + trackIndex + " out of range");
        var r = _nimbusRippleClose(seq, trackType, trackIndex, startTime, endTime);
        if (!r.ok) return _err(r.error);
        return _ok({ trackType: trackType, trackIndex: trackIndex, startTime: startTime, endTime: endTime, duration: endTime - startTime,
                     shiftedClipCount: r.moved, removedClipIndices: [], verified: true, method: r.method });
    } catch (e) { return _err("rippleDeleteGap failed: " + e.message); }
}

// Each track on its own (no cross-track sync; the gaps skill does that): later clips pulled back to the previous end.
function _nimbusRippleCloseTrackGaps(seq, kind, tol) {
    var tracks = (kind === "audio") ? seq.audioTracks : seq.videoTracks;
    var closed = 0, moved = 0, method = "none";
    for (var k = 0; k < tracks.numTracks; k++) {
        var tr = tracks[k], locked = false;
        try { locked = !!tr.isLocked(); } catch (le) { locked = false; }
        if (locked || !tr.clips || tr.clips.numItems < 2) continue;
        var shifts = [], cursor = null, cum = 0;
        for (var i = 0; i < tr.clips.numItems; i++) {
            var c = tr.clips[i];
            var cs = _timeToSeconds(c.start), ce = _timeToSeconds(c.end);
            if (cursor !== null && cs - cum > cursor + 0.001) {
                cum = cs - cursor;
                closed++;
            }
            if (cum > 0) shifts.push({ t: kind, k: k, i: i, name: String(c.name), from: cs, to: cs - cum });
            cursor = ce - cum;
        }
        if (shifts.length) {
            var r = _nimbusRippleShift(seq, shifts, tol, _nimbusRippleRungs());
            if (!r.ok) { _nimbusRippleUndo(seq, r.done, tol); return { ok: false, error: r.error }; }
            moved += r.moved;
            if (r.method === "rewrite" || method === "none") method = r.method;
        }
    }
    return { ok: true, closed: closed, moved: moved, method: method };
}

function rippleDeleteAllGaps() {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        var tol = _nimbusRippleTol(seq);
        var v = _nimbusRippleCloseTrackGaps(seq, "video", tol);
        if (!v.ok) return _err(v.error);
        var a = _nimbusRippleCloseTrackGaps(seq, "audio", tol);
        if (!a.ok) return _err(a.error);
        return _ok({ gapsClosed: v.closed + a.closed, moved: v.moved + a.moved, method: (v.method === "rewrite" || a.method === "rewrite") ? "rewrite" : (v.method !== "none" ? v.method : a.method), verified: true });
    } catch (e) { return _err("rippleDeleteAllGaps failed: " + e.message); }
}

function rippleDeleteEmptySpaces() {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        var tol = _nimbusRippleTol(seq);
        var v = _nimbusRippleCloseTrackGaps(seq, "video", tol);
        if (!v.ok) return _err(v.error);
        var a = _nimbusRippleCloseTrackGaps(seq, "audio", tol);
        if (!a.ok) return _err(a.error);
        return _ok({ gapsRemoved: v.closed + a.closed, moved: v.moved + a.moved, verified: true });
    } catch (e) { return _err("rippleDeleteEmptySpaces failed: " + e.message); }
}

// ---------------------------------------------------------------- real-app smoke helper (tools/smoke_checks/pr_ripple.py)
// Builds runs of 5 consecutive clips at the end of the (scratch) sequence, ripple deletes clip 2 of each run with one
// forced rung per run and times it. options: {methods:["remove_ripple","move","rewrite"], gap:true}.
function _nimbusRippleSmokeItem() {
    var kids = app.project.rootItem.children;
    for (var i = 0; i < kids.numItems; i++) {
        var c = kids[i];
        try { if (c.type === ProjectItemType.CLIP && c.getMediaPath()) return c; } catch (e) {}
    }
    return null;
}

function _nimbusRippleSmokePlace(seq, item, at, count) {
    var starts = [], d = 0;
    for (var n = 0; n < count; n++) {
        var t = at + n * d;
        if (!seq.insertClip(item, _secondsToTime(t), 0, 0)) throw new Error("insertClip failed at " + t);
        if (n === 0) {
            var first = seq.videoTracks[0].clips[seq.videoTracks[0].clips.numItems - 1];
            d = _timeToSeconds(first.end) - _timeToSeconds(first.start);
            if (!(d > 0)) throw new Error("placed clip has no length");
        }
        starts.push(t);
    }
    return { starts: starts, d: d };
}

function _nimbusRippleSmokeEnd(seq) {
    var end = 0, kinds = [seq.videoTracks, seq.audioTracks];
    for (var k = 0; k < 2; k++) for (var t = 0; t < kinds[k].numTracks; t++) {
        var cl = kinds[k][t].clips;
        for (var i = 0; i < cl.numItems; i++) { var e = _timeToSeconds(cl[i].end); if (e > end) end = e; }
    }
    return end;
}

function _nimbusRippleSmokeFind(tr, start, tol) {
    for (var i = 0; i < tr.clips.numItems; i++) if (_nimbusRippleNear(_timeToSeconds(tr.clips[i].start), start, tol)) return i;
    return -1;
}

function nimbusRippleSmoke(optionsJson) {
    var opt = {};
    try { opt = JSON.parse(String(optionsJson || "{}")); } catch (pe) { opt = {}; }
    try {
        if (!app.project || !app.project.activeSequence) return _ok({ ok: false, error: "No active sequence", results: [] });
        var seq = app.project.activeSequence, tol = _nimbusRippleTol(seq);
        var item = _nimbusRippleSmokeItem();
        if (!item) return _ok({ ok: false, error: "no clip in the project to place", results: [] });
        var methods = opt.methods || ["remove_ripple", "move", "rewrite"], results = [];
        for (var m = 0; m < methods.length; m++) {
            var at = _nimbusRippleSmokeEnd(seq) + 1;
            var run = _nimbusRippleSmokePlace(seq, item, at, 5);
            var v = seq.videoTracks[0], a = seq.audioTracks.numTracks ? seq.audioTracks[0] : null;
            var vi = _nimbusRippleSmokeFind(v, run.starts[1], tol), ai = a ? _nimbusRippleSmokeFind(a, run.starts[1], tol) : -1;
            var vl = _nimbusRippleSmokeFind(v, run.starts[4], tol);
            var plan = { items: [{ type: "video", index: 0, clip: vi }], syncLocked: true, force: methods[m] };
            if (ai >= 0) plan.items.push({ type: "audio", index: 0, clip: ai });
            var t0 = new Date().getTime();
            var raw = nimbusRippleDelete(JSON.stringify(plan));
            var ms = new Date().getTime() - t0;
            var res = JSON.parse(raw), row = { method: methods[m], ms: ms, ok: !!res.success };
            if (res.success) {
                row.shifted = res.data.shifted; row.removed = res.data.removed; row.transitions = res.data.transitions;
                row.moveForm = res.data.moveForm;
                var li = _nimbusRippleSmokeFind(v, run.starts[4] - run.d, tol);
                row.lastClipShiftedBy = (li >= 0 && vl >= 0) ? (run.starts[4] - _timeToSeconds(v.clips[li].start)) : null;
                row.expectedShift = run.d;
                row.exact = li >= 0;
            } else { row.error = res.error; }
            results.push(row);
        }
        if (opt.gap !== false) {
            var gat = _nimbusRippleSmokeEnd(seq) + 1;
            var grun = _nimbusRippleSmokePlace(seq, item, gat, 5);
            var gv = seq.videoTracks[0], ga = seq.audioTracks.numTracks ? seq.audioTracks[0] : null;
            var gi = _nimbusRippleSmokeFind(gv, grun.starts[1], tol);
            gv.clips[gi].remove(false, false);
            if (ga) { var gj = _nimbusRippleSmokeFind(ga, grun.starts[1], tol); if (gj >= 0) ga.clips[gj].remove(false, false); }
            var g0 = new Date().getTime();
            var gr = _nimbusRippleClose(seq, "video", 0, grun.starts[1], grun.starts[2]);
            var gms = new Date().getTime() - g0;
            var gl = _nimbusRippleSmokeFind(gv, grun.starts[4] - grun.d, tol);
            results.push({ method: "gap:" + gr.method, ms: gms, ok: !!gr.ok && gl >= 0, shifted: gr.moved, error: gr.error, exact: gl >= 0 });
        }
        return _ok({ ok: true, results: results, version: String(app.version) });
    } catch (e) { return _err("nimbusRippleSmoke failed: " + (e.message || String(e))); }
}
