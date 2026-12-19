// Nimbus zoom and motion: read and set a video clip's Motion (Scale, Position, Anchor Point) in one call, with keyframes.
// ES3 ExtendScript. Every value is read back; each clip row says verified:true/false and why not.
// Ideas for Motion lookups and the value read-back come from ayushozha/AdobePremiereProMCP and
// hetpatel-11/adobe_premiere_pro_mcp (MIT); the source-size read is adapted from nimbus/clipprops.jsx.

var NIMBUS_ZOOM_KEY_TOL = 0.011;   // seconds: a key within this of the wanted time counts as that key

// The video clip at track/clip index, or null.
function _nimbusZoomClip(ti, ci) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return null;
    ti = Number(ti); ci = Number(ci);
    if (isNaN(ti) || isNaN(ci) || ti < 0 || ti >= seq.videoTracks.numTracks) return null;
    var tr = seq.videoTracks[ti];
    if (ci < 0 || ci >= tr.clips.numItems) return null;
    return tr.clips[ci];
}

// The Motion component: by name first, else the first component (Motion is always first on video clips).
function _nimbusZoomMotionComp(clip) {
    try {
        for (var i = 0; i < clip.components.numItems; i++) {
            var c = clip.components[i];
            if (String(c.displayName) === "Motion" || String(c.matchName) === "AE.ADBE Motion") return c;
        }
        if (clip.components.numItems > 0) return clip.components[0];
    } catch (e) {}
    return null;
}

function _nimbusZoomProp(comp, name) {
    if (!comp) return null;
    try { var p = comp.properties.getParamForDisplayName(name); if (p) return p; } catch (e) {}
    try {
        for (var i = 0; i < comp.properties.numItems; i++) {
            if (String(comp.properties[i].displayName) === name) return comp.properties[i];
        }
    } catch (e2) {}
    return null;
}

// A property value as plain numbers: 5, or [x, y].
function _nimbusZoomVal(prop) {
    var v = null;
    try { v = prop.getValue(); } catch (e) { return null; }
    if (v === null || v === undefined) return null;
    if (typeof v === "object" && v.length !== undefined) {
        var out = [];
        for (var i = 0; i < v.length; i++) out.push(Number(v[i]));
        return out;
    }
    if (typeof v === "boolean") return v;
    return Number(v);
}

function _nimbusZoomSame(a, b) {
    if (a === null || a === undefined || b === null || b === undefined) return false;
    if (typeof b === "object" && b.length !== undefined) {
        if (typeof a !== "object" || a.length !== b.length) return false;
        for (var i = 0; i < b.length; i++) { if (!_nimbusZoomSame(a[i], b[i])) return false; }
        return true;
    }
    if (typeof b === "boolean" || typeof a === "boolean") return (a ? 1 : 0) === (b ? 1 : 0);
    var tol = Math.max(0.0005, Math.abs(Number(b)) * 0.0005);
    return Math.abs(Number(a) - Number(b)) <= tol;
}

function _nimbusZoomAnimated(prop) {
    try { return !!prop.isTimeVarying(); } catch (e) { return false; }
}

// The keyframes of a property: [{t: seconds in Premiere's key time, v: value}], oldest first.
function _nimbusZoomKeys(prop) {
    var rows = [];
    if (!_nimbusZoomAnimated(prop)) return rows;
    var keys = null;
    try { keys = prop.getKeys(); } catch (e) { return rows; }
    if (!keys) return rows;
    for (var i = 0; i < keys.length; i++) {
        var v = null;
        try {
            var raw = prop.getValueAtKey(keys[i]);
            if (raw !== null && raw !== undefined && typeof raw === "object" && raw.length !== undefined) {
                v = [];
                for (var j = 0; j < raw.length; j++) v.push(Number(raw[j]));
            } else { v = Number(raw); }
        } catch (e2) {}
        rows.push({ t: _nimbusSecs(keys[i]), v: v });
    }
    return rows;
}

// Source size (pixel aspect applied) from the project item's metadata, or null.
function _nimbusZoomSourceSize(clip) {
    var item = null;
    try { item = clip.projectItem; } catch (e) {}
    if (!item) return null;
    var xmp = "";
    try { xmp = String(item.getProjectMetadata()); } catch (e2) { return null; }
    var m = /Column\.Intrinsic\.VideoInfo[^>]*>\s*(\d+)\s*x\s*(\d+)(?:\s*\(([0-9.]+)\))?/.exec(xmp);
    if (!m) return null;
    var par = m[3] ? Number(m[3]) : 1;
    if (!(par > 0)) par = 1;
    return { w: Number(m[1]) * par, h: Number(m[2]) };
}

// Motion as numbers, plus keyframes, for the clips in specJson = {clips: [{track, clip}]}. Changes nothing.
function nimbusZoomRead(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid zoom request: " + e.message); }
    var rows = [];
    var list = spec.clips || [];
    for (var i = 0; i < list.length; i++) {
        var row = { track: list[i].track, clip: list[i].clip, ok: false };
        var clip = _nimbusZoomClip(list[i].track, list[i].clip);
        if (!clip) { row.error = "clip not found"; rows.push(row); continue; }
        var comp = _nimbusZoomMotionComp(clip);
        var sc = _nimbusZoomProp(comp, "Scale"), po = _nimbusZoomProp(comp, "Position");
        if (!sc || !po) { row.error = "this clip has no Motion Scale/Position (is it a video clip?)"; rows.push(row); continue; }
        var an = _nimbusZoomProp(comp, "Anchor Point"), un = _nimbusZoomProp(comp, "Uniform Scale");
        row.name = String(_nimbusTry(function () { return clip.name; }, ""));
        row.start = _nimbusSecs(clip.start);
        row.scale = _nimbusZoomVal(sc);
        row.position = _nimbusZoomVal(po);
        row.anchor = an ? _nimbusZoomVal(an) : null;
        row.uniform = un ? _nimbusZoomVal(un) : true;
        row.scaleKeys = _nimbusZoomKeys(sc);
        row.positionKeys = _nimbusZoomKeys(po);
        row.source = _nimbusZoomSourceSize(clip);
        row.ok = true;
        rows.push(row);
    }
    return _ok({ clips: rows });
}

// Remove every keyframe of a property (it becomes a plain value). True when it ended up static.
function _nimbusZoomClear(prop) {
    if (!_nimbusZoomAnimated(prop)) return true;
    try { prop.setTimeVarying(false); } catch (e) {}
    if (!_nimbusZoomAnimated(prop)) return true;
    // Older builds: remove the keys one by one, then try again.
    try {
        var keys = prop.getKeys();
        for (var i = 0; keys && i < keys.length; i++) { try { prop.removeKey(keys[i]); } catch (e2) {} }
        prop.setTimeVarying(false);
    } catch (e3) {}
    return !_nimbusZoomAnimated(prop);
}

// Plain value set and read back. {ok, verified, before, after}.
function _nimbusZoomSetStatic(prop, value) {
    var res = { ok: false, verified: false, before: _nimbusZoomVal(prop) };
    if (!prop) { res.reason = "property not found"; return res; }
    try { prop.setValue(value, true); } catch (e) { res.reason = "setValue failed: " + (e.message || e); return res; }
    res.after = _nimbusZoomVal(prop);
    res.ok = true;
    res.verified = _nimbusZoomSame(res.after, value);
    if (!res.verified) res.reason = "Premiere read back " + JSON.stringify(res.after) + " instead of " + JSON.stringify(value);
    return res;
}

// Where in Premiere's key clock "t seconds into the clip" lives. origin: source (media time: in point + t * speed),
// clip (t as is), sequence (clip start + t). One place to change if a Premiere build counts differently.
function _nimbusZoomKeyTime(clip, rel, origin, speed) {
    if (origin === "sequence") return _nimbusSecs(clip.start) + rel;
    if (origin === "clip") return rel;
    return _nimbusSecs(clip.inPoint) + rel * (speed > 0 ? speed : 1);
}

// Replace a property's animation with the given keys [{t: seconds into the clip, v}] and check what Premiere kept.
function _nimbusZoomSetKeys(clip, prop, keys, origin, speed) {
    var res = { ok: false, verified: false, count: 0 };
    if (!prop) { res.reason = "property not found"; return res; }
    if (!_nimbusZoomClear(prop)) { res.reason = "could not clear the old keyframes"; return res; }
    try { prop.setTimeVarying(true); } catch (e) { res.reason = "keyframes are not supported here: " + (e.message || e); return res; }
    var want = [];
    var i, j;
    try {
        for (i = 0; i < keys.length; i++) {
            var tk = _nimbusZoomKeyTime(clip, keys[i].t, origin, speed);
            want.push(tk);
            prop.addKey(_secondsToTime(tk));
            prop.setValueAtKey(_secondsToTime(tk), keys[i].v, true);
        }
    } catch (e2) { res.reason = "adding keyframes failed: " + (e2.message || e2); return res; }
    // Turning keyframes on can leave a key of its own: drop any key we did not ask for.
    var have = null;
    try { have = prop.getKeys(); } catch (e3) {}
    for (i = 0; have && i < have.length; i++) {
        var hs = _nimbusSecs(have[i]), found = false;
        for (j = 0; j < want.length; j++) { if (Math.abs(hs - want[j]) <= NIMBUS_ZOOM_KEY_TOL) { found = true; break; } }
        if (!found) { try { prop.removeKey(have[i]); } catch (e4) {} }
    }
    var back = _nimbusZoomKeys(prop);
    res.ok = true;
    res.count = back.length;
    if (back.length !== keys.length) { res.reason = "Premiere kept " + back.length + " of " + keys.length + " keyframes"; return res; }
    for (i = 0; i < keys.length; i++) {
        if (Math.abs(back[i].t - want[i]) > NIMBUS_ZOOM_KEY_TOL || !_nimbusZoomSame(back[i].v, keys[i].v)) {
            res.reason = "keyframe " + (i + 1) + " read back as " + JSON.stringify(back[i].v) + " at " + back[i].t + " s";
            return res;
        }
    }
    res.verified = true;
    return res;
}

// One planned clip: {track, clip, name, start, speed, clear, uniform, scale, position, anchor, scaleKeys, positionKeys, origin}.
function _nimbusZoomApplyOne(it) {
    var row = { track: it.track, clip: it.clip, ok: false, verified: false };
    var clip = _nimbusZoomClip(it.track, it.clip);
    if (!clip) { row.reason = "clip not found"; return row; }
    if (it.start !== undefined && it.start !== null && Math.abs(_nimbusSecs(clip.start) - Number(it.start)) > 0.05) {
        row.reason = "the timeline changed while I was working (clip moved)"; return row;
    }
    var comp = _nimbusZoomMotionComp(clip);
    var sc = _nimbusZoomProp(comp, "Scale"), po = _nimbusZoomProp(comp, "Position");
    if (!sc || !po) { row.reason = "this clip has no Motion Scale/Position"; return row; }
    var an = _nimbusZoomProp(comp, "Anchor Point"), un = _nimbusZoomProp(comp, "Uniform Scale");
    var all = true;
    var notes = [];
    row.before = { scale: _nimbusZoomVal(sc), position: _nimbusZoomVal(po) };
    // Scale needs "Uniform Scale" on, or the Scale slider is ignored.
    if (un && it.uniform !== false && _nimbusZoomVal(un) === false) {
        try { un.setValue(true, true); } catch (e) {}
        if (_nimbusZoomVal(un) === false) { row.reason = "Uniform Scale is off and could not be switched on"; return row; }
        notes.push("switched Uniform Scale on");
    }
    if (it.clear) {
        // clear: true / "all" = Scale and Position keyframes; "scale" or "position" = just that one.
        var c1 = true, c2 = true;
        if (it.clear === true || it.clear === "all" || it.clear === "scale") c1 = _nimbusZoomClear(sc);
        if (it.clear === true || it.clear === "all" || it.clear === "position") c2 = _nimbusZoomClear(po);
        if (!c1 || !c2) { row.reason = "could not remove the old keyframes"; return row; }
        notes.push("removed old keyframes");
    }
    var r;
    if (it.scale !== undefined && it.scale !== null) {
        if (_nimbusZoomAnimated(sc)) { row.reason = "Scale is animated; reset it first"; return row; }
        r = _nimbusZoomSetStatic(sc, Number(it.scale));
        if (!r.ok) { row.reason = "Scale: " + r.reason; return row; }
        if (!r.verified) { all = false; notes.push("Scale: " + r.reason); }
    }
    if (it.position) {
        if (_nimbusZoomAnimated(po)) { row.reason = "Position is animated; reset it first"; return row; }
        r = _nimbusZoomSetStatic(po, it.position);
        if (!r.ok) { row.reason = "Position: " + r.reason; return row; }
        if (!r.verified) { all = false; notes.push("Position: " + r.reason); }
    }
    if (it.anchor) {
        r = _nimbusZoomSetStatic(an, it.anchor);
        if (!r.ok) { row.reason = "Anchor Point: " + r.reason; return row; }
        if (!r.verified) { all = false; notes.push("Anchor Point: " + r.reason); }
    }
    if (it.scaleKeys && it.scaleKeys.length) {
        r = _nimbusZoomSetKeys(clip, sc, it.scaleKeys, it.origin, it.speed);
        if (!r.ok) { row.reason = "Scale keyframes: " + r.reason; return row; }
        if (!r.verified) { all = false; notes.push("Scale keyframes: " + r.reason); }
        row.scaleKeys = r.count;
    }
    if (it.positionKeys && it.positionKeys.length) {
        r = _nimbusZoomSetKeys(clip, po, it.positionKeys, it.origin, it.speed);
        if (!r.ok) { row.reason = "Position keyframes: " + r.reason; return row; }
        if (!r.verified) { all = false; notes.push("Position keyframes: " + r.reason); }
        row.positionKeys = r.count;
    }
    row.after = { scale: _nimbusZoomVal(sc), position: _nimbusZoomVal(po),
        scaleAnimated: _nimbusZoomAnimated(sc), positionAnimated: _nimbusZoomAnimated(po) };
    row.ok = true;
    row.verified = all;
    if (notes.length) row.notes = notes;
    return row;
}

// Apply a plan to many clips in one call: specJson = {clips: [item]}. Stops at nothing: every clip gets its own row.
function nimbusZoomApply(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid zoom request: " + e.message); }
    var rows = [];
    var list = spec.clips || [];
    for (var i = 0; i < list.length; i++) {
        var row;
        try { row = _nimbusZoomApplyOne(list[i]); }
        catch (e2) { row = { track: list[i].track, clip: list[i].clip, ok: false, verified: false, reason: e2.message || String(e2) }; }
        rows.push(row);
    }
    return _ok({ clips: rows });
}
