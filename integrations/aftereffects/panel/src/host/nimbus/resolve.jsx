// Nimbus resolve skill [A03]: confirm property paths on a real layer, mirror aliases into layer comments, select layers.
// ES3 ExtendScript. Relies on _aeOk/_aeErr/_aeTry/_aeGroup/_aeComp (00_core.jsx). ae/resolve.py does the phrase work
// from the snapshot; these functions are the few things that must touch the live app.
//
// INDEXING (the classic trap): comp.layer(i) and Layer.index are 1-BASED; comp.selectedLayers is a plain 0-based JS
// array. Every function here takes and returns 1-based layer indexes and converts at the boundary.
// A path step is a matchName string, or a number = 1-based index into an indexed group (masks: ["ADBE Mask Parade", 2, "ADBE Mask Feather"]).

var AE_RESOLVE_PREFIX = "Nimbus Resolve Scratch";
var AE_ALIAS_TAG = /\{nimbus:alias=([^}]*)\}/;

function _aeResIsArray(x) { return Object.prototype.toString.call(x) === "[object Array]"; }

function _aeResLayer(comp, layerIndex) {
    var i = Number(layerIndex);
    if (isNaN(i) || i !== Math.floor(i)) throw new Error("layer index must be a whole number, got " + layerIndex);
    if (i < 1) throw new Error("layer " + i + " does not exist: layers count from 1");
    if (i > comp.numLayers) throw new Error("layer " + i + " does not exist: this comp has " + comp.numLayers + " layer" + (comp.numLayers === 1 ? "" : "s"));
    return comp.layer(i);
}

// Why a step is missing. Several top-level groups only exist when a layer feature is on, so say which one.
function _aeResMissingReason(layer, step) {
    var name = String(step);
    if (name === "ADBE Time Remapping") return "time remapping is not enabled on this layer (Layer > Time > Enable Time Remapping)";
    if (name === "ADBE Audio Group") return "this layer has no audio";
    if (name === "ADBE Text Properties") return "this is not a text layer";
    if (name === "ADBE Mask Parade") return "this layer has no masks";
    return "no property '" + name + "' here";
}

// Walk a matchName path from a layer. Returns {prop, failedAt, reason}; prop is null when a step is missing.
function _aeResWalk(layer, path) {
    var cur = layer;
    for (var s = 0; s < path.length; s++) {
        var step = path[s];
        if (!cur || typeof cur.property !== "function") return { prop: null, failedAt: s, reason: "step " + s + " has nothing below it (not a group)" };
        if (typeof step === "number") {
            if (step < 1 || step !== Math.floor(step)) return { prop: null, failedAt: s, reason: "group index " + step + " must be 1 or more" };
            var count = _aeTry(function () { return cur.numProperties; }, -1);
            if (count >= 0 && step > count) return { prop: null, failedAt: s, reason: "group has " + count + " item" + (count === 1 ? "" : "s") + ", no item " + step };
        }
        var next = null;
        try { next = cur.property(step); } catch (e) { next = null; }
        if (!next) return { prop: null, failedAt: s, reason: _aeResMissingReason(layer, step) };
        cur = next;
    }
    return { prop: cur, failedAt: -1, reason: "" };
}

function _aeResIsPositionPath(path) {
    var last = String(path[path.length - 1]);
    return last === "ADBE Position" || /^ADBE Position_[012]$/.test(last);
}

// dimensionsSeparated of the layer's Position, however the path got there.
function _aeResSeparated(layer) {
    return _aeTry(function () {
        return layer.property("ADBE Transform Group").property("ADBE Position").dimensionsSeparated === true;
    }, false);
}

function _aeResRow(layer, path) {
    var w = _aeResWalk(layer, path);
    var row = { path: path, exists: !!w.prop };
    if (!w.prop) {
        row.reason = w.reason;
        if (/^ADBE Position_[012]$/.test(String(path[path.length - 1])) && !_aeResSeparated(layer))
            row.reason = "position is not separated (dimensionsSeparated is false), so X/Y/Z do not exist yet";
        row.dimensionsSeparated = _aeResSeparated(layer);
        return row;
    }
    var p = w.prop;
    var isLeaf = true;
    // A group has numProperties; a leaf Property has propertyValueType and canSetExpression.
    if (typeof PropertyType !== "undefined") isLeaf = (_aeTry(function () { return p.propertyType; }, null) === PropertyType.PROPERTY);
    row.matchName = _aeTry(function () { return p.matchName; }, "");
    row.name = _aeTry(function () { return p.name; }, "");
    row.isGroup = !isLeaf;
    row.propertyValueType = isLeaf ? _aeTry(function () { return p.propertyValueType; }, null) : null;
    row.numKeys = isLeaf ? _aeTry(function () { return p.numKeys; }, 0) : null;
    row.canSetExpression = isLeaf ? _aeTry(function () { return p.canSetExpression; }, false) === true : false;
    row.dimensionsSeparated = _aeResIsPositionPath(path) ? _aeResSeparated(layer) : false;
    return row;
}

// aeResolveCheck(layerIndex, pathJson): confirm one path (["ADBE Transform Group","ADBE Position"]) or several (a list of
// paths) exist on the live layer. -> {layer:{index,name}, results:[{path, exists, matchName, propertyValueType, numKeys,
// canSetExpression, dimensionsSeparated, reason}], ok}. Read-only: no undo group.
function aeResolveCheck(layerIndex, pathJson) {
    try {
        var comp = _aeComp();
        var layer = _aeResLayer(comp, layerIndex);
        var paths = (typeof pathJson === "string") ? JSON.parse(pathJson) : pathJson;
        if (!_aeResIsArray(paths) || paths.length === 0) return _aeErr("give a property path: a list of matchNames");
        if (!_aeResIsArray(paths[0])) paths = [paths];
        var rows = [], ok = true;
        for (var i = 0; i < paths.length; i++) {
            var row = _aeResRow(layer, paths[i]);
            if (!row.exists) ok = false;
            rows.push(row);
        }
        return _aeOk({ layer: { index: layer.index, name: layer.name }, results: rows, ok: ok });
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

// ---- aliases mirrored into the layer comment: {nimbus:alias=logo|hero} (survives renames) --------------------------------

function _aeResCleanAlias(a) { return String(a).replace(/[{}|]/g, "").replace(/^\s+|\s+$/g, "").toLowerCase(); }

function _aeResAliasList(comment) {
    var m = AE_ALIAS_TAG.exec(String(comment || ""));
    if (!m || m[1] === "") return [];
    return m[1].split("|");
}

function _aeResAliasComment(comment, list) {
    var rest = String(comment || "").replace(AE_ALIAS_TAG, "").replace(/\s+$/, "");
    if (list.length === 0) return rest;
    return rest + (rest === "" ? "" : " ") + "{nimbus:alias=" + list.join("|") + "}";
}

// aeAliasMark(layerIndex, alias, remove): add (or with remove=true drop) an alias in the layer's comment. One undo group.
// An alias belongs to one layer: it is taken off any other layer of the comp first. -> {index, name, aliases, verified}.
function aeAliasMark(layerIndex, alias, remove) {
    try {
        var comp = _aeComp();
        var layer = _aeResLayer(comp, layerIndex);
        var key = _aeResCleanAlias(alias);
        if (key === "") return _aeErr("which alias?");
        return _aeOk(_aeGroup(remove ? "Forget layer name" : "Name layer", function () {
            var n, other;
            for (n = 1; n <= comp.numLayers; n++) {
                other = comp.layer(n);
                if (other.index === layer.index) continue;
                var theirs = _aeResAliasList(other.comment), kept = [], had = false;
                for (var k = 0; k < theirs.length; k++) { if (theirs[k] === key) had = true; else kept.push(theirs[k]); }
                if (had) other.comment = _aeResAliasComment(other.comment, kept);
            }
            var mine = _aeResAliasList(layer.comment), out = [], present = false;
            for (n = 0; n < mine.length; n++) { if (mine[n] === key) present = true; else out.push(mine[n]); }
            if (!remove) out.push(key);
            layer.comment = _aeResAliasComment(layer.comment, out);
            var back = _aeResAliasList(layer.comment), found = false;
            for (n = 0; n < back.length; n++) if (back[n] === key) found = true;
            return { index: layer.index, name: layer.name, aliases: back, verified: remove ? !found : found };
        }));
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

// aeAliasFind(alias): the layer of the open comp that carries this alias in its comment, or null.
function aeAliasFind(alias) {
    try {
        var comp = _aeComp();
        var key = _aeResCleanAlias(alias);
        for (var n = 1; n <= comp.numLayers; n++) {
            var l = comp.layer(n), list = _aeResAliasList(l.comment);
            for (var k = 0; k < list.length; k++) if (list[k] === key) return _aeOk({ index: l.index, name: l.name });
        }
        return _aeOk(null);
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

// ---- selection -----------------------------------------------------------------------------------------------------------

// aeResolveSelect(indices, additive): select layers by 1-based index (replaces the selection unless additive).
// Selection is not a project edit: no undo group, so "undo that" never has a phantom entry. Reads the selection back
// through comp.selectedLayers (a 0-based array of Layer objects) and compares by Layer.index (1-based).
function aeResolveSelect(indices, additive) {
    try {
        var comp = _aeComp();
        if (typeof indices === "string") indices = JSON.parse(indices);
        if (!_aeResIsArray(indices) || indices.length === 0) return _aeErr("which layers to select?");
        var targets = [], i;
        var seenIdx = {};
        for (i = 0; i < indices.length; i++) {
            var tl = _aeResLayer(comp, indices[i]);   // guards 0 and out of range
            if (seenIdx[tl.index]) continue;          // the same layer twice must not look like a failed selection
            seenIdx[tl.index] = true;
            targets.push(tl);
        }
        if (!additive) {
            var now = _aeTry(function () { return comp.selectedLayers; }, []);
            for (i = 0; i < now.length; i++) now[i].selected = false;
        }
        for (i = 0; i < targets.length; i++) targets[i].selected = true;
        var after = _aeTry(function () { return comp.selectedLayers; }, []);
        var got = [];
        for (i = 0; i < after.length; i++) got.push(after[i].index);
        var verified = true;
        for (i = 0; i < targets.length; i++) {
            var seen = false;
            for (var k = 0; k < got.length; k++) if (got[k] === targets[i].index) seen = true;
            if (!seen) verified = false;
        }
        if (!additive && got.length !== targets.length) verified = false;
        return _aeOk({ selected: got, verified: verified });
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

// ---- capability probe -----------------------------------------------------------------------------------------------------

// aeResolveCaps(): which of the calls this skill leans on exist in this After Effects. Everything marked VERIFY ON LAPTOP
// below shows up here, so ae.setup / the smoke script can tell "missing in this version" from "our bug".
function aeResolveCaps() {
    try {
        var comp = _aeComp();
        var caps = { selectedLayers: typeof _aeTry(function () { return comp.selectedLayers; }, undefined) === "object" };
        if (comp.numLayers > 0) {
            var l = comp.layer(1);
            caps.layerComment = typeof _aeTry(function () { return l.comment; }, undefined) === "string";   // VERIFY ON LAPTOP
            caps.layerLabel = typeof _aeTry(function () { return l.label; }, undefined) === "number";
            var pos = _aeTry(function () { return l.property("ADBE Transform Group").property("ADBE Position"); }, null);
            caps.dimensionsSeparated = !!pos && typeof _aeTry(function () { return pos.dimensionsSeparated; }, undefined) === "boolean";   // VERIFY ON LAPTOP
            caps.canSetExpression = !!pos && typeof _aeTry(function () { return pos.canSetExpression; }, undefined) === "boolean";
            caps.propertyValueType = !!pos && typeof _aeTry(function () { return pos.propertyValueType; }, undefined) === "number";
        }
        return _aeOk({ caps: caps, layers: comp.numLayers });
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

// ---- scratch layer for tools/smoke_checks/ae_resolve.py ----------------------------------------------------------------

// aeResolveScratch(action, layerIndex, newName, separate): make | rename | remove a scratch solid named "Nimbus Resolve Scratch*".
// remove refuses any layer whose name does not start with that prefix, so it can never delete user work.
function aeResolveScratch(action, layerIndex, newName, separate) {
    try {
        var comp = _aeComp();
        return _aeOk(_aeGroup("Nimbus resolve scratch", function () {
            var layer;
            if (action === "make") {
                layer = comp.layers.addSolid([0.5, 0.5, 0.5], AE_RESOLVE_PREFIX, comp.width, comp.height, comp.pixelAspect, 1);   // VERIFY ON LAPTOP: addSolid signature
                if (separate) layer.property("ADBE Transform Group").property("ADBE Position").dimensionsSeparated = true;
                return { index: layer.index, name: layer.name };
            }
            layer = _aeResLayer(comp, layerIndex);
            if (String(layer.name).substring(0, AE_RESOLVE_PREFIX.length) !== AE_RESOLVE_PREFIX) throw new Error("not a Nimbus scratch layer: " + layer.name);
            if (action === "rename") { layer.name = String(newName); return { index: layer.index, name: layer.name }; }
            if (action === "remove") {
                var src = _aeTry(function () { return layer.source; }, null);
                layer.remove();
                // layer.remove() leaves the solid item behind in the project's Solids folder; drop ours when nothing else uses it.
                // Project items only, never a file on disk.
                if (src && String(src.name).substring(0, AE_RESOLVE_PREFIX.length) === AE_RESOLVE_PREFIX
                    && _aeTry(function () { return src.usedIn.length; }, 1) === 0) _aeTry(function () { src.remove(); return true; }, false);
                return { removed: true };
            }
            throw new Error("unknown action " + action);
        }));
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}
