// [A14] Vector shapes for After Effects: ONE generic builder, aeShapeBuild(specJson), that turns a JSON tree into a shape layer
// (presets are data, see ae/shapes.py). ES3 only (no let/const/arrows/forEach/indexOf, no .in property access: use ["in"]).
// Every mutation runs inside _aeGroup, so one call is one undo entry.
//
// Host functions (each takes one JSON string, or an object, or {specJson: "..."}):
//   aeShapeBounds(spec)   {layer, time} -> the layer's sourceRectAtTime mapped to COMP pixels through position, anchor and scale
//                         (rotation and parents are ignored: `rotated` says so). Read only.
//   aeShapeBuild(spec)    tree -> a new shape layer. Returns {layer, name, contents (read back), verified, warnings, text}.
//   aeShapeModify(spec)   {op: stroke_width|color|animate_out, layers: [idx], factor|width, color, start, duration}
//   aeShapeRead(spec)     {layer, props: bool} -> contents as matchNames (smoke checks record the table with it)
//   aeShapeProbe()        capability table: which match names and calls this After Effects accepts (scratch layer, removed again)
//   aeShapeSmokeText()    add a scratch text layer to the active comp (smoke checks)
//
// The tree (see ae/shapes.py): {name, layer: {target, place, parent, inPoint, outPoint}, contents: [group...], text}.
//   group = {type:"group", name, transform:{position,anchor,scale,rotation,opacity}, contents:[node...]}
//   node  = {type: rect|ellipse|star|path|stroke|fill|gfill|trim|repeater|roundcorners|offset|wiggle|merge, name?, ...fields}
//   value = number | [..] | {keys:[{t,v,interp?,ease?:{in,out}}]} | {v, expr} | {expr}
// The new layer sits at position 0,0 / anchor 0,0, so every coordinate in the tree is a comp pixel.
//
// STALE REFERENCES: after ANY addProperty on a group, every property object fetched from that group before it may be dead.
// So nothing here keeps a reference across an add: items are found again by propertyIndex (right after the add) and containers
// are walked again from the layer by index path (_aeShContainer) before each use.
//
// VERIFY ON LAPTOP (documented but never run against 2026; each is also in aeShapeProbe and tools/smoke_checks/ae_shapes.py):
//   - where addProperty puts a new item (top or bottom of the group): handled either way with PropertyBase.moveTo(index)
//   - match names: the star's "Roundess" spelling, Wiggle Paths ("ADBE Vector Filter - Wiggler" is tried first, then the
//     "Wiggle Paths" form, and its fields are found by display name), the repeater transform group, dash / gap names,
//     "ADBE Vector Merge Type" values (1 merge, 2 add, 3 subtract, 4 intersect, 5 exclude)
//   - gradient colours cannot be set by script (the gradient fill gets AE's default ramp: reported as a warning)
//   - colour properties take [r, g, b, 1]; new shape layer position defaults (set to 0,0 here)
//   - parent assignment keeps the visual transform; layer.moveBefore / moveAfter / moveToEnd on a fresh layer
//   - setInterpolationTypeAtKey before setTemporalEaseAtKey with arrays of 1 (1-D, spatial) or 2 (scale) elements
//   - property.expression assignment on vector properties; expressionError is only read, never trusted
//   - text layer: TextDocument fillColor / justification, anchor set from sourceRectAtTime

var _AE_SH_ITEMS = {
    rect: ["ADBE Vector Shape - Rect"],
    ellipse: ["ADBE Vector Shape - Ellipse"],
    star: ["ADBE Vector Shape - Star"],
    path: ["ADBE Vector Shape - Group"],
    stroke: ["ADBE Vector Graphic - Stroke"],
    fill: ["ADBE Vector Graphic - Fill"],
    gfill: ["ADBE Vector Graphic - G-Fill"],
    trim: ["ADBE Vector Filter - Trim"],
    repeater: ["ADBE Vector Filter - Repeater"],
    roundcorners: ["ADBE Vector Filter - RC"],
    offset: ["ADBE Vector Filter - Offset"],
    wiggle: ["ADBE Vector Filter - Wiggler", "ADBE Vector Filter - Wiggle Paths"],
    merge: ["ADBE Vector Filter - Merge"],
    group: ["ADBE Vector Group"]
};

// field, candidate match names, kind (vec | num | color | cap | join | gtype | mergemode | startype), optional display name fallback
var _AE_SH_FIELDS = {
    rect: [["size", ["ADBE Vector Rect Size"], "vec"], ["position", ["ADBE Vector Rect Position"], "vec"],
           ["roundness", ["ADBE Vector Rect Roundness"], "num"]],
    ellipse: [["size", ["ADBE Vector Ellipse Size"], "vec"], ["position", ["ADBE Vector Ellipse Position"], "vec"]],
    star: [["polygon", ["ADBE Vector Star Type"], "startype"], ["points", ["ADBE Vector Star Points"], "num"],
           ["position", ["ADBE Vector Star Position"], "vec"], ["inner", ["ADBE Vector Star Inner Radius"], "num"],
           ["outer", ["ADBE Vector Star Outer Radius"], "num"],
           ["innerRoundness", ["ADBE Vector Star Inner Roundess", "ADBE Vector Star Inner Roundness"], "num"],
           ["outerRoundness", ["ADBE Vector Star Outer Roundess", "ADBE Vector Star Outer Roundness"], "num"],
           ["rotation", ["ADBE Vector Star Rotation"], "num"]],
    stroke: [["color", ["ADBE Vector Stroke Color"], "color"], ["width", ["ADBE Vector Stroke Width"], "num"],
             ["opacity", ["ADBE Vector Stroke Opacity"], "num"], ["cap", ["ADBE Vector Stroke Line Cap"], "cap"],
             ["join", ["ADBE Vector Stroke Line Join"], "join"]],
    fill: [["color", ["ADBE Vector Fill Color"], "color"], ["opacity", ["ADBE Vector Fill Opacity"], "num"]],
    gfill: [["gradient", ["ADBE Vector Grad Type"], "gtype"], ["start", ["ADBE Vector Grad Start Pt"], "vec"],
            ["end", ["ADBE Vector Grad End Pt"], "vec"], ["opacity", ["ADBE Vector Grad Opacity"], "num"]],
    trim: [["start", ["ADBE Vector Trim Start"], "num"], ["end", ["ADBE Vector Trim End"], "num"],
           ["offset", ["ADBE Vector Trim Offset"], "num"]],
    repeater: [["copies", ["ADBE Vector Repeater Copies"], "num"], ["offset", ["ADBE Vector Repeater Offset"], "num"]],
    roundcorners: [["radius", ["ADBE Vector RoundCorner Radius"], "num"]],
    offset: [["amount", ["ADBE Vector Offset Amount"], "num"], ["join", ["ADBE Vector Offset Line Join"], "num"],
             ["miter", ["ADBE Vector Offset Miter Limit"], "num"]],
    wiggle: [["size", [], "num", "Size"], ["detail", [], "num", "Detail"], ["points", [], "num", "Points"],
             ["correlation", [], "num", "Correlation"], ["wigglesPerSecond", [], "num", "Wiggles/Second"],
             ["temporalPhase", [], "num", "Temporal Phase"], ["spatialPhase", [], "num", "Spatial Phase"],
             ["seed", [], "num", "Random Seed"]],
    merge: [["mode", ["ADBE Vector Merge Type"], "mergemode"]]
};

var _AE_SH_REPEATER_XFORM = [["position", ["ADBE Vector Repeater Position"], "vec"], ["rotation", ["ADBE Vector Repeater Rotation"], "num"],
                             ["scale", ["ADBE Vector Repeater Scale"], "vec"], ["startOpacity", ["ADBE Vector Repeater Opacity 1"], "num"],
                             ["endOpacity", ["ADBE Vector Repeater Opacity 2"], "num"], ["anchor", ["ADBE Vector Repeater Anchor"], "vec"]];

var _AE_SH_GROUP_XFORM = [["anchor", ["ADBE Vector Anchor"], "vec"], ["position", ["ADBE Vector Position"], "vec"],
                          ["scale", ["ADBE Vector Scale"], "vec"], ["rotation", ["ADBE Vector Rotation"], "num"],
                          ["opacity", ["ADBE Vector Group Opacity"], "num"]];

var _AE_SH_ENUMS = {
    cap: {butt: 1, round: 2, square: 3, projecting: 3},
    join: {miter: 1, round: 2, bevel: 3},
    gtype: {linear: 1, radial: 2},
    mergemode: {merge: 1, add: 2, subtract: 3, intersect: 4, exclude: 5}
};

// ---------------------------------------------------------------- small helpers

function _aeShIsArr(v) { return Object.prototype.toString.call(v) === "[object Array]"; }

function _aeShSpec(a) {
    var o = a;
    if (o && typeof o === "object" && !_aeShIsArr(o) && o.specJson !== undefined) { o = o.specJson; }
    if (typeof o === "string") { o = o ? JSON.parse(o) : {}; }
    return (o && typeof o === "object") ? o : {};
}

function _aeShDef(v) { return v !== undefined && v !== null; }

function _aeShHas(list, v) {
    var i;
    for (i = 0; i < list.length; i++) { if (list[i] === v) { return true; } }
    return false;
}

function _aeShProp(parent, names) {
    var i, p;
    for (i = 0; i < names.length; i++) {
        p = _aeTry(function () { return parent.property(names[i]); }, null);
        if (p) { return p; }
    }
    return null;
}

function _aeShPropByName(parent, display) {
    var n = _aeTry(function () { return parent.numProperties; }, 0), i, p;
    for (i = 1; i <= n; i++) {
        p = _aeTry(function () { return parent.property(i); }, null);
        if (p && p.name === display) { return p; }
    }
    return null;
}

function _aeShNames(parent) {
    var out = [], n = _aeTry(function () { return parent.numProperties; }, 0), i, p;
    for (i = 1; i <= n; i++) {
        p = _aeTry(function () { return parent.property(i); }, null);
        if (p) { out.push(p.matchName); }
    }
    return out;
}

// ---------------------------------------------------------------- walking: containers are found again from the layer every time

// contents container for an index path: [] = the layer's root, [3] = group at index 3 of the root, [3, 1] = group 1 inside it, ...
function _aeShContainer(layer, path) {
    var c = layer.property("ADBE Root Vectors Group"), i;
    for (i = 0; i < path.length; i++) {
        c = c.property(path[i]).property("ADBE Vectors Group");
    }
    return c;
}

// Add matchName to the container so that it ends at `want` (1-based). Returns the index it really ended at.
// addProperty returns the new item: its propertyIndex is read at once, before anything else can invalidate it.
function _aeShAddItem(layer, path, matchNames, want, W) {
    var container = _aeShContainer(layer, path), i, item = null, used = null, err = "";
    for (i = 0; i < matchNames.length && !item; i++) {
        try {
            item = container.addProperty(matchNames[i]);
            used = matchNames[i];
        } catch (e) { err = _aeErrText(e); item = null; }
    }
    if (!item) { throw new Error("After Effects would not add " + matchNames[0] + " (" + err + ")"); }
    var idx = item.propertyIndex;
    if (idx !== want) {
        try {
            item.moveTo(want);                                      // VERIFY ON LAPTOP: PropertyBase.moveTo on a vector item
            idx = want;
        } catch (e2) {
            W.push("could not move " + used + " to position " + want + " (" + _aeErrText(e2) + "); it stays at " + idx);
        }
    }
    var got = _aeShContainer(layer, path).property(idx);
    if (!got || got.matchName !== used) { throw new Error("added " + used + " but found " + (got ? got.matchName : "nothing") + " at " + idx); }
    return idx;
}

function _aeShItem(layer, path, idx) { return _aeShContainer(layer, path).property(idx); }

// ---------------------------------------------------------------- values

function _aeShConv(kind, v) {
    var e = _AE_SH_ENUMS[kind];
    if (kind === "color") { return [Number(v[0]), Number(v[1]), Number(v[2]), (v.length > 3 ? Number(v[3]) : 1)]; }   // VERIFY ON LAPTOP
    if (kind === "startype") { return v ? 2 : 1; }                       // 1 star, 2 polygon
    if (e) { return (typeof v === "string") ? (e[v] || e[String(v).toLowerCase()] || 1) : Number(v); }
    if (kind === "vec") { return v; }
    return Number(v);
}

function _aeShDims(prop) {
    var t = _aeTry(function () { return prop.propertyValueType; }, null);
    if (t === PropertyValueType.TwoD_SPATIAL || t === PropertyValueType.ThreeD_SPATIAL) { return 1; }
    if (t === PropertyValueType.TwoD) { return 2; }
    if (t === PropertyValueType.ThreeD) { return 3; }
    if (t === PropertyValueType.COLOR) { return 4; }
    return 1;
}

function _aeShEaseArr(list, dims) {
    var out = [], i, e;
    if (!list || !list.length) { list = [{speed: 0, influence: 33.33}]; }
    for (i = 0; i < dims; i++) {
        e = list[i < list.length ? i : list.length - 1];
        out.push(new KeyframeEase(Number(e.speed), Math.max(0.1, Math.min(100, Number(e.influence)))));
    }
    return out;
}

function _aeShInterp(name) {
    if (name === "linear") { return KeyframeInterpolationType.LINEAR; }
    if (name === "hold") { return KeyframeInterpolationType.HOLD; }
    return KeyframeInterpolationType.BEZIER;
}

function _aeShKeys(prop, keys, kind, W, label) {
    var i, n = keys.length, ok = true, dims = _aeShDims(prop);
    for (i = 0; i < n; i++) { prop.setValueAtTime(Number(keys[i].t), _aeShConv(kind, keys[i].v)); }   // never setValue on keyed props
    if (prop.numKeys !== n) { W.push(label + ": expected " + n + " keys, found " + prop.numKeys); return false; }
    for (i = 0; i < n; i++) {
        try {                                                         // VERIFY ON LAPTOP: interpolation set before the ease arrays
            var interp = _aeShInterp(keys[i].interp);
            prop.setInterpolationTypeAtKey(i + 1, interp, interp);
            if (keys[i].ease && keys[i].interp !== "linear" && keys[i].interp !== "hold") {
                prop.setTemporalEaseAtKey(i + 1, _aeShEaseArr(keys[i].ease["in"], dims), _aeShEaseArr(keys[i].ease.out, dims));
            }
        } catch (e) { W.push(label + ": key " + (i + 1) + " ease not applied (" + _aeErrText(e) + ")"); ok = false; }
    }
    return ok;
}

function _aeShApply(prop, v, kind, W, label) {
    if (!_aeShDef(v)) { return; }
    if (typeof v === "object" && !_aeShIsArr(v)) {
        if (v.keys) { _aeShKeys(prop, v.keys, kind, W, label); return; }
        if (_aeShDef(v.v)) { prop.setValue(_aeShConv(kind, v.v)); }
        if (v.expr) {
            try {
                if (prop.canSetExpression === false) { W.push(label + ": expressions are not allowed on this property"); return; }
                prop.expression = String(v.expr);                     // VERIFY ON LAPTOP: expression on a vector property
            } catch (e) { W.push(label + ": expression not set (" + _aeErrText(e) + ")"); }
        }
        return;
    }
    prop.setValue(_aeShConv(kind, v));
}

// Fill the fields of `item` from `node` using a field table. Returns the number of properties that could not be found.
function _aeShFields(item, node, table, W, label) {
    var i, row, prop, miss = 0;
    for (i = 0; i < table.length; i++) {
        row = table[i];
        if (!_aeShDef(node[row[0]])) { continue; }
        prop = row[1].length ? _aeShProp(item, row[1]) : null;
        if (!prop && row[3]) { prop = _aeShPropByName(item, row[3]); }
        if (!prop) { W.push(label + ": no property " + (row[1].length ? row[1][0] : row[3])); miss++; continue; }
        try { _aeShApply(prop, node[row[0]], row[2], W, label + " " + row[0]); }
        catch (e) { W.push(label + " " + row[0] + ": " + _aeErrText(e)); miss++; }
    }
    return miss;
}

function _aeShPath(item, node, W, label) {
    var prop = _aeShProp(item, ["ADBE Vector Shape"]);
    if (!prop) { W.push(label + ": no ADBE Vector Shape property"); return 1; }
    var s = new Shape();
    s.vertices = node.vertices;
    s.inTangents = node.inTangents;
    s.outTangents = node.outTangents;
    s.closed = !!node.closed;
    prop.setValue(s);
    return 0;
}

function _aeShDashes(layer, path, idx, dashes, W, label) {
    var j, name, gp, added, ai, n;
    for (j = 0; j < dashes.length; j++) {
        n = Math.floor(j / 2) + 1;
        name = (j % 2 === 0 ? "ADBE Vector Stroke Dash " : "ADBE Vector Stroke Gap ") + n;
        try {
            gp = _aeShItem(layer, path, idx).property("ADBE Vector Stroke Dashes");
            added = gp.addProperty(name);                              // VERIFY ON LAPTOP: dash / gap match names
            ai = added.propertyIndex;
            gp = _aeShItem(layer, path, idx).property("ADBE Vector Stroke Dashes");
            gp.property(ai).setValue(Number(dashes[j]));
        } catch (e) { W.push(label + ": dash " + name + " not set (" + _aeErrText(e) + ")"); return 1; }
    }
    return 0;
}

// ---------------------------------------------------------------- building

function _aeShBuildNodes(layer, path, nodes, W, stats) {
    var k, node, idx, item, miss, label;
    for (k = 0; k < nodes.length; k++) {
        node = nodes[k];
        var cands = _AE_SH_ITEMS[node.type];
        if (!cands) { throw new Error("unknown shape item type " + node.type); }
        label = node.type + (node.name ? " " + node.name : "");
        idx = _aeShAddItem(layer, path, cands, k + 1, W);
        stats.items++;
        if (_aeShDef(node.name) && node.name !== "") {
            try { _aeShItem(layer, path, idx).name = String(node.name); } catch (en) { W.push(label + ": name not set"); }
        }
        miss = 0;
        if (node.type === "group") {
            miss += _aeShFields(_aeShItem(layer, path, idx).property("ADBE Vector Transform Group"), node.transform || {}, _AE_SH_GROUP_XFORM, W, label);
            _aeShBuildNodes(layer, path.concat([idx]), node.contents || [], W, stats);
        } else if (node.type === "path") {
            miss += _aeShPath(_aeShItem(layer, path, idx), node, W, label);
        } else {
            item = _aeShItem(layer, path, idx);
            miss += _aeShFields(item, node, _AE_SH_FIELDS[node.type] || [], W, label);
            if (node.type === "repeater") {
                var xf = _aeShProp(_aeShItem(layer, path, idx), ["ADBE Vector Repeater Transform"]);
                if (xf) { miss += _aeShFields(xf, node, _AE_SH_REPEATER_XFORM, W, label); }
                else if (node.position || node.rotation || node.scale) { W.push(label + ": no repeater transform group"); miss++; }
            }
            if (node.type === "stroke" && node.dashes && node.dashes.length) { miss += _aeShDashes(layer, path, idx, node.dashes, W, label); }
            if (node.type === "gfill") { W.push(label + ": gradient colours cannot be set by script; it uses After Effects' default ramp"); }
        }
        stats.misses += miss;
    }
}

function _aeShExpectedMatch(node, matchName) {
    var c = _AE_SH_ITEMS[node.type] || [];
    return _aeShHas(c, matchName);
}

// Read the contents back: [{m, n, children?}]
function _aeShReadTree(container, withProps) {
    var out = [], n = _aeTry(function () { return container.numProperties; }, 0), i, it, row, sub;
    for (i = 1; i <= n; i++) {
        it = container.property(i);
        row = {m: it.matchName, n: it.name};
        if (it.matchName === "ADBE Vector Group") {
            sub = _aeTry(function () { return it.property("ADBE Vectors Group"); }, null);
            row.children = sub ? _aeShReadTree(sub, withProps) : [];
        } else if (withProps) {
            row.props = _aeShPropRows(it);
        }
        out.push(row);
    }
    return out;
}

function _aeShPropRows(item) {
    var rows = [], n = _aeTry(function () { return item.numProperties; }, 0), i, p;
    for (i = 1; i <= n; i++) {
        p = _aeTry(function () { return item.property(i); }, null);
        if (!p) { continue; }
        var row = {m: p.matchName, n: p.name, keys: _aeTry(function () { return p.numKeys; }, 0)};
        var val = _aeTry(function () { return p.value; }, null);              // numbers and number lists only (not Shape objects)
        if (typeof val === "number" || (val && typeof val === "object" && typeof val.length === "number" && typeof val[0] === "number")) { row.v = val; }
        var ex = _aeTry(function () { return p.expression; }, "");
        if (ex) { row.expr = String(ex); }
        rows.push(row);
    }
    return rows;
}

function _aeShCheck(tree, nodes) {
    var i;
    if (tree.length !== nodes.length) { return false; }
    for (i = 0; i < nodes.length; i++) {
        if (!_aeShExpectedMatch(nodes[i], tree[i].m)) { return false; }
        if (nodes[i].type === "group" && !_aeShCheck(tree[i].children || [], nodes[i].contents || [])) { return false; }
    }
    return true;
}

function _aeShTransform(layer) { return layer.property("ADBE Transform Group"); }

function _aeShAddText(comp, t, W) {
    var tl = comp.layers.addText(String(t.string));
    try {
        var tp = tl.property("ADBE Text Properties").property("ADBE Text Document");
        var doc = tp.value;
        doc.fontSize = Number(t.fontSize);
        doc.applyFill = true;
        doc.fillColor = [t.color[0], t.color[1], t.color[2]];
        doc.justification = ParagraphJustification.CENTER_JUSTIFY;
        tp.setValue(doc);
    } catch (e) { W.push("text style not applied (" + _aeErrText(e) + ")"); }
    try {                                                              // centre the text box on the requested point
        var r = tl.sourceRectAtTime(0, false);
        var tr = _aeShTransform(tl);
        tr.property("ADBE Anchor Point").setValue([r.left + r.width / 2, r.top + r.height / 2]);
        tr.property("ADBE Position").setValue([t.position[0], t.position[1]]);
    } catch (e2) { W.push("text not centred (" + _aeErrText(e2) + ")"); }
    try {
        if (_aeShDef(t.inPoint)) { tl.inPoint = Number(t.inPoint); }
        if (_aeShDef(t.outPoint)) { tl.outPoint = Number(t.outPoint); }
    } catch (e3) { W.push("text timing not set"); }
    return tl;
}

function _aeShSelectOnly(comp, layer) {
    try {
        var sel = comp.selectedLayers, i;
        for (i = 0; i < sel.length; i++) { sel[i].selected = false; }
        layer.selected = true;
    } catch (e) {}
}

function aeShapeBuild(specJson) {
    var spec = _aeShSpec(specJson);
    return _aeGroup("Nimbus shape: " + String(spec.name || "shape"), function () {
        var comp = _aeComp(), W = [], stats = {items: 0, misses: 0};
        var lo = spec.layer || {};
        var target = null;
        if (_aeShDef(lo.target)) {
            target = _aeTry(function () { return comp.layer(Number(lo.target)); }, null);
            if (!target) { throw new Error("target layer " + lo.target + " does not exist"); }
        }
        var layer = comp.layers.addShape(), textLayer = null;
        try {
        layer.name = String(spec.name || "Shape");
        var tr = _aeShTransform(layer);
        tr.property("ADBE Position").setValue([0, 0]);                 // VERIFY ON LAPTOP: default position of a scripted shape layer
        tr.property("ADBE Anchor Point").setValue([0, 0]);

        try {
            if (target && lo.place === "below") { layer.moveAfter(target); }
            else if (target && lo.place === "above") { layer.moveBefore(target); }
            else if (lo.place === "bottom") { layer.moveToEnd(); }
        } catch (e1) { W.push("layer not moved (" + _aeErrText(e1) + ")"); }

        _aeShBuildNodes(layer, [], spec.contents || [], W, stats);

        try {
            if (_aeShDef(lo.outPoint)) { layer.outPoint = Number(lo.outPoint); }
            if (_aeShDef(lo.inPoint)) { layer.inPoint = Number(lo.inPoint); }
        } catch (e2) { W.push("layer timing not set (" + _aeErrText(e2) + ")"); }

        if (spec.text) { textLayer = _aeShAddText(comp, spec.text, W); }

        if (target && lo.parent) {
            try { layer.parent = target; }                              // VERIFY ON LAPTOP: keeps the visual transform
            catch (e3) { W.push("not parented (" + _aeErrText(e3) + ")"); }
        }
        _aeShSelectOnly(comp, layer);

        var tree = _aeShReadTree(layer.property("ADBE Root Vectors Group"), false);
        var ok = _aeShCheck(tree, spec.contents || []) && stats.misses === 0;
        return _aeOk({layer: layer.index, name: layer.name, contents: tree, items: stats.items, verified: ok, warnings: W,
                      text: textLayer ? textLayer.index : null});
        } catch (buildError) {                                          // no half-built layer is left behind in the comp
            try { if (textLayer) { textLayer.remove(); } } catch (r1) {}
            try { layer.remove(); } catch (r2) {}
            throw buildError;
        }
    });
}

// ---------------------------------------------------------------- bounds

function _aeShVal(prop, t) {
    try { return prop.valueAtTime(t, false); } catch (e) { return prop.value; }
}

function aeShapeBounds(specJson) {
    var spec = _aeShSpec(specJson);
    var comp = _aeComp();
    var L = _aeTry(function () { return comp.layer(Number(spec.layer)); }, null);
    if (!L) { throw new Error("layer " + spec.layer + " does not exist"); }
    var t = _aeShDef(spec.time) ? Number(spec.time) : comp.time;
    var r = null;
    try { r = L.sourceRectAtTime(t, false); } catch (e) { r = null; }
    if (!r) { throw new Error(L.name + " has no bounds (camera, light and some 3D layers cannot be measured)"); }
    var tr = _aeShTransform(L);
    var posP = tr.property("ADBE Position"), pos;
    if (posP && _aeTry(function () { return posP.dimensionsSeparated; }, false)) {          // separate X / Y position
        pos = [Number(_aeShVal(tr.property("ADBE Position_0"), t)), Number(_aeShVal(tr.property("ADBE Position_1"), t))];
    } else { pos = _aeShVal(posP, t); }
    var anc = _aeShVal(tr.property("ADBE Anchor Point"), t);
    var sc = _aeShVal(tr.property("ADBE Scale"), t);
    var rotP = _aeTry(function () { return tr.property("ADBE Rotate Z"); }, null);
    var rot = rotP ? Number(_aeShVal(rotP, t)) : 0;
    var x1 = pos[0] + (r.left - anc[0]) * sc[0] / 100, x2 = pos[0] + (r.left + r.width - anc[0]) * sc[0] / 100;
    var y1 = pos[1] + (r.top - anc[1]) * sc[1] / 100, y2 = pos[1] + (r.top + r.height - anc[1]) * sc[1] / 100;
    var rect = {left: Math.min(x1, x2), top: Math.min(y1, y2), width: Math.abs(x2 - x1), height: Math.abs(y2 - y1)};
    return _aeOk({index: L.index, name: L.name, time: t, inPoint: L.inPoint, outPoint: L.outPoint, rect: rect,
                  raw: {left: r.left, top: r.top, width: r.width, height: r.height},
                  rotated: (Math.abs(rot) > 0.01 || !!L.parent), comp: {width: comp.width, height: comp.height}});
}

// ---------------------------------------------------------------- reading

function aeShapeRead(specJson) {
    var spec = _aeShSpec(specJson);
    var comp = _aeComp();
    var L = _aeTry(function () { return comp.layer(Number(spec.layer)); }, null);
    if (!L) { throw new Error("layer " + spec.layer + " does not exist"); }
    var root = _aeTry(function () { return L.property("ADBE Root Vectors Group"); }, null);
    if (!root) { throw new Error(L.name + " is not a shape layer"); }
    return _aeOk({layer: L.index, name: L.name, contents: _aeShReadTree(root, !!spec.props)});
}

// ---------------------------------------------------------------- modify

function _aeShWalk(container, fn) {
    var n = container.numProperties, i, it;
    for (i = 1; i <= n; i++) {
        it = container.property(i);
        if (it.matchName === "ADBE Vector Group") { _aeShWalk(it.property("ADBE Vectors Group"), fn); }
        else { fn(it); }
    }
}

// set a value on a property that may be keyed: keyed properties get every key rewritten (never setValue on a keyed property)
function _aeShSetAll(prop, mapper) {
    var k;
    if (prop.numKeys > 0) {
        for (k = 1; k <= prop.numKeys; k++) { prop.setValueAtKey(k, mapper(prop.keyValue(k))); }
    } else {
        prop.setValue(mapper(prop.value));
    }
}

function _aeShEasyKey(prop, idx) {
    try {
        var d = _aeShDims(prop);
        prop.setInterpolationTypeAtKey(idx, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
        prop.setTemporalEaseAtKey(idx, _aeShEaseArr(null, d), _aeShEaseArr(null, d));
    } catch (e) {}
}

function aeShapeModify(specJson) {
    var spec = _aeShSpec(specJson);
    if (spec.op !== "stroke_width" && spec.op !== "color" && spec.op !== "animate_out") { throw new Error("unknown shape operation " + spec.op); }
    return _aeGroup("Nimbus shape " + String(spec.op), function () {
        var comp = _aeComp(), out = [], li, L, changed, W = [], allOk = true;
        for (li = 0; li < (spec.layers || []).length; li++) {
            L = _aeTry(function () { return comp.layer(Number(spec.layers[li])); }, null);
            if (!L) { W.push("layer " + spec.layers[li] + " does not exist"); allOk = false; continue; }
            var root = _aeTry(function () { return L.property("ADBE Root Vectors Group"); }, null);
            if (!root) { W.push(L.name + " is not a shape layer"); allOk = false; continue; }
            changed = 0;
            if (spec.op === "stroke_width") {
                _aeShWalk(root, function (it) {
                    if (it.matchName !== "ADBE Vector Graphic - Stroke") { return; }
                    var p = it.property("ADBE Vector Stroke Width");
                    _aeShSetAll(p, function (v) { return _aeShDef(spec.width) ? Number(spec.width) : Math.max(0.5, v * Number(spec.factor || 1.5)); });
                    changed++;
                });
            } else if (spec.op === "color") {
                var col = [Number(spec.color[0]), Number(spec.color[1]), Number(spec.color[2]), 1];
                _aeShWalk(root, function (it) {
                    var m = it.matchName === "ADBE Vector Graphic - Stroke" ? "ADBE Vector Stroke Color"
                          : (it.matchName === "ADBE Vector Graphic - Fill" ? "ADBE Vector Fill Color" : null);
                    if (!m) { return; }
                    _aeShSetAll(it.property(m), function () { return col; });
                    changed++;
                });
            } else if (spec.op === "animate_out") {
                changed = _aeShAnimateOut(L, root, Number(spec.start), Number(spec.duration));
            }
            if (changed === 0) { W.push(L.name + ": nothing to change"); allOk = false; }
            out.push({layer: L.index, name: L.name, changed: changed});
        }
        return _aeOk({op: spec.op, layers: out, verified: allOk, warnings: W});
    });
}

function _aeShAnimateOut(L, root, start, dur) {
    var trims = [], changed = 0, i, p, v0, end = start + dur;
    _aeShWalk(root, function (it) { if (it.matchName === "ADBE Vector Filter - Trim") { trims.push(it.propertyIndex); } });
    if (trims.length) {
        _aeShWalk(root, function (it) {
            if (it.matchName !== "ADBE Vector Filter - Trim") { return; }
            p = it.property("ADBE Vector Trim End");
            v0 = p.valueAtTime(start, false);
            p.setValueAtTime(start, v0);                               // freeze where it is, then undraw
            p.setValueAtTime(end, 0);
            _aeShEasyKey(p, p.nearestKeyIndex(start));                 // VERIFY ON LAPTOP: nearestKeyIndex right after setValueAtTime
            _aeShEasyKey(p, p.nearestKeyIndex(end));
            changed++;
        });
    } else {
        p = L.property("ADBE Transform Group").property("ADBE Opacity");
        v0 = p.valueAtTime(start, false);
        p.setValueAtTime(start, v0);
        p.setValueAtTime(end, 0);
        _aeShEasyKey(p, p.nearestKeyIndex(start));
        _aeShEasyKey(p, p.nearestKeyIndex(end));
        changed = 1;
    }
    try { if (end + 0.05 < L.outPoint) { L.outPoint = end + 0.05; } } catch (e) {}
    return changed;
}

// ---------------------------------------------------------------- capability probe

function aeShapeProbe() {
    return _aeGroup("Nimbus shape probe", function () {
        var comp = _aeComp(), layer = comp.layers.addShape(), out = {items: {}, caps: {}, groupTransform: [], version: _aeVersion()};
        try {
            var W = [], idx = _aeShAddItem(layer, [], ["ADBE Vector Group"], 1, W), names = ["rect", "ellipse", "star", "path", "stroke", "fill",
                "gfill", "trim", "repeater", "roundcorners", "offset", "wiggle", "merge"], k, type, c, at;
            out.groupTransform = _aeShNames(_aeShItem(layer, [], idx).property("ADBE Vector Transform Group"));
            out.items.group = {ok: true, children: _aeShNames(_aeShItem(layer, [], idx))};
            for (k = 0; k < names.length; k++) {
                type = names[k];
                try {
                    at = _aeShAddItem(layer, [idx], _AE_SH_ITEMS[type], k + 1, W);
                    c = _aeShItem(layer, [idx], at);
                    out.items[type] = {ok: true, matchName: c.matchName, children: _aeShNames(c)};
                    if (type === "repeater") { out.items[type].transformChildren = _aeShNames(c.property("ADBE Vector Repeater Transform")); }
                    if (type === "stroke") { out.items[type].dashesChildren = _aeShNames(c.property("ADBE Vector Stroke Dashes")); }
                } catch (e) { out.items[type] = {ok: false, error: _aeErrText(e)}; }
            }
            out.caps.moveTo = _aeTry(function () {                           // really moves the last item to the top, then reads it back
                var cont = _aeShContainer(layer, [idx]), last = cont.numProperties, mn = cont.property(last).matchName;
                if (last < 2) { return null; }
                cont.property(last).moveTo(1);
                return _aeShContainer(layer, [idx]).property(1).matchName === mn;
            }, false);
            out.caps.warnings = W;
            out.caps.shapeObject = _aeTry(function () { var s = new Shape(); s.vertices = [[0, 0], [1, 1]]; return true; }, false);
            out.caps.keyframeEase = _aeTry(function () { return !!new KeyframeEase(0, 33.33); }, false);
            out.caps.expressions = _aeTry(function () { return _aeShItem(layer, [idx], 1).property("ADBE Vector Rect Size").canSetExpression; }, null);
            out.caps.sourceRectAtTime = _aeTry(function () { return typeof layer.sourceRectAtTime === "function"; }, false);
        } finally {
            try { layer.remove(); } catch (er) {}
        }
        return _aeOk(out);
    });
}

function aeShapeSmokeText() {
    return _aeGroup("Nimbus shape smoke text", function () {
        var comp = _aeComp(), tl = comp.layers.addText("Nimbus Shape Smoke");
        return _aeOk({index: tl.index, name: tl.name});
    });
}
