// Nimbus speed skill: clip speed, reverse, pitch, duration fitting and freeze frames. ES3 ExtendScript.
// Premiere has no plain-DOM setSpeed, so the change goes through the QE clip (setSpeed with its real five
// arguments: multiplier, duration ticks, reverse, keep pitch, ripple). The five-argument form, the "restore the
// trims afterwards" step and the linked-audio handling follow hetpatel-11/adobe_premiere_pro_mcp (MIT).
// Everything is read back after writing and reported as verified:true/false.

var NIMBUS_SPEED_TPS = 254016000000;

function _nimbusSpeedNum(v, d) { var n = Number(v); return (isNaN(n) || !isFinite(n)) ? d : n; }

function _nimbusSpeedTime(seconds) { var t = new Time(); t.seconds = seconds; return t; }

function _nimbusSpeedFramePeriod(seq) {
    var tb = _nimbusSpeedNum(_nimbusTry(function () { return seq.timebase; }, 0), 0);
    return tb > 0 ? tb / NIMBUS_SPEED_TPS : 1 / 30;
}

// Find a DOM clip by nodeId (best), else by track/index when the start time still matches.
function _nimbusSpeedFind(seq, spec) {
    var kinds = ["video", "audio"];
    var k, t, c, coll, track, clip;
    if (spec.nodeId) {
        // A node id that is not unique must never pick the wrong clip: collect every match; with more than one, only the one that
        // also starts where the caller saw it counts (else fall through to the track/index lookup below).
        var hits = [];
        for (k = 0; k < 2; k++) {
            coll = (kinds[k] === "video") ? seq.videoTracks : seq.audioTracks;
            for (t = 0; t < coll.numTracks; t++) {
                track = coll[t];
                for (c = 0; c < track.clips.numItems; c++) {
                    clip = track.clips[c];
                    if (String(_nimbusTry(function () { return clip.nodeId; }, "")) === String(spec.nodeId))
                        hits.push({ clip: clip, track: track, trackType: kinds[k], trackIndex: t, clipIndex: c });
                }
            }
        }
        if (hits.length === 1) return hits[0];
        for (var h = 0; h < hits.length; h++) {
            if (spec.start !== undefined && spec.trackType === hits[h].trackType && spec.trackIndex === hits[h].trackIndex &&
                Math.abs(_nimbusSecs(hits[h].clip.start) - Number(spec.start)) < 0.002) return hits[h];
        }
    }
    if (spec.trackType && spec.trackIndex !== undefined && spec.clipIndex !== undefined) {
        coll = (spec.trackType === "audio") ? seq.audioTracks : seq.videoTracks;
        if (spec.trackIndex >= 0 && spec.trackIndex < coll.numTracks) {
            track = coll[spec.trackIndex];
            if (spec.clipIndex >= 0 && spec.clipIndex < track.clips.numItems) {
                clip = track.clips[spec.clipIndex];
                if (spec.start === undefined || Math.abs(_nimbusSecs(clip.start) - Number(spec.start)) < 0.002)
                    return { clip: clip, track: track, trackType: spec.trackType, trackIndex: spec.trackIndex, clipIndex: spec.clipIndex };
            }
        }
    }
    return null;
}

// What a clip is doing right now.
function _nimbusSpeedState(clip) {
    var raw = _nimbusSpeedNum(_nimbusTry(function () { return clip.getSpeed(); }, 1), 1);
    var rev = _nimbusTry(function () { return clip.isSpeedReversed(); }, null);
    if (rev === null) rev = raw < 0;
    var start = _nimbusSecs(clip.start), end = _nimbusSecs(clip.end);
    return { start: start, end: end, duration: end - start, inPoint: _nimbusSecs(clip.inPoint), outPoint: _nimbusSecs(clip.outPoint),
             speed: Math.abs(raw) > 0 ? Math.abs(raw) : 1, reversed: !!rev };
}

// True when the clip's Time Remapping > Speed is keyframed (a speed ramp lives there).
function _nimbusSpeedRamped(clip) {
    return !!_nimbusTry(function () {
        for (var i = 0; i < clip.components.numItems; i++) {
            var comp = clip.components[i];
            if (String(comp.displayName) === "Time Remapping" || /timeRemapping/i.test(String(comp.matchName))) {
                for (var j = 0; j < comp.properties.numItems; j++) {
                    var p = comp.properties[j];
                    if (String(p.displayName) === "Speed" && p.isTimeVarying && p.isTimeVarying()) return true;
                }
            }
        }
        return false;
    }, false);
}

// The QE twin of a DOM clip: same track, type "Clip", same start (QE lists gaps and transitions too).
function _nimbusSpeedQe(seq, found) {
    app.enableQE();
    var qs = qe.project.getActiveSequence();
    if (!qs) return null;
    var sid = String(_nimbusTry(function () { return seq.sequenceID; }, ""));
    var qid = String(_nimbusTry(function () { return qs.guid; }, ""));
    if (sid && qid && sid !== qid) return null;
    var qt = (found.trackType === "audio") ? qs.getAudioTrackAt(found.trackIndex) : qs.getVideoTrackAt(found.trackIndex);
    if (!qt) return null;
    var want = String(_nimbusTry(function () { return found.clip.start.ticks; }, ""));
    var wantSec = _nimbusSecs(found.clip.start), best = null, bestD = 0;
    for (var i = 0; i < qt.numItems; i++) {
        var it = qt.getItemAt(i);
        if (!it) continue;
        if (String(_nimbusTry(function () { return it.type; }, "")) !== "Clip") continue;
        var ticks = String(_nimbusTry(function () { return it.start.ticks; }, ""));
        if (want && ticks === want) return it;
        var d = Math.abs(_nimbusSecs(_nimbusTry(function () { return it.start; }, 0)) - wantSec);
        if (best === null || d < bestD) { best = it; bestD = d; }
    }
    return (best !== null && bestD < 0.001) ? best : null;
}

// Clips after this one on the same track (for the ripple check).
function _nimbusSpeedTrailing(track, afterSeconds, selfId) {
    var out = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        if (String(_nimbusTry(function () { return c.nodeId; }, "")) === String(selfId)) continue;
        var s = _nimbusSecs(c.start);
        if (s >= afterSeconds - 0.0005) out.push({ id: String(_nimbusTry(function () { return c.nodeId; }, "")), start: s });
    }
    return out;
}

// Move the clips after a retimed clip so they sit at (their first start + delta). Order matters: pushing right goes last clip first,
// pulling left goes first clip first, so no clip ever lands on another. Reads the real start of each clip again (it may have moved
// already when Premiere rippled by itself). Returns how many are NOT where they should be afterwards.
// UNVERIFIED on Premiere 27.0.1: relies on _nimbusRippleMoveOne (02_ripple.jsx), which tries delta then absolute move(Time).
function _nimbusSpeedMoveTrailing(track, trailing, delta, tol) {
    var order = [], i, j, bad = 0;
    for (i = 0; i < trailing.length; i++) order.push(trailing[i]);
    if (delta > 0) order.reverse();
    for (i = 0; i < order.length; i++) {
        var want = order[i].start + delta, hit = null;
        for (j = 0; j < track.clips.numItems; j++) {
            var cj = track.clips[j];
            if (String(_nimbusTry(function () { return cj.nodeId; }, "")) === order[i].id) { hit = cj; break; }
        }
        if (!hit) { bad++; continue; }
        var cur = _nimbusSecs(hit.start);
        if (Math.abs(cur - want) <= tol) continue;
        var ok = false;
        if (typeof _nimbusRippleMoveOne === "function" && typeof _nimbusRippleReadClip === "function") {
            var r = _nimbusTry(function () { return _nimbusRippleMoveOne(hit, cur, want, _nimbusRippleReadClip(hit), tol); }, null);
            ok = !!(r && r.ok);
        }
        if (!ok) bad++;
    }
    return bad;
}

// Change one clip. ratio > 0 is the absolute speed wanted. reverseMode: "keep" | "on" | "off" | "toggle".
function _nimbusSpeedOne(seq, spec, ratio, reverseMode, pitch, ripple, force) {
    var rep = { name: String(spec.name || ""), nodeId: String(spec.nodeId || ""), trackType: spec.trackType, trackIndex: spec.trackIndex,
                ok: false, verified: false, changed: false, mutations: 0, warnings: [] };
    var found = _nimbusSpeedFind(seq, spec);
    if (!found) { rep.error = "clip not found (the timeline changed?)"; return rep; }
    var clip = found.clip;
    rep.name = String(_nimbusTry(function () { return clip.name; }, rep.name));
    rep.nodeId = String(_nimbusTry(function () { return clip.nodeId; }, rep.nodeId));
    rep.trackType = found.trackType; rep.trackIndex = found.trackIndex; rep.clipIndex = found.clipIndex;
    var before = _nimbusSpeedState(clip);
    rep.before = before;
    if (!force && _nimbusSpeedRamped(clip)) { rep.error = "has a speed ramp (time remapping keyframes); change it with the keyframes tool"; return rep; }
    var wantRev = before.reversed;
    if (reverseMode === "on") wantRev = true;
    else if (reverseMode === "off") wantRev = false;
    else if (reverseMode === "toggle") wantRev = !before.reversed;
    if (!(ratio > 0)) ratio = before.speed;
    if (ratio < 0.0099 || ratio > 100.01) { rep.error = "speed " + Math.round(ratio * 10000) / 100 + "% is outside Premiere's 1% to 10000% range"; return rep; }
    var tol = _nimbusSpeedFramePeriod(seq) / 2 + 0.000001;
    if (Math.abs(ratio - before.speed) < 0.000001 && wantRev === before.reversed) {
        rep.ok = true; rep.verified = true; rep.after = before; rep.speed = before.speed; rep.reversed = before.reversed;
        rep.note = "already at that speed"; return rep;
    }
    var span = before.outPoint - before.inPoint;
    var expected = span / ratio;
    var trailing = ripple ? _nimbusSpeedTrailing(found.track, before.end, rep.nodeId) : [];
    var qc = null;
    try { qc = _nimbusSpeedQe(seq, found); } catch (eq) { rep.error = "QE not available: " + eq.message; return rep; }
    if (!qc || typeof qc.setSpeed !== "function") { rep.error = "could not reach this clip through Premiere's QE API"; return rep; }
    try {
        try { qc.setSpeed(ratio, String(Math.round(expected * NIMBUS_SPEED_TPS)), wantRev, !!pitch, !!ripple); }
        catch (e1) { qc.setSpeed(ratio, "", wantRev, !!pitch, !!ripple); }
        rep.mutations++;
    } catch (e2) { rep.error = "setSpeed failed: " + (e2.message || e2); return rep; }
    // QE may re-resolve the media range: put the source trims back, then the exact length.
    var again = _nimbusSpeedFind(seq, { nodeId: rep.nodeId, trackType: found.trackType, trackIndex: found.trackIndex, clipIndex: found.clipIndex, start: before.start });
    if (!again) { rep.error = "clip disappeared after the speed change; check the timeline"; return rep; }
    clip = again.clip;
    var mid = _nimbusSpeedState(clip);
    if (Math.abs(mid.inPoint - before.inPoint) > tol) { try { clip.inPoint = _nimbusSpeedTime(before.inPoint); rep.mutations++; } catch (e3) {} }
    if (Math.abs(mid.outPoint - before.outPoint) > tol) { try { clip.outPoint = _nimbusSpeedTime(before.outPoint); rep.mutations++; } catch (e4) {} }
    mid = _nimbusSpeedState(clip);
    if (Math.abs(mid.duration - expected) > tol) {
        // QE did not give the clip its new length (Premiere 27: the speed changed, the clip kept its old duration and its content was cut).
        // Make room first when it grows (later clips move right), set the end, then close the gap when it shrinks (later clips move left).
        var delta = expected - before.duration;
        if (ripple && trailing.length && delta > tol) {
            if (_nimbusSpeedMoveTrailing(found.track, trailing, delta, tol) > 0) rep.warnings.push("later clips could not all be moved right");
        }
        try { clip.end = _nimbusSpeedTime(mid.start + expected); rep.mutations++; } catch (e5) {}
        if (ripple && trailing.length && delta < -tol) {
            if (_nimbusSpeedMoveTrailing(found.track, trailing, delta, tol) > 0) rep.warnings.push("later clips could not all be moved left");
        }
        again = _nimbusSpeedFind(app.project.activeSequence, { nodeId: rep.nodeId, trackType: found.trackType, trackIndex: found.trackIndex, clipIndex: found.clipIndex, start: before.start });
        if (again) clip = again.clip;
    }
    // read it back through a fresh lookup of the sequence, not through the object we just wrote to
    var fresh = _nimbusSpeedFind(app.project.activeSequence, { nodeId: rep.nodeId, trackType: found.trackType, trackIndex: found.trackIndex, clipIndex: found.clipIndex, start: before.start });
    if (fresh) clip = fresh.clip;
    var after = _nimbusSpeedState(clip);
    rep.after = after; rep.speed = after.speed; rep.reversed = after.reversed;
    rep.changed = true;
    rep.verified = Math.abs(after.speed - ratio) < 0.001 * Math.max(1, ratio) && after.reversed === wantRev &&
        Math.abs(after.duration - expected) <= tol && Math.abs(after.start - before.start) <= tol;
    if (!rep.verified) rep.error = "could not verify the change (speed now " + Math.round(after.speed * 10000) / 100 + "%, length " +
        Math.round(after.duration * 1000) / 1000 + " s, wanted " + Math.round(expected * 1000) / 1000 + " s)";
    rep.ok = rep.verified;
    // Ripple check: later clips on this track should have moved by the length change.
    var shift = after.duration - before.duration;
    if (ripple && trailing.length && Math.abs(shift) > tol) {
        var moved = 0, i, j, now;
        for (i = 0; i < trailing.length; i++) {
            for (j = 0; j < found.track.clips.numItems; j++) {
                var cj = found.track.clips[j];
                if (String(_nimbusTry(function () { return cj.nodeId; }, "")) === trailing[i].id) {
                    now = _nimbusSecs(cj.start);
                    if (Math.abs(now - (trailing[i].start + shift)) <= tol) moved++;
                }
            }
        }
        if (moved !== trailing.length) {
            _nimbusSpeedMoveTrailing(found.track, trailing, shift, tol);
            moved = 0;
            for (i = 0; i < trailing.length; i++) {
                for (j = 0; j < found.track.clips.numItems; j++) {
                    var ck = found.track.clips[j];
                    if (String(_nimbusTry(function () { return ck.nodeId; }, "")) === trailing[i].id &&
                        Math.abs(_nimbusSecs(ck.start) - (trailing[i].start + shift)) <= tol) moved++;
                }
            }
        }
        rep.rippled = (moved === trailing.length);
        rep.trailing = trailing.length;
        if (!rep.rippled) rep.warnings.push("later clips on " + (found.trackType === "audio" ? "A" : "V") + (found.trackIndex + 1) + " did not all shift");
    }
    return rep;
}

// The clip plus the clips linked to it (video and its audio).
function _nimbusSpeedGroup(seq, spec, withLinked) {
    var found = _nimbusSpeedFind(seq, spec);
    var list = [];
    if (!found) return list;
    var seen = {};
    function add(f) {
        var id = String(_nimbusTry(function () { return f.clip.nodeId; }, ""));
        if (id && seen[id]) return;
        if (id) seen[id] = true;
        list.push({ nodeId: id, trackType: f.trackType, trackIndex: f.trackIndex, clipIndex: f.clipIndex,
                    start: _nimbusSecs(f.clip.start), name: String(_nimbusTry(function () { return f.clip.name; }, "")) });
    }
    add(found);
    if (withLinked) {
        var links = _nimbusTry(function () { return found.clip.getLinkedItems(); }, null);
        var n = links ? _nimbusSpeedNum(links.numItems !== undefined ? links.numItems : links.length, 0) : 0;
        for (var i = 0; i < n; i++) {
            var lid = String(_nimbusTry(function () { return links[i].nodeId; }, ""));
            var lf = lid ? _nimbusSpeedFind(seq, { nodeId: lid }) : null;
            // Premiere 27 can list more than the picture/sound partner: only a clip that sits on the same stretch of the
            // timeline (same start and end, within a frame) and on another track counts as linked. Nothing else is touched.
            if (lf && !(lf.trackType === found.trackType && lf.trackIndex === found.trackIndex)) {
                var fr = _nimbusSpeedFramePeriod(seq) * 1.5;
                if (Math.abs(_nimbusSecs(lf.clip.start) - _nimbusSecs(found.clip.start)) <= fr &&
                    Math.abs(_nimbusSecs(lf.clip.end) - _nimbusSecs(found.clip.end)) <= fr) add(lf);
            }
        }
    }
    return list;
}

// nimbusSpeedApply: the main operation.
//   itemsJson  [{nodeId, trackType, trackIndex, clipIndex, start, name}] the clips the user means
//   mode       "set" (speed = absolute multiplier) | "multiply" (times each clip's current speed) |
//              "fit" (speed so the clip lasts `speed` seconds) | "keep" (leave the speed alone)
//   reverse    "keep" | "on" | "off" | "toggle"
//   pitch      keep the audio pitch      ripple  shift later clips      linked  also change linked audio/video
function nimbusSpeedApply(itemsJson, mode, speed, reverse, pitch, ripple, linked, force) {
    var items;
    try { items = JSON.parse(String(itemsJson || "[]")); } catch (e) { return _err("Invalid clip list: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    mode = String(mode || "set"); speed = _nimbusSpeedNum(speed, 0);
    var doPitch = !(pitch === false || pitch === "false"), doRipple = (ripple === true || ripple === "true");
    var withLinked = !(linked === false || linked === "false"), doForce = (force === true || force === "true");
    var revMode = String(reverse || "keep");
    var done = {}, results = [], mutations = 0, i, g, k;
    for (i = 0; i < items.length; i++) {
        var group = _nimbusSpeedGroup(seq, items[i], withLinked);
        if (!group.length) { results.push({ name: String(items[i].name || ""), ok: false, error: "clip not found" }); continue; }
        // Work out the target speed from the lead clip so linked clips stay in step.
        var lead = _nimbusSpeedFind(seq, group[0]);
        var ratio;
        if (!lead) { results.push({ name: group[0].name, ok: false, error: "clip not found" }); continue; }
        var st = _nimbusSpeedState(lead.clip);
        if (mode === "multiply") ratio = st.speed * speed;
        else if (mode === "fit") ratio = speed > 0 ? (st.outPoint - st.inPoint) / speed : 0;
        else if (mode === "keep") ratio = st.speed;
        else ratio = speed;
        for (g = 0; g < group.length; g++) {
            // key by place, not nodeId alone: a clip without a readable nodeId must not hide the others
            var dkey = group[g].trackType + ":" + group[g].trackIndex + ":" + group[g].clipIndex + ":" + (group[g].nodeId || "");
            if (done[dkey]) continue;
            done[dkey] = true;
            var r = _nimbusSpeedOne(seq, group[g], ratio, revMode, doPitch, doRipple, doForce);
            r.lead = (g === 0);
            mutations += r.mutations;
            results.push(r);
        }
    }
    var allOk = results.length > 0;
    for (k = 0; k < results.length; k++) if (!results[k].ok) allOk = false;
    return _ok({ results: results, mutations: mutations, ok: allOk,
                 sequenceSeconds: _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0)) });
}

// nimbusSpeedRead: speed, direction, length and whether a speed ramp exists, for the given clips.
function nimbusSpeedRead(itemsJson) {
    var items;
    try { items = JSON.parse(String(itemsJson || "[]")); } catch (e) { return _err("Invalid clip list: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var out = [];
    for (var i = 0; i < items.length; i++) {
        var f = _nimbusSpeedFind(seq, items[i]);
        if (!f) { out.push({ name: String(items[i].name || ""), found: false }); continue; }
        var s = _nimbusSpeedState(f.clip);
        out.push({ name: String(_nimbusTry(function () { return f.clip.name; }, "")), found: true, nodeId: String(_nimbusTry(function () { return f.clip.nodeId; }, "")),
                   trackType: f.trackType, trackIndex: f.trackIndex, speed: s.speed, reversed: s.reversed, duration: s.duration,
                   start: s.start, end: s.end, sourceSeconds: s.outPoint - s.inPoint, ramped: _nimbusSpeedRamped(f.clip) });
    }
    return _ok({ clips: out });
}

// ---------------------------------------------------------------- freeze frame

function _nimbusSpeedTimecode(seconds, fps) {
    var total = Math.round(seconds * fps), f = Math.round(fps);
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    var h = Math.floor(total / (f * 3600)), m = Math.floor((total % (f * 3600)) / (f * 60)), s = Math.floor((total % (f * 60)) / f), fr = total % f;
    return pad(h) + ":" + pad(m) + ":" + pad(s) + ":" + pad(fr);
}

function _nimbusSpeedAllIds(seq) {
    var ids = {}, k, t, c, coll;
    for (k = 0; k < 2; k++) {
        coll = (k === 0) ? seq.videoTracks : seq.audioTracks;
        for (t = 0; t < coll.numTracks; t++)
            for (c = 0; c < coll[t].clips.numItems; c++) ids[String(_nimbusTry(function () { return coll[t].clips[c].nodeId; }, ""))] = true;
    }
    return ids;
}

function _nimbusSpeedNewClips(seq, ids) {
    var out = [], k, t, c, coll, clip, id;
    for (k = 0; k < 2; k++) {
        coll = (k === 0) ? seq.videoTracks : seq.audioTracks;
        for (t = 0; t < coll.numTracks; t++)
            for (c = 0; c < coll[t].clips.numItems; c++) {
                clip = coll[t].clips[c];
                id = String(_nimbusTry(function () { return clip.nodeId; }, ""));
                if (!ids[id]) out.push({ nodeId: id, trackType: k === 0 ? "video" : "audio", trackIndex: t, clipIndex: c, clip: clip });
            }
    }
    return out;
}

function _nimbusSpeedMarks(pi, kind, value) {
    // Set or read the project item's source in/out mark. Returns the Time-like value read back, or null.
    try {
        if (value === undefined) return kind === "in" ? pi.getInPoint(4) : pi.getOutPoint(4);
        var t = _nimbusSpeedTime(value);
        try { if (kind === "in") pi.setInPoint(t, 4); else pi.setOutPoint(t, 4); }
        catch (e1) { if (kind === "in") pi.setInPoint(String(Math.round(value * NIMBUS_SPEED_TPS)), 4); else pi.setOutPoint(String(Math.round(value * NIMBUS_SPEED_TPS)), 4); }
        return kind === "in" ? pi.getInPoint(4) : pi.getOutPoint(4);
    } catch (e) { return null; }
}

// nimbusSpeedFreeze: hold the frame at `at` (timeline seconds) of one video clip for `seconds`, inserting it
// (later clips move right). Splits the clip at `at`, inserts one-frame holds stretched to length, silences
// the hold's audio. Premiere's own "Insert Frame Hold Segment" is not scriptable, hence this route.
function nimbusSpeedFreeze(nodeId, trackIndex, clipIndex, at, seconds) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    at = _nimbusSpeedNum(at, -1); seconds = _nimbusSpeedNum(seconds, 2);
    if (seconds <= 0) return _err("The freeze length must be above zero");
    var found = _nimbusSpeedFind(seq, { nodeId: nodeId, trackType: "video", trackIndex: Number(trackIndex), clipIndex: Number(clipIndex) });
    if (!found || found.trackType !== "video") return _err("Video clip not found");
    var clip = found.clip, st = _nimbusSpeedState(clip);
    if (_nimbusSpeedRamped(clip)) return _err("This clip has a speed ramp; freeze it from the keyframes tool");
    var frame = _nimbusSpeedFramePeriod(seq), tol = frame / 2 + 0.000001, fps = 1 / frame;
    if (at < st.start - tol || at >= st.end - tol) return _err("The playhead is not inside this clip");
    var pi = _nimbusTry(function () { return clip.projectItem; }, null);
    if (!pi) return _err("This clip has no project item to hold a frame from");
    var elapsed = at - st.start;
    var src = st.reversed ? st.outPoint - elapsed * st.speed - frame : st.inPoint + elapsed * st.speed;
    src = Math.max(st.inPoint, Math.round(src / frame) * frame);
    var group = _nimbusSpeedGroup(seq, { nodeId: nodeId, trackType: "video", trackIndex: Number(trackIndex), clipIndex: Number(clipIndex) }, true);
    var report = { at: at, seconds: seconds, sourceSeconds: src, segments: 0, mutations: 0, warnings: [] };
    var tracksToCut = [], i;
    for (i = 0; i < group.length; i++) tracksToCut.push({ type: group[i].trackType, index: group[i].trackIndex });
    var sequenceBefore = _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0));
    // 1. split at the playhead (not needed when the playhead is on the first frame)
    if (at > st.start + tol) {
        for (i = 0; i < tracksToCut.length; i++) {
            var rz = _nimbusRazorAt(seq, tracksToCut[i].type, tracksToCut[i].index, at);
            if (!rz.ok) return _err("Could not split the clip at the playhead: " + rz.error);
            if (!rz.already) report.mutations++;
            report.razorForm = rz.form;
        }
        var rf = null, vt = seq.videoTracks[found.trackIndex], j;
        for (j = 0; j < vt.clips.numItems; j++) if (Math.abs(_nimbusSecs(vt.clips[j].start) - at) <= tol) rf = vt.clips[j];
        if (!rf) return _err("The split did not land on the playhead (is the track locked?)");
    }
    // 2. the one-frame source range
    var oldIn = _nimbusSpeedMarks(pi, "in"), oldOut = _nimbusSpeedMarks(pi, "out");
    var gotIn = _nimbusSpeedMarks(pi, "in", src), gotOut = _nimbusSpeedMarks(pi, "out", src + frame);
    if (!gotIn || !gotOut || Math.abs(_nimbusSecs(gotIn) - src) > tol) return _err("Could not set the source range for the held frame");
    // 3. insert the holds
    var maxSeg = frame * 95, nSeg = Math.max(1, Math.ceil(seconds / maxSeg - 1e-9)), segLen = seconds / nSeg;
    var aIdx = 0;
    for (i = 0; i < group.length; i++) if (group[i].trackType === "audio") { aIdx = group[i].trackIndex; break; }
    var made = [], offset = 0, failure = null, s;
    for (s = 0; s < nSeg && !failure; s++) {
        var ids = _nimbusSpeedAllIds(seq);
        var ok = false;
        try { ok = seq.insertClip(pi, _nimbusSpeedTime(at + offset), found.trackIndex, aIdx); report.mutations++; } catch (eIns) { failure = "insert failed: " + (eIns.message || eIns); break; }
        var fresh = _nimbusSpeedNewClips(seq, ids), vNew = null, a;
        for (a = 0; a < fresh.length; a++) if (fresh[a].trackType === "video" && fresh[a].trackIndex === found.trackIndex) vNew = fresh[a];
        if (!vNew) { failure = "inserted clip not found" + (ok === false ? " (insert returned false)" : ""); break; }
        var vs = _nimbusSpeedState(vNew.clip);
        if (Math.abs(vs.start - (at + offset)) > tol || Math.abs(vs.duration - frame) > tol * 2) {
            failure = "the held frame came in as " + Math.round(vs.duration * 1000) / 1000 + " s, not one frame";
            made.push(vNew); for (a = 0; a < fresh.length; a++) if (fresh[a] !== vNew) made.push(fresh[a]);
            break;
        }
        for (a = 0; a < fresh.length; a++) made.push(fresh[a]);
        // stretch the frame (and its audio) to this segment's length, rippling later clips
        var sr = _nimbusSpeedOne(seq, { nodeId: vNew.nodeId, trackType: "video", trackIndex: vNew.trackIndex, clipIndex: vNew.clipIndex, start: vs.start },
                                 frame / segLen, "keep", false, true, true);
        report.mutations += sr.mutations;
        if (!sr.ok) { failure = "could not stretch the held frame: " + sr.error; break; }
        var vEnd = _nimbusSpeedState(_nimbusSpeedFind(seq, { nodeId: vNew.nodeId }).clip);
        for (a = 0; a < fresh.length; a++) {
            if (fresh[a].trackType !== "audio") continue;
            var af = _nimbusSpeedFind(seq, { nodeId: fresh[a].nodeId });
            if (!af) continue;
            var as0 = _nimbusSpeedState(af.clip);
            if (Math.abs(as0.duration - vEnd.duration) > tol) {
                var ar = _nimbusSpeedOne(seq, { nodeId: fresh[a].nodeId, trackType: "audio", trackIndex: af.trackIndex, clipIndex: af.clipIndex, start: as0.start },
                                         (as0.outPoint - as0.inPoint) / vEnd.duration, "keep", false, true, true);
                // the audio is silenced below, so only its length matters; fit it to the picture
                report.mutations += ar.mutations;
            }
            try { af.clip.disabled = true; report.mutations++; } catch (eMute) { report.warnings.push("could not silence the hold's audio"); }
        }
        report.segments++;
        offset += vEnd.duration;
    }
    // put the user's source marks back
    if (oldIn) _nimbusSpeedMarks(pi, "in", _nimbusSecs(oldIn));
    if (oldOut) _nimbusSpeedMarks(pi, "out", _nimbusSecs(oldOut));
    if (!oldIn || !oldOut) report.warnings.push("the source in/out marks of this media were changed");
    if (failure) {
        // take out what we added so the timeline is not left half done
        for (i = made.length - 1; i >= 0; i--) { try { var mf = _nimbusSpeedFind(seq, { nodeId: made[i].nodeId }); if (mf) mf.clip.remove(true, true); } catch (eRm) {} }
        return _err("Freeze frame failed: " + failure + ". Added clips were removed; the clip is still split at the playhead (undo once to rejoin).");
    }
    var sequenceAfter = _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0));
    report.sequenceBefore = sequenceBefore; report.sequenceAfter = sequenceAfter;
    report.addedSeconds = sequenceAfter - sequenceBefore;
    report.verified = Math.abs(report.addedSeconds - seconds) <= tol * (nSeg + 1);
    // where the picture continues
    var rest = null, vt2 = seq.videoTracks[found.trackIndex];
    for (i = 0; i < vt2.clips.numItems; i++) if (Math.abs(_nimbusSecs(vt2.clips[i].start) - (at + seconds)) <= tol * (nSeg + 1)) rest = vt2.clips[i];
    report.continuesAt = rest ? _nimbusSecs(rest.start) : null;
    if (!report.verified) report.warnings.push("the sequence grew by " + Math.round(report.addedSeconds * 1000) / 1000 + " s, expected " + seconds + " s");
    return _ok(report);
}
