// Nimbus cleanup skill (editing/cleanup.py): place cleaned audio files under the originals, revert them, and add
// Premiere's own DeNoise / DeHum / DeEsser. ES3 ExtendScript. Each function does a whole operation per bridge call and
// reads everything back; Python says "done" only for rows with verified:true. The QE call for adding effects follows
// the pattern of applyAudioEffect in premiere.jsx (origin: ayushozha/AdobePremiereProMCP, MIT).

var NIMBUS_CLEANUP_MARK = "nimbus-clean";

function _nimbusCleanupParse(json) {
    try { return JSON.parse(String(json || "[]")); } catch (e) { return null; }
}

function _nimbusCleanupSame(a, b) {
    try { return String((new File(String(a))).fsName).toLowerCase() === String((new File(String(b))).fsName).toLowerCase(); }
    catch (e) { return String(a).toLowerCase() === String(b).toLowerCase(); }
}

// The bin called name at the top of the project; created when missing. null when Premiere refuses.
function _nimbusCleanupBin(name) {
    var root = app.project.rootItem;
    for (var i = 0; i < root.children.numItems; i++) {
        var c = root.children[i];
        if (c && String(c.name) === name && c.type === ProjectItemType.BIN) return c;
    }
    try { return root.createBin(name); } catch (e) { return null; }
}

function _nimbusCleanupFindItem(bin, path) {
    for (var i = 0; i < bin.children.numItems; i++) {
        var c = bin.children[i];
        if (!c || c.type === ProjectItemType.BIN) continue;
        var mp = _nimbusTry(function () { return c.getMediaPath(); }, "");
        if (mp && _nimbusCleanupSame(mp, path)) return c;
    }
    return null;
}

// Import path into the bin unless it is already there. Returns {item, imported} or null.
function _nimbusCleanupImport(bin, path) {
    var f = new File(String(path));
    if (!f.exists) return null;
    var have = _nimbusCleanupFindItem(bin, f.fsName);
    if (have) return { item: have, imported: false };
    try { app.project.importFiles([f.fsName], true, bin, false); } catch (e) { return null; }
    var now = _nimbusCleanupFindItem(bin, f.fsName);
    return now ? { item: now, imported: true } : null;
}

// The clip on an audio track with this name that starts at `start` (within 0.05 s). Found by search, not by index,
// so earlier removals on the same track never shift it.
function _nimbusCleanupFind(tr, name, start) {
    for (var i = 0; i < tr.clips.numItems; i++) {
        var c = tr.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - Number(start)) > 0.05) continue;
        if (name !== null && name !== undefined && String(c.name) !== String(name)) continue;
        return c;
    }
    return null;
}

function _nimbusCleanupAudioTrack(seq, t) {
    var n = Number(t);
    if (!(n >= 0) || n >= seq.audioTracks.numTracks) return null;
    return seq.audioTracks[n];
}

function _nimbusCleanupFree(tr, a, b) {
    for (var i = 0; i < tr.clips.numItems; i++) {
        var s = _nimbusSecs(tr.clips[i].start), e = _nimbusSecs(tr.clips[i].end);
        if (s < b - 0.001 && e > a + 0.001) return false;
    }
    return true;
}

// A track called label that is unlocked and empty across [a, b): reuse it, else add a stereo audio track and name it.
function _nimbusCleanupDestTrack(seq, label, a, b) {
    var i;
    for (i = 0; i < seq.audioTracks.numTracks; i++) {
        var tr = seq.audioTracks[i];
        if (String(_nimbusTry(function () { return tr.name; }, "")) !== label) continue;
        if (_nimbusTry(function () { return tr.isLocked(); }, false)) continue;
        if (_nimbusCleanupFree(tr, a, b)) return { index: i, added: false };
    }
    var before = seq.audioTracks.numTracks;
    var raw;
    try { raw = JSON.parse(addAudioTrack(label, "stereo")); } catch (e) { return null; }
    if (!raw || !raw.success || seq.audioTracks.numTracks <= before) return null;
    var ni = seq.audioTracks.numTracks - 1;
    var named = String(_nimbusTry(function () { return seq.audioTracks[ni].name; }, "")) === label;
    if (!named) { try { seq.audioTracks[ni].name = label; } catch (e2) { } named = String(_nimbusTry(function () { return seq.audioTracks[ni].name; }, "")) === label; }
    return { index: ni, added: true, named: named };
}

// Flat volume level of a clip in dB and whether it has keyframes (so we can copy the level, and warn about fades).
function _nimbusCleanupVolume(clip) {
    var p = _findVolumeParam(clip);
    if (!p || !p.getValue) return null;
    var keys = 0;
    try { var ks = p.getKeys(); keys = ks ? ks.length : 0; } catch (e) { keys = 0; }
    if (keys === 0) { try { if (p.isTimeVarying && p.isTimeVarying()) keys = 1; } catch (e2) { keys = 0; } }
    return { db: _amplitudeToDb(Number(p.getValue())), keys: keys, param: p };
}

// ops = [{t, c, name, start, end, path}]: import each cleaned file, lay it on its "Clean A<n>" track at the original's
// start, check it landed with the right length, copy the original's flat volume, then mute (disable) the original.
// Returns one row per op plus undoSteps (our best count of Premiere undo entries made).
function nimbusCleanupPlace(opsJson, binName) {
    var ops = _nimbusCleanupParse(opsJson);
    if (!ops || !ops.length) return _err("No cleaned clips to place");
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var bin = _nimbusCleanupBin(String(binName || "Nimbus Cleanup"));
    if (!bin) return _err("Could not create the Nimbus Cleanup bin");
    var undo = 0, i, k;

    // one destination track per source track, big enough for all its clips
    var spans = {};
    for (i = 0; i < ops.length; i++) {
        var st0 = _nimbusCleanupAudioTrack(seq, ops[i].t);
        if (!st0 || !_nimbusCleanupFind(st0, ops[i].name, ops[i].start)) continue;   // bad ops must not add tracks
        var key = "t" + ops[i].t;
        if (!spans[key]) spans[key] = { t: Number(ops[i].t), a: Number(ops[i].start), b: Number(ops[i].end) };
        if (Number(ops[i].start) < spans[key].a) spans[key].a = Number(ops[i].start);
        if (Number(ops[i].end) > spans[key].b) spans[key].b = Number(ops[i].end);
    }
    var dest = {};
    for (k in spans) {
        if (!spans.hasOwnProperty(k)) continue;
        var label = "Clean A" + (spans[k].t + 1);
        var d = _nimbusCleanupDestTrack(seq, label, spans[k].a, spans[k].b);
        if (d) { dest[k] = d; if (d.added) undo++; }
    }

    var rows = [];
    for (i = 0; i < ops.length; i++) {
        var op = ops[i];
        var row = { t: op.t, c: op.c, ok: false, verified: false, error: "", warnings: [], originalMuted: false };
        rows.push(row);
        var d2 = dest["t" + op.t];
        var srcTr = _nimbusCleanupAudioTrack(seq, op.t);
        if (!srcTr) { row.error = "Audio track A" + (Number(op.t) + 1) + " does not exist"; continue; }
        var orig = _nimbusCleanupFind(srcTr, op.name, op.start);
        if (!orig) { row.error = "The timeline changed: " + op.name + " is no longer where it was"; continue; }
        if (!d2) { row.error = "No free audio track for the cleaned copy and Premiere would not add one"; continue; }
        var dt = seq.audioTracks[d2.index];
        row.track = d2.index;
        if (d2.added && d2.named === false) row.warnings.push("Premiere would not rename the new audio track to 'Clean A" + (Number(op.t) + 1) + "', so a later cleanup will add another track");
        row.trackName = String(_nimbusTry(function () { return dt.name; }, "A" + (d2.index + 1)));
        var imp = _nimbusCleanupImport(bin, op.path);
        if (!imp) { row.error = "Premiere could not import the cleaned file"; continue; }
        if (imp.imported) undo++;
        if (!_nimbusCleanupFree(dt, Number(op.start), Number(op.end))) { row.error = "The destination track is busy at that time"; continue; }
        var vol = _nimbusCleanupVolume(orig);
        var err = "";
        try { dt.overwriteClip(imp.item, _secondsToTime(Number(op.start))); undo++; }
        catch (e) { err = e.message || String(e); }
        var placed = _nimbusCleanupFind(dt, null, op.start);
        if (!placed) { row.error = err || "The cleaned clip did not appear on the track"; continue; }
        var wantLen = Number(op.end) - Number(op.start);
        var gotLen = _nimbusSecs(placed.end) - _nimbusSecs(placed.start);
        row.ok = true;
        row.placedName = String(_nimbusTry(function () { return placed.name; }, ""));
        row.length = Math.round(gotLen * 1000) / 1000;
        if (Math.abs(gotLen - wantLen) > 0.1) {
            try { placed.remove(false, false); undo++; } catch (e3) { }
            row.error = "The cleaned clip came out " + row.length + " s long, expected " + wantLen + " s; it was taken off and the original left on";
            continue;
        }

        // carry the original's flat volume over; warn about keyframes and effects we cannot copy
        if (vol) {
            if (vol.keys > 0) row.warnings.push("its volume keyframes (fades) were not copied to the cleaned copy");
            else if (Math.abs(vol.db) > 0.05) {
                var pv = _nimbusCleanupVolume(placed);
                if (pv) {
                    var w = _mcpSetAudioAmplitudeAndVerify(pv.param, _dbToAmplitude(vol.db));
                    if (w.error) row.warnings.push("its volume level (" + Math.round(vol.db * 10) / 10 + " dB) could not be copied");
                    else undo++;
                }
            }
        }
        var fx = _nimbusTry(function () { return orig.components.numItems; }, 0);
        if (fx > 3) row.warnings.push("its audio effects were not copied to the cleaned copy");

        row.verified = true;
        try { orig.disabled = true; undo++; } catch (e2) { }
        row.originalMuted = !!_nimbusTry(function () { return orig.disabled; }, false);
    }
    return _ok({ results: rows, undoSteps: undo });
}

// ops = [{clean:{t,name,start}, orig:{t,name,start}|null}]: turn each original back on, then remove the cleaned copy.
// The copy is only removed once the original is confirmed enabled, so a failure never leaves a silent gap.
function nimbusCleanupRevert(opsJson) {
    var ops = _nimbusCleanupParse(opsJson);
    if (!ops || !ops.length) return _err("Nothing to revert");
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var rows = [], undo = 0;
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var row = { name: op.clean.name, ok: false, verified: false, error: "" };
        rows.push(row);
        var ct = _nimbusCleanupAudioTrack(seq, op.clean.t);
        var clean = ct ? _nimbusCleanupFind(ct, op.clean.name, op.clean.start) : null;
        if (!clean) { row.error = "the cleaned clip is already gone"; continue; }
        if (op.orig) {
            var ot = _nimbusCleanupAudioTrack(seq, op.orig.t);
            var orig = ot ? _nimbusCleanupFind(ot, op.orig.name, op.orig.start) : null;
            if (!orig) { row.error = "the original clip was not found, so the cleaned copy was kept"; continue; }
            try { orig.disabled = false; undo++; } catch (e) { row.error = "could not turn the original back on: " + e.message; continue; }
            if (_nimbusTry(function () { return orig.disabled; }, true)) { row.error = "Premiere kept the original disabled, so the cleaned copy was kept"; continue; }
        }
        try { clean.remove(false, false); undo++; } catch (e2) { row.error = "could not remove the cleaned copy: " + e2.message; continue; }
        row.ok = true;
        row.verified = !_nimbusCleanupFind(ct, op.clean.name, op.clean.start);
        if (!row.verified) row.error = "the cleaned copy is still on the timeline";
    }
    return _ok({ results: rows, undoSteps: undo });
}

// The component whose name matches one of the candidates, or null.
function _nimbusCleanupComponent(clip, candidates) {
    var n = _nimbusTry(function () { return clip.components.numItems; }, 0);
    for (var i = 0; i < n; i++) {
        var nm = String(_nimbusTry(function () { return clip.components[i].displayName; }, ""));
        for (var k = 0; k < candidates.length; k++) {
            if (nm.toLowerCase() === String(candidates[k]).toLowerCase()) return { comp: clip.components[i], index: i, name: nm };
        }
    }
    return null;
}

// ops = [{t, c, name, start, candidates:[effect names to try], params:{displayName: value}}]. Adds the first effect
// Premiere knows, sets any listed parameters, reads each back. Reports which parameters it could not find.
function nimbusCleanupNative(opsJson) {
    var ops = _nimbusCleanupParse(opsJson);
    if (!ops || !ops.length) return _err("No clips given");
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var rows = [], undo = 0;
    for (var i = 0; i < ops.length; i++) {
        var op = ops[i];
        var row = { t: op.t, c: op.c, ok: false, verified: false, error: "", paramsSet: {}, paramsMissing: [] };
        rows.push(row);
        var tr = _nimbusCleanupAudioTrack(seq, op.t);
        var clip = tr ? _nimbusCleanupFind(tr, op.name, op.start) : null;
        if (!clip) { row.error = "The timeline changed: " + op.name + " is no longer where it was"; continue; }
        var found = _nimbusCleanupComponent(clip, op.candidates);
        if (found) { row.already = true; }
        else {
            var lastErr = "";
            for (var k = 0; k < op.candidates.length && !found; k++) {
                var res;
                try { res = JSON.parse(applyAudioEffect(op.t, op.c, op.candidates[k])); } catch (e) { res = { success: false, error: e.message }; }
                if (res && res.success) { found = _nimbusCleanupComponent(clip, [op.candidates[k]]); if (found) undo++; }
                else lastErr = res && res.error ? String(res.error) : "unknown error";
            }
            if (!found) { row.error = "Premiere has no usable '" + op.candidates[0] + "' effect here (" + lastErr + ")"; continue; }
        }
        row.ok = true;
        row.effect = found.name;
        if (op.params && !row.already) {
            for (var key in op.params) {
                if (!op.params.hasOwnProperty(key)) continue;
                var p = _nimbusTry(function () { return found.comp.properties.getParamForDisplayName(key); }, null);
                if (!p || !p.setValue) { row.paramsMissing.push(key); continue; }
                try { p.setValue(Number(op.params[key]), true); undo++; } catch (e2) { row.paramsMissing.push(key); continue; }
                var back = Number(_nimbusTry(function () { return p.getValue(); }, NaN));
                if (isNaN(back) || Math.abs(back - Number(op.params[key])) > 0.01 * Math.max(1, Math.abs(Number(op.params[key])))) row.paramsMissing.push(key);
                else row.paramsSet[key] = back;
            }
        }
        row.verified = !!_nimbusCleanupComponent(clip, [found.name]);
    }
    return _ok({ results: rows, undoSteps: undo });
}
