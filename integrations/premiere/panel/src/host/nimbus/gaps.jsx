// Nimbus gaps: move clips left to close gaps, all-or-nothing and verified. ES3 ExtendScript.
// Python (editing/gaps.py) plans every move; this only carries it out safely:
//   1. preflight: every clip is found, matches the expected name and start, and its track is unlocked
//   2. apply: write the new start/end of each clip (head first when moving left)
//   3. verify: read each clip back (timing and source in/out unchanged); on any mismatch put everything back

function _nimbusGapsTrack(seq, kind, index) {
    var tracks = (kind === "audio") ? seq.audioTracks : seq.videoTracks;
    if (index < 0 || index >= tracks.numTracks) return null;
    return tracks[index];
}

function _nimbusGapsRead(clip) {
    return {
        s: _timeToSeconds(clip.start), e: _timeToSeconds(clip.end),
        i: _timeToSeconds(clip.inPoint), o: _timeToSeconds(clip.outPoint)
    };
}

// Write start/end in the order that never makes a clip momentarily negative-length.
function _nimbusGapsWrite(clip, s, e) {
    var curEnd = _timeToSeconds(clip.end);
    if (s >= curEnd) { clip.end = _secondsToTime(e); clip.start = _secondsToTime(s); }
    else { clip.start = _secondsToTime(s); clip.end = _secondsToTime(e); }
}

function _nimbusGapsClose(a, b, tol) { return Math.abs(a - b) <= tol; }

// movesJson: [{t:"video"|"audio", k:trackIndex, i:clipIndex, name, s:oldStart, e:oldEnd, ns:newStart}] in apply order.
function nimbusGapsApply(movesJson, tolerance) {
    var moves;
    try { moves = JSON.parse(String(movesJson || "[]")); } catch (pe) { return _err("Invalid gap plan: " + pe.message); }
    if (!app.project || !app.project.activeSequence) return _err("No active sequence");
    var seq = app.project.activeSequence;
    var tol = Number(tolerance);
    if (isNaN(tol) || tol <= 0) tol = 0.04;
    if (moves.length === 0) return _ok({ moved: 0, verified: true, results: [] });

    // 1. preflight
    var work = [];
    var n;
    for (n = 0; n < moves.length; n++) {
        var m = moves[n];
        var tr = _nimbusGapsTrack(seq, m.t, m.k);
        if (!tr) return _err("Track " + m.t + " " + (m.k + 1) + " no longer exists; nothing was changed");
        var locked = false;
        try { locked = !!tr.isLocked(); } catch (le) { locked = false; }
        if (locked) return _err("Track " + m.t + " " + (m.k + 1) + " is locked; nothing was changed");
        if (m.i < 0 || m.i >= tr.clips.numItems) return _err("Clip " + m.name + " moved since it was read; nothing was changed");
        var clip = tr.clips[m.i];
        var before = _nimbusGapsRead(clip);
        if (String(clip.name) !== String(m.name) || !_nimbusGapsClose(before.s, m.s, tol) || !_nimbusGapsClose(before.e, m.e, tol)) {
            return _err("The timeline changed since it was read (" + m.name + "); nothing was changed");
        }
        work.push({ clip: clip, before: before, move: m });
    }

    // 2. apply
    var applied = 0;
    var failure = "";
    for (n = 0; n < work.length; n++) {
        var w = work[n];
        var dur = w.before.e - w.before.s;
        try {
            _nimbusGapsWrite(w.clip, w.move.ns, w.move.ns + dur);
            applied = n + 1;
        } catch (we) {
            applied = n + 1;     // may be half written: roll it back too
            failure = "Premiere refused to move " + w.move.name + ": " + (we.message || String(we));
            break;
        }
        // 3a. verify this clip right away so a bad write stops the run early
        var after = _nimbusGapsRead(w.clip);
        if (!_nimbusGapsClose(after.s, w.move.ns, tol) || !_nimbusGapsClose(after.e, w.move.ns + dur, tol) ||
            !_nimbusGapsClose(after.i, w.before.i, tol) || !_nimbusGapsClose(after.o, w.before.o, tol) ||
            String(w.clip.name) !== String(w.move.name)) {
            failure = "Premiere did not move " + w.move.name + " to " + w.move.ns + " s (it is at " + after.s + " s)";
            break;
        }
    }

    // roll back everything on failure, newest first
    if (failure) {
        var restored = true;
        for (var r = applied - 1; r >= 0; r--) {
            try {
                _nimbusGapsWrite(work[r].clip, work[r].before.s, work[r].before.e);
                var back = _nimbusGapsRead(work[r].clip);
                if (!_nimbusGapsClose(back.s, work[r].before.s, tol) || !_nimbusGapsClose(back.e, work[r].before.e, tol)) restored = false;
            } catch (re) { restored = false; }
        }
        return _err(failure + (restored ? "; every clip was put back" : "; WARNING: some clips could not be put back, use undo"));
    }

    // 3b. final read-back of the whole set (a later move can disturb an earlier one)
    var results = [];
    for (n = 0; n < work.length; n++) {
        var fin = _nimbusGapsRead(work[n].clip);
        var good = _nimbusGapsClose(fin.s, work[n].move.ns, tol);
        results.push({ name: work[n].move.name, track: work[n].move.t + ":" + work[n].move.k, start: fin.s, verified: good });
        if (!good) failure = "After the moves, " + work[n].move.name + " is at " + fin.s + " s instead of " + work[n].move.ns + " s";
    }
    if (failure) {
        for (var q = work.length - 1; q >= 0; q--) {
            try { _nimbusGapsWrite(work[q].clip, work[q].before.s, work[q].before.e); } catch (qe) {}
        }
        return _err(failure + "; clips were put back");
    }
    return _ok({ moved: work.length, verified: true, results: results });
}
