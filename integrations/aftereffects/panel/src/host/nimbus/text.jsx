// Nimbus After Effects: text layers, text animators, auto-fit boxes, in/out animation (ES3, bundled after 00_core.jsx).
//
//   aeTextAdd(specJson)      point or box text, styled in one TextDocument write, font checked first, placed by safe zone
//   aeTextSet(specJson)      change text / size / colour / font of existing text layers
//   aeTextRead(specJson)     what the text layers say and look like, plus their animator tree
//   aeTextFonts(specJson)    missing or substituted fonts (project-wide or a list)
//   aeTextAnimate(specJson)  animators with range selectors, keyed over time (the presets in ae/text.py build the spec)
//   aeTextTree(specJson)     the animator tree of a layer: matchNames, values, key counts (smoke check reads this)
//   aeTextBox(specJson)      shape rectangle (or strike line) that follows text via sourceRectAtTime, with padding
//   aeTextInOut(specJson)    fade / slide / pop in and out keys on layer transforms
//   aeTextProbe()            which text matchNames and APIs this After Effects accepts (capability keys textAnimators ...)
//
// Rules: every mutation inside _aeGroup; matchNames only; a TextDocument is always written whole (setValue, or
// setValueAtTime when the source text is keyed); property references are re-fetched by propertyIndex after every
// addProperty (AE may invalidate the old ones); every property that is written is read back.
// VERIFY ON LAPTOP marks anything taken from the documentation or from memory that has not run in a real After Effects.

var _AE_TX_UNITS = { percent: 1, index: 2 };                                              // VERIFY ON LAPTOP
var _AE_TX_BASED = { chars: 1, chars_nospace: 2, words: 3, lines: 4 };                     // VERIFY ON LAPTOP
var _AE_TX_SHAPE = { square: 1, ramp_up: 2, ramp_down: 3, triangle: 4, round: 5, smooth: 6 }; // VERIFY ON LAPTOP

function _aeTxSpec(x) {
    var s = (typeof x === "string") ? JSON.parse(x === "" ? "{}" : x) : x;
    return (s === null || s === undefined) ? {} : s;
}

function _aeTxNum(v, fallback) { return (typeof v === "number" && isFinite(v)) ? v : fallback; }

function _aeTxPush(list, text) { list.push(String(text)); }

// ---- layers ---------------------------------------------------------------------------------------------------------

function _aeTxLayer(comp, ref) {
    var i, l, n = comp.numLayers;
    if (typeof ref === "number") {
        if (ref < 1 || ref > n) throw new Error("there is no layer " + ref);
        return comp.layer(ref);
    }
    if (typeof ref === "string") {
        for (i = 1; i <= n; i++) { l = comp.layer(i); if (l.name === ref) return l; }
        throw new Error('there is no layer named "' + ref + '"');
    }
    throw new Error("which layer?");
}

function _aeTxIsText(layer) {
    if (typeof TextLayer !== "undefined" && layer instanceof TextLayer) return true;
    return _aeTry(function () { return layer.property("ADBE Text Properties") !== null; }, false) === true;
}

function _aeTxTextLayers(comp, spec) {
    var refs = spec.layers, out = [], i, l;
    if (refs === undefined || refs === null) refs = (spec.layer !== undefined && spec.layer !== null) ? [spec.layer] : "selected";
    if (refs === "selected") {
        var sel = comp.selectedLayers;
        for (i = 0; i < sel.length; i++) if (_aeTxIsText(sel[i])) out.push(sel[i]);
        if (out.length === 0) {
            for (i = 1; i <= comp.numLayers; i++) { l = comp.layer(i); if (_aeTxIsText(l)) { out.push(l); break; } }
        }
        if (out.length === 0) throw new Error("there is no text layer in this comp");
        return out;
    }
    if (refs === "all") {
        for (i = 1; i <= comp.numLayers; i++) { l = comp.layer(i); if (_aeTxIsText(l)) out.push(l); }
        if (out.length === 0) throw new Error("there is no text layer in this comp");
        return out;
    }
    if (!(refs instanceof Array)) refs = [refs];
    for (i = 0; i < refs.length; i++) {
        l = _aeTxLayer(comp, refs[i]);
        if (!_aeTxIsText(l)) throw new Error('layer "' + l.name + '" is not a text layer');
        out.push(l);
    }
    return out;
}

function _aeTxSourceProp(layer) { return layer.property("ADBE Text Properties").property("ADBE Text Document"); }

function _aeTxPosProp(layer) { return layer.property("ADBE Transform Group").property("ADBE Position"); }

// ---- fonts ----------------------------------------------------------------------------------------------------------

// true / false / null (cannot tell). app.fonts arrived in 24.0. VERIFY ON LAPTOP: getFontsByPostScriptName returns [] for a missing font.
function _aeTxFontExists(postScriptName) {
    if (_aeVersion() >= 24 && typeof app.fonts !== "undefined" && app.fonts && typeof app.fonts.getFontsByPostScriptName === "function") {
        var found = _aeTry(function () { return app.fonts.getFontsByPostScriptName(String(postScriptName)); }, null);
        if (found === null) return null;
        return found.length > 0;
    }
    return null;
}

// First font from spec.font + spec.fallbackFonts that is installed (or whose presence cannot be told).
// Returns {font, requested, checked, missing:[...]}; font is "" when every candidate is missing.
function _aeTxPickFont(spec) {
    var wanted = [], i;
    if (spec.font) wanted.push(String(spec.font));
    if (spec.fallbackFonts instanceof Array) for (i = 0; i < spec.fallbackFonts.length; i++) wanted.push(String(spec.fallbackFonts[i]));
    var out = { font: "", requested: wanted.length ? wanted[0] : "", checked: false, missing: [] };
    for (i = 0; i < wanted.length; i++) {
        var exists = _aeTxFontExists(wanted[i]);
        if (exists !== null) out.checked = true;
        if (exists === false) { out.missing.push(wanted[i]); continue; }
        out.font = wanted[i];
        return out;
    }
    return out;
}

// ---- TextDocument ------------------------------------------------------------------------------------------------------

function _aeTxJustification(name) {
    var n = String(name || "").toLowerCase();
    if (n === "left") return ParagraphJustification.LEFT_JUSTIFY;
    if (n === "right") return ParagraphJustification.RIGHT_JUSTIFY;
    if (n === "center" || n === "centre") return ParagraphJustification.CENTER_JUSTIFY;
    if (n === "justify") return ParagraphJustification.FULL_JUSTIFY_LASTLINE_LEFT;
    return null;
}

function _aeTxJustName(value) {
    if (typeof ParagraphJustification === "undefined") return "";
    if (value === ParagraphJustification.LEFT_JUSTIFY) return "left";
    if (value === ParagraphJustification.CENTER_JUSTIFY) return "center";
    if (value === ParagraphJustification.RIGHT_JUSTIFY) return "right";
    return "other";
}

// One attribute at a time: a failing one becomes a warning, never a lost layer.
function _aeTxAttempt(label, warnings, fn) {
    try { fn(); return true; } catch (e) { _aeTxPush(warnings, label + ": " + _aeErrText(e)); return false; }
}

// Fill in the TextDocument. spec keys: text, fontSize, fill [r,g,b], stroke [r,g,b], strokeWidth, tracking, leading,
// justify, allCaps, fauxBold, fauxItalic, fontName (already chosen). Colours are 0..1.
function _aeTxApply(doc, st, warnings) {
    if (st.text !== undefined && st.text !== null) _aeTxAttempt("text", warnings, function () { doc.text = String(st.text); });
    if (st.fontName) _aeTxAttempt("font", warnings, function () { doc.font = String(st.fontName); });
    if (typeof st.fontSize === "number") _aeTxAttempt("fontSize", warnings, function () { doc.fontSize = st.fontSize; });
    if (st.fill instanceof Array) _aeTxAttempt("fill", warnings, function () { doc.applyFill = true; doc.fillColor = [st.fill[0], st.fill[1], st.fill[2]]; });
    if (st.fill === false) _aeTxAttempt("fill", warnings, function () { doc.applyFill = false; });
    if (st.stroke instanceof Array) _aeTxAttempt("stroke", warnings, function () { doc.applyStroke = true; doc.strokeColor = [st.stroke[0], st.stroke[1], st.stroke[2]]; });
    if (typeof st.strokeWidth === "number") {
        _aeTxAttempt("strokeWidth", warnings, function () {
            if (st.strokeWidth > 0) doc.applyStroke = true;
            else if (!(st.stroke instanceof Array)) doc.applyStroke = false;
            doc.strokeWidth = st.strokeWidth;
        });
    }
    if (typeof st.tracking === "number") _aeTxAttempt("tracking", warnings, function () { doc.tracking = st.tracking; });
    if (typeof st.leading === "number") _aeTxAttempt("leading", warnings, function () { doc.leading = st.leading; });
    if (st.justify) {
        var j = _aeTxJustification(st.justify);
        if (j !== null) _aeTxAttempt("justification", warnings, function () { doc.justification = j; });
    }
    if (st.allCaps !== undefined) _aeTxAttempt("allCaps", warnings, function () { doc.allCaps = !!st.allCaps; });
    if (st.fauxBold !== undefined) _aeTxAttempt("fauxBold", warnings, function () { doc.fauxBold = !!st.fauxBold; });
    if (st.fauxItalic !== undefined) _aeTxAttempt("fauxItalic", warnings, function () { doc.fauxItalic = !!st.fauxItalic; });
}

// A TextDocument is a value: it must be written back whole. A keyed source text takes setValueAtTime.
function _aeTxWrite(prop, doc, time) {
    if (prop.numKeys > 0) prop.setValueAtTime(time, doc);
    else prop.setValue(doc);
}

function _aeTxReadDoc(prop, time) { return prop.numKeys > 0 ? prop.valueAtTime(time, false) : prop.value; }

function _aeTxDocInfo(doc) {
    var info = { text: String(_aeTry(function () { return doc.text; }, "")) };
    info.font = String(_aeTry(function () { return doc.font; }, ""));
    info.fontSize = _aeTry(function () { return doc.fontSize; }, null);
    info.applyFill = _aeTry(function () { return doc.applyFill; }, null);
    info.fill = info.applyFill ? _aeTry(function () { return [doc.fillColor[0], doc.fillColor[1], doc.fillColor[2]]; }, null) : null;
    info.applyStroke = _aeTry(function () { return doc.applyStroke; }, null);
    info.stroke = info.applyStroke ? _aeTry(function () { return [doc.strokeColor[0], doc.strokeColor[1], doc.strokeColor[2]]; }, null) : null;
    info.strokeWidth = info.applyStroke ? _aeTry(function () { return doc.strokeWidth; }, null) : 0;
    info.tracking = _aeTry(function () { return doc.tracking; }, null);
    info.leading = _aeTry(function () { return doc.leading; }, null);
    info.justify = _aeTxJustName(_aeTry(function () { return doc.justification; }, null));
    info.allCaps = _aeTry(function () { return doc.allCaps; }, null);
    info.boxText = _aeTry(function () { return doc.boxText; }, false);
    return info;
}

// Write a style (and text) to one text layer and read it back. Returns {font, requestedFont, fontSubstituted, verified}.
function _aeTxStyleLayer(layer, spec, time, warnings) {
    var prop = _aeTxSourceProp(layer);
    var doc = _aeTxReadDoc(prop, time);
    var st = {};
    var k;
    for (k in spec) if (_aeHas(spec, k)) st[k] = spec[k];
    var pick = null;
    if (spec.font) {
        pick = _aeTxPickFont(spec);
        if (pick.font) st.fontName = pick.font;
        if (spec.fauxBoldOnFallback && pick.font && pick.font !== pick.requested) st.fauxBold = true;   // no real bold font: fake it
        if (pick.missing.length) {
            _aeTxPush(warnings, "font " + pick.missing.join(", ") + " is not installed" + (pick.font ? "; using " + pick.font : "; keeping the default font"));
        }
    }
    _aeTxApply(doc, st, warnings);
    _aeTxWrite(prop, doc, time);
    var back = _aeTxDocInfo(_aeTxReadDoc(prop, time));
    var out = { font: back.font, requestedFont: pick ? pick.requested : "", fontSubstituted: false, verified: true, info: back };
    if (pick && pick.font && back.font !== pick.font) {
        // Without app.fonts the only sign of a missing font is that AE kept another one. VERIFY ON LAPTOP.
        out.fontSubstituted = true;
        _aeTxPush(warnings, "font substituted: asked for " + pick.font + ", After Effects uses " + back.font);
    }
    if (st.text !== undefined && st.text !== null && back.text !== String(st.text)) out.verified = false;
    if (typeof st.fontSize === "number" && Math.abs(back.fontSize - st.fontSize) > 0.01) out.verified = false;
    return out;
}

// ---- geometry ------------------------------------------------------------------------------------------------------------

function _aeTxCompRect(layer, time) {
    var r = layer.sourceRectAtTime(time, false);
    var tr = layer.property("ADBE Transform Group");
    var pos = tr.property("ADBE Position").value;
    var anchor = tr.property("ADBE Anchor Point").value;
    var scale = _aeTry(function () { return tr.property("ADBE Scale").value; }, [100, 100, 100]);
    var sx = scale[0] / 100, sy = scale[1] / 100;
    var left = pos[0] + (r.left - anchor[0]) * sx;
    var top = pos[1] + (r.top - anchor[1]) * sy;
    return { left: left, top: top, width: r.width * sx, height: r.height * sy, right: left + r.width * sx, bottom: top + r.height * sy };
}

function _aeTxShift(layer, dx, dy) {
    if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) return;
    var prop = _aeTxPosProp(layer);
    var v = prop.value;
    var next = [v[0] + dx, v[1] + dy];
    if (v.length > 2) next.push(v[2]);
    prop.setValue(next);
}

// pos [x,y]; rel {to, side:right|left|above|below, gap, align:start|center|end}; snap {h,v,margin} to the safe rect;
// safe {top,bottom,left,right} pixels: shift the measured rect inside it.
function _aeTxPlace(comp, layer, place, time) {
    if (!place) return null;
    var moved = {};
    if (place.pos instanceof Array) {
        var cur = _aeTxPosProp(layer).value;
        var p = [place.pos[0], place.pos[1]];
        if (cur.length > 2) p.push(cur[2]);
        _aeTxPosProp(layer).setValue(p);
        moved.pos = place.pos;
    }
    var rect, safe = place.safe;
    if (place.rel) {
        var to = _aeTxLayer(comp, place.rel.to);
        var tr = _aeTxCompRect(to, time);
        rect = _aeTxCompRect(layer, time);
        var gap = _aeTxNum(place.rel.gap, 0), x = rect.left, y = rect.top, side = String(place.rel.side || "right");
        var align = String(place.rel.align || "middle");
        if (side === "right") x = tr.right + gap;
        else if (side === "left") x = tr.left - gap - rect.width;
        else if (side === "above") y = tr.top - gap - rect.height;
        else y = tr.bottom + gap;
        if (side === "right" || side === "left") {
            y = align === "top" ? tr.top : (align === "bottom" ? tr.bottom - rect.height : tr.top + (tr.height - rect.height) / 2);
        } else {
            x = align === "end" ? tr.right - rect.width : (align === "center" || align === "middle" ? tr.left + (tr.width - rect.width) / 2 : tr.left);
        }
        _aeTxShift(layer, x - rect.left, y - rect.top);
        moved.rel = true;
    }
    if (place.snap && safe) {
        rect = _aeTxCompRect(layer, time);
        var m = _aeTxNum(place.snap.margin, 0);
        var sl = safe.left, st = safe.top, sr = comp.width - safe.right, sb = comp.height - safe.bottom;
        var tx = rect.left, ty = rect.top, h = String(place.snap.h || "left"), v = String(place.snap.v || "bottom");
        if (h === "left") tx = sl + m; else if (h === "right") tx = sr - m - rect.width; else tx = (sl + sr) / 2 - rect.width / 2;
        if (v === "top") ty = st + m; else if (v === "bottom") ty = sb - m - rect.height; else ty = (st + sb) / 2 - rect.height / 2;
        _aeTxShift(layer, tx - rect.left, ty - rect.top);
        moved.snap = true;
    }
    if (safe) {
        rect = _aeTxCompRect(layer, time);
        var L = safe.left, T = safe.top, R = comp.width - safe.right, B = comp.height - safe.bottom;
        var dx = 0, dy = 0;
        if (rect.right > R) dx = R - rect.right;
        if (rect.left + dx < L) dx = L - rect.left;
        if (rect.bottom > B) dy = B - rect.bottom;
        if (rect.top + dy < T) dy = T - rect.top;
        _aeTxShift(layer, dx, dy);
        moved.clamped = (dx !== 0 || dy !== 0);
    }
    rect = _aeTxCompRect(layer, time);
    moved.rect = { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
    return moved;
}

// In and out points together. Setting them in the wrong order can fail or be clamped (inPoint past the old outPoint).
function _aeTxSpan(layer, start, end) {
    if (end > layer.inPoint) { layer.outPoint = end; layer.inPoint = start; }
    else { layer.inPoint = start; layer.outPoint = end; }
}

function _aeTxTiming(comp, layer, spec) {
    var start = _aeTxNum(spec.start, comp.time);
    var duration = _aeTxNum(spec.duration, Math.min(3, Math.max(0.5, comp.duration - start)));
    var end = Math.min(comp.duration, start + duration);
    if (end <= start) end = start + Math.max(0.1, duration);
    layer.startTime = 0;                                  // keys below are in comp time; VERIFY ON LAPTOP: addText's own start time
    _aeTxSpan(layer, start, end);
    return { start: start, end: layer.outPoint };
}

// ---- aeTextAdd -----------------------------------------------------------------------------------------------------------

function _aeTxAdd(spec) {
    var comp = _aeComp();
    var warnings = [];
    var text = (spec.text === undefined || spec.text === null) ? "" : String(spec.text);
    var layer;
    if (spec.box instanceof Array) layer = comp.layers.addBoxText([spec.box[0], spec.box[1]], text);   // VERIFY ON LAPTOP: addBoxText(size, text)
    else layer = comp.layers.addText(text);
    if (spec.name) layer.name = String(spec.name);
    var timing = _aeTxTiming(comp, layer, spec);
    var style = _aeTxStyleLayer(layer, spec, timing.start, warnings);
    var placed = _aeTxPlace(comp, layer, spec.place, timing.start);
    if (spec.label !== undefined && typeof spec.label === "number") _aeTxAttempt("label", warnings, function () { layer.label = spec.label; });
    return {
        layer: layer.index, name: layer.name, text: style.info.text, font: style.font, requestedFont: style.requestedFont,
        fontSubstituted: style.fontSubstituted, fontSize: style.info.fontSize, fill: style.info.fill, justify: style.info.justify,
        start: timing.start, end: timing.end, placed: placed, warnings: warnings, verified: style.verified
    };
}

function aeTextAdd(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        return _aeOk(_aeGroup(String(spec.undoLabel || "Nimbus text"), function () { return _aeTxAdd(spec); }));
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- aeTextSet -------------------------------------------------------------------------------------------------------------

// spec: layers ("selected" | [index|name]), text, fontSize, sizeFactor (bigger = 1.25), fill, stroke, strokeWidth, font,
// fallbackFonts, tracking, leading, justify, allCaps, fauxBold, time.
function aeTextSet(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var comp = _aeComp();
        var layers = _aeTxTextLayers(comp, spec);
        var rows = _aeGroup(String(spec.undoLabel || "Nimbus text edit"), function () {
            var out = [], i;
            for (i = 0; i < layers.length; i++) {
                var layer = layers[i], warnings = [];
                var time = _aeTxNum(spec.time, comp.time);
                var one = {};
                var k;
                for (k in spec) if (_aeHas(spec, k)) one[k] = spec[k];
                if (typeof spec.sizeFactor === "number") {
                    var now = _aeTxReadDoc(_aeTxSourceProp(layer), time).fontSize;
                    one.fontSize = Math.max(0.1, Math.min(1296, Math.round(now * spec.sizeFactor * 10) / 10));
                }
                var style = _aeTxStyleLayer(layer, one, time, warnings);
                out.push({ layer: layer.index, name: layer.name, info: style.info, font: style.font, fontSubstituted: style.fontSubstituted,
                           warnings: warnings, verified: style.verified });
            }
            return out;
        });
        return _aeOk({ layers: rows, verified: _aeTxAllVerified(rows) });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

function _aeTxAllVerified(rows) {
    for (var i = 0; i < rows.length; i++) if (rows[i].verified === false) return false;
    return true;
}

// ---- aeTextRead --------------------------------------------------------------------------------------------------------------

function aeTextRead(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var comp = _aeComp();
        var layers = _aeTxTextLayers(comp, spec);
        var rows = [], i;
        for (i = 0; i < layers.length; i++) {
            var layer = layers[i];
            var time = _aeTxNum(spec.time, comp.time);
            var info = _aeTxDocInfo(_aeTxReadDoc(_aeTxSourceProp(layer), time));
            info.layer = layer.index;
            info.name = layer.name;
            info.inPoint = layer.inPoint;
            info.outPoint = layer.outPoint;
            info.position = _aeTry(function () { return _aeTxPosProp(layer).value; }, null);
            if (spec.animators !== false) info.animators = _aeTxTree(layer);
            rows.push(info);
        }
        return _aeOk({ layers: rows });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- aeTextFonts -------------------------------------------------------------------------------------------------------------

// spec.fonts: [postScriptName] to check; otherwise the fonts the project's text layers use. -> {missing, used, method}.
function aeTextFonts(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var i, j, used = [], missing = [], method = "none";
        if (spec.fonts instanceof Array) {
            for (i = 0; i < spec.fonts.length; i++) {
                var ex = _aeTxFontExists(spec.fonts[i]);
                used.push({ font: spec.fonts[i], exists: ex });
                if (ex === false) missing.push(spec.fonts[i]);
            }
            method = (_aeVersion() >= 24 && typeof app.fonts !== "undefined") ? "getFontsByPostScriptName" : "unavailable";
            return _aeOk({ missing: missing, used: used, method: method, version: _aeVersion() });
        }
        var seen = {};
        // 1) AE 24.0+: the app already knows which fonts are missing or substituted. VERIFY ON LAPTOP.
        var bad = _aeTry(function () { return app.fonts.missingOrSubstitutedFonts; }, null);
        if (bad !== null && typeof bad.length === "number") {
            method = "missingOrSubstitutedFonts";
            for (i = 0; i < bad.length; i++) {
                var nm = String(_aeTry(function () { return bad[i].postScriptName; }, _aeTry(function () { return bad[i].fontName; }, "")));
                if (nm && !seen[nm]) { seen[nm] = true; missing.push(nm); }
            }
        }
        // 2) AE 24.5+: Project.usedFonts lists every font the project uses and whether it is a substitute. VERIFY ON LAPTOP.
        var uf = _aeTry(function () { return app.project.usedFonts; }, null);
        if (uf !== null && typeof uf.length === "number") {
            if (method === "none") method = "usedFonts";
            for (j = 0; j < uf.length; j++) {
                var row = uf[j];
                // a row may be the Font itself, {fontObject}, or {font: Font | postScriptName}. VERIFY ON LAPTOP.
                var fo = _aeTry(function () { return row.fontObject; }, null) || _aeTry(function () { return typeof row.font === "object" ? row.font : null; }, null) || row;
                var psn = String(_aeTry(function () { return fo.postScriptName; }, _aeTry(function () { return typeof row.font === "string" ? row.font : ""; }, "")));
                var sub = _aeTry(function () { return row.isSubstitute === true || fo.isSubstitute === true; }, false);
                used.push({ font: psn, exists: !sub, substitute: sub });
                if (sub && psn && !seen[psn]) { seen[psn] = true; missing.push(psn); }
            }
        }
        // 3) the text layers of the active comp, checked one by one
        if (method === "none") {
            var comp = _aeComp();
            var names = {};
            for (i = 1; i <= comp.numLayers; i++) {
                var layer = comp.layer(i);
                if (!_aeTxIsText(layer)) continue;
                var f = String(_aeTry(function () { return _aeTxReadDoc(_aeTxSourceProp(layer), comp.time).font; }, ""));
                if (f && !names[f]) names[f] = true;
            }
            for (var key in names) {
                if (!_aeHas(names, key)) continue;
                var e2 = _aeTxFontExists(key);
                used.push({ font: key, exists: e2 });
                if (e2 === false) missing.push(key);
            }
            method = "activeComp";
        }
        return _aeOk({ missing: missing, used: used, method: method, version: _aeVersion() });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- animators ---------------------------------------------------------------------------------------------------------------

function _aeTxAnimGroup(layer) { return layer.property("ADBE Text Properties").property("ADBE Text Animators"); }

function _aeTxIsArr(v) { return Object.prototype.toString.call(v) === "[object Array]"; }

function _aeTxPlain(value) {
    if (_aeTxIsArr(value)) { var out = [], i; for (i = 0; i < value.length; i++) out.push(value[i]); return out; }
    if (typeof value === "number" || typeof value === "string" || typeof value === "boolean") return value;
    return null;
}

function _aeTxDims(prop) {
    var v = _aeTry(function () { return prop.value; }, 0);
    return _aeTxIsArr(v) ? v.length : 1;
}

// KeyframeEase array lengths to try for a property, best guess first. A spatial property (layer Position) takes ONE
// KeyframeEase, a 1-D property one, a 2-D / 3-D non-spatial one (Scale, Blur, animator Position) one per dimension; a colour
// takes none. The loop below tries each candidate, so a wrong guess costs a retry instead of a lost ease.
// VERIFY ON LAPTOP: which length each animator property wants (the smoke check "keyed tracking / blur / opacity" prints warnings).
function _aeTxEaseLengths(prop) {
    var dims = _aeTxDims(prop), out = [];
    if (dims > 3) return out;
    var spatial = _aeTry(function () { return prop.isSpatial === true; }, false);
    if (spatial) { out.push(1); if (dims !== 1) out.push(dims); }
    else { out.push(dims); if (dims !== 1) out.push(1); }
    return out;
}

function _aeTxSetEase(prop, index) {
    var lens = _aeTxEaseLengths(prop), li, d, done = false, lastError = null;
    for (li = 0; li < lens.length && !done; li++) {
        try {
            var easeIn = [], easeOut = [];
            for (d = 0; d < lens[li]; d++) { easeIn.push(new KeyframeEase(0, 33.33)); easeOut.push(new KeyframeEase(0, 33.33)); }
            prop.setTemporalEaseAtKey(index, easeIn, easeOut);
            done = true;
        } catch (eEase) { lastError = eEase; }
    }
    if (!done && lastError) throw lastError;
}

// Keys: [{t, v, interp:"linear"|"hold"|"easy"}] written with setValueAtTime, then interpolation per key (seconds, comp time).
function _aeTxKeys(prop, keys, warnings, label) {
    var i, k;
    for (i = 0; i < keys.length; i++) prop.setValueAtTime(keys[i].t, keys[i].v);
    for (i = 0; i < keys.length; i++) {
        k = prop.nearestKeyIndex(keys[i].t);
        var interp = String(keys[i].interp || "linear");
        (function (index, kind) {
            _aeTxAttempt(label + " key interpolation", warnings, function () {
                if (kind === "hold") {
                    prop.setInterpolationTypeAtKey(index, KeyframeInterpolationType.HOLD, KeyframeInterpolationType.HOLD);
                } else if (kind === "easy") {
                    prop.setInterpolationTypeAtKey(index, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
                    _aeTxSetEase(prop, index);
                } else {
                    prop.setInterpolationTypeAtKey(index, KeyframeInterpolationType.LINEAR, KeyframeInterpolationType.LINEAR);
                }
            });
        })(k, interp);
    }
    return prop.numKeys;
}

// value or keys onto a (fresh, so unkeyed) property. Reads the static value back.
function _aeTxSetProp(prop, spec, warnings, label) {
    if (spec.keys instanceof Array && spec.keys.length) _aeTxKeys(prop, spec.keys, warnings, label);
    else if (spec.value !== undefined && spec.value !== null) {
        if (prop.numKeys > 0) prop.setValueAtTime(_aeTxNum(spec.time, 0), spec.value);
        else prop.setValue(spec.value);
    }
}

function _aeTxSelProp(sel, match) {
    var p = _aeTry(function () { return sel.property(match); }, null);
    if (p) return p;
    var adv = _aeTry(function () { return sel.property("ADBE Text Range Advanced"); }, null);   // VERIFY ON LAPTOP: group name
    return adv ? _aeTry(function () { return adv.property(match); }, null) : null;
}

// First of several matchNames this selector has (Units is "ADBE Text Range Units" in the notes, "ADBE Text Range Type" in
// older dumps; Start/End/Offset may exist only as the Percent set, one property serving both units). VERIFY ON LAPTOP.
function _aeTxSelAny(sel, matches) {
    for (var i = 0; i < matches.length; i++) { var p = _aeTxSelProp(sel, matches[i]); if (p) return p; }
    return null;
}

function _aeTxEnum(table, v) {
    if (typeof v === "number") return v;
    if (_aeHas(table, String(v))) return table[String(v)];
    return null;
}

// One range selector: units, basedOn, shape, smoothness, easeHigh, easeLow, randomize, seed, start/end/offset (static
// number or {keys}); startKeys/endKeys/offsetKeys. Percent units use ADBE Text Percent *, index units ADBE Text Index *.
function _aeTxConfigureSelector(sel, cfg, warnings, report) {
    var units = _aeTxEnum(_AE_TX_UNITS, cfg.units === undefined ? "percent" : cfg.units);
    function put(match, value, label) {
        var p = _aeTxSelAny(sel, match instanceof Array ? match : [match]);
        if (!p) { _aeTxPush(warnings, "selector has no " + (match instanceof Array ? match[0] : match) + " (" + label + ")"); return null; }
        _aeTxAttempt(label, warnings, function () { p.setValue(value); });
        var back = _aeTry(function () { return p.value; }, null);
        report[label] = back;
        if (back !== value && !(typeof back === "number" && Math.abs(back - value) < 0.001)) _aeTxPush(warnings, label + " reads back " + back + ", wanted " + value);
        return p;
    }
    // enumerations first: units decides which Start/End/Offset the keys go to
    if (units !== null) put(["ADBE Text Range Units", "ADBE Text Range Type"], units, "units");
    var based = _aeTxEnum(_AE_TX_BASED, cfg.basedOn);
    if (based !== null) put("ADBE Text Range Type2", based, "basedOn");
    var shape = _aeTxEnum(_AE_TX_SHAPE, cfg.shape);
    if (shape !== null) put("ADBE Text Range Shape", shape, "shape");
    if (typeof cfg.smoothness === "number") put("ADBE Text Selector Smoothness", cfg.smoothness, "smoothness");
    if (typeof cfg.easeHigh === "number") put("ADBE Text Levels Max Ease", cfg.easeHigh, "easeHigh");
    if (typeof cfg.easeLow === "number") put("ADBE Text Levels Min Ease", cfg.easeLow, "easeLow");
    if (cfg.randomize !== undefined) put("ADBE Text Randomize Order", cfg.randomize ? 1 : 0, "randomize");
    if (typeof cfg.seed === "number") put("ADBE Text Random Seed", cfg.seed, "seed");
    var prefix = (units === 2) ? "ADBE Text Index " : "ADBE Text Percent ";
    var otherPrefix = (units === 2) ? "ADBE Text Percent " : "ADBE Text Index ";
    var parts = [["start", "Start"], ["end", "End"], ["offset", "Offset"]];
    var i;
    for (i = 0; i < parts.length; i++) {
        var key = parts[i][0], suffix = parts[i][1];
        var keys = cfg[key + "Keys"];
        var prop = _aeTxSelAny(sel, [prefix + suffix, otherPrefix + suffix]);
        if ((keys instanceof Array && keys.length) || typeof cfg[key] === "number") {
            if (!prop) { _aeTxPush(warnings, "selector has no " + prefix + suffix); continue; }
            if (keys instanceof Array && keys.length) {
                _aeTxKeys(prop, keys, warnings, key);
                report[key + "Keys"] = prop.numKeys;
            } else {
                _aeTxAttempt(key, warnings, function () { prop.setValue(cfg[key]); });
                report[key] = _aeTry(function () { return prop.value; }, null);
            }
        }
    }
    return prefix;
}

function _aeTxAddAnimator(layer, a, warnings) {
    var comp = _aeComp();
    var group = _aeTxAnimGroup(layer);
    if (_aeTry(function () { return group.canAddProperty("ADBE Text Animator"); }, true) === false) {
        throw new Error("this layer cannot take another text animator");
    }
    var added = group.addProperty("ADBE Text Animator");
    var ai = added.propertyIndex;
    if (a.name) _aeTxAttempt("animator name", warnings, function () { _aeTxAnimGroup(layer).property(ai).name = String(a.name); });
    var report = { index: ai, props: [], selector: {} };
    var props = a.props || [], i;
    for (i = 0; i < props.length; i++) {
        var pspec = props[i];
        var pg = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Animator Properties");
        if (_aeTry(function () { return pg.canAddProperty(pspec.match); }, true) === false) {
            _aeTxPush(warnings, "this After Effects cannot add " + pspec.match);
            continue;
        }
        var np = pg.addProperty(pspec.match);                       // VERIFY ON LAPTOP: every animator property matchName
        var pi = np.propertyIndex;
        var prop = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Animator Properties").property(pi);   // refetch: AE may drop the old reference
        _aeTxAttempt(pspec.match, warnings, function () { _aeTxSetProp(prop, pspec, warnings, pspec.match); });
        report.props.push({ match: pspec.match, index: pi, numKeys: _aeTry(function () { return prop.numKeys; }, 0),
                            value: _aeTxPlain(_aeTry(function () { return prop.value; }, null)) });
    }
    if (a.selector !== null) {
        var sels = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Selectors");
        var si = 1;
        if (sels.numProperties === 0) {
            var s = sels.addProperty("ADBE Text Selector");        // VERIFY ON LAPTOP: a new animator may already hold Range Selector 1
            si = s.propertyIndex;
        }
        var sel = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Selectors").property(si);
        report.selector.index = si;
        report.selector.prefix = _aeTxConfigureSelector(sel, a.selector || {}, warnings, report.selector);
    }
    return report;
}

function _aeTxTree(layer) {
    var out = [], i, j;
    var group = _aeTxAnimGroup(layer);
    for (i = 1; i <= group.numProperties; i++) {
        var an = group.property(i);
        var row = { index: i, match: an.matchName, name: an.name, props: [], selectors: [] };
        var pg = _aeTry(function () { return an.property("ADBE Text Animator Properties"); }, null);
        if (pg) {
            for (j = 1; j <= pg.numProperties; j++) {
                var p = pg.property(j);
                row.props.push({ match: p.matchName, name: p.name, numKeys: _aeTry(function () { return p.numKeys; }, 0),
                                 value: _aeTxPlain(_aeTry(function () { return p.value; }, null)) });
            }
        }
        var sg = _aeTry(function () { return an.property("ADBE Text Selectors"); }, null);
        if (sg) {
            for (j = 1; j <= sg.numProperties; j++) {
                var s = sg.property(j);
                var srow = { match: s.matchName, name: s.name, children: [], advanced: [] };
                var k;
                for (k = 1; k <= s.numProperties; k++) {
                    var c = s.property(k);
                    var cell = { match: c.matchName, numKeys: _aeTry(function () { return c.numKeys; }, 0), value: _aeTxPlain(_aeTry(function () { return c.value; }, null)) };
                    srow.children.push(cell);
                    if (c.matchName === "ADBE Text Range Advanced") {
                        var m;
                        for (m = 1; m <= c.numProperties; m++) {
                            var d = c.property(m);
                            srow.advanced.push({ match: d.matchName, numKeys: _aeTry(function () { return d.numKeys; }, 0), value: _aeTxPlain(_aeTry(function () { return d.value; }, null)) });
                        }
                    }
                }
                row.selectors.push(srow);
            }
        }
        out.push(row);
    }
    return out;
}

// spec: layer, clear (remove existing animators first), animators:[{name, props:[{match, value | keys}], selector:{...}}]
function aeTextAnimate(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var comp = _aeComp();
        var layer = _aeTxLayer(comp, spec.layer);
        if (!_aeTxIsText(layer)) throw new Error('layer "' + layer.name + '" is not a text layer');
        var warnings = [];
        var reports = [];
        _aeGroup(String(spec.undoLabel || "Nimbus text animation"), function () {
            var group = _aeTxAnimGroup(layer);
            if (spec.clear) { while (group.numProperties > 0) group.property(1).remove(); }
            var list = spec.animators || [], i;
            for (i = 0; i < list.length; i++) reports.push(_aeTxAddAnimator(layer, list[i], warnings));
        });
        var tree = _aeTxTree(layer);
        var made = (spec.animators || []).length;
        var verified = spec.clear ? (tree.length === made) : (tree.length >= made);
        var i2;
        for (i2 = 0; i2 < reports.length; i2++) {
            var row = tree[tree.length - reports.length + i2];
            if (!row || row.props.length !== reports[i2].props.length) verified = false;
        }
        return _aeOk({ layer: layer.index, name: layer.name, animators: tree, reports: reports, warnings: warnings, verified: verified });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

function aeTextTree(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var comp = _aeComp();
        var layers = _aeTxTextLayers(comp, spec);
        var rows = [], i;
        for (i = 0; i < layers.length; i++) rows.push({ layer: layers[i].index, name: layers[i].name, animators: _aeTxTree(layers[i]) });
        return _aeOk({ layers: rows });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- aeTextBox -----------------------------------------------------------------------------------------------------------------

// A shape layer whose rectangle follows one or more text layers (sourceRectAtTime, union of their rectangles) plus padding,
// or (kind "strike") a thin line through the middle. spec: targets [name], kind box|strike, name, padding number | [l,t,r,b],
// fill [r,g,b], opacity, roundness, thickness (strike), yFrac (strike, 0.55), below (move under the first target).
function _aeTxRectExpr(names) {
    return "var names = " + JSON.stringify(names) + ";\n" +
        "var x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;\n" +
        "for (var i = 0; i < names.length; i++) {\n" +
        "  var L = thisComp.layer(names[i]);\n" +
        "  var r = L.sourceRectAtTime(time, false);\n" +
        "  var a = L.toComp([r.left, r.top]);\n" +
        "  var b = L.toComp([r.left + r.width, r.top + r.height]);\n" +
        "  x0 = Math.min(x0, a[0], b[0]); y0 = Math.min(y0, a[1], b[1]);\n" +
        "  x1 = Math.max(x1, a[0], b[0]); y1 = Math.max(y1, a[1], b[1]);\n" +
        "}\n";
}

function aeTextBox(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var comp = _aeComp();
        var warnings = [];
        var names = spec.targets instanceof Array ? spec.targets : [spec.target];
        var first = _aeTxLayer(comp, names[0]);
        var j;
        for (j = 0; j < names.length; j++) names[j] = _aeTxLayer(comp, names[j]).name;
        var pad = spec.padding;
        if (typeof pad === "number") pad = [pad, pad, pad, pad];
        if (!(pad instanceof Array)) pad = [24, 12, 24, 12];
        var kind = String(spec.kind || "box");
        var info = _aeGroup(String(spec.undoLabel || "Nimbus text box"), function () {
            var shape = comp.layers.addShape();
            shape.name = String(spec.name || (kind === "strike" ? "Nimbus strike" : "Nimbus box"));
            var tr = shape.property("ADBE Transform Group");
            tr.property("ADBE Anchor Point").setValue([0, 0]);
            tr.property("ADBE Position").setValue([0, 0]);          // the rectangle's expressions work in comp space
            // Look every child up by matchName on each use: addProperty may invalidate references and may insert at the top.
            function grp() { return shape.property("ADBE Root Vectors Group").property("ADBE Vector Group"); }
            function vg() { return grp().property("ADBE Vectors Group"); }
            shape.property("ADBE Root Vectors Group").addProperty("ADBE Vector Group");
            vg().addProperty("ADBE Vector Shape - Rect");
            vg().addProperty("ADBE Vector Graphic - Fill");
            function rectP(m) { return vg().property("ADBE Vector Shape - Rect").property(m); }
            var base = _aeTxRectExpr(names);
            var sizeExpr, posExpr;
            if (kind === "strike") {
                var thick = _aeTxNum(spec.thickness, 4), yf = _aeTxNum(spec.yFrac, 0.55);
                sizeExpr = base + "[x1 - x0, " + thick + "]";
                posExpr = base + "[(x0 + x1) / 2, y0 + (y1 - y0) * " + yf + "]";
            } else {
                sizeExpr = base + "[x1 - x0 + " + (pad[0] + pad[2]) + ", y1 - y0 + " + (pad[1] + pad[3]) + "]";
                posExpr = base + "[(x0 + x1) / 2 + " + ((pad[2] - pad[0]) / 2) + ", (y0 + y1) / 2 + " + ((pad[3] - pad[1]) / 2) + "]";
            }
            rectP("ADBE Vector Rect Size").expression = sizeExpr;
            rectP("ADBE Vector Rect Position").expression = posExpr;
            if (kind !== "strike" && typeof spec.roundness === "number") {
                _aeTxAttempt("roundness", warnings, function () { rectP("ADBE Vector Rect Roundness").setValue(spec.roundness); });
            }
            // The group's anchor and position sit on the rectangle's centre (comp space both, so nothing moves), so a pop
            // scales the group about its own centre and not about the comp's top-left corner (the layer anchor is 0,0).
            _aeTxAttempt("group anchor", warnings, function () {
                var gt = grp().property("ADBE Vector Transform Group");
                gt.property("ADBE Vector Anchor").expression = posExpr;      // VERIFY ON LAPTOP: ADBE Vector Transform Group children
                gt.property("ADBE Vector Position").expression = posExpr;
            });
            if (spec.fill instanceof Array) {
                _aeTxAttempt("fill", warnings, function () { vg().property("ADBE Vector Graphic - Fill").property("ADBE Vector Fill Color").setValue([spec.fill[0], spec.fill[1], spec.fill[2], 1]); });
            }
            if (typeof spec.opacity === "number") {
                _aeTxAttempt("opacity", warnings, function () { tr.property("ADBE Opacity").setValue(spec.opacity); });
            }
            shape.startTime = 0;
            _aeTxSpan(shape, first.inPoint, first.outPoint);
            if (spec.below !== false && kind !== "strike") _aeTxAttempt("order", warnings, function () { shape.moveAfter(first); });
            else if (kind === "strike") _aeTxAttempt("order", warnings, function () { shape.moveBefore(first); });
            // Expressions run lazily: read the values first, then the error text, or an error is missed.
            var sizeProp = rectP("ADBE Vector Rect Size");
            var size = _aeTxPlain(_aeTry(function () { return sizeProp.value; }, null));
            _aeTry(function () { return rectP("ADBE Vector Rect Position").value; }, null);
            var exprError = _aeTry(function () { return sizeProp.expressionError; }, "") || _aeTry(function () { return rectP("ADBE Vector Rect Position").expressionError; }, "");
            if (exprError) _aeTxPush(warnings, "expression error: " + exprError);
            return { layer: shape.index, name: shape.name, targets: names, kind: kind, expressionError: String(exprError || ""), size: size };
        });
        info.warnings = warnings;
        info.verified = (info.expressionError === "");
        return _aeOk(info);
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- aeTextInOut ---------------------------------------------------------------------------------------------------------------

// spec: layers [name|index], start, end, inKind fade|slide_up|slide_down|slide_left|slide_right|pop|none, outKind (same),
// inDur, outDur, distance (px, 60).
function _aeTxIsShape(layer) { return typeof ShapeLayer !== "undefined" && layer instanceof ShapeLayer; }

// The scale a pop keys. A box (shape layer) pops its group's Scale, whose anchor is the rectangle's centre (see aeTextBox);
// the layer's own anchor is the comp origin. Text pops its layer Scale after _aeTxCenterAnchor.
function _aeTxPopTarget(layer) {
    if (_aeTxIsShape(layer)) {
        var sp = _aeTry(function () { return layer.property("ADBE Root Vectors Group").property("ADBE Vector Group").property("ADBE Vector Transform Group").property("ADBE Vector Scale"); }, null);
        if (sp) return { prop: sp, shape: true };
    }
    return { prop: layer.property("ADBE Transform Group").property("ADBE Scale"), shape: false };
}

// Move a text layer's anchor to the middle of its text (position compensates, nothing moves) so a pop grows from the centre.
function _aeTxCenterAnchor(layer, t, warnings) {
    _aeTxAttempt("pop anchor", warnings, function () {
        var tr = layer.property("ADBE Transform Group");
        var a = tr.property("ADBE Anchor Point"), p = tr.property("ADBE Position"), sc = tr.property("ADBE Scale");
        if (a.numKeys > 0 || p.numKeys > 0 || sc.numKeys > 0) return;
        var r = layer.sourceRectAtTime(t, false);
        var av = a.value, pv = p.value, s = sc.value;
        var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
        var na = [cx, cy], np = [pv[0] + (cx - av[0]) * s[0] / 100, pv[1] + (cy - av[1]) * s[1] / 100];
        if (av.length > 2) na.push(av[2]);
        if (pv.length > 2) np.push(pv[2]);
        a.setValue(na);
        p.setValue(np);
    });
}

function _aeTxKeyAnim(layer, kind, atStart, t0, t1, distance, warnings) {
    var tr = layer.property("ADBE Transform Group");
    var op = tr.property("ADBE Opacity"), pos = tr.property("ADBE Position");
    var easy = "easy";
    if (kind === "none") return;
    // the opacity the layer is meant to have (a box is 88 % on purpose): fade to it, and out from it
    var full = op.numKeys > 0 ? op.valueAtTime(atStart ? t1 : t0, false) : op.value;
    if (typeof full !== "number") full = 100;
    var a = atStart ? 0 : full, b = atStart ? full : 0;
    if (kind === "fade" || kind.indexOf("slide") === 0 || kind === "pop") {
        var ok = _aeTxAttempt("opacity", warnings, function () {
            _aeTxKeys(op, [{ t: t0, v: a, interp: easy }, { t: t1, v: b, interp: easy }], warnings, "opacity");
        });
        if (!ok) return;
    }
    if (kind.indexOf("slide") === 0) {
        var base = pos.numKeys > 0 ? pos.valueAtTime(atStart ? t1 : t0, false) : pos.value;
        var off = [0, 0];
        if (kind === "slide_up") off = [0, distance];
        else if (kind === "slide_down") off = [0, -distance];
        else if (kind === "slide_left") off = [distance, 0];
        else if (kind === "slide_right") off = [-distance, 0];
        var moved = [base[0] + off[0], base[1] + off[1]];
        if (base.length > 2) moved.push(base[2]);
        var from = atStart ? moved : base, to = atStart ? base : moved;
        _aeTxAttempt("position", warnings, function () {
            _aeTxKeys(pos, [{ t: t0, v: from, interp: easy }, { t: t1, v: to, interp: easy }], warnings, "position");
        });
    } else if (kind === "pop") {
        // 0 -> 112 -> 100 (overshoot), and the reverse for out
        _aeTxAttempt("scale", warnings, function () {
            var target = _aeTxPopTarget(layer);
            if (!target.shape && atStart) _aeTxCenterAnchor(layer, t0, warnings);
            var z = target.shape ? [] : [100];
            var mid = t0 + (t1 - t0) * 0.6;
            var keys = atStart ? [{ t: t0, v: [0, 0].concat(z), interp: easy }, { t: mid, v: [112, 112].concat(z), interp: easy }, { t: t1, v: [100, 100].concat(z), interp: easy }]
                               : [{ t: t0, v: [100, 100].concat(z), interp: easy }, { t: t1, v: [0, 0].concat(z), interp: easy }];
            _aeTxKeys(target.prop, keys, warnings, "scale");
        });
    }
}

function aeTextInOut(specJson) {
    try {
        var spec = _aeTxSpec(specJson);
        var comp = _aeComp();
        var warnings = [];
        var refs = spec.layers instanceof Array ? spec.layers : [spec.layer], rows = [], i;
        var res = _aeGroup(String(spec.undoLabel || "Nimbus text in/out"), function () {
            for (i = 0; i < refs.length; i++) {
                var layer = _aeTxLayer(comp, refs[i]);
                var start = _aeTxNum(spec.start, layer.inPoint), end = _aeTxNum(spec.end, layer.outPoint);
                var inDur = _aeTxNum(spec.inDur, 0.4), outDur = _aeTxNum(spec.outDur, 0.4), dist = _aeTxNum(spec.distance, 60);
                var inKind = String(spec.inKind || "fade"), outKind = String(spec.outKind || "none");
                _aeTxKeyAnim(layer, inKind, true, start, start + inDur, dist, warnings);
                if (outKind !== "none") _aeTxKeyAnim(layer, outKind, false, end - outDur, end, dist, warnings);
                rows.push({ layer: layer.index, name: layer.name, inKind: inKind, outKind: outKind,
                            opacityKeys: layer.property("ADBE Transform Group").property("ADBE Opacity").numKeys });
            }
            return rows;
        });
        return _aeOk({ layers: res, warnings: warnings, verified: warnings.length === 0 });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- probe ----------------------------------------------------------------------------------------------------------------------

var _AE_TX_ANIMATOR_PROPS = ["ADBE Text Opacity", "ADBE Text Position 3D", "ADBE Text Scale 3D", "ADBE Text Rotation",
                             "ADBE Text Tracking Amount", "ADBE Text Blur", "ADBE Text Fill Color"];
var _AE_TX_SELECTOR_PROPS = ["ADBE Text Percent Start", "ADBE Text Percent End", "ADBE Text Percent Offset", "ADBE Text Index Start",
                             "ADBE Text Index End", "ADBE Text Index Offset", "ADBE Text Range Units", "ADBE Text Range Type2",
                             "ADBE Text Range Shape", "ADBE Text Selector Smoothness", "ADBE Text Levels Max Ease",
                             "ADBE Text Levels Min Ease", "ADBE Text Randomize Order", "ADBE Text Random Seed"];

var _aeTxProbeCache = null;

function _aeTxProbeData() {
    if (_aeTxProbeCache) return _aeTxProbeCache;
    _aeTxProbeCache = _aeProbeComp(function (comp) {
        var out = { animator: false, animatorProps: {}, selectorProps: {}, selectorOnNewAnimator: null, fontsApi: false, usedFonts: false,
                    boxText: false, characterRange: false, addVariableFontAxis: false };
        var layer = comp.layers.addText("Nimbus");
        out.fontsApi = (_aeVersion() >= 24 && typeof app.fonts !== "undefined" && typeof app.fonts.getFontsByPostScriptName === "function");
        out.usedFonts = _aeTry(function () { return typeof app.project.usedFonts !== "undefined"; }, false);
        out.boxText = _aeTry(function () { return typeof comp.layers.addBoxText === "function"; }, false);
        out.characterRange = _aeTry(function () { return typeof _aeTxSourceProp(layer).value.characterRange === "function"; }, false);
        var group = _aeTxAnimGroup(layer);
        var added = group.addProperty("ADBE Text Animator");
        out.animator = !!added;
        var ai = added.propertyIndex, i;
        out.selectorOnNewAnimator = _aeTry(function () { return _aeTxAnimGroup(layer).property(ai).property("ADBE Text Selectors").numProperties; }, null);
        for (i = 0; i < _AE_TX_ANIMATOR_PROPS.length; i++) {
            var m = _AE_TX_ANIMATOR_PROPS[i];
            out.animatorProps[m] = _aeTry(function () {
                var pg = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Animator Properties");
                if (!pg.canAddProperty(m)) return false;
                pg.addProperty(m);
                return true;
            }, false);
        }
        var sels = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Selectors");
        var si = 1;
        if (sels.numProperties === 0) si = sels.addProperty("ADBE Text Selector").propertyIndex;
        var sel = _aeTxAnimGroup(layer).property(ai).property("ADBE Text Selectors").property(si);
        for (i = 0; i < _AE_TX_SELECTOR_PROPS.length; i++) out.selectorProps[_AE_TX_SELECTOR_PROPS[i]] = !!_aeTxSelProp(sel, _AE_TX_SELECTOR_PROPS[i]);
        var addVar = _aeTry(function () { return typeof _aeTxAnimGroup(layer).property(ai).property("ADBE Text Animator Properties").addVariableFontAxis === "function"; }, false);
        out.addVariableFontAxis = addVar;
        return out;
    });
    return _aeTxProbeCache;
}

function aeTextProbe() {
    try { return _aeOk(_aeTxProbeData()); } catch (e) { return _aeErr(_aeErrText(e)); }
}

// capability keys for _aeCap(): textAnimators, textFontsApi, textUsedFonts, textBoxText
if (typeof _aeCapProbes !== "undefined") {
    _aeCapProbes.textAnimators = function () { return _aeTxProbeData().animator === true; };
    _aeCapProbes.textFontsApi = function () { return _aeTxProbeData().fontsApi === true; };
    _aeCapProbes.textUsedFonts = function () { return _aeTxProbeData().usedFonts === true; };
    _aeCapProbes.textBoxText = function () { return _aeTxProbeData().boxText === true; };
}
