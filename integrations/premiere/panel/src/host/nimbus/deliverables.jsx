// Nimbus deliverables skill (editing/deliverables.py): a properly sized, reframed copy of the active sequence for one
// platform shape (9:16, 1:1, 4:5 ...), an .epr rewrite helper for hosts Python cannot read files from, and a capability
// probe. ES3 ExtendScript (no let/const/arrows). Relies on premiere.jsx helpers (_ok, _err, _mcp* sequence helpers,
// _findProperty, _setComponentParamAndVerify) and 00_core.jsx (_nimbusTry, _nimbusSecs).
// Every call marked UNVERIFIED is something the Adobe docs do not show a working example of: the result is always read
// back, and nimbusDeliverableProbe reports what this Premiere version really has.

function _nimbusDlvSeqById(sequenceID) {
    if (!app.project) return null;
    var want = String(sequenceID || "");
    if (!want) return app.project.activeSequence;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        if (String(s.sequenceID || "") === want) return s;
    }
    return null;
}

function _nimbusDlvSpec(seq) {
    var st = _nimbusTry(function () { return seq.getSettings(); }, null);
    var w = st ? parseInt(st.videoFrameWidth, 10) || 0 : 0;
    var h = st ? parseInt(st.videoFrameHeight, 10) || 0 : 0;
    if (!w) w = parseInt(_nimbusTry(function () { return seq.frameSizeHorizontal; }, 0), 10) || 0;
    if (!h) h = parseInt(_nimbusTry(function () { return seq.frameSizeVertical; }, 0), 10) || 0;
    return { width: w, height: h };
}

// Source picture size (pixel aspect applied) from the project item's metadata, or null (same pattern as reframe.jsx).
function _nimbusDlvSourceSize(clip) {
    var item = _nimbusTry(function () { return clip.projectItem; }, null);
    if (!item) return null;
    var info = String(_nimbusTry(function () { return item.getMediaColumnData("Column.Intrinsic.VideoInfo"); }, ""));
    var m = info.match(/(\d{2,5})\s*x\s*(\d{2,5})(?:\s*\(([\d.]+)\))?/);
    if (!m) {
        var meta = String(_nimbusTry(function () { return item.getProjectMetadata(); }, ""));
        m = meta.match(/Column\.Intrinsic\.VideoInfo[^>]*>\s*(\d{2,5})\s*x\s*(\d{2,5})(?:\s*\(([\d.]+)\))?/);
    }
    if (!m) return null;
    var par = m[3] ? Number(m[3]) : 1;
    if (!(par > 0)) par = 1;
    return { w: Number(m[1]) * par, h: Number(m[2]) };
}

function _nimbusDlvMotion(clip) {
    try {
        for (var i = 0; i < clip.components.numItems; i++) {
            var c = clip.components[i];
            if (String(c.displayName) === "Motion" || String(c.matchName) === "AE.ADBE Motion") return c;
        }
        if (clip.components.numItems > 0) return clip.components[0];
    } catch (e) {}
    return null;
}

// Multiply the Scale of every video clip of seq by factor (fill: max(W/oldW, H/oldH), fit: min). Relative on purpose: it
// keeps a clip's own zoom and position, and it is right whether or not the clip was "Set to frame size" when it was
// placed (Premiere keeps a clip's Scale value when the sequence frame changes). Position is normalised and untouched.
// Animated Scale is left alone and listed. Every value is read back; a clip that did not take is listed in failed[].
function _nimbusDlvScaleClips(seq, factor) {
    var done = 0, failed = [], skipped = 0;
    for (var t = 0; t < seq.videoTracks.numTracks; t++) {
        for (var c = 0; c < seq.videoTracks[t].clips.numItems; c++) {
            var clip = seq.videoTracks[t].clips[c];
            var label = "V" + (t + 1) + ":" + c;
            var motion = _nimbusDlvMotion(clip);
            var sc = motion ? _findProperty(motion, "Scale") : null;
            if (!sc) {
                // No Motion/Scale: only a clip with a picture behind it counts as a failure (graphics, adjustment layers do not).
                if (_nimbusDlvSourceSize(clip)) failed.push(label + " no Scale"); else skipped++;
                continue;
            }
            if (_nimbusTry(function () { return sc.isTimeVarying(); }, false)) { failed.push(label + " scale is animated, left as it was"); continue; }
            var uni = _findProperty(motion, "Uniform Scale");
            if (uni && _nimbusTry(function () { return uni.getValue(); }, true) === false) { try { uni.setValue(true, true); } catch (eu) {} }
            var old = Number(_nimbusTry(function () { return sc.getValue(); }, 100)) || 100;
            var w = _setComponentParamAndVerify(sc, Math.min(10000, old * factor));
            if (w.error) { failed.push(label + " " + w.error); continue; }
            done++;
        }
    }
    return { done: done, failed: failed, skipped: skipped };
}

function _nimbusDlvFindNew(before) {
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        var id = String(s.sequenceID || "");
        if (id && !before[id]) return s;
    }
    return null;
}

// ratio "9:16" ("num:den"); mode "auto" | "fill" | "fit"; name the copy's name; width/height the exact frame size;
// sequenceID the source (default active); motionPreset for auto reframe ("default"|"slower"|"faster");
// inSeconds/outSeconds optional: put the same in/out marks on the copy. The source stays the active sequence.
// Returns {id, name, width, height, method, scaled, failed, verified, sourceId, problems}.
function nimbusDeliverableSequence(ratio, mode, name, width, height, sequenceID, motionPreset, inSeconds, outSeconds) {
    if (!app.project) return _err("No project is open");
    var src = _nimbusDlvSeqById(sequenceID);
    if (!src) return _err("Sequence not found");
    var srcID = String(src.sequenceID || "");
    var parts = String(ratio || "").split(":");
    var num = parseInt(parts[0], 10), den = parseInt(parts[1], 10);
    var W = parseInt(width, 10), H = parseInt(height, 10);
    if (!(num > 0 && den > 0)) return _err("ratio must look like 9:16");
    if (!(W > 0 && H > 0)) { W = 0; H = 0; }
    mode = String(mode || "auto");
    name = String(name || (String(src.name || "Sequence") + " " + num + "x" + den));
    var before = _mcpCaptureSequenceIds();
    var count0 = app.project.sequences.numSequences;
    var copy = null, method = "", problems = [], undo = 0;

    if (mode === "auto" && typeof src.autoReframeSequence === "function") {
        // autoReframeSequence(numerator, denominator, motionPreset, newName, useNestedSequences): from the Adobe
        // ExtendScript reference; whether it returns the new Sequence or only a status is UNVERIFIED, so look it up.
        var res = null;
        try { res = src.autoReframeSequence(num, den, String(motionPreset || "default"), name, false); }
        catch (ea) { problems.push("auto reframe refused: " + (ea.message || ea)); }
        if (res && typeof res === "object" && res.sequenceID) copy = res;
        if (!copy) copy = _nimbusDlvFindNew(before);
        if (copy) { method = "auto"; undo++; }
        else if (!problems.length) problems.push("auto reframe made no new sequence");
    }

    if (!copy) {
        // clone() duplicates the active/selected sequence in the project; the copy is the id that was not there before.
        var res2;
        try { res2 = src.clone(); } catch (e) { return _err("Premiere could not duplicate the sequence: " + (e.message || e)); }
        if (res2 === false) return _err("Premiere refused to duplicate the sequence");
        copy = _nimbusDlvFindNew(before);
        if (!copy || String(copy.sequenceID || "") === srcID || app.project.sequences.numSequences !== count0 + 1)
            return _err("Clone did not add exactly one sequence; inspect the project before retrying");
        method = (mode === "fit") ? "fit" : "fill";
        undo++;
    }

    if (String(copy.name || "") !== name) {
        try { copy.name = name; } catch (e2) {}
        if (String(copy.name || "") !== name) problems.push("name not applied");
    }

    var spec = _nimbusDlvSpec(copy);
    var oldSpec = spec;
    if (W > 0 && (spec.width !== W || spec.height !== H)) {
        // Frame size: getSettings()/setSettings() with videoFrameWidth/Height (UNVERIFIED on every build), read back.
        var cfg = _mcpConfigureAndVerifySequence(copy, { width: W, height: H });
        spec = _nimbusDlvSpec(copy);
        if (spec.width !== W || spec.height !== H) {
            _mcpDeleteSequenceQuietly(copy);
            return _err("Could not set the copy to " + W + "x" + H + " (Premiere says " + spec.width + "x" + spec.height + ")" +
                (cfg && cfg.error ? ": " + cfg.error : ""));
        }
        undo++;
        if (method === "auto") problems.push("auto reframe made " + oldSpec.width + "x" + oldSpec.height + ", resized to " + W + "x" + H + ": framing was not rescaled, check it");
    }

    var scaled = null;
    if (method === "fill" || method === "fit") {
        var fx = spec.width / (oldSpec.width || spec.width), fy = spec.height / (oldSpec.height || spec.height);
        scaled = _nimbusDlvScaleClips(copy, method === "fit" ? Math.min(fx, fy) : Math.max(fx, fy));
        undo += scaled.done;
        if (scaled.failed.length) problems.push(scaled.failed.length + " clip(s) not rescaled");
    }

    if (inSeconds !== undefined && inSeconds !== null && outSeconds !== undefined && outSeconds !== null &&
            Number(outSeconds) > Number(inSeconds)) {
        try { copy.setInPoint(Number(inSeconds)); copy.setOutPoint(Number(outSeconds)); } catch (e3) { problems.push("in/out marks not copied"); }
        var gotIn = _nimbusSecs(_nimbusTry(function () { return copy.getInPointAsTime(); }, 0));
        var gotOut = _nimbusSecs(_nimbusTry(function () { return copy.getOutPointAsTime(); }, 0));
        if (Math.abs(gotIn - Number(inSeconds)) > 0.05 || Math.abs(gotOut - Number(outSeconds)) > 0.05) problems.push("in/out marks not copied");
    }

    // The source stays the one the editor is looking at (best effort; export addresses sequences by id anyway).
    var active = app.project.activeSequence;
    if (active && String(active.sequenceID || "") !== srcID) {
        var back = _mcpActivateSequenceAndVerify(src);
        if (back.error) problems.push(back.error);
    }
    return _ok({ id: String(copy.sequenceID || ""), name: String(copy.name || ""), sourceId: srcID,
        width: spec.width, height: spec.height, method: method,
        scaled: scaled ? scaled.done : 0, failed: scaled ? scaled.failed : [], problems: problems, undoSteps: undo,
        verified: spec.width === (W || spec.width) && spec.height === (H || spec.height) && (!scaled || scaled.failed.length === 0) });
}

// Delete a sequence this skill made (smoke test clean-up). Never touches media files.
function nimbusDeliverableDelete(sequenceID) {
    var seq = _nimbusDlvSeqById(sequenceID);
    if (!sequenceID || !seq) return _err("Sequence not found");
    return _ok({ deleted: _mcpDeleteSequenceQuietly(seq) });
}

// ---- .epr rewrite on the host (used when Python cannot read the preset file itself, e.g. the editor runs on another machine)
// The .epr is XML. Parameters appear as <ParamIdentifier>ADBEVideoWidth</ParamIdentifier> ... <ParamValue>1920</ParamValue>
// or as <ADBEVideoWidth>1920</ADBEVideoWidth> (UNVERIFIED which form this Premiere writes: both are rewritten).

function _nimbusDlvEprSet(text, ident, value, mapFn) {
    var hit = 0, old = null;
    var rx1 = new RegExp("(<ParamIdentifier>\\s*" + ident + "\\s*</ParamIdentifier>(?:(?!<ParamIdentifier>)[\\s\\S])*?<ParamValue>)([^<]*)(</ParamValue>)");
    var rx2 = new RegExp("(<" + ident + ">)([^<]*)(</" + ident + ">)");
    var fn = function (all, a, v, b) { hit++; if (old === null) old = v; return a + (mapFn ? mapFn(v) : String(value)) + b; };
    var out = text.replace(rx1, fn);
    if (!hit) out = out.replace(rx2, fn);
    return { text: out, hit: hit, old: old };
}

// specJson: {width, height, bitrateScale (optional)}; writes outputPath. Returns {rewritten:[...], bytes, verified}.
function nimbusDeliverableEpr(templatePath, outputPath, specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Bad .epr request: " + e.message); }
    var tpl = new File(String(templatePath));
    if (!tpl.exists) return _err("Template preset not found: " + templatePath);
    tpl.encoding = "UTF-8";
    if (!tpl.open("r")) return _err("Cannot read " + templatePath);
    var text = tpl.read();
    tpl.close();
    var done = [], gotW = false, gotH = false;
    var r = _nimbusDlvEprSet(text, "ADBEVideoWidth", spec.width); text = r.text; if (r.hit) { done.push("width"); gotW = true; }
    r = _nimbusDlvEprSet(text, "ADBEVideoHeight", spec.height); text = r.text; if (r.hit) { done.push("height"); gotH = true; }
    if (spec.bitrateScale && Number(spec.bitrateScale) > 0) {
        var k = Number(spec.bitrateScale);
        var scale = function (v) { var n = Number(v); return isNaN(n) ? v : String(Math.round(n * k * 1000) / 1000); };
        var names = ["ADBEVideoTargetBitrate", "ADBEVideoMaxBitrate", "ADBEVideoBitrate"];
        for (var i = 0; i < names.length; i++) { r = _nimbusDlvEprSet(text, names[i], 0, scale); text = r.text; if (r.hit) done.push(names[i]); }
    }
    if (!gotW || !gotH) return _err("This preset has no width/height fields Nimbus can rewrite");
    var out = new File(String(outputPath));
    var dir = out.parent;
    if (dir && !dir.exists) { try { dir.create(); } catch (e2) {} }
    out.encoding = "UTF-8";
    if (!out.open("w")) return _err("Cannot write " + outputPath);
    out.write(text);
    out.close();
    return _ok({ outputPath: String(out.fsName), rewritten: done, bytes: Number(_nimbusTry(function () { return out.length; }, 0)),
        verified: out.exists && out.length > 0 });
}

// ---- capability probe: what this Premiere/AME really offers for deliverables (nothing is changed)

function nimbusDeliverableProbe() {
    if (!app.project) return _err("No project is open");
    var seq = app.project.activeSequence;
    var enc = _nimbusTry(function () { return app.encoder; }, null);
    var settings = seq ? _nimbusTry(function () { return seq.getSettings(); }, null) : null;
    var queueReaders = [];
    var cand = ["getJobs", "getEncoderJobs", "getQueue", "listJobs"];
    for (var i = 0; enc && i < cand.length; i++) if (typeof enc[cand[i]] === "function") queueReaders.push(cand[i]);
    return _ok({
        version: String(_nimbusTry(function () { return app.version; }, "")),
        hasSequence: !!seq,
        clone: !!seq && typeof seq.clone === "function",
        getSettings: !!settings,
        setSettings: !!seq && typeof seq.setSettings === "function",
        settingsWidthField: !!settings && settings.videoFrameWidth !== undefined,
        autoReframeSequence: !!seq && typeof seq.autoReframeSequence === "function",
        encoder: !!enc,
        encodeSequence: !!enc && typeof enc.encodeSequence === "function",
        startBatch: !!enc && typeof enc.startBatch === "function",
        launchEncoder: !!enc && typeof enc.launchEncoder === "function",
        exportAsMediaDirect: !!seq && typeof seq.exportAsMediaDirect === "function",
        queueReaders: queueReaders
    });
}
