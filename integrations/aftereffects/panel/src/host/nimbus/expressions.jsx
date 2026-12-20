// [A05] Expressions with read-back. ES3. Every mutation inside _aeGroup (one undo step per call).
//   aeExpressionSet(specJson)     set / clear expression text on properties, read expressionEnabled + expressionError back,
//                                 restore the previous expression when AE rejects the new one; optional slider/angle/...
//                                 controls created first (re-fetched by propertyIndex after addProperty).
//   aeExpressionRead(specJson)    dims, key count, expression text, enabled, error, engine, version of target properties
//   aeExpressionToggle(specJson)  expressionEnabled on/off/flip, read back
//   aeExpressionClear(specJson)   expression = "" on targets or everything in scope, read back
//   aeExpressionBake(specJson)    sample valueAtTime(t, false) over the work area, write keys, clear the expression
//   aeExpressionErrors(specJson)  every property of every layer (and optionally every comp) whose expressionError is set
//
// spec (JSON text or object; the dispatcher may also hand over {specJson: ...}):
//   targets: [{layer: 1-based index | name, path: [matchName | number, ...]}]    explicit properties
//   useSelected: true                                                             comp.selectedProperties (canSetExpression only)
//   scope: "layers" (+ layers: [index|name]) | "comp" | "project"                 walk everything that holds an expression
// VERIFY ON LAPTOP (each is probed by tools/smoke_checks/ae_expressions.py):
//   - expressionError is filled right after the assignment (otherwise valueAtTime(...) below forces the evaluation)
//   - Property.setValuesAtTimes (bake falls back to setValueAtTime per frame without it)
//   - control effect value parameter: property(1) of each ADBE *Control effect
//   - app.project.expressionEngine values ("javascript-1.0" / "extendscript")

var _AE_EX_MAX_PROPS = 60000;
var _AE_EX_MAX_KEYS = 20000;
var _AE_EX_CONTROLS = {
    slider: "ADBE Slider Control",
    angle: "ADBE Angle Control",
    color: "ADBE Color Control",
    checkbox: "ADBE Checkbox Control",
    point: "ADBE Point Control",
    point3d: "ADBE Point3D Control"
};

function _aeExSpec(specJson) {
    var o = specJson;
    if (typeof o === "string") { o = o ? JSON.parse(o) : {}; }
    if (o && typeof o === "object" && o.specJson !== undefined) { return _aeExSpec(o.specJson); }
    return (o && typeof o === "object") ? o : {};
}

function _aeExIsEmpty(s) { return s === undefined || s === null || s === ""; }

// "javascript" | "legacy" | "unknown"
function _aeExEngine() {
    var e = String(_aeTry(function () { return app.project.expressionEngine; }, ""));
    if (/javascript/i.test(e)) { return "javascript"; }
    if (/extendscript|legacy/i.test(e)) { return "legacy"; }
    return e === "" ? "unknown" : e;
}

function _aeExLayer(comp, ref) {
    var i, n, l, low;
    if (typeof ref === "number") {
        if (ref >= 1 && ref <= comp.numLayers) { return comp.layer(ref); }
        throw new Error("layer " + ref + " does not exist (the comp has " + comp.numLayers + " layers)");
    }
    if (ref && typeof ref === "object" && ref.index) { return _aeExLayer(comp, ref.index); }
    ref = String(ref);
    n = comp.numLayers;
    for (i = 1; i <= n; i++) {
        l = comp.layer(i);
        if (l.name === ref) { return l; }
    }
    low = ref.toLowerCase();
    for (i = 1; i <= n; i++) {
        l = comp.layer(i);
        if (String(l.name).toLowerCase() === low) { return l; }
    }
    throw new Error("no layer named \"" + ref + "\"");
}

function _aeExProp(layer, path) {
    var cur = layer;
    var i, step, nxt;
    if (!(path instanceof Array) || path.length === 0) { throw new Error("no property path"); }
    for (i = 0; i < path.length; i++) {
        step = path[i];
        nxt = null;
        try { nxt = cur.property(step); } catch (e) { nxt = null; }
        if (!nxt) { throw new Error("property not found: " + String(step) + " (path " + path.join(" > ") + ")"); }
        cur = nxt;
    }
    return cur;
}

function _aeExIsProp(p) {
    return _aeTry(function () { return p.propertyType === PropertyType.PROPERTY; }, false);
}

// "1d" "2d" "3d" "color" "shape" "text" "marker" "other" + numeric dims
function _aeExKind(p) {
    var t = _aeTry(function () { return p.propertyValueType; }, -1);
    var V = (typeof PropertyValueType !== "undefined") ? PropertyValueType : null;
    if (V) {
        if (t === V.OneD) { return { kind: "1d", dims: 1 }; }
        if (t === V.TwoD || t === V.TwoD_SPATIAL) { return { kind: "2d", dims: 2 }; }
        if (t === V.ThreeD || t === V.ThreeD_SPATIAL) { return { kind: "3d", dims: 3 }; }
        if (t === V.COLOR) { return { kind: "color", dims: 4 }; }
        if (t === V.SHAPE) { return { kind: "shape", dims: 0 }; }
        if (t === V.TEXT_DOCUMENT) { return { kind: "text", dims: 0 }; }
        if (t === V.MARKER) { return { kind: "marker", dims: 0 }; }
    }
    return { kind: "other", dims: 0 };
}

function _aeExNames(layer, path) {
    var out = [];
    var cur = layer;
    var i;
    for (i = 0; i < path.length; i++) {
        try { cur = cur.property(path[i]); } catch (e) { return out; }
        if (!cur) { return out; }
        out.push(String(_aeTry(function () { return cur.name; }, "")));
    }
    return out;
}

function _aeExLine(text) {
    var m = /line (\d+)/i.exec(String(text || ""));
    return m ? parseInt(m[1], 10) : null;
}

// Force one evaluation so expressionError is up to date even when AE evaluates lazily (VERIFY ON LAPTOP).
function _aeExForce(comp, prop) {
    var msg = "";
    try { prop.valueAtTime(comp.time, false); } catch (e) { msg = _aeErrText(e); }
    return msg;
}

function _aeExState(comp, prop, force) {
    var thrown = force ? _aeExForce(comp, prop) : "";
    return {
        expression: String(_aeTry(function () { return prop.expression; }, "")),
        enabled: !!_aeTry(function () { return prop.expressionEnabled; }, false),
        error: String(_aeTry(function () { return prop.expressionError; }, "")),
        thrown: thrown
    };
}

function _aeExLabel(layer, names) {
    return "layer " + layer.index + " (" + layer.name + ") " + names.join(" > ");
}

// ---- target enumeration ---------------------------------------------------------------------------------------------

function _aeExWalk(group, names, matches, visit, budget) {
    var n = _aeTry(function () { return group.numProperties; }, 0);
    var i, p, nm, mm;
    for (i = 1; i <= n; i++) {
        if (budget.count > _AE_EX_MAX_PROPS) { budget.truncated = true; return; }
        p = _aeTry(function () { return group.property(i); }, null);
        if (!p) { continue; }
        budget.count++;
        nm = names.concat([String(_aeTry(function () { return p.name; }, ""))]);
        mm = matches.concat([String(_aeTry(function () { return p.matchName; }, ""))]);
        if (_aeExIsProp(p)) {
            if (_aeTry(function () { return p.canSetExpression; }, false) && String(_aeTry(function () { return p.expression; }, "")) !== "") {
                visit(p, nm, mm);
            }
        } else {
            _aeExWalk(p, nm, mm, visit, budget);
        }
    }
}

function _aeExSelectedTargets(comp) {
    var out = [];
    var sp = _aeTry(function () { return comp.selectedProperties; }, null);
    var i, p, depth, layerIdx, path, cur, d;
    if (!sp) { return out; }
    for (i = 0; i < sp.length; i++) {
        p = sp[i];
        if (!_aeExIsProp(p) || !_aeTry(function () { return p.canSetExpression; }, false)) { continue; }
        depth = _aeTry(function () { return p.propertyDepth; }, 0);
        if (!depth) { continue; }
        layerIdx = _aeTry(function () { return p.propertyGroup(depth).index; }, null);
        path = [];
        cur = p;
        for (d = depth; d > 0 && cur; d--) {
            path.unshift(cur.propertyIndex);          // indexes survive localisation; matchNames are not unique in indexed groups
            cur = _aeTry(function () { return cur.parentProperty; }, null);
        }
        if (layerIdx) { out.push({ layer: layerIdx, path: path }); }
    }
    return out;
}

// cb(prop, info) for each property the spec points at. Explicit targets are always visited (cb decides what to do when
// they hold no expression); scope walks only visit properties that hold one. Returns the number of visits.
function _aeExEach(comp, spec, cb) {
    var count = 0;
    var targets = spec.targets;
    var i, t, layer, prop, names, ls, budget;
    function walkLayer(l) {
        var budget2 = { count: 0, truncated: false };
        _aeExWalk(l, [], [], function (p, nm, mm) {
            count++;
            cb(p, { layer: l, layerIndex: l.index, layerName: String(l.name), names: nm, path: mm, comp: comp });
        }, budget2);
    }
    if (spec.useSelected && (!targets || targets.length === 0)) { targets = _aeExSelectedTargets(comp); }
    if (targets && targets.length) {
        for (i = 0; i < targets.length; i++) {
            t = targets[i];
            try {
                layer = _aeExLayer(comp, t.layer);
                prop = _aeExProp(layer, t.path);
                names = _aeExNames(layer, t.path);
            } catch (e) {
                count++;
                cb(null, { layerRef: t.layer, path: t.path, error: _aeErrText(e), comp: comp });
                continue;
            }
            count++;
            cb(prop, { layer: layer, layerIndex: layer.index, layerName: String(layer.name), names: names, path: t.path, comp: comp });
        }
        return count;
    }
    if (spec.scope === "layers" && spec.layers) {
        for (i = 0; i < spec.layers.length; i++) {
            try { walkLayer(_aeExLayer(comp, spec.layers[i])); } catch (e2) { cb(null, { layerRef: spec.layers[i], path: [], error: _aeErrText(e2), comp: comp }); }
        }
        return count;
    }
    if (spec.scope === "comp") {
        for (i = 1; i <= comp.numLayers; i++) { walkLayer(comp.layer(i)); }
        return count;
    }
    return count;
}

// ---- controls -----------------------------------------------------------------------------------------------------------

function _aeExControlValue(eff, c, comp) {
    var param = null;
    var v = c.value;
    try { param = eff.property(1); } catch (e) { param = null; }
    if (!param) { return { ok: false, error: "control has no value parameter" }; }
    if (v === undefined || v === null) { return { ok: true, value: _aeTry(function () { return param.value; }, null) }; }
    if (c.type === "checkbox") { v = v ? 1 : 0; }
    try {
        if (param.numKeys > 0) { param.setValueAtTime(comp.time, v); } else { param.setValue(v); }
    } catch (e2) { return { ok: false, error: _aeErrText(e2) }; }
    return { ok: true, value: _aeTry(function () { return param.value; }, null) };
}

// Reuses an existing control with the same name and match name (so repeating a request never stacks copies).
function _aeExEnsureControl(comp, defaultLayer, c, preLayer) {
    var layer = defaultLayer;
    var res = { name: c.name, type: c.type, ok: false };
    var matchName = _AE_EX_CONTROLS[c.type];
    var parade, i, e, idx, val, made = false;
    if (!matchName) { res.error = "unknown control type " + c.type; return res; }
    if (preLayer) { layer = preLayer; }
    else if (!_aeExIsEmpty(c.layer)) {
        try { layer = _aeExLayer(comp, c.layer); }
        catch (e1) {
            if (c.create && typeof c.layer === "string") {
                layer = comp.layers.addNull();
                layer.name = String(c.layer);
                made = true;
            } else { res.error = _aeErrText(e1); return res; }
        }
    }
    res.layer = layer.index;
    res.layerName = String(layer.name);
    res.createdLayer = made;
    parade = layer.property("ADBE Effect Parade");
    if (!parade) { res.error = "layer has no effects group"; return res; }
    e = null;
    for (i = 1; i <= parade.numProperties; i++) {
        var ex = parade.property(i);
        if (ex && ex.name === c.name && ex.matchName === matchName) { e = ex; break; }
    }
    if (!e) {
        e = parade.addProperty(matchName);
        if (!e) { res.error = "could not add " + matchName; return res; }
        idx = e.propertyIndex;
        e = parade.property(idx);                 // re-fetch: addProperty can invalidate the reference
        e.name = String(c.name);
        e = parade.property(idx);
        res.created = true;
    }
    val = _aeExControlValue(e, c, comp);
    res.ok = val.ok;
    if (val.ok) { res.value = val.value; } else { res.error = val.error; }
    return res;
}

// ---- set --------------------------------------------------------------------------------------------------------------

function _aeExSetOne(comp, prop, info, text) {
    var out = { layer: info.layerIndex, layerName: info.layerName, property: info.names.join(" > "), path: info.path, ok: false, restored: false };
    var oldText, oldEnabled, st, layerLocked;
    if (!prop) { out.error = info.error; out.layer = info.layerRef; return out; }
    if (!_aeTry(function () { return prop.canSetExpression; }, false)) {
        out.error = "this property cannot hold an expression";
        return out;
    }
    if (_aeTry(function () { return info.layer.locked; }, false)) {
        out.error = "the layer is locked, unlock it first";
        return out;
    }
    oldText = String(_aeTry(function () { return prop.expression; }, ""));
    oldEnabled = !!_aeTry(function () { return prop.expressionEnabled; }, false);
    out.previous = oldText;
    try { prop.expression = text; }
    catch (e) {
        out.error = _aeErrText(e);
        try { prop.expression = oldText; } catch (e2) {}
        out.restored = true;
        return out;
    }
    if (text === "") {
        st = _aeExState(comp, prop, false);
        out.ok = (st.expression === "");
        out.enabled = false;
        out.error = out.ok ? "" : "the expression is still there after clearing";
        out.verified = out.ok;
        return out;
    }
    st = _aeExState(comp, prop, true);
    out.enabled = st.enabled;
    out.verified = true;
    if (st.error !== "" || !st.enabled) {
        // AE's own text, line included; fall back to the evaluation exception, then to a plain sentence.
        out.error = st.error !== "" ? st.error : (st.thrown !== "" ? st.thrown : "After Effects turned the expression off without saying why");
        out.line = _aeExLine(out.error);
        try { prop.expression = oldText; } catch (e3) {}
        if (oldText !== "") { try { prop.expressionEnabled = oldEnabled; } catch (e4) {} }
        out.restored = true;
        out.ok = false;
        return out;
    }
    out.ok = true;
    out.error = "";
    return out;
}

function aeExpressionSet(specJson) {
    try {
        var spec = _aeExSpec(specJson);
        var comp = _aeComp();
        var engine = _aeExEngine();
        var results = [];
        var controls = [];
        var okCount = 0;
        _aeGroup(String(spec.label || "Nimbus: expression"), function () {
            var ts = spec.targets;
            var i, t, layer, c, text;
            var defaultLayer = null;
            if (spec.useSelected && (!ts || !ts.length)) {
                ts = _aeExSelectedTargets(comp);
                for (i = 0; i < ts.length; i++) { ts[i].code = spec.code; }
            }
            if (!ts || !ts.length) { throw new Error("no target properties"); }
            // Resolve every layer to an object BEFORE anything is added: comp.layers.addNull() puts the null at the top and
            // shifts every layer index by one, so a numeric target resolved afterwards would hit the wrong layer.
            var preTargets = [];
            var preCtl = [];
            for (i = 0; i < ts.length; i++) {
                try { preTargets.push(_aeExLayer(comp, ts[i].layer)); } catch (ePre) { preTargets.push(null); }
            }
            if (spec.controls) {
                defaultLayer = preTargets[0] || null;
                for (i = 0; i < spec.controls.length; i++) {
                    preCtl.push(null);
                    if (!_aeExIsEmpty(spec.controls[i].layer)) { try { preCtl[i] = _aeExLayer(comp, spec.controls[i].layer); } catch (ePre2) { preCtl[i] = null; } }
                }
                for (i = 0; i < spec.controls.length; i++) {
                    c = spec.controls[i];
                    controls.push(defaultLayer || !_aeExIsEmpty(c.layer) ? _aeExEnsureControl(comp, defaultLayer, c, preCtl[i]) : { name: c.name, ok: false, error: "no layer for the control" });
                    if (!controls[controls.length - 1].ok) { throw new Error("control " + c.name + ": " + controls[controls.length - 1].error); }
                }
            }
            for (i = 0; i < ts.length; i++) {
                t = ts[i];
                text = _aeExIsEmpty(t.code) ? (_aeExIsEmpty(spec.code) ? "" : String(spec.code)) : String(t.code);
                try {
                    layer = preTargets[i] || _aeExLayer(comp, t.layer);
                    var prop = _aeExProp(layer, t.path);
                    results.push(_aeExSetOne(comp, prop, { layer: layer, layerIndex: layer.index, layerName: String(layer.name), names: _aeExNames(layer, t.path), path: t.path }, text));
                } catch (e1) {
                    results.push({ layer: t.layer, path: t.path, ok: false, error: _aeErrText(e1), restored: false });
                }
                if (results[results.length - 1].ok) { okCount++; }
            }
        });
        for (var k = 0; k < results.length; k++) { results[k].engine = engine; }
        return _aeOk({ results: results, controls: controls, ok: okCount === results.length, applied: okCount, failed: results.length - okCount, engine: engine, version: _aeVersion(), undoSteps: 1 });
    } catch (err) { return _aeErr("expression set failed: " + _aeErrText(err)); }
}

// ---- read ---------------------------------------------------------------------------------------------------------------

function _aeExDescribe(prop, info) {
    var k = _aeExKind(prop);
    var can = !!_aeTry(function () { return prop.canSetExpression; }, false);
    var o = {
        layer: info.layerIndex,
        layerName: info.layerName,
        property: info.names.join(" > "),
        name: String(_aeTry(function () { return prop.name; }, "")),
        matchName: String(_aeTry(function () { return prop.matchName; }, "")),
        path: info.path,
        kind: k.kind,
        dims: k.dims,
        canSetExpression: can,
        numKeys: _aeTry(function () { return prop.numKeys; }, 0),
        threeD: !!_aeTry(function () { return info.layer.threeDLayer; }, false),
        expression: can ? String(_aeTry(function () { return prop.expression; }, "")) : "",
        enabled: can ? !!_aeTry(function () { return prop.expressionEnabled; }, false) : false,
        error: can ? String(_aeTry(function () { return prop.expressionError; }, "")) : ""
    };
    return o;
}

function aeExpressionRead(specJson) {
    try {
        var spec = _aeExSpec(specJson);
        var comp = _aeComp();
        var items = [];
        var problems = [];
        _aeExEach(comp, spec, function (prop, info) {
            if (!prop) { problems.push({ layer: info.layerRef, path: info.path, error: info.error }); return; }
            items.push(_aeExDescribe(prop, info));
        });
        return _aeOk({
            items: items,
            problems: problems,
            engine: _aeExEngine(),
            version: _aeVersion(),
            comp: { name: String(comp.name), fps: comp.frameRate, workStart: comp.workAreaStart, workEnd: comp.workAreaStart + comp.workAreaDuration, time: comp.time }
        });
    } catch (err) { return _aeErr("expression read failed: " + _aeErrText(err)); }
}

// ---- toggle / clear -----------------------------------------------------------------------------------------------------

function aeExpressionToggle(specJson) {
    try {
        var spec = _aeExSpec(specJson);
        var comp = _aeComp();
        var want = spec.enabled;                      // true | false | "toggle"
        var items = [];
        _aeGroup(String(spec.label || "Nimbus: toggle expressions"), function () {
            _aeExEach(comp, spec, function (prop, info) {
                var row, before, target, st;
                if (!prop) { items.push({ layer: info.layerRef, ok: false, error: info.error }); return; }
                row = { layer: info.layerIndex, layerName: info.layerName, property: info.names.join(" > "), path: info.path, ok: false };
                if (!_aeTry(function () { return prop.canSetExpression; }, false) || String(_aeTry(function () { return prop.expression; }, "")) === "") {
                    row.skipped = true; row.error = "no expression here"; items.push(row); return;
                }
                before = !!_aeTry(function () { return prop.expressionEnabled; }, false);
                target = (want === true || want === false) ? want : !before;
                try { prop.expressionEnabled = target; } catch (e) { row.error = _aeErrText(e); items.push(row); return; }
                st = _aeExState(comp, prop, target);
                row.was = before;
                row.enabled = st.enabled;
                row.error = st.error;
                row.ok = (st.enabled === target);
                if (!row.ok && target && st.error === "") { row.error = "After Effects would not turn the expression on"; }
                items.push(row);
            });
        });
        var changed = 0, failed = 0, i;
        for (i = 0; i < items.length; i++) { if (items[i].ok && !items[i].skipped) { changed++; } else if (!items[i].skipped) { failed++; } }
        return _aeOk({ items: items, changed: changed, failed: failed, undoSteps: 1 });
    } catch (err) { return _aeErr("expression toggle failed: " + _aeErrText(err)); }
}

function aeExpressionClear(specJson) {
    try {
        var spec = _aeExSpec(specJson);
        var comp = _aeComp();
        var items = [];
        _aeGroup(String(spec.label || "Nimbus: remove expressions"), function () {
            _aeExEach(comp, spec, function (prop, info) {
                var row, prev, st;
                if (!prop) { items.push({ layer: info.layerRef, ok: false, error: info.error }); return; }
                row = { layer: info.layerIndex, layerName: info.layerName, property: info.names.join(" > "), path: info.path, ok: false };
                if (!_aeTry(function () { return prop.canSetExpression; }, false) || String(_aeTry(function () { return prop.expression; }, "")) === "") {
                    row.skipped = true; row.ok = true; items.push(row); return;
                }
                row.previous = String(prop.expression);
                try { prop.expression = ""; } catch (e) { row.error = _aeErrText(e); items.push(row); return; }
                st = _aeExState(comp, prop, false);
                row.ok = (st.expression === "");
                if (!row.ok) { row.error = "the expression is still there after clearing"; }
                items.push(row);
            });
        });
        var removed = 0, failed = 0, i;
        for (i = 0; i < items.length; i++) { if (items[i].skipped) { continue; } if (items[i].ok) { removed++; } else { failed++; } }
        return _aeOk({ items: items, removed: removed, failed: failed, undoSteps: 1 });
    } catch (err) { return _aeErr("expression remove failed: " + _aeErrText(err)); }
}

// ---- bake ---------------------------------------------------------------------------------------------------------------

// Keys, not Convert Expression to Keyframes: that menu command works on the selection and is not undoable.
function _aeExBakeOne(comp, prop, info, o) {
    var row = { layer: info.layerIndex, layerName: info.layerName, property: info.names.join(" > "), path: info.path, ok: false };
    var k = _aeExKind(prop);
    var fps = comp.frameRate;
    var fd = _aeTry(function () { return comp.frameDuration; }, 0) || (1 / fps);   // exact for 29.97 / 23.976 where 1/frameRate drifts
    var step = (o.step && o.step >= 1) ? Math.round(o.step) : 1;
    var from = (o.from !== undefined && o.from !== null) ? o.from : comp.workAreaStart;
    var to = (o.to !== undefined && o.to !== null) ? o.to : comp.workAreaStart + comp.workAreaDuration;
    var f0 = Math.round(from / fd);
    var f1 = Math.round(to / fd) - 1;               // the work area end is exclusive: the last rendered frame is one earlier
    var times = [];
    var values = [];
    var f, i, n, st, wrote = false;
    if (f1 < f0) { f1 = f0; }
    if (!_aeTry(function () { return prop.canSetExpression; }, false) || String(_aeTry(function () { return prop.expression; }, "")) === "") {
        row.error = "there is no expression to bake"; return row;
    }
    if (!(k.kind === "1d" || k.kind === "2d" || k.kind === "3d" || k.kind === "color")) {
        row.error = "only number, point and colour properties can be baked to keys (this is " + k.kind + ")"; return row;
    }
    if (!_aeTry(function () { return prop.expressionEnabled; }, false)) {
        row.error = "the expression is off or broken (" + String(_aeTry(function () { return prop.expressionError; }, "")) + "); fix or turn it on before baking"; return row;
    }
    if (_aeTry(function () { return info.layer.locked; }, false)) { row.error = "the layer is locked, unlock it first"; return row; }
    for (f = f0; f <= f1; f += step) {
        if (times.length >= _AE_EX_MAX_KEYS) { row.error = "more than " + _AE_EX_MAX_KEYS + " frames: narrow the range or raise the step"; return row; }
        times.push(f * fd);
    }
    for (i = 0; i < times.length; i++) { values.push(prop.valueAtTime(times[i], false)); }   // false = with the expression applied
    n = prop.numKeys;
    for (i = n; i >= 1; i--) { prop.removeKey(i); }
    // keys first, expression off last: if writing keys throws, the expression is still on and the property is not left blank
    if (typeof prop.setValuesAtTimes === "function") {
        try { prop.setValuesAtTimes(times, values); wrote = true; } catch (e) { wrote = false; }   // VERIFY ON LAPTOP
    }
    if (!wrote) {
        for (i = 0; i < times.length; i++) { prop.setValueAtTime(times[i], values[i]); }
    }
    prop.expression = "";
    st = _aeExState(comp, prop, false);
    row.keys = prop.numKeys;
    row.sampled = times.length;
    row.from = times[0];
    row.to = times[times.length - 1];
    row.step = step;
    row.expressionCleared = (st.expression === "");
    row.verified = (row.keys === times.length) && row.expressionCleared;
    row.ok = row.verified;
    if (!row.ok) { row.error = "read-back mismatch: " + row.keys + " keys for " + times.length + " samples"; }
    return row;
}

function aeExpressionBake(specJson) {
    try {
        var spec = _aeExSpec(specJson);
        var comp = _aeComp();
        var items = [];
        _aeGroup(String(spec.label || "Nimbus: bake expression"), function () {
            _aeExEach(comp, spec, function (prop, info) {
                if (!prop) { items.push({ layer: info.layerRef, ok: false, error: info.error }); return; }
                try { items.push(_aeExBakeOne(comp, prop, info, spec)); }
                catch (e) { items.push({ layer: info.layerIndex, layerName: info.layerName, property: info.names.join(" > "), ok: false, error: _aeErrText(e) }); }
            });
        });
        var baked = 0, i;
        for (i = 0; i < items.length; i++) { if (items[i].ok) { baked++; } }
        return _aeOk({ items: items, baked: baked, failed: items.length - baked, undoSteps: 1 });
    } catch (err) { return _aeErr("expression bake failed: " + _aeErrText(err)); }
}

// ---- error scan -----------------------------------------------------------------------------------------------------------

function _aeExScanComp(c, out, includeOff) {
    var i, l, budget;
    for (i = 1; i <= c.numLayers; i++) {
        l = c.layer(i);
        budget = { count: 0, truncated: false };
        (function (layer) {
            _aeExWalk(layer, [], [], function (p, nm, mm) {
                var err = String(_aeTry(function () { return p.expressionError; }, ""));
                var on = !!_aeTry(function () { return p.expressionEnabled; }, false);
                var row;
                out.scanned++;
                if (err !== "" || (includeOff && !on)) {
                    row = {
                        comp: String(c.name), layer: layer.index, layerName: String(layer.name), property: nm.join(" > "), path: mm,
                        enabled: on, error: err, line: _aeExLine(err),
                        expression: String(_aeTry(function () { return p.expression; }, "")).substring(0, 160)
                    };
                    if (err !== "") { out.errors.push(row); } else { out.disabled.push(row); }
                }
            }, budget);
        })(l);
        if (budget.truncated) { out.truncated = true; }
    }
}

function aeExpressionErrors(specJson) {
    try {
        var spec = _aeExSpec(specJson);
        var out = { errors: [], disabled: [], scanned: 0, comps: 0, truncated: false };
        var includeOff = spec.includeDisabled !== false;
        var scope = spec.scope || "comp";
        var i, it;
        if (scope === "project") {
            for (i = 1; i <= app.project.numItems; i++) {
                it = app.project.item(i);
                if (it instanceof CompItem) { _aeExScanComp(it, out, includeOff); out.comps++; }
            }
        } else {
            _aeExScanComp(_aeComp(), out, includeOff);
            out.comps = 1;
        }
        out.ok = out.errors.length === 0;
        return _aeOk(out);
    } catch (err) { return _aeErr("expression error scan failed: " + _aeErrText(err)); }
}
