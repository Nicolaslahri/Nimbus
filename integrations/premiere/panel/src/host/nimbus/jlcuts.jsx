// Nimbus J-cut / L-cut skill, host side (ES3 ExtendScript). Python plans every audio clip's new timing
// (editing/jlcuts.py); this applies the plan in ONE round trip, checks it first, verifies it after, and puts
// everything back if Premiere does not end up exactly where the plan says.
// Write/verify pattern adapted from nimbus/trim.jsx (same project, MIT). Uses _mcpReadClipTiming from premiere.jsx.

var NIMBUS_JLCUTS_FIELDS = ["start", "end", "inPoint", "outPoint"];

function _nimbusJlcutsClip(seq, ch) {
    var coll = seq.audioTracks;
    if (!coll || ch.track < 0 || ch.track >= coll.numTracks) return { error: "audio track " + (ch.track + 1) + " no longer exists" };
    var track = coll[ch.track];
    var locked = false;
    try { locked = !!(track.isLocked && track.isLocked()); } catch (e) { locked = false; }
    if (locked) return { error: "audio track " + (ch.track + 1) + " is locked" };
    if (!track.clips || ch.index < 0 || ch.index >= track.clips.numItems) return { error: "clip " + ch.name + " is no longer on the track" };
    return { clip: track.clips[ch.index] };
}

// Write only the fields that differ, in an order that never makes in >= out or start >= end for a moment.
function _nimbusJlcutsWrite(clip, to) {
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

function _nimbusJlcutsNear(a, b, tol) { return Math.abs(a - b) <= tol; }

// Put every touched clip back as it was (newest change first). Returns true when all went back.
function _nimbusJlcutsRollback(seq, done) {
    var ok = true;
    for (var i = done.length - 1; i >= 0; i--) {
        var r = _nimbusJlcutsClip(seq, done[i]);
        if (r.error) { ok = false; continue; }
        try { _nimbusJlcutsWrite(r.clip, done[i].was); } catch (e) { ok = false; }
    }
    return ok;
}

// planJson: {fps, changes:[{track, index, name, fresh, was:{4 times}, to:{4 times}}]} in write order (audio clips only).
// fresh = first time the plan touches this clip, so "was" must match the live clip (guards against a stale read).
function nimbusJlcutsApply(planJson) {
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
            r = _nimbusJlcutsClip(seq, ch);
            if (r.error) return _err(r.error);
            st = _mcpReadClipTiming(r.clip);
            if (st.error) return _err(ch.name + ": " + st.error);
            if (ch.fresh) {
                for (f = 0; f < 4; f++) {
                    var fld = NIMBUS_JLCUTS_FIELDS[f];
                    var tol = (fld === "start" || fld === "end") ? tolT : tolT * Math.max(1, st.rate);
                    if (!_nimbusJlcutsNear(st[fld], ch.was[fld], tol)) {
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

        // 2. Write in the order the plan gives (shrinking neighbours first, so clips never overlap).
        var done = [];
        var writes = 0;
        try {
            for (i = 0; i < changes.length; i++) {
                r = _nimbusJlcutsClip(seq, changes[i]);
                if (r.error) throw new Error(r.error);
                done.push(changes[i]);
                writes += _nimbusJlcutsWrite(r.clip, changes[i].to);
            }
        } catch (we) {
            var back = _nimbusJlcutsRollback(seq, done);
            return _err("Premiere refused the edit (" + we.message + ")" + (back ? "; everything was put back" : "; could not fully put it back, use undo"));
        }

        // 3. Read back each clip once, against the LAST thing the plan wanted for it; any mismatch undoes the plan.
        var last = {};
        for (i = 0; i < changes.length; i++) last[changes[i].track + ":" + changes[i].index] = i;
        var results = [];
        for (i = 0; i < changes.length; i++) {
            if (last[changes[i].track + ":" + changes[i].index] !== i) continue;
            r = _nimbusJlcutsClip(seq, changes[i]);
            var bad = r.error || "";
            if (!bad) {
                st = _mcpReadClipTiming(r.clip);
                if (st.error) bad = st.error;
                else {
                    for (f = 0; f < 4; f++) {
                        var fl = NIMBUS_JLCUTS_FIELDS[f];
                        var tl = (fl === "start" || fl === "end") ? tolT : tolT * 2 * Math.max(1, st.rate);
                        if (!_nimbusJlcutsNear(st[fl], changes[i].to[fl], tl)) {
                            bad = fl + " read back as " + st[fl] + ", wanted " + changes[i].to[fl];
                            break;
                        }
                    }
                }
            }
            if (bad) {
                var back2 = _nimbusJlcutsRollback(seq, done);
                return _err("Premiere did not apply the edit on " + changes[i].name + ": " + bad + (back2 ? "; everything was put back" : "; could not fully put it back, use undo"));
            }
            results.push({ track: changes[i].track, index: changes[i].index, name: changes[i].name,
                start: st.start, end: st.end, inPoint: st.inPoint, outPoint: st.outPoint });
        }
        return _ok({ verified: true, applied: results.length, writes: writes, results: results });
    } catch (e) { return _err("nimbusJlcutsApply failed: " + (e.message || e)); }
}

// Source left after each audio clip's end (an L-cut needs it): refsJson = [{track, index}].
// Frames at the sequence rate, tail null when Premiere does not report the media length.
function nimbusJlcutsHandles(refsJson) {
    try {
        var refs = JSON.parse(String(refsJson || "[]"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence");
        var timebase = Number(seq.timebase);
        var fps = timebase > 0 ? 254016000000 / timebase : 30;
        var out = [];
        for (var i = 0; i < refs.length; i++) {
            var coll = seq.audioTracks;
            if (!coll || refs[i].track < 0 || refs[i].track >= coll.numTracks) { out.push({ ref: refs[i], error: "track not found" }); continue; }
            var track = coll[refs[i].track];
            if (!track.clips || refs[i].index < 0 || refs[i].index >= track.clips.numItems) { out.push({ ref: refs[i], error: "clip not found" }); continue; }
            var st = _mcpReadClipTiming(track.clips[refs[i].index]);
            if (st.error) { out.push({ ref: refs[i], error: st.error }); continue; }
            out.push({
                ref: refs[i],
                head: Math.floor(st.inPoint * fps / st.rate + 0.0001),
                tail: st.mediaDuration === null ? null : Math.max(0, Math.floor((st.mediaDuration - st.outPoint) * fps / st.rate + 0.0001))
            });
        }
        return _ok({ fps: fps, handles: out });
    } catch (e) { return _err("nimbusJlcutsHandles failed: " + (e.message || e)); }
}
