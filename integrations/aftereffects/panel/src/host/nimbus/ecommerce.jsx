// Nimbus After Effects: one template comp x N products (ES3). Python side: ae/ecommerce.py.
//
// Template contract: a comp ('Template') whose slots are found by NAME:
//   text layers  {title} {price} {compare} {discount} {cta}      image/video placeholder layers  {image} {video}
//   or Essential Properties with those names (template comp used as a precomp layer: layer.property("ADBE Layer Overrides")).
// A layer comment 'fit:cover' or 'fit:contain' picks how replaced media is fitted (default cover); 'maxw:NNN' gives a
// point-text layer a width to shrink to (paragraph text shrinks to its own box).
// Comps made here carry the comment 'nimbus-ecom:<handle>[:nested|:variant]'; only those are ever deleted.
// Everything here is written from Adobe's documentation and has never run in a real After Effects: every spot marked
// VERIFY ON LAPTOP is checked live by tools/smoke_checks/ae_ecommerce.py.

var _AE_ECOM_MARK = "nimbus-ecom";
var _AE_ECOM_SLOT_NAMES = { title: 1, price: 1, compare: 1, discount: 1, cta: 1, image: 1, video: 1 };
var _AE_ECOM_TEXT_SLOTS = { title: 1, price: 1, compare: 1, discount: 1, cta: 1 };

function _aeEcomJson(text) {
    if (text === undefined || text === null || text === "") return {};
    return (typeof text === "string") ? JSON.parse(text) : text;
}

// "{title}" -> "title" (braces needed on layers); loose=true also takes a bare "title" (Essential Property names).
function _aeEcomSlotOf(name, loose) {
    var m = /^\s*\{\s*([A-Za-z]+)\s*\}\s*$/.exec(String(name));
    if (!m && loose) m = /^\s*([A-Za-z]+)\s*$/.exec(String(name));
    if (!m) return "";
    var key = m[1].toLowerCase();
    return _AE_ECOM_SLOT_NAMES.hasOwnProperty(key) ? key : "";
}

function _aeEcomTag(layer, key) {
    var comment = String(_aeTry(function () { return layer.comment; }, ""));
    var m = new RegExp("(?:^|[\\s,;])" + key + "\\s*:\\s*([A-Za-z0-9.]+)", "i").exec(comment);
    return m ? m[1].toLowerCase() : "";
}

function _aeEcomIsText(layer) { return (typeof TextLayer !== "undefined") && (layer instanceof TextLayer); }

function _aeEcomAllItems() {
    var out = [];
    var i;
    for (i = 1; i <= app.project.numItems; i++) out.push(app.project.item(i));
    return out;
}

function _aeEcomItemById(id) {
    var items = _aeEcomAllItems();
    var i;
    for (i = 0; i < items.length; i++) if (items[i].id === Number(id)) return items[i];
    return null;
}

function _aeEcomFindComp(name) {
    var items = _aeEcomAllItems();
    var wanted = String(name || "Template");
    var i;
    for (i = 0; i < items.length; i++) if (items[i] instanceof CompItem && String(items[i].name) === wanted) return items[i];
    for (i = 0; i < items.length; i++) {
        if (items[i] instanceof CompItem && String(items[i].name).toLowerCase() === wanted.toLowerCase()) return items[i];
    }
    return null;
}

function _aeEcomFolder(name, create) {
    var items = _aeEcomAllItems();
    var i;
    for (i = 0; i < items.length; i++) {
        if (items[i] instanceof FolderItem && String(items[i].name) === name && items[i].parentFolder === app.project.rootFolder) return items[i];
    }
    return create ? app.project.items.addFolder(name) : null;
}

function _aeEcomUniqueName(base) {
    var taken = {};
    var items = _aeEcomAllItems();
    var i;
    for (i = 0; i < items.length; i++) taken[String(items[i].name)] = true;
    if (!taken[base]) return base;
    var n = 2;
    while (taken[base + " " + n]) n++;
    return base + " " + n;
}

function _aeEcomRendererIsC4D(comp) {
    var r = String(_aeTry(function () { return comp.renderer; }, ""));       // VERIFY ON LAPTOP: CompItem.renderer is the matchName
    return /calder|cinema|c4d/i.test(r);
}

// The Essential Properties group of a precomp layer: layer.essentialProperty (documented attribute) first, then the matchName.
function _aeEcomOverrides(layer) {
    var g = _aeTry(function () { return layer.essentialProperty; }, null);          // VERIFY ON LAPTOP: PropertyGroup of exposed props
    if (!g) g = _aeTry(function () { return layer.property("ADBE Layer Overrides"); }, null);   // VERIFY ON LAPTOP: matchName
    return g;
}

// ---- reading the template ------------------------------------------------------------------------------------------------

// Every slot under comp (nested precomps too, each comp once). out: [{slot, kind, comp, layer, index, via}]; subs: comps visited.
function _aeEcomScan(comp, out, seen) {
    if (seen[comp.id]) return;
    seen[comp.id] = comp;
    var i, j;
    for (i = 1; i <= comp.numLayers; i++) {
        var layer = comp.layer(i);
        var slot = _aeEcomSlotOf(layer.name, false);
        if (slot) {
            var isText = _aeEcomIsText(layer);
            if (_AE_ECOM_TEXT_SLOTS[slot] && isText) out.push({ slot: slot, kind: "text", comp: String(comp.name), layer: String(layer.name), index: i });
            else if (!_AE_ECOM_TEXT_SLOTS[slot] && !isText && !(layer instanceof CameraLayer) && !(layer instanceof LightLayer)) {
                out.push({ slot: slot, kind: "media", comp: String(comp.name), layer: String(layer.name), index: i });
            }
        }
        var src = _aeTry(function () { return layer.source; }, null);
        if (src instanceof CompItem) {
            var overrides = _aeEcomOverrides(layer);
            if (overrides) {
                for (j = 1; j <= overrides.numProperties; j++) {
                    var ep = overrides.property(j);
                    var es = _aeEcomSlotOf(ep.name, true);
                    if (es) out.push({ slot: es, kind: "essential", comp: String(comp.name), layer: String(layer.name), index: i, property: String(ep.name) });
                }
            }
            _aeEcomScan(src, out, seen);
        }
    }
}

function _aeEcomHasSlots(comp) {
    var out = [];
    _aeEcomScan(comp, out, {});
    return out.length > 0;
}

function _aeEcomFindTemplate(name) {
    var comp = _aeEcomFindComp(name);
    if (!comp) throw new Error("template: no comp named '" + (name || "Template") + "' in this project");
    return comp;
}

function aeEcomSlots(optionsJson) {
    try {
        var opts = _aeEcomJson(optionsJson);
        var tpl = _aeEcomFindTemplate(opts.template);
        var found = [];
        var seen = {};
        _aeEcomScan(tpl, found, seen);
        var warnings = [];
        var c4d = [];
        var id;
        for (id in seen) if (seen.hasOwnProperty(id) && _aeEcomRendererIsC4D(seen[id])) c4d.push(String(seen[id].name));
        if (c4d.length) {
            var why = "template: '" + c4d[0] + "' uses the Cinema 4D renderer, which Nimbus does not build product videos with. " +
                "Switch it to Classic 3D (Composition Settings > 3D Renderer) and try again";
            if (opts.check) throw new Error(why);
            warnings.push(why.replace(/^template: /, ""));
        }
        return _aeOk({ template: String(tpl.name), slots: found, renderer: c4d.length ? "cinema4d" : "ok", warnings: warnings,
                       folder: !!_aeEcomFolder("Products", false) });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- one project copy before a bulk job ---------------------------------------------------------------------------------------

function aeEcomSnapshot(label) {
    try { return _aeOk(_aeSnapshot(label || "product videos")); }
    catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- building one product ------------------------------------------------------------------------------------------------------

function _aeEcomNote(ctx, text) { ctx.warnings.push(text); }

function _aeEcomMake(src, newName, ctx, kind) {
    var copy = src.duplicate();                                        // VERIFY ON LAPTOP: CompItem.duplicate() returns the copy
    copy.name = _aeEcomUniqueName(newName);
    copy.parentFolder = ctx.folder;
    copy.comment = _AE_ECOM_MARK + ":" + ctx.handle + (kind ? ":" + kind : "");
    ctx.created.push(copy);
    return copy;
}

// Precomps that hold slots are copied too, so two products never share one text layer. A precomp used twice in a product
// is copied once for that product.
function _aeEcomDeepClone(comp, ctx, seen) {
    if (seen[comp.id]) return;
    seen[comp.id] = true;
    var i;
    for (i = 1; i <= comp.numLayers; i++) {
        var layer = comp.layer(i);
        var src = _aeTry(function () { return layer.source; }, null);
        if (!(src instanceof CompItem) || !_aeEcomHasSlots(src)) continue;
        var copy = ctx.map[src.id];
        if (!copy) {
            copy = _aeEcomMake(src, src.name + " - " + ctx.handle, ctx, "nested");
            ctx.map[src.id] = copy;
            ctx.nested++;
        }
        layer.replaceSource(copy, false);                              // VERIFY ON LAPTOP: replaceSource on a precomp layer
        _aeEcomDeepClone(copy, ctx, seen);
    }
}

function _aeEcomWriteDoc(prop, doc) {
    if (prop.numKeys > 0) {
        var k;
        for (k = 1; k <= prop.numKeys; k++) prop.setValueAtTime(prop.keyTime(k), doc);
    } else {
        prop.setValue(doc);
    }
}

function _aeEcomSameText(a, b) { return String(a).replace(/[\r\n]+/g, "\n") === String(b).replace(/[\r\n]+/g, "\n"); }

// Shrink toward the template's box: paragraph text uses its own box, point text a 'maxw:NNN' layer comment.
function _aeEcomShrink(layer, prop, ctx, slot, essential) {
    if (ctx.opts.shrink === false) return;
    if (essential) return;                 // layer.sourceRectAtTime of a precomp layer is the whole precomp, not the text: shrinking by it would crush the font
    var doc = prop.value;
    var maxW = 0, maxH = 0;
    if (_aeTry(function () { return doc.boxText; }, false)) {
        var size = _aeTry(function () { return doc.boxTextSize; }, null);     // VERIFY ON LAPTOP: TextDocument.boxTextSize
        if (size) { maxW = size[0]; maxH = size[1]; }
    } else {
        maxW = Number(_aeEcomTag(layer, "maxw")) || 0;
    }
    if (!(maxW > 0)) return;
    var startSize = doc.fontSize;
    var floorSize = Math.max(8, startSize * 0.4);
    var round, rect, ratio;
    for (round = 0; round < 8; round++) {
        rect = layer.sourceRectAtTime(layer.inPoint, false);                  // VERIFY ON LAPTOP: bounds of the text, comp pixels
        ratio = 1;
        if (rect.width > maxW) ratio = Math.min(ratio, maxW / rect.width);
        if (maxH > 0 && rect.height > maxH) ratio = Math.min(ratio, maxH / rect.height);
        if (ratio >= 1 || doc.fontSize <= floorSize) break;
        doc = prop.value;
        doc.fontSize = Math.max(floorSize, doc.fontSize * ratio * 0.98);
        _aeEcomWriteDoc(prop, doc);
    }
    var now = prop.value.fontSize;
    if (now !== startSize) ctx.shrunk.push({ slot: slot, layer: String(layer.name), from: startSize, to: Math.round(now * 100) / 100 });
    rect = layer.sourceRectAtTime(layer.inPoint, false);
    if (rect.width > maxW + 0.5) _aeEcomNote(ctx, "{" + slot + "} is still wider than its box after shrinking");
}

// Text goes in through the whole TextDocument read from the layer, so font, size and colour stay the template's.
function _aeEcomSetText(layer, prop, value, ctx, slot, where, essential) {
    var doc = prop.value;
    var wantFont = String(_aeTry(function () { return doc.font; }, ""));
    doc.text = String(value);
    _aeEcomWriteDoc(prop, doc);
    var back = prop.value;
    var okText = _aeEcomSameText(back.text, value);
    var font = String(_aeTry(function () { return back.font; }, ""));
    if (wantFont && font && font !== wantFont) {
        ctx.problems.push("font '" + wantFont + "' is missing: After Effects used '" + font + "' on {" + slot + "}");
    }
    if (!okText) ctx.unverified.push(slot);
    ctx.filled.push({ slot: slot, comp: where, layer: String(layer.name), verified: okText });
    _aeEcomShrink(layer, prop, ctx, slot, essential);
}

function _aeEcomPathKey(p) {
    var k = String(p).replace(/\\/g, "/");
    return ($.os.indexOf("Windows") >= 0) ? k.toLowerCase() : k;      // Windows paths are not case sensitive
}

function _aeEcomFootage(path, ctx) {
    if (ctx.imports.hasOwnProperty(path)) return ctx.imports[path];
    var file = new File(path);
    if (!file.exists) throw new Error("file not found: " + path);
    var items = _aeEcomAllItems();
    var i, item = null;
    for (i = 0; i < items.length; i++) {            // a second run reuses what an earlier run imported
        if (items[i] instanceof FootageItem) {
            var f = _aeTry(function () { return items[i].mainSource.file; }, null);
            if (f && _aeEcomPathKey(f.fsName) === _aeEcomPathKey(file.fsName)) { item = items[i]; break; }
        }
    }
    if (!item) {
        var io = new ImportOptions(file);
        item = app.project.importFile(io);          // VERIFY ON LAPTOP: ImportOptions + importFile for jpg/png/webp/mp4
        item.parentFolder = ctx.folder;
    }
    ctx.imports[path] = item;
    return item;
}

function _aeEcomScaleOf(layer) { return layer.property("ADBE Transform Group").property("ADBE Scale"); }
function _aeEcomAnchorOf(layer) { return layer.property("ADBE Transform Group").property("ADBE Anchor Point"); }

function _aeEcomSetMedia(layer, path, ctx, slot, where) {
    var scaleProp = _aeEcomScaleOf(layer);
    var oldScale = scaleProp.value;
    var oldW = layer.width, oldH = layer.height;
    var boxW = oldW * oldScale[0] / 100, boxH = oldH * oldScale[1] / 100;
    var item = _aeEcomFootage(path, ctx);
    layer.replaceSource(item, false);               // VERIFY ON LAPTOP: replaceSource(newSource, fixExpressions) on a placeholder
    var w = item.width, h = item.height;
    if (!(w > 0 && h > 0)) { _aeEcomNote(ctx, "{" + slot + "}: could not read the size of " + path); return; }
    var mode = _aeEcomTag(layer, "fit") === "contain" ? "contain" : "cover";
    var s = (mode === "contain" ? Math.min(boxW / w, boxH / h) : Math.max(boxW / w, boxH / h)) * 100;
    if (scaleProp.numKeys > 0) {
        _aeEcomNote(ctx, "{" + slot + "}: scale is animated, left as the template has it");
    } else {
        var next = [s, s];
        if (oldScale.length > 2) next.push(oldScale[2]);
        scaleProp.setValue(next);
    }
    var anchor = _aeEcomAnchorOf(layer);
    var oldAnchor = anchor.value;
    if (anchor.numKeys === 0 && Math.abs(oldAnchor[0] - oldW / 2) < 1 && Math.abs(oldAnchor[1] - oldH / 2) < 1) {
        anchor.setValue(oldAnchor.length > 2 ? [w / 2, h / 2, oldAnchor[2]] : [w / 2, h / 2]);
    }
    ctx.filled.push({ slot: slot, comp: where, layer: String(layer.name), fit: mode, file: path, verified: layer.source === item });
    if (layer.source !== item) ctx.unverified.push(slot);
}

function _aeEcomOverrideProp(layer, slot) {
    var overrides = _aeEcomOverrides(layer);
    var found = [];
    var j;
    if (overrides) {
        for (j = 1; j <= overrides.numProperties; j++) {
            var ep = overrides.property(j);
            if (_aeEcomSlotOf(ep.name, true) === slot) found.push(ep);
        }
    }
    return found;
}

function _aeEcomFill(comp, ctx, seen) {
    if (seen[comp.id]) return;
    seen[comp.id] = true;
    var i, k;
    for (i = 1; i <= comp.numLayers; i++) {
        var layer = comp.layer(i);
        var where = String(comp.name);
        var slot = _aeEcomSlotOf(layer.name, false);
        if (slot) {
            var isText = _aeEcomIsText(layer);
            var value;
            if (_AE_ECOM_TEXT_SLOTS[slot] && isText) {
                value = ctx.row.text ? ctx.row.text[slot] : null;
                if (value === null || value === undefined || value === "") {
                    if (slot === "compare" || slot === "discount") { layer.enabled = false; ctx.hidden.push({ slot: slot, comp: where, layer: String(layer.name) }); }
                } else {
                    _aeEcomSetText(layer, layer.property("ADBE Text Properties").property("ADBE Text Document"), value, ctx, slot, where);
                }
            } else if (!_AE_ECOM_TEXT_SLOTS[slot] && !isText) {
                value = ctx.row.media ? ctx.row.media[slot] : null;
                if (!value) { layer.enabled = false; ctx.hidden.push({ slot: slot, comp: where, layer: String(layer.name) }); }
                else _aeEcomSetMedia(layer, value, ctx, slot, where);
            }
        }
        var src = _aeTry(function () { return layer.source; }, null);
        if (src instanceof CompItem) {
            for (k in _AE_ECOM_SLOT_NAMES) {
                if (!_AE_ECOM_SLOT_NAMES.hasOwnProperty(k)) continue;
                var eps = _aeEcomOverrideProp(layer, k);
                var e;
                for (e = 0; e < eps.length; e++) {
                    var ev = ctx.row.text && _AE_ECOM_TEXT_SLOTS[k] ? ctx.row.text[k] : null;
                    var kind = _aeTry(function () { return eps[e].propertyValueType; }, 0);
                    if (_AE_ECOM_TEXT_SLOTS[k] && kind === PropertyValueType.TEXT_DOCUMENT) {
                        if (ev) _aeEcomSetText(layer, eps[e], ev, ctx, k, where, true);
                        else if (k === "compare" || k === "discount") ctx.hidden.push({ slot: k, comp: where, layer: String(layer.name), essential: true });
                    } else if (!_AE_ECOM_TEXT_SLOTS[k] && _aeTry(function () { return eps[e].canSetAlternateSource; }, false)) {
                        // Essential Property media slot: Property.setAlternateSource (AE 18+), same fit rules do not apply (the template sizes it)
                        var mpath = ctx.row.media ? ctx.row.media[k] : null;
                        if (!mpath) { ctx.hidden.push({ slot: k, comp: where, layer: String(layer.name), essential: true }); continue; }
                        var mitem = _aeEcomFootage(mpath, ctx);
                        eps[e].setAlternateSource(mitem);              // VERIFY ON LAPTOP: setAlternateSource on an Essential Property
                        var okAlt = _aeTry(function () { return eps[e].alternateSource === mitem; }, false);
                        ctx.filled.push({ slot: k, comp: where, layer: String(layer.name), file: mpath, essential: true, verified: okAlt });
                        if (!okAlt) ctx.unverified.push(k);
                    } else {
                        _aeEcomNote(ctx, "Essential Property {" + k + "} on " + layer.name + " could not be filled from a script; use a {" + k + "} layer instead");
                    }
                }
            }
            _aeEcomFill(src, ctx, seen);
        }
    }
}

// ---- fail fast: expression errors and missing fonts ----------------------------------------------------------------------------

function _aeEcomWalk(group, fn, budget) {
    var n = group.numProperties;
    var i;
    for (i = 1; i <= n && budget.left > 0; i++) {
        var p = group.property(i);
        budget.left--;
        if (!p) continue;
        if (p.propertyType === PropertyType.PROPERTY) fn(p);
        else _aeEcomWalk(p, fn, budget);
    }
}

function _aeEcomScanProblems(comp, ctx) {
    var i;
    var fonts = {};
    var budget = { left: 20000 };
    for (i = 1; i <= comp.numLayers; i++) {
        var layer = comp.layer(i);
        _aeEcomWalk(layer, function (p) {
            var expr = _aeTry(function () { return p.canSetExpression ? p.expression : ""; }, "");
            if (!expr) return;
            _aeTry(function () { return p.valueAtTime(comp.time, false); }, null);   // VERIFY ON LAPTOP: reading evaluates the expression
            var err = String(_aeTry(function () { return p.expressionError; }, ""));
            if (err) ctx.problems.push("expression error on '" + layer.name + "' (" + p.name + ") in " + comp.name + ": " + err);
        }, budget);
        if (_aeEcomIsText(layer)) {
            var f = String(_aeTry(function () { return layer.property("ADBE Text Properties").property("ADBE Text Document").value.font; }, ""));
            if (f) fonts[f] = String(layer.name);
        }
    }
    return fonts;
}

function _aeEcomFontProblems(fonts, ctx) {
    var missing = [];
    var list = _aeTry(function () { return app.fonts.missingOrSubstitutedFonts; }, null);     // VERIFY ON LAPTOP: AE 24+
    var i;
    if (list) {
        for (i = 0; i < list.length; i++) {
            var ps = String(_aeTry(function () { return list[i].postScriptName; }, ""));
            if (ps && fonts.hasOwnProperty(ps)) missing.push(ps);
        }
    }
    var used = _aeTry(function () { return app.project.usedFonts; }, null);                    // VERIFY ON LAPTOP: Project.usedFonts
    if (used) {
        for (i = 0; i < used.length; i++) {
            var u = used[i];
            // shape of a usedFonts entry is unverified: a Font itself, or {font: Font, isSubstitute...}; probe reports the keys
            var subst = _aeTry(function () { return u.isSubstituted || u.isSubstitute || (u.font && u.font.isSubstitute); }, false);
            if (subst) {
                var up = String(_aeTry(function () { return u.postScriptName || (u.font && u.font.postScriptName); }, ""));
                if (up && fonts.hasOwnProperty(up)) missing.push(up);
            }
        }
    }
    var seen = {};
    for (i = 0; i < missing.length; i++) {
        if (seen[missing[i]]) continue;
        seen[missing[i]] = true;
        var msg = "font '" + missing[i] + "' is missing or substituted (layer " + fonts[missing[i]] + ")";
        var dup = false, j;
        for (j = 0; j < ctx.problems.length; j++) if (ctx.problems[j].indexOf("'" + missing[i] + "'") >= 0) dup = true;
        if (!dup) ctx.problems.push(msg);
    }
}

function _aeEcomCompInfo(comp) {
    return { id: comp.id, name: String(comp.name), width: comp.width, height: comp.height, fps: comp.frameRate, duration: comp.duration };
}

function _aeEcomCleanup(ctx) {
    var i;
    for (i = ctx.created.length - 1; i >= 0; i--) _aeTry(function () { ctx.created[i].remove(); return true; }, false);
}

// aeEcomBuild(rowJson, optionsJson): one product, one undo step.
//   row: {handle, n, text:{title,price,compare,discount,cta}, media:{image,video}}   options: {template, folder, shrink, open}
// -> {comp, nested, created, filled, hidden, shrunk, warnings, verified} or {failed:true, problems:[...]} after cleaning up its own comps.
// Errors starting with 'template:' stop the whole bulk job; any other error skips just this product.
function aeEcomBuild(rowJson, optionsJson) {
    try {
        return _aeGroup("Nimbus: product video " + String((_aeEcomJson(rowJson) || {}).handle || ""), function () {
            var ctx = null;
            try {
                return _aeEcomBuildInner(rowJson, optionsJson, function (c) { ctx = c; });
            } catch (inner) {
                // Clean up while the undo group is still open: a removal after endUndoGroup would be its own undo step,
                // and one Ctrl+Z would then bring the half-built comps back.
                if (ctx) _aeEcomCleanup(ctx);
                throw inner;
            }
        });
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

function _aeEcomBuildInner(rowJson, optionsJson, setCtx) {
    var row = _aeEcomJson(rowJson);
    var opts = _aeEcomJson(optionsJson);
    if (!row.handle) throw new Error("the product has no handle");
    var tpl = _aeEcomFindTemplate(opts.template);
    var slotList = [];
    var scanned = {};
    _aeEcomScan(tpl, slotList, scanned);
    if (!slotList.length) throw new Error("template: '" + tpl.name + "' has no {title}/{price}/{image} slots");
    var id;
    for (id in scanned) {
        if (scanned.hasOwnProperty(id) && _aeEcomRendererIsC4D(scanned[id])) {
            throw new Error("template: '" + scanned[id].name + "' uses the Cinema 4D renderer; switch it to Classic 3D (Composition Settings > 3D Renderer)");
        }
    }
    var ctx = { row: row, opts: opts, handle: String(row.handle), folder: _aeEcomFolder(opts.folder || "Products", true), created: [], map: {}, nested: 0,
                filled: [], hidden: [], shrunk: [], warnings: [], problems: [], unverified: [], imports: {} };
    setCtx(ctx);
    var comp = _aeEcomMake(tpl, tpl.name + " - " + ctx.handle, ctx, "");
    _aeEcomDeepClone(comp, ctx, {});
    _aeEcomFill(comp, ctx, {});
    var fonts = {};
    var f;
    for (var c = 0; c < ctx.created.length; c++) {
        var got = _aeEcomScanProblems(ctx.created[c], ctx);
        for (f in got) if (got.hasOwnProperty(f)) fonts[f] = got[f];
    }
    _aeEcomFontProblems(fonts, ctx);
    if (ctx.problems.length) {
        var problems = ctx.problems;
        _aeEcomCleanup(ctx);
        return _aeOk({ failed: true, problems: problems, handle: ctx.handle });
    }
    if (opts.open !== false) _aeTry(function () { comp.openInViewer(); return true; }, false);
    var made = [];
    for (var m = 0; m < ctx.created.length; m++) made.push({ id: ctx.created[m].id, name: String(ctx.created[m].name) });
    return _aeOk({ comp: _aeEcomCompInfo(comp), handle: ctx.handle, nested: ctx.nested, created: made, filled: ctx.filled, hidden: ctx.hidden,
                   shrunk: ctx.shrunk, warnings: ctx.warnings, verified: ctx.unverified.length === 0, unverified: ctx.unverified });
}

// ---- comps Nimbus made ---------------------------------------------------------------------------------------------------------

function _aeEcomMine(folderName) {
    var folder = _aeEcomFolder(folderName || "Products", false);
    var out = [];
    if (!folder) return out;
    var items = _aeEcomAllItems();
    var i;
    for (i = 0; i < items.length; i++) {
        var it = items[i];
        if (!(it instanceof CompItem) || it.parentFolder !== folder) continue;
        var comment = String(_aeTry(function () { return it.comment; }, ""));
        if (comment.indexOf(_AE_ECOM_MARK + ":") !== 0) continue;
        var parts = comment.split(":");
        out.push({ item: it, handle: parts[1] || "", kind: parts[2] || "" });
    }
    return out;
}

function aeEcomList(optionsJson) {
    try {
        var opts = _aeEcomJson(optionsJson);
        var mine = _aeEcomMine(opts.folder);
        var out = [];
        var i;
        for (i = 0; i < mine.length; i++) {
            var info = _aeEcomCompInfo(mine[i].item);
            info.handle = mine[i].handle;
            info.nested = mine[i].kind === "nested";
            info.variant = mine[i].kind === "variant";
            out.push(info);
        }
        return _aeOk({ comps: out });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// File social-size variants (made by aeCompVariant) under Products and mark them as Nimbus-made.
function aeEcomAdopt(idsJson, handle, folder) {
    try {
        var ids = _aeEcomJson(idsJson);
        return _aeGroup("Nimbus: file product variants", function () {
            var target = _aeEcomFolder(folder || "Products", true);
            var moved = 0, i;
            for (i = 0; i < ids.length; i++) {
                var comp = _aeEcomItemById(ids[i]);
                if (!(comp instanceof CompItem)) continue;
                comp.parentFolder = target;
                comp.comment = _AE_ECOM_MARK + ":" + handle + ":variant";
                moved++;
            }
            return _aeOk({ adopted: moved });
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// Delete only comps that carry the Nimbus marker AND sit in the Products folder AND were listed (ids). Footage files stay.
function aeEcomDelete(optionsJson) {
    try {
        var opts = _aeEcomJson(optionsJson);
        var want = {};
        var ids = opts.ids || [];
        var i;
        for (i = 0; i < ids.length; i++) want[ids[i]] = true;
        var mine = _aeEcomMine(opts.folder);
        return _aeGroup("Nimbus: delete product comps", function () {
            var removed = 0;
            for (i = 0; i < mine.length; i++) {
                if (!want[mine[i].item.id]) continue;
                var it = mine[i].item;
                if (_aeTry(function () { it.remove(); return true; }, false)) removed++;
            }
            return _aeOk({ removed: removed });
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// ---- capability probe and smoke helpers --------------------------------------------------------------------------------------
// Every call above that nobody has run in a real After Effects, tried once on throw-away comps ("Nimbus Smoke Probe*",
// removed again). Read the result with ae.ecommerce.probe(ctx) or tools/smoke_checks/ae_ecommerce.py.

function _aeEcomCheck(fn) {
    try { var v = fn(); return { ok: true, value: (v === undefined ? null : v) }; }
    catch (e) { return { ok: false, error: _aeErrText(e) }; }
}

function aeEcomProbe(optionsJson) {
    var made = [];
    try {
        var opts = _aeEcomJson(optionsJson);
        var out = {};
        _aeGroup("Nimbus: product video probe", function () {
            var a = app.project.items.addComp("Nimbus Smoke Probe A", 200, 200, 1, 2, 30);
            made.push(a);
            var t = a.layers.addText("Probe");
            var tprop = t.property("ADBE Text Properties").property("ADBE Text Document");
            out.textDocumentWrite = _aeEcomCheck(function () { var d = tprop.value; var font = d.font; d.text = "Changed"; tprop.setValue(d); return tprop.value.text === "Changed" && tprop.value.font === font; });
            out.sourceRectAtTime = _aeEcomCheck(function () { var r = t.sourceRectAtTime(0, false); return r.width > 0 && r.height > 0; });
            var bt = a.layers.addBoxText([120, 60], "box");
            out.boxTextSize = _aeEcomCheck(function () { var d = bt.property("ADBE Text Properties").property("ADBE Text Document").value; return d.boxText === true && d.boxTextSize[0] === 120; });
            out.duplicate = _aeEcomCheck(function () { var b = a.duplicate(); made.push(b); return (b instanceof CompItem) && b !== a && b.numLayers === a.numLayers; });
            out.comment = _aeEcomCheck(function () { a.comment = "nimbus-ecom:probe"; return a.comment === "nimbus-ecom:probe"; });
            out.parentFolder = _aeEcomCheck(function () { var f = _aeEcomFolder("Products", true); a.parentFolder = f; return a.parentFolder === f; });
            out.itemByID = _aeEcomCheck(function () { return app.project.itemByID(a.id) === a; });
            out.openInViewer = _aeEcomCheck(function () { a.openInViewer(); return true; });
            out.renderer = _aeEcomCheck(function () { return { current: String(a.renderer), available: String(a.renderers) }; });
            out.replaceSource = _aeEcomCheck(function () {
                var s1 = a.layers.addSolid([1, 0, 0], "{image}", 100, 100, 1);
                var s2 = a.layers.addSolid([0, 1, 0], "other", 200, 100, 1);
                s1.replaceSource(s2.source, false);
                return s1.source === s2.source && s1.width === 200;
            });
            out.precompOverrides = _aeEcomCheck(function () {
                var host = app.project.items.addComp("Nimbus Smoke Probe B", 200, 200, 1, 2, 30);
                made.push(host);
                var pl = host.layers.add(a);
                var o = pl.property("ADBE Layer Overrides");
                return { present: !!o, count: o ? o.numProperties : 0 };
            });
            out.replaceSourceOnPrecomp = _aeEcomCheck(function () {
                var other = a.duplicate(); made.push(other);
                var host = app.project.items.addComp("Nimbus Smoke Probe C", 200, 200, 1, 2, 30);
                made.push(host);
                var pl = host.layers.add(a);
                pl.replaceSource(other, false);
                return pl.source === other;
            });
            out.fonts = _aeEcomCheck(function () {
                var m = _aeTry(function () { return app.fonts.missingOrSubstitutedFonts; }, null);
                var u = _aeTry(function () { return app.project.usedFonts; }, null);
                var first = (u && u.length) ? u[0] : null;
                var keys = [];
                var key;
                if (first) { try { for (key in first) keys.push(String(key)); } catch (ek) {} }
                return { missingOrSubstitutedFonts: m ? m.length : null, usedFonts: u ? u.length : null, usedFontKeys: keys,
                         usedFontIsSubstitute: first ? _aeTry(function () { return String(first.isSubstitute) + "/" + String(first.isSubstituted); }, "") : "" };
            });
            out.expressionError = _aeEcomCheck(function () {
                var p = t.property("ADBE Transform Group").property("ADBE Position");
                p.expression = 'thisComp.layer("Nimbus nope").position';
                _aeTry(function () { return p.valueAtTime(0, false); }, null);
                var err = String(p.expressionError);
                p.expression = "";
                return err.length > 0;
            });
            if (opts.image) {
                out.importImage = _aeEcomCheck(function () {
                    var f = new File(String(opts.image));
                    var item = app.project.importFile(new ImportOptions(f));
                    var ok = item instanceof FootageItem && item.width > 0;
                    item.remove();
                    return ok;
                });
            }
            // scratch comps go inside the same undo group, so the probe leaves no undo entry that could bring them back
            var r;
            for (r = made.length - 1; r >= 0; r--) _aeTry(function () { made[r].remove(); return true; }, false);
            made = [];
        });
        return _aeOk(out);
    } catch (e) {
        return _aeErr("product video probe failed: " + _aeErrText(e));
    } finally {
        var i;
        for (i = made.length - 1; i >= 0; i--) _aeTry(function () { made[i].remove(); return true; }, false);
        _aeTry(function () { return _aeEcomReopenScratch(); }, false);
    }
}

// A throw-away template for the smoke test: Nimbus Smoke Template {image} {title}(box) {price} {compare} {cta} + nested
// 'Nimbus Smoke Badge' {discount}. options: {expr: true} adds an expression that errors, {badFont: true} sets a font that is not installed.
function aeEcomSmokeTemplate(optionsJson) {
    try {
        var opts = _aeEcomJson(optionsJson);
        return _aeGroup("Nimbus: smoke template", function () {
            _aeEcomSmokeRemove();
            var badge = app.project.items.addComp("Nimbus Smoke Badge", 400, 200, 1, 5, 30);
            badge.layers.addText("99% OFF").name = "{discount}";
            var tpl = app.project.items.addComp("Nimbus Smoke Template", 1080, 1920, 1, 5, 30);
            var img = tpl.layers.addSolid([0.2, 0.4, 0.8], "{image}", 800, 800, 1);
            img.comment = "fit:cover";
            var title = tpl.layers.addBoxText([900, 200], "Product title here");
            title.name = "{title}";
            tpl.layers.addText("Rs 999").name = "{price}";
            tpl.layers.addText("Rs 1999").name = "{compare}";
            tpl.layers.addText("Shop now").name = "{cta}";
            tpl.layers.add(badge);
            if (opts.badFont) {
                var prop = title.property("ADBE Text Properties").property("ADBE Text Document");
                var d = prop.value;
                d.font = "NimbusNoSuchFont-Regular";
                prop.setValue(d);
            }
            if (opts.expr) {
                tpl.layer(1).property("ADBE Transform Group").property("ADBE Position").expression = 'thisComp.layer("Nimbus nope").position';
            }
            _aeTry(function () { tpl.openInViewer(); return true; }, false);
            return _aeOk({ template: String(tpl.name), id: tpl.id });
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// The smoke runner only edits while a comp called "Nimbus Smoke..." is in the viewer: bring its scratch comp back.
function _aeEcomReopenScratch() {
    var items = _aeEcomAllItems();
    var i;
    for (i = 0; i < items.length; i++) {
        if (items[i] instanceof CompItem && String(items[i].name) === "Nimbus Smoke") {
            return _aeTry(function () { items[i].openInViewer(); return true; }, false);
        }
    }
    return false;
}

function _aeEcomSmokeRemove() {
    var items = _aeEcomAllItems();
    var doomed = [];
    var i;
    for (i = 0; i < items.length; i++) {
        var it = items[i];
        if (!(it instanceof CompItem)) continue;
        var comment = String(_aeTry(function () { return it.comment; }, ""));
        var name = String(it.name);
        if (name === "Nimbus Smoke Template" || name === "Nimbus Smoke Badge" || comment.indexOf(_AE_ECOM_MARK + ":smoke-") === 0) doomed.push(it);
    }
    var removed = 0;
    for (i = 0; i < doomed.length; i++) if (_aeTry(function () { doomed[i].remove(); return true; }, false)) removed++;
    return removed;
}

function aeEcomSmokeClean() {
    try {
        return _aeGroup("Nimbus: remove smoke template", function () {
            var removed = _aeEcomSmokeRemove();
            _aeEcomReopenScratch();
            return _aeOk({ removed: removed });
        });
    }
    catch (e) { return _aeErr(_aeErrText(e)); }
}
