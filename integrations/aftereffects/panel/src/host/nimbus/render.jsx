// Nimbus After Effects render host (ES3). Prepares a render for aerender and hands comps to Media Encoder.
// The panel NEVER calls renderQueue.render(): it blocks AE's UI past the 30 s bridge timeout. The actual render is
// aerender, started by Nimbus (ae/render.py) as a separate process on the saved .aep.
// Everything marked VERIFY ON LAPTOP is written from Adobe's documentation and has not run in a real After Effects.

// ---- finding comps -----------------------------------------------------------------------------------------------

function _aeRenderCompInfo(comp) {
    var fps = comp.frameRate;
    var start = comp.workAreaStart;
    return {
        id: comp.id,
        name: String(comp.name),
        width: comp.width,
        height: comp.height,
        fps: fps,
        duration: comp.duration,
        frames: Math.round(comp.duration * fps),
        workStart: start,
        workEnd: start + comp.workAreaDuration
    };
}

function _aeRenderAllComps() {
    var out = [];
    for (var i = 1; i <= app.project.numItems; i++) {
        var item = app.project.item(i);
        if (item instanceof CompItem) out.push(item);
    }
    return out;
}

// spec.comp: "active" (default), "all", "selected" (comps selected in the Project panel), an id, a name, or a list of those.
function _aeRenderFindComps(want) {
    var all = _aeRenderAllComps();
    var found = [];
    var i, j;
    function add(c) {
        for (var k = 0; k < found.length; k++) if (found[k] === c) return;
        found.push(c);
    }
    if (want === undefined || want === null || want === "" || want === "active" || want === "this") {
        add(_aeComp());
        return found;
    }
    if (want === "all") {
        if (!all.length) throw new Error("the project has no compositions");
        return all;
    }
    if (want === "selected") {
        var sel = _aeTry(function () { return app.project.selection; }, []);
        for (i = 0; i < sel.length; i++) if (sel[i] instanceof CompItem) add(sel[i]);
        if (!found.length) throw new Error("select one or more comps in the Project panel first");
        return found;
    }
    var list = (want instanceof Array) ? want : [want];
    for (j = 0; j < list.length; j++) {
        var w = list[j];
        var hit = null;
        for (i = 0; i < all.length && !hit; i++) {
            if (typeof w === "number" && all[i].id === w) hit = all[i];
            else if (typeof w !== "number" && String(all[i].name) === String(w)) hit = all[i];
        }
        for (i = 0; i < all.length && !hit; i++) {
            if (String(all[i].name).toLowerCase() === String(w).toLowerCase()) hit = all[i];
        }
        if (!hit) throw new Error("no composition called " + w);
        add(hit);
    }
    return found;
}

// ---- the project file -----------------------------------------------------------------------------------------------

function _aeRenderSaved() {
    if (!app.project || !app.project.file) {
        throw new Error("save the project first (File > Save), After Effects can only render a saved project in the background");
    }
    app.project.save(); // VERIFY ON LAPTOP: a modal save dialog never appears for an already-named project
    return String(app.project.file.fsName);
}

// Output-module template names and render-settings template names, hidden ones left out. Adds one temporary render queue
// item for comp, reads outputModule(1).templates, removes it again (VERIFY ON LAPTOP: templates is an array of strings).
function _aeRenderTemplates(comp) {
    var rq = app.project.renderQueue;
    var item = rq.items.add(comp);
    var om = [];
    var rs = [];
    try {
        var all = item.outputModule(1).templates;
        var i;
        for (i = 0; i < all.length; i++) if (String(all[i]).indexOf("_HIDDEN") !== 0) om.push(String(all[i]));
        var settings = _aeTry(function () { return item.templates; }, []);
        for (i = 0; i < settings.length; i++) if (String(settings[i]).indexOf("_HIDDEN") !== 0) rs.push(String(settings[i]));
    } finally {
        try { item.remove(); } catch (e) {}
    }
    return { outputModule: om, renderSettings: rs };
}

// aeRenderPrepare({comp, ...}): save the project, find the comp(s), list the templates.
// -> {aep, project, comp, comps:[{id,name,width,height,fps,duration,frames,workStart,workEnd}], templates:[om names],
//     renderSettings:[names], canQueueInAME, aerender}
function aeRenderPrepare(specJson) {
    var spec = (typeof specJson === "string") ? JSON.parse(specJson || "{}") : (specJson || {});
    var comps = _aeRenderFindComps(spec.comp);
    var aep = _aeRenderSaved();
    var names = _aeGroup("Nimbus render prepare", function () { return _aeRenderTemplates(comps[0]); });
    var infos = [];
    for (var i = 0; i < comps.length; i++) infos.push(_aeRenderCompInfo(comps[i]));
    return {
        aep: aep,
        project: String(app.project.file.name).replace(/\.aepx?$/i, ""),
        comp: infos[0],
        comps: infos,
        templates: names.outputModule,
        renderSettings: names.renderSettings,
        canQueueInAME: _aeTry(function () { return app.project.renderQueue.canQueueInAME === true; }, false), // VERIFY ON LAPTOP
        aerender: (typeof _aeAerenderPath === "function") ? _aeTry(_aeAerenderPath, "") : ""
    };
}

// aeQueueInAME({comp, template}): comp(s) into the render queue, then Queue in AME. For H.264 / anything AE cannot write
// itself. Items already queued in the render queue go along too, so their count is reported. VERIFY ON LAPTOP:
// renderQueue.canQueueInAME, queueInAME(render_immediately) and applyTemplate on the output module.
function aeQueueInAME(specJson) {
    var spec = (typeof specJson === "string") ? JSON.parse(specJson || "{}") : (specJson || {});
    var rq = app.project.renderQueue;
    if (rq.canQueueInAME !== true) {
        throw new Error("Adobe Media Encoder is not available: install it from Creative Cloud, open it once, then try again");
    }
    var comps = _aeRenderFindComps(spec.comp);
    _aeRenderSaved();
    var already = 0;
    var i;
    for (i = 1; i <= rq.numItems; i++) {
        if (_aeTry(function () { return rq.item(i).status === RQItemStatus.QUEUED; }, false)) already++;
    }
    var notes = [];
    _aeGroup("Nimbus queue in Media Encoder", function () {
        for (var c = 0; c < comps.length; c++) {
            var item = rq.items.add(comps[c]);
            if (spec.template) {
                try { item.outputModule(1).applyTemplate(String(spec.template)); }
                catch (e) { notes.push("template '" + spec.template + "' not applied: " + _aeErrText(e)); }
            }
        }
        rq.queueInAME(true);
    });
    var message = "Sent " + comps.length + " comp" + (comps.length === 1 ? "" : "s") + " to Media Encoder.";
    if (already) message += " " + already + " item" + (already === 1 ? "" : "s") + " already in the render queue went along too.";
    if (notes.length) message += " " + notes.join(" ");
    return { queued: comps.length, alreadyQueued: already, notes: notes, message: message };
}
