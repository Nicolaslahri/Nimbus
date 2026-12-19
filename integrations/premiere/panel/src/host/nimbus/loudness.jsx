// Nimbus loudness skill (editing/loudness.py): read and set clip volume levels, add clipping markers. ES3 ExtendScript.
// One bridge call does a whole operation and reads values back, so Python only says "verified" when Premiere holds it.
// Level maths reuses premiere.jsx helpers (_findVolumeParam, _dbToAmplitude, _amplitudeToDb, _mcpSetAudioAmplitudeAndVerify).

function _nimbusLoudnessParse(json) {
    try { return JSON.parse(String(json || "[]")); } catch (e) { return null; }
}

// Find an audio clip by track/clip index and check it is still the clip Python meant (name and start time),
// so a timeline that changed meanwhile never gets the wrong clip edited.
function _nimbusLoudnessClip(op) {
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

function _nimbusLoudnessKeys(p) {
    var n = 0;
    try { var ks = p.getKeys(); n = ks ? ks.length : 0; } catch (e1) { n = 0; }
    if (n === 0) { try { if (p.isTimeVarying && p.isTimeVarying()) n = 1; } catch (e2) { n = 0; } }
    return n;
}

// Current flat volume level (dB) and keyframe count of each {t, c, name, start}.
function nimbusLoudnessRead(clipsJson) {
    var ops = _nimbusLoudnessParse(clipsJson);
    if (!ops) return _err("Invalid clip list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var r = _nimbusLoudnessClip(ops[i]);
        if (r.error) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: r.error }); continue; }
        var p = _findVolumeParam(r.clip);
        if (!p || !p.getValue) { rows.push({ t: ops[i].t, c: ops[i].c, ok: false, error: "This clip has no Volume level control" }); continue; }
        rows.push({
            t: ops[i].t, c: ops[i].c, ok: true, name: String(r.clip.name),
            levelDb: Math.round(_amplitudeToDb(Number(p.getValue())) * 100) / 100,
            keyframes: _nimbusLoudnessKeys(p)
        });
    }
    return _ok({ results: rows });
}

// Set the flat volume level of several clips: ops = [{t, c, name, start, levelDb}]. Reads each value back.
function nimbusLoudnessSet(opsJson) {
    var ops = _nimbusLoudnessParse(opsJson);
    if (!ops) return _err("Invalid level list");
    var rows = [];
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var r = _nimbusLoudnessClip(op);
        if (r.error) { rows.push({ t: op.t, c: op.c, ok: false, error: r.error }); continue; }
        var p = _findVolumeParam(r.clip);
        if (!p || !p.setValue || !p.getValue) { rows.push({ t: op.t, c: op.c, ok: false, error: "Volume level is not writable" }); continue; }
        if (_nimbusLoudnessKeys(p) > 0) { rows.push({ t: op.t, c: op.c, ok: false, error: "Volume has keyframes" }); continue; }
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

function _nimbusLoudnessMarkerCount(markers) {
    var n = 0;
    var m = markers.getFirstMarker();
    while (m) { n++; m = markers.getNextMarker(m); }
    return n;
}

// Add sequence markers: marksJson = [{time, name, comment, color}]. Counts the markers before and after.
function nimbusLoudnessMarkers(marksJson) {
    var marks = _nimbusLoudnessParse(marksJson);
    if (!marks) return _err("Invalid marker list");
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq || !seq.markers) return _err("No active sequence with markers");
    var before = _nimbusLoudnessMarkerCount(seq.markers);
    var made = 0, failed = 0, firstError = "";
    for (var i = 0; i < marks.length; i++) {
        try {
            var m = seq.markers.createMarker(Number(marks[i].time));
            if (!m) { failed++; continue; }
            if (marks[i].name) m.name = String(marks[i].name);
            if (marks[i].comment) m.comments = String(marks[i].comment);
            if (marks[i].color !== undefined && marks[i].color !== null) { try { m.colorIndex = Number(marks[i].color); } catch (ce) { /* colour is cosmetic */ } }
            made++;
        } catch (e) { failed++; if (!firstError) firstError = e.message || String(e); }
    }
    var after = _nimbusLoudnessMarkerCount(seq.markers);
    return _ok({ requested: marks.length, made: made, failed: failed, before: before, after: after,
                 verified: (after - before) === made && failed === 0, error: firstError });
}
