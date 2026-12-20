// [A15] The instant tier: time navigation, work area, markers, simple transforms, layer fast paths, preview/menu
// commands, save/undo/redo, view quality. ES3 ExtendScript. One function per need, one round trip per phrase.
//
// Conventions (see AE-CONTRACT.md): matchNames only; setValue only on a property with no keys, setValueAtTime(comp.time)
// on a keyed one; every project change inside _aeGroup (one undo entry); every function returns a plain object
// (aeDispatch wraps it) and reads back what it wrote (`verified`). Layers named by 1-BASED index; with no `layers` given
// a function acts on comp.selectedLayers and reports which layers it hit (`layers: [{index, name}]`).
//
// Not undo-relevant and therefore NOT in a group: comp.time, selection, the work-area-free navigation, preview, purge.
//
// VERIFY ON LAPTOP (each one is reported by aeQuickProbe and exercised by tools/smoke_checks/ae_quick.py):
//   - comp.markerProperty (AE 22+) and layer.property("ADBE Marker").setValueAtTime(t, new MarkerValue(name))
//   - CompItem.frameBlending, CompItem.motionBlur, CompItem.resolutionFactor = [n, n]
//   - app.findMenuCommandId() names for play / preview / undo / redo, and the fallback ids 16 (Undo) and 2035 (Redo)
//   - keyTime() is in COMPOSITION time for layer properties (so the same units as comp.time)
//   - an undo group opened by aeQuickGroupBegin stays open across separate evalScript calls

// ---- small helpers -----------------------------------------------------------------------------------------------

function _aeQkSpec(specJson) {
    var s = specJson;
    if (typeof s === "string") s = (s === "") ? {} : JSON.parse(s);
    return (s && typeof s === "object") ? s : {};
}

function _aeQkDef(v) { return v !== undefined && v !== null; }

function _aeQkFrame(comp) {
    var d = _aeTry(function () { return comp.frameDuration; }, 0);
    if (!(d > 0)) d = 1 / (_aeTry(function () { return comp.frameRate; }, 30) || 30);
    return d;
}

// seconds -> the nearest frame boundary, inside [0, duration - one frame]
function _aeQkClampTime(comp, t) {
    var fd = _aeQkFrame(comp);
    var snapped = Math.round(t / fd) * fd;
    var last = Math.max(0, comp.duration - fd);
    if (snapped < 0) snapped = 0;
    if (snapped > last) snapped = last;
    return snapped;
}

function _aeQkNear(a, b, tol) { return Math.abs(a - b) <= (tol === undefined ? 0.001 : tol); }

function _aeQkLayerRef(layer) { return { index: layer.index, name: String(layer.name) }; }

// Layer objects: the given 1-based indexes, else the selected layers. Throws a plain sentence when there are none.
function _aeQkLayers(comp, indexes, what) {
    var out = [];
    var i;
    if (indexes instanceof Array && indexes.length > 0) {
        var seen = {};
        for (i = 0; i < indexes.length; i++) {
            var n = Math.round(Number(indexes[i]));
            if (!(n >= 1 && n <= comp.numLayers)) throw new Error("layer " + indexes[i] + " does not exist (this comp has " + comp.numLayers + " layers)");
            if (seen[n]) continue;
            seen[n] = true;
            out.push(comp.layer(n));
        }
        return out;
    }
    var sel = comp.selectedLayers;
    for (i = 0; i < sel.length; i++) out.push(sel[i]);
    if (out.length === 0) throw new Error("no layer is selected" + (what ? " to " + what : "") + ", select one first");
    out.sort(function (a, b) { return a.index - b.index; });
    return out;
}

function _aeQkRefs(layers) {
    var out = [];
    for (var i = 0; i < layers.length; i++) out.push(_aeQkLayerRef(layers[i]));
    return out;
}

// ---- time navigation ---------------------------------------------------------------------------------------------

// Every keyframe time under a property or group (depth-limited so a huge effect tree cannot stall the call).
function _aeQkKeyTimes(prop, out, depth) {
    if (depth > 8) return;
    if (_aeTry(function () { return prop.matchName === "ADBE Marker"; }, false)) return;     // markers are not keyframes
    var isLeaf = _aeTry(function () { return prop.propertyType === PropertyType.PROPERTY; }, false);
    var i;
    if (isLeaf) {
        var n = _aeTry(function () { return prop.numKeys; }, 0);
        for (i = 1; i <= n; i++) out.push(prop.keyTime(i));
        return;
    }
    var count = _aeTry(function () { return prop.numProperties; }, 0);
    for (i = 1; i <= count; i++) {
        var child = _aeTry(function () { return prop.property(i); }, null);
        if (child) _aeQkKeyTimes(child, out, depth + 1);
    }
}

// Times to jump between: the selected properties when any are selected (leaf properties with keys), else every animated
// property of the selected layers (or of `indexes`).
function _aeQkAnimatedTimes(comp, indexes) {
    var times = [];
    var i;
    if (!(indexes instanceof Array && indexes.length > 0)) {
        var sp = _aeTry(function () { return comp.selectedProperties; }, null) || [];
        var leafSeen = false;
        for (i = 0; i < sp.length; i++) {
            var p = sp[i];
            var leaf = _aeTry(function () { return p.propertyType === PropertyType.PROPERTY; }, false);
            if (leaf && _aeTry(function () { return p.numKeys; }, 0) > 0) { leafSeen = true; _aeQkKeyTimes(p, times, 0); }
        }
        if (leafSeen) return times;
    }
    var layers = _aeQkLayers(comp, indexes, "find keyframes on");
    for (i = 0; i < layers.length; i++) _aeQkKeyTimes(layers[i], times, 0);
    return times;
}

function _aeQkMarkerTimes(comp, indexes) {
    var times = [];
    var i, k;
    var mp = _aeTry(function () { return comp.markerProperty; }, null);   // VERIFY ON LAPTOP: AE 22+
    if (mp) { for (k = 1; k <= mp.numKeys; k++) times.push(mp.keyTime(k)); }
    var layers = [];
    if (indexes instanceof Array && indexes.length > 0) layers = _aeQkLayers(comp, indexes, "");
    else { var sel = comp.selectedLayers; for (i = 0; i < sel.length; i++) layers.push(sel[i]); }
    for (i = 0; i < layers.length; i++) {
        var lm = _aeTry(function () { return layers[i].property("ADBE Marker"); }, null);
        if (lm) { for (k = 1; k <= lm.numKeys; k++) times.push(lm.keyTime(k)); }
    }
    return times;
}

function _aeQkPick(times, now, fd, forward) {
    var best = null;
    for (var i = 0; i < times.length; i++) {
        var t = times[i];
        if (forward ? (t > now + fd / 2) : (t < now - fd / 2)) {
            if (best === null || (forward ? t < best : t > best)) best = t;
        }
    }
    return best;
}

// spec: {mode, seconds, frames, frame, layer, layers}
//   set (seconds) | frame (frame number) | delta (seconds and/or frames, signed) | start | end | workStart | workEnd |
//   layerIn | layerOut (layer: 1-based, else the first selected layer) | nextKey | prevKey | nextMarker | prevMarker
function aeQuickTime(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var fd = _aeQkFrame(comp);
    var now = comp.time;
    var target = now;
    var what = "";
    var layers;
    switch (String(spec.mode)) {
        case "set": target = Number(spec.seconds); what = "time"; break;
        case "frame": target = Number(spec.frame) * fd; what = "frame"; break;
        case "delta":
            target = now + (Number(spec.seconds) || 0) + (Number(spec.frames) || 0) * fd; what = "step"; break;
        case "start": target = 0; what = "start"; break;
        case "end": target = comp.duration - fd; what = "end"; break;
        case "workStart": target = comp.workAreaStart; what = "work area start"; break;
        case "workEnd": target = comp.workAreaStart + comp.workAreaDuration - fd; what = "work area end"; break;
        case "layerIn":
        case "layerOut":
            layers = _aeQkLayers(comp, _aeQkDef(spec.layer) ? [spec.layer] : spec.layers, "go to its point");
            target = (spec.mode === "layerIn") ? layers[0].inPoint : layers[0].outPoint;
            what = (spec.mode === "layerIn") ? "layer in point" : "layer out point";
            break;
        case "nextKey":
        case "prevKey":
            var keys = _aeQkAnimatedTimes(comp, spec.layers);
            var k = _aeQkPick(keys, now, fd, spec.mode === "nextKey");
            if (k === null) throw new Error("there is no " + (spec.mode === "nextKey" ? "next" : "previous") + " keyframe" + (keys.length ? "" : " on the selected layers"));
            target = k; what = "keyframe";
            break;
        case "nextMarker":
        case "prevMarker":
            var marks = _aeQkMarkerTimes(comp, spec.layers);
            var m = _aeQkPick(marks, now, fd, spec.mode === "nextMarker");
            if (m === null) throw new Error("there is no " + (spec.mode === "nextMarker" ? "next" : "previous") + " marker");
            target = m; what = "marker";
            break;
        default: throw new Error("unknown time move " + spec.mode);
    }
    if (isNaN(target)) throw new Error("that is not a time");
    var clamped = _aeQkClampTime(comp, target);
    comp.time = clamped;
    var after = comp.time;
    return { time: after, frame: Math.round(after / fd), from: now, what: what, clamped: !_aeQkNear(clamped, target, fd / 2),
             verified: _aeQkNear(after, clamped, fd / 2) };
}

// ---- work area ---------------------------------------------------------------------------------------------------

// spec: {mode: startHere | endHere | layer | comp, layers}
function aeQuickWorkArea(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var fd = _aeQkFrame(comp);
    var start = comp.workAreaStart;
    var end = comp.workAreaStart + comp.workAreaDuration;
    switch (String(spec.mode)) {
        case "startHere":
            start = _aeQkClampTime(comp, comp.time);
            if (start >= end - fd / 2) end = comp.duration;
            break;
        case "endHere":
            end = comp.time + fd;                                   // the frame under the playhead is the last one inside
            if (end <= start + fd / 2) throw new Error("the work area cannot end before it starts, move the playhead later");
            break;
        case "layer":
            var layers = _aeQkLayers(comp, spec.layers, "set the work area from");
            var lo = layers[0].inPoint;
            var hi = layers[0].outPoint;
            for (var i = 1; i < layers.length; i++) { lo = Math.min(lo, layers[i].inPoint); hi = Math.max(hi, layers[i].outPoint); }
            start = Math.max(0, lo);
            end = Math.min(comp.duration, hi);
            break;
        case "comp":
            start = 0; end = comp.duration;
            break;
        default: throw new Error("unknown work area move " + spec.mode);
    }
    if (end > comp.duration) end = comp.duration;
    if (!(end > start)) throw new Error("that would leave an empty work area");
    _aeGroup("Nimbus work area", function () {
        // Never let start + duration pass the comp's end in between: shrinking sets the duration first, growing the start first.
        if ((end - start) < comp.workAreaDuration) {
            comp.workAreaDuration = end - start;
            comp.workAreaStart = start;
        } else {
            comp.workAreaStart = start;
            comp.workAreaDuration = end - start;
        }
    });
    var ws = comp.workAreaStart;
    var we = comp.workAreaStart + comp.workAreaDuration;
    return { start: ws, end: we, verified: _aeQkNear(ws, start, fd) && _aeQkNear(we, end, fd) };
}

// ---- markers -----------------------------------------------------------------------------------------------------

// spec: {name, comment, time, scope: "layer"|"comp"|"auto", layers}. layer with no layers = the selected layers; auto = the
// selected layers when there are any, else the comp.
function aeQuickMarker(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var t = _aeQkDef(spec.time) ? Number(spec.time) : comp.time;
    var name = _aeQkDef(spec.name) ? String(spec.name) : "";
    var out = { time: t, name: name, targets: [], verified: true };
    _aeGroup("Nimbus marker", function () {
        var targets = [];
        var i;
        var hasLayers = (spec.layers instanceof Array && spec.layers.length > 0);
        var useComp = String(spec.scope) === "comp" || (String(spec.scope) === "auto" && !hasLayers && comp.selectedLayers.length === 0);
        if (useComp) {
            var mp = _aeTry(function () { return comp.markerProperty; }, null);        // VERIFY ON LAPTOP
            if (!mp) throw new Error("this After Effects has no comp markers in scripting, select a layer and add a layer marker instead");
            targets.push({ label: "comp", prop: mp });
        } else {
            var layers = _aeQkLayers(comp, spec.layers, "put a marker on");
            for (i = 0; i < layers.length; i++) {
                var lp = layers[i].property("ADBE Marker");
                if (!lp) throw new Error("layer " + layers[i].index + " cannot hold markers");
                targets.push({ label: "layer " + layers[i].index, prop: lp, index: layers[i].index });
            }
        }
        for (i = 0; i < targets.length; i++) {
            // MarkerValue(comment): the first argument IS the label shown on the marker; there is no separate name property.
            // A name plus a comment become "name: comment" so neither is lost.
            var mv = new MarkerValue(_aeQkDef(spec.comment) ? (name ? name + ": " : "") + String(spec.comment) : name);
            targets[i].prop.setValueAtTime(t, mv);
            var ki = targets[i].prop.nearestKeyIndex(t);
            var ok = ki >= 1 && _aeQkNear(targets[i].prop.keyTime(ki), t, _aeQkFrame(comp)) &&
                String(targets[i].prop.keyValue(ki).comment) === String(mv.comment);
            if (!ok) out.verified = false;
            out.targets.push(targets[i].label);
        }
    });
    out.scope = out.targets.length === 1 && out.targets[0] === "comp" ? "comp" : "layer";
    return out;
}

// ---- transforms --------------------------------------------------------------------------------------------------

function _aeQkTf(layer, matchName) {
    var g = layer.property("ADBE Transform Group");
    return g ? g.property(matchName) : null;
}

function _aeQkValue(prop, t) { return prop.numKeys > 0 ? prop.valueAtTime(t, false) : prop.value; }

// setValue when unkeyed, setValueAtTime(comp time) when keyed (never setValue on a keyed property).
function _aeQkWrite(prop, v, t) {
    if (prop.numKeys > 0) prop.setValueAtTime(t, v); else prop.setValue(v);
}

function _aeQkSame(a, b) {
    if (a instanceof Array) {
        if (!(b instanceof Array) || a.length !== b.length) return false;
        for (var i = 0; i < a.length; i++) if (!_aeQkNear(a[i], b[i], 0.01)) return false;
        return true;
    }
    return _aeQkNear(a, b, 0.01);
}

// Write and read back; returns {keyed, before, after, verified}. force: put a key at t even on an unkeyed property
// (only the live smoke test asks for it, to make a keyed property to test against).
function _aeQkSet(prop, v, t, force) {
    var keyed = prop.numKeys > 0;
    var before = _aeQkValue(prop, t);
    if (force && !keyed) prop.setValueAtTime(t, v); else _aeQkWrite(prop, v, t);
    var after = _aeQkValue(prop, t);
    return { keyed: keyed, before: before, after: after, verified: _aeQkSame(after, v) };
}

function _aeQkExpr(prop) { return _aeTry(function () { return prop.expressionEnabled; }, false) === true; }

// Position as {x, y} accessors that cope with separated dimensions.
function _aeQkPos(layer) {
    var pos = _aeQkTf(layer, "ADBE Position");
    if (!pos) return null;
    if (_aeTry(function () { return pos.dimensionsSeparated; }, false)) {
        return { sep: true, x: _aeQkTf(layer, "ADBE Position_0"), y: _aeQkTf(layer, "ADBE Position_1"), main: pos };
    }
    return { sep: false, main: pos };
}

function _aeQkMovePos(layer, t, fx, fy) {
    var p = _aeQkPos(layer);
    if (!p) throw new Error("has no position");
    var r;
    if (p.sep) {
        if (_aeQkExpr(p.x) || _aeQkExpr(p.y)) throw new Error("its position is driven by an expression");
        var vx = _aeQkValue(p.x, t);
        var vy = _aeQkValue(p.y, t);
        var nx = fx(vx), ny = fy(vy);
        var a = _aeQkSet(p.x, nx, t);
        var b = _aeQkSet(p.y, ny, t);
        return { keyed: a.keyed || b.keyed, before: [vx, vy], after: [a.after, b.after], verified: a.verified && b.verified };
    }
    if (_aeQkExpr(p.main)) throw new Error("its position is driven by an expression");
    var cur = _aeQkValue(p.main, t);
    var next = [fx(cur[0]), fy(cur[1])];
    if (cur.length > 2) next.push(cur[2]);
    r = _aeQkSet(p.main, next, t);
    return r;
}

function _aeQkId(x) { return x; }

// spec: {op, layers, value, dx, dy, factor}
//   scaleTo (value percent) | scaleBy (factor) | move (dx, dy pixels, y grows downward) | rotateBy (value degrees) |
//   rotateTo | opacity (value 0..100) | center | flipH | flipV | reset
function aeQuickTransform(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var layers = _aeQkLayers(comp, spec.layers, "change");
    var t = comp.time;
    var op = String(spec.op);
    var done = [];
    var skipped = [];
    var allVerified = true;
    _aeGroup("Nimbus " + op, function () {
        for (var i = 0; i < layers.length; i++) {
            var layer = layers[i];
            var res = null;
            try {
                res = _aeQkOneLayer(comp, layer, op, spec, t);
            } catch (e) {
                skipped.push({ index: layer.index, name: String(layer.name), why: _aeErrText(e) });
                continue;
            }
            if (res.verified === false) allVerified = false;
            res.index = layer.index;
            res.name = String(layer.name);
            done.push(res);
        }
    });
    if (done.length === 0) {
        throw new Error(skipped.length === 1 ? "layer " + skipped[0].index + " " + skipped[0].why : "none of the layers could be changed: " + skipped[0].why);
    }
    return { op: op, layers: _aeQkRefs(layers), changed: done, skipped: skipped, time: t, verified: allVerified };
}

function _aeQkOneLayer(comp, layer, op, spec, t) {
    var prop, cur, next, i;
    switch (op) {
        case "scaleTo":
        case "scaleBy":
        case "flipH":
        case "flipV":
            prop = _aeQkTf(layer, "ADBE Scale");
            if (!prop) throw new Error("has no scale");
            if (_aeQkExpr(prop)) throw new Error("has its scale driven by an expression");
            cur = _aeQkValue(prop, t);
            next = [];
            for (i = 0; i < cur.length; i++) {
                if (op === "scaleTo") next.push((cur[i] < 0 ? -1 : 1) * Number(spec.value));
                else if (op === "scaleBy") next.push(cur[i] * Number(spec.factor));
                else if (op === "flipH") next.push(i === 0 ? -cur[i] : cur[i]);
                else next.push(i === 1 ? -cur[i] : cur[i]);
            }
            return _aeQkSet(prop, next, t, spec.key === true);
        case "rotateBy":
        case "rotateTo":
            prop = _aeQkTf(layer, "ADBE Rotate Z");
            if (!prop) throw new Error("has no rotation");
            if (_aeQkExpr(prop)) throw new Error("has its rotation driven by an expression");
            cur = _aeQkValue(prop, t);
            return _aeQkSet(prop, op === "rotateBy" ? cur + Number(spec.value) : Number(spec.value), t, spec.key === true);
        case "opacity":
            prop = _aeQkTf(layer, "ADBE Opacity");
            if (!prop) throw new Error("has no opacity");
            if (_aeQkExpr(prop)) throw new Error("has its opacity driven by an expression");
            return _aeQkSet(prop, Math.max(0, Math.min(100, Number(spec.value))), t, spec.key === true);
        case "move":
            return _aeQkMovePos(layer, t,
                function (x) { return x + (Number(spec.dx) || 0); }, function (y) { return y + (Number(spec.dy) || 0); });
        case "center":
            return _aeQkMovePos(layer, t, function () { return comp.width / 2; }, function () { return comp.height / 2; });
        case "reset":
            return _aeQkReset(comp, layer, t);
    }
    throw new Error("unknown transform " + op);
}

// Back to After Effects' defaults: scale 100, rotation 0, opacity 100, anchor at the middle of the layer's own rect (0,0
// for text/shape/null), position in the middle of the comp. VERIFY ON LAPTOP: text/shape anchors are not always (0,0).
function _aeQkReset(comp, layer, t) {
    var all = true;
    var changed = [];
    var scale = _aeQkTf(layer, "ADBE Scale");
    if (scale && !_aeQkExpr(scale)) {
        var cs = _aeQkValue(scale, t);
        var ns = [];
        for (var i = 0; i < cs.length; i++) ns.push(100);
        if (!_aeQkSet(scale, ns, t).verified) all = false;
        changed.push("scale");
    }
    var rot = _aeQkTf(layer, "ADBE Rotate Z");
    if (rot && !_aeQkExpr(rot)) { if (!_aeQkSet(rot, 0, t).verified) all = false; changed.push("rotation"); }
    var op = _aeQkTf(layer, "ADBE Opacity");
    if (op && !_aeQkExpr(op)) { if (!_aeQkSet(op, 100, t).verified) all = false; changed.push("opacity"); }
    var anchor = _aeQkTf(layer, "ADBE Anchor Point");
    var w = _aeTry(function () { return layer.width; }, 0);
    var h = _aeTry(function () { return layer.height; }, 0);
    // Text and shape layers have no fixed rect: their default anchor is not the middle of width x height, so it is left alone.
    var rectless = _aeTry(function () { return layer.matchName === "ADBE Text Layer" || layer.matchName === "ADBE Vector Layer"; }, false) ||
        _aeTry(function () { return (typeof TextLayer !== "undefined" && layer instanceof TextLayer) || (typeof ShapeLayer !== "undefined" && layer instanceof ShapeLayer); }, false);
    if (anchor && !rectless && !_aeQkExpr(anchor) && w > 0 && h > 0) {
        var ca = _aeQkValue(anchor, t);
        var na = [w / 2, h / 2];
        if (ca.length > 2) na.push(0);
        if (!_aeQkSet(anchor, na, t).verified) all = false;
        changed.push("anchor");
    }
    var pos = _aeQkPos(layer);
    if (pos && !(pos.sep ? (_aeQkExpr(pos.x) || _aeQkExpr(pos.y)) : _aeQkExpr(pos.main))) {
        var moved = _aeQkMovePos(layer, t, function () { return comp.width / 2; }, function () { return comp.height / 2; });
        if (!moved.verified) all = false;
        changed.push("position");
    }
    if (changed.length === 0) throw new Error("has nothing to reset");
    return { keyed: false, reset: changed, verified: all };
}

// Read-only: the transform values of `layers` (default the selected ones) at comp.time, with key counts.
function aeQuickRead(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var layers = _aeQkLayers(comp, spec.layers, "read");
    var t = comp.time;
    var names = { scale: "ADBE Scale", rotation: "ADBE Rotate Z", opacity: "ADBE Opacity", anchor: "ADBE Anchor Point", position: "ADBE Position" };
    var rows = [];
    for (var i = 0; i < layers.length; i++) {
        var row = { index: layers[i].index, name: String(layers[i].name), keys: {} };
        for (var k in names) {
            if (names.hasOwnProperty(k)) {
                var p = _aeQkTf(layers[i], names[k]);
                if (p) { row[k] = _aeQkValue(p, t); row.keys[k] = p.numKeys; }
            }
        }
        rows.push(row);
    }
    return { time: t, layers: rows };
}

// ---- layer fast paths --------------------------------------------------------------------------------------------

// spec: {op: selectAll | deselect | select (indexes) | selectNext | selectPrev | delete | duplicate, layers, step}
function aeQuickLayer(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var op = String(spec.op);
    var i, layers, sel, last, target;
    if (op === "selectAll") {
        for (i = 1; i <= comp.numLayers; i++) comp.layer(i).selected = true;
        return { selected: comp.selectedLayers.length, verified: comp.selectedLayers.length === comp.numLayers };
    }
    if (op === "deselect") {
        sel = comp.selectedLayers;
        var gone = sel.length;
        for (i = 0; i < sel.length; i++) sel[i].selected = false;
        return { deselected: gone, verified: comp.selectedLayers.length === 0 };
    }
    if (op === "select") {
        layers = _aeQkLayers(comp, spec.layers, "select");
        sel = comp.selectedLayers;
        for (i = 0; i < sel.length; i++) sel[i].selected = false;
        for (i = 0; i < layers.length; i++) layers[i].selected = true;
        return { layers: _aeQkRefs(layers), verified: comp.selectedLayers.length === layers.length };
    }
    if (op === "selectNext" || op === "selectPrev") {
        var step = (op === "selectNext" ? 1 : -1) * (Math.round(Number(spec.step)) || 1);
        sel = comp.selectedLayers;
        if (sel.length === 0) target = (step > 0) ? 1 : comp.numLayers;
        else {
            last = sel[0].index;
            for (i = 1; i < sel.length; i++) last = (step > 0) ? Math.max(last, sel[i].index) : Math.min(last, sel[i].index);
            target = last + step;
        }
        if (target < 1 || target > comp.numLayers) throw new Error("there is no " + (step > 0 ? "layer below" : "layer above"));
        for (i = 0; i < sel.length; i++) sel[i].selected = false;
        comp.layer(target).selected = true;
        return { layers: [_aeQkLayerRef(comp.layer(target))], verified: comp.selectedLayers.length === 1 && comp.selectedLayers[0].index === target };
    }
    if (op === "delete" || op === "duplicate") {
        layers = _aeQkLayers(comp, spec.layers, op);
        var before = comp.numLayers;
        var refs = _aeQkRefs(layers);
        var made = [];
        _aeGroup("Nimbus " + op, function () {
            if (op === "delete") {
                var order = layers.slice(0);
                order.sort(function (a, b) { return b.index - a.index; });
                for (var d = 0; d < order.length; d++) order[d].remove();   // a layer in the timeline only; never a file on disk
            } else {
                for (var c = 0; c < layers.length; c++) made.push(layers[c].duplicate());
            }
        });
        var expected = before + (op === "delete" ? -layers.length : layers.length);
        return { layers: refs, count: layers.length, numLayers: comp.numLayers, verified: comp.numLayers === expected };
    }
    throw new Error("unknown layer move " + op);
}

// ---- menu commands: preview, undo, redo --------------------------------------------------------------------------

// What each word asks After Effects for: menu item names to try with app.findMenuCommandId (localised text, English
// shown), then a fixed id when the name finds nothing. All VERIFY ON LAPTOP; aeQuickProbe reports what resolved.
var _AE_QK_MENU = {
    play: { names: ["Play/Pause", "Play", "Play Current Preview"], id: 0 },
    stop: { names: ["Play/Pause", "Stop"], id: 0 },
    preview: { names: ["RAM Preview", "Preview"], id: 0 },
    undo: { names: ["Undo"], id: 16 },
    redo: { names: ["Redo"], id: 2035 }
};

function _aeQkMenuId(key) {
    var entry = _AE_QK_MENU[key];
    if (!entry) throw new Error("unknown command " + key);
    var id = 0;
    if (_aeCap("findMenuCommandId")) {
        for (var i = 0; i < entry.names.length && !id; i++) {
            id = Number(_aeTry(function () { return app.findMenuCommandId(entry.names[i]); }, 0)) || 0;
        }
    }
    var via = id ? "name" : "";
    if (!id && entry.id) { id = entry.id; via = "fallback id"; }
    return { id: id, via: via };
}

// spec: {name: play | stop | preview | undo | redo, fromStart}. Fixed allow-list: only these menu commands ever run here.
function aeQuickMenu(specJson) {
    var spec = _aeQkSpec(specJson);
    var key = String(spec.name);
    if (!_aeCap("executeCommand")) throw new Error("this After Effects cannot run menu commands from scripts");
    var found = _aeQkMenuId(key);
    if (!found.id) throw new Error("could not find the " + key + " menu command in this After Effects (VERIFY ON LAPTOP: menu text differs per language)");
    if (spec.fromStart) {
        var comp = _aeComp();
        comp.time = comp.workAreaStart;
    }
    app.executeCommand(found.id);
    return { name: key, id: found.id, via: found.via, verified: true };
}

// ---- project: save, copy ------------------------------------------------------------------------------------------

// spec: {copy: bool}
function aeQuickSave(specJson) {
    var spec = _aeQkSpec(specJson);
    if (spec.copy) {
        var snap = _aeSnapshot("Nimbus quick copy");
        return { copy: true, path: snap.path, bytes: snap.bytes, verified: snap.bytes > 0 };
    }
    if (!app.project || !app.project.file) throw new Error("this project has never been saved, use File > Save As once so it has a name");
    app.project.save();
    return { copy: false, path: String(app.project.file.fsName), dirty: _aeTry(function () { return app.project.dirty; }, false),
             verified: _aeTry(function () { return app.project.dirty === false; }, true) };
}

// ---- view quality ------------------------------------------------------------------------------------------------

var _aeQkSaved = {};

function _aeQkCompKey(comp) { return String(_aeTry(function () { return comp.id; }, comp.name)); }

// spec: {op: res | motionBlur | fast | full}; res: factor 1..4 (1 full, 2 half, 3 third, 4 quarter);
//       motionBlur: state "on" | "off" | "toggle"
function aeQuickView(specJson) {
    var spec = _aeQkSpec(specJson);
    var comp = _aeComp();
    var key = _aeQkCompKey(comp);
    var op = String(spec.op);
    var out = { op: op };
    _aeGroup("Nimbus view " + op, function () {
        if (op === "res") {
            var f = Math.round(Number(spec.factor)) || 1;
            comp.resolutionFactor = [f, f];                                // VERIFY ON LAPTOP: two-element array
            out.resolution = comp.resolutionFactor[0];
            out.verified = out.resolution === f;
        } else if (op === "motionBlur") {
            var want = (String(spec.state) === "toggle") ? !comp.motionBlur : (String(spec.state) === "on");
            comp.motionBlur = want;
            out.motionBlur = comp.motionBlur;
            out.verified = out.motionBlur === want;
        } else if (op === "fast") {
            if (!_aeQkSaved[key]) {                                         // a second "fast" must not overwrite the originals
                _aeQkSaved[key] = { rf: [comp.resolutionFactor[0], comp.resolutionFactor[1]], mb: comp.motionBlur,
                                    fb: _aeTry(function () { return comp.frameBlending; }, null) };
            }
            comp.resolutionFactor = [2, 2];
            comp.motionBlur = false;
            if (_aeQkSaved[key].fb !== null) comp.frameBlending = false;   // VERIFY ON LAPTOP: CompItem.frameBlending
            out.resolution = comp.resolutionFactor[0];
            out.motionBlur = comp.motionBlur;
            out.frameBlending = _aeTry(function () { return comp.frameBlending; }, null);
            out.remembered = true;
            out.verified = out.resolution === 2 && out.motionBlur === false && (_aeQkSaved[key].fb === null || out.frameBlending === false);
        } else if (op === "full") {
            var s = _aeQkSaved[key];
            if (s) {
                comp.resolutionFactor = s.rf;
                comp.motionBlur = s.mb;
                if (s.fb !== null) comp.frameBlending = s.fb;
                delete _aeQkSaved[key];
                out.restored = true;
            } else {
                comp.resolutionFactor = [1, 1];
                out.restored = false;                                       // nothing remembered: only resolution goes back
            }
            out.resolution = comp.resolutionFactor[0];
            out.motionBlur = comp.motionBlur;
            out.verified = out.restored ? true : out.resolution === 1;
        } else {
            throw new Error("unknown view change " + op);
        }
    });
    return out;
}

function aeQuickPurge() {
    if (typeof app.purge !== "function") throw new Error("this After Effects cannot purge from scripts");
    app.purge(PurgeTarget.ALL_CACHES);
    return { purged: "all", verified: true };
}

// ---- one undo entry across several calls -------------------------------------------------------------------------

var _aeQkOpen = false;

function _aeQkClose() {
    if (!_aeQkOpen) return false;
    _aeQkOpen = false;
    _aeGroupDepth = 0;
    try { app.endUndoGroup(); } catch (e1) {}
    if (typeof app.endSuppressDialogs === "function") { try { app.endSuppressDialogs(false); } catch (e2) {} }
    return true;
}

// Open ONE undo group that every later _aeGroup joins (it counts depth itself) until aeQuickGroupEnd. A group left open
// by a dead caller is closed first. VERIFY ON LAPTOP: the group survives between evalScript calls.
function aeQuickGroupBegin(label) {
    var stale = _aeQkClose();
    if (_aeGroupDepth !== 0) throw new Error("another undo group is open");
    if (typeof app.beginSuppressDialogs === "function") app.beginSuppressDialogs();
    try { app.beginUndoGroup(String(label || "Nimbus")); }
    catch (e) {
        if (typeof app.endSuppressDialogs === "function") { try { app.endSuppressDialogs(false); } catch (e0) {} }
        throw e;
    }
    _aeGroupDepth = 1;
    _aeQkOpen = true;
    return { open: true, closedStale: stale };
}

function aeQuickGroupEnd() {
    return { closed: _aeQkClose() };
}

// ---- capability probe --------------------------------------------------------------------------------------------

function aeQuickProbe() {
    var caps = {
        executeCommand: _aeCap("executeCommand"),
        findMenuCommandId: _aeCap("findMenuCommandId"),
        purge: typeof app.purge === "function" && typeof PurgeTarget !== "undefined",
        undoGroup: _aeCap("undoGroup")
    };
    var onComp = _aeProbeComp(function (comp, layer) {
        return {
            markerProperty: !!_aeTry(function () { return comp.markerProperty; }, null),
            layerMarker: !!_aeTry(function () { return layer.property("ADBE Marker"); }, null),
            markerValue: typeof MarkerValue === "function",
            frameBlending: typeof _aeTry(function () { return comp.frameBlending; }, undefined) === "boolean",
            motionBlur: typeof _aeTry(function () { return comp.motionBlur; }, undefined) === "boolean",
            resolutionFactor: !!_aeTry(function () { return comp.resolutionFactor && comp.resolutionFactor.length === 2; }, false),
            workArea: typeof _aeTry(function () { return comp.workAreaStart; }, undefined) === "number",
            selectedProperties: !!_aeTry(function () { return comp.selectedProperties; }, null),
            dimensionsSeparated: typeof _aeTry(function () { return layer.property("ADBE Transform Group").property("ADBE Position").dimensionsSeparated; }, undefined) === "boolean"
        };
    });
    var ids = {};
    for (var key in _AE_QK_MENU) {
        if (_AE_QK_MENU.hasOwnProperty(key)) ids[key] = _aeTry(function () { return _aeQkMenuId(key); }, { id: 0, via: "" });
    }
    var all = true;
    var k;
    for (k in caps) if (caps.hasOwnProperty(k) && !caps[k]) all = false;
    for (k in onComp) if (onComp.hasOwnProperty(k) && !onComp[k]) all = false;
    return { caps: caps, comp: onComp, menu: ids, allPresent: all };
}
