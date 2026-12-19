// [A02] aeSnapshot: the whole "what is open and selected" read in ONE round trip. ES3, null-safe.
// Returns _aeOk({project, comp, layers, more, selection, selectedProperties, renderQueue, activeKind}).
//   options (JSON string or object): {light: bool (skip per-layer extras), maxLayers: int (default 500)}
// VERIFY ON LAPTOP: app.project.dirty, comp.selectedProperties on multi-layer selections, LayerType detection for
// adjustment/null/solid, Property.selectedKeys, CompItem.pixelAspect.

function _aeStTry(f, fallback) {
    try { return f(); } catch (e) { return fallback; }
}

function _aeStOpts(optionsJson) {
    var o = optionsJson;
    if (o && typeof o === "object" && o.optionsJson !== undefined) { o = o.optionsJson; }   // dispatcher passed the args object
    if (typeof o === "string") { o = o ? _aeStTry(function () { return JSON.parse(o); }, {}) : {}; }
    return (o && typeof o === "object") ? o : {};
}

function _aeStLayerType(l) {
    if (_aeStTry(function () { return l instanceof TextLayer; }, false)) { return "text"; }
    if (_aeStTry(function () { return l instanceof ShapeLayer; }, false)) { return "shape"; }
    if (_aeStTry(function () { return l instanceof CameraLayer; }, false)) { return "camera"; }
    if (_aeStTry(function () { return l instanceof LightLayer; }, false)) { return "light"; }
    if (_aeStTry(function () { return l.nullLayer; }, false)) { return "null"; }
    if (_aeStTry(function () { return l.adjustmentLayer; }, false)) { return "adjustment"; }
    var src = _aeStTry(function () { return l.source; }, null);
    if (src) {
        if (_aeStTry(function () { return src instanceof CompItem; }, false)) { return "precomp"; }
        if (_aeStTry(function () { return src.mainSource instanceof SolidSource; }, false)) { return "solid"; }
    }
    // Layer.hasVideo / AVLayer.hasAudio are layer attributes (documented); a source's own flags are only a fallback.
    if (_aeStTry(function () { return l.hasVideo === false && l.hasAudio === true; }, false)) { return "audio"; }
    if (src && _aeStTry(function () { return src.hasVideo === false && src.hasAudio === true; }, false)) { return "audio"; }
    return "footage";
}

function _aeStLayer(l, i, light, sel) {
    var o = {
        index: i,
        name: _aeStTry(function () { return l.name; }, ""),
        type: _aeStLayerType(l),
        selected: !!sel,
        inPoint: _aeStTry(function () { return l.inPoint; }, 0),
        outPoint: _aeStTry(function () { return l.outPoint; }, 0),
        enabled: _aeStTry(function () { return !!l.enabled; }, true)
    };
    if (light) { return o; }
    o.startTime = _aeStTry(function () { return l.startTime; }, 0);
    o.stretch = _aeStTry(function () { return l.stretch; }, 100);
    o.parent = _aeStTry(function () { return l.parent ? l.parent.index : null; }, null);
    o.solo = _aeStTry(function () { return !!l.solo; }, false);
    o.shy = _aeStTry(function () { return !!l.shy; }, false);
    o.locked = _aeStTry(function () { return !!l.locked; }, false);
    o.label = _aeStTry(function () { return l.label; }, 0);
    o.threeD = _aeStTry(function () { return !!l.threeDLayer; }, false);
    o.hasVideo = _aeStTry(function () { return !!l.hasVideo; }, false);
    o.hasAudio = _aeStTry(function () { return !!l.hasAudio; }, false);
    o.source = _aeStTry(function () { return l.source ? l.source.name : null; }, null);
    return o;
}

function _aeStProps(comp, cap) {
    var out = [];
    var sp = _aeStTry(function () { return comp.selectedProperties; }, null);
    if (!sp) { return out; }
    for (var i = 0; i < sp.length && out.length < cap; i++) {
        var p = sp[i];
        var isProp = _aeStTry(function () { return p.propertyType === PropertyType.PROPERTY; }, false);
        var depth = _aeStTry(function () { return p.propertyDepth; }, 0);
        if (!depth) { continue; }                             // a layer itself: covered by `selection`
        var layerIdx = _aeStTry(function () { return p.propertyGroup(depth).index; }, null);
        var path = [];
        var cur = p;
        for (var d = depth; d > 0 && cur; d--) {
            path.unshift(_aeStTry(function () { return cur.matchName; }, ""));
            cur = _aeStTry(function () { return cur.parentProperty; }, null);
        }
        var sk = [];
        if (isProp) {
            var raw = _aeStTry(function () { return p.selectedKeys; }, null);
            if (raw) { for (var k = 0; k < raw.length; k++) { sk.push(raw[k]); } }
        }
        out.push({
            layer: layerIdx,
            path: path,
            name: _aeStTry(function () { return p.name; }, ""),
            numKeys: isProp ? _aeStTry(function () { return p.numKeys; }, 0) : null,
            selectedKeys: sk,
            propertyValueType: isProp ? _aeStTry(function () { return p.propertyValueType; }, null) : null,
            canSetExpression: isProp ? _aeStTry(function () { return !!p.canSetExpression; }, false) : false,
            isGroup: !isProp
        });
    }
    return out;
}

function aeSnapshot(optionsJson) {
    var opt = _aeStOpts(optionsJson);
    var light = !!opt.light;
    var cap = opt.maxLayers > 0 ? opt.maxLayers : 500;
    var proj = _aeStTry(function () { return app.project; }, null);
    var file = _aeStTry(function () { return proj.file; }, null);
    var data = {
        project: {
            name: file ? _aeStTry(function () { return decodeURI(file.name); }, file.name) : null,
            path: file ? _aeStTry(function () { return file.fsName; }, null) : null,
            dirty: _aeStTry(function () { return !!proj.dirty; }, false)
        },
        activeKind: "none",
        comp: null,
        layers: [],
        more: false,
        selection: [],
        selectedProperties: [],
        renderQueue: _aeStTry(function () { return app.project.renderQueue.numItems; }, 0)
    };
    var item = _aeStTry(function () { return proj.activeItem; }, null);
    if (!item) {
        // activeItem is null for "nothing selected" AND for several Project-panel items selected: tell them apart.
        data.projectSelection = _aeStTry(function () { return proj.selection.length; }, 0);
        return _aeOk(data);
    }
    var isComp = _aeStTry(function () { return item instanceof CompItem; }, false);
    if (!isComp) {
        data.activeKind = _aeStTry(function () { return item instanceof FootageItem ? "footage" : "folder"; }, "other");
        data.activeName = _aeStTry(function () { return item.name; }, "");
        return _aeOk(data);
    }
    data.activeKind = "comp";
    var fr = _aeStTry(function () { return item.frameRate; }, 0);
    var wStart = _aeStTry(function () { return item.workAreaStart; }, 0);
    var wDur = _aeStTry(function () { return item.workAreaDuration; }, 0);
    data.comp = {
        id: _aeStTry(function () { return item.id; }, null),
        name: _aeStTry(function () { return item.name; }, ""),
        width: _aeStTry(function () { return item.width; }, 0),
        height: _aeStTry(function () { return item.height; }, 0),
        pixelAspect: _aeStTry(function () { return item.pixelAspect; }, 1),
        fps: fr,
        frameRate: fr,
        duration: _aeStTry(function () { return item.duration; }, 0),
        time: _aeStTry(function () { return item.time; }, 0),
        displayStartTime: _aeStTry(function () { return item.displayStartTime; }, 0),
        workStart: wStart,
        workEnd: wStart + wDur,
        workAreaStart: wStart,
        workAreaDuration: wDur,
        numLayers: _aeStTry(function () { return item.numLayers; }, 0)
    };
    var selIdx = {};
    var sl = _aeStTry(function () { return item.selectedLayers; }, null) || [];
    for (var s = 0; s < sl.length; s++) {
        var si = _aeStTry(function () { return sl[s].index; }, null);      // selectedLayers is a 0-based array of Layer objects
        if (si) { selIdx[si] = true; data.selection.push(si); }
    }
    var n = data.comp.numLayers;
    var top = n > cap ? cap : n;
    data.more = n > cap;
    for (var i = 1; i <= top; i++) {
        var l = _aeStTry(function () { return item.layer(i); }, null);
        if (l) { data.layers.push(_aeStLayer(l, i, light, selIdx[i])); }
    }
    data.selectedProperties = _aeStProps(item, 200);
    return _aeOk(data);
}
