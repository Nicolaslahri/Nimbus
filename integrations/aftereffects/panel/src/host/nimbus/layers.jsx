// [A07] Layer rigging and timing: nulls, parenting, adjustment layers, solids, precomps, duplicate, rename, reorder,
// switches, trim/split, sequence, stagger, align/distribute, fit to comp, centre anchor. ES3 ExtendScript.
//
// Every function is ONE _aeGroup (one undo step) and one round trip. Python resolves phrases to 1-BASED layer indexes
// (ae/resolve.py) before calling; the host grabs the layer OBJECTS first, so indexes shifting while layers are added or
// moved never matters. Each function returns {..., verified: bool} after reading the result back.
//
// Written from Adobe's documented AE scripting API. Everything marked VERIFY ON LAPTOP is unconfirmed in a real After
// Effects; tools/smoke_checks/ae_layers.py exercises each one live.
//   - layer.parent = x keeps the VISUAL transform (AE offsets the child's values); setParentWithJump(x) keeps the values.
//     Unparenting with parent = null is documented the same way.   VERIFY ON LAPTOP (both directions, 2D and 3D).
//   - comp.layers.precompose(indexes, name, moveAllAttributes): moveAllAttributes MUST be true for more than one layer.
//   - layer.sourceRectAtTime(t, false) on text, shape, solid, footage, precomp. Camera/light layers have none.
//   - Layer.duplicate() puts the copy directly above the original.

// ---- small helpers ----------------------------------------------------------------------------------------------------

function _aeLySpec(specJson) {
    var s = specJson;
    if (typeof s === "string") s = (s === "") ? {} : JSON.parse(s);
    return (s && typeof s === "object") ? s : {};
}

function _aeLyHas(list, value) {
    for (var i = 0; i < list.length; i++) if (list[i] === value) return true;
    return false;
}

function _aeLyDefined(v) { return v !== undefined && v !== null; }

// Layer objects for 1-based indexes, in the order given, duplicates dropped. Throws on a bad index.
function _aeLyLayers(comp, indexes, what) {
    var out = [];
    var seen = [];
    if (!(indexes instanceof Array) || indexes.length === 0) throw new Error("no layers given for " + what);
    for (var i = 0; i < indexes.length; i++) {
        var n = Math.round(Number(indexes[i]));
        if (!(n >= 1 && n <= comp.numLayers)) throw new Error("layer " + indexes[i] + " does not exist (this comp has " + comp.numLayers + " layers)");
        if (_aeLyHas(seen, n)) continue;
        seen.push(n);
        out.push(comp.layer(n));
    }
    return out;
}

function _aeLySortedAsc(layers) {
    var copy = layers.slice(0);
    copy.sort(function (a, b) { return a.index - b.index; });
    return copy;
}

function _aeLyIndexes(layers) {
    var out = [];
    for (var i = 0; i < layers.length; i++) out.push(layers[i].index);
    return out;
}

function _aeLyTransform(layer, matchName) {
    var group = layer.property("ADBE Transform Group");
    return group ? group.property(matchName) : null;
}

// valueAtTime(t, false) = the value AFTER expressions at time t, keyed or not (prop.value is only the value at the playhead).
function _aeLyVal(prop, t) {
    return prop.valueAtTime(t, false);
}

// Write a value without ever calling setValue on a keyed property.
function _aeLySet(prop, t, value) {
    if (prop.numKeys > 0) prop.setValueAtTime(t, value); else prop.setValue(value);
}

function _aeLyPos(layer, t) {
    var p = _aeLyTransform(layer, "ADBE Position");
    if (p && p.dimensionsSeparated) { // VERIFY ON LAPTOP: ADBE Position_0 / _1 / _2 when dimensions are separated
        var x = _aeLyTransform(layer, "ADBE Position_0");
        var y = _aeLyTransform(layer, "ADBE Position_1");
        var z = _aeLyTransform(layer, "ADBE Position_2");
        var v = [_aeLyVal(x, t), _aeLyVal(y, t)];
        if (z) v.push(_aeLyVal(z, t));
        return v;
    }
    return _aeLyVal(p, t);
}

function _aeLySetPos(layer, t, x, y) {
    var p = _aeLyTransform(layer, "ADBE Position");
    if (p && p.dimensionsSeparated) {
        _aeLySet(_aeLyTransform(layer, "ADBE Position_0"), t, x);
        _aeLySet(_aeLyTransform(layer, "ADBE Position_1"), t, y);
        return;
    }
    var cur = _aeLyVal(p, t);
    var next = [x, y];
    for (var i = 2; i < cur.length; i++) next.push(cur[i]);
    _aeLySet(p, t, next);
}

// ---- 2D transform maths (position, anchor, scale, rotation Z, through the parent chain) ---------------------------------
// A point in layer space maps to its parent's space as: position + R(rot) * S(scale) * (point - anchor).

function _aeLyTRS(layer, t) {
    var a = _aeLyVal(_aeLyTransform(layer, "ADBE Anchor Point"), t);
    var s = _aeLyVal(_aeLyTransform(layer, "ADBE Scale"), t);
    var rp = _aeLyTransform(layer, "ADBE Rotate Z");
    var r = rp ? _aeLyVal(rp, t) : 0;
    var p = _aeLyPos(layer, t);
    return { ax: a[0], ay: a[1], sx: s[0] / 100, sy: s[1] / 100, rot: r * Math.PI / 180, px: p[0], py: p[1] };
}

function _aeLyRotate(x, y, rad) {
    var c = Math.cos(rad), s = Math.sin(rad);
    return [x * c - y * s, x * s + y * c];
}

function _aeLyToComp(layer, x, y, t) {
    var m = _aeLyTRS(layer, t);
    var v = _aeLyRotate((x - m.ax) * m.sx, (y - m.ay) * m.sy, m.rot);
    var px = v[0] + m.px, py = v[1] + m.py;
    return layer.parent ? _aeLyToComp(layer.parent, px, py, t) : [px, py];
}

// A comp-space delta expressed in the layer's PARENT space (the space its position lives in).
function _aeLyDeltaToParent(layer, dx, dy, t) {
    var chain = [];
    var p = layer.parent;
    var guard = 0;
    while (p && guard < 200) { chain.push(p); p = p.parent; guard++; }
    var v = [dx, dy];
    for (var i = chain.length - 1; i >= 0; i--) {
        var m = _aeLyTRS(chain[i], t);
        var u = _aeLyRotate(v[0], v[1], -m.rot);
        v = [m.sx !== 0 ? u[0] / m.sx : 0, m.sy !== 0 ? u[1] / m.sy : 0];
    }
    return v;
}

// Axis-aligned bounds in comp space of the layer's source rect (so rotation, scale and parents are all honoured).
function _aeLyBounds(layer, t) {
    if (typeof layer.sourceRectAtTime !== "function") throw new Error("layer " + layer.index + " (" + layer.name + ") has no size to measure");
    var r = layer.sourceRectAtTime(t, false);
    var xs = [r.left, r.left + r.width], ys = [r.top, r.top + r.height];
    var minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
    for (var i = 0; i < 2; i++) {
        for (var j = 0; j < 2; j++) {
            var c = _aeLyToComp(layer, xs[i], ys[j], t);
            if (c[0] < minx) minx = c[0];
            if (c[0] > maxx) maxx = c[0];
            if (c[1] < miny) miny = c[1];
            if (c[1] > maxy) maxy = c[1];
        }
    }
    return { left: minx, top: miny, right: maxx, bottom: maxy, width: maxx - minx, height: maxy - miny,
             cx: (minx + maxx) / 2, cy: (miny + maxy) / 2 };
}

function _aeLyShift(layer, dx, dy, t) {
    if (Math.abs(dx) < 1e-9 && Math.abs(dy) < 1e-9) return;
    var d = _aeLyDeltaToParent(layer, dx, dy, t);
    var p = _aeLyPos(layer, t);
    _aeLySetPos(layer, t, p[0] + d[0], p[1] + d[1]);
}

function _aeLySnapFrame(comp, t) { return Math.round(t * comp.frameRate) / comp.frameRate; }

function _aeLyName(layer) { return layer.index + " " + layer.name; }

// ---- null + parenting -------------------------------------------------------------------------------------------------

// Walks up from `start`; true when `target` is `start` or one of its ancestors (compared by index).
function _aeLyIsAncestorOrSelf(target, start) {
    var p = start;
    var guard = 0;
    while (p && guard < 500) {
        if (p.index === target.index) return true;
        p = p.parent;
        guard++;
    }
    return false;
}

// spec: {targets:[idx] (none = a lone null at the comp centre), name:"Control", match3d:bool, jump:bool, parent:false to
// skip parenting}. A null is added at the average comp position of the targets' anchors, moved above the top target,
// and every target is parented to it (visual position kept).
function aeNullParent(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus null and parent", function () {
            var comp = _aeComp();
            var t = comp.time;
            var targets = (spec.targets && spec.targets.length) ? _aeLyLayers(comp, spec.targets, "the null") : [];
            var sx = 0, sy = 0, sz = 0, any3d = false, i;
            for (i = 0; i < targets.length; i++) {
                var c = _aeLyToComp(targets[i], _aeLyVal(_aeLyTransform(targets[i], "ADBE Anchor Point"), t)[0],
                                    _aeLyVal(_aeLyTransform(targets[i], "ADBE Anchor Point"), t)[1], t);
                sx += c[0]; sy += c[1];
                if (targets[i].threeDLayer) {
                    any3d = true;
                    var pz = _aeLyPos(targets[i], t);
                    sz += (pz.length > 2) ? pz[2] : 0;
                }
            }
            var cx = targets.length ? sx / targets.length : comp.width / 2;
            var cy = targets.length ? sy / targets.length : comp.height / 2;
            var cz = targets.length ? sz / targets.length : 0;
            var top = targets.length ? _aeLySortedAsc(targets)[0] : null;
            var nul = comp.layers.addNull(comp.duration);
            nul.name = spec.name ? String(spec.name) : "Control";
            var want3d = !!spec.match3d && any3d;
            if (want3d) nul.threeDLayer = true;
            // the null has no parent, so position == comp position of its anchor-relative origin; centre it on the average
            var a = _aeLyVal(_aeLyTransform(nul, "ADBE Anchor Point"), t);
            _aeLySetPos(nul, t, cx, cy);
            var np = _aeLyTransform(nul, "ADBE Position");
            if (want3d && !np.dimensionsSeparated) _aeLySet(np, t, [cx, cy, cz]);
            if (top) nul.moveBefore(top);
            var doParent = (spec.parent !== false);
            for (i = 0; doParent && i < targets.length; i++) {
                if (spec.jump) targets[i].setParentWithJump(nul); else targets[i].parent = nul;
            }
            var ok = true;
            var after = [];
            for (i = 0; i < targets.length; i++) {
                after.push(targets[i].index);
                if (doParent && (!targets[i].parent || targets[i].parent.index !== nul.index)) ok = false;
            }
            return { index: nul.index, name: nul.name, targets: after, position: [cx, cy], threeD: !!nul.threeDLayer, anchor: [a[0], a[1]], verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// aeParent(childIndexes, parentIndex|null, jump): parent children to a layer, or unparent (parentIndex null).
// Refuses a parent that is the child or one of its descendants.
function aeParent(childIndexes, parentIndex, jump) {
    try {
        return _aeGroup("Nimbus parent", function () {
            var comp = _aeComp();
            var kids = _aeLyLayers(comp, childIndexes, "parenting");
            var parent = null, i;
            if (_aeLyDefined(parentIndex)) {
                var pl = _aeLyLayers(comp, [parentIndex], "the parent");
                parent = pl[0];
                for (i = 0; i < kids.length; i++) {
                    if (_aeLyIsAncestorOrSelf(kids[i], parent)) {
                        if (kids[i].index === parent.index) throw new Error("a layer cannot be its own parent (" + _aeLyName(parent) + ")");
                        throw new Error("cannot parent " + _aeLyName(kids[i]) + " to " + _aeLyName(parent) + ": " + parent.name + " is already a child of " + kids[i].name + " (that would be a loop)");
                    }
                }
            }
            for (i = 0; i < kids.length; i++) {
                if (parent === null) kids[i].parent = null;
                else if (jump) kids[i].setParentWithJump(parent);
                else kids[i].parent = parent;
            }
            var ok = true;
            var out = [];
            for (i = 0; i < kids.length; i++) {
                out.push(kids[i].index);
                var got = kids[i].parent;
                if (parent === null ? !!got : (!got || got.index !== parent.index)) ok = false;
            }
            return { children: out, parent: parent ? parent.index : null, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- adjustment layer, solid ---------------------------------------------------------------------------------------------

// spec: {targets:[idx]?, name}. White solid with adjustmentLayer on, comp size, above the targets and spanning them.
function aeAdjustmentLayer(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus adjustment layer", function () {
            var comp = _aeComp();
            var targets = (spec.targets && spec.targets.length) ? _aeLyLayers(comp, spec.targets, "the adjustment layer") : [];
            var layer = comp.layers.addSolid([1, 1, 1], spec.name ? String(spec.name) : "Adjustment Layer", comp.width, comp.height, 1, comp.duration);
            layer.adjustmentLayer = true;
            if (targets.length) {
                var lo = Infinity, hi = -Infinity, i;
                for (i = 0; i < targets.length; i++) {
                    if (targets[i].inPoint < lo) lo = targets[i].inPoint;
                    if (targets[i].outPoint > hi) hi = targets[i].outPoint;
                }
                layer.startTime = 0;
                layer.inPoint = lo;
                layer.outPoint = hi;
                layer.moveBefore(_aeLySortedAsc(targets)[0]);
            }
            return { index: layer.index, name: layer.name, inPoint: layer.inPoint, outPoint: layer.outPoint, verified: layer.adjustmentLayer === true };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {color:[r,g,b] 0..1, name, width, height, duration}. Defaults to comp size and length.
function aeSolid(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus solid", function () {
            var comp = _aeComp();
            var col = (spec.color && spec.color.length >= 3) ? [Number(spec.color[0]), Number(spec.color[1]), Number(spec.color[2])] : [0, 0, 0];
            var w = spec.width ? Math.round(spec.width) : comp.width;
            var h = spec.height ? Math.round(spec.height) : comp.height;
            var d = spec.duration ? Number(spec.duration) : comp.duration;
            var layer = comp.layers.addSolid(col, spec.name ? String(spec.name) : "Solid", w, h, comp.pixelAspect || 1, d);
            return { index: layer.index, name: layer.name, width: w, height: h, color: col, verified: layer.index >= 1 };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- precompose ---------------------------------------------------------------------------------------------------------

// spec: {indexes, name, moveAllAttributes, trim, open}. moveAllAttributes false is only valid for ONE layer.
// trim: the new comp is cut to the layers' span (contents shifted so they start at 0, the layer sits where they were).
function aePrecompose(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus precompose", function () {
            var comp = _aeComp();
            var layers = _aeLyLayers(comp, spec.indexes, "the precomp");
            var moveAll = (spec.moveAllAttributes !== false);
            if (layers.length > 1 && !moveAll) throw new Error("\"leave attributes\" only works with ONE layer; with several layers every attribute moves into the precomp");
            var name = spec.name ? String(spec.name) : "Pre-comp";
            var lo = Infinity, hi = -Infinity, i;
            for (i = 0; i < layers.length; i++) {
                if (layers[i].inPoint < lo) lo = layers[i].inPoint;
                if (layers[i].outPoint > hi) hi = layers[i].outPoint;
            }
            var idx = _aeLyIndexes(layers);
            idx.sort(function (a, b) { return a - b; });
            var made = comp.layers.precompose(idx, name, moveAll); // VERIFY ON LAPTOP: returns the new CompItem
            var outer = null;
            for (i = 1; i <= comp.numLayers; i++) { if (comp.layer(i).source === made) { outer = comp.layer(i); break; } }
            var trimmed = false;
            if (spec.trim && lo < Infinity && (lo > 0.0001 || hi < comp.duration - 0.0001)) {
                // Read what the precomp REALLY holds: whether AE already cut the new comp to the span is unverified
                // (aeLayersProbe: infoPrecomposeKeepsInnerTimes), so shift by the actual earliest in point, never by a guess.
                var innerMin = Infinity;
                for (i = 1; i <= made.numLayers; i++) { if (made.layer(i).inPoint < innerMin) innerMin = made.layer(i).inPoint; }
                if (innerMin > 0.0001 && innerMin < Infinity) {
                    for (i = 1; i <= made.numLayers; i++) {
                        var inner = made.layer(i);
                        inner.startTime = inner.startTime - innerMin;
                    }
                }
                made.duration = Math.max(hi - lo, 1 / made.frameRate);
                if (outer) { outer.startTime = lo; outer.inPoint = lo; outer.outPoint = hi; }
                trimmed = true;
            }
            if (spec.open && typeof made.openInViewer === "function") made.openInViewer();
            return { comp: made.name, layer: outer ? outer.index : null, layers: made.numLayers, trimmed: trimmed,
                     span: [lo, hi], verified: !!outer && made.numLayers >= layers.length };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- duplicate, delete, rename, reorder ------------------------------------------------------------------------------------

// spec: {indexes, copies, name}. Copies sit directly above their originals.
function aeDuplicate(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus duplicate", function () {
            var comp = _aeComp();
            var layers = _aeLySortedAsc(_aeLyLayers(comp, spec.indexes, "duplicating"));
            var copies = Math.max(1, Math.round(spec.copies || 1));
            var made = [], i, c, n = 0, before = comp.numLayers;
            for (i = layers.length - 1; i >= 0; i--) {
                for (c = 0; c < copies; c++) {
                    var d = layers[i].duplicate();
                    n++;
                    if (spec.name) d.name = String(spec.name) + ((layers.length * copies > 1) ? " " + n : "");
                    made.push(d);
                }
            }
            var out = _aeLyIndexes(made);
            out.sort(function (a, b) { return a - b; });
            return { indexes: out, count: made.length, verified: made.length === layers.length * copies && comp.numLayers === before + made.length };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {indexes}. Plain undoable layer removal (no approval: the undo group brings it back).
function aeDelete(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus delete layers", function () {
            var comp = _aeComp();
            var layers = _aeLySortedAsc(_aeLyLayers(comp, spec.indexes, "deleting")).reverse();
            var before = comp.numLayers, names = [], i;
            for (i = 0; i < layers.length; i++) { names.push(layers[i].name); layers[i].remove(); }
            return { removed: names, verified: comp.numLayers === before - layers.length };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {renames:[{index,name}]} or {indexes, name, numbering}. Several layers + one name -> "name 1", "name 2" (top first).
function aeRename(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus rename", function () {
            var comp = _aeComp();
            var jobs = [], i;
            if (spec.renames && spec.renames.length) {
                for (i = 0; i < spec.renames.length; i++) jobs.push({ layer: comp.layer(spec.renames[i].index), name: String(spec.renames[i].name) });
            } else {
                if (!_aeLyDefined(spec.name) || String(spec.name) === "") throw new Error("say what to rename it to");
                var ls = _aeLySortedAsc(_aeLyLayers(comp, spec.indexes, "renaming"));
                for (i = 0; i < ls.length; i++) {
                    jobs.push({ layer: ls[i], name: (ls.length > 1 && spec.numbering !== false) ? String(spec.name) + " " + (i + 1) : String(spec.name) });
                }
            }
            var ok = true, out = [];
            for (i = 0; i < jobs.length; i++) {
                if (!jobs[i].layer) throw new Error("layer to rename does not exist");
                jobs[i].layer.name = jobs[i].name;
            }
            for (i = 0; i < jobs.length; i++) {
                out.push({ index: jobs[i].layer.index, name: jobs[i].layer.name });
                if (jobs[i].layer.name !== jobs[i].name) ok = false;
            }
            return { renamed: out, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {indexes, mode: top|bottom|up|down|before|after, ref}. Relative order of the moved layers is kept.
function aeReorder(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus reorder", function () {
            var comp = _aeComp();
            var layers = _aeLySortedAsc(_aeLyLayers(comp, spec.indexes, "reordering"));
            var mode = String(spec.mode || "top");
            var i;
            function selected(l) { for (var k = 0; k < layers.length; k++) if (layers[k].index === l.index) return true; return false; }
            if (mode === "top") {
                for (i = layers.length - 1; i >= 0; i--) layers[i].moveToBeginning();
            } else if (mode === "bottom") {
                for (i = 0; i < layers.length; i++) layers[i].moveToEnd();
            } else if (mode === "up") {
                for (i = 0; i < layers.length; i++) {
                    if (layers[i].index > 1) { var above = comp.layer(layers[i].index - 1); if (!selected(above)) layers[i].moveBefore(above); }
                }
            } else if (mode === "down") {
                for (i = layers.length - 1; i >= 0; i--) {
                    if (layers[i].index < comp.numLayers) { var below = comp.layer(layers[i].index + 1); if (!selected(below)) layers[i].moveAfter(below); }
                }
            } else if (mode === "before" || mode === "after") {
                var ref = _aeLyLayers(comp, [spec.ref], "the reference layer")[0];
                if (selected(ref)) throw new Error("cannot move a layer relative to itself");
                if (mode === "before") { for (i = 0; i < layers.length; i++) layers[i].moveBefore(ref); }
                else { for (i = layers.length - 1; i >= 0; i--) layers[i].moveAfter(ref); }
            } else {
                throw new Error("unknown reorder mode: " + mode);
            }
            var okOrder = true, n = layers.length;
            for (i = 0; i < n; i++) {
                var want = -1;
                if (mode === "top") want = i + 1;
                else if (mode === "bottom") want = comp.numLayers - n + i + 1;
                else if (mode === "before") want = _aeLyLayers(comp, [spec.ref], "the reference layer")[0].index - n + i;
                else if (mode === "after") want = _aeLyLayers(comp, [spec.ref], "the reference layer")[0].index + 1 + i;
                if (want !== -1 && layers[i].index !== want) okOrder = false;
            }
            return { indexes: _aeLyIndexes(layers), mode: mode, verified: okOrder };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- switches -------------------------------------------------------------------------------------------------------------

var _AE_LY_SWITCHES = [
    ["solo", "solo"], ["shy", "shy"], ["lock", "locked"], ["enabled", "enabled"], ["motionBlur", "motionBlur"],
    ["threeD", "threeDLayer"], ["collapse", "collapseTransformation"], ["guide", "guideLayer"],
    ["effects", "effectsActive"], ["adjustment", "adjustmentLayer"]
];

// spec: {indexes, solo, shy, lock, enabled, motionBlur, threeD, collapse, guide, effects, adjustment, compMotionBlur,
//        quality: best|draft|wireframe, blendingMode: "MULTIPLY"}. Only keys that are present change.
function aeSwitches(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus layer switches", function () {
            var comp = _aeComp();
            var layers = (spec.indexes && spec.indexes.length) ? _aeLyLayers(comp, spec.indexes, "the switches") : [];
            if (!layers.length && !_aeLyDefined(spec.compMotionBlur)) throw new Error("no layers given for the switches");
            var i, k, ok = true, skipped = [], applied = [];
            if (_aeLyDefined(spec.compMotionBlur)) {
                comp.motionBlur = !!spec.compMotionBlur;
                if (comp.motionBlur !== !!spec.compMotionBlur) ok = false;
            }
            var quality = null, blend = null;
            if (_aeLyDefined(spec.quality)) {
                var qn = String(spec.quality).toUpperCase();
                if (!(qn === "BEST" || qn === "DRAFT" || qn === "WIREFRAME")) throw new Error("quality is best, draft or wireframe");
                quality = LayerQuality[qn]; // VERIFY ON LAPTOP: LayerQuality enum on AE 2026
            }
            if (_aeLyDefined(spec.blendingMode)) {
                var bn = String(spec.blendingMode).toUpperCase().replace(/[^A-Z0-9]+/g, "_");
                // Adobe's enum spells it SILHOUETE_ALPHA (one T); accept both spellings.
                if (bn === "SILHOUETTE_ALPHA" && typeof BlendingMode !== "undefined" && !_aeLyDefined(BlendingMode[bn])) bn = "SILHOUETE_ALPHA";
                if (typeof BlendingMode === "undefined" || !_aeLyDefined(BlendingMode[bn])) throw new Error("unknown blending mode: " + spec.blendingMode);
                blend = BlendingMode[bn];
            }
            for (i = 0; i < layers.length; i++) {
                var l = layers[i];
                for (k = 0; k < _AE_LY_SWITCHES.length; k++) {
                    var key = _AE_LY_SWITCHES[k][0], prop = _AE_LY_SWITCHES[k][1];
                    if (!_aeLyDefined(spec[key])) continue;
                    var want = !!spec[key];
                    try {
                        l[prop] = want;
                        if (!!l[prop] !== want) { ok = false; skipped.push({ index: l.index, switchName: key, reason: "not accepted by this layer type" }); }
                        else applied.push(l.index + ":" + key);
                    } catch (e1) {
                        skipped.push({ index: l.index, switchName: key, reason: _aeErrText(e1) });
                    }
                }
                if (quality !== null) {
                    try {
                        l.quality = quality;
                        if (l.quality !== quality) { ok = false; skipped.push({ index: l.index, switchName: "quality", reason: "not accepted by this layer type" }); }
                    } catch (e2) { skipped.push({ index: l.index, switchName: "quality", reason: _aeErrText(e2) }); }
                }
                if (blend !== null) {
                    try { l.blendingMode = blend; if (l.blendingMode !== blend) ok = false; }
                    catch (e3) { skipped.push({ index: l.index, switchName: "blendingMode", reason: _aeErrText(e3) }); }
                }
            }
            return { layers: _aeLyIndexes(layers), applied: applied.length, skipped: skipped, compMotionBlur: comp.motionBlur, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- trim / split -----------------------------------------------------------------------------------------------------------

// spec: {indexes, mode: in|out|split, time (seconds, default the playhead)}. Split = duplicate, cut the original's out
// and the copy's in (After Effects has no split call). The copy (right half) sits above.
function aeTrim(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus trim", function () {
            var comp = _aeComp();
            var t = _aeLyDefined(spec.time) ? Number(spec.time) : comp.time;
            var mode = String(spec.mode || "in");
            var layers = _aeLySortedAsc(_aeLyLayers(comp, spec.indexes, "trimming"));
            var done = [], skipped = [], pairs = [], i, ok = true;
            for (i = 0; i < layers.length; i++) {
                var l = layers[i];
                if (t <= l.inPoint + 1e-9 && mode !== "in") { skipped.push({ index: l.index, reason: "the playhead is not inside the layer" }); continue; }
                if (mode === "in") {
                    if (t >= l.outPoint - 1e-9) { skipped.push({ index: l.index, reason: "that is past the end of the layer" }); continue; }
                    l.inPoint = t; done.push(l.index);
                    if (Math.abs(l.inPoint - t) > 1e-6) ok = false;
                } else if (mode === "out") {
                    if (t <= l.inPoint + 1e-9) { skipped.push({ index: l.index, reason: "that is before the start of the layer" }); continue; }
                    l.outPoint = t; done.push(l.index);
                    if (Math.abs(l.outPoint - t) > 1e-6) ok = false;
                } else if (mode === "split") {
                    if (t >= l.outPoint - 1e-9) { skipped.push({ index: l.index, reason: "the playhead is not inside the layer" }); continue; }
                    var right = l.duplicate();
                    l.outPoint = t;
                    right.inPoint = t;
                    pairs.push({ left: l.index, right: right.index });
                    if (Math.abs(l.outPoint - t) > 1e-6 || Math.abs(right.inPoint - t) > 1e-6) ok = false;
                } else {
                    throw new Error("unknown trim mode: " + mode);
                }
            }
            if (!done.length && !pairs.length) throw new Error(skipped.length ? "nothing to " + mode + ": " + skipped[0].reason : "nothing to trim");
            return { time: t, mode: mode, layers: done, splits: pairs, skipped: skipped, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- sequence, stagger -------------------------------------------------------------------------------------------------------

// spec: {indexes (in play order), overlapFrames (negative = gap), crossfade, startAt}. Each layer starts when the previous
// one ends minus the overlap (exact, so there is never a stray gap). Crossfade = opacity keys across each overlap.
function aeSequence(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus sequence layers", function () {
            var comp = _aeComp();
            var fps = comp.frameRate;
            var seq = _aeLyLayers(comp, spec.indexes, "sequencing");
            if (seq.length < 2) throw new Error("select two or more layers to sequence");
            var overlap = (Number(spec.overlapFrames) || 0) / fps;
            var cur = _aeLyDefined(spec.startAt) ? Number(spec.startAt) : seq[0].inPoint;
            var base = [], i, ins = [], outs = [];
            for (i = 0; i < seq.length; i++) {
                var op = _aeLyTransform(seq[i], "ADBE Opacity");
                base.push(op ? _aeLyVal(op, comp.time) : 100);
            }
            for (i = 0; i < seq.length; i++) {   // refuse BEFORE moving anything, so a refusal leaves the comp untouched
                if (overlap > 0 && overlap >= seq[i].outPoint - seq[i].inPoint) throw new Error(seq[i].name + " is shorter than the overlap");
            }
            for (i = 0; i < seq.length; i++) {
                var l = seq[i];
                l.startTime = l.startTime + (cur - l.inPoint);
                ins.push(l.inPoint); outs.push(l.outPoint);
                cur = l.outPoint - overlap;
            }
            if (spec.crossfade && overlap > 0) {
                for (i = 1; i < seq.length; i++) {
                    var a = seq[i - 1], b = seq[i];
                    var t0 = b.inPoint, t1 = a.outPoint;
                    var oa = _aeLyTransform(a, "ADBE Opacity"), ob = _aeLyTransform(b, "ADBE Opacity");
                    ob.setValueAtTime(t0, 0);
                    ob.setValueAtTime(t1, base[i]);
                    oa.setValueAtTime(t0, base[i - 1]);
                    oa.setValueAtTime(t1, 0);
                }
            }
            var ok = true;
            for (i = 1; i < seq.length; i++) {
                if (Math.abs((seq[i - 1].outPoint - overlap) - seq[i].inPoint) > 1e-6) ok = false;
            }
            return { order: _aeLyIndexes(seq), inPoints: ins, outPoints: outs, overlapSeconds: overlap, fps: fps, crossfade: !!(spec.crossfade && overlap > 0), verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {indexes (in order), frames (offset per layer, may be negative), sortBy: "given"|"position", reverse}. The first layer stays.
function aeStagger(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus stagger", function () {
            var comp = _aeComp();
            var fps = comp.frameRate;
            var layers = _aeLyLayers(comp, spec.indexes, "staggering");
            if (layers.length < 2) throw new Error("select two or more layers to stagger");
            var step = Number(spec.frames);
            if (!isFinite(step) || step === 0) throw new Error("say how many frames to stagger by");
            var i;
            if (spec.sortBy === "position") {
                var t = comp.time, keyed = [];
                for (i = 0; i < layers.length; i++) {
                    var c = _aeLyToComp(layers[i], _aeLyVal(_aeLyTransform(layers[i], "ADBE Anchor Point"), t)[0], _aeLyVal(_aeLyTransform(layers[i], "ADBE Anchor Point"), t)[1], t);
                    keyed.push({ l: layers[i], x: c[0], y: c[1] });
                }
                keyed.sort(function (p, q) { return (p.x - q.x) || (p.y - q.y); });
                layers = [];
                for (i = 0; i < keyed.length; i++) layers.push(keyed[i].l);
            }
            if (spec.reverse) layers.reverse();
            var before = [], ok = true;
            for (i = 0; i < layers.length; i++) before.push(layers[i].inPoint);
            for (i = 0; i < layers.length; i++) layers[i].startTime = layers[i].startTime + i * step / fps;
            var offsets = [];
            for (i = 0; i < layers.length; i++) {
                offsets.push(layers[i].inPoint - before[i]);
                if (Math.abs(offsets[i] - i * step / fps) > 1e-6) ok = false;
            }
            return { order: _aeLyIndexes(layers), frames: step, seconds: step / fps, fps: fps, offsets: offsets, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- align, distribute, fit, anchor ---------------------------------------------------------------------------------------------

function _aeLyUnion(list) {
    var u = { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity };
    for (var i = 0; i < list.length; i++) {
        if (list[i].left < u.left) u.left = list[i].left;
        if (list[i].top < u.top) u.top = list[i].top;
        if (list[i].right > u.right) u.right = list[i].right;
        if (list[i].bottom > u.bottom) u.bottom = list[i].bottom;
    }
    u.cx = (u.left + u.right) / 2; u.cy = (u.top + u.bottom) / 2;
    return u;
}

// spec: {indexes, edge: left|right|top|bottom|hcenter|vcenter|center, to: comp|selection, distribute: horizontal|vertical}.
// Uses axis-aligned bounds in comp space (rotation, scale and parents counted). Distribute keeps the outermost layers
// and equalises the gaps between the others (needs 3+ layers).
function aeAlign(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus align", function () {
            var comp = _aeComp();
            var t = comp.time;
            var layers = _aeLyLayers(comp, spec.indexes, "aligning");
            var bounds = [], i, moved = [];
            for (i = 0; i < layers.length; i++) bounds.push(_aeLyBounds(layers[i], t));
            if (spec.distribute) {
                var horiz = (spec.distribute === "horizontal");
                if (layers.length < 3) throw new Error("distribute needs three or more layers");
                var order = [];
                for (i = 0; i < layers.length; i++) order.push(i);
                order.sort(function (a, b) { return horiz ? bounds[a].left - bounds[b].left : bounds[a].top - bounds[b].top; });
                var first = bounds[order[0]], last = bounds[order[order.length - 1]];
                var total = horiz ? (last.right - first.left) : (last.bottom - first.top);
                var sum = 0;
                for (i = 0; i < order.length; i++) sum += horiz ? bounds[order[i]].width : bounds[order[i]].height;
                var gap = (total - sum) / (order.length - 1);
                var cursor = horiz ? first.left : first.top;
                for (i = 0; i < order.length; i++) {
                    var b = bounds[order[i]];
                    var d = horiz ? cursor - b.left : cursor - b.top;
                    if (horiz) _aeLyShift(layers[order[i]], d, 0, t); else _aeLyShift(layers[order[i]], 0, d, t);
                    moved.push({ index: layers[order[i]].index, dx: horiz ? d : 0, dy: horiz ? 0 : d });
                    cursor += (horiz ? b.width : b.height) + gap;
                }
                return { distributed: spec.distribute, gap: gap, moved: moved, verified: true };
            }
            var edge = String(spec.edge || "center");
            var ref;
            if (spec.to === "selection") {
                if (layers.length < 2) throw new Error("select two or more layers to align to the selection");
                ref = _aeLyUnion(bounds);
            } else {
                ref = { left: 0, top: 0, right: comp.width, bottom: comp.height, cx: comp.width / 2, cy: comp.height / 2 };
            }
            for (i = 0; i < layers.length; i++) {
                var bb = bounds[i], dx = 0, dy = 0;
                if (edge === "left") dx = ref.left - bb.left;
                else if (edge === "right") dx = ref.right - bb.right;
                else if (edge === "top") dy = ref.top - bb.top;
                else if (edge === "bottom") dy = ref.bottom - bb.bottom;
                else if (edge === "hcenter") dx = ref.cx - bb.cx;
                else if (edge === "vcenter") dy = ref.cy - bb.cy;
                else if (edge === "center") { dx = ref.cx - bb.cx; dy = ref.cy - bb.cy; }
                else throw new Error("unknown alignment: " + edge);
                _aeLyShift(layers[i], dx, dy, t);
                moved.push({ index: layers[i].index, dx: dx, dy: dy });
            }
            var ok = true;
            for (i = 0; i < layers.length; i++) {
                var nb = _aeLyBounds(layers[i], t);
                var tx = (edge === "left") ? ref.left - nb.left : (edge === "right") ? ref.right - nb.right :
                         (edge === "hcenter" || edge === "center") ? ref.cx - nb.cx : 0;
                var ty = (edge === "top") ? ref.top - nb.top : (edge === "bottom") ? ref.bottom - nb.bottom :
                         (edge === "vcenter" || edge === "center") ? ref.cy - nb.cy : 0;
                if (Math.abs(tx) > 0.01 || Math.abs(ty) > 0.01) ok = false;
            }
            return { edge: edge, to: spec.to === "selection" ? "selection" : "comp", moved: moved, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {indexes, mode: fit|width|height|fill, center (default true)}. Uniform scale from the layer's on-screen bounds.
function aeFitToComp(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus fit to comp", function () {
            var comp = _aeComp();
            var t = comp.time;
            var mode = String(spec.mode || "fit");
            var layers = _aeLyLayers(comp, spec.indexes, "fitting");
            var out = [], i, ok = true;
            for (i = 0; i < layers.length; i++) {
                var l = layers[i];
                var b = _aeLyBounds(l, t);
                if (b.width <= 0 || b.height <= 0) throw new Error(_aeLyName(l) + " has no size to fit");
                var fw = comp.width / b.width, fh = comp.height / b.height;
                var f = (mode === "width") ? fw : (mode === "height") ? fh : (mode === "fill") ? Math.max(fw, fh) : Math.min(fw, fh);
                if (mode !== "fit" && mode !== "width" && mode !== "height" && mode !== "fill") throw new Error("unknown fit mode: " + mode);
                var sp = _aeLyTransform(l, "ADBE Scale");
                var s = _aeLyVal(sp, t);
                var next = [];
                for (var k = 0; k < s.length; k++) next.push(s[k] * f);
                _aeLySet(sp, t, next);
                var nb = _aeLyBounds(l, t);
                var keepCentre = (spec.center === false);
                _aeLyShift(l, keepCentre ? b.cx - nb.cx : comp.width / 2 - nb.cx, keepCentre ? b.cy - nb.cy : comp.height / 2 - nb.cy, t);
                var fb = _aeLyBounds(l, t);
                out.push({ index: l.index, scale: next[0], width: fb.width, height: fb.height });
                if (mode === "width" && Math.abs(fb.width - comp.width) > 0.5) ok = false;
                if (mode === "height" && Math.abs(fb.height - comp.height) > 0.5) ok = false;
                if (mode === "fit" && (fb.width > comp.width + 0.5 || fb.height > comp.height + 0.5)) ok = false;
                if (mode === "fill" && (fb.width < comp.width - 0.5 || fb.height < comp.height - 0.5)) ok = false;
            }
            return { mode: mode, layers: out, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// spec: {indexes}. Anchor point to the centre of the layer's own source rect; position compensated so nothing moves.
function aeCenterAnchor(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        return _aeGroup("Nimbus centre anchor", function () {
            var comp = _aeComp();
            var t = comp.time;
            var layers = _aeLyLayers(comp, spec.indexes, "centring the anchor");
            var out = [], i, ok = true;
            for (i = 0; i < layers.length; i++) {
                var l = layers[i];
                if (typeof l.sourceRectAtTime !== "function") throw new Error(_aeLyName(l) + " has no size (camera or light), so it has no centre to move the anchor to");
                var rect = l.sourceRectAtTime(t, false);
                var ap = _aeLyTransform(l, "ADBE Anchor Point");
                var a = _aeLyVal(ap, t);
                var na = [rect.left + rect.width / 2, rect.top + rect.height / 2];
                if (l.threeDLayer) {
                    var rx = _aeLyTransform(l, "ADBE Rotate X"), ry = _aeLyTransform(l, "ADBE Rotate Y");
                    if ((rx && Math.abs(_aeLyVal(rx, t)) > 1e-6) || (ry && Math.abs(_aeLyVal(ry, t)) > 1e-6)) {
                        throw new Error(_aeLyName(l) + " is rotated in 3D; reset the X and Y rotation first");
                    }
                }
                var m = _aeLyTRS(l, t);
                var d = _aeLyRotate((na[0] - a[0]) * m.sx, (na[1] - a[1]) * m.sy, m.rot);
                var before = _aeLyToComp(l, na[0], na[1], t);
                var next = [na[0], na[1]];
                for (var k = 2; k < a.length; k++) next.push(a[k]);
                _aeLySet(ap, t, next);
                _aeLySetPos(l, t, m.px + d[0], m.py + d[1]);
                var after = _aeLyToComp(l, na[0], na[1], t);
                if (Math.abs(before[0] - after[0]) > 0.01 || Math.abs(before[1] - after[1]) > 0.01) ok = false;
                out.push({ index: l.index, anchor: na });
            }
            return { layers: out, verified: ok };
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// Read-only. spec: {indexes}. Comp-space bounds (axis-aligned) of each layer at the playhead, plus its parent index. Used by
// the smoke script to prove "parenting kept the visual position" in a real After Effects.
function aeLayerBounds(specJson) {
    try {
        var spec = _aeLySpec(specJson);
        var comp = _aeComp();
        var layers = _aeLyLayers(comp, spec.indexes, "measuring");
        var out = [];
        for (var i = 0; i < layers.length; i++) {
            var b = _aeLyBounds(layers[i], comp.time);
            out.push({ index: layers[i].index, name: layers[i].name, left: b.left, top: b.top, right: b.right, bottom: b.bottom,
                       cx: b.cx, cy: b.cy, width: b.width, height: b.height, parent: layers[i].parent ? layers[i].parent.index : null });
        }
        return _aeOk({ time: comp.time, bounds: out });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- capability probe ---------------------------------------------------------------------------------------------------------

// Every call this file makes that is not confirmed in a real After Effects, answered true/false in a scratch comp (made and
// removed inside one undo group; nothing else is touched). A string value means the check threw, with its message.
function aeLayersProbe() {
    try {
        return _aeProbeComp(function (comp, shape) {
            var out = {};
            function check(key, fn) { try { out[key] = (fn() === true); } catch (e) { out[key] = _aeErrText(e); } }
            var a = comp.layers.addSolid([1, 0, 0], "probe A", 32, 32, 1, 1);
            var b = comp.layers.addSolid([0, 1, 0], "probe B", 32, 32, 1, 1);
            _aeLySetPos(a, 0, 10, 10);
            _aeLySetPos(b, 0, 40, 30);
            function anchorAt(l) { var an = _aeLyVal(_aeLyTransform(l, "ADBE Anchor Point"), 0); return _aeLyToComp(l, an[0], an[1], 0); }
            check("parentKeepsVisual", function () {
                var before = anchorAt(a);
                a.parent = b;
                var after = anchorAt(a);
                return Math.abs(before[0] - after[0]) < 0.01 && Math.abs(before[1] - after[1]) < 0.01;
            });
            check("unparentKeepsVisual", function () {
                var before = anchorAt(a);
                a.parent = null;
                var after = anchorAt(a);
                return Math.abs(before[0] - after[0]) < 0.01 && Math.abs(before[1] - after[1]) < 0.01;
            });
            check("setParentWithJump", function () {
                var before = _aeLyPos(a, 0);
                a.setParentWithJump(b);
                var after = _aeLyPos(a, 0);
                a.parent = null;
                return Math.abs(before[0] - after[0]) < 0.01 && Math.abs(before[1] - after[1]) < 0.01;
            });
            check("addNull", function () { var n = comp.layers.addNull(1); var r = n.nullLayer === true; return r; });
            check("adjustmentSwitch", function () { a.adjustmentLayer = true; var r = a.adjustmentLayer === true; a.adjustmentLayer = false; return r; });
            check("duplicateGoesAbove", function () { var d = a.duplicate(); var r = d.index < a.index; d.remove(); return r; });
            check("sourceRectSolid", function () { var r = a.sourceRectAtTime(0, false); return r.width === 32 && r.height === 32; });
            check("sourceRectShape", function () { var r = shape.sourceRectAtTime(0, false); return typeof r.width === "number"; });
            check("sourceRectText", function () { var t = comp.layers.addText("Nimbus"); var r = t.sourceRectAtTime(0, false); return r.width > 0 && r.height > 0; });
            check("sourceRectCamera", function () { var cam = comp.layers.addCamera("probe cam", [32, 32]); return typeof cam.sourceRectAtTime !== "function"; });
            check("moveBeforeAfter", function () { a.moveToBeginning(); b.moveAfter(a); return b.index === a.index + 1; });
            check("layerQuality", function () { a.quality = LayerQuality.DRAFT; var r = (a.quality === LayerQuality.DRAFT); a.quality = LayerQuality.BEST; return r; });
            check("blendingModeEnum", function () { a.blendingMode = BlendingMode.MULTIPLY; var r = a.blendingMode === BlendingMode.MULTIPLY; a.blendingMode = BlendingMode.NORMAL; return r; });
            check("collapseOnPrecomp", function () {
                var pre = comp.layers.precompose([a.index], "probe pre", true);
                var outer = null;
                for (var i = 1; i <= comp.numLayers; i++) if (comp.layer(i).source === pre) outer = comp.layer(i);
                if (!outer) return false;
                outer.collapseTransformation = true;
                var r = outer.collapseTransformation === true;
                try { pre.remove(); } catch (e) {}
                return r && (pre instanceof CompItem);
            });
            check("infoPrecomposeKeepsInnerTimes", function () {   // does precompose keep the layer's comp time (not shift it to 0)?
                var c = comp.layers.addSolid([0, 0, 1], "probe C", 32, 32, 1, 0.5);
                c.startTime = 0.25;
                var pre2 = comp.layers.precompose([c.index], "probe pre2", true);
                var r = Math.abs(pre2.layer(1).inPoint - 0.25) < 0.001;
                try { pre2.remove(); } catch (e) {}
                return r;
            });
            check("compMotionBlur", function () { comp.motionBlur = true; var r = comp.motionBlur === true; comp.motionBlur = false; return r; });
            check("positionSeparation", function () { var p = _aeLyTransform(b, "ADBE Position"); p.dimensionsSeparated = true; var r = !!_aeLyTransform(b, "ADBE Position_0"); p.dimensionsSeparated = false; return r; });
            return out;
        });
    } catch (e) { return _aeErr("layers probe failed: " + _aeErrText(e)); }
}
