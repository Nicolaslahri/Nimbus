// [A04] Easing and A-to-B animation for After Effects. ES3 only (no let/const/arrows/forEach/indexOf, no .in / .class
// property access: use ["in"]). Every mutation runs inside _aeGroup (one undo entry per call).
//
// Host functions (each takes the spec as a JSON string, or an object, or {specJson: "..."}):
//   aeEaseKeys(spec)     ease selected keys / all keys of given properties. Sides come from ae/easing.py:
//                        {"in": {influence, ratio}|null, "out": ..., "interp": "bezier"|"linear"|"hold"}
//   aeAnimate(spec)      write A and B (plus generated overshoot/bounce keys) with setValueAtTime, then ease
//   aeKeysShift/Scale/Reverse/Delete(spec)
//   aeKeysRead(spec)     read keys back: values, interpolation, ease (smoke checks use it)
//   aeAnSmokeSolid()     add a scratch solid to the active comp (smoke checks)
// A spec's "targets" are [{layer: 1-based index, path: [matchNames] | null}]; no targets = comp.selectedProperties.
//
// VERIFY ON LAPTOP (every call below that the docs describe but nobody has run against 2026):
//   setInterpolationTypeAtKey(k, in, out) before setTemporalEaseAtKey(k, inArr, outArr) with BOTH arrays,
//   ease array length 1 on spatial props (position/anchor) and 2/3 on scale, setTemporalContinuousAtKey(false) /
//   setTemporalAutoBezierAtKey(false) / setRovingAtKey(false) accepted on any key, Property.selectedKeys,
//   setSpatialTangentsAtKey on re-created keys, nearestKeyIndex(t) right after setValueAtTime(t),
//   sourceRectAtTime for the "offscreen" value form. Each failing optional call is reported in `warnings`.

function _aeAnIsArr(v) {
    return Object.prototype.toString.call(v) === "[object Array]";
}

function _aeAnSpec(a, key) {
    var o = a;
    if (o && typeof o === "object" && !_aeAnIsArr(o) && o[key] !== undefined) { o = o[key]; }
    if (typeof o === "string") { o = o ? JSON.parse(o) : {}; }
    return (o && typeof o === "object") ? o : {};
}

function _aeAnFrameDur(comp) {
    var d = _aeTry(function () { return comp.frameDuration; }, 0);
    return d > 0 ? d : 1 / 30;
}

function _aeAnSnap(t, fd) {
    return Math.round(t / fd + 1e-9) * fd;
}

function _aeAnNum(v) {
    return typeof v === "number" && !isNaN(v);
}

function _aeAnInterpName(t) {
    if (t === KeyframeInterpolationType.LINEAR) { return "linear"; }
    if (t === KeyframeInterpolationType.HOLD) { return "hold"; }
    return "bezier";
}

function _aeAnInterpEnum(name) {
    if (name === "linear") { return KeyframeInterpolationType.LINEAR; }
    if (name === "hold") { return KeyframeInterpolationType.HOLD; }
    return KeyframeInterpolationType.BEZIER;
}

// ---------------------------------------------------------------- finding properties and keys

function _aeAnFind(layer, path) {
    var cur = layer, i;
    for (i = 0; i < path.length; i++) {
        cur = _aeTry(function () { return cur.property(path[i]); }, null);
        if (!cur) { break; }
    }
    if (cur) { return cur; }
    if (path.length === 1) {                                  // a bare matchName: look inside the Transform group
        var g = _aeTry(function () { return layer.property("ADBE Transform Group"); }, null);
        var p = g ? _aeTry(function () { return g.property(path[0]); }, null) : null;
        if (p) { return p; }
        g = _aeTry(function () { return layer.property("ADBE Audio Group"); }, null);
        return g ? _aeTry(function () { return g.property(path[0]); }, null) : null;
    }
    return null;
}

function _aeAnIsProp(p) {
    return _aeTry(function () { return p.propertyType === PropertyType.PROPERTY; }, false);
}

function _aeAnWalk(group, out, depth) {
    var n = _aeTry(function () { return group.numProperties; }, 0), i;
    for (i = 1; i <= n; i++) {
        var p = _aeTry(function () { return group.property(i); }, null);
        if (!p) { continue; }
        if (_aeAnIsProp(p)) {
            if (p.numKeys > 0) { out.push(p); }
        } else if (depth < 8) {
            _aeAnWalk(p, out, depth + 1);
        }
    }
}

function _aeAnSortNum(a) {
    a.sort(function (x, y) { return x - y; });
    return a;
}

function _aeAnAllKeys(prop) {
    var r = [], k;
    for (k = 1; k <= prop.numKeys; k++) { r.push(k); }
    return r;
}

// -> [{layer: Layer, layerIndex, prop: Property, keys: [indices]}]. strict: no selected keys means no keys (delete).
function _aeAnTargets(comp, spec, strict, warn) {
    var out = [], i, j, explicit = false;
    var tl = spec.targets;
    if (tl && tl.length) {
        explicit = true;
        for (i = 0; i < tl.length; i++) {
            var layer = _aeTry(function () { return comp.layer(tl[i].layer); }, null);
            if (!layer) { warn.push("no layer " + tl[i].layer); continue; }
            if (tl[i].path && tl[i].path.length) {
                var p = _aeAnFind(layer, tl[i].path);
                if (!p) { warn.push("layer " + tl[i].layer + " has no property " + tl[i].path.join("/")); continue; }
                if (p.numKeys > 0) { out.push({layer: layer, layerIndex: tl[i].layer, prop: p, keys: null}); }
                else { warn.push("layer " + tl[i].layer + " " + p.name + " has no keyframes"); }
            } else {
                var found = [];
                _aeAnWalk(layer, found, 0);
                for (j = 0; j < found.length; j++) { out.push({layer: layer, layerIndex: tl[i].layer, prop: found[j], keys: null}); }
            }
        }
    } else {
        var sp = _aeTry(function () { return comp.selectedProperties; }, null);
        if (sp) {
            for (i = 0; i < sp.length; i++) {
                var q = sp[i];
                if (!_aeAnIsProp(q) || !(q.numKeys > 0)) { continue; }
                var lay = _aeTry(function () { return q.propertyGroup(q.propertyDepth); }, null);
                out.push({layer: lay, layerIndex: lay ? lay.index : 0, prop: q, keys: null});
            }
        }
    }
    var want = spec.keys;
    var res = [];
    for (i = 0; i < out.length; i++) {
        var pr = out[i].prop, ks = [];
        if (_aeAnIsArr(want)) {
            for (j = 0; j < want.length; j++) { if (want[j] >= 1 && want[j] <= pr.numKeys) { ks.push(want[j]); } }
        } else if (want === "all") {
            ks = _aeAnAllKeys(pr);
        } else {
            var sel = _aeTry(function () { return pr.selectedKeys; }, null);
            if (sel && sel.length) { for (j = 0; j < sel.length; j++) { ks.push(sel[j]); } }
            else if (explicit || !strict) { ks = _aeAnAllKeys(pr); }
        }
        _aeAnSortNum(ks);
        if (ks.length) { out[i].keys = ks; res.push(out[i]); }
    }
    return res;
}

// ---------------------------------------------------------------- ease read / write

function _aeAnReadEaseSide(arr) {
    var r = [], i;
    for (i = 0; i < arr.length; i++) { r.push({speed: arr[i].speed, influence: arr[i].influence}); }
    return r;
}

function _aeAnReadKey(prop, k) {
    return {
        index: k,
        time: prop.keyTime(k),
        value: _aeTry(function () { return prop.keyValue(k); }, null),
        inInterp: _aeAnInterpName(prop.keyInInterpolationType(k)),
        outInterp: _aeAnInterpName(prop.keyOutInterpolationType(k)),
        "in": _aeTry(function () { return _aeAnReadEaseSide(prop.keyInTemporalEase(k)); }, null),
        out: _aeTry(function () { return _aeAnReadEaseSide(prop.keyOutTemporalEase(k)); }, null)
    };
}

function _aeAnAvg(va, vb, dt, n, spatial) {
    var a = _aeAnIsArr(va) ? va : [va], b = _aeAnIsArr(vb) ? vb : [vb], out = [], i;
    if (!(dt > 0)) {
        for (i = 0; i < (spatial ? 1 : n); i++) { out.push(0); }
        return out;
    }
    if (spatial) {
        var s = 0, d;
        for (i = 0; i < a.length; i++) { d = (b[i] === undefined ? a[i] : b[i]) - a[i]; s += d * d; }
        return [Math.sqrt(s) / dt];
    }
    for (i = 0; i < n; i++) {
        var x = a[i], y = (b[i] === undefined ? x : b[i]);
        out.push(_aeAnNum(x) && _aeAnNum(y) ? (y - x) / dt : 0);
    }
    return out;
}

// average speed of the segment on one side of key k: which "in" = (k-1, k), "out" = (k, k+1). 0 when there is none.
function _aeAnSegAvg(prop, k, which, n, spatial) {
    var k1 = which === "in" ? k - 1 : k, k2 = which === "in" ? k : k + 1;
    var i, zero = [];
    if (k1 < 1 || k2 > prop.numKeys) {
        for (i = 0; i < (spatial ? 1 : n); i++) { zero.push(0); }
        return zero;
    }
    return _aeAnAvg(prop.keyValue(k1), prop.keyValue(k2), prop.keyTime(k2) - prop.keyTime(k1), n, spatial);
}

function _aeAnClampInf(x) {
    return Math.min(100, Math.max(0.1, x));
}

function _aeAnMakeEase(side, avg, n) {
    var r = [], i;
    for (i = 0; i < n; i++) {
        var av = avg.length ? (avg[i] !== undefined ? avg[i] : avg[avg.length - 1]) : 0;
        r.push(new KeyframeEase((side.ratio * av) || 0, _aeAnClampInf(side.influence)));   // || 0: no -0
    }
    return r;
}

function _aeAnSameEase(want, got) {
    var i;
    if (!got || want.length !== got.length) { return false; }
    for (i = 0; i < want.length; i++) {
        if (Math.abs(want[i].influence - got[i].influence) > 0.06) { return false; }
        var tol = Math.max(0.01, 0.005 * Math.abs(want[i].speed));
        if (Math.abs(want[i].speed - got[i].speed) > tol) { return false; }
    }
    return true;
}

// Apply one key's interpolation and ease. spec: {interp, "in": side|null, out: side|null, continuous, autoBezier, roving}.
// Returns {ok, verified, key: readback}. Optional calls that fail are pushed to warn.
function _aeAnApplyKey(prop, k, spec, warn) {
    var interp = spec.interp || "bezier";
    var T, wantIn = null, wantOut = null, verified = true;
    var spatial0 = _aeTry(function () { return prop.isSpatial; }, false);
    if (interp === "linear" || interp === "hold") {
        T = _aeAnInterpEnum(interp);
        prop.setInterpolationTypeAtKey(k, T, T);
        var rb0 = _aeAnReadKey(prop, k);
        return {ok: true, verified: rb0.inInterp === interp && rb0.outInterp === interp, key: rb0};
    }
    var curIn = prop.keyInInterpolationType(k), curOut = prop.keyOutInterpolationType(k);
    var inT = spec["in"] ? KeyframeInterpolationType.BEZIER : curIn;
    var outT = spec.out ? KeyframeInterpolationType.BEZIER : curOut;
    if (!spec["in"] && !spec.out) { inT = KeyframeInterpolationType.BEZIER; outT = KeyframeInterpolationType.BEZIER; }
    prop.setInterpolationTypeAtKey(k, inT, outT);                       // BEZIER first, ease second
    if (spatial0 && spec.roving !== true) {
        try { prop.setRovingAtKey(k, false); } catch (e1) { /* first/last keys cannot rove: fine */ }
    }
    if (spec.continuous !== true) {
        try { prop.setTemporalContinuousAtKey(k, false); } catch (e2) { warn.push("continuous: " + e2); }
    }
    if (spec.autoBezier !== true) {
        try { prop.setTemporalAutoBezierAtKey(k, false); } catch (e3) { warn.push("autoBezier: " + e3); }
    }
    var curInE = prop.keyInTemporalEase(k), curOutE = prop.keyOutTemporalEase(k);
    var n = curInE.length;
    var dims = _aeTry(function () { var v = prop.keyValue(k); return _aeAnIsArr(v) ? v.length : 1; }, 1);
    var spatial = (n === 1 && dims > 1);
    var inE = curInE, outE = curOutE;
    if (spec["in"]) {
        inE = _aeAnMakeEase(spec["in"], _aeAnSegAvg(prop, k, "in", n, spatial), n);
        wantIn = inE;
    }
    if (spec.out) {
        outE = _aeAnMakeEase(spec.out, _aeAnSegAvg(prop, k, "out", n, spatial), n);
        wantOut = outE;
    }
    prop.setTemporalEaseAtKey(k, inE, outE);                 // ALWAYS both arrays: with outEase omitted AE may copy inEase to out
    if (spec.continuous === true) {
        try { prop.setTemporalContinuousAtKey(k, true); } catch (e4) { warn.push("continuous: " + e4); }
    }
    if (spec.autoBezier === true) {
        try { prop.setTemporalAutoBezierAtKey(k, true); } catch (e5) { warn.push("autoBezier: " + e5); }
    }
    var rb = _aeAnReadKey(prop, k);
    if (wantIn) { verified = verified && rb.inInterp === "bezier" && _aeAnSameEase(wantIn, rb["in"]); }
    if (wantOut) { verified = verified && rb.outInterp === "bezier" && _aeAnSameEase(wantOut, rb.out); }
    return {ok: true, verified: verified, key: rb};
}

function _aeAnPropLabel(t) {
    var nm = _aeTry(function () { return t.prop.name; }, "");
    return {layer: t.layerIndex, layerName: _aeTry(function () { return t.layer.name; }, ""), property: nm};
}

// ---------------------------------------------------------------- aeEaseKeys

function aeEaseKeys(specJson) {
    var spec = _aeAnSpec(specJson, "specJson");
    return _aeGroup("Nimbus: ease keys", function () {
        try {
            var comp = _aeComp(), warn = [], props = [], changed = 0, verified = true, failed = [];
            var targets = _aeAnTargets(comp, spec, false, warn);
            if (!targets.length) { return _aeErr("select keyframes (or name a layer and property) to ease"); }
            var i, j;
            for (i = 0; i < targets.length; i++) {
                var t = targets[i], rows = [];
                for (j = 0; j < t.keys.length; j++) {
                    try {
                        var r = _aeAnApplyKey(t.prop, t.keys[j], spec, warn);
                        rows.push(r.key);
                        changed++;
                        if (!r.verified) { verified = false; }
                    } catch (e) {
                        failed.push({layer: t.layerIndex, property: t.prop.name, key: t.keys[j], error: String(e)});
                    }
                }
                var lab = _aeAnPropLabel(t);
                lab.keys = rows;
                props.push(lab);
            }
            if (!changed) { return _aeErr("could not ease any key: " + (failed.length ? failed[0].error : "none found")); }
            return _aeOk({changed: changed, props: props, failed: failed, warnings: warn, verified: verified && !failed.length,
                          undoSteps: 1});
        } catch (e9) {
            return _aeErr(String(e9));
        }
    });
}

// ---------------------------------------------------------------- value forms for aeAnimate

function _aeAnFill(n, dims) {
    var r = [], i;
    for (i = 0; i < dims; i++) { r.push(n); }
    return r;
}

function _aeAnOffscreen(layer, comp, base, where) {
    var rect = _aeTry(function () { return layer.sourceRectAtTime(comp.time, false); }, null);
    var sc = _aeTry(function () { return layer.property("ADBE Transform Group").property("ADBE Scale").value; }, [100, 100]);
    var an = _aeTry(function () { return layer.property("ADBE Transform Group").property("ADBE Anchor Point").value; }, [0, 0]);
    var sx = Math.abs(sc[0]) / 100, sy = Math.abs(sc[1]) / 100;
    var out = [];
    var i;
    for (i = 0; i < base.length; i++) { out.push(base[i]); }
    if (!rect) { rect = {left: 0, top: 0, width: comp.width, height: comp.height}; }   // fallback: assume layer = comp size
    if (where === "left") { out[0] = -(rect.left + rect.width - an[0]) * sx; }
    else if (where === "right") { out[0] = comp.width - (rect.left - an[0]) * sx; }
    else if (where === "top") { out[1] = -(rect.top + rect.height - an[1]) * sy; }
    else { out[1] = comp.height - (rect.top - an[1]) * sy; }
    return out;
}

// form: number | array | {by} | {offset} | {mul} | {offscreen} | {orig, fallback}. base = value it is relative to.
function _aeAnVal(form, base, orig, ctx) {
    var isA = _aeAnIsArr(base), dims = isA ? base.length : 1, i, r;
    if (_aeAnNum(form)) { return isA ? _aeAnFill(form, dims) : form; }
    if (_aeAnIsArr(form)) {
        if (!isA) { return form[0]; }
        r = [];
        for (i = 0; i < dims; i++) { r.push(form[i] !== undefined ? form[i] : base[i]); }
        return r;
    }
    if (form && typeof form === "object") {
        var by = form.by !== undefined ? form.by : form.offset;
        if (by !== undefined) {
            if (!isA) { return base + (_aeAnIsArr(by) ? by[0] : by); }
            r = [];
            for (i = 0; i < dims; i++) { r.push(base[i] + (_aeAnIsArr(by) ? (by[i] || 0) : by)); }
            return r;
        }
        if (form.mul !== undefined) {
            if (!isA) { return base * form.mul; }
            r = [];
            for (i = 0; i < dims; i++) { r.push(base[i] * form.mul); }
            return r;
        }
        if (form.offscreen !== undefined) {
            if (!isA || dims < 2) { throw new Error("offscreen needs a position"); }
            return _aeAnOffscreen(ctx.layer, ctx.comp, base, form.offscreen);
        }
        if (form.orig !== undefined) {
            var ov = orig, nonzero = false;
            var oa = _aeAnIsArr(ov) ? ov : [ov];
            for (i = 0; i < oa.length; i++) { if (Math.abs(oa[i]) > 1e-6) { nonzero = true; } }
            if (nonzero) { return ov; }
            return _aeAnVal(form.orig, base, orig, ctx);
        }
    }
    throw new Error("cannot read value " + JSON.stringify(form));
}

function _aeAnMix(a, b, v) {
    var r = [], i;
    if (!_aeAnIsArr(a)) { return a + (b - a) * v; }
    for (i = 0; i < a.length; i++) { r.push(a[i] + (b[i] - a[i]) * v); }
    return r;
}

function _aeAnTimes(layer, comp, spec, fd, index) {
    var at = spec.at === undefined || spec.at === null ? "auto" : spec.at, ref, dur = spec.duration;
    var cin = layer.inPoint, cout = layer.outPoint;
    if (at === "in") { ref = cin; }
    else if (at === "out") { ref = (spec.align === "end") ? cout - fd : cout; }
    else if (at === "playhead") { ref = comp.time; }
    else if (_aeAnNum(at)) { ref = at; }
    else { ref = (comp.time >= cin && comp.time < cout) ? comp.time : cin; }
    var frames = Math.max(1, Math.round(dur / fd + 1e-9)), t0, t1;
    var off = (spec.stagger || 0) * index;
    if (spec.align === "end") { t1 = _aeAnSnap(ref + off, fd); t0 = t1 - frames * fd; }
    else { t0 = _aeAnSnap(ref + off, fd); t1 = t0 + frames * fd; }
    return [t0, t1];
}

// ---------------------------------------------------------------- aeAnimate

function aeAnimate(specJson) {
    var spec = _aeAnSpec(specJson, "specJson");
    return _aeGroup("Nimbus: animate", function () {
        try {
            var comp = _aeComp(), warn = [], out = [], failed = [], verified = true, fd = _aeAnFrameDur(comp);
            var tl = spec.targets || [];
            if (!tl.length) { return _aeErr("no layer or property to animate"); }
            if (!(spec.duration > 0)) { return _aeErr("give a duration"); }
            if (spec.from === undefined || spec.from === null) {
                if (spec.to === undefined || spec.to === null) { return _aeErr("say what to animate from or to"); }
            }
            var seq0 = spec.keys && spec.keys.length >= 2 ? spec.keys : [{frac: 0, v: 0, "in": null, out: null},
                                                                          {frac: 1, v: 1, "in": null, out: null}];
            var order = [], i, j, k;                       // distinct layers in order, for the stagger
            for (i = 0; i < tl.length; i++) {
                var seen = false;
                for (j = 0; j < order.length; j++) { if (order[j] === tl[i].layer) { seen = true; } }
                if (!seen) { order.push(tl[i].layer); }
            }
            var extra = {continuous: spec.continuous, autoBezier: spec.autoBezier, roving: spec.roving};
            for (i = 0; i < tl.length; i++) {
                var tg = tl[i], label = {layer: tg.layer, property: (tg.path || []).join("/")};
                try {
                    var layer = comp.layer(tg.layer);
                    if (!layer) { throw new Error("no layer " + tg.layer); }
                    var prop = _aeAnFind(layer, tg.path || []);
                    if (!prop) { throw new Error("layer " + tg.layer + " has no property " + (tg.path || []).join("/")); }
                    label.property = prop.name;
                    if (_aeTry(function () { return prop.dimensionsSeparated; }, false)) {
                        throw new Error(prop.name + " has separated dimensions; animate X and Y Position instead");
                    }
                    if (_aeTry(function () { return prop.expressionEnabled; }, false)) {
                        warn.push(prop.name + " on layer " + tg.layer + " has an expression; keys are written but the expression wins");
                    }
                    var ts = _aeAnTimes(layer, comp, spec, fd, order.length > 1 ? _aeAnOrderOf(order, tg.layer) : 0);
                    var t0 = ts[0], t1 = ts[1];
                    var cur0 = prop.valueAtTime(t0, false), cur1 = prop.valueAtTime(t1, false);   // before anything is written
                    var ctx = {layer: layer, comp: comp};
                    var a = (spec.from !== undefined && spec.from !== null) ? _aeAnVal(spec.from, cur0, cur1, ctx) : cur0;
                    var b = (spec.to !== undefined && spec.to !== null) ? _aeAnVal(spec.to, a, cur1, ctx) : cur1;
                    // keys strictly inside the span would fight the new motion: remove them (high to low)
                    var removed = 0;
                    for (k = prop.numKeys; k >= 1; k--) {
                        var kt = prop.keyTime(k);
                        if (kt > t0 + fd / 4 && kt < t1 - fd / 4) { prop.removeKey(k); removed++; }
                    }
                    var times = [], vals = [], seq = seq0.slice(0);     // per-target copy: dropped keys must not leak
                    for (j = 0; j < seq.length; j++) {
                        var tj = _aeAnSnap(t0 + seq[j].frac * (t1 - t0), fd);
                        if (j > 0 && tj <= times[times.length - 1] + fd / 4) {        // two keys on one frame: keep the later
                            times.pop(); vals.pop(); seq = _aeAnDropKey(seq, j - 1); j--;
                        }
                        times.push(tj);
                        vals.push(_aeAnMix(a, b, seq[j].v));
                    }
                    for (j = 0; j < times.length; j++) { prop.setValueAtTime(times[j], vals[j]); }   // never setValue
                    var rows = [], propVerified = true;
                    for (j = 0; j < times.length; j++) {
                        var kk = prop.nearestKeyIndex(times[j]);
                        var ks = {interp: spec.interp || "bezier", "in": seq[j]["in"], out: seq[j].out,
                                  continuous: extra.continuous, autoBezier: extra.autoBezier, roving: extra.roving};
                        var r = _aeAnApplyKey(prop, kk, ks, warn);
                        rows.push(r.key);
                        if (!r.verified) { propVerified = false; }
                    }
                    if (!propVerified) { verified = false; }
                    label.keys = rows;
                    label.from = a; label.to = b; label.t0 = t0; label.t1 = t1; label.removed = removed;
                    label.verified = propVerified;
                    out.push(label);
                } catch (e) {
                    failed.push({layer: tg.layer, property: label.property, error: String(e)});
                }
            }
            if (!out.length) { return _aeErr(failed.length ? failed[0].error : "nothing animated"); }
            return _aeOk({animated: out.length, props: out, failed: failed, warnings: warn,
                          verified: verified && !failed.length, undoSteps: 1});
        } catch (e9) {
            return _aeErr(String(e9));
        }
    });
}

function _aeAnOrderOf(order, layerIdx) {
    var i;
    for (i = 0; i < order.length; i++) { if (order[i] === layerIdx) { return i; } }
    return 0;
}

function _aeAnDropKey(seq, idx) {
    var r = [], i;
    for (i = 0; i < seq.length; i++) { if (i !== idx) { r.push(seq[i]); } }
    return r;
}

// ---------------------------------------------------------------- shift / scale / reverse / delete

function _aeAnCapture(prop, k, spatial) {
    var c = {
        t: prop.keyTime(k), v: prop.keyValue(k),
        inI: prop.keyInInterpolationType(k), outI: prop.keyOutInterpolationType(k),
        inE: _aeTry(function () { return _aeAnReadEaseSide(prop.keyInTemporalEase(k)); }, null),
        outE: _aeTry(function () { return _aeAnReadEaseSide(prop.keyOutTemporalEase(k)); }, null),
        cont: _aeTry(function () { return prop.keyTemporalContinuous(k); }, false),
        auto: _aeTry(function () { return prop.keyTemporalAutoBezier(k); }, false)
    };
    if (spatial) {
        c.inT = _aeTry(function () { return prop.keyInSpatialTangent(k); }, null);
        c.outT = _aeTry(function () { return prop.keyOutSpatialTangent(k); }, null);
        c.spCont = _aeTry(function () { return prop.keySpatialContinuous(k); }, false);
        c.spAuto = _aeTry(function () { return prop.keySpatialAutoBezier(k); }, false);
    }
    return c;
}

function _aeAnEaseObjs(rows, flip, spatial) {
    var r = [], i;
    for (i = 0; i < rows.length; i++) {
        r.push(new KeyframeEase((flip && !spatial) ? -rows[i].speed : rows[i].speed, rows[i].influence));
    }
    return r;
}

function _aeAnRestore(prop, k, c, flip, spatial, warn) {
    var inI = flip ? c.outI : c.inI, outI = flip ? c.inI : c.outI;
    var inE = flip ? c.outE : c.inE, outE = flip ? c.inE : c.outE;
    try {
        prop.setInterpolationTypeAtKey(k, inI, outI);
        if (inE && outE && (inI === KeyframeInterpolationType.BEZIER || outI === KeyframeInterpolationType.BEZIER)) {
            try { prop.setTemporalContinuousAtKey(k, false); } catch (e1) { warn.push("continuous: " + e1); }
            // ease only means something on a BEZIER side: keep whatever the other side has
            prop.setTemporalEaseAtKey(k,
                inI === KeyframeInterpolationType.BEZIER ? _aeAnEaseObjs(inE, flip, spatial) : prop.keyInTemporalEase(k),
                outI === KeyframeInterpolationType.BEZIER ? _aeAnEaseObjs(outE, flip, spatial) : prop.keyOutTemporalEase(k));
        }
        if (c.cont) { try { prop.setTemporalContinuousAtKey(k, true); } catch (e2) { warn.push("continuous: " + e2); } }
        if (c.auto) { try { prop.setTemporalAutoBezierAtKey(k, true); } catch (e3) { warn.push("autoBezier: " + e3); } }
        if (spatial && c.inT && c.outT) {
            try { prop.setSpatialTangentsAtKey(k, flip ? c.outT : c.inT, flip ? c.inT : c.outT); }
            catch (e4) { warn.push("spatial tangents: " + e4); }
        }
    } catch (e) {
        warn.push("restore key " + k + ": " + e);
    }
}

// mapper(t, first, last, spec, fd) -> new time. flip swaps the two sides of each key (reverse).
function _aeAnRetime(label, specIn, mapper, flip, minKeys) {
    var spec = _aeAnSpec(specIn, "specJson");
    return _aeGroup(label, function () {
        try {
            var comp = _aeComp(), warn = [], fd = _aeAnFrameDur(comp), moved = 0, i, j;
            var targets = _aeAnTargets(comp, spec, true, warn);
            if (!targets.length) { return _aeErr("select keyframes first"); }
            var props = [];
            for (i = 0; i < targets.length; i++) {
                var t = targets[i], prop = t.prop, ks = t.keys;
                if (ks.length < minKeys) { warn.push(prop.name + ": needs at least " + minKeys + " selected keys"); continue; }
                var spatial = _aeTry(function () { return prop.isSpatial; }, false);
                var caps = [];
                for (j = 0; j < ks.length; j++) { caps.push(_aeAnCapture(prop, ks[j], spatial)); }
                var first = caps[0].t, last = caps[caps.length - 1].t;
                var seenT = {}, plan = [];
                for (j = 0; j < caps.length; j++) {
                    var nt = mapper(caps[j].t, first, last, spec, fd);
                    if (spec.snap !== false) { nt = _aeAnSnap(nt, fd); }
                    var key = String(Math.round(nt * 100000));
                    if (seenT[key]) { warn.push(prop.name + ": two keys landed on one frame; kept one"); continue; }
                    seenT[key] = true;
                    plan.push({cap: caps[j], t: nt});
                }
                for (j = ks.length - 1; j >= 0; j--) { prop.removeKey(ks[j]); }
                for (j = 0; j < plan.length; j++) { prop.setValueAtTime(plan[j].t, plan[j].cap.v); }
                var rows = [];
                for (j = 0; j < plan.length; j++) {
                    var kk = prop.nearestKeyIndex(plan[j].t);
                    _aeAnRestore(prop, kk, plan[j].cap, flip, spatial, warn);
                    rows.push(_aeAnReadKey(prop, kk));
                    moved++;
                }
                var lab = _aeAnPropLabel(t);
                lab.keys = rows;
                props.push(lab);
            }
            if (!moved) { return _aeErr(warn.length ? warn[0] : "no keys changed"); }
            return _aeOk({changed: moved, props: props, warnings: warn, verified: true, undoSteps: 1});
        } catch (e9) {
            return _aeErr(String(e9));
        }
    });
}

function aeKeysShift(specJson) {
    return _aeAnRetime("Nimbus: shift keys", specJson, function (t, first, last, spec, fd) {
        var d = _aeAnNum(spec.seconds) ? spec.seconds : (_aeAnNum(spec.frames) ? spec.frames * fd : 0);
        return t + d;
    }, false, 1);
}

function aeKeysScale(specJson) {
    return _aeAnRetime("Nimbus: stretch keys", specJson, function (t, first, last, spec, fd) {
        var f = spec.factor;
        if (!_aeAnNum(f) && _aeAnNum(spec.duration) && last > first) { f = spec.duration / (last - first); }
        if (!_aeAnNum(f) || f <= 0) { throw new Error("give a factor or a duration"); }
        return first + (t - first) * f;
    }, false, 2);
}

function aeKeysReverse(specJson) {
    return _aeAnRetime("Nimbus: reverse keys", specJson, function (t, first, last) {
        return first + last - t;
    }, true, 2);
}

function aeKeysDelete(specJson) {
    var spec = _aeAnSpec(specJson, "specJson");
    return _aeGroup("Nimbus: delete keys", function () {
        try {
            var comp = _aeComp(), warn = [], n = 0, i, j;
            var targets = _aeAnTargets(comp, spec, true, warn);
            if (!targets.length) { return _aeErr("select keyframes first"); }
            for (i = 0; i < targets.length; i++) {
                for (j = targets[i].keys.length - 1; j >= 0; j--) { targets[i].prop.removeKey(targets[i].keys[j]); n++; }
            }
            return _aeOk({deleted: n, warnings: warn, verified: true, undoSteps: 1});
        } catch (e9) {
            return _aeErr(String(e9));
        }
    });
}

// ---------------------------------------------------------------- read back, smoke helper

function aeKeysRead(specJson) {
    var spec = _aeAnSpec(specJson, "specJson");
    try {
        var comp = _aeComp(), warn = [];
        spec.keys = "all";
        var targets = _aeAnTargets(comp, spec, false, warn), props = [], i, j;
        for (i = 0; i < targets.length; i++) {
            var rows = [];
            for (j = 0; j < targets[i].keys.length; j++) { rows.push(_aeAnReadKey(targets[i].prop, targets[i].keys[j])); }
            var lab = _aeAnPropLabel(targets[i]);
            lab.keys = rows;
            props.push(lab);
        }
        return _aeOk({props: props, warnings: warn});
    } catch (e) {
        return _aeErr(String(e));
    }
}

function aeAnSmokeSolid() {
    return _aeGroup("Nimbus: smoke solid", function () {
        try {
            var comp = _aeComp();
            var l = comp.layers.addSolid([0.5, 0.5, 0.5], "Nimbus Smoke Solid", comp.width, comp.height, 1, Math.min(comp.duration, 10));
            return _aeOk({layer: l.index, name: l.name});
        } catch (e) {
            return _aeErr(String(e));
        }
    });
}
