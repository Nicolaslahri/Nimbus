// Nimbus export skill (editing/export.py): find export presets, check for offline media, export a sequence
// (direct or via Adobe Media Encoder), and grab a still frame. ES3 ExtendScript (no let/const/arrows).
// Needs _ok/_err from premiere.jsx and _nimbusTry/_nimbusSecs from 00_core.jsx.
// Preset folder scan adapted from ayushozha/AdobePremiereProMCP (MIT).

// ---- helpers

function _nimbusExportIsWin() {
    return /Win/.test(String(_nimbusTry(function () { return $.os; }, "")));
}

// A sequence by id (a deliverable copy is not the active one), else the active sequence.
function _nimbusExportSeq(sequenceID) {
    if (!app.project) return null;
    var want = String(sequenceID || "");
    if (!want) return app.project.activeSequence;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        if (String(s.sequenceID || "") === want) return s;
    }
    return null;
}

function _nimbusExportSize(path) {
    return Number(_nimbusTry(function () { var f = new File(String(path)); return f.exists ? f.length : 0; }, 0));
}

// Collect every .epr under a folder (depth-limited, count-limited) into out[].
function _nimbusExportScan(folder, depth, out) {
    if (depth > 4 || out.length > 4000) return;
    var ok = _nimbusTry(function () { return folder.exists; }, false);
    if (!ok) return;
    var files = _nimbusTry(function () { return folder.getFiles("*.epr"); }, []);
    for (var i = 0; i < files.length; i++) {
        var nm = String(files[i].name).replace(/\.epr$/i, "");
        try { nm = decodeURIComponent(nm); } catch (e) {}
        out.push({ name: nm, path: String(files[i].fsName), dir: String(folder.name) });
    }
    var subs = _nimbusTry(function () { return folder.getFiles(function (f) { return f instanceof Folder; }); }, []);
    for (var s = 0; s < subs.length; s++) _nimbusExportScan(subs[s], depth + 1, out);
}

function _nimbusExportPresetRoots(extraDirs) {
    var roots = [];
    var win = _nimbusExportIsWin();
    var ver = String(_nimbusTry(function () { return app.version; }, ""));
    var base = String(_nimbusTry(function () { return app.path.fsName || app.path; }, ""));
    var sep = win ? "\\" : "/";
    // Premiere's own presets: next to the program, one or two folders up (Mac keeps them inside the .app bundle).
    var ups = ["", sep + "..", sep + ".." + sep + ".."];
    if (base) for (var u = 0; u < ups.length; u++) roots.push(base + ups[u] + sep + "MediaIO" + sep + "systempresets");
    // Presets the user saved in Premiere or Media Encoder.
    var userData = String(_nimbusTry(function () { return Folder.userData.fsName; }, ""));
    var docs = String(_nimbusTry(function () { return Folder.myDocuments.fsName; }, ""));
    if (userData) {
        roots.push(userData + sep + "Adobe" + sep + "Adobe Media Encoder" + sep + ver + sep + "Presets");
        roots.push(userData + sep + "Adobe" + sep + "Adobe Media Encoder" + sep + "Presets");
        roots.push(userData + sep + "Adobe" + sep + "Premiere Pro" + sep + ver + sep + "Presets");
    }
    if (docs) roots.push(docs + sep + "Adobe" + sep + "Adobe Media Encoder" + sep + ver + sep + "Presets");
    for (var x = 0; extraDirs && x < extraDirs.length; x++) roots.push(String(extraDirs[x]));
    return roots;
}

// ---- nimbusExportPrepare: everything to know before exporting, in one round trip

function nimbusExportPrepare(extraDirsJson, wantPresets) {
    if (!app.project) return _err("No project is open");
    var seq = app.project.activeSequence;
    if (!seq) return _err("No active sequence: open the sequence you want to export");
    var extra = [];
    try { extra = JSON.parse(String(extraDirsJson || "[]")); } catch (e) { extra = []; }
    var presets = [];
    if (String(wantPresets) !== "false" && wantPresets !== false) {
        var roots = _nimbusExportPresetRoots(extra), seen = {};
        for (var r = 0; r < roots.length; r++) {
            if (seen[roots[r]]) continue;
            seen[roots[r]] = true;
            _nimbusExportScan(new Folder(roots[r]), 0, presets);
        }
    }
    // Offline media used by the sequence, each source listed once.
    var offline = [], seenItem = {};
    var kinds = ["video", "audio"];
    for (var k = 0; k < kinds.length; k++) {
        var tracks = kinds[k] === "video" ? seq.videoTracks : seq.audioTracks;
        for (var t = 0; t < tracks.numTracks; t++) {
            var clips = tracks[t].clips;
            for (var i = 0; i < clips.numItems; i++) {
                var c = clips[i];
                var item = _nimbusTry(function () { return c.projectItem; }, null);
                if (!item) continue;
                var isOff = !!_nimbusTry(function () { return item.isOffline(); }, false);
                if (!isOff) continue;
                var key = String(_nimbusTry(function () { return item.nodeId; }, "")) + "|" + String(c.name);
                if (seenItem[key]) continue;
                seenItem[key] = true;
                offline.push({ kind: kinds[k], track: t, clip: i, name: String(c.name),
                    path: String(_nimbusTry(function () { return item.getMediaPath(); }, "")) });
            }
        }
    }
    var enc = _nimbusTry(function () { return app.encoder; }, null);
    var names = _nimbusTry(function () {
        var list = [];
        for (var q = 0; q < app.project.sequences.numSequences; q++) list.push(String(app.project.sequences[q].name));
        return list;
    }, []);
    return _ok({
        project: String(_nimbusTry(function () { return app.project.name; }, "")).replace(/\.prproj$/i, ""),
        sequenceNames: names,
        sequence: { name: String(seq.name), id: String(_nimbusTry(function () { return seq.sequenceID; }, "")) },
        version: String(_nimbusTry(function () { return app.version; }, "")),
        os: _nimbusExportIsWin() ? "win" : "mac",
        direct: typeof seq.exportAsMediaDirect === "function",
        ame: !!(enc && typeof enc.encodeSequence === "function" && typeof enc.startBatch === "function"),
        presets: presets, offline: offline
    });
}

// ---- nimbusExportRun: one export, verified by looking at the file

// specJson: {mode: "direct"|"ame", outputPath, presetPath, range: "all"|"inout"|"workarea", removeOnDone}
function nimbusExportRun(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid export request: " + e.message); }
    if (!app.project) return _err("No project is open");
    var seq = _nimbusExportSeq(spec.sequenceID);
    if (!seq) return _err(spec.sequenceID ? "Sequence not found: " + spec.sequenceID : "No active sequence");
    if (!spec.outputPath) return _err("outputPath is required");
    if (!spec.presetPath) return _err("presetPath is required");
    var preset = new File(String(spec.presetPath));
    if (!preset.exists) return _err("Export preset not found: " + spec.presetPath);
    var out = new File(String(spec.outputPath));
    var dir = out.parent;
    if (dir && !dir.exists) { try { dir.create(); } catch (e2) {} }
    if (dir && !dir.exists) return _err("Cannot create the output folder: " + dir.fsName);
    var area = spec.range === "inout" ? 1 : (spec.range === "workarea" ? 2 : 0);

    if (spec.mode === "ame") {
        var enc = _nimbusTry(function () { return app.encoder; }, null);
        if (!enc || typeof enc.encodeSequence !== "function") return _err("Adobe Media Encoder export is not available in this Premiere version");
        var launched = enc.launchEncoder();
        if (launched !== undefined && launched !== 0 && launched !== true) return _err("Could not launch Adobe Media Encoder (status " + launched + ")");
        var job = enc.encodeSequence(seq, out.fsName, preset.fsName, area, spec.removeOnDone ? 1 : 0);
        job = (typeof job === "string") ? job.replace(/^\s+|\s+$/g, "") : "";
        if (!job || job === "0") return _err("Adobe Media Encoder did not accept the job (no job ID returned)");
        var started = enc.startBatch();
        if (started !== undefined && started !== 0 && started !== true)
            return _err("Job " + job + " was queued but the Media Encoder queue did not start (status " + started + ")");
        return _ok({ status: "queued_in_ame", jobID: job, outputPath: String(out.fsName), range: spec.range || "all" });
    }

    if (typeof seq.exportAsMediaDirect !== "function") return _err("Direct export is not available in this Premiere version: use Media Encoder");
    // A deliverable copy is not the sequence on screen: bring it up first (UNVERIFIED that exportAsMediaDirect needs it; harmless when not).
    if (spec.sequenceID) {
        var cur = app.project.activeSequence;
        if (!cur || String(cur.sequenceID || "") !== String(spec.sequenceID)) _nimbusTry(function () { return _mcpActivateSequenceAndVerify(seq); }, null);
    }
    var started2 = (new Date()).getTime();
    var raw;
    try { raw = seq.exportAsMediaDirect(out.fsName, preset.fsName, area); }
    catch (e3) { return _err("Premiere refused the export: " + e3.message); }
    var secs = Math.round(((new Date()).getTime() - started2) / 100) / 10;
    var size = _nimbusExportSize(out.fsName);
    if (size <= 0)
        return _err("Export finished without writing " + out.fsName + " (Premiere said " + String(raw) + ")");
    return _ok({ status: "export_complete", outputPath: String(out.fsName), bytes: size, seconds: secs, verified: true,
        range: spec.range || "all", raw: String(raw) });
}

// ---- nimbusExportFrame: a still from the playhead (or a given time); the playhead goes back where it was

// specJson: {outputPath, format: "png"|"jpg", seconds: number|null}
function nimbusExportFrame(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid frame request: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    if (!spec.outputPath) return _err("outputPath is required");
    var fmt = String(spec.format || "png").toLowerCase() === "jpg" ? "jpg" : "png";
    var wantPath = String(spec.outputPath);
    var canJpg = typeof seq.exportFrameJPEG === "function";
    // Without a JPEG exporter the QE fallback only writes PNG data: name the file honestly.
    if (fmt === "jpg" && !canJpg) { wantPath = wantPath.replace(/\.jpe?g$/i, ".png"); fmt = "png"; }
    var out = new File(wantPath);
    var dir = out.parent;
    if (dir && !dir.exists) { try { dir.create(); } catch (e2) {} }
    var home = seq.getPlayerPosition();
    var moved = false;
    var at = _nimbusSecs(home);
    if (spec.seconds !== null && spec.seconds !== undefined && !isNaN(Number(spec.seconds))) {
        var t = new Time();
        t.seconds = Number(spec.seconds);
        try { seq.setPlayerPosition(t.ticks); moved = true; at = Number(spec.seconds); } catch (e3) { return _err("Could not move the playhead: " + e3.message); }
    }
    var method = "";
    var fail = "";
    try {
        var pos = seq.getPlayerPosition();
        if (fmt === "png" && typeof seq.exportFramePNG === "function") { seq.exportFramePNG(pos, out.fsName); method = "sequence"; }
        else if (fmt === "jpg" && typeof seq.exportFrameJPEG === "function") { seq.exportFrameJPEG(pos, out.fsName); method = "sequence"; }
        else {
            // Older builds only have the frame export in the QE DOM (PNG, whatever the extension says).
            app.enableQE();
            var qs = qe.project.getActiveSequence();
            if (!qs) fail = "no frame export method available";
            else { qs.exportFramePNG(pos.ticks, out.fsName); method = "qe"; }
        }
    } catch (e4) { fail = e4.message; }
    if (moved) { try { seq.setPlayerPosition(home.ticks); } catch (e5) {} }
    if (fail) return _err("Frame export failed: " + fail);
    var size = _nimbusExportSize(out.fsName);
    if (size <= 0) return _err("Premiere did not write the frame to " + out.fsName);
    return _ok({ outputPath: String(out.fsName), bytes: size, seconds: at, method: method, verified: true, playheadRestored: moved, format: fmt });
}

// ---- nimbusExportBatch: queue N jobs in Adobe Media Encoder, then start the queue ONCE

// specJson: {jobs: [{sequenceID, outputPath, presetPath, range: "all"|"inout"|"workarea", removeOnDone}], startBatch: true}
// Each job names its own sequence (a deliverable copy is not the active one). A job that cannot be queued is reported
// in failed[] and the rest still go; app.encoder.startBatch() runs once after the last queue call, only when at least
// one job was accepted. Returns {queued: [{index, jobID, outputPath}], failed: [{index, error}], started, startStatus}.
function nimbusExportBatch(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid batch request: " + e.message); }
    if (!app.project) return _err("No project is open");
    var jobs = spec.jobs || [];
    if (!jobs.length) return _err("No jobs to queue");
    var enc = _nimbusTry(function () { return app.encoder; }, null);
    if (!enc || typeof enc.encodeSequence !== "function" || typeof enc.startBatch !== "function")
        return _err("Adobe Media Encoder export is not available in this Premiere version");
    var launched = enc.launchEncoder();
    if (launched !== undefined && launched !== 0 && launched !== true) return _err("Could not launch Adobe Media Encoder (status " + launched + ")");
    var queued = [], failed = [];
    for (var i = 0; i < jobs.length; i++) {
        var j = jobs[i];
        var seq = _nimbusExportSeq(j.sequenceID);
        if (!seq) { failed.push({ index: i, error: "sequence not found" }); continue; }
        var preset = new File(String(j.presetPath || ""));
        if (!preset.exists) { failed.push({ index: i, error: "preset not found: " + j.presetPath }); continue; }
        var out = new File(String(j.outputPath || ""));
        var dir = out.parent;
        if (dir && !dir.exists) { try { dir.create(); } catch (e2) {} }
        if (dir && !dir.exists) { failed.push({ index: i, error: "cannot create " + dir.fsName }); continue; }
        var area = j.range === "inout" ? 1 : (j.range === "workarea" ? 2 : 0);
        var id;
        try { id = enc.encodeSequence(seq, out.fsName, preset.fsName, area, j.removeOnDone ? 1 : 0); }
        catch (e3) { failed.push({ index: i, error: "Media Encoder refused the job: " + e3.message }); continue; }
        id = (typeof id === "string") ? id.replace(/^\s+|\s+$/g, "") : "";
        if (!id || id === "0") { failed.push({ index: i, error: "Media Encoder did not accept the job (no job ID returned)" }); continue; }
        queued.push({ index: i, jobID: id, outputPath: String(out.fsName) });
    }
    var started = false, status = null;
    if (queued.length && spec.startBatch !== false) {
        status = enc.startBatch();
        started = (status === undefined || status === 0 || status === true);
    }
    return _ok({ queued: queued, failed: failed, started: started, startStatus: status === undefined ? null : status });
}
