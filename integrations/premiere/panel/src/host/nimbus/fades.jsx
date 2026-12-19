// Nimbus fades: opacity / volume keyframe fades and edge or cut transitions, each in ONE bridge call.
// ES3 ExtendScript (no let/const/arrows). Loaded after premiere.jsx, so _ok, _err, _secondsToTime, _timeToSeconds and
// the QE transition helpers (_qeTransitionDurationSpec, _captureTransitionState, _verifiedTransitionData) exist.
// Python (editing/fades.py) plans every keyframe; this file only applies, reads back and reports.
// Ideas adapted from hetpatel-11/adobe_premiere_pro_mcp (keyframe fades) and ayushozha/AdobePremiereProMCP (QE transitions).

// ---- small helpers -------------------------------------------------------------------------------------------

function _nimbusFadesSecs(t) {
    try { return _timeToSeconds(t); } catch (e) { return NaN; }
}

function _nimbusFadesTime(sec) {
    try { return _secondsToTime(sec); } catch (e) { return sec; }
}

function _nimbusFadesClip(seq, kind, ti, ci) {
    var tracks = (kind === "audio") ? seq.audioTracks : seq.videoTracks;
    if (!tracks || ti < 0 || ti >= tracks.numTracks) return null;
    var tr = tracks[ti];
    if (!tr || !tr.clips || ci < 0 || ci >= tr.clips.numItems) return null;
    return tr.clips[ci];
}

// The parameter a fade animates: Opacity for video, Volume > Level for audio.
function _nimbusFadesParam(clip, kind) {
    var comps = null;
    try { comps = clip.components; } catch (e) { return null; }
    if (!comps) return null;
    var n = 0;
    try { n = comps.numItems; } catch (e2) { n = 0; }
    var compName = (kind === "audio") ? "Volume" : "Opacity";
    var compMatch = (kind === "audio") ? "audioGain" : "AE.ADBE Opacity";
    var paramName = (kind === "audio") ? "Level" : "Opacity";
    for (var i = 0; i < n; i++) {
        var c = comps[i];
        var dn = "", mn = "";
        try { dn = String(c.displayName); } catch (e3) {}
        try { mn = String(c.matchName); } catch (e4) {}
        if (dn === compName || mn === compMatch) {
            var p = null;
            try { p = c.properties.getParamForDisplayName(paramName); } catch (e5) { p = null; }
            if (!p) { try { if (c.properties.numItems > 0) p = c.properties[0]; } catch (e6) { p = null; } }
            if (p) return p;
        }
    }
    // Older builds: Opacity is the second intrinsic component of a video clip.
    if (kind !== "audio" && n > 1) {
        try { return comps[1].properties.getParamForDisplayName("Opacity"); } catch (e7) { return null; }
    }
    return null;
}

// Every keyframe of a parameter as [{t, v, raw}] sorted by time (t in the parameter's own time domain, seconds).
function _nimbusFadesKeys(p) {
    var out = [];
    var ks = null;
    try { ks = p.getKeys(); } catch (e) { ks = null; }
    if (!ks) return out;
    for (var i = 0; i < ks.length; i++) {
        var v = NaN;
        try { v = Number(p.getValueAtKey(ks[i])); } catch (e2) { v = NaN; }
        out.push({ t: _nimbusFadesSecs(ks[i]), v: v, raw: ks[i] });
    }
    out.sort(function (a, b) { return a.t - b.t; });
    return out;
}

// The value at a time: the static value when there are no keyframes, else the animated one.
function _nimbusFadesValueAt(p, domainT) {
    var v = null;
    try { if (p.isTimeVarying()) v = p.getValueAtTime(_nimbusFadesTime(domainT)); } catch (e) { v = null; }
    if (v === null || v === undefined || isNaN(Number(v))) {
        try { v = p.getValue(); } catch (e2) { v = null; }
    }
    return Number(v);
}

function _nimbusFadesRemoveKey(p, key) {
    try { p.removeKey(key.raw); return true; } catch (e) { return false; }
}

// Find an existing fade ramp at one edge of the clip. edge = "in"|"out", edgeT = the clip edge in key time.
// A fade is a run of keyframes that starts (or ends) on the clip edge near zero and climbs to a "full" level.
// Returns {from, to, full} (indexes into keys, inclusive) or null.
function _nimbusFadesDetect(keys, edge, edgeT, tol) {
    var n = keys.length;
    var eps = 1e-9;
    if (n < 2) return null;
    var j;
    if (edge === "out") {
        var last = keys[n - 1];
        if (isNaN(last.v) || Math.abs(last.t - edgeT) > tol) return null;
        j = n - 1;
        while (j > 0 && keys[j - 1].v > keys[j].v * 1.001 + eps) j--;
        if (j === n - 1) return null;
        if (!(last.v <= keys[j].v * 0.02 + eps)) return null;
        return { from: j, to: n - 1, full: keys[j].v };
    }
    var first = keys[0];
    if (isNaN(first.v) || Math.abs(first.t - edgeT) > tol) return null;
    j = 0;
    while (j < n - 1 && keys[j + 1].v > keys[j].v * 1.001 + eps) j++;
    if (j === 0) return null;
    if (!(first.v <= keys[j].v * 0.02 + eps)) return null;
    return { from: 0, to: j, full: keys[j].v };
}

// Remove the fade ramp at one edge. Returns {found, removed, full}. When no keyframes are left the parameter goes
// back to a plain static value so the clip is not left "animated" with nothing in it.
function _nimbusFadesStrip(p, edge, edgeT, tol) {
    var keys = _nimbusFadesKeys(p);
    var d = _nimbusFadesDetect(keys, edge, edgeT, tol);
    if (!d) return { found: false, removed: 0, full: null };
    var removed = 0;
    for (var i = d.to; i >= d.from; i--) {
        if (_nimbusFadesRemoveKey(p, keys[i])) removed++;
    }
    var left = _nimbusFadesKeys(p);
    if (left.length === 0) {
        try { p.setTimeVarying(false); } catch (e) {}
        try { p.setValue(d.full, true); } catch (e2) {}
    }
    return { found: true, removed: removed, full: d.full };
}

// Delete any keyframes inside [a, b] (key time domain), with a tolerance.
function _nimbusFadesClearWindow(p, a, b, tol) {
    var keys = _nimbusFadesKeys(p);
    var n = 0;
    for (var i = keys.length - 1; i >= 0; i--) {
        if (keys[i].t >= a - tol && keys[i].t <= b + tol) { if (_nimbusFadesRemoveKey(p, keys[i])) n++; }
    }
    return n;
}

// ---- keyframe fades ------------------------------------------------------------------------------------------
// specJson = {timeBase: "source"|"timeline", tol: seconds, items: [{kind, track, clip, start, end, groups: [
//   {edge, fullAt, window: [t0, t1], keys: [{t, f}]}]}]}
// t values are timeline seconds; f is a 0..1 factor of the clip's normal level (opacity 100 / the clip's own volume).
// Keyframe times: by default in "source" time (clip in-point + offset), the way clip effect keyframes are stored.

function _nimbusFadesApplyOne(seq, it, timeBase, tol) {
    var res = { kind: it.kind, track: it.track, clip: it.clip, ok: false, changed: false, verified: false, keys: 0 };
    var clip = _nimbusFadesClip(seq, it.kind, it.track, it.clip);
    if (!clip) { res.error = "clip not found (the timeline changed)"; return res; }
    try { res.name = String(clip.name); } catch (e0) { res.name = ""; }
    var cs = _nimbusFadesSecs(clip.start), ce = _nimbusFadesSecs(clip.end);
    if (isNaN(cs) || isNaN(ce) || Math.abs(cs - it.start) > tol * 2 || Math.abs(ce - it.end) > tol * 2) {
        res.error = "clip moved since it was read"; return res;
    }
    var p = _nimbusFadesParam(clip, it.kind);
    if (!p) { res.error = (it.kind === "audio" ? "no Volume level on this clip" : "no Opacity on this clip"); return res; }
    var base = (timeBase === "timeline") ? cs : _nimbusFadesSecs(clip.inPoint);
    if (isNaN(base)) base = 0;
    var dflt = (it.kind === "audio") ? 0.17783 : 100;       // 0 dB / 100 %: only used if the level cannot be read
    var groups = it.groups, g, i, k;
    var fulls = [];

    // Phase 1: take out an old fade at the edge we are redoing, read the normal level, clear the window.
    for (i = 0; i < groups.length; i++) {
        g = groups[i];
        var edgeT = (g.edge === "in") ? base : base + (ce - cs);
        var full = null;
        var st = _nimbusFadesStrip(p, g.edge, edgeT, tol);
        if (st.found) full = st.full;
        if (full === null || isNaN(full) || !(full > 0)) full = _nimbusFadesValueAt(p, base + (g.fullAt - cs));
        if (isNaN(full) || !(full > 0)) full = dflt;
        fulls.push(full);
        _nimbusFadesClearWindow(p, base + (g.window[0] - cs), base + (g.window[1] - cs), tol / 2);
        if (st.found && st.removed > 0) res.changed = true;
    }

    // Phase 2: write the new keyframes.
    try { if (!p.isTimeVarying()) p.setTimeVarying(true); } catch (e1) { res.error = "could not animate the level: " + e1.message; return res; }
    var expected = [];
    try {
        for (i = 0; i < groups.length; i++) {
            g = groups[i];
            for (k = 0; k < g.keys.length; k++) {
                var kt = base + (g.keys[k].t - cs);
                var kv = fulls[i] * g.keys[k].f;
                var tm = _nimbusFadesTime(kt);
                p.addKey(tm);
                p.setValueAtKey(tm, kv, true);
                res.changed = true;
                expected.push({ t: kt, v: kv });
            }
        }
    } catch (e2) { res.error = "keyframe failed: " + e2.message; return res; }
    res.keys = expected.length;

    // Phase 3: read everything back.
    var now = _nimbusFadesKeys(p), missing = 0;
    for (i = 0; i < expected.length; i++) {
        var hit = false;
        for (k = 0; k < now.length; k++) {
            if (Math.abs(now[k].t - expected[i].t) <= tol &&
                Math.abs(now[k].v - expected[i].v) <= Math.max(0.001, Math.abs(expected[i].v) * 0.03)) { hit = true; break; }
        }
        if (!hit) missing++;
    }
    res.ok = true;
    res.verified = (missing === 0 && expected.length > 0);
    if (!res.verified) res.error = missing + " of " + expected.length + " keyframes did not read back";
    res.full = fulls;
    return res;
}

function nimbusFadesApply(specJson) {
    try {
        var spec = JSON.parse(String(specJson || "{}"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var items = spec.items || [];
        var tol = Number(spec.tol) > 0 ? Number(spec.tol) : 0.02;
        var results = [], good = 0, allVerified = true;
        for (var i = 0; i < items.length; i++) {
            var r;
            try { r = _nimbusFadesApplyOne(seq, items[i], spec.timeBase, tol); }
            catch (e) { r = { kind: items[i].kind, track: items[i].track, clip: items[i].clip, ok: false, changed: true, verified: false, error: e.message || String(e) }; }
            if (r.ok) good++;
            if (!r.verified) allVerified = false;
            results.push(r);
        }
        return _ok({ results: results, done: good, total: items.length, verified: allVerified });
    } catch (e2) { return _err("nimbusFadesApply failed: " + (e2.message || e2)); }
}

// ---- remove fades --------------------------------------------------------------------------------------------
// specJson = {timeBase, tol, items: [{kind, track, clip, start, end, edges: ["in","out"]}]}

function nimbusFadesRemove(specJson) {
    try {
        var spec = JSON.parse(String(specJson || "{}"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var items = spec.items || [];
        var tol = Number(spec.tol) > 0 ? Number(spec.tol) : 0.02;
        var results = [];
        for (var i = 0; i < items.length; i++) {
            var it = items[i];
            var res = { kind: it.kind, track: it.track, clip: it.clip, ok: false, changed: false, verified: false, found: 0, removed: 0 };
            try {
                var clip = _nimbusFadesClip(seq, it.kind, it.track, it.clip);
                if (!clip) { res.error = "clip not found (the timeline changed)"; results.push(res); continue; }
                res.name = String(clip.name);
                var cs = _nimbusFadesSecs(clip.start), ce = _nimbusFadesSecs(clip.end);
                var p = _nimbusFadesParam(clip, it.kind);
                if (!p) { res.error = "no animatable level on this clip"; results.push(res); continue; }
                var base = (spec.timeBase === "timeline") ? cs : _nimbusFadesSecs(clip.inPoint);
                if (isNaN(base)) base = 0;
                var edges = it.edges || ["in", "out"];
                for (var e = 0; e < edges.length; e++) {
                    var edgeT = (edges[e] === "in") ? base : base + (ce - cs);
                    var st = _nimbusFadesStrip(p, edges[e], edgeT, tol);
                    if (st.found) { res.found++; res.removed += st.removed; res.changed = true; }
                }
                // Read back: no ramp may remain at the edges we cleaned.
                var left = _nimbusFadesKeys(p), still = 0;
                for (var e2 = 0; e2 < edges.length; e2++) {
                    var et = (edges[e2] === "in") ? base : base + (ce - cs);
                    if (_nimbusFadesDetect(left, edges[e2], et, tol)) still++;
                }
                res.ok = true;
                res.verified = (still === 0);
                if (still) res.error = "a fade is still present";
            } catch (e3) { res.error = e3.message || String(e3); res.changed = true; }
            results.push(res);
        }
        return _ok({ results: results, total: items.length });
    } catch (e4) { return _err("nimbusFadesRemove failed: " + (e4.message || e4)); }
}

// ---- transition fades (Dip to Black, Cross Dissolve, Constant Power, ...) ------------------------------------
// specJson = {items: [{kind, track, clip, atEnd, name, seconds}]}  atEnd=true puts it on the clip's out edge (the
// cut after it), false on its in edge. Existing transitions on that edge are left alone and reported as skipped.

function _nimbusFadesExisting(domTrack, edgeT, tol) {
    try {
        var n = domTrack.transitions.numItems;
        for (var i = 0; i < n; i++) {
            var t = domTrack.transitions[i];
            var a = _nimbusFadesSecs(t.start), b = _nimbusFadesSecs(t.end);
            if (a <= edgeT + tol && b >= edgeT - tol) return String(t.name || t.displayName || "a transition");
        }
    } catch (e) {}
    return "";
}

// The QE clip that starts where the DOM clip does. QE lists transitions and gaps as items too, so DOM indexes do not match.
function _nimbusFadesQeClip(qeTrack, start, name) {
    var found = null, n = 0;
    try { n = qeTrack.numItems; } catch (e) { n = 0; }
    for (var i = 0; i < n; i++) {
        var q = null;
        try { q = qeTrack.getItemAt(i); } catch (e1) { q = null; }
        if (!q) continue;
        var type = "";
        try { type = String(q.type || "").toLowerCase(); } catch (e2) {}
        if (type && type !== "clip") continue;
        var s = NaN;
        try { s = (q.start && q.start.secs !== undefined) ? Number(q.start.secs) : _nimbusFadesSecs(q.start); } catch (e3) { s = NaN; }
        if (!isNaN(s) && Math.abs(s - start) <= 0.05) {
            if (!found) found = q;
            var qn = "";
            try { qn = String(q.name); } catch (e4) {}
            if (name && qn === String(name)) return q;
        }
    }
    return found;
}

function _nimbusFadesTransitionOne(seq, it) {
    var res = { kind: it.kind, track: it.track, clip: it.clip, atEnd: !!it.atEnd, ok: false, changed: false, verified: false };
    var clip = _nimbusFadesClip(seq, it.kind, it.track, it.clip);
    if (!clip) { res.error = "clip not found (the timeline changed)"; return res; }
    try { res.name = String(clip.name); } catch (e0) { res.name = ""; }
    var tracks = (it.kind === "audio") ? seq.audioTracks : seq.videoTracks;
    var domTrack = tracks[it.track];
    var edgeT = _nimbusFadesSecs(it.atEnd ? clip.end : clip.start);
    var have = _nimbusFadesExisting(domTrack, edgeT, 0.02);
    if (have) { res.ok = true; res.skipped = "already has " + have; return res; }
    var timing = _qeTransitionDurationSpec(seq, it.seconds);
    if (timing.error) { res.error = timing.error; return res; }
    var before = _captureTransitionState(domTrack);
    if (!before) { res.error = "Premiere does not expose transitions for readback"; return res; }
    app.enableQE();
    var qeSeq = qe.project.getActiveSequence();
    if (!qeSeq) { res.error = "QE: no active sequence"; return res; }
    var qeTrack = (it.kind === "audio") ? qeSeq.getAudioTrackAt(it.track) : qeSeq.getVideoTrackAt(it.track);
    if (!qeTrack) { res.error = "QE: track not found"; return res; }
    var qeClip = _nimbusFadesQeClip(qeTrack, _nimbusFadesSecs(clip.start), res.name);
    if (!qeClip) { res.error = "QE: clip not found"; return res; }
    var tr = (it.kind === "audio") ? qe.project.getAudioTransitionByName(it.transition) : qe.project.getVideoTransitionByName(it.transition);
    if (!tr) { res.error = "transition '" + it.transition + "' is not installed"; return res; }
    // QE's boolean is "add to the start of this clip".
    qeClip.addTransition(tr, !it.atEnd, timing.qeDuration);
    res.changed = true;
    var v = _verifiedTransitionData(domTrack, before, it.transition, timing.requestedDuration);
    if (v.error) { res.error = v.error; return res; }
    res.ok = true;
    res.verified = true;
    res.transitionName = v.data.transitionName;
    res.duration = v.data.duration;
    res.durationAdjusted = v.data.durationAdjusted;
    return res;
}

function nimbusFadesTransitions(specJson) {
    try {
        var spec = JSON.parse(String(specJson || "{}"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var items = spec.items || [];
        var results = [], good = 0;
        for (var i = 0; i < items.length; i++) {
            var r;
            try { r = _nimbusFadesTransitionOne(seq, items[i]); }
            catch (e) { r = { kind: items[i].kind, track: items[i].track, clip: items[i].clip, ok: false, changed: true, verified: false, error: e.message || String(e) }; }
            if (r.ok) good++;
            results.push(r);
        }
        return _ok({ results: results, done: good, total: items.length });
    } catch (e2) { return _err("nimbusFadesTransitions failed: " + (e2.message || e2)); }
}
