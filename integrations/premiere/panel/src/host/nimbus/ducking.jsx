// Nimbus music ducking (editing/ducking.py): volume keyframes on music clips, applied and read back in ONE bridge call.
// ES3 ExtendScript. Loaded after premiere.jsx, so _ok, _err, _secondsToTime, _timeToSeconds, _findVolumeParam exist.
// Python plans every key (time on the timeline + dB relative to the clip's normal level); this file writes and verifies.
// Keyframe times follow the fades skill: "source" = clip in-point + offset (how clip effect keys are stored).
// Volume keyframe handling adapted from hetpatel-11/adobe_premiere_pro_mcp and ayushozha/AdobePremiereProMCP.

function _nimbusDuckSecs(t) {
    try { return _timeToSeconds(t); } catch (e) { return NaN; }
}

function _nimbusDuckTime(sec) {
    try { return _secondsToTime(sec); } catch (e) { return sec; }
}

// Every keyframe of the Volume level as [{t, v, raw}] sorted by time (key time domain, seconds; v = amplitude).
function _nimbusDuckKeys(p) {
    var out = [];
    var ks = null;
    try { ks = p.getKeys(); } catch (e) { ks = null; }
    if (!ks) return out;
    for (var i = 0; i < ks.length; i++) {
        var v = NaN;
        try { v = Number(p.getValueAtKey(ks[i])); } catch (e2) { v = NaN; }
        out.push({ t: _nimbusDuckSecs(ks[i]), v: v, raw: ks[i] });
    }
    out.sort(function (a, b) { return a.t - b.t; });
    return out;
}

function _nimbusDuckDb(amp) {
    if (isNaN(amp) || amp <= 0) return -96;
    return 20 * Math.log(amp) / Math.LN10;
}

function _nimbusDuckAmp(db) {
    return db <= -96 ? 0 : Math.pow(10, db / 20);
}

// The audio clip Python meant: same track, index, name and start/end (so a changed timeline never edits the wrong clip).
function _nimbusDuckClip(seq, it, tol) {
    var t = Number(it.t), c = Number(it.c);
    if (!(t >= 0) || t >= seq.audioTracks.numTracks) return { error: "Audio track A" + (t + 1) + " does not exist" };
    var tr = seq.audioTracks[t];
    if (!(c >= 0) || c >= tr.clips.numItems) return { error: "Clip " + c + " is not on A" + (t + 1) };
    var clip = tr.clips[c];
    var cs = _nimbusDuckSecs(clip.start), ce = _nimbusDuckSecs(clip.end);
    if (it.name !== undefined && it.name !== null && String(clip.name) !== String(it.name)) {
        return { error: "The timeline changed: A" + (t + 1) + " clip " + c + " is now " + clip.name };
    }
    if (isNaN(cs) || isNaN(ce) || Math.abs(cs - Number(it.start)) > tol * 2 || Math.abs(ce - Number(it.end)) > tol * 2) {
        return { error: "The timeline changed: " + clip.name + " moved" };
    }
    return { clip: clip, cs: cs, ce: ce };
}

// The level a clip normally plays at: the highest keyframe when it is already animated (a re-duck starts from there),
// else its flat level. Returns amplitude (1 = 0 dB) or NaN.
function _nimbusDuckBaseAmp(p, keys) {
    var best = NaN, i;
    for (i = 0; i < keys.length; i++) {
        if (!isNaN(keys[i].v) && (isNaN(best) || keys[i].v > best)) best = keys[i].v;
    }
    if (!isNaN(best)) return best;
    try { return Number(p.getValue()); } catch (e) { return NaN; }
}

// Put old keyframes back after a failed rewrite. Best effort; returns true when the count matches again.
function _nimbusDuckRestore(p, old) {
    var i;
    try { if (!p.isTimeVarying()) p.setTimeVarying(true); } catch (e0) {}
    var now = _nimbusDuckKeys(p);
    for (i = now.length - 1; i >= 0; i--) { try { p.removeKey(now[i].raw); } catch (e1) {} }
    for (i = 0; i < old.length; i++) {
        try { p.addKey(old[i].raw); p.setValueAtKey(old[i].raw, old[i].v, true); } catch (e2) {}
    }
    return _nimbusDuckKeys(p).length === old.length;
}

function _nimbusDuckApplyOne(seq, it, spec, tol) {
    var res = { t: it.t, c: it.c, ok: false, changed: false, verified: false, keys: 0 };
    var found = _nimbusDuckClip(seq, it, tol);
    if (found.error) { res.error = found.error; return res; }
    var clip = found.clip;
    res.name = String(clip.name);
    var p = _findVolumeParam(clip);
    if (!p || !p.setValueAtKey || !p.addKey || !p.getKeys) { res.error = "this clip has no keyframeable Volume level"; return res; }
    var old = _nimbusDuckKeys(p);
    res.existing = old.length;
    var baseAmp = _nimbusDuckBaseAmp(p, old);
    if (isNaN(baseAmp) || !(baseAmp > 0)) { res.error = "its level is silent, so there is nothing to duck"; return res; }
    res.baseDb = Math.round(_nimbusDuckDb(baseAmp) * 100) / 100;
    var origin = (spec.timeBase === "timeline") ? found.cs : _nimbusDuckSecs(clip.inPoint);
    if (isNaN(origin)) origin = 0;

    // Wanted keyframes: time in the key domain, amplitude = base level shifted by the planned dB.
    var want = [], i;
    for (i = 0; i < it.keys.length; i++) {
        var amp = baseAmp * _nimbusDuckAmp(Number(it.keys[i].db));
        if (amp > 5.6234) amp = 5.6234;                      // Premiere's Volume level tops out at +15 dB
        want.push({ t: origin + (Number(it.keys[i].t) - found.cs), v: amp });
    }
    // Rewrite: take the old keys out (kept so a failure can put them back), then add ours.
    try {
        for (i = old.length - 1; i >= 0; i--) { p.removeKey(old[i].raw); res.changed = true; }
        var left = _nimbusDuckKeys(p);
        if (left.length > 0) { res.error = "could not clear the old keyframes"; _nimbusDuckRestore(p, old); return res; }
        if (!p.isTimeVarying()) { p.setTimeVarying(true); res.changed = true; }
        for (i = 0; i < want.length; i++) {
            var tm = _nimbusDuckTime(want[i].t);
            p.addKey(tm);
            p.setValueAtKey(tm, want[i].v, true);
            res.changed = true;
        }
    } catch (e) {
        res.error = "keyframe failed: " + (e.message || e);
        res.restored = _nimbusDuckRestore(p, old);
        return res;
    }
    res.keys = want.length;

    // Read back: exactly our keys, at the right times, holding the right values.
    var now = _nimbusDuckKeys(p), missing = 0, k;
    for (i = 0; i < want.length; i++) {
        var hit = false;
        for (k = 0; k < now.length; k++) {
            if (Math.abs(now[k].t - want[i].t) <= tol && Math.abs(now[k].v - want[i].v) <= Math.max(0.002, want[i].v * 0.03)) { hit = true; break; }
        }
        if (!hit) missing++;
    }
    res.ok = true;
    res.found = now.length;
    res.verified = (missing === 0 && now.length === want.length && want.length > 0);
    if (!res.verified) res.error = missing + " of " + want.length + " keyframes did not read back (found " + now.length + ")";
    return res;
}

// specJson = {timeBase: "source"|"timeline", tol, replace: "refuse"|"replace", items: [{t, c, name, start, end, keys: [{t, db}]}]}
// t = timeline seconds, db = dB relative to the clip's normal level (0 = normal, -12 = ducked).
// With replace "refuse", nothing is changed when a clip already has volume keyframes: {needsReplace: [...]} comes back.
function nimbusDuckingApply(specJson) {
    try {
        var spec = JSON.parse(String(specJson || "{}"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var items = spec.items || [];
        var tol = Number(spec.tol) > 0 ? Number(spec.tol) : 0.02;
        var i;
        if (spec.replace !== "replace") {
            var animated = [];
            for (i = 0; i < items.length; i++) {
                var f = _nimbusDuckClip(seq, items[i], tol);
                if (f.error) continue;
                var p0 = _findVolumeParam(f.clip);
                var n0 = p0 ? _nimbusDuckKeys(p0).length : 0;
                if (n0 > 0) animated.push({ t: items[i].t, c: items[i].c, name: String(f.clip.name), keys: n0 });
            }
            if (animated.length > 0) return _ok({ needsReplace: animated, results: [], done: 0, total: items.length, verified: false });
        }
        var results = [], good = 0, all = true;
        for (i = 0; i < items.length; i++) {
            var r;
            try { r = _nimbusDuckApplyOne(seq, items[i], spec, tol); }
            catch (e) { r = { t: items[i].t, c: items[i].c, ok: false, changed: true, verified: false, error: e.message || String(e) }; }
            if (r.ok) good++;
            if (!r.verified) all = false;
            results.push(r);
        }
        return _ok({ results: results, done: good, total: items.length, verified: all });
    } catch (e2) { return _err("nimbusDuckingApply failed: " + (e2.message || e2)); }
}

// Remove the keyframes from music clips and put the flat level back at the clip's normal (highest key) level.
// specJson = {tol, items: [{t, c, name, start, end}]}
function nimbusDuckingClear(specJson) {
    try {
        var spec = JSON.parse(String(specJson || "{}"));
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var items = spec.items || [];
        var tol = Number(spec.tol) > 0 ? Number(spec.tol) : 0.02;
        var results = [], all = true;
        for (var i = 0; i < items.length; i++) {
            var res = { t: items[i].t, c: items[i].c, ok: false, changed: false, verified: false, removed: 0 };
            try {
                var f = _nimbusDuckClip(seq, items[i], tol);
                if (f.error) { res.error = f.error; results.push(res); all = false; continue; }
                res.name = String(f.clip.name);
                var p = _findVolumeParam(f.clip);
                if (!p || !p.getKeys) { res.error = "this clip has no Volume level"; results.push(res); all = false; continue; }
                var old = _nimbusDuckKeys(p);
                if (old.length === 0) { res.ok = true; res.verified = true; res.skipped = "no keyframes"; results.push(res); continue; }
                var baseAmp = _nimbusDuckBaseAmp(p, old), j;
                for (j = old.length - 1; j >= 0; j--) { p.removeKey(old[j].raw); res.removed++; res.changed = true; }
                try { p.setTimeVarying(false); } catch (e1) {}
                try { p.setValue(baseAmp, true); } catch (e2) {}
                var left = _nimbusDuckKeys(p), level = NaN;
                try { level = Number(p.getValue()); } catch (e3) { level = NaN; }
                res.ok = true;
                res.levelDb = Math.round(_nimbusDuckDb(level) * 100) / 100;
                res.verified = (left.length === 0 && Math.abs(level - baseAmp) <= Math.max(0.002, baseAmp * 0.03));
                if (!res.verified) { res.error = left.length > 0 ? left.length + " keyframes are still there" : "the level did not read back"; all = false; }
            } catch (e) { res.error = e.message || String(e); res.changed = true; all = false; }
            results.push(res);
        }
        return _ok({ results: results, total: items.length, verified: all });
    } catch (e4) { return _err("nimbusDuckingClear failed: " + (e4.message || e4)); }
}
