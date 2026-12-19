// Nimbus trim skill, host side (ES3 ExtendScript). Python plans every clip's new timing (editing/trim.py);
// this applies the plan in ONE round trip, checks it first, verifies it after, and puts everything back on failure.
// Reuses the timing readers in premiere.jsx (_mcpReadClipTiming, _mcpProjectItemDurationSeconds).

var NIMBUS_TRIM_FIELDS = ["start", "end", "inPoint", "outPoint"];

function _nimbusTrimTrack(seq, kind, index) {
    var coll = (kind === "audio") ? seq.audioTracks : seq.videoTracks;
    if (!coll || index < 0 || index >= coll.numTracks) return null;
    return coll[index];
}

function _nimbusTrimClip(seq, ch) {
    var track = _nimbusTrimTrack(seq, ch.kind, ch.track);
    if (!track) return { error: ch.kind + " track " + (ch.track + 1) + " no longer exists" };
    var locked = false;
    try { locked = !!(track.isLocked && track.isLocked()); } catch (e) { locked = false; }
    if (locked) return { error: ch.kind + " track " + (ch.track + 1) + " is locked" };
    if (!track.clips || ch.index < 0 || ch.index >= track.clips.numItems) return { error: "clip " + ch.name + " is no longer on the track" };
    return { clip: track.clips[ch.index] };
}

// Write only the fields that differ, in an order that never makes in >= out or start >= end for a moment.
function _nimbusTrimWrite(clip, to) {
    var cur = {
        start: _timeToSeconds(clip.start), end: _timeToSeconds(clip.end),
        inPoint: _timeToSeconds(clip.inPoint), outPoint: _timeToSeconds(clip.outPoint)
    };
    var writes = 0;
    function put(name) {
        if (Math.abs(cur[name] - to[name]) > 0.000001) {
            clip[name] = _secondsToTime(to[name]);
            cur[name] = to[name];
            writes++;
        }
    }
    if (to.inPoint >= cur.outPoint) { put("outPoint"); put("inPoint"); } else { put("inPoint"); put("outPoint"); }
    if (to.start >= cur.end) { put("end"); put("start"); } else { put("start"); put("end"); }
    return writes;
}

function _nimbusTrimNear(a, b, tol) { return Math.abs(a - b) <= tol; }

// Put every touched clip back as it was (newest change first). Returns true when all read back right.
function _nimbusTrimRollback(seq, done, tol) {
    var ok = true;
    for (var i = done.length - 1; i >= 0; i--) {
        var r = _nimbusTrimClip(seq, done[i]);
        if (r.error) { ok = false; continue; }
        try { _nimbusTrimWrite(r.clip, done[i].was); } catch (e) { ok = false; }
    }
    return ok;
}

// planJson: {fps, changes:[{kind, track, index, name, fresh, was:{4 times}, to:{4 times}}]} in write order.
// fresh = first time the plan touches this clip, so "was" must match the live clip (guards against a stale read).
function nimbusTrimApply(planJson) {
    try {
        var plan = JSON.parse(String(planJson || "{}"));
        var changes = plan.changes || [];
        if (!app.project || !app.project.activeSequence) return _err("No active sequence");
        var seq = app.project.activeSequence;
        var fps = Number(plan.fps) > 0 ? Number(plan.fps) : 30;
        var tolT = 0.5 / fps;
        if (!changes.length) return _err("Nothing to change");

        // 1. Check everything before writing anything.
        var i, f, r, st;
        for (i = 0; i < changes.length; i++) {
            var ch = changes[i];
            r = _nimbusTrimClip(seq, ch);
            if (r.error) return _err(r.error);
            st = _mcpReadClipTiming(r.clip);
            if (st.error) return _err(ch.name + ": " + st.error);
            if (ch.fresh) {
                for (f = 0; f < 4; f++) {
                    var fld = NIMBUS_TRIM_FIELDS[f];
                    var tol = (fld === "start" || fld === "end") ? tolT : tolT * Math.max(1, st.rate);
                    if (!_nimbusTrimNear(st[fld], ch.was[fld], tol)) {
                        return _err(ch.name + " changed since the timeline was read (" + fld + " is " + st[fld] + ", expected " + ch.was[fld] + "); try again");
                    }
                }
            }
            if (ch.to.inPoint < -0.0005) return _err(ch.name + " has no source left before its start");
            if (st.mediaDuration !== null && ch.to.outPoint > st.mediaDuration + tolT * Math.max(1, st.rate)) {
                var left = Math.floor((st.mediaDuration - st.outPoint) * fps / st.rate + 0.0001);
                return _err(ch.name + " has only " + (left < 0 ? 0 : left) + " frames of source left after its end");
            }
        }

        // 2. Write in the order the plan gives.
        var done = [];
        var writes = 0;
        try {
            for (i = 0; i < changes.length; i++) {
                r = _nimbusTrimClip(seq, changes[i]);
                if (r.error) throw new Error(r.error);
                done.push(changes[i]);
                writes += _nimbusTrimWrite(r.clip, changes[i].to);
            }
        } catch (we) {
            var back = _nimbusTrimRollback(seq, done, tolT);
            return _err("Premiere refused the trim (" + we.message + ")" + (back ? "; everything was put back" : "; could not fully put it back, use undo"));
        }

        // 3. Read everything back; any mismatch undoes the whole plan.
        var results = [];
        for (i = 0; i < changes.length; i++) {
            r = _nimbusTrimClip(seq, changes[i]);
            var bad = r.error || "";
            if (!bad) {
                st = _mcpReadClipTiming(r.clip);
                if (st.error) bad = st.error;
                else {
                    for (f = 0; f < 4; f++) {
                        var fl = NIMBUS_TRIM_FIELDS[f];
                        var tl = (fl === "start" || fl === "end") ? tolT : tolT * 2 * Math.max(1, st.rate);
                        if (!_nimbusTrimNear(st[fl], changes[i].to[fl], tl)) {
                            bad = fl + " read back as " + st[fl] + ", wanted " + changes[i].to[fl];
                            break;
                        }
                    }
                }
            }
            if (bad) {
                var back2 = _nimbusTrimRollback(seq, done, tolT);
                return _err("Premiere did not apply the trim on " + changes[i].name + ": " + bad + (back2 ? "; everything was put back" : "; could not fully put it back, use undo"));
            }
            results.push({ kind: changes[i].kind, track: changes[i].track, index: changes[i].index, name: changes[i].name,
                start: st.start, end: st.end, inPoint: st.inPoint, outPoint: st.outPoint });
        }
        return _ok({ verified: true, applied: changes.length, writes: writes, results: results });
    } catch (e) { return _err("nimbusTrimApply failed: " + (e.message || e)); }
}

// How much source is left either side of clips: refsJson = [{kind, track, index}]. Frames, tail null when unknown.
function nimbusTrimHandles(refsJson) {
    try {
        var refs = JSON.parse(String(refsJson || "[]"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence");
        var timebase = Number(seq.timebase);
        var fps = timebase > 0 ? 254016000000 / timebase : 30;
        var out = [];
        for (var i = 0; i < refs.length; i++) {
            var track = _nimbusTrimTrack(seq, refs[i].kind, refs[i].track);
            if (!track || !track.clips || refs[i].index >= track.clips.numItems) { out.push({ ref: refs[i], error: "clip not found" }); continue; }
            var st = _mcpReadClipTiming(track.clips[refs[i].index]);
            if (st.error) { out.push({ ref: refs[i], error: st.error }); continue; }
            out.push({
                ref: refs[i],
                head: Math.floor(st.inPoint * fps / st.rate + 0.0001),
                tail: st.mediaDuration === null ? null : Math.max(0, Math.floor((st.mediaDuration - st.outPoint) * fps / st.rate + 0.0001))
            });
        }
        return _ok({ fps: fps, handles: out });
    } catch (e) { return _err("nimbusTrimHandles failed: " + (e.message || e)); }
}
