// Nimbus gain skill (editing/gain.py): audio level, clip/track mute, solo, one-sided audio fix. ES3 ExtendScript.
// Every function does a whole operation in one bridge call and reads values back, so Python can say
// "verified" only when Premiere really holds the new value. Level maths reuses premiere.jsx helpers
// (_findVolumeParam, _dbToAmplitude, _amplitudeToDb, _mcpSetAudioAmplitudeAndVerify).

function _nimbusGainParse(json) {
    try { var v = JSON.parse(String(json || "[]")); return v; } catch (e) { return null; }
}

// Find an audio clip by track and clip index and make sure it is still the clip Python meant
// (name and start time), so a changed timeline never edits the wrong clip.
function _nimbusGainClip(op) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return { error: "No active sequence" };
    var t = Number(op.t), c = Number(op.c);
    if (!(t >= 0) || t >= seq.audioTracks.numTracks) return { error: "Audio track A" + (t + 1) + " does not exist" };
    var tr = seq.audioTracks[t];
    if (!(c >= 0) || c >= tr.clips.numItems) return { error: "Clip " + c + " is not on A" + (t + 1) };
    var clip = tr.clips[c];
    if (op.name !== undefined && op.name !== null && String(clip.name) !== String(op.name)) {
        return { error: "The timeline changed: A" + (t + 1) + " clip " + c + " is now " + clip.name };
    }
    if (op.start !== undefined && op.start !== null && Math.abs(_nimbusSecs(clip.start) - Number(op.start)) > 0.05) {
        return { error: "The timeline changed: " + clip.name + " moved" };
    }
    return { seq: seq, track: tr, clip: clip };
}

function _nimbusGainKeyCount(p) {
    var n = 0;
    try { var ks = p.getKeys(); n = ks ? ks.length : 0; } catch (e1) { n = 0; }
    if (n === 0) { try { if (p.isTimeVarying && p.isTimeVarying()) n = 1; } catch (e2) { n = 0; } }
    return n;
}

// Current volume level (dB) and keyframe count for each {t, c, name, start}.
function nimbusGainRead(clipsJson) {
    var ops = _nimbusGainParse(clipsJson);
    if (!ops) return _err("Invalid clip list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var r = _nimbusGainClip(ops[i]);
        if (r.error) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: r.error }); continue; }
        var p = _findVolumeParam(r.clip);
        if (!p || !p.getValue) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: "This clip has no Volume level control" }); continue; }
        var amp = Number(p.getValue());
        rows.push({
            t: ops[i].t, c: ops[i].c, ok: true, name: String(r.clip.name),
            levelDb: Math.round(_amplitudeToDb(amp) * 100) / 100,
            keyframes: _nimbusGainKeyCount(p),
            disabled: !!_nimbusTry(function () { return r.clip.disabled; }, false)
        });
    }
    return _ok({ results: rows });
}

// Set the flat volume level of several clips: ops = [{t, c, name, start, levelDb}]. Reads each value back.
function nimbusGainSet(opsJson) {
    var ops = _nimbusGainParse(opsJson);
    if (!ops) return _err("Invalid level list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var r = _nimbusGainClip(op);
        if (r.error) { rows.push({ t: op.t, c: op.c, ok: false, error: r.error }); continue; }
        var p = _findVolumeParam(r.clip);
        if (!p || !p.setValue || !p.getValue) { rows.push({ t: op.t, c: op.c, ok: false, error: "Volume level is not writable" }); continue; }
        if (_nimbusGainKeyCount(p) > 0) { rows.push({ t: op.t, c: op.c, ok: false, error: "Volume has keyframes" }); continue; }
        var want = Number(op.levelDb);
        if (isNaN(want) || want < -96 || want > 15) { rows.push({ t: op.t, c: op.c, ok: false, error: "Level " + op.levelDb + " dB is outside -96 to +15" }); continue; }
        var w = _mcpSetAudioAmplitudeAndVerify(p, _dbToAmplitude(want));
        if (w.error) { rows.push({ t: op.t, c: op.c, ok: false, error: String(w.error) }); continue; }
        var actual = _amplitudeToDb(w.value);
        rows.push({ t: op.t, c: op.c, ok: true, name: String(r.clip.name), levelDb: Math.round(actual * 100) / 100,
                    verified: Math.abs(actual - want) < 0.1 });
    }
    return _ok({ results: rows });
}

// Enable or disable (mute) audio clips: ops = [{t, c, name, start, enabled}]. A disabled clip makes no sound.
function nimbusGainClipEnabled(opsJson) {
    var ops = _nimbusGainParse(opsJson);
    if (!ops) return _err("Invalid clip list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var r = _nimbusGainClip(op);
        if (r.error) { rows.push({ t: op.t, c: op.c, ok: false, error: r.error }); continue; }
        var want = !!op.enabled;
        try { r.clip.disabled = !want; } catch (e) { rows.push({ t: op.t, c: op.c, ok: false, error: "Could not change the clip: " + e.message }); continue; }
        var now = !r.clip.disabled;
        rows.push({ t: op.t, c: op.c, ok: true, name: String(r.clip.name), enabled: now, verified: now === want });
    }
    return _ok({ results: rows });
}

// Mute or unmute whole audio tracks. tracksJson = [zero-based indexes].
function nimbusGainTrackMute(tracksJson, muted) {
    var list = _nimbusGainParse(tracksJson);
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    if (!list) return _err("Invalid track list");
    var want = (muted === true || muted === "true" || muted === 1 || muted === "1");
    var rows = [];
    for (var i = 0; i < list.length; i++) {
        var idx = Number(list[i]);
        if (!(idx >= 0) || idx >= seq.audioTracks.numTracks) { rows.push({ index: idx, ok: false, error: "Audio track A" + (idx + 1) + " does not exist" }); continue; }
        var tr = seq.audioTracks[idx];
        try { tr.setMute(want ? 1 : 0); } catch (e) { rows.push({ index: idx, ok: false, error: "Could not mute: " + e.message }); continue; }
        var now = !!_nimbusTry(function () { return tr.isMuted(); }, want);
        rows.push({ index: idx, ok: true, muted: now, verified: now === want });
    }
    return _ok({ results: rows });
}

// Solo or unsolo audio tracks through the QE DOM. ops = [{index, solo}]. Reports whether Premiere can read the state back.
function nimbusGainSolo(opsJson) {
    var ops = _nimbusGainParse(opsJson);
    if (!ops) return _err("Invalid track list");
    try { app.enableQE(); } catch (e0) { return _err("The QE DOM is unavailable, so Premiere cannot solo tracks from here"); }
    if (typeof qe === "undefined" || !qe.project) return _err("The QE DOM is unavailable, so Premiere cannot solo tracks from here");
    var qs = qe.project.getActiveSequence();
    if (!qs) return _err("No active sequence");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var qt = _nimbusTry(function () { return qs.getAudioTrackAt(Number(ops[i].index)); }, null);
        if (!qt || typeof qt.setSolo !== "function") { rows.push({ index: ops[i].index, ok: false, error: "Solo is not available on A" + (Number(ops[i].index) + 1) }); continue; }
        var want = !!ops[i].solo;
        try { qt.setSolo(want); } catch (e) { rows.push({ index: ops[i].index, ok: false, error: "Could not solo: " + e.message }); continue; }
        var readable = (typeof qt.isSolo === "function");
        var actual = readable ? !!qt.isSolo() : null;
        rows.push({ index: ops[i].index, ok: true, solo: actual, readable: readable, verified: readable && actual === want });
    }
    return _ok({ results: rows });
}

// Put a Fill Left with Right / Fill Right with Left effect on one audio clip (QE DOM) and confirm it is there.
function nimbusGainFixMono(t, c, name, start, effectName) {
    var r = _nimbusGainClip({ t: t, c: c, name: name, start: start });
    if (r.error) return _err(r.error);
    var clip = r.clip;
    if (!clip.components) return _err("Premiere does not expose audio effects on this clip");
    var i;
    for (i = 0; i < clip.components.numItems; i++) {
        var have = clip.components[i];
        if (String(have.displayName) === String(effectName)) return _ok({ already: true, effect: String(effectName), verified: true });
    }
    var before = clip.components.numItems;
    try { app.enableQE(); } catch (e0) { return _err("The QE DOM is unavailable, so the effect cannot be added"); }
    if (typeof qe === "undefined" || !qe.project) return _err("The QE DOM is unavailable, so the effect cannot be added");
    var qs = qe.project.getActiveSequence();
    var qt = qs ? qs.getAudioTrackAt(Number(t)) : null;
    if (!qt) return _err("QE: audio track A" + (Number(t) + 1) + " not found");
    // QE item numbering can differ from the DOM (gaps), so match by start time and fall back to the index.
    var qc = null;
    var st = _nimbusSecs(clip.start);
    for (i = 0; i < qt.numItems; i++) {
        var it = qt.getItemAt(i);
        if (!it) continue;
        var ty = String(_nimbusTry(function () { return it.type; }, "")).toLowerCase();
        if (ty && ty !== "clip") continue;
        var s2 = _nimbusTry(function () { return it.start.secs; }, -1);
        if (Math.abs(s2 - st) < 0.05) { qc = it; break; }
    }
    if (!qc && qt.numItems === r.track.clips.numItems) qc = qt.getItemAt(Number(c));
    if (!qc) return _err("QE: could not find the clip on A" + (Number(t) + 1));
    var ef = qe.project.getAudioEffectByName(String(effectName));
    if (!ef) return _err("Audio effect not found: " + effectName);
    qc.addAudioEffect(ef);
    var after = clip.components.numItems;
    var found = false;
    for (i = 0; i < after; i++) { if (String(clip.components[i].displayName) === String(effectName)) found = true; }
    if (after <= before || !found) return _err("Premiere did not attach " + effectName);
    return _ok({ already: false, effect: String(effectName), verified: true });
}
