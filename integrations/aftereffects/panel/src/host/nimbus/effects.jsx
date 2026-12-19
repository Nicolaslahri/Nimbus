// Nimbus After Effects effects (ES3 ExtendScript): add, set, list, remove, toggle, reorder and copy effects by MATCH NAME.
// Rules this file keeps: parameters and effects are found by matchName (display names are localised and only a fuzzy
// fallback); every mutation is one _aeGroup; after addProperty the effect is RE-FETCHED by propertyIndex because adding to
// an indexed group invalidates earlier references; setValue only on un-keyed properties (setValueAtTime otherwise);
// every value is read back and reported as verified.
// Anything marked VERIFY ON LAPTOP is written from Adobe's documentation and has not run in a real After Effects.

var _AE_FX_PARADE = "ADBE Effect Parade";

function _aeFxKey(s) { return String(s).toLowerCase().replace(/&/g, "and").replace(/colour/g, "color").replace(/[^a-z0-9]+/g, ""); }

function _aeFxSpec(specJson) {
    if (specJson === undefined || specJson === null || specJson === "") return {};
    if (typeof specJson === "string") return JSON.parse(specJson);
    return specJson;
}

function _aeFxIsArray(x) { return Object.prototype.toString.call(x) === "[object Array]"; }

// ---- layers ---------------------------------------------------------------------------------------------------------

// spec.layers (or .layer): numbers (1-based index), names, or "selected"/missing = the selected layers.
function _aeFxLayers(comp, want) {
    var out = [], i, j, found;
    if (want === undefined || want === null || want === "" || want === "selected") {
        var sel = _aeTry(function () { return comp.selectedLayers; }, []);
        for (i = 0; i < sel.length; i++) out.push(sel[i]);
        if (!out.length) throw new Error("select a layer first");
        return out;
    }
    if (!_aeFxIsArray(want)) want = [want];
    for (i = 0; i < want.length; i++) {
        found = null;
        if (typeof want[i] === "number") {
            found = _aeTry(function () { return comp.layer(want[i]); }, null);
        } else {
            for (j = 1; j <= comp.numLayers; j++) {
                if (_aeFxKey(comp.layer(j).name) === _aeFxKey(want[i])) { found = comp.layer(j); break; }
            }
        }
        if (!found) throw new Error("no layer " + want[i]);
        out.push(found);
    }
    return out;
}

function _aeFxParade(layer) {
    var parade = _aeTry(function () { return layer.property(_AE_FX_PARADE); }, null);
    if (!parade) throw new Error("layer " + layer.index + " (" + layer.name + ") cannot take effects");
    return parade;
}

// ---- effect selection ----------------------------------------------------------------------------------------------------

// Indexes in the parade picked by sel: a number (index), a string (matchName, then name, then loose name), or
// {index, matchName, name, which:"first"|"last"|"all"}. null/"all" = every effect.
function _aeFxSelect(parade, sel, all) {
    var n = parade.numProperties, out = [], i, c, which = "first";
    if (sel === undefined || sel === null || sel === "" || sel === "all") {
        for (i = 1; i <= n; i++) out.push(i);
        return out;
    }
    if (typeof sel === "object") {
        which = sel.which || (sel.all ? "all" : "first");
        if (sel.index) return (sel.index >= 1 && sel.index <= n) ? [Number(sel.index)] : [];
        sel = sel.matchName || sel.name;
        if (!sel) return [];
    }
    if (typeof sel === "number") return (sel >= 1 && sel <= n) ? [sel] : [];
    var key = _aeFxKey(sel), pass, hit;
    for (pass = 0; pass < 4 && !out.length; pass++) {
        for (i = 1; i <= n; i++) {
            c = parade.property(i);
            if (pass === 0) hit = (c.matchName === sel);
            else if (pass === 1) hit = (String(c.name).toLowerCase() === String(sel).toLowerCase());
            else if (pass === 2) hit = (_aeFxKey(c.matchName) === key || _aeFxKey(c.name) === key);
            else hit = (key.length > 1 && _aeFxKey(c.name).indexOf(key) >= 0);
            if (hit) out.push(i);
        }
    }
    if (all || which === "all") return out;
    if (!out.length) return out;
    return [which === "last" ? out[out.length - 1] : out[0]];
}

// ---- value kinds, reading, comparing --------------------------------------------------------------------------------------

function _aeFxKind(p) {
    var t = _aeTry(function () { return p.propertyValueType; }, -1);
    if (typeof PropertyValueType === "undefined") return "number";
    if (t === PropertyValueType.NO_VALUE) return "none";
    if (t === PropertyValueType.CUSTOM_VALUE) return "custom";
    if (t === PropertyValueType.COLOR) return "color";
    if (t === PropertyValueType.LAYER_INDEX) return "layer";
    if (t === PropertyValueType.MASK_INDEX) return "mask";
    if (t === PropertyValueType.TwoD_SPATIAL || t === PropertyValueType.TwoD) return "point";
    if (t === PropertyValueType.ThreeD_SPATIAL || t === PropertyValueType.ThreeD) return "point3d";
    if (t === PropertyValueType.OneD) return "number";
    return "other";
}

function _aeFxPlain(v) {
    if (v !== null && typeof v === "object" && typeof v.length === "number") {
        var a = [], i;
        for (i = 0; i < v.length; i++) a.push(v[i]);
        return a;
    }
    return v;
}

function _aeFxRead(comp, prop) {
    var v;
    try {
        v = (prop.numKeys > 0) ? prop.valueAtTime(comp.time, false) : prop.value;
    } catch (e) { return null; }
    return _aeFxPlain(v);
}

function _aeFxSame(want, got) {
    var i;
    if (_aeFxIsArray(want)) {
        if (!_aeFxIsArray(got)) return false;
        for (i = 0; i < want.length; i++) { if (!_aeFxSame(want[i], got[i])) return false; }
        return true;
    }
    if (typeof want === "boolean") want = want ? 1 : 0;
    if (typeof want === "number" && typeof got === "number") return Math.abs(want - got) <= 0.001 + 0.001 * Math.abs(want);
    return want === got;
}

// What setValue wants: colours get an alpha, booleans become 1/0 (VERIFY ON LAPTOP: checkbox accepts 1/0).
function _aeFxCoerce(prop, v) {
    if (typeof v === "boolean") return v ? 1 : 0;
    if (typeof v === "string" && _aeFxKind(prop) === "layer") {       // Layer Control / Set Matte take a layer INDEX, not a name
        var cmp = _aeComp(), j;
        for (j = 1; j <= cmp.numLayers; j++) { if (_aeFxKey(cmp.layer(j).name) === _aeFxKey(v)) return j; }
        throw new Error("no layer called " + v);
    }
    if (_aeFxIsArray(v) && _aeFxKind(prop) === "color" && v.length === 3) return [v[0], v[1], v[2], 1];
    return v;
}

// ---- finding a parameter -------------------------------------------------------------------------------------------------

// Leaf properties of a group, depth-limited: [{prop, path:[matchNames], idx:[indexes]}].
function _aeFxLeaves(group, depth, path, idx, out) {
    var i, c, n = _aeTry(function () { return group.numProperties; }, 0);
    for (i = 1; i <= n; i++) {
        c = _aeTry(function () { return group.property(i); }, null);
        if (!c) continue;
        if (c.propertyType === PropertyType.PROPERTY) {
            out.push({ prop: c, path: path.concat([c.matchName]), idx: idx.concat([i]) });
        } else if (depth > 1) {
            _aeFxLeaves(c, depth - 1, path.concat([c.matchName]), idx.concat([i]), out);
        }
    }
    return out;
}

function _aeFxWalk(fx, path) {
    var cur = fx, i;
    for (i = 0; i < path.length; i++) {
        cur = _aeTry(function () { return cur.property(path[i]); }, null);
        if (!cur) return null;
    }
    return cur;
}

// {prop, matchName, resolved:true when found by display name}. p = {matchName|path, name}. Never throws.
function _aeFxFindParam(fx, p) {
    var hit = null, i;
    if (p.path && p.path.length) {
        hit = _aeFxWalk(fx, p.path);
        if (hit) return { prop: hit, matchName: hit.matchName, resolved: false };
    }
    if (p.matchName) {
        hit = _aeTry(function () { return fx.property(p.matchName); }, null);
        if (hit && hit.propertyType === PropertyType.PROPERTY) return { prop: hit, matchName: hit.matchName, resolved: false };
    }
    var want = _aeFxKey(p.name || p.alias || "");
    if (!want) return null;
    var leaves = _aeFxLeaves(fx, 3, [], [], []), pass, l;
    for (pass = 0; pass < 3; pass++) {
        for (i = 0; i < leaves.length; i++) {
            l = _aeFxKey(leaves[i].prop.name);
            if ((pass === 0 && l === want) || (pass === 1 && l.indexOf(want) === 0) || (pass === 2 && want.length > 2 && l.indexOf(want) >= 0)) {
                return { prop: leaves[i].prop, matchName: leaves[i].prop.matchName, resolved: true };
            }
        }
    }
    return null;
}

// ---- setting one parameter -------------------------------------------------------------------------------------------------

// p = {alias, matchName, path, name, value, op:"mul"|"add", keys:[{time,value}], expression}. Returns the report row.
function _aeFxSetParam(comp, fx, p) {
    var f = _aeFxFindParam(fx, p);
    var label = p.alias || p.matchName || p.name;
    if (!f) return { error: "no parameter " + label + " on " + fx.name };
    var prop = f.prop, i, wanted, k;
    if (p.keys && p.keys.length) {
        for (i = 0; i < p.keys.length; i++) {
            k = p.keys[i];
            prop.setValueAtTime(k.time, _aeFxCoerce(prop, k.value));
        }
        wanted = _aeFxCoerce(prop, p.keys[p.keys.length - 1].value);
        var lastKey = p.keys[p.keys.length - 1].time;
        var got = _aeFxPlain(_aeTry(function () { return prop.valueAtTime(lastKey, false); }, null));
        return { alias: label, matchName: f.matchName, name: prop.name, keys: p.keys.length, value: got, verified: _aeFxSame(wanted, got), resolved: f.resolved };
    }
    if (p.expression !== undefined && p.expression !== null && p.value === undefined) {
        if (!prop.canSetExpression) return { error: prop.name + " cannot take an expression" };
        prop.expression = String(p.expression);
        return { alias: label, matchName: f.matchName, name: prop.name, expression: true, verified: _aeTry(function () { return !prop.expressionError; }, true), resolved: f.resolved };
    }
    wanted = p.value;
    if (p.op === "mul" || p.op === "add") {
        var cur = _aeFxRead(comp, prop);
        if (typeof cur !== "number") return { error: "cannot scale " + prop.name };
        wanted = (p.op === "mul") ? cur * Number(p.value) : cur + Number(p.value);
    }
    wanted = _aeFxCoerce(prop, wanted);
    if (prop.numKeys > 0) prop.setValueAtTime(comp.time, wanted);   // setValue on a keyed property throws
    else prop.setValue(wanted);
    var back = _aeFxRead(comp, prop);
    return { alias: label, matchName: f.matchName, name: prop.name, value: back, verified: _aeFxSame(wanted, back), resolved: f.resolved };
}

function _aeFxSetAll(comp, fx, params, row, resolvedOut, effectMatch) {
    var i, r;
    for (i = 0; i < (params || []).length; i++) {
        try { r = _aeFxSetParam(comp, fx, params[i]); } catch (e) { r = { error: _aeErrText(e) }; }
        if (r.error) {
            row.failed.push({ param: params[i].alias || params[i].matchName || params[i].name, error: r.error });
        } else {
            row.set.push(r);
            if (r.resolved) resolvedOut.push({ effect: effectMatch, alias: params[i].alias || null, matchName: r.matchName, name: r.name });
        }
    }
}

// ---- adding -------------------------------------------------------------------------------------------------------------------

// Adds matchName to the layer's parade and returns the RE-FETCHED effect and its index. Even the parade is fetched again
// after the add: nothing taken before addProperty is trusted. Throws a plain sentence when After Effects refuses.
function _aeFxAdd(layer, matchName) {
    var parade = _aeFxParade(layer);
    if (typeof parade.canAddProperty === "function" && !parade.canAddProperty(matchName)) {
        throw new Error("After Effects cannot add \"" + matchName + "\" here (effect not installed, or not allowed on this layer)");
    }
    var before = parade.numProperties;
    var added = parade.addProperty(matchName);
    // The handle addProperty returns may be dead already (indexed group rebuilt): read its index inside a try, then PROVE the
    // index by matchName on a fresh parade. New effects are appended at the end; the top is the other documented-by-use spot.
    var idx = _aeTry(function () { return added.propertyIndex; }, 0);
    parade = _aeFxParade(layer);
    var fx = null, c, cands = [idx, parade.numProperties, 1], k;
    for (k = 0; k < cands.length && !fx; k++) {
        if (cands[k] >= 1 && cands[k] <= parade.numProperties) {
            c = _aeTry(function () { return parade.property(cands[k]); }, null);
            if (c && c.matchName === matchName && (k === 0 || parade.numProperties === before + 1)) { fx = c; idx = cands[k]; }
        }
    }
    if (!fx) {
        var i;
        for (i = parade.numProperties; i >= 1; i--) {
            if (parade.property(i).matchName === matchName) { fx = parade.property(i); idx = i; break; }
        }
    }
    if (!fx) throw new Error("added " + matchName + " but could not find it again");
    return { fx: fx, index: idx };
}

// spec: {layers|layer, effect:{matchName, label?, params:[..]} | effects:[..], reuse?:bool}. reuse = set params on an
// effect with the same matchName instead of adding a second one.
function aeEffectApply(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var layers = _aeFxLayers(comp, spec.layers !== undefined ? spec.layers : spec.layer);
    var effects = spec.effects || (spec.effect ? [spec.effect] : []);
    if (!effects.length) throw new Error("no effect given");
    var resolved = [], rows = [], applied = 0;
    _aeGroup("Nimbus: " + (spec.label || (effects[0].label || effects[0].matchName)), function () {
        var li, ei, layer, parade, row, eff, add, idx, fx;
        for (li = 0; li < layers.length; li++) {
            layer = layers[li];
            for (ei = 0; ei < effects.length; ei++) {
                eff = effects[ei];
                row = { layer: layer.index, layerName: layer.name, matchName: eff.matchName, set: [], failed: [] };
                rows.push(row);
                try {
                    if (layer.locked) throw new Error("layer " + layer.index + " is locked");
                    parade = _aeFxParade(layer);
                    idx = 0;
                    if (spec.reuse) {
                        var have = _aeFxSelect(parade, { matchName: eff.matchName, which: "last" });
                        if (have.length) { idx = have[0]; row.reused = true; }
                    }
                    if (!idx) {
                        add = _aeFxAdd(layer, eff.matchName);
                        idx = add.index;
                    }
                    fx = _aeFxParade(layer).property(idx);          // always a fresh reference
                    row.effect = idx;
                    row.effectName = fx.name;
                    if (eff.name) { fx.name = String(eff.name); row.effectName = fx.name; }
                    if (eff.enabled === false) fx.enabled = false;
                    _aeFxSetAll(comp, fx, eff.params, row, resolved, eff.matchName);
                    applied++;
                } catch (e) {
                    row.error = _aeErrText(e);
                }
            }
        }
    });
    return { version: _aeVersion(), applied: applied, layers: rows, resolved: resolved };
}

// spec: {layers, effect: selector, params:[..], all?:bool}. Only existing effects.
function aeEffectSet(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var layers = _aeFxLayers(comp, spec.layers !== undefined ? spec.layers : spec.layer);
    var resolved = [], rows = [], changed = 0;
    _aeGroup("Nimbus: set effect", function () {
        var li, k, layer, parade, picks, row, fx;
        for (li = 0; li < layers.length; li++) {
            layer = layers[li];
            row = { layer: layer.index, layerName: layer.name, effects: [] };
            rows.push(row);
            try {
                if (layer.locked) throw new Error("layer " + layer.index + " is locked");
                parade = _aeFxParade(layer);
                picks = _aeFxSelect(parade, spec.effect, !!spec.all);
                if (!picks.length) throw new Error("no effect " + (typeof spec.effect === "object" ? JSON.stringify(spec.effect) : spec.effect) + " on layer " + layer.index);
                for (k = 0; k < picks.length; k++) {
                    fx = parade.property(picks[k]);
                    var one = { effect: picks[k], effectName: fx.name, matchName: fx.matchName, set: [], failed: [] };
                    if (spec.enabled === true || spec.enabled === false) fx.enabled = spec.enabled;
                    _aeFxSetAll(comp, fx, spec.params, one, resolved, fx.matchName);
                    row.effects.push(one);
                    if (one.set.length) changed++;
                }
            } catch (e) { row.error = _aeErrText(e); }
        }
    });
    return { version: _aeVersion(), changed: changed, layers: rows, resolved: resolved };
}

// ---- listing / probing -------------------------------------------------------------------------------------------------------

function _aeFxNode(p, depth, values, comp, index) {
    var node = { index: index, name: p.name, matchName: p.matchName };
    if (p.propertyType === PropertyType.PROPERTY) {
        node.kind = _aeFxKind(p);
        node.valueType = _aeTry(function () { return p.propertyValueType; }, null);
        node.keys = _aeTry(function () { return p.numKeys; }, 0);
        if (values && node.kind !== "none" && node.kind !== "custom") node.value = _aeFxRead(comp, p);
        if (_aeTry(function () { return p.hasMin; }, false)) node.min = _aeTry(function () { return p.minValue; }, null);
        if (_aeTry(function () { return p.hasMax; }, false)) node.max = _aeTry(function () { return p.maxValue; }, null);
        node.unit = _aeTry(function () { return p.unitsText; }, "");
        if (_aeTry(function () { return p.isDropdownEffect; }, false)) node.kind = "dropdown";
        if (_aeTry(function () { return p.expressionEnabled; }, false)) node.expression = _aeTry(function () { return p.expression; }, "");
    } else {
        node.kind = "group";
        if (depth > 1) {
            node.children = [];
            var i, n = _aeTry(function () { return p.numProperties; }, 0);
            for (i = 1; i <= n; i++) {
                var c = _aeTry(function () { return p.property(i); }, null);
                if (c) node.children.push(_aeFxNode(c, depth - 1, values, comp, i));
            }
        }
    }
    return node;
}

// spec: {layers, effect?: selector, depth?: 1 = effects only, 2 (default) = their parameters, 3 = nested groups, values?: true}.
// This is also the PROBE that fills in unknown parameter matchNames: run it on a layer after adding the effect.
function aeEffectList(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var layers = _aeFxLayers(comp, spec.layers !== undefined ? spec.layers : spec.layer);
    var depth = spec.depth || 2, values = (spec.values !== false), rows = [], li, k;
    for (li = 0; li < layers.length; li++) {
        var layer = layers[li], row = { layer: layer.index, layerName: layer.name, effects: [] };
        rows.push(row);
        try {
            var parade = _aeFxParade(layer);
            var picks = _aeFxSelect(parade, spec.effect, true);
            for (k = 0; k < picks.length; k++) {
                var fx = parade.property(picks[k]);
                var e = { index: picks[k], name: fx.name, matchName: fx.matchName, enabled: _aeTry(function () { return fx.enabled; }, true) };
                if (depth > 1) {
                    e.params = [];
                    var j, n = _aeTry(function () { return fx.numProperties; }, 0);
                    for (j = 1; j <= n; j++) {
                        var c = _aeTry(function () { return fx.property(j); }, null);
                        if (c) e.params.push(_aeFxNode(c, depth - 1, values, comp, j));
                    }
                }
                row.effects.push(e);
            }
        } catch (err) { row.error = _aeErrText(err); }
    }
    return { version: _aeVersion(), layers: rows };
}

// ---- remove / toggle / reorder -----------------------------------------------------------------------------------------------

// spec: {layers, effect: selector|null (null/"all" = every effect), all?}
function aeEffectRemove(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var layers = _aeFxLayers(comp, spec.layers !== undefined ? spec.layers : spec.layer);
    var rows = [], removed = 0;
    _aeGroup("Nimbus: remove effect", function () {
        var li, k, layer, parade, picks, row;
        for (li = 0; li < layers.length; li++) {
            layer = layers[li];
            row = { layer: layer.index, layerName: layer.name, removed: [] };
            rows.push(row);
            try {
                if (layer.locked) throw new Error("layer " + layer.index + " is locked");
                parade = _aeFxParade(layer);
                picks = _aeFxSelect(parade, spec.effect, !!spec.all);
                if (!picks.length) { row.removed = []; continue; }
                for (k = picks.length - 1; k >= 0; k--) {       // highest index first, each one fetched fresh
                    var fx = _aeFxParade(layer).property(picks[k]);      // fetched again: each remove invalidates the rest
                    row.removed.push(fx.name);
                    fx.remove();
                    removed++;
                }
            } catch (e) { row.error = _aeErrText(e); }
        }
    });
    return { removed: removed, layers: rows };
}

// spec: {layers, effect: selector, enabled: true|false|"toggle"}
function aeEffectToggle(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var layers = _aeFxLayers(comp, spec.layers !== undefined ? spec.layers : spec.layer);
    var rows = [], changed = 0;
    _aeGroup("Nimbus: toggle effect", function () {
        var li, k, layer, parade, picks, row;
        for (li = 0; li < layers.length; li++) {
            layer = layers[li];
            row = { layer: layer.index, layerName: layer.name, effects: [] };
            rows.push(row);
            try {
                parade = _aeFxParade(layer);
                picks = _aeFxSelect(parade, spec.effect, !!spec.all);
                for (k = 0; k < picks.length; k++) {
                    var fx = parade.property(picks[k]);
                    fx.enabled = (spec.enabled === true || spec.enabled === false) ? spec.enabled : !fx.enabled;
                    row.effects.push({ effect: picks[k], name: fx.name, enabled: fx.enabled });
                    changed++;
                }
            } catch (e) { row.error = _aeErrText(e); }
        }
    });
    return { changed: changed, layers: rows };
}

// spec: {layers, effect: selector, to: index | "top" | "bottom" | "up" | "down"}. Index 1 is the top of the stack.
function aeEffectReorder(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var layers = _aeFxLayers(comp, spec.layers !== undefined ? spec.layers : spec.layer);
    var rows = [], moved = 0;
    _aeGroup("Nimbus: reorder effect", function () {
        var li, layer, parade, picks, row, n, to, fx;
        for (li = 0; li < layers.length; li++) {
            layer = layers[li];
            row = { layer: layer.index, layerName: layer.name };
            rows.push(row);
            try {
                parade = _aeFxParade(layer);
                n = parade.numProperties;
                picks = _aeFxSelect(parade, spec.effect, false);
                if (!picks.length) throw new Error("no such effect on layer " + layer.index);
                to = spec.to;
                if (to === "top") to = 1;
                else if (to === "bottom") to = n;
                else if (to === "up") to = Math.max(1, picks[0] - 1);
                else if (to === "down") to = Math.min(n, picks[0] + 1);
                to = Math.max(1, Math.min(n, Number(to)));
                fx = parade.property(picks[0]);
                row.from = picks[0];
                var moving = fx.name;
                fx.moveTo(to);                 // VERIFY ON LAPTOP: PropertyBase.moveTo on an effect in the parade
                row.to = to;
                row.name = moving;
                moved++;
            } catch (e) { row.error = _aeErrText(e); }
        }
    });
    return { moved: moved, layers: rows };
}

// ---- copy -----------------------------------------------------------------------------------------------------------------------

// Every leaf parameter of an effect: [{path, idx, value | keys:[{time,value}], expression}], custom/no-value ones skipped.
function _aeFxCapture(comp, fx) {
    var leaves = _aeFxLeaves(fx, 4, [], [], []), out = [], skipped = [], i, l, p, kind, row, k;
    for (i = 0; i < leaves.length; i++) {
        l = leaves[i]; p = l.prop; kind = _aeFxKind(p);
        if (kind === "none" || kind === "custom") { skipped.push(p.name); continue; }
        row = { path: l.path, idx: l.idx, name: p.name };
        if (p.numKeys > 0) {
            row.keys = [];
            for (k = 1; k <= p.numKeys; k++) row.keys.push({ time: p.keyTime(k), value: _aeFxPlain(p.keyValue(k)) });
        } else {
            row.value = _aeFxPlain(p.value);
        }
        if (_aeTry(function () { return p.expressionEnabled; }, false)) row.expression = p.expression;
        out.push(row);
    }
    return { params: out, skipped: skipped };
}

function _aeFxReplay(comp, fx, cap, row) {
    var i, c, target, prop, k, status = { set: 0, failed: [] };
    for (i = 0; i < cap.params.length; i++) {
        c = cap.params[i];
        target = _aeFxFindParam(fx, { path: c.path, name: c.name });
        if (!target) { status.failed.push(c.name); continue; }
        prop = target.prop;
        try {
            if (c.expression) { if (prop.canSetExpression) prop.expression = c.expression; }
            else if (c.keys) { for (k = 0; k < c.keys.length; k++) prop.setValueAtTime(c.keys[k].time, c.keys[k].value); }
            else prop.setValue(_aeFxCoerce(prop, c.value));
            status.set++;
        } catch (e) { status.failed.push(c.name + ": " + _aeErrText(e)); }
    }
    return status;
}

// spec: {from:{layer, effect?: selector (default every effect)}, to:[layers]}. Names, order, enabled state, values, keys and
// expressions are copied; custom curves (Curves, Levels histogram) are listed under skipped. Keyframe EASE is not copied.
function aeEffectCopy(specJson) {
    var spec = _aeFxSpec(specJson), comp = _aeComp();
    var from = _aeFxLayers(comp, [spec.from.layer])[0];
    var targets = _aeFxLayers(comp, spec.to), sp = _aeFxParade(from);
    var picks = _aeFxSelect(sp, spec.from.effect, true), caps = [], i;
    if (!picks.length) throw new Error("no effects on layer " + from.index + " to copy");
    for (i = 0; i < picks.length; i++) {
        var sfx = sp.property(picks[i]);
        var cap = _aeFxCapture(comp, sfx);
        cap.matchName = sfx.matchName; cap.name = sfx.name; cap.enabled = _aeTry(function () { return sfx.enabled; }, true);
        caps.push(cap);
    }
    var rows = [], copied = 0;
    _aeGroup("Nimbus: copy effects", function () {
        var ti, ci, layer, parade, row, add, st;
        for (ti = 0; ti < targets.length; ti++) {
            layer = targets[ti];
            if (layer.index === from.index) continue;
            row = { layer: layer.index, layerName: layer.name, effects: [] };
            rows.push(row);
            try {
                if (layer.locked) throw new Error("layer " + layer.index + " is locked");
                parade = _aeFxParade(layer);
                for (ci = 0; ci < caps.length; ci++) {
                    try {
                        add = _aeFxAdd(layer, caps[ci].matchName);
                        var fx = add.fx;
                        fx.name = caps[ci].name;
                        st = _aeFxReplay(comp, fx, caps[ci], row);
                        fx.enabled = caps[ci].enabled;
                        row.effects.push({ effect: add.index, name: fx.name, set: st.set, failed: st.failed, skipped: caps[ci].skipped });
                        copied++;
                    } catch (e2) { row.effects.push({ name: caps[ci].name, error: _aeErrText(e2) }); }
                }
            } catch (e) { row.error = _aeErrText(e); }
        }
    });
    return { copied: copied, layers: rows };
}

// ---- catalog and capabilities -------------------------------------------------------------------------------------------------

// app.effects: every installed effect as {displayName, matchName, category} (VERIFY ON LAPTOP: array of objects with these keys).
function aeEffectCatalog() {
    var list = _aeTry(function () { return app.effects; }, null);
    if (!list) throw new Error("this After Effects has no app.effects");
    var out = [], i;
    for (i = 0; i < list.length; i++) {
        out.push({ displayName: String(list[i].displayName), matchName: String(list[i].matchName), category: String(list[i].category || "") });
    }
    return { version: _aeVersion(), count: out.length, effects: out };
}

// Which documented-but-unconfirmed calls this After Effects supports. Run it once on the laptop (the smoke script does).
function aeEffectCaps() {
    var caps = { version: _aeVersion(), unverified: [
        "parade.canAddProperty(matchName)", "parade.addProperty(matchName).propertyIndex readable after add",
        "effect.moveTo(index)", "app.effects list shape", "property.isDropdownEffect", "checkbox setValue(1/0)" ] };
    caps.appEffects = _aeTry(function () { return !!app.effects && app.effects.length > 0; }, false);
    caps.appEffectsCount = _aeTry(function () { return app.effects.length; }, 0);
    caps.language = _aeTry(function () { return String(app.isoLanguage); }, "");
    caps.refsSurvive = _aeCap("refsSurvive");
    caps.canAddProperty = _aeTry(function () { return _aeProbeComp(function (comp, layer) {
        var parade = layer.property(_AE_FX_PARADE);
        return { present: typeof parade.canAddProperty === "function",
                 blur: _aeTry(function () { return parade.canAddProperty("ADBE Gaussian Blur 2"); }, null),
                 bogus: _aeTry(function () { return parade.canAddProperty("NIMBUS NOT AN EFFECT"); }, null) };
    }); }, null);
    caps.moveTo = _aeTry(function () { return _aeProbeComp(function (comp, layer) {
        layer.property(_AE_FX_PARADE).addProperty("ADBE Gaussian Blur 2");
        layer.property(_AE_FX_PARADE).addProperty("ADBE Tint");
        var fx = layer.property(_AE_FX_PARADE).property(2);
        try { fx.moveTo(1); return layer.property(_AE_FX_PARADE).property(1).matchName === "ADBE Tint"; } catch (e) { return false; }
    }); }, null);
    return caps;
}

// Scratch layer for the real-app smoke script: a solid called "Nimbus FX scratch" in the comp "Nimbus Smoke" (made when missing).
// action "create" -> {comp, layer}; "clean" removes the scratch solid layers (never footage, never project items).
function aeEffectScratch(action) {
    return _aeGroup("Nimbus: effects scratch", function () {
        var comp = null, i, items = app.project.items;
        for (i = 1; i <= items.length; i++) {
            if (items[i] instanceof CompItem && items[i].name === "Nimbus Smoke") { comp = items[i]; break; }
        }
        if (String(action) === "clean") {
            var removed = 0;
            if (comp) {
                for (i = comp.numLayers; i >= 1; i--) {
                    if (comp.layer(i).name === "Nimbus FX scratch") { comp.layer(i).remove(); removed++; }
                }
            }
            return { removed: removed };
        }
        if (!comp) comp = app.project.items.addComp("Nimbus Smoke", 640, 360, 1, 5, 25);
        var solid = comp.layers.addSolid([0.5, 0.5, 0.5], "Nimbus FX scratch", 640, 360, 1);
        _aeTry(function () { comp.openInViewer(); return true; }, false);   // VERIFY ON LAPTOP: makes it the active item
        return { comp: comp.name, layer: solid.index, compId: comp.id };
    });
}
