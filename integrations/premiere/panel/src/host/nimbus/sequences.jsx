// Nimbus sequences skill (editing/sequences.py): list, inspect, rename, duplicate, new-from-clips, nest, scale, render.
// ES3 ExtendScript. Relies on premiere.jsx helpers (_ok, _err, _secondsToTime, _mcp* sequence helpers) and 00_core.jsx.
// Every function that changes something reads the result back and returns verified:true/false.

var NIMBUS_TICKS = 254016000000;

function _seqById(sequenceID) {
    if (!app.project) return null;
    var want = String(sequenceID || "");
    if (!want) return app.project.activeSequence;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        if (String(s.sequenceID || "") === want) return s;
    }
    return null;
}

function _seqIndexOf(seq) {
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        if (String(app.project.sequences[i].sequenceID || "") === String(seq.sequenceID || "")) return i;
    }
    return -1;
}

function _seqFps(seq) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return tb > 0 ? Math.round(NIMBUS_TICKS / tb * 1000) / 1000 : 0;
}

function _seqClipCount(tracks) {
    var n = 0;
    for (var t = 0; t < tracks.numTracks; t++) n += tracks[t].clips.numItems;
    return n;
}

// One short row per sequence.
function _seqRow(seq, activeID, index) {
    var spec = _mcpActualSequenceSpec(seq);
    return {
        index: index, id: String(seq.sequenceID || ""), name: String(seq.name || ""),
        width: spec.width, height: spec.height, fps: _seqFps(seq) || Math.round(spec.fps * 1000) / 1000,
        videoTracks: spec.videoTracks, audioTracks: spec.audioTracks,
        videoClips: _nimbusTry(function () { return _seqClipCount(seq.videoTracks); }, 0),
        audioClips: _nimbusTry(function () { return _seqClipCount(seq.audioTracks); }, 0),
        seconds: _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0)),
        active: String(seq.sequenceID || "") === activeID
    };
}

// All sequences of the project, one round trip.
function nimbusSequencesList() {
    if (!app.project) return _err("No project is open");
    var active = app.project.activeSequence;
    var activeID = active ? String(active.sequenceID || "") : "";
    var rows = [];
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        rows.push(_seqRow(app.project.sequences[i], activeID, i));
    }
    return _ok({ sequences: rows, activeID: activeID });
}

// Full report on one sequence (default: the active one).
function nimbusSequencesInfo(sequenceID) {
    if (!app.project) return _err("No project is open");
    var seq = _seqById(sequenceID);
    if (!seq) return _err(sequenceID ? "No sequence with that id" : "No active sequence: open a sequence in the timeline");
    var active = app.project.activeSequence;
    var row = _seqRow(seq, active ? String(active.sequenceID || "") : "", _seqIndexOf(seq));
    var st = _nimbusTry(function () { return seq.getSettings(); }, null);
    var info = row;
    if (st) {
        info.pixelAspect = Number(_nimbusTry(function () { return st.videoPixelAspectRatio; }, 1)) || 1;
        info.fieldType = Number(_nimbusTry(function () { return st.videoFieldType; }, 0));
        info.audioSampleRate = Number(_nimbusTry(function () { return st.audioSampleRate; }, 0));
        info.audioChannels = Number(_nimbusTry(function () { return st.audioChannelCount; }, 0));
        info.displayFormat = Number(_nimbusTry(function () { return st.videoDisplayFormat; }, -1));
        info.maxBitDepth = !!_nimbusTry(function () { return st.maximumBitDepth; }, false);
        info.maxRenderQuality = !!_nimbusTry(function () { return st.maximumRenderQuality; }, false);
        info.linearColor = !!_nimbusTry(function () { return st.compositeLinearColor; }, false);
        info.previewWidth = Number(_nimbusTry(function () { return st.previewFrameWidth; }, 0));
        info.previewHeight = Number(_nimbusTry(function () { return st.previewFrameHeight; }, 0));
    }
    info.markers = Number(_nimbusTry(function () { return seq.markers.numMarkers; }, 0));
    info.inPoint = _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, 0));
    info.outPoint = _nimbusSecs(_nimbusTry(function () { return seq.getOutPointAsTime(); }, 0));
    return _ok(info);
}

// Rename by sequence id (default: active); reads the name back.
function nimbusSequencesRename(sequenceID, newName) {
    if (!app.project) return _err("No project is open");
    newName = String(newName || "");
    if (!newName) return _err("A new name is required");
    var seq = _seqById(sequenceID);
    if (!seq) return _err("Sequence not found");
    var old = String(seq.name || "");
    try { seq.name = newName; } catch (e) { return _err("Premiere refused the new name: " + e.message); }
    var now = String(seq.name || "");
    return _ok({ id: String(seq.sequenceID || ""), oldName: old, newName: now, verified: now === newName });
}

// Open (activate) a sequence in the timeline and verify.
function nimbusSequencesOpen(sequenceID) {
    var seq = _seqById(sequenceID);
    if (!seq) return _err("Sequence not found");
    var r = _mcpActivateSequenceAndVerify(seq);
    if (r.error) return _err(r.error);
    return _ok({ id: r.data.sequenceID, name: r.data.name, verified: true });
}

// Copy a sequence. newName optional; activate opens the copy; width/height resize the copy (for aspect-ratio copies).
function nimbusSequencesDuplicate(sequenceID, newName, activate, width, height) {
    if (!app.project) return _err("No project is open");
    var src = _seqById(sequenceID);
    if (!src) return _err("Sequence not found");
    var srcID = String(src.sequenceID || "");
    var before = _mcpCaptureSequenceIds();
    var beforeCount = app.project.sequences.numSequences;
    var res;
    try { res = src.clone(); } catch (e) { return _err("Premiere could not duplicate the sequence: " + e.message); }
    if (res === false) return _err("Premiere refused to duplicate the sequence");
    if (app.project.sequences.numSequences !== beforeCount + 1) return _err("Duplicate did not add exactly one sequence");
    var copy = null;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var id = String(app.project.sequences[i].sequenceID || "");
        if (id && !before[id]) { copy = app.project.sequences[i]; break; }
    }
    if (!copy || String(copy.sequenceID || "") === srcID) return _err("Could not find the duplicated sequence");
    var problems = [];
    newName = String(newName || "");
    if (newName) {
        try { copy.name = newName; } catch (e2) { problems.push("rename refused"); }
        if (String(copy.name || "") !== newName) problems.push("name not applied");
    }
    var w = parseInt(width, 10), h = parseInt(height, 10);
    if (w > 0 && h > 0) {
        var cfg = _mcpConfigureAndVerifySequence(copy, { width: w, height: h });
        var spec = _mcpActualSequenceSpec(copy);
        if (cfg.error || spec.width !== w || spec.height !== h) {
            // Do not leave a half-made copy around.
            _mcpDeleteSequenceQuietly(copy);
            return _err("Could not resize the copy to " + w + "x" + h + (cfg.error ? ": " + cfg.error : ""));
        }
    }
    if (activate === true || String(activate) === "true") {
        var act = _mcpActivateSequenceAndVerify(copy);
        if (act.error) problems.push(act.error);
    }
    var finalSpec = _mcpActualSequenceSpec(copy);
    return _ok({ id: String(copy.sequenceID || ""), name: String(copy.name || ""), sourceId: srcID,
        width: finalSpec.width, height: finalSpec.height, problems: problems, verified: problems.length === 0 });
}

// Items to build a sequence from: the Project panel selection, else the selected timeline clips' source items.
function _seqSourceItems(source) {
    var items = [], seen = {}, where = "", i;
    function add(it) {
        var key = String(_nimbusTry(function () { return it.nodeId; }, "") || _nimbusTry(function () { return it.name; }, ""));
        if (it && !seen[key]) { seen[key] = true; items.push(it); }
    }
    if (source !== "timeline") {
        var sel = _nimbusTry(function () { return app.getCurrentProjectViewSelection(); }, null);
        if (sel && sel.length) {
            for (i = 0; i < sel.length; i++) {
                // Skip bins; a sequence can be built from clips and other sequences only.
                var kind = _nimbusTry(function () { return sel[i].type; }, 1);
                if (kind !== 2 && kind !== 3) add(sel[i]);
            }
            if (items.length) where = "project";
        }
    }
    if (!items.length && source !== "project") {
        var seq = app.project.activeSequence;
        if (seq) {
            for (var t = 0; t < seq.videoTracks.numTracks; t++) {
                var tr = seq.videoTracks[t];
                for (var c = 0; c < tr.clips.numItems; c++) {
                    var clip = tr.clips[c];
                    if (_nimbusTry(function () { return clip.isSelected(); }, false)) add(_nimbusTry(function () { return clip.projectItem; }, null));
                }
            }
            if (items.length) where = "timeline";
        }
    }
    return { items: items, where: where };
}

// New sequence that matches the first clip's size and frame rate, built from the selected project items or timeline clips.
function nimbusSequencesFromClips(name, source) {
    if (!app.project) return _err("No project is open");
    if (typeof app.project.createNewSequenceFromClips !== "function") return _err("This Premiere version cannot create a sequence from clips by script");
    name = String(name || "New Sequence");
    var found = _seqSourceItems(String(source || "auto"));
    if (!found.items.length) return _err("Select a clip in the Project panel or the timeline first");
    var before = _mcpCaptureSequenceIds();
    try { app.project.createNewSequenceFromClips(name, found.items, app.project.rootItem); }
    catch (e) { return _err("Premiere could not create the sequence: " + e.message); }
    var seq = _mcpFindNewSequence(before);
    if (!seq) return _err("Premiere did not create a new sequence");
    try { seq.name = name; } catch (e2) {}
    var act = _mcpActivateSequenceAndVerify(seq);
    var spec = _mcpActualSequenceSpec(seq);
    return _ok({ id: String(seq.sequenceID || ""), name: String(seq.name || ""), width: spec.width, height: spec.height,
        fps: Math.round(spec.fps * 1000) / 1000, items: found.items.length, from: found.where,
        verified: String(seq.name || "") === name && !act.error,
        problems: act.error ? [act.error] : [] });
}

// Selected clips of the active sequence as plain rows (video and audio), with track/clip indexes.
function _seqSelectedClips(seq) {
    var rows = [], kinds = ["video", "audio"];
    for (var k = 0; k < 2; k++) {
        var tracks = k === 0 ? seq.videoTracks : seq.audioTracks;
        for (var t = 0; t < tracks.numTracks; t++) {
            for (var c = 0; c < tracks[t].clips.numItems; c++) {
                var clip = tracks[t].clips[c];
                if (_nimbusTry(function () { return clip.isSelected(); }, false)) {
                    rows.push({ kind: kinds[k], track: t, index: c, clip: clip,
                        start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end) });
                }
            }
        }
    }
    return rows;
}

// Nest the selected clips: make a sub-sequence from them and (replace=true) put it back in their place.
// Nothing is removed unless the sub-sequence has been checked to hold the right number of clips.
function nimbusSequencesNest(name, replace) {
    if (!app.project) return _err("No project is open");
    var seq = app.project.activeSequence;
    if (!seq) return _err("No active sequence");
    if (typeof seq.createSubsequence !== "function") return _err("This Premiere version cannot nest by script (no createSubsequence)");
    var sel = _seqSelectedClips(seq);
    if (!sel.length) return _err("Select the clips to nest first");
    var origID = String(seq.sequenceID || "");
    var doReplace = (replace === true || String(replace) === "true");
    var minStart = sel[0].start, maxEnd = sel[0].end, firstVideo = -1, i;
    for (i = 0; i < sel.length; i++) {
        if (sel[i].start < minStart) minStart = sel[i].start;
        if (sel[i].end > maxEnd) maxEnd = sel[i].end;
        if (sel[i].kind === "video" && (firstVideo < 0 || sel[i].track < firstVideo)) firstVideo = sel[i].track;
    }
    var before = _mcpCaptureSequenceIds();
    var sub;
    try { sub = seq.createSubsequence(false); } catch (e) { return _err("Premiere could not create the sub-sequence: " + e.message); }
    if (!sub) sub = _mcpFindNewSequence(before);
    if (!sub || String(sub.sequenceID || "") === origID) return _err("Premiere did not create a sub-sequence");
    name = String(name || "");
    if (name) { try { sub.name = name; } catch (e2) {} }
    var subClips = _seqClipCount(sub.videoTracks) + _seqClipCount(sub.audioTracks);
    // Sub-sequence creation may switch the timeline; always come back to the original.
    var back = _mcpActivateSequenceAndVerify(seq);
    var result = { subId: String(sub.sequenceID || ""), subName: String(sub.name || ""), selected: sel.length, subClips: subClips,
        replaced: false, verified: false, problems: [] };
    if (back.error) result.problems.push(back.error);
    if (subClips !== sel.length) {
        result.problems.push("sub-sequence holds " + subClips + " clips, expected " + sel.length);
        return _ok(result);
    }
    if (!doReplace) { result.verified = !back.error; return _ok(result); }
    if (firstVideo < 0) { result.problems.push("only audio selected; left in place"); return _ok(result); }
    var item = _nimbusTry(function () { return sub.projectItem; }, null);
    if (!item) { result.problems.push("could not find the nested sequence in the project; clips left in place"); return _ok(result); }
    // Remove from the back so earlier indexes stay valid, then lay the nest where the first clip started.
    sel.sort(function (a, b) { return a.kind === b.kind ? (a.track === b.track ? b.index - a.index : b.track - a.track) : (a.kind < b.kind ? -1 : 1); });
    for (i = 0; i < sel.length; i++) {
        try { sel[i].clip.remove(false, false); } catch (e3) { result.problems.push("could not remove " + sel[i].kind + " clip " + (sel[i].index + 1)); }
    }
    var track = seq.videoTracks[firstVideo];
    try { track.overwriteClip(item, _secondsToTime(minStart)); } catch (e4) { result.problems.push("could not place the nest: " + e4.message); return _ok(result); }
    var placed = null;
    for (i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - minStart) < 0.05) { placed = c; break; }
    }
    result.replaced = !!placed;
    result.placedTrack = firstVideo;
    result.placedStart = minStart;
    result.placedEnd = placed ? _nimbusSecs(placed.end) : 0;
    result.expectedEnd = maxEnd;
    result.verified = !!placed && result.problems.length === 0;
    if (!placed) result.problems.push("nested clip not found on the timeline after placing it");
    return _ok(result);
}

// Source picture size of each video clip on the active sequence (project metadata), for scale-to-fill maths.
function nimbusSequencesClipSizes() {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var rows = [];
    for (var t = 0; t < seq.videoTracks.numTracks; t++) {
        for (var c = 0; c < seq.videoTracks[t].clips.numItems; c++) {
            var clip = seq.videoTracks[t].clips[c];
            var item = _nimbusTry(function () { return clip.projectItem; }, null);
            var w = 0, h = 0, par = 1;
            if (item) {
                var info = String(_nimbusTry(function () { return item.getMediaColumnData("Column.Intrinsic.VideoInfo"); }, ""));
                var m = info.match(/(\d{2,5})\s*x\s*(\d{2,5})(?:\s*\(([\d.]+)\))?/);
                if (!m) {
                    var meta = String(_nimbusTry(function () { return item.getProjectMetadata(); }, ""));
                    m = meta.match(/Column\.Intrinsic\.VideoInfo[^>]*>\s*(\d{2,5})\s*x\s*(\d{2,5})(?:\s*\(([\d.]+)\))?/);
                }
                if (m) { w = parseInt(m[1], 10); h = parseInt(m[2], 10); if (m[3]) par = parseFloat(m[3]) || 1; }
            }
            rows.push({ track: t, index: c, name: String(_nimbusTry(function () { return clip.name; }, "")),
                width: w, height: h, par: par, mediaPath: String(_nimbusTry(function () { return item ? item.getMediaPath() : ""; }, "")) });
        }
    }
    return _ok({ clips: rows });
}

// Set Motion > Scale (percent) on many clips of the active sequence in one call; reads each value back.
// entriesJson: [{track, index, scale}]
function nimbusSequencesApplyScale(entriesJson) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var entries;
    try { entries = JSON.parse(String(entriesJson || "[]")); } catch (e) { return _err("Bad entries: " + e.message); }
    var done = 0, failed = [];
    for (var i = 0; i < entries.length; i++) {
        var en = entries[i];
        try {
            var clip = seq.videoTracks[en.track].clips[en.index];
            var motion = null;
            for (var ci = 0; ci < clip.components.numItems; ci++) {
                if (String(clip.components[ci].displayName) === "Motion") { motion = clip.components[ci]; break; }
            }
            if (!motion && clip.components.numItems > 0) motion = clip.components[0];
            if (!motion) { failed.push(en.track + ":" + en.index + " no Motion effect"); continue; }
            var prop = _findProperty(motion, "Scale");
            if (!prop) { failed.push(en.track + ":" + en.index + " no Scale"); continue; }
            // Uniform scale must be on, or setting Scale only changes one axis.
            var uni = _findProperty(motion, "Uniform Scale");
            if (uni && uni.getValue() === false) { try { uni.setValue(true, true); } catch (eu) {} }
            var w = _setComponentParamAndVerify(prop, Number(en.scale));
            if (w.error) failed.push(en.track + ":" + en.index + " " + w.error); else done++;
        } catch (e2) { failed.push(en.track + ":" + en.index + " " + e2.message); }
    }
    return _ok({ done: done, total: entries.length, failed: failed, verified: failed.length === 0 });
}

// Render preview files for a range (or the whole sequence), then put the in/out points back as they were.
function nimbusSequencesRender(inSeconds, outSeconds, whole) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence");
    var oldIn = _nimbusSecs(_nimbusTry(function () { return seq.getInPointAsTime(); }, 0));
    var oldOut = _nimbusSecs(_nimbusTry(function () { return seq.getOutPointAsTime(); }, 0));
    var end = _nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0));
    var isWhole = (whole === true || String(whole) === "true");
    var a = isWhole ? 0 : Number(inSeconds) || 0;
    var b = isWhole ? end : Number(outSeconds) || 0;
    if (!(b > a)) return _err("Nothing to render: the range is empty");
    var error = "";
    try {
        seq.setInPoint(a);
        seq.setOutPoint(b);
        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        if (!qeSeq) error = "QE sequence not available for preview rendering";
        else qeSeq.renderWorkArea();
    } catch (e) { error = e.message || String(e); }
    var restored = true;
    try { seq.setInPoint(oldIn); seq.setOutPoint(oldOut > oldIn ? oldOut : end); } catch (e2) { restored = false; }
    if (error) return _err("Preview render failed: " + error);
    return _ok({ from: a, to: b, seconds: b - a, restoredInOut: restored });
}
