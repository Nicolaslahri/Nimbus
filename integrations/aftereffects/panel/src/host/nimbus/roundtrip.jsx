// [A11] "send to Premiere": what the Python side needs to know about the active comp before it renders it as a ProRes
// file for Premiere, and a save for the importAEComps route. ES3, null-safe. aeImportFromHandoff is NOT here (A12).
//
// LIMIT: there is no public Dynamic Link replace API, so this is a rendered file, not a live link.
//
//   aeRoundtripInfo()        -> {comp, project, layers, opaqueCover, comments, caps}
//   aeRoundtripSaveProject() -> {path, compName, compId}  (saves the .aep so Premiere can importAEComps it)
//
// Alpha heuristic (host side only gathers facts; ae/roundtrip.py decides and the user can force it either way):
// a layer "covers" the frame when it is an enabled solid or alpha-less footage/precomp layer at Normal blend, 100 %
// opacity (not keyed), no mask, no track matte, no effects, no parent, not 3D, no time remap, scaled/placed to cover the comp edge to edge, and visible for the
// whole work area. Text, shape, null and adjustment layers never count (a full-frame shape fill is not detected).
// The viewer's transparency grid is a UI toggle that scripts cannot read, so it is not used.
//
// VERIFY ON LAPTOP: CompItem.comment, comp.markerProperty + MarkerValue.comment, FootageSource.hasAlpha,
// Layer.trackMatteType (AE 23+) / Layer.hasTrackMatte, Layer.isTrackMatte (AE 23+), Layer.parent, Layer.solo, Layer.blendingMode, Layer.property("ADBE Mask Parade"),
// SolidSource, Project.save() on an already saved project, Item.comment.

var _AE_RT_MAX_LAYERS = 200;
var _AE_RT_MAX_MARKERS = 50;

function _aeRtProp(layer, group, name) {
    return _aeTry(function () { return layer.property(group).property(name); }, null);
}

// The static (unkeyed) value of a transform property, or null when it is keyed or unreadable.
function _aeRtStatic(layer, name) {
    var p = _aeRtProp(layer, "ADBE Transform Group", name);
    if (!p) return null;
    if (_aeTry(function () { return p.numKeys; }, 0) > 0) return null;
    return _aeTry(function () { return p.value; }, null);
}

// "" when the layer does not cover the whole comp frame for the whole work area, else a short reason.
function _aeRtCover(comp, layer, workStart, workEnd, depth, soloOn) {
    var enabled = _aeTry(function () { return layer.enabled; }, false);
    if (!enabled) return "";
    if (_aeTry(function () { return layer.hasVideo; }, true) === false) return "";
    if (_aeTry(function () { return layer.adjustmentLayer; }, false)) return "";
    if (_aeTry(function () { return layer.nullLayer; }, false)) return "";
    if (_aeTry(function () { return layer.guideLayer; }, false)) return "";
    if (_aeTry(function () { return layer instanceof TextLayer; }, false)) return "";
    if (_aeTry(function () { return layer instanceof ShapeLayer; }, false)) return "";
    if (_aeTry(function () { return layer instanceof CameraLayer; }, false)) return "";
    if (_aeTry(function () { return layer instanceof LightLayer; }, false)) return "";
    if (_aeTry(function () { return layer.threeDLayer; }, false)) return "";          // perspective/camera moves the edges
    if (_aeTry(function () { return layer.parent; }, null)) return "";                // inherits a parent's transform
    if (_aeTry(function () { return layer.timeRemapEnabled; }, false)) return "";
    if (_aeTry(function () { return layer.isTrackMatte; }, false)) return "";         // used as a matte: not drawn itself (AE 23+)
    if (soloOn && !_aeTry(function () { return layer.solo; }, false)) return "";      // another layer is soloed: this one is not rendered
    var fx = _aeTry(function () { return layer.property("ADBE Effect Parade"); }, null);
    if (fx && _aeTry(function () { return fx.numProperties; }, 0) > 0) return "";     // an effect may key or blur the alpha: stay safe
    var src = _aeTry(function () { return layer.source; }, null);
    if (!src) return "";

    var kind = "";
    if (_aeTry(function () { return src instanceof CompItem; }, false)) {
        if (depth >= 2) return "";
        var inner = _aeRtScan(src, depth + 1, null);
        if (!inner) return "";
        kind = "precomp";
    } else if (_aeTry(function () { return src.mainSource instanceof SolidSource; }, false)) {
        kind = "solid";
    } else {
        var hasAlpha = _aeTry(function () { return src.mainSource.hasAlpha; }, null);
        if (hasAlpha !== false) return "";            // alpha, or unknown: not a cover
        kind = "footage";
    }

    var mode = _aeTry(function () { return layer.blendingMode; }, null);
    if (mode !== null && typeof BlendingMode !== "undefined" && mode !== BlendingMode.NORMAL) return "";
    var matte = _aeTry(function () { return layer.trackMatteType; }, null);
    if (matte !== null && typeof TrackMatteType !== "undefined") {
        if (matte !== TrackMatteType.NO_TRACK_MATTE) return "";
    } else if (_aeTry(function () { return layer.hasTrackMatte; }, false)) {
        return "";                                                                    // before AE 23: no trackMatteType
    }
    var maskGroup = _aeTry(function () { return layer.property("ADBE Mask Parade"); }, null);
    if (maskGroup && _aeTry(function () { return maskGroup.numProperties; }, 0) > 0) return "";

    var opacity = _aeRtStatic(layer, "ADBE Opacity");
    if (opacity === null || opacity < 99.5) return "";
    var rot = _aeRtStatic(layer, "ADBE Rotate Z");
    if (rot !== null && rot !== 0) return "";
    if (_aeRtProp(layer, "ADBE Transform Group", "ADBE Rotate Z") && rot === null) return "";

    // time: the layer must be on for the whole work area (half a frame of slack)
    var slack = 0.5 / (_aeTry(function () { return comp.frameRate; }, 30) || 30);
    if (_aeTry(function () { return layer.inPoint; }, 0) > workStart + slack) return "";
    if (_aeTry(function () { return layer.outPoint; }, 0) < workEnd - slack) return "";

    // space: scaled and placed edge to edge
    var scale = _aeRtStatic(layer, "ADBE Scale");
    var pos = _aeRtStatic(layer, "ADBE Position");
    var anchor = _aeRtStatic(layer, "ADBE Anchor Point");
    if (!scale || !pos || !anchor) return "";
    var sw = _aeTry(function () { return src.width; }, 0);
    var sh = _aeTry(function () { return src.height; }, 0);
    // a negative scale flips the layer about its anchor: the two edges swap, so take min/max
    var x0 = pos[0] - anchor[0] * scale[0] / 100, x1 = pos[0] + (sw - anchor[0]) * scale[0] / 100;
    var y0 = pos[1] - anchor[1] * scale[1] / 100, y1 = pos[1] + (sh - anchor[1]) * scale[1] / 100;
    var left = Math.min(x0, x1), right = Math.max(x0, x1), top = Math.min(y0, y1), bottom = Math.max(y0, y1);
    if (left > 0.5 || top > 0.5) return "";
    if (right < comp.width - 0.5 || bottom < comp.height - 0.5) return "";
    return kind;
}

// The name of the first covering layer in comp (bottom up is not needed: any covering layer makes the frame opaque),
// or "". rows (optional array) receives one {index,name,enabled,type,cover} per layer.
function _aeRtScan(comp, depth, rows) {
    var n = _aeTry(function () { return comp.numLayers; }, 0);
    var found = "";
    var workStart = _aeTry(function () { return comp.workAreaStart; }, 0);
    var workEnd = workStart + _aeTry(function () { return comp.workAreaDuration; }, comp.duration);
    if (depth > 0) {   // a precomp layer shows an unknown part of its comp: the cover must hold for all of it
        workStart = 0;
        workEnd = _aeTry(function () { return comp.duration; }, workEnd);
    }
    var soloOn = false;
    for (var s = 1; s <= n && s <= _AE_RT_MAX_LAYERS; s++) {
        var sl = _aeTry(function () { return comp.layer(s); }, null);
        if (sl && _aeTry(function () { return sl.solo; }, false)) { soloOn = true; break; }
    }
    for (var i = 1; i <= n && i <= _AE_RT_MAX_LAYERS; i++) {
        var layer = _aeTry(function () { return comp.layer(i); }, null);
        if (!layer) continue;
        var cover = _aeRtCover(comp, layer, workStart, workEnd, depth, soloOn);
        var name = _aeTry(function () { return layer.name; }, "");
        if (cover && !found) found = name || ("layer " + i);
        if (rows) {
            rows.push({
                index: i,
                name: name,
                enabled: _aeTry(function () { return !!layer.enabled; }, true),
                cover: cover
            });
        }
    }
    return found;
}

function _aeRtComments(comp) {
    var out = [];
    var c = _aeTry(function () { return comp.comment; }, "");
    if (c) out.push(String(c));
    var mp = _aeTry(function () { return comp.markerProperty; }, null);
    var n = mp ? _aeTry(function () { return mp.numKeys; }, 0) : 0;
    for (var i = 1; i <= n && i <= _AE_RT_MAX_MARKERS; i++) {
        var t = _aeTry(function () { return mp.keyValue(i).comment; }, "");
        if (t) out.push(String(t));
    }
    return out;
}

function aeRoundtripInfo() {
    try {
        var comp = _aeComp();
        var rows = [];
        var cover = _aeRtScan(comp, 0, rows);
        var file = _aeTry(function () { return app.project.file; }, null);
        var workStart = _aeTry(function () { return comp.workAreaStart; }, 0);
        return _aeOk({
            comp: {
                id: _aeTry(function () { return comp.id; }, null),
                name: comp.name,
                width: comp.width,
                height: comp.height,
                fps: comp.frameRate,
                duration: comp.duration,
                workStart: workStart,
                workEnd: workStart + _aeTry(function () { return comp.workAreaDuration; }, comp.duration),
                numLayers: _aeTry(function () { return comp.numLayers; }, rows.length)
            },
            project: {
                path: file ? file.fsName : null,
                saved: !!file,
                dirty: _aeTry(function () { return !!app.project.dirty; }, false)
            },
            layers: rows,
            opaqueCover: cover || null,
            comments: _aeRtComments(comp),
            caps: {
                comment: _aeTry(function () { return typeof comp.comment === "string"; }, false),
                markers: _aeTry(function () { return comp.markerProperty.numKeys >= 0; }, false),
                footageHasAlpha: _aeTry(function () { return typeof FootageSource !== "undefined"; }, false),
                trackMatteType: _aeTry(function () { return typeof TrackMatteType !== "undefined"; }, false),
                version: _aeVersion()
            }
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// Saves the project (needed so Premiere importAEComps reads current content) and names the active comp.
// Saving is not an edit: no undo group. An unsaved project has no path to hand over, so it is refused.
function aeRoundtripSaveProject() {
    try {
        var comp = _aeComp();
        var file = _aeTry(function () { return app.project.file; }, null);
        if (!file) throw new Error("save the project once first (File > Save), so Premiere has an .aep to import");
        app.project.save();   // VERIFY ON LAPTOP
        var after = _aeTry(function () { return app.project.file; }, null);
        return _aeOk({
            path: (after || file).fsName,
            compName: comp.name,
            compId: _aeTry(function () { return comp.id; }, null),
            saved: true
        });
    } catch (e) { return _aeErr(_aeErrText(e)); }
}
