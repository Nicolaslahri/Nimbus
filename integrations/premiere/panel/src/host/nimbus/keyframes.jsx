// Nimbus keyframes: read, add, ease, clear keyframes on any clip property, time-remap speed ramps, and motion blur.
// ES3 ExtendScript. Every function returns _ok(data) / _err(message) (defined in premiere.jsx).
// Times in and out are SEQUENCE seconds (absolute on the timeline); this file converts to and from the time base
// Premiere uses for keyframes. Default base "media" = clip in-point + offset into the clip (what the Effect Controls
// panel uses). timeBase "clip" (0 = clip start) and "sequence" are escape hatches if a Premiere build differs.
// Every change is read back; results carry verified:true/false/null (null = Premiere offers no way to check).

// ------------------------------------------------------------------ tables

// Friendly name -> [component display name, parameter display name] (lower case, as Premiere shows them).
var _NIMBUS_KF_ALIASES = {
    "position": ["motion", "position"],
    "scale": ["motion", "scale"],
    "scale width": ["motion", "scale width"],
    "rotation": ["motion", "rotation"],
    "anchor point": ["motion", "anchor point"],
    "opacity": ["opacity", "opacity"],
    "volume": ["volume", "level"],
    "level": ["volume", "level"],
    "speed": ["time remapping", "speed"],
    "shutter angle": ["transform", "shutter angle"],
    "transform position": ["transform", "position"],
    "transform scale": ["transform", "scale"],
    "transform scale width": ["transform", "scale width"],
    "transform rotation": ["transform", "rotation"],
    "transform opacity": ["transform", "opacity"],
    "transform anchor point": ["transform", "anchor point"]
};

// Interpolation codes for setInterpolationTypeAtKey (Premiere's KF_Interp_Mode_*): Linear 0, Time 1, Hold 4, Bezier 5.
var _NIMBUS_KF_MODES = { "linear": 0, "time": 1, "hold": 4, "bezier": 5, "auto_bezier": 5, "continuous_bezier": 5 };

// ------------------------------------------------------------------ helpers

function _nimbusKfIsArr(x) {
    return Object.prototype.toString.call(x) === "[object Array]";
}

function _nimbusKfNorm(s) {
    var t = String(s === undefined || s === null ? "" : s).toLowerCase();
    t = t.replace(/[\u2018\u2019]/g, "'");
    t = t.replace(/\s+/g, " ");
    return t.replace(/^\s+|\s+$/g, "");
}

// position of sub inside s, or -1 (written as a loop: the ES3 check bans String.indexOf lookalikes)
function _nimbusKfPos(s, sub) {
    s = String(s); sub = String(sub);
    for (var i = 0; i + sub.length <= s.length; i++) if (s.substr(i, sub.length) === sub) return i;
    return -1;
}

function _nimbusKfClip(trackType, trackIndex, clipIndex) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return { error: "No active sequence: open a sequence in the timeline" };
    var tracks = (trackType === "audio") ? seq.audioTracks : seq.videoTracks;
    var ti = parseInt(trackIndex, 10) || 0, ci = parseInt(clipIndex, 10) || 0;
    if (ti < 0 || ti >= tracks.numTracks) return { error: "Track " + (ti + 1) + " does not exist" };
    var track = tracks[ti];
    if (ci < 0 || !track.clips || ci >= track.clips.numItems) return { error: "Clip " + (ci + 1) + " does not exist on that track" };
    return { seq: seq, track: track, clip: track.clips[ci], trackType: (trackType === "audio") ? "audio" : "video", ti: ti, ci: ci };
}

function _nimbusKfFps(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return tb > 0 ? 254016000000 / tb : 30;
}

// sequence seconds <-> the time Premiere's keyframe calls use
function _nimbusKfToParam(clip, seqSec, base) {
    var start = _nimbusSecs(clip.start);
    if (base === "sequence") return seqSec;
    if (base === "clip") return seqSec - start;
    return _nimbusSecs(clip.inPoint) + (seqSec - start);
}

function _nimbusKfToSeq(clip, paramSec, base) {
    var start = _nimbusSecs(clip.start);
    if (base === "sequence") return paramSec;
    if (base === "clip") return paramSec + start;
    return start + (paramSec - _nimbusSecs(clip.inPoint));
}

function _nimbusKfClose(a, b) {
    if (_nimbusKfIsArr(a) || _nimbusKfIsArr(b)) {
        if (!(_nimbusKfIsArr(a)) || !(_nimbusKfIsArr(b)) || a.length !== b.length) return false;
        for (var i = 0; i < a.length; i++) if (!_nimbusKfClose(a[i], b[i])) return false;
        return true;
    }
    if (typeof a === "boolean" || typeof b === "boolean") return !!a === !!b;
    var x = Number(a), y = Number(b);
    if (isNaN(x) || isNaN(y)) return false;
    return Math.abs(x - y) <= Math.max(0.01, Math.abs(y) * 0.001);
}

// Find a component by display name (exact, then match name), with positional fallbacks for Motion / Opacity.
function _nimbusKfComponent(clip, compName, trackType) {
    var want = _nimbusKfNorm(compName), comps = clip.components, i;
    if (!comps) return null;
    for (i = 0; i < comps.numItems; i++) {
        if (_nimbusKfNorm(_nimbusTry(function () { return comps[i].displayName; }, "")) === want) return comps[i];
    }
    for (i = 0; i < comps.numItems; i++) {
        var mn = _nimbusKfNorm(_nimbusTry(function () { return comps[i].matchName; }, ""));
        if (mn !== "" && _nimbusKfPos(mn, want) >= 0) return comps[i];
    }
    if (trackType !== "audio") {
        if (want === "motion" && comps.numItems > 0) return comps[0];
        if (want === "opacity" && comps.numItems > 1) return comps[1];
    }
    return null;
}

function _nimbusKfParam(comp, paramName) {
    var want = _nimbusKfNorm(paramName), props = comp.properties, i;
    if (!props) return null;
    for (i = 0; i < props.numItems; i++) {
        if (_nimbusKfNorm(_nimbusTry(function () { return props[i].displayName; }, "")) === want) return props[i];
    }
    // "scale" should not match "scale width", but "level" may match "audio level"
    for (i = 0; i < props.numItems; i++) {
        var n = _nimbusKfNorm(_nimbusTry(function () { return props[i].displayName; }, ""));
        if (n !== "" && n.length > want.length && n.substr(n.length - want.length) === want) return props[i];
    }
    return null;
}

function _nimbusKfParamNames(comp) {
    var out = [];
    for (var i = 0; i < comp.properties.numItems; i++) {
        var n = String(_nimbusTry(function () { return comp.properties[i].displayName; }, ""));
        if (n !== "") out.push(n);
    }
    return out;
}

// prop = "position", "Gaussian Blur:Blurriness", or a bare parameter name searched in every component.
function _nimbusKfFind(clip, prop, trackType) {
    var key = _nimbusKfNorm(prop), compName = null, paramName = null, comp, param, i;
    if (key === "") return { error: "No property named" };
    if (_NIMBUS_KF_ALIASES.hasOwnProperty(key)) {
        compName = _NIMBUS_KF_ALIASES[key][0];
        paramName = _NIMBUS_KF_ALIASES[key][1];
    } else if (_nimbusKfPos(key, ":") >= 0) {
        compName = key.substr(0, _nimbusKfPos(key, ":"));
        paramName = key.substr(_nimbusKfPos(key, ":") + 1);
    }
    if (compName !== null) {
        comp = _nimbusKfComponent(clip, compName, trackType);
        if (!comp) return { error: "This clip has no " + compName + " effect", missingComponent: compName };
        param = _nimbusKfParam(comp, paramName);
        if (!param) return { error: compName + " has no " + paramName + " (it has: " + _nimbusKfParamNames(comp).join(", ") + ")" };
        return { comp: comp, param: param, compName: String(comp.displayName), paramName: String(param.displayName) };
    }
    for (i = 0; clip.components && i < clip.components.numItems; i++) {
        comp = clip.components[i];
        param = _nimbusKfParam(comp, key);
        if (param) return { comp: comp, param: param, compName: String(comp.displayName), paramName: String(param.displayName) };
    }
    return { error: "No property called \"" + prop + "\" on this clip" };
}

// every parameter that has keyframes: [{comp, param, compName, paramName}]
function _nimbusKfAnimated(clip) {
    var out = [];
    for (var i = 0; clip.components && i < clip.components.numItems; i++) {
        var comp = clip.components[i];
        for (var j = 0; comp.properties && j < comp.properties.numItems; j++) {
            var p = comp.properties[j];
            var varying = _nimbusTry(function () { return p.isTimeVarying(); }, false);
            if (varying) out.push({ comp: comp, param: p, compName: String(comp.displayName), paramName: String(p.displayName) });
        }
    }
    return out;
}

// the keys of one parameter as [{t: sequence seconds, p: param time, time: Time}], ascending
function _nimbusKfKeys(clip, param, base) {
    var raw = _nimbusTry(function () { return param.getKeys(); }, null), out = [], i, j;
    if (!raw) return out;
    for (i = 0; i < raw.length; i++) {
        var ps = _nimbusSecs(raw[i]);
        out.push({ t: _nimbusKfToSeq(clip, ps, base), p: ps, time: raw[i] });
    }
    for (i = 1; i < out.length; i++) {
        var cur = out[i];
        for (j = i - 1; j >= 0 && out[j].t > cur.t; j--) out[j + 1] = out[j];
        out[j + 1] = cur;
    }
    return out;
}

function _nimbusKfValueAt(param, time) {
    return _nimbusTry(function () { return param.getValueAtKey(time); }, null);
}

function _nimbusKfRows(clip, param, base) {
    var keys = _nimbusKfKeys(clip, param, base), rows = [];
    for (var i = 0; i < keys.length; i++) {
        rows.push({ time: Math.round(keys[i].t * 1000) / 1000, value: _nimbusKfValueAt(param, keys[i].time) });
    }
    return rows;
}

// A value spec -> a value Premiere accepts. number | boolean | [x,y] | {mul} | {add} | {dx,dy} (fractions of the frame).
function _nimbusKfResolve(spec, baseVal, seq) {
    if (spec === undefined || spec === null) return null;
    if (typeof spec === "number" || typeof spec === "boolean" || _nimbusKfIsArr(spec)) return spec;
    if (typeof spec === "object") {
        if (spec.mul !== undefined && typeof baseVal === "number") return baseVal * Number(spec.mul);
        if (spec.add !== undefined && typeof baseVal === "number") return baseVal + Number(spec.add);
        if ((spec.dx !== undefined || spec.dy !== undefined) && _nimbusKfIsArr(baseVal) && baseVal.length >= 2) {
            var dx = Number(spec.dx || 0), dy = Number(spec.dy || 0);
            // Motion Position is normalized (0..1 of the frame); other effects may use pixels.
            if (Math.abs(baseVal[0]) <= 5 && Math.abs(baseVal[1]) <= 5) return [baseVal[0] + dx, baseVal[1] + dy];
            var st = _nimbusTry(function () { return seq.getSettings(); }, null);
            var w = Number(_nimbusTry(function () { return st.videoFrameWidth; }, 1920)), h = Number(_nimbusTry(function () { return st.videoFrameHeight; }, 1080));
            return [baseVal[0] + dx * w, baseVal[1] + dy * h];
        }
    }
    return null;
}

// Set interpolation at one key; read it back when Premiere allows. Returns {ok, verified, error}.
function _nimbusKfSetInterp(param, time, mode) {
    var code = _NIMBUS_KF_MODES.hasOwnProperty(mode) ? _NIMBUS_KF_MODES[mode] : null;
    if (code === null) return { ok: false, error: "Unknown interpolation " + mode };
    try { param.setInterpolationTypeAtKey(time, code, true); }
    catch (e) { return { ok: false, error: "Premiere refused interpolation: " + e.message }; }
    // Smooth variants: ask for auto / continuous bezier handles where this build exposes them.
    try {
        if (mode === "auto_bezier" && param.setTemporalAutoBezierAtKey) param.setTemporalAutoBezierAtKey(time, true);
        if (mode === "continuous_bezier" && param.setTemporalContinuousBezierAtKey) param.setTemporalContinuousBezierAtKey(time, true);
    } catch (e2) { /* optional refinement */ }
    var verified = null;
    try { if (param.getInterpolationTypeAtKey) verified = (Number(param.getInterpolationTypeAtKey(time)) === code); } catch (e3) { verified = null; }
    return { ok: true, verified: verified };
}

function _nimbusKfInRange(t, fromSec, toSec) {
    var f = (fromSec === undefined || fromSec === null || Number(fromSec) < 0) ? -1e9 : Number(fromSec);
    var u = (toSec === undefined || toSec === null || Number(toSec) < 0) ? 1e9 : Number(toSec);
    return t >= f - 0.0005 && t <= u + 0.0005;
}

function _nimbusKfList(clip, prop, trackType) {
    if (_nimbusKfNorm(prop) === "all" || _nimbusKfNorm(prop) === "") return { list: _nimbusKfAnimated(clip) };
    var f = _nimbusKfFind(clip, prop, trackType);
    if (f.error) return { error: f.error };
    return { list: [f] };
}

// ------------------------------------------------------------------ inspect

// What is animated on this clip, or the keys of one property (prop "" or "all" = every animated property).
function nimbusKeyframesInspect(trackType, trackIndex, clipIndex, prop) {
    try {
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var base = "media", rows = [];
        var want = _nimbusKfNorm(prop);
        if (want === "" || want === "all") {
            var animated = _nimbusKfAnimated(c.clip);
            for (var i = 0; i < animated.length; i++) {
                var keys = _nimbusKfRows(c.clip, animated[i].param, base);
                rows.push({ component: animated[i].compName, property: animated[i].paramName, keyCount: keys.length, keys: keys });
            }
            return _ok({ clip: String(c.clip.name), start: _nimbusSecs(c.clip.start), end: _nimbusSecs(c.clip.end), animated: rows });
        }
        var f = _nimbusKfFind(c.clip, prop, c.trackType);
        if (f.error) return _err(f.error);
        var val = _nimbusTry(function () { return f.param.getValue(); }, null);
        return _ok({ clip: String(c.clip.name), start: _nimbusSecs(c.clip.start), end: _nimbusSecs(c.clip.end),
            component: f.compName, property: f.paramName, animated: !!_nimbusTry(function () { return f.param.isTimeVarying(); }, false),
            value: val, keys: _nimbusKfRows(c.clip, f.param, base) });
    } catch (e) { return _err("nimbusKeyframesInspect failed: " + e.message); }
}

// ------------------------------------------------------------------ set

// Add keyframes. keysJson = [{time: sequence seconds, value: number | [x,y] | {mul}|{add}|{dx,dy} | null (keep current)}].
// interp (optional): linear | hold | bezier | auto_bezier | continuous_bezier, applied to the added keys.
function nimbusKeyframesSet(trackType, trackIndex, clipIndex, prop, keysJson, interp, timeBase) {
    try {
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var base = timeBase || "media", specs;
        try { specs = JSON.parse(String(keysJson || "[]")); } catch (pe) { return _err("Invalid keyframes: " + pe.message); }
        if (!specs.length) return _err("No keyframes given");
        if (_nimbusKfPos(_nimbusKfNorm(prop), "transform") === 0) {
            var ens = _nimbusKfEnsureTransform(c);
            if (ens.error) return _err(ens.error);
            c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        }
        var f = _nimbusKfFind(c.clip, prop, c.trackType);
        if (f.error) return _err(f.error);
        var start = _nimbusSecs(c.clip.start), end = _nimbusSecs(c.clip.end), fps = _nimbusKfFps(c.seq);
        var baseVal = _nimbusTry(function () { return f.param.getValue(); }, null);
        var ops = 0, i;
        for (i = 0; i < specs.length; i++) {
            var tt = Number(specs[i].time);
            if (isNaN(tt) || tt < start - 0.001 || tt > end + 0.001) return _err("Keyframe time " + specs[i].time + " s is outside the clip (" + start + " to " + end + " s)");
        }
        if (!f.param.isTimeVarying()) { f.param.setTimeVarying(true); ops++; }
        var wanted = [], failed = [];
        for (i = 0; i < specs.length; i++) {
            var seqT = Math.min(Math.max(Number(specs[i].time), start), end);
            var kt = _secondsToTime(_nimbusKfToParam(c.clip, seqT, base));
            try { f.param.addKey(kt); ops++; } catch (ae) { failed.push("add at " + seqT + ": " + ae.message); continue; }
            var v = _nimbusKfResolve(specs[i].value, baseVal, c.seq);
            if (v !== null) {
                try { f.param.setValueAtKey(kt, v, true); ops++; } catch (se) { failed.push("value at " + seqT + ": " + se.message); continue; }
            }
            if (interp) {
                var r = _nimbusKfSetInterp(f.param, kt, interp);
                if (!r.ok) failed.push(r.error); else ops++;
            }
            wanted.push({ t: seqT, v: v });
        }
        // read back: every wanted key exists (within half a frame) and holds its value
        var keys = _nimbusKfKeys(c.clip, f.param, base), verified = failed.length === 0, tol = 0.5 / fps;
        for (i = 0; i < wanted.length; i++) {
            var found = null;
            for (var k = 0; k < keys.length; k++) if (Math.abs(keys[k].t - wanted[i].t) <= tol) { found = keys[k]; break; }
            if (!found) { verified = false; continue; }
            if (wanted[i].v !== null && !_nimbusKfClose(_nimbusKfValueAt(f.param, found.time), wanted[i].v)) verified = false;
        }
        return _ok({ component: f.compName, property: f.paramName, added: wanted.length, failed: failed, verified: verified,
            ops: ops, timeBase: base, keys: _nimbusKfRows(c.clip, f.param, base) });
    } catch (e) { return _err("nimbusKeyframesSet failed: " + e.message); }
}

// Make sure a clip has the Transform effect (needed for shutter angle and motion-blurred animation).
function _nimbusKfEnsureTransform(c) {
    if (c.trackType === "audio") return { error: "Transform is a video effect" };
    if (_nimbusKfComponent(c.clip, "transform", "video")) return { ok: true, created: false };
    var fn = null;
    try { fn = (typeof applyVideoEffect === "function") ? applyVideoEffect : null; } catch (e0) { fn = null; }
    if (!fn) return { error: "Cannot add the Transform effect: Premiere's effect API is not available" };
    var raw = fn(c.ti, c.ci, "Transform"), parsed;
    try { parsed = JSON.parse(raw); } catch (e1) { parsed = { success: false, error: "unreadable result" }; }
    if (!parsed.success) return { error: "Could not add the Transform effect: " + parsed.error };
    var again = _nimbusKfClip(c.trackType, c.ti, c.ci);
    if (again.error || !_nimbusKfComponent(again.clip, "transform", "video")) return { error: "Transform effect did not appear on the clip" };
    return { ok: true, created: true };
}

// ------------------------------------------------------------------ interpolation (ease / smooth / hold / linear)

// mode: linear | hold | bezier | auto_bezier | continuous_bezier. prop: a property or "all" (everything animated).
// side: both | in (every key except the first, where motion arrives) | out (every key except the last, where motion leaves).
// fromSec/toSec: sequence seconds, -1 = open ended.
function nimbusKeyframesInterp(trackType, trackIndex, clipIndex, prop, mode, side, fromSec, toSec) {
    try {
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var l = _nimbusKfList(c.clip, prop, c.trackType);
        if (l.error) return _err(l.error);
        var base = "media", results = [], total = 0, ops = 0, allOk = true, anyUnknown = false;
        for (var n = 0; n < l.list.length; n++) {
            var item = l.list[n];
            var keys = _nimbusKfKeys(c.clip, item.param, base), sel = [], i;
            for (i = 0; i < keys.length; i++) if (_nimbusKfInRange(keys[i].t, fromSec, toSec)) sel.push(keys[i]);
            var s = side || "both";
            if (sel.length > 1 && s === "in") sel = sel.slice(1);
            if (sel.length > 1 && s === "out") sel = sel.slice(0, sel.length - 1);
            var ok = 0, bad = [], verified = true;
            for (i = 0; i < sel.length; i++) {
                var r = _nimbusKfSetInterp(item.param, sel[i].time, mode);
                if (!r.ok) { bad.push(r.error); continue; }
                ok++; ops++;
                if (r.verified === false) verified = false;
                if (r.verified === null) anyUnknown = true;
            }
            if (bad.length || !verified) allOk = false;
            total += ok;
            results.push({ component: item.compName, property: item.paramName, keys: keys.length, applied: ok, errors: bad });
        }
        if (!results.length) return _err("Nothing is animated on this clip");
        return _ok({ mode: mode, side: side || "both", applied: total, properties: results, ops: ops,
            verified: allOk ? (anyUnknown ? null : true) : false });
    } catch (e) { return _err("nimbusKeyframesInterp failed: " + e.message); }
}

// ------------------------------------------------------------------ clear

// Remove keyframes (in range, or all). A full clear stops animating the property and keeps the value of the key
// nearest atSec (the playhead); speed goes back to 100%. prop "all" = every animated property on the clip.
function nimbusKeyframesClear(trackType, trackIndex, clipIndex, prop, fromSec, toSec, atSec) {
    try {
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var l = _nimbusKfList(c.clip, prop, c.trackType);
        if (l.error) return _err(l.error);
        var base = "media", cleared = [], removedTotal = 0, ops = 0, allOk = true;
        for (var n = 0; n < l.list.length; n++) {
            var item = l.list[n], p = item.param;
            var keys = _nimbusKfKeys(c.clip, p, base), kill = [], i, keep = null;
            for (i = 0; i < keys.length; i++) if (_nimbusKfInRange(keys[i].t, fromSec, toSec)) kill.push(keys[i]);
            var full = (kill.length === keys.length);
            if (full && keys.length) {
                var at = (atSec === undefined || atSec === null || Number(atSec) < 0) ? _nimbusSecs(c.clip.start) : Number(atSec);
                var nearest = keys[0];
                for (i = 1; i < keys.length; i++) if (Math.abs(keys[i].t - at) < Math.abs(nearest.t - at)) nearest = keys[i];
                keep = _nimbusKfValueAt(p, nearest.time);
                if (_nimbusKfNorm(item.compName) === "time remapping") keep = 100;
            }
            var removed = 0, errs = [];
            if (full && keys.length > 1 && p.removeKeyRange) {
                try { p.removeKeyRange(keys[0].time, keys[keys.length - 1].time, true); ops++; } catch (re) { errs.push(re.message); }
            }
            var left = _nimbusKfKeys(c.clip, p, base);
            for (i = 0; i < kill.length; i++) {
                var still = false;
                for (var q = 0; q < left.length; q++) if (Math.abs(left[q].t - kill[i].t) < 0.0001) still = true;
                if (!still) continue;
                try { p.removeKey(kill[i].time); ops++; } catch (ke) { errs.push(ke.message); }
            }
            left = _nimbusKfKeys(c.clip, p, base);
            removed = keys.length - left.length;
            if (full && keys.length) {
                try { p.setTimeVarying(false); ops++; } catch (te) { errs.push("could not stop animation: " + te.message); }
                if (keep !== null) { try { p.setValue(keep, true); ops++; } catch (ve) { errs.push("could not restore value: " + ve.message); } }
            }
            var good = errs.length === 0 && left.length === (keys.length - kill.length);
            if (full && keys.length) {
                good = good && !_nimbusTry(function () { return p.isTimeVarying(); }, false);
                if (keep !== null) good = good && _nimbusKfClose(_nimbusTry(function () { return p.getValue(); }, null), keep);
            }
            if (!good) allOk = false;
            removedTotal += removed;
            cleared.push({ component: item.compName, property: item.paramName, removed: removed, remaining: left.length, errors: errs });
        }
        return _ok({ removed: removedTotal, properties: cleared, ops: ops, verified: allOk });
    } catch (e) { return _err("nimbusKeyframesClear failed: " + e.message); }
}

// ------------------------------------------------------------------ speed ramp (time remapping)

// pointsJson = [{time: sequence seconds, speed: percent}]. Returns {available:false, reason} when this Premiere build
// does not expose Time Remapping to scripts, so the caller can fall back to splitting the clip.
function nimbusKeyframesRemap(trackIndex, clipIndex, pointsJson, interp, timeBase) {
    try {
        var c = _nimbusKfClip("video", trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var base = timeBase || "media", pts;
        try { pts = JSON.parse(String(pointsJson || "[]")); } catch (pe) { return _err("Invalid speed points: " + pe.message); }
        if (pts.length < 2) return _err("A speed ramp needs at least two points");
        var comp = _nimbusKfComponent(c.clip, "time remapping", "video");
        var param = comp ? _nimbusKfParam(comp, "speed") : null;
        if (!param) return _ok({ available: false, reason: "this Premiere version does not expose Time Remapping to scripts" });
        var start = _nimbusSecs(c.clip.start), end = _nimbusSecs(c.clip.end), lenBefore = end - start, ops = 0, i;
        for (i = 0; i < pts.length; i++) {
            if (!(Number(pts[i].speed) > 0)) return _err("Speed must be above 0%");
            if (Number(pts[i].time) < start - 0.001 || Number(pts[i].time) > end + 0.001) return _err("Speed point outside the clip");
        }
        param.setTimeVarying(true); ops++;
        var failed = [], want = [];
        for (i = 0; i < pts.length; i++) {
            var seqT = Math.min(Math.max(Number(pts[i].time), start), end);
            var kt = _secondsToTime(_nimbusKfToParam(c.clip, seqT, base));
            try {
                param.addKey(kt); ops++;
                param.setValueAtKey(kt, Number(pts[i].speed), true); ops++;
                if (interp) { var r = _nimbusKfSetInterp(param, kt, interp); if (r.ok) ops++; else failed.push(r.error); }
                want.push({ t: seqT, v: Number(pts[i].speed) });
            } catch (ke) { failed.push("point at " + seqT + ": " + ke.message); }
        }
        var keys = _nimbusKfKeys(c.clip, param, base), verified = failed.length === 0, tol = 0.5 / _nimbusKfFps(c.seq);
        for (i = 0; i < want.length; i++) {
            var hit = null;
            for (var k = 0; k < keys.length; k++) if (Math.abs(keys[k].t - want[i].t) <= tol) { hit = keys[k]; break; }
            if (!hit || !_nimbusKfClose(_nimbusKfValueAt(param, hit.time), want[i].v)) verified = false;
        }
        var again = _nimbusKfClip("video", trackIndex, clipIndex);
        var lenAfter = again.error ? lenBefore : _nimbusSecs(again.clip.end) - _nimbusSecs(again.clip.start);
        return _ok({ available: true, keys: _nimbusKfRows(c.clip, param, base), failed: failed, verified: verified, ops: ops,
            lengthBefore: lenBefore, lengthAfter: lenAfter });
    } catch (e) { return _err("nimbusKeyframesRemap failed: " + e.message); }
}

// ------------------------------------------------------------------ motion blur (Transform effect shutter angle)

// angle 0..360. Adds the Transform effect when the clip has none. Motion blur only applies to what is animated on
// Transform itself (not on Motion), so the caller should tell the user.
function nimbusKeyframesShutter(trackIndex, clipIndex, angle) {
    try {
        var c = _nimbusKfClip("video", trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var a = Number(angle);
        if (isNaN(a) || a < 0 || a > 360) return _err("Shutter angle must be between 0 and 360 degrees");
        var ens = _nimbusKfEnsureTransform(c);
        if (ens.error) return _err(ens.error);
        c = _nimbusKfClip("video", trackIndex, clipIndex);
        var comp = _nimbusKfComponent(c.clip, "transform", "video");
        var shutter = _nimbusKfParam(comp, "shutter angle");
        if (!shutter) return _err("Transform has no Shutter Angle here (it has: " + _nimbusKfParamNames(comp).join(", ") + ")");
        var useComp = _nimbusKfParam(comp, "use composition's shutter angle"), ops = 0, notes = [];
        if (useComp) { try { useComp.setValue(false, true); ops++; } catch (ue) { notes.push("could not untick Use Composition's Shutter Angle"); } }
        shutter.setValue(a, true); ops++;
        var back = Number(_nimbusTry(function () { return shutter.getValue(); }, -1));
        var verified = Math.abs(back - a) < 0.5;
        if (useComp) { var u = _nimbusTry(function () { return useComp.getValue(); }, null); if (u === true) { verified = false; notes.push("Use Composition's Shutter Angle is still on"); } }
        return _ok({ angle: back, requested: a, createdTransform: !!ens.created, verified: verified, notes: notes, ops: ops + (ens.created ? 1 : 0),
            animatedOnTransform: _nimbusKfTransformAnimated(comp) });
    } catch (e) { return _err("nimbusKeyframesShutter failed: " + e.message); }
}

function _nimbusKfTransformAnimated(comp) {
    for (var i = 0; i < comp.properties.numItems; i++) {
        if (_nimbusTry(function () { return comp.properties[i].isTimeVarying(); }, false)) return true;
    }
    return false;
}
