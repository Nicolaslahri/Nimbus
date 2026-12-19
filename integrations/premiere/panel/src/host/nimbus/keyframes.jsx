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

// Interpolation codes for setInterpolationTypeAtKey. Adobe docs: 0 Linear, 4 Hold, 5 Bezier, 6 Time; 1, 2 and 3 are obsolete
// and must never be written. The table is read from the capability cache (_nimbusCap("interp_codes")) with these defaults.
// Unknown mode names are an error, never a guess. "Ease" and "smooth" are not modes: they are sampled curves (nimbusKeyframesEase).
var _NIMBUS_KF_DEFAULT_CODES = { "linear": 0, "hold": 4, "bezier": 5, "time": 6 };
var NIMBUS_KF_EASE_KEYS = 16;   // an eased move is at most this many keys, both ends included

// ------------------------------------------------------------------ helpers

function _nimbusKfIsArr(x) {
    return Object.prototype.toString.call(x) === "[object Array]";
}

// A capability from the P01 table, or null when the table is not there or has no answer.
function _nimbusKfCap(key) {
    try {
        if (typeof _nimbusCap === "function") {
            var v = _nimbusCap(key);
            return (v === undefined) ? null : v;
        }
    } catch (e) { /* no capability table */ }
    return null;
}

// {linear, hold, bezier, time} -> code. Cached values win unless they are an obsolete code (1..3) or not a number.
function _nimbusKfCodes() {
    var out = {}, k, c = _nimbusKfCap("interp_codes");
    for (k in _NIMBUS_KF_DEFAULT_CODES) if (_NIMBUS_KF_DEFAULT_CODES.hasOwnProperty(k)) out[k] = _NIMBUS_KF_DEFAULT_CODES[k];
    if (typeof c === "string") { try { c = JSON.parse(c); } catch (pe) { c = null; } }
    if (c && typeof c === "object") {
        for (k in _NIMBUS_KF_DEFAULT_CODES) {
            if (!_NIMBUS_KF_DEFAULT_CODES.hasOwnProperty(k) || c[k] === undefined || c[k] === null) continue;
            var n = Number(c[k]);
            if (!isNaN(n) && n >= 0 && !(n >= 1 && n <= 3)) out[k] = n;
        }
    }
    return out;
}

// {code} for a mode name, or {error}.
function _nimbusKfCodeFor(mode) {
    var codes = _nimbusKfCodes(), m = _nimbusKfNorm(mode);
    if (codes.hasOwnProperty(m)) return { code: codes[m], mode: m };
    return { error: "Unknown interpolation \"" + mode + "\" (use linear, hold, bezier or time)" };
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
// handles: Premiere keeps its default Bezier handles; handle influence is not scriptable (UNVERIFIED on every build).
function _nimbusKfSetInterp(param, time, mode) {
    var cf = _nimbusKfCodeFor(mode);
    if (cf.error) return { ok: false, error: cf.error };
    try { param.setInterpolationTypeAtKey(time, cf.code, true); }
    catch (e) { return { ok: false, error: "Premiere refused interpolation: " + e.message }; }
    var verified = null;
    try { if (param.getInterpolationTypeAtKey) verified = (Number(param.getInterpolationTypeAtKey(time)) === cf.code); } catch (e3) { verified = null; }
    return { ok: true, verified: verified };
}

// Which time base this parameter's keys are in. Keys written by Nimbus can be media time (clip in-point + offset, the
// default) or clip time (0 = clip start); pick the one that puts every key inside the clip. "media" when it cannot tell.
function _nimbusKfBaseFor(clip, param) {
    var raw = _nimbusTry(function () { return param.getKeys(); }, null);
    if (!raw || !raw.length) return "media";
    var start = _nimbusSecs(clip.start), end = _nimbusSecs(clip.end), bases = ["media", "clip", "sequence"];
    for (var b = 0; b < bases.length; b++) {
        var all = true;
        for (var i = 0; i < raw.length; i++) {
            var t = _nimbusKfToSeq(clip, _nimbusSecs(raw[i]), bases[b]);
            if (t < start - 0.05 || t > end + 0.05) { all = false; break; }
        }
        if (all) return bases[b];
    }
    return "media";
}

function _nimbusKfSecList(param) {
    var raw = _nimbusTry(function () { return param.getKeys(); }, null), out = [];
    for (var i = 0; raw && i < raw.length; i++) out.push(_nimbusSecs(raw[i]));
    return out;
}

function _nimbusKfNear(list, s, tol) {
    for (var i = 0; i < list.length; i++) if (Math.abs(list[i] - s) <= tol) return true;
    return false;
}

// Remove keys that were not there before and are not wanted (turning keyframes on can leave a key of its own; a failed
// attempt can leave keys at the wrong time).
function _nimbusKfRemoveStray(param, before, wantedSecs, tol) {
    var raw = _nimbusTry(function () { return param.getKeys(); }, null), n = 0;
    for (var i = 0; raw && i < raw.length; i++) {
        var s = _nimbusSecs(raw[i]);
        if (_nimbusKfNear(before, s, tol) || _nimbusKfNear(wantedSecs, s, tol)) continue;
        try { param.removeKey(raw[i]); n++; } catch (e) { /* leave it */ }
    }
    return n;
}

// One attempt at writing items [{t: sequence seconds, v}] in a given order and time base. order "tv_first" =
// setTimeVarying(true), addKey, setValueAtKey (what zoom.jsx does); "add_first" = addKey first, then setTimeVarying(true),
// re-add whatever got dropped, setValueAtKey. Returns {wanted, errs}.
function _nimbusKfAttempt(c, param, items, base, order, fresh) {
    var wanted = [], errs = [], i, p, ops = 0;
    for (i = 0; i < items.length; i++) {
        p = _nimbusKfToParam(c.clip, items[i].t, base);
        wanted.push({ t: items[i].t, p: p, kt: _secondsToTime(p), v: items[i].v });
    }
    // ops counts every call that can add a Premiere undo step (it is what "undo" later steps back over)
    try {
        var have0 = _nimbusKfSecList(param);
        if (order === "tv_first") {
            if (!param.isTimeVarying()) { param.setTimeVarying(true); ops++; }
            for (i = 0; i < wanted.length; i++) {
                if (_nimbusKfNear(have0, wanted[i].p, 0.002)) continue;     // a key is already there: adding again can throw
                try { param.addKey(wanted[i].kt); ops++; } catch (ae) { errs.push("add at " + wanted[i].t + ": " + ae.message); }
            }
        } else {
            // a failed earlier attempt left keyframing on with no keys: switch it off so add-first starts from a plain value
            if (fresh && param.isTimeVarying()) { try { param.setTimeVarying(false); ops++; } catch (fe) { /* carry on */ } }
            for (i = 0; i < wanted.length; i++) {
                if (_nimbusKfNear(have0, wanted[i].p, 0.002)) continue;
                try { param.addKey(wanted[i].kt); ops++; } catch (ae2) { /* keyframing may need to be on first */ }
            }
            if (!param.isTimeVarying()) { param.setTimeVarying(true); ops++; }
            var have = _nimbusKfSecList(param);
            for (i = 0; i < wanted.length; i++) {
                if (_nimbusKfNear(have, wanted[i].p, 0.002)) continue;
                try { param.addKey(wanted[i].kt); ops++; } catch (ae3) { errs.push("add at " + wanted[i].t + ": " + ae3.message); }
            }
        }
        for (i = 0; i < wanted.length; i++) {
            if (wanted[i].v === null || wanted[i].v === undefined) continue;
            try { param.setValueAtKey(wanted[i].kt, wanted[i].v, true); ops++; } catch (se) { errs.push("value at " + wanted[i].t + ": " + se.message); }
        }
    } catch (e) { errs.push(e.message); }
    return { wanted: wanted, errs: errs, ops: ops };
}

// Compare what Premiere holds with what was asked: {missing, badValue, keys (sequence-time rows for wanted keys)}.
function _nimbusKfCheck(c, param, wanted, base, tolSec) {
    var keys = _nimbusKfKeys(c.clip, param, base), missing = 0, bad = 0, rows = [];
    for (var i = 0; i < wanted.length; i++) {
        var found = null;
        for (var k = 0; k < keys.length; k++) if (Math.abs(keys[k].t - wanted[i].t) <= tolSec) { found = keys[k]; break; }
        if (!found) { missing++; continue; }
        rows.push({ wanted: wanted[i], key: found });
        if (wanted[i].v !== null && wanted[i].v !== undefined && !_nimbusKfClose(_nimbusKfValueAt(param, found.time), wanted[i].v)) bad++;
    }
    return { missing: missing, badValue: bad, rows: rows };
}

// Write keys and prove they are there. Tries setTimeVarying-first then add-first (the order named by the capability
// "time_varying_first" goes first), and the requested time base then the other one (clip-time vs media-time matters for
// generated media: adjustment layers and titles have a one-hour in-point). Whatever works is reported:
// {ok, order, timeBase, tried, errs, rows, interpErrs, interpVerified}. Existing keys are never removed.
// UNVERIFIED on a real Premiere: that both orders exist as distinct behaviors; the smoke check records which one works.
function _nimbusKfWriteKeys(c, param, items, base, interpMode, fps) {
    var tol = Math.min(0.5 / (fps > 0 ? fps : 30), 0.02), before = _nimbusKfSecList(param), tried = [], i, b, o;
    var orders = (_nimbusKfCap("time_varying_first") === false) ? ["add_first", "tv_first"] : ["tv_first", "add_first"];
    var bases = [base], inPt = _nimbusSecs(c.clip.inPoint);
    if (base !== "sequence" && Math.abs(inPt) > 1e-6) bases.push(base === "media" ? "clip" : "media");
    var last = null, ops = 0;
    for (b = 0; b < bases.length; b++) {
        for (o = 0; o < orders.length; o++) {
            var at = _nimbusKfAttempt(c, param, items, bases[b], orders[o], before.length === 0);
            var wantedSecs = [];
            ops += at.ops;
            for (i = 0; i < at.wanted.length; i++) wantedSecs.push(at.wanted[i].p);
            ops += _nimbusKfRemoveStray(param, before, wantedSecs, 0.002);
            var chk = _nimbusKfCheck(c, param, at.wanted, bases[b], tol);
            tried.push({ order: orders[o], timeBase: bases[b], missing: chk.missing, badValue: chk.badValue, errors: at.errs.length });
            last = { at: at, chk: chk, order: orders[o], base: bases[b] };
            if (chk.missing === 0 && chk.badValue === 0 && at.errs.length === 0) { b = bases.length; break; }
            if (chk.missing > 0) {
                // wrong place or dropped: remove what this attempt left so the next one starts from the same keys
                ops += _nimbusKfRemoveStray(param, before, [], 0.002);
            }
        }
    }
    var ok = last.chk.missing === 0 && last.chk.badValue === 0 && last.at.errs.length === 0;
    var interpErrs = [], interpVerified = true;
    if (ok && interpMode) {
        for (i = 0; i < last.chk.rows.length; i++) {
            var r = _nimbusKfSetInterp(param, last.chk.rows[i].key.time, interpMode);
            if (!r.ok) { interpErrs.push(r.error); continue; }
            ops++;
            if (r.verified === false) interpVerified = false;
            else if (r.verified === null && interpVerified === true) interpVerified = null;
        }
    }
    return { ok: ok, order: last.order, timeBase: last.base, tried: tried, errs: last.at.errs, rows: last.chk.rows,
        missing: last.chk.missing, badValue: last.chk.badValue, interpErrs: interpErrs, interpVerified: interpVerified, ops: ops };
}

// Read-back is not proof on Premiere 26.2+ (keys can exist in the script model and not show). true only when the
// capability probe has shown a read-back that matches the Effect Controls; null otherwise.
function _nimbusKfProof() {
    return _nimbusKfCap("keys_readback") === true ? true : null;
}

// Cubic ease curves, progress 0..1 -> eased progress 0..1. in = slow start (cubic in), out = slow end (cubic out),
// in_out = slow both ends (cubic in-out, what zoom.jsx / zoom.py use), smooth = sine in-out (a softer, more even in-out than the cubic: lower peak speed).
function _nimbusKfEase(style, x) {
    if (x <= 0) return 0;
    if (x >= 1) return 1;
    if (style === "in") return x * x * x;
    if (style === "out") { var u = 1 - x; return 1 - u * u * u; }
    if (style === "smooth") return 0.5 - 0.5 * Math.cos(Math.PI * x);
    if (x < 0.5) return 4 * x * x * x;
    var w = -2 * x + 2;
    return 1 - (w * w * w) / 2;
}

// The keys strictly between two key times (sequence seconds), on whole frames, at most NIMBUS_KF_EASE_KEYS in the run
// counting both ends: [{t, e}] with e = eased progress. Fewer than 2 frames apart = none.
function _nimbusKfSamples(t0, t1, fps, style) {
    var out = [], frames = Math.round((t1 - t0) * fps);
    if (!(t1 > t0) || frames < 2) return out;
    var n = Math.min(NIMBUS_KF_EASE_KEYS - 1, frames), lastT = t0;
    for (var i = 1; i < n; i++) {
        var ft = Math.round((t0 + (t1 - t0) * i / n) * fps) / fps;
        if (ft <= lastT + 1e-6 || ft >= t1 - 1e-6) continue;
        out.push({ t: ft, e: _nimbusKfEase(style, (ft - t0) / (t1 - t0)) });
        lastT = ft;
    }
    return out;
}

// v0 + (v1 - v0) * e for numbers and number arrays; null when the value is not numeric.
function _nimbusKfLerp(v0, v1, e) {
    var i, out;
    if (_nimbusKfIsArr(v0) || (v0 && typeof v0 === "object" && v0.length !== undefined)) {
        if (!v1 || v1.length !== v0.length) return null;
        out = [];
        for (i = 0; i < v0.length; i++) {
            var a = Number(v0[i]), b = Number(v1[i]);
            if (isNaN(a) || isNaN(b)) return null;
            out.push(a + (b - a) * e);
        }
        return out;
    }
    if (typeof v0 === "boolean" || typeof v1 === "boolean" || v0 === null || v1 === null) return null;
    var x = Number(v0), y = Number(v1);
    if (isNaN(x) || isNaN(y)) return null;
    return x + (y - x) * e;
}

function _nimbusKfSameVal(a, b) { return _nimbusKfClose(a, b); }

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
                var keys = _nimbusKfRows(c.clip, animated[i].param, _nimbusKfBaseFor(c.clip, animated[i].param));
                rows.push({ component: animated[i].compName, property: animated[i].paramName, keyCount: keys.length, keys: keys });
            }
            return _ok({ clip: String(c.clip.name), start: _nimbusSecs(c.clip.start), end: _nimbusSecs(c.clip.end), animated: rows });
        }
        var f = _nimbusKfFind(c.clip, prop, c.trackType);
        if (f.error) return _err(f.error);
        var val = _nimbusTry(function () { return f.param.getValue(); }, null);
        return _ok({ clip: String(c.clip.name), start: _nimbusSecs(c.clip.start), end: _nimbusSecs(c.clip.end),
            component: f.compName, property: f.paramName, animated: !!_nimbusTry(function () { return f.param.isTimeVarying(); }, false),
            value: val, keys: _nimbusKfRows(c.clip, f.param, _nimbusKfBaseFor(c.clip, f.param)) });
    } catch (e) { return _err("nimbusKeyframesInspect failed: " + e.message); }
}

// ------------------------------------------------------------------ set

// Add keyframes. keysJson = [{time: sequence seconds, value: number | [x,y] | {mul}|{add}|{dx,dy} | null (keep current)}].
// interp (optional): linear | hold | bezier | time, applied to the added keys (bezier = Premiere's default handles).
// Writes through _nimbusKfWriteKeys: tries the capability's preferred call order, then the other, and the other time base,
// and reports which worked (order, timeBase). readbackProof is null unless the capability table says read-back is proof.
function nimbusKeyframesSet(trackType, trackIndex, clipIndex, prop, keysJson, interp, timeBase) {
    try {
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var base = timeBase || "media", specs;
        if (interp) { var cf = _nimbusKfCodeFor(interp); if (cf.error) return _err(cf.error); }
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
        var baseVal = _nimbusTry(function () { return f.param.getValue(); }, null), i;
        for (i = 0; i < specs.length; i++) {
            var tt = Number(specs[i].time);
            if (isNaN(tt) || tt < start - 0.001 || tt > end + 0.001) return _err("Keyframe time " + specs[i].time + " s is outside the clip (" + start + " to " + end + " s)");
        }
        var items = [];
        for (i = 0; i < specs.length; i++) {
            items.push({ t: Math.min(Math.max(Number(specs[i].time), start), Math.max(start, end - 1 / fps)), v: _nimbusKfResolve(specs[i].value, baseVal, c.seq) });
        }
        var w = _nimbusKfWriteKeys(c, f.param, items, base, interp || "", fps);
        var failed = w.errs.concat(w.interpErrs);
        if (w.missing > 0) failed.push(w.missing + " keyframe(s) did not appear after trying both call orders and both time bases");
        if (w.badValue > 0) failed.push(w.badValue + " keyframe value(s) did not read back");
        var verified = w.ok && w.interpErrs.length === 0 && w.interpVerified !== false;
        var useBase = w.timeBase;
        return _ok({ component: f.compName, property: f.paramName, added: w.rows.length, failed: failed, verified: verified,
            ops: w.ops, timeBase: useBase, order: w.order, tried: w.tried,
            interpVerified: interp ? w.interpVerified : null, readbackProof: _nimbusKfProof(), keys: _nimbusKfRows(c.clip, f.param, useBase) });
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

// mode: linear | hold | bezier | time (codes from the capability table; bezier = Premiere's default handles). prop: a property or "all" (everything animated).
// side: both | in (every key except the first, where motion arrives) | out (every key except the last, where motion leaves).
// fromSec/toSec: sequence seconds, -1 = open ended.
function nimbusKeyframesInterp(trackType, trackIndex, clipIndex, prop, mode, side, fromSec, toSec) {
    try {
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var cf = _nimbusKfCodeFor(mode);
        if (cf.error) return _err(cf.error);
        var l = _nimbusKfList(c.clip, prop, c.trackType);
        if (l.error) return _err(l.error);
        var results = [], total = 0, ops = 0, allOk = true, anyUnknown = false;
        for (var n = 0; n < l.list.length; n++) {
            var item = l.list[n];
            var keys = _nimbusKfKeys(c.clip, item.param, _nimbusKfBaseFor(c.clip, item.param)), sel = [], i;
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
        return _ok({ mode: cf.mode, code: cf.code, side: side || "both", applied: total, properties: results, ops: ops,
            verified: allOk ? (anyUnknown ? null : true) : false, readbackProof: _nimbusKfProof() });
    } catch (e) { return _err("nimbusKeyframesInterp failed: " + e.message); }
}

// ------------------------------------------------------------------ ease (sampled curves)

// Ease the moves between existing keyframes by sampling the curve into linear keys, so the motion is a true ease whatever
// Premiere does with Bezier handles (their influence is not scriptable). style: in (slow start) | out (slow end) |
// in_out | smooth. Each pair of neighbouring keys inside [fromSec, toSec] (sequence seconds, -1 = open) becomes up to
// NIMBUS_KF_EASE_KEYS keys on whole frames; the first and last key of every pair stay exactly where and what they were.
// Every key of the eased run is set to linear. Easing an already eased run eases each small piece again: ease once.
// prop: a property or "all". Non-numeric properties (checkboxes, colors) are skipped and listed.
function nimbusKeyframesEase(trackType, trackIndex, clipIndex, prop, style, fromSec, toSec) {
    try {
        var st = _nimbusKfNorm(style).replace(/[ -]/g, "_");
        if (st === "ease" || st === "easy_ease" || st === "both") st = "in_out";
        if (st !== "in" && st !== "out" && st !== "in_out" && st !== "smooth") return _err("Unknown ease \"" + style + "\" (use in, out, in_out or smooth)");
        var lin = _nimbusKfCodeFor("linear");
        var c = _nimbusKfClip(trackType, trackIndex, clipIndex);
        if (c.error) return _err(c.error);
        var l = _nimbusKfList(c.clip, prop, c.trackType);
        if (l.error) return _err(l.error);
        var fps = _nimbusKfFps(c.seq), results = [], added = 0, ops = 0, allOk = true, unknownInterp = false, order = null, timeBase = null;
        for (var n = 0; n < l.list.length; n++) {
            var item = l.list[n], p = item.param, base = _nimbusKfBaseFor(c.clip, p);
            var keys = _nimbusKfKeys(c.clip, p, base), i, j;
            var row = { component: item.compName, property: item.paramName, segments: 0, added: 0, skipped: "", errors: [] };
            var vals = [];
            for (i = 0; i < keys.length; i++) vals.push(_nimbusKfValueAt(p, keys[i].time));
            var items = [], runKeys = [];
            for (i = 0; i + 1 < keys.length; i++) {
                if (!(_nimbusKfInRange(keys[i].t, fromSec, toSec) && _nimbusKfInRange(keys[i + 1].t, fromSec, toSec))) continue;
                var smp = _nimbusKfSamples(keys[i].t, keys[i + 1].t, fps, st), seg = 0;
                if (_nimbusKfLerp(vals[i], vals[i + 1], 0.5) === null) { row.skipped = "values are not numbers"; continue; }
                if (_nimbusKfSameVal(vals[i], vals[i + 1])) { row.skipped = "values do not change"; continue; }
                runKeys.push(keys[i]); runKeys.push(keys[i + 1]);
                for (j = 0; j < smp.length; j++) { items.push({ t: smp[j].t, v: _nimbusKfLerp(vals[i], vals[i + 1], smp[j].e) }); seg++; }
                row.segments++;
            }
            if (items.length) {
                var w = _nimbusKfWriteKeys(c, p, items, base, "linear", fps);
                ops += w.ops;
                if (!w.ok || w.interpErrs.length || w.interpVerified === false) allOk = false;
                if (w.interpVerified === null) unknownInterp = true;
                if (w.missing > 0) row.errors.push(w.missing + " sampled key(s) did not appear");
                if (w.badValue > 0) row.errors.push(w.badValue + " sampled value(s) did not read back");
                for (j = 0; j < w.errs.length; j++) row.errors.push(w.errs[j]);
                for (j = 0; j < w.interpErrs.length; j++) row.errors.push(w.interpErrs[j]);
                row.added = w.rows.length;
                added += w.rows.length;
                order = w.order; timeBase = w.timeBase;
            }
            // the keys the moves start and end on leave linear too, so no Bezier handle softens the sampled curve
            for (i = 0; i < runKeys.length; i++) {
                var rk = _nimbusKfKeys(c.clip, p, timeBase || base), hit = null;
                for (j = 0; j < rk.length; j++) if (Math.abs(rk[j].t - runKeys[i].t) < 0.0005) { hit = rk[j]; break; }
                if (hit) { var ri = _nimbusKfSetInterp(p, hit.time, "linear"); if (!ri.ok) row.errors.push(ri.error); else ops++; }
            }
            if (row.errors.length) allOk = false;
            row.keys = _nimbusKfRows(c.clip, p, timeBase || base).length;
            results.push(row);
        }
        if (!results.length) return _err("Nothing is animated on this clip");
        return _ok({ style: st, added: added, properties: results, ops: ops, verified: allOk ? (unknownInterp ? null : true) : false,
            order: order, timeBase: timeBase, readbackProof: _nimbusKfProof(), linearCode: lin.code });
    } catch (e) { return _err("nimbusKeyframesEase failed: " + e.message); }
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
        var cleared = [], removedTotal = 0, ops = 0, allOk = true;
        for (var n = 0; n < l.list.length; n++) {
            var item = l.list[n], p = item.param, base = _nimbusKfBaseFor(c.clip, p);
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
        if (interp) { var cf = _nimbusKfCodeFor(interp); if (cf.error) return _err(cf.error); }
        var items = [];
        for (i = 0; i < pts.length; i++) items.push({ t: Math.min(Math.max(Number(pts[i].time), start), Math.max(start, end - 1 / _nimbusKfFps(c.seq))), v: Number(pts[i].speed) });
        var w = _nimbusKfWriteKeys(c, param, items, base, interp || "", _nimbusKfFps(c.seq));
        ops += w.ops;
        var failed = w.errs.concat(w.interpErrs);
        if (w.missing > 0) failed.push(w.missing + " speed key(s) did not appear");
        if (w.badValue > 0) failed.push(w.badValue + " speed value(s) did not read back");
        var verified = w.ok && w.interpErrs.length === 0 && w.interpVerified !== false;
        base = w.timeBase;
        var again = _nimbusKfClip("video", trackIndex, clipIndex);
        var lenAfter = again.error ? lenBefore : _nimbusSecs(again.clip.end) - _nimbusSecs(again.clip.start);
        return _ok({ available: true, keys: _nimbusKfRows(c.clip, param, base), failed: failed, verified: verified, ops: ops,
            order: w.order, timeBase: base, readbackProof: _nimbusKfProof(), lengthBefore: lenBefore, lengthAfter: lenAfter });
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
