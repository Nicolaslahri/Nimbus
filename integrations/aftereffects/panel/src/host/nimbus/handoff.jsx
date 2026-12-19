// Nimbus After Effects: Premiere to After Effects handoff (ES3 ExtendScript). Replaces the old Premiere-side stub that
// pasted clip names into script text. Here every name and path travels as JSON data and is only ever assigned to
// properties or passed to constructors, never concatenated into code.
//
// aeHandoffImport(manifestJson): ONE call, ONE undo group. manifestJson = {
//   id, premiereProject, sequence:{name,fps,width,height}, saveAs: "<path>.aep"|null,
//   clips:[{name, mediaPath, inPoint, outPoint, start, end, track, trackType, speed?}] }   (pr2ae-<id>.json plus extras)
// Times are seconds. inPoint/outPoint are the SOURCE range, start/end the SEQUENCE range, track is zero-based.
// Anything marked VERIFY ON LAPTOP is written from the documented API and has not run in a real After Effects.

var _AE_HO_FOLDER = "From Premiere";
var _AE_HO_TAG = "nimbus-handoff";
var _AE_HO_MAX_STRETCH = 9900;       // Layer.stretch range is -9900..9900 percent
var _AE_HO_MAX_SECONDS = 10800;
var _AE_HO_NTSC = [[23.976, 24000 / 1001], [23.98, 24000 / 1001], [29.97, 30000 / 1001], [47.952, 48000 / 1001],
                   [59.94, 60000 / 1001], [119.88, 120000 / 1001]];

// ---- pure helpers (mirrored by tests/ae_handoff.cjs) ---------------------------------------------------------------

function _aeHoNum(v, fallback) {
    if (v === undefined || v === null || v === "" || typeof v === "boolean") return fallback;
    var n = Number(v);
    return (isNaN(n) || !isFinite(n)) ? fallback : n;
}

// 23.976 -> 24000/1001 and so on; other rates unchanged.
function _aeHoFps(f) {
    var n = _aeHoNum(f, 0);
    if (n <= 0) return 0;
    for (var i = 0; i < _AE_HO_NTSC.length; i++) {
        if (Math.abs(n - _AE_HO_NTSC[i][0]) < 0.006) return _AE_HO_NTSC[i][1];
    }
    return n;
}

function _aeHoFrames(seconds, fps) { return Math.round(seconds * fps) / fps; }

function _aeHoKey(path) { return String(path || "").replace(/\\/g, "/").toLowerCase(); }

function _aeHoExt(path) {
    var p = String(path || "").replace(/\\/g, "/");
    var base = p.substring(p.lastIndexOf("/") + 1);
    var dot = base.lastIndexOf(".");
    return dot < 0 ? "" : base.substring(dot).toLowerCase();
}

// The tag A11's reader (ae/handoff.py parse_comment) expects: "nimbus-handoff {json}" on its own line.
function _aeHoComment(id, placeAt, track) {
    return _AE_HO_TAG + " " + JSON.stringify({ id: String(id), placeAt: placeAt, track: track });
}

// What this clip is, what is lost, and the numbers the layer needs. Pure: no After Effects objects.
// Returns {skip: reason|null, lost:[...], speed, stretch, rel, seqDur, srcIn}.
function _aeHoPlan(clip, base, fps) {
    var out = { skip: null, lost: [], speed: 1, stretch: 100, rel: 0, seqDur: 0, srcIn: 0 };
    var path = String(clip.mediaPath || "");
    var ext = _aeHoExt(path);
    if (path === "" || ext === ".prproj") {
        out.skip = "nested sequence, multicam or generated clip (no media file); render or export it from Premiere first";
        return out;
    }
    if (ext === ".mogrt" || ext === ".aegraphic" || ext === ".aep" || ext === ".aepx") {
        out.skip = "graphics, MOGRT or linked After Effects clip; open its own source instead";
        return out;
    }
    var inP = Math.max(0, _aeHoNum(clip.inPoint, 0));
    var outP = _aeHoNum(clip.outPoint, 0);
    var start = _aeHoNum(clip.start, 0);
    var end = _aeHoNum(clip.end, start);
    var srcDur = outP - inP;
    var seqDur = end - start;
    if (seqDur <= 0 && srcDur > 0) seqDur = srcDur;
    if (seqDur <= 0) { out.skip = "the clip has no length"; return out; }
    // The source/sequence durations are the ground truth for a constant speed. Premiere's getSpeed() answers 1 when it
    // cannot tell (the panel falls back to 1), so a hint of 1 must never override durations that disagree.
    var speed = 1;
    var given = _aeHoNum(clip.speed, null);
    if (given !== null && given !== 0) speed = given;
    if (srcDur > 0 && Math.abs(srcDur - seqDur) > 1.5 / fps) {
        speed = (given !== null && given < 0 ? -1 : 1) * (srcDur / seqDur);
    }
    if (speed < 0) {
        out.lost.push("reverse playback (clip plays forward)");
        speed = -speed;
    }
    var stretch = 100 / speed;
    if (Math.abs(speed - 1) > 0.005) {
        if (stretch > _AE_HO_MAX_STRETCH || stretch < 1) {   // VERIFY ON LAPTOP: smallest stretch a layer accepts
            out.lost.push("speed " + (Math.round(speed * 1000) / 10) + "% is outside what a layer can stretch (kept at 100%)");
            speed = 1; stretch = 100;
        } else {
            out.lost.push("speed " + (Math.round(speed * 1000) / 10) + "% applied as a constant layer stretch (speed ramps and time remapping are not read)");
        }
    }
    out.speed = speed;
    out.stretch = stretch;
    out.srcIn = inP;
    out.seqDur = seqDur;
    out.rel = _aeHoFrames(Math.max(0, start - base), fps);
    return out;
}

// startTime that puts source time inP at comp time rel for a layer stretched to st percent.
function _aeHoLayerStart(rel, inP, st) { return rel - inP * st / 100; }

// ---- project helpers -------------------------------------------------------------------------------------------------

function _aeHoFolder(name) {
    var items = app.project.items;
    for (var i = 1; i <= items.length; i++) {
        var it = items[i];
        if (it instanceof FolderItem && it.name === name && it.parentFolder == app.project.rootFolder) return it;
    }
    return items.addFolder(name);
}

// key -> FootageItem for every file-backed footage item already in the project.
function _aeHoFootageMap() {
    var map = {};
    var items = app.project.items;
    for (var i = 1; i <= items.length; i++) {
        var it = items[i];
        if (!(it instanceof FootageItem)) continue;
        var f = _aeTry(function () { return it.mainSource.file; }, null);
        if (f && f.fsName) map[_aeHoKey(f.fsName)] = it;
    }
    return map;
}

function _aeHoImport(path, map, getFolder, report) {
    var key = _aeHoKey(path);
    if (map[key]) { report.reused++; return map[key]; }
    var f = new File(String(path).replace(/\\/g, "/"));
    if (!f.exists) return { error: "media file is offline or missing: " + path };
    var item;
    try {
        var io = new ImportOptions(f);
        if (typeof ImportAsType !== "undefined") {
            if (typeof io.canImportAs === "function" && !io.canImportAs(ImportAsType.FOOTAGE)) {
                return { error: "After Effects cannot import this file type as footage: " + path };
            }
            try { io.importAs = ImportAsType.FOOTAGE; } catch (e0) {}
        }
        item = app.project.importFile(io);
    } catch (e) {
        return { error: "After Effects could not import it: " + _aeErrText(e) };
    }
    if (!item) return { error: "After Effects returned no footage item for " + path };
    try { item.parentFolder = getFolder(); } catch (e1) {}
    map[key] = item;
    report.imported++;
    return item;
}

// ---- the call ----------------------------------------------------------------------------------------------------------

function aeHandoffImport(manifestJson) {
    try {
        var m = (typeof manifestJson === "string") ? JSON.parse(manifestJson) : manifestJson;
        if (!m || !m.clips || !m.clips.length) return _aeErr("the handoff has no clips");
        var seq = m.sequence || {};
        var fps = _aeHoFps(seq.fps);
        var width = Math.round(_aeHoNum(seq.width, 0));
        var height = Math.round(_aeHoNum(seq.height, 0));
        if (fps <= 0 || width < 4 || height < 4) return _aeErr("the handoff has no sequence size or frame rate");
        var id = String(m.id || "");

        var result = { id: id, comp: null, layers: [], imported: 0, reused: 0, missing: [], flagged: [], skipped: [],
                       saved: null, saveNote: null, folder: _AE_HO_FOLDER, verified: true, placeAt: null, track: null,
                       comment: null, projectCreated: false, changed: false, undoSteps: 0, fpsNote: null };

        _aeGroup("Nimbus: bring in from Premiere", function () {
            if (!app.project) { app.newProject(); result.projectCreated = true; result.changed = true; }

            // earliest clip is the comp's time zero; the layer order follows the track order
            var plans = [];
            var base = null;
            var i;
            for (i = 0; i < m.clips.length; i++) {
                var c = m.clips[i];
                var p = _aeHoPlan(c, 0, fps);
                if (p.skip) { result.skipped.push({ name: String(c.name), path: String(c.mediaPath || ""), reason: p.skip }); continue; }
                var s = _aeHoNum(c.start, 0);
                if (base === null || s < base) base = s;
                plans.push({ clip: c, order: i });
            }
            if (!plans.length) return;

            var folder = null;
            var getFolder = function () { if (!folder) { folder = _aeHoFolder(_AE_HO_FOLDER); result.changed = true; } return folder; };
            var map = _aeHoFootageMap();
            var usable = [];
            for (i = 0; i < plans.length; i++) {
                var clip = plans[i].clip;
                var plan = _aeHoPlan(clip, base, fps);
                var item = _aeHoImport(String(clip.mediaPath), map, getFolder, result);
                if (item && item.error) { result.missing.push({ name: String(clip.name), path: String(clip.mediaPath), reason: item.error }); continue; }
                if (plan.lost.length) result.flagged.push({ name: String(clip.name), lost: plan.lost });
                usable.push({ clip: clip, plan: plan, item: item, order: plans[i].order });
            }
            if (!usable.length) return;

            // stack: lower track first so the highest track ends on top (layers.add puts the new layer on top)
            usable.sort(function (a, b) {
                var ta = _aeHoNum(a.clip.track, 0), tb = _aeHoNum(b.clip.track, 0);
                if (ta !== tb) return ta - tb;
                if (a.plan.rel !== b.plan.rel) return a.plan.rel - b.plan.rel;
                return a.order - b.order;
            });

            var span = 0;
            var minTrack = null;
            for (i = 0; i < usable.length; i++) {
                span = Math.max(span, usable[i].plan.rel + usable[i].plan.seqDur);
                if (String(usable[i].clip.trackType || "video") === "video") {
                    var tk = _aeHoNum(usable[i].clip.track, 0);
                    if (minTrack === null || tk < minTrack) minTrack = tk;
                }
            }
            if (minTrack === null) minTrack = _aeHoNum(usable[0].clip.track, 0);
            // items.addComp accepts 1..99 fps and a duration of at least 1/60 s (docs); a faster sequence gets half rate
            var compFps = fps;
            if (compFps > 99) { compFps = compFps / 2; result.fpsNote = "the comp runs at " + (Math.round(compFps * 1000) / 1000) + " fps (After Effects stops at 99)"; }
            else if (compFps < 1) { compFps = 1; result.fpsNote = "the comp runs at 1 fps (After Effects starts at 1)"; }
            var duration = Math.min(_AE_HO_MAX_SECONDS, Math.max(1 / 59, _aeHoFrames(span, compFps)));
            var placeAt = base;

            var name = String(usable[0].clip.name) + (usable.length > 1 ? " +" + (usable.length - 1) + " more" : "") + " (PR " + id + ")";
            var comp = app.project.items.addComp(name, width, height, 1, duration, compFps);
            result.changed = true;
            try { comp.parentFolder = getFolder(); } catch (eF) {}
            comp.comment = _aeHoComment(id, placeAt, minTrack);
            var made = [];
            try {
            for (i = 0; i < usable.length; i++) {
                var u = usable[i];
                var layer = comp.layers.add(u.item);          // VERIFY ON LAPTOP: where layers.add puts startTime (reset below)
                try { layer.name = String(u.clip.name); } catch (eN) {}
                if (Math.abs(u.plan.stretch - 100) > 0.0001) layer.stretch = u.plan.stretch;
                layer.startTime = _aeHoLayerStart(u.plan.rel, u.plan.srcIn, u.plan.stretch);
                var inT = u.plan.rel;
                var outT = Math.min(duration, u.plan.rel + u.plan.seqDur);
                // set out first when moving later, then in, then out again: AE refuses in >= out at any step
                layer.outPoint = outT;
                layer.inPoint = inT;
                layer.outPoint = outT;
                var tol = 0.5 / fps;
                var ok = Math.abs(layer.inPoint - inT) <= tol && Math.abs(layer.outPoint - outT) <= tol;
                if (!ok) result.verified = false;
                made.push({ layer: layer, clip: u.clip, wantIn: inT, wantOut: outT, ok: ok });
            }
            } catch (eL) {
                // a half-built comp is worse than none: take it out again, then report the real reason
                try { comp.remove(); } catch (eR) {}
                result.layers = [];
                throw eL;
            }
            // indexes shift as layers are added, so they are read once everything is in
            for (i = 0; i < made.length; i++) {
                var q = made[i].layer;
                result.layers.push({ index: q.index, name: String(q.name), clip: String(made[i].clip.name), track: _aeHoNum(made[i].clip.track, 0),
                                     startTime: q.startTime, inPoint: q.inPoint, outPoint: q.outPoint,
                                     stretch: q.stretch, wantIn: made[i].wantIn, wantOut: made[i].wantOut, verified: made[i].ok });
            }

            result.comp = { id: comp.id, name: comp.name, width: comp.width, height: comp.height, fps: comp.frameRate,
                            duration: comp.duration };
            result.placeAt = placeAt;
            result.track = minTrack;
            result.comment = comp.comment;
            try { comp.openInViewer(); } catch (eV) { result.openNote = _aeErrText(eV); }   // VERIFY ON LAPTOP: openInViewer needs a free panel

            // an unsaved project is saved beside the Premiere project when scripts may write files
            if (m.saveAs && !app.project.file) {
                var allow = (typeof _aeScriptingWriteOn === "function") ? _aeScriptingWriteOn() : null;
                if (allow === false) {
                    result.saveNote = "the project is not saved: allow scripts to write files (Preferences > Scripting & Expressions)";
                } else {
                    try {
                        var target = new File(String(m.saveAs).replace(/\\/g, "/"));
                        // never overwrite an earlier handoff project: name_AE.aep, name_AE 2.aep, ...
                        var tn = 2;
                        while (target.exists && tn < 100) {
                            target = new File(String(m.saveAs).replace(/\\/g, "/").replace(/(\.aep)$/i, " " + tn + "$1"));
                            tn++;
                        }
                        if (target.exists) throw new Error("a project with that name already exists");
                        app.project.save(target);       // VERIFY ON LAPTOP: Project.save(File) for an untitled project
                        result.saved = _aeTry(function () { return app.project.file.fsName; }, target.fsName);
                    } catch (eS) { result.saveNote = "could not save the project: " + _aeErrText(eS); }
                }
            }
        });
        if (result.fpsNote) result.flagged.push({ name: "(sequence)", lost: [result.fpsNote] });
        result.undoSteps = result.changed ? 1 : 0;      // one undo group, or nothing at all when nothing came in
        return _aeOk(result);
    } catch (e) {
        return _aeErr(_aeErrText(e));
    }
}

// Names of footage items in the project whose file matches a path (used by the smoke check to prove reuse).
function aeHandoffFind(pathsJson) {
    try {
        var paths = JSON.parse(String(pathsJson || "[]"));
        var map = _aeHoFootageMap();
        var out = [];
        for (var i = 0; i < paths.length; i++) out.push({ path: String(paths[i]), found: !!map[_aeHoKey(paths[i])] });
        return _aeOk(out);
    } catch (e) { return _aeErr(_aeErrText(e)); }
}

// Remove what a handoff made, by comp id (smoke checks and "undo that" fallbacks). Project items only: no file on disk
// is touched. The comp must carry the nimbus-handoff tag; its footage items are removed when nothing else uses them.
function aeHandoffCleanup(compId, removeFootage) {
    try {
        var comp = null;
        var items = app.project.items;
        for (var i = 1; i <= items.length; i++) {
            if (items[i] instanceof CompItem && items[i].id === Number(compId)) { comp = items[i]; break; }
        }
        if (!comp) return _aeErr("no comp with id " + compId);
        if (String(comp.comment).indexOf(_AE_HO_TAG) !== 0) return _aeErr("that comp was not made by a Premiere handoff");
        var sources = [];
        for (var l = 1; l <= comp.numLayers; l++) { if (comp.layer(l).source) sources.push(comp.layer(l).source); }
        var removed = { comp: comp.name, footage: 0 };
        _aeGroup("Nimbus: remove handoff comp", function () {
            comp.remove();
            if (removeFootage === true || String(removeFootage) === "true") {
                for (var s = 0; s < sources.length; s++) {
                    var used = _aeTry(function () { return sources[s].usedIn.length; }, 1);   // VERIFY ON LAPTOP: Item.usedIn
                    if (used === 0) { try { sources[s].remove(); removed.footage++; } catch (e) {} }
                }
            }
        });
        return _aeOk(removed);
    } catch (e) { return _aeErr(_aeErrText(e)); }
}
