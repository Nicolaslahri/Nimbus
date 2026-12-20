// Nimbus After Effects: new comps, social-size variants, safe-zone guides, comp settings (ES3 ExtendScript).
// Every mutation runs inside _aeGroup (one undo entry per call). Calls from Python carry one JSON argument, specJson.
// Anything marked VERIFY ON LAPTOP is written from the documented API and has not run in a real After Effects.

var _AE_SAFE_PREFIX = "Nimbus Safe Zone";
var _AE_COMP_MIN_SIZE = 4;       // AE comp width/height range 4..30000
var _AE_COMP_MAX_SIZE = 30000;
var _AE_COMP_MAX_SECONDS = 10800; // 3 hours
var _AE_STILL_SECONDS = 5;

// ---- small helpers -------------------------------------------------------------------------------------------------

function _aeCompSpec(specJson) {
    if (specJson === undefined || specJson === null || specJson === "") return {};
    if (typeof specJson === "string") return JSON.parse(specJson);
    return specJson;
}

// A finite number, or fallback (strings like "match" and empty values are not numbers).
function _aeCompNum(v, fallback) {
    if (v === undefined || v === null || v === "" || typeof v === "boolean") return fallback;
    var n = Number(v);
    return isNaN(n) || !isFinite(n) ? fallback : n;
}

function _aeCompSize(v, what) {
    var n = Math.round(Number(v));
    if (isNaN(n) || n < _AE_COMP_MIN_SIZE || n > _AE_COMP_MAX_SIZE) {
        throw new Error(what + " must be " + _AE_COMP_MIN_SIZE + " to " + _AE_COMP_MAX_SIZE + " px (got " + v + ")");
    }
    return n;
}

function _aeCompFps(v) {
    var n = Number(v);
    if (isNaN(n) || n < 1 || n > 99) throw new Error("frame rate must be 1 to 99 (got " + v + ")");
    return n;
}

function _aeCompSeconds(v, fps) {
    var n = Number(v);
    if (isNaN(n) || n <= 0) throw new Error("duration must be above 0 seconds (got " + v + ")");
    var least = 1 / fps;
    if (n < least) n = least;
    if (n > _AE_COMP_MAX_SECONDS) throw new Error("a comp can be at most " + _AE_COMP_MAX_SECONDS + " seconds");
    return n;
}

function _aeCompNear(a, b, tol) { return Math.abs(Number(a) - Number(b)) <= tol; }

// Scale in percent that makes a source frame cover ("fill") or sit inside ("fit") a target frame.
function _aeCompScale(srcW, srcH, dstW, dstH, mode) {
    var sx = dstW / srcW;
    var sy = dstH / srcH;
    return (mode === "fit" ? Math.min(sx, sy) : Math.max(sx, sy)) * 100;
}

function _aeCompStartsWith(text, prefix) { return String(text).indexOf(prefix) === 0; }

// Comp names are unique on purpose: "Base", "Base 2", "Base 3" ... (case-insensitive).
function _aeCompUniqueName(base) {
    var taken = {};
    var i;
    for (i = 1; i <= app.project.numItems; i++) {
        var item = app.project.item(i);
        if (item instanceof CompItem) taken["k:" + String(item.name).toLowerCase()] = true; // prefix: "constructor" must not hit Object members
    }
    var name = String(base || "Comp");
    var n = 2;
    while (taken["k:" + name.toLowerCase()]) { name = String(base) + " " + n; n++; }
    return name;
}

function _aeCompById(id) {
    var found = _aeTry(function () { return app.project.itemByID(Number(id)); }, null); // VERIFY ON LAPTOP: Project.itemByID
    if (found instanceof CompItem) return found;
    var i;
    for (i = 1; i <= app.project.numItems; i++) {
        var item = app.project.item(i);
        if (item instanceof CompItem && item.id === Number(id)) return item;
    }
    throw new Error("no comp with id " + id);
}

function _aeCompInfo(comp) {
    return {
        id: comp.id, name: String(comp.name), width: comp.width, height: comp.height, fps: comp.frameRate,
        duration: comp.duration, pixelAspect: comp.pixelAspect, numLayers: comp.numLayers,
        workStart: comp.workAreaStart, workEnd: comp.workAreaStart + comp.workAreaDuration
    };
}

function _aeCompXf(layer, matchName) { return layer.property("ADBE Transform Group").property(matchName); }

function _aeCompSetStatic(layer, matchName, value) { _aeCompXf(layer, matchName).setValue(value); }

function _aeCompOpen(comp) { return _aeTry(function () { comp.openInViewer(); return true; }, false); } // VERIFY ON LAPTOP

// Footage and comps selected in the Project panel, in panel order.
function _aeCompSelectedSources() {
    var sel = _aeTry(function () { return app.project.selection; }, []);
    var out = [];
    var i;
    for (i = 0; i < sel.length; i++) {
        if (sel[i] instanceof FootageItem || sel[i] instanceof CompItem) out.push(sel[i]);
    }
    return out;
}

function _aeCompIsStill(item) {
    if (item instanceof CompItem) return false;
    return !(item.duration > 0) || _aeTry(function () { return item.mainSource.isStill === true; }, false);
}

function _aeCompSourceSeconds(item, stillSeconds) {
    return _aeCompIsStill(item) ? stillSeconds : item.duration;
}

// ---- new comp ------------------------------------------------------------------------------------------------------

// spec: {name, width, height, fps, duration, pixelAspect, bg:[r,g,b] 0..1, fromSelection, sequence, fit:"fit"|"fill"|"none",
//        stillSeconds, open (default true), safe:{top,bottom,left,right}, safeLabel}
// With fromSelection, size / frame rate / duration come from the selected footage unless the spec says otherwise;
// every selected item becomes a layer ("sequence": end to end instead of stacked).
function aeCompCreate(specJson) {
    var spec = _aeCompSpec(specJson);
    return _aeGroup("Nimbus: new comp", function () {
        var sources = spec.fromSelection ? _aeCompSelectedSources() : [];
        if (spec.fromSelection && sources.length === 0) throw new Error("select footage in the Project panel first");
        var stillSeconds = _aeCompNum(spec.stillSeconds, _AE_STILL_SECONDS);
        var first = null;
        var i;
        for (i = 0; i < sources.length && !first; i++) {
            if (sources[i].width > 0 && sources[i].height > 0 && sources[i].hasVideo !== false) first = sources[i];
        }
        var sizeGiven = _aeCompNum(spec.width, 0) > 0 && _aeCompNum(spec.height, 0) > 0;
        var width = _aeCompSize(sizeGiven ? spec.width : (first ? first.width : 1920), "width");
        var height = _aeCompSize(sizeGiven ? spec.height : (first ? first.height : 1080), "height");
        var pixelAspect = _aeCompNum(spec.pixelAspect, (!sizeGiven && first && first.pixelAspect > 0) ? first.pixelAspect : 1);
        var fps = _aeCompFps(_aeCompNum(spec.fps, (first && first.frameRate > 0) ? first.frameRate : 30));
        var seconds;
        if (_aeCompNum(spec.duration, 0) > 0) {
            seconds = Number(spec.duration);
        } else if (sources.length) {
            var total = 0;
            var longest = 0;
            for (i = 0; i < sources.length; i++) {
                var d = _aeCompSourceSeconds(sources[i], stillSeconds);
                total += d;
                if (d > longest) longest = d;
            }
            seconds = spec.sequence ? total : longest;
        } else {
            seconds = 10;
        }
        seconds = _aeCompSeconds(seconds, fps);
        var name = _aeCompUniqueName(spec.name || (sources.length === 1 ? String(sources[0].name) + " Comp" : "Nimbus Comp"));
        var comp = app.project.items.addComp(name, width, height, pixelAspect, seconds, fps);
        try {
            if (spec.bg && spec.bg.length === 3) comp.bgColor = [Number(spec.bg[0]), Number(spec.bg[1]), Number(spec.bg[2])];
            var fitMode = spec.fit || "fit";
            var cursor = 0;
            var placed = [];
            for (i = 0; i < sources.length; i++) {
                var src = sources[i];
                var layer = comp.layers.add(src);
                var len = _aeCompSourceSeconds(src, stillSeconds);
                if (spec.sequence) {
                    layer.startTime = cursor;
                    if (_aeCompIsStill(src)) layer.outPoint = cursor + len;
                    cursor += len;
                } else if (_aeCompIsStill(src) && len < seconds) {
                    layer.outPoint = len;
                }
                if (fitMode !== "none" && src.width > 0 && src.height > 0 && (src.width !== width || src.height !== height)) {
                    var s = _aeCompScale(src.width, src.height, width, height, fitMode);
                    _aeCompSetStatic(layer, "ADBE Scale", [s, s]);
                }
                placed.push(String(layer.name));
            }
            if (spec.safe) _aeCompDrawSafe(comp, spec.safe, spec.safeLabel);
            var opened = spec.open === false ? false : _aeCompOpen(comp);
            var info = _aeCompInfo(comp);
            info.opened = opened;
            info.layers = placed;
            info.verified = comp.width === width && comp.height === height && _aeCompNear(comp.frameRate, fps, 0.01) &&
                _aeCompNear(comp.duration, seconds, 1 / fps) && comp.numLayers === sources.length + (spec.safe ? 1 : 0);
            return _aeOk(info);
        } catch (failure) {
            _aeTry(function () { comp.remove(); return true; }, false); // leave no half-built comp behind
            throw failure;
        }
    });
}

// ---- safe-zone guide -----------------------------------------------------------------------------------------------

function _aeCompRemoveGuides(comp) {
    var removed = 0;
    var i;
    for (i = comp.numLayers; i >= 1; i--) {
        var layer = comp.layer(i);
        if (_aeCompStartsWith(layer.name, _AE_SAFE_PREFIX)) {
            if (layer.locked) layer.locked = false;
            layer.remove();
            removed++;
        }
    }
    return removed;
}

// A group of one rectangle with a fill (bands) or a stroke (the safe box). Properties are re-fetched by index after each add.
function _aeCompAddRect(root, name, cx, cy, rw, rh, kind, color, strokeWidth) {
    var added = root.addProperty("ADBE Vector Group");
    var group = root.property(added.propertyIndex);
    group.name = name;
    var contents = group.property("ADBE Vectors Group");
    var rectAdded = contents.addProperty("ADBE Vector Shape - Rect");
    var rect = contents.property(rectAdded.propertyIndex);
    rect.property("ADBE Vector Rect Size").setValue([rw, rh]);
    rect.property("ADBE Vector Rect Position").setValue([cx, cy]);
    if (kind === "stroke") {
        var strokeAdded = contents.addProperty("ADBE Vector Graphic - Stroke");
        var stroke = contents.property(strokeAdded.propertyIndex);
        stroke.property("ADBE Vector Stroke Color").setValue(color);
        stroke.property("ADBE Vector Stroke Width").setValue(strokeWidth);
    } else {
        var fillAdded = contents.addProperty("ADBE Vector Graphic - Fill");
        var fill = contents.property(fillAdded.propertyIndex);
        fill.property("ADBE Vector Fill Color").setValue(color);
    }
}

// safe = fractions {top, bottom, left, right}; drawn at this comp's own size. Returns the safe rectangle in pixels.
function _aeCompDrawSafe(comp, safe, label) {
    _aeCompRemoveGuides(comp);
    var w = comp.width;
    var h = comp.height;
    var top = Math.round(Number(safe.top) * h);
    var bottom = Math.round(Number(safe.bottom) * h);
    var left = Math.round(Number(safe.left) * w);
    var right = Math.round(Number(safe.right) * w);
    var layer = comp.layers.addShape();
    layer.name = _AE_SAFE_PREFIX + (label ? " - " + label : "");
    // VERIFY ON LAPTOP: a new shape layer's default position; pinned to the comp corner so the rectangles below are in comp pixels.
    _aeCompSetStatic(layer, "ADBE Anchor Point", [0, 0]);
    _aeCompSetStatic(layer, "ADBE Position", [0, 0]);
    var root = layer.property("ADBE Root Vectors Group");
    var danger = [1, 0.15, 0.15];
    var midH = h - top - bottom;
    if (top > 0) _aeCompAddRect(root, "Top", w / 2, top / 2, w, top, "fill", danger, 0);
    if (bottom > 0) _aeCompAddRect(root, "Bottom", w / 2, h - bottom / 2, w, bottom, "fill", danger, 0);
    if (left > 0 && midH > 0) _aeCompAddRect(root, "Left", left / 2, top + midH / 2, left, midH, "fill", danger, 0);
    if (right > 0 && midH > 0) _aeCompAddRect(root, "Right", w - right / 2, top + midH / 2, right, midH, "fill", danger, 0);
    var box = { x: left, y: top, w: w - left - right, h: h - top - bottom };
    _aeCompAddRect(root, "Safe box", box.x + box.w / 2, box.y + box.h / 2, box.w, box.h, "stroke", [0.2, 1, 0.4], Math.max(2, Math.round(h / 540)));
    _aeCompSetStatic(layer, "ADBE Opacity", 55);
    layer.guideLayer = true;      // never renders. VERIFY ON LAPTOP: Layer.guideLayer on a shape layer
    layer.shy = true;
    layer.moveToBeginning();
    layer.locked = true;
    return box;
}

// spec: {compId?, show: true|false|"toggle", safe:{top,bottom,left,right}, label}
function aeCompSafeZone(specJson) {
    var spec = _aeCompSpec(specJson);
    return _aeGroup("Nimbus: safe zones", function () {
        var comp = spec.compId ? _aeCompById(spec.compId) : _aeComp();
        var show = spec.show;
        if (show === "toggle") {
            var exists = false;
            var i;
            for (i = 1; i <= comp.numLayers; i++) if (_aeCompStartsWith(comp.layer(i).name, _AE_SAFE_PREFIX)) exists = true;
            show = !exists;
        }
        if (show === false || show === "false") {
            return _aeOk({ shown: false, removed: _aeCompRemoveGuides(comp), comp: String(comp.name) });
        }
        if (!spec.safe) throw new Error("no safe-zone fractions given");
        var box = _aeCompDrawSafe(comp, spec.safe, spec.label);
        return _aeOk({ shown: true, rect: box, comp: String(comp.name), label: spec.label || "" });
    });
}

// ---- social variants -----------------------------------------------------------------------------------------------

// Content scaled to the target inside a NEW comp that holds the source as one precomp layer (cover or contain);
// "fit" adds a blurred, covering copy behind it unless blurFill is false.
function _aeCompVariantPrecomp(src, t, spec, mode) {
    var w = _aeCompSize(t.width, "width");
    var h = _aeCompSize(t.height, "height");
    var comp = app.project.items.addComp(_aeCompUniqueName(src.name + " - " + t.label), w, h, 1, src.duration, src.frameRate);
    try {
        _aeTry(function () { comp.bgColor = src.bgColor; return true; }, false);
        var cover = _aeCompScale(src.width, src.height, w, h, "fill");
        var fitS = _aeCompScale(src.width, src.height, w, h, "fit");
        var s = mode === "fit" ? fitS : cover;
        var blur = mode === "fit" && spec.blurFill !== false && !_aeCompNear(cover, fitS, 0.01);
        if (blur) {
            var back = comp.layers.add(src);
            back.name = "Blur fill";
            _aeCompSetStatic(back, "ADBE Scale", [cover, cover]);
            _aeCompSetStatic(back, "ADBE Position", [w / 2, h / 2]);
            var parade = back.property("ADBE Effect Parade");
            var added = parade.addProperty("ADBE Gaussian Blur 2");
            var fx = parade.property(added.propertyIndex);
            _aeCompEffectParam(fx, "ADBE Gaussian Blur 2-0001").setValue(Math.round(Math.max(w, h) / 20)); // Blurriness
            _aeTry(function () { _aeCompEffectParam(fx, "ADBE Gaussian Blur 2-0003").setValue(1); return true; }, false); // Repeat Edge Pixels
        }
        var main = comp.layers.add(src);
        main.name = String(src.name);
        _aeCompSetStatic(main, "ADBE Scale", [s, s]);
        _aeCompSetStatic(main, "ADBE Position", [w / 2, h / 2]);
        _aeTry(function () { comp.workAreaStart = src.workAreaStart; comp.workAreaDuration = src.workAreaDuration; return true; }, false);
        if (spec.safeZone && t.safe) _aeCompDrawSafe(comp, t.safe, t.label);
        return { comp: comp, scale: s, blur: blur, warnings: [] };
    } catch (failure) {
        _aeTry(function () { comp.remove(); return true; }, false);
        throw failure;
    }
}

// A parameter of an effect by its matchName (VERIFY ON LAPTOP: Gaussian Blur 2 children are -0001 Blurriness,
// -0002 Blur Dimensions, -0003 Repeat Edge Pixels); falls back to the position in the effect.
function _aeCompEffectParam(effect, matchName) {
    var i;
    for (i = 1; i <= effect.numProperties; i++) {
        if (effect.property(i).matchName === matchName) return effect.property(i);
    }
    var tail = Number(String(matchName).substring(String(matchName).length - 4));
    if (tail >= 1 && tail <= effect.numProperties) return effect.property(tail);
    throw new Error("effect has no parameter " + matchName);
}

// Duplicate the comp, resize it, and let one "Reframe" null carry every top-level layer: parenting to the null does not
// move the layers (After Effects compensates), then the null is moved to the new centre and scaled. Keyframes, expressions
// and precomps are untouched. Cameras and lights stay as they were (reported).
function _aeCompVariantDeep(src, t, spec, mode) {
    var w = _aeCompSize(t.width, "width");
    var h = _aeCompSize(t.height, "height");
    var sw = src.width;
    var sh = src.height;
    var dup = src.duplicate(); // VERIFY ON LAPTOP: CompItem.duplicate()
    try {
        dup.name = _aeCompUniqueName(src.name + " - " + t.label);
        var nul = dup.layers.addNull(dup.duration);
        nul.name = "Reframe";
        // The null starts as an identity transform (anchor and position 0,0, scale 100) so parenting to it cannot move or
        // re-key any layer whether or not After Effects compensates on parenting (it does when setting .parent).
        _aeCompSetStatic(nul, "ADBE Anchor Point", [0, 0]);
        _aeCompSetStatic(nul, "ADBE Position", [0, 0]);
        _aeCompRemoveGuides(dup); // an old guide was drawn for the old size; redrawn below when asked
        var warnings = [];
        var moved = 0;
        var i;
        var tops = [];
        for (i = 1; i <= dup.numLayers; i++) {
            var layer = dup.layer(i);
            if (layer.index === nul.index || _aeCompStartsWith(layer.name, _AE_SAFE_PREFIX)) continue;
            if (layer.parent) continue;
            if (layer instanceof CameraLayer || layer instanceof LightLayer) { warnings.push("left " + layer.name + " unchanged"); continue; }
            tops.push(layer);
        }
        for (i = 0; i < tops.length; i++) {
            var wasLocked = tops[i].locked;
            if (wasLocked) tops[i].locked = false;
            tops[i].parent = nul; // identity parent: the look is kept with or without compensation
            if (wasLocked) tops[i].locked = true;
            moved++;
        }
        dup.width = w;
        dup.height = h;
        var s = _aeCompScale(sw, sh, w, h, mode);
        // point p -> position + s * (p - anchor): scales about the old centre and lands it on the new centre
        _aeCompSetStatic(nul, "ADBE Anchor Point", [sw / 2, sh / 2]);
        _aeCompSetStatic(nul, "ADBE Position", [w / 2, h / 2]);
        _aeCompSetStatic(nul, "ADBE Scale", [s, s]);
        if (spec.safeZone && t.safe) _aeCompDrawSafe(dup, t.safe, t.label);
        return { comp: dup, scale: s, blur: false, warnings: warnings, parented: moved };
    } catch (failure) {
        _aeTry(function () { dup.remove(); return true; }, false);
        throw failure;
    }
}

// spec: {compId?, targets:[{key,label,width,height,safe}], method:"precomp"|"deep", mode:"fill"|"fit", blurFill, safeZone, open}
function aeCompVariant(specJson) {
    var spec = _aeCompSpec(specJson);
    var targets = spec.targets;
    if (!(targets instanceof Array) || targets.length === 0) throw new Error("no target sizes given");
    var mode = spec.mode === "fit" ? "fit" : "fill";
    var method = spec.method === "deep" ? "deep" : "precomp";
    return _aeGroup("Nimbus: social variants", function () {
        var src = spec.compId ? _aeCompById(spec.compId) : _aeComp();
        var out = [];
        var i;
        var last = null;
        for (i = 0; i < targets.length; i++) {
            var t = targets[i];
            if (!t.label) t.label = t.width + "x" + t.height;
            var made = method === "deep" ? _aeCompVariantDeep(src, t, spec, mode) : _aeCompVariantPrecomp(src, t, spec, mode);
            var info = _aeCompInfo(made.comp);
            info.key = t.key || "";
            info.method = method;
            info.mode = mode;
            info.scale = made.scale;
            info.blurFill = made.blur;
            info.warnings = made.warnings;
            info.verified = made.comp.width === Math.round(t.width) && made.comp.height === Math.round(t.height);
            out.push(info);
            last = made.comp;
        }
        if (last && spec.open !== false) _aeCompOpen(last);
        return _aeOk({ source: _aeCompInfo(src), variants: out });
    });
}

// ---- settings ------------------------------------------------------------------------------------------------------

// spec: {compId?, name, width, height, fps, duration, bg, workToLayers, trimToWork}
function aeCompSettings(specJson) {
    var spec = _aeCompSpec(specJson);
    return _aeGroup("Nimbus: comp settings", function () {
        var comp = spec.compId ? _aeCompById(spec.compId) : _aeComp();
        var changed = [];
        var i;
        if (spec.name) { comp.name = String(spec.name); changed.push("name"); }
        if (_aeCompNum(spec.width, 0) > 0) { comp.width = _aeCompSize(spec.width, "width"); changed.push("width"); }
        if (_aeCompNum(spec.height, 0) > 0) { comp.height = _aeCompSize(spec.height, "height"); changed.push("height"); }
        if (_aeCompNum(spec.fps, 0) > 0) { comp.frameRate = _aeCompFps(spec.fps); changed.push("fps"); }
        if (spec.bg && spec.bg.length === 3) { comp.bgColor = [Number(spec.bg[0]), Number(spec.bg[1]), Number(spec.bg[2])]; changed.push("bg"); }
        if (_aeCompNum(spec.duration, 0) > 0) { comp.duration = _aeCompSeconds(spec.duration, comp.frameRate); changed.push("duration"); }
        if (spec.workToLayers) {
            var lo = null;
            var hi = null;
            for (i = 1; i <= comp.numLayers; i++) {
                var l = comp.layer(i);
                if (_aeCompStartsWith(l.name, _AE_SAFE_PREFIX) || l.guideLayer) continue;
                if (lo === null || l.inPoint < lo) lo = l.inPoint;
                if (hi === null || l.outPoint > hi) hi = l.outPoint;
            }
            if (lo === null) throw new Error("the comp has no layers");
            if (lo < 0) lo = 0;
            if (hi > comp.duration) hi = comp.duration;
            comp.workAreaStart = lo;
            comp.workAreaDuration = Math.max(hi - lo, 1 / comp.frameRate);
            changed.push("workArea");
        }
        if (spec.trimToWork) {
            var start = comp.workAreaStart;
            var span = comp.workAreaDuration;
            if (start > 0) {
                // VERIFY ON LAPTOP: moving startTime carries keyframes and expressions with the layer; comp markers stay put
                for (i = 1; i <= comp.numLayers; i++) {
                    var layer = comp.layer(i);
                    var wasLocked = layer.locked;
                    if (wasLocked) layer.locked = false;
                    layer.startTime = layer.startTime - start;
                    if (wasLocked) layer.locked = true;
                }
            }
            comp.duration = _aeCompSeconds(span, comp.frameRate);
            comp.workAreaStart = 0;
            comp.workAreaDuration = comp.duration;
            changed.push("trim");
        }
        if (changed.length === 0) throw new Error("nothing to change");
        var info = _aeCompInfo(comp);
        info.changed = changed;
        info.verified =
            (_aeCompNum(spec.width, 0) <= 0 || comp.width === Math.round(spec.width)) &&
            (_aeCompNum(spec.height, 0) <= 0 || comp.height === Math.round(spec.height)) &&
            (_aeCompNum(spec.fps, 0) <= 0 || _aeCompNear(comp.frameRate, spec.fps, 0.01)) &&
            (_aeCompNum(spec.duration, 0) <= 0 || spec.trimToWork || _aeCompNear(comp.duration, spec.duration, 1 / comp.frameRate));
        return _aeOk(info);
    });
}

// ---- read back ---------------------------------------------------------------------------------------------------------

// spec: {compId?} -> the comp's id, name, size, fps, duration, layer count, work area (the active comp when no id).
function aeCompInfo(specJson) {
    var spec = _aeCompSpec(specJson);
    return _aeOk(_aeCompInfo(spec.compId ? _aeCompById(spec.compId) : _aeComp()));
}

// ---- remove (scratch comps only) -------------------------------------------------------------------------------------

// spec: {ids:[...], namePrefix}. Removes comps from the project (never footage files); with namePrefix, only comps whose
// name starts with it, so a smoke test cannot remove real work.
function aeCompRemove(specJson) {
    var spec = _aeCompSpec(specJson);
    return _aeGroup("Nimbus: remove comps", function () {
        var ids = spec.ids || [];
        var removed = [];
        var skipped = [];
        var i;
        for (i = 0; i < ids.length; i++) {
            var comp = null;
            try { comp = _aeCompById(ids[i]); } catch (missing) { skipped.push(ids[i]); continue; }
            if (spec.namePrefix && !_aeCompStartsWith(comp.name, spec.namePrefix)) { skipped.push(ids[i]); continue; }
            removed.push(String(comp.name));
            comp.remove();
        }
        return _aeOk({ removed: removed, skipped: skipped });
    });
}

// ---- capabilities --------------------------------------------------------------------------------------------------

// What this After Effects can do for comps; the smoke check prints it. All unverified calls are listed here.
function aeCompCaps() {
    var caps = {
        itemByID: typeof app.project.itemByID === "function",
        selection: typeof app.project.selection !== "undefined"
    };
    _aeTry(function () {
        _aeProbeComp(function (comp, layer) {
            caps.duplicate = typeof comp.duplicate === "function";
            caps.openInViewer = typeof comp.openInViewer === "function";
            caps.guideLayer = typeof layer.guideLayer === "boolean";
            caps.setParentWithJump = typeof layer.setParentWithJump === "function";
            caps.addNull = typeof comp.layers.addNull === "function";
            var parade = layer.property("ADBE Effect Parade");
            var added = parade.addProperty("ADBE Gaussian Blur 2");
            var fx = parade.property(added.propertyIndex);
            caps.gaussianBlur = _aeCompEffectParam(fx, "ADBE Gaussian Blur 2-0001").matchName === "ADBE Gaussian Blur 2-0001";
            return true;
        });
        return true;
    }, false);
    return _aeOk(caps);
}
