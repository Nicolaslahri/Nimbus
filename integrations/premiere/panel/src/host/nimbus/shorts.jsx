// Nimbus shorts skill (editing/shorts.py): turn time ranges of the open sequence into separate vertical sequences.
// ES3 ExtendScript (no let/const/arrows). Needs _ok/_err/_secondsToTime/_findProperty/_mcp* helpers from premiere.jsx
// and _nimbusTry/_nimbusSecs from 00_core.jsx. Everything that changes something reads the result back.
// Recipe per short: set in/out on the source, createSubsequence (copies that range, all tracks), restore in/out,
// rename, resize the frame, scale every picture clip to fill the new frame (optionally shifted to follow the speaker).

var NIMBUS_SHORTS_TICKS = 254016000000;

function _shortsSeqById(id) {
    if (!app.project) return null;
    var want = String(id || "");
    if (!want) return app.project.activeSequence;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        if (String(s.sequenceID || "") === want) return s;
    }
    return null;
}

function _shortsSeqIndex(seq) {
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        if (String(app.project.sequences[i].sequenceID || "") === String(seq.sequenceID || "")) return i;
    }
    return -1;
}

// A name no other sequence in the project has: "X", "X 2", "X 3" ...
function _shortsUniqueName(base) {
    var taken = {}, i;
    for (i = 0; i < app.project.sequences.numSequences; i++) taken[String(app.project.sequences[i].name || "")] = true;
    if (!taken[base]) return base;
    var n = 2;
    while (taken[base + " " + n]) n++;
    return base + " " + n;
}

function _shortsSeqSeconds(seq) {
    return _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0));
}

// Picture size of the clip's source from project metadata, or null (titles, graphics, adjustment layers).
function _shortsMediaSize(clip) {
    var item = _nimbusTry(function () { return clip.projectItem; }, null);
    if (!item) return null;
    var info = String(_nimbusTry(function () { return item.getMediaColumnData("Column.Intrinsic.VideoInfo"); }, ""));
    var m = info.match(/(\d{2,5})\s*x\s*(\d{2,5})(?:\s*\(([\d.]+)\))?/);
    if (!m) return null;
    var par = m[3] ? (parseFloat(m[3]) || 1) : 1;
    return { w: parseInt(m[1], 10) * par, h: parseInt(m[2], 10) };
}

// True for clips that carry a picture we should fill the frame with: real media or a nested sequence.
function _shortsIsPicture(clip) {
    var item = _nimbusTry(function () { return clip.projectItem; }, null);
    if (!item) return false;
    var path = String(_nimbusTry(function () { return item.getMediaPath(); }, ""));
    if (path !== "") return true;
    return !!_nimbusTry(function () { return item.isSequence(); }, false);
}

function _shortsFindMotion(clip) {
    for (var i = 0; i < clip.components.numItems; i++) {
        var c = clip.components[i];
        if (String(c.displayName || "") === "Motion") return c;
    }
    return clip.components.numItems ? clip.components[0] : null;
}

// Where the clip's centre must sit (in frame pixels) so the speaker at focus (0..1 across the picture) is centred,
// kept inside the picture so no black edge shows. Mirrored in editing/shorts.py focus_center().
function _shortsFocusCenter(frameW, shownW, focus) {
    var c = frameW / 2 - (focus - 0.5) * shownW;
    if (shownW > frameW) {
        var lo = frameW - shownW / 2, hi = shownW / 2;
        if (c < lo) c = lo;
        if (c > hi) c = hi;
    } else {
        c = frameW / 2;
    }
    return c;
}

// focus 0..1 across the picture; 0 is a real value (far left), so only a missing or bad one means centre.
function _shortsFocus(v) {
    var f = Number(v);
    if (v === undefined || v === null || v === "" || isNaN(f)) return 0.5;
    return f < 0 ? 0 : (f > 1 ? 1 : f);
}

// Resize the frame of sub to W x H and scale every picture clip to fill it. oldW/oldH: the frame the clips were laid out in.
function _shortsReshape(sub, W, H, oldW, oldH, focus) {
    var out = { scaled: 0, skipped: 0, problems: [], undoSteps: 0 };
    var cfg = _mcpConfigureAndVerifySequence(sub, { width: W, height: H });
    var spec = _mcpActualSequenceSpec(sub);
    if (cfg.error || spec.width !== W || spec.height !== H) {
        out.error = "could not set the frame to " + W + "x" + H + (cfg.error ? ": " + cfg.error : "");
        return out;
    }
    out.undoSteps += 1;
    var factor = Math.max(W / oldW, H / oldH);
    var t, c;
    for (t = 0; t < sub.videoTracks.numTracks; t++) {
        for (c = 0; c < sub.videoTracks[t].clips.numItems; c++) {
            var clip = sub.videoTracks[t].clips[c];
            var label = "V" + (t + 1) + " " + String(_nimbusTry(function () { return clip.name; }, "clip"));
            if (!_shortsIsPicture(clip)) { out.skipped++; continue; }
            var motion = _shortsFindMotion(clip);
            var scale = motion ? _findProperty(motion, "Scale") : null;
            var pos = motion ? _findProperty(motion, "Position") : null;
            if (!scale) { out.problems.push(label + ": no Scale control"); continue; }
            if (_nimbusTry(function () { return scale.isTimeVarying(); }, false)) {
                out.problems.push(label + ": scale is animated, left as it was");
                continue;
            }
            var uni = _findProperty(motion, "Uniform Scale");
            if (uni && _nimbusTry(function () { return uni.getValue(); }, true) === false) { try { uni.setValue(true, true); } catch (eu) {} }
            var old = Number(_nimbusTry(function () { return scale.getValue(); }, 100)) || 100;
            var target = Math.min(10000, old * factor);
            var w = _setComponentParamAndVerify(scale, target);
            if (w.error) { out.problems.push(label + ": " + w.error); continue; }
            out.undoSteps += 1;
            out.scaled++;
            if (pos && Math.abs(focus - 0.5) > 0.01) {
                var size = _shortsMediaSize(clip);
                var shown = size ? size.w * target / 100 : oldW * factor;
                var cur = _nimbusTry(function () { return pos.getValue(); }, null);
                var y = cur && cur.length > 1 ? Number(cur[1]) : 0.5;
                var px = _shortsFocusCenter(W, shown, focus);
                var wp = _setComponentParamAndVerify(pos, [px / W, y]);
                if (wp.error) out.problems.push(label + ": could not shift to the speaker: " + wp.error); else out.undoSteps += 1;
            }
        }
    }
    return out;
}

// Make one short. spec: {start, end, name, width, height, focus, sourceId, activate}
//   width/height 0 keeps the source frame size (the copy is then ready for Auto Reframe).
function nimbusShortsMake(specJson) {
    if (!app.project) return _err("No project is open");
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e0) { return _err("Bad request: " + e0.message); }
    var seq = _shortsSeqById(spec.sourceId);
    if (!seq) return _err("The source sequence is not open any more");
    if (typeof seq.createSubsequence !== "function") return _err("This Premiere version cannot copy a range by script (no createSubsequence)");
    var start = Number(spec.start), end = Number(spec.end);
    if (!(end > start) || start < 0) return _err("The range " + start + " to " + end + " is not valid");
    var seqEnd = _shortsSeqSeconds(seq);
    if (seqEnd > 0 && start >= seqEnd) return _err("The range starts after the end of the sequence");
    if (seqEnd > 0 && end > seqEnd + 0.001) end = seqEnd;
    var srcID = String(seq.sequenceID || "");
    var srcSpec = _mcpActualSequenceSpec(seq);
    var oldIn = _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, 0));
    var oldOut = _nimbusSecs(_nimbusTry(function () { return seq.getOutPointAsTime(); }, 0));
    var before = _mcpCaptureSequenceIds();
    var sub = null, problems = [], error = "";
    try {
        seq.setInPoint(start);
        seq.setOutPoint(end);
        sub = seq.createSubsequence(true);
    } catch (e1) { error = e1.message || String(e1); }
    // Always put the source's in/out back, whatever happened.
    var restored = true;
    try { seq.setInPoint(oldIn); seq.setOutPoint(oldOut > oldIn ? oldOut : seqEnd); } catch (e2) { restored = false; }
    if (!restored) problems.push("could not restore the in and out points of the source");
    if (!sub || String(sub.sequenceID || "") === srcID) sub = _mcpFindNewSequence(before);
    if (error && !sub) return _err("Premiere could not copy the range: " + error);
    if (!sub || String(sub.sequenceID || "") === srcID) return _err("Premiere did not create the copy");
    var subID = String(sub.sequenceID || "");

    var name = _shortsUniqueName(String(spec.name || "Short"));
    // The copy is named by Premiere "<name> Copy"-style; ours must differ from every other sequence, not from itself.
    try { sub.name = name; } catch (e3) { problems.push("rename refused"); }
    if (String(sub.name || "") !== name) problems.push("name not applied");

    var got = _shortsSeqSeconds(sub);
    var fps = _nimbusTry(function () { return NIMBUS_SHORTS_TICKS / Number(sub.timebase); }, 30) || 30;
    var want = end - start;
    if (!(got > 0) || Math.abs(got - want) > 2 / fps + 0.05) {
        // A wrong-length copy is worse than none: remove the one we just made.
        _mcpDeleteSequenceQuietly(sub);
        _mcpActivateSequenceAndVerify(seq);
        return _err("The copy came out " + got + " s long, expected " + want + " s; removed it");
    }

    var W = parseInt(spec.width, 10) || 0, H = parseInt(spec.height, 10) || 0;
    var res = { scaled: 0, skipped: 0, problems: [], undoSteps: 0 };
    if (W > 0 && H > 0) {
        res = _shortsReshape(sub, W, H, srcSpec.width || 1920, srcSpec.height || 1080, _shortsFocus(spec.focus));
        if (res.error) {
            _mcpDeleteSequenceQuietly(sub);
            _mcpActivateSequenceAndVerify(seq);
            return _err(res.error + "; removed the copy");
        }
        for (var i = 0; i < res.problems.length; i++) problems.push(res.problems[i]);
    }
    var fin = _mcpActualSequenceSpec(sub);
    // Come back to the sequence the user was in.
    var back = _mcpActivateSequenceAndVerify(seq);
    if (back.error) problems.push(back.error);
    if (spec.activate === true) {
        var opened = _mcpActivateSequenceAndVerify(sub);
        if (opened.error) problems.push(opened.error);
    }
    var pictures = res.scaled + res.skipped;
    return _ok({ id: subID, name: String(sub.name || ""), index: _shortsSeqIndex(sub), width: fin.width, height: fin.height,
        seconds: got, start: start, end: end, scaled: res.scaled, skipped: res.skipped, pictures: pictures,
        undoSteps: 1 + res.undoSteps, problems: problems, restoredInOut: restored,
        verified: String(sub.name || "") === name && (W <= 0 || (fin.width === W && fin.height === H)) && !!restored });
}

// Resize an existing copy to W x H and fill the frame (used after Auto Reframe was not available).
function nimbusShortsReshape(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e0) { return _err("Bad request: " + e0.message); }
    var sub = _shortsSeqById(spec.id);
    if (!sub || !spec.id) return _err("Sequence not found");
    var src = _shortsSeqById(spec.sourceId);
    var srcSpec = src ? _mcpActualSequenceSpec(src) : _mcpActualSequenceSpec(sub);
    var res = _shortsReshape(sub, parseInt(spec.width, 10), parseInt(spec.height, 10), srcSpec.width || 1920, srcSpec.height || 1080, _shortsFocus(spec.focus));
    if (res.error) return _err(res.error);
    var fin = _mcpActualSequenceSpec(sub);
    return _ok({ id: String(sub.sequenceID || ""), name: String(sub.name || ""), width: fin.width, height: fin.height,
        scaled: res.scaled, skipped: res.skipped, undoSteps: res.undoSteps, problems: res.problems, verified: res.problems.length === 0 });
}

// Open (activate) a sequence in the timeline and verify.
function nimbusShortsOpen(id) {
    var seq = _shortsSeqById(id);
    if (!seq || !id) return _err("Sequence not found");
    var r = _mcpActivateSequenceAndVerify(seq);
    if (r.error) return _err(r.error);
    return _ok({ id: r.data.sequenceID, name: r.data.name, verified: true });
}

// Rename a sequence by id, verified.
function nimbusShortsRename(id, newName) {
    var seq = _shortsSeqById(id);
    if (!seq || !id) return _err("Sequence not found");
    var name = _shortsUniqueName(String(newName || ""));
    if (!newName) return _err("A name is required");
    try { seq.name = name; } catch (e) { return _err("Premiere refused the name: " + e.message); }
    return _ok({ id: String(seq.sequenceID || ""), name: String(seq.name || ""), verified: String(seq.name || "") === name });
}

// Delete a temporary copy this skill made. Refuses anything whose name does not carry the temp tag.
function nimbusShortsDeleteTemp(id, tag) {
    var seq = _shortsSeqById(id);
    if (!seq || !id) return _err("Sequence not found");
    if (!tag || String(seq.name || "").split(String(tag)).length < 2) return _err("Not a temporary short; left alone");
    var active = app.project.activeSequence;
    var activeID = active ? String(active.sequenceID || "") : "";
    var ok = _mcpDeleteSequenceQuietly(seq);
    if (!ok) return _err("Premiere would not delete the temporary copy");
    return _ok({ deleted: true, activeID: activeID, verified: true });
}

// Range markers (markers with a length) on the active sequence: the editor's own picks.
function nimbusShortsMarkerRanges() {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var rows = [];
    if (seq.markers) {
        var m = _nimbusTry(function () { return seq.markers.getFirstMarker(); }, null);
        while (m) {
            var a = _nimbusSecs(_nimbusTry(function () { return m.start; }, 0));
            var b = _nimbusSecs(_nimbusTry(function () { return m.end; }, 0));
            if (b > a + 0.05) rows.push({ start: a, end: b, name: String(_nimbusTry(function () { return m.name; }, "")),
                comment: String(_nimbusTry(function () { return m.comments; }, "")) });
            m = seq.markers.getNextMarker(m);
        }
    }
    rows.sort(function (x, y) { return x.start - y.start; });
    return _ok({ ranges: rows });
}

// Put finished shorts in the Media Encoder queue. spec: {ids:[sequenceID], presetPath, outputDir, start}
// Queues only; nothing is rendered until Media Encoder runs the queue (start:true presses Start Queue).
function nimbusShortsQueue(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e0) { return _err("Bad request: " + e0.message); }
    if (!app.project) return _err("No project is open");
    if (!app.encoder) return _err("Media Encoder integration is not available");
    var preset = new File(String(spec.presetPath || ""));
    if (!spec.presetPath || !preset.exists) return _err("The export preset was not found: " + String(spec.presetPath || ""));
    var dir = new Folder(String(spec.outputDir || ""));
    if (!spec.outputDir) return _err("An output folder is required");
    if (!dir.exists && !dir.create()) return _err("Could not create the output folder: " + spec.outputDir);
    try { app.encoder.launchEncoder(); } catch (e1) { return _err("Could not start Media Encoder: " + e1.message); }
    var jobs = [], problems = [], i;
    for (i = 0; i < spec.ids.length; i++) {
        var seq = _shortsSeqById(spec.ids[i]);
        if (!seq) { problems.push("sequence " + spec.ids[i] + " not found"); continue; }
        var safe = String(seq.name || "short").replace(/[\\\/:*?"<>|]/g, "-");
        var out = String(spec.outputDir).replace(/[\\\/]+$/, "") + "/" + safe + ".mp4";
        var job = "";
        try { job = app.encoder.encodeSequence(seq, out, String(spec.presetPath), 0, 1); } catch (e2) { problems.push(safe + ": " + e2.message); continue; }
        if (!job) { problems.push(safe + ": Media Encoder gave no job id"); continue; }
        jobs.push({ name: String(seq.name || ""), output: out, job: String(job) });
    }
    var started = false;
    if (spec.start === true && jobs.length) {
        try { app.encoder.startBatch(); started = true; } catch (e3) { problems.push("could not start the queue: " + e3.message); }
    }
    return _ok({ queued: jobs.length, jobs: jobs, started: started, problems: problems, verified: problems.length === 0 && jobs.length === spec.ids.length });
}
