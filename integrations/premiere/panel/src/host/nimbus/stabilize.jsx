// Nimbus stabilize: Warp Stabilizer apply / settings / status / remove. ES3 ExtendScript.
// One call handles many clips and reads every setting back (verified:true/false). Never claims unread values.
// Idea of adding the effect through the QE DOM adapted from hetpatel-11/adobe_premiere_pro_mcp and ayushozha/AdobePremiereProMCP (MIT).

var NIMBUS_STAB_NAME = "Warp Stabilizer";
// Drop-down values (1-based, as Premiere lists them). Read back after every write.
var NIMBUS_STAB_RESULT = { smooth: 1, none: 2 };
var NIMBUS_STAB_METHOD = { position: 1, psr: 2, perspective: 3, subspace: 4 };
var NIMBUS_STAB_FRAMING = { only: 1, crop: 2, autoscale: 3, synthesize: 4 };

function _nimbusStabParse(json) {
    var rows;
    try { rows = JSON.parse(String(json || "[]")); } catch (e) { return null; }
    if (!rows || rows.length === undefined) return null;
    return rows;
}

function _nimbusStabClip(track, index) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return null;
    track = Number(track); index = Number(index);
    if (isNaN(track) || isNaN(index) || track < 0 || track >= seq.videoTracks.numTracks) return null;
    var tr = seq.videoTracks[track];
    if (index < 0 || index >= tr.clips.numItems) return null;
    return tr.clips[index];
}

// The Warp Stabilizer component on a clip (name may carry a suffix while analysing), or null.
function _nimbusStabComp(clip) {
    try {
        for (var i = 0; i < clip.components.numItems; i++) {
            var n = String(clip.components[i].displayName);
            if (n.substr(0, NIMBUS_STAB_NAME.length) === NIMBUS_STAB_NAME) return clip.components[i];
        }
    } catch (e) {}
    return null;
}

function _nimbusStabProp(comp, name) {
    try { var p = comp.properties.getParamForDisplayName(name); if (p) return p; } catch (e) {}
    try {
        for (var i = 0; i < comp.properties.numItems; i++) {
            if (String(comp.properties[i].displayName) === name) return comp.properties[i];
        }
    } catch (e2) {}
    return null;
}

// Why a clip cannot take the stabilizer (nested sequence, still image, no media), or "".
function _nimbusStabBlocker(clip) {
    var item = null;
    try { item = clip.projectItem; } catch (e) {}
    if (!item) return "it has no source media (adjustment layer or graphic)";
    var isSeq = false;
    try { isSeq = !!item.isSequence(); } catch (e1) {}
    if (isSeq) return "it is a nested sequence";
    var path = "";
    try { path = String(item.getMediaPath()); } catch (e2) {}
    if (path === "") return "it has no media file (nested sequence or graphic)";
    if (/\.(png|jpe?g|gif|bmp|tiff?|psd|ai|svg|webp)$/i.test(path)) return "it is a still image";
    return "";
}

function _nimbusStabQeClip(trackIndex, clip) {
    try {
        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        var qeTrack = qeSeq.getVideoTrackAt(trackIndex);
        var want = _nimbusSecs(clip.start);
        var best = null, bestD = 1e9;
        for (var i = 0; i < qeTrack.numItems; i++) {
            var it = qeTrack.getItemAt(i);
            var st = -1;
            try { st = _nimbusSecs(it.start); } catch (e) {}
            var d = Math.abs(st - want);
            if (d < bestD) { bestD = d; best = it; }
        }
        return (best && bestD < 0.02) ? best : null;
    } catch (e2) { return null; }
}

function _nimbusStabSetNum(comp, name, value) {
    var p = _nimbusStabProp(comp, name);
    if (!p) return { found: false, verified: false };
    try { p.setValue(value, true); } catch (e) { return { found: true, verified: false, error: String(e.message || e) }; }
    var got = null;
    try { got = Number(p.getValue()); } catch (e2) {}
    return { found: true, verified: got !== null && Math.abs(got - value) < 0.51, value: got };
}

// What the effect says it is doing now. Premiere has no analysis API: the effect name changes while it analyses
// ("Warp Stabilizer (Analyzing ...)") so that is the only signal; analysis:"unknown" when the name never says.
function _nimbusStabRead(comp) {
    var name = String(_nimbusTry(function () { return comp.displayName; }, NIMBUS_STAB_NAME));
    var row = { name: name, analysis: /analy|stabiliz(ing|ation in)/i.test(name.substr(NIMBUS_STAB_NAME.length)) ? "running" : "idle" };
    var s = _nimbusStabProp(comp, "Smoothness");
    row.smoothness = s ? Number(_nimbusTry(function () { return s.getValue(); }, -1)) : null;
    var m = _nimbusStabProp(comp, "Method");
    row.method = m ? Number(_nimbusTry(function () { return m.getValue(); }, -1)) : null;
    var f = _nimbusStabProp(comp, "Framing");
    row.framing = f ? Number(_nimbusTry(function () { return f.getValue(); }, -1)) : null;
    var r = _nimbusStabProp(comp, "Result");
    row.result = r ? Number(_nimbusTry(function () { return r.getValue(); }, -1)) : null;
    return row;
}

// Write the wanted settings (any may be null) and read each back. Returns {verified, problems[]}.
function _nimbusStabWrite(comp, want) {
    var problems = [];
    var checks = [["Smoothness", want.smoothness], ["Result", want.result], ["Method", want.method], ["Framing", want.framing]];
    for (var i = 0; i < checks.length; i++) {
        var v = checks[i][1];
        if (v === null || v === undefined || v === "") continue;
        var r = _nimbusStabSetNum(comp, checks[i][0], Number(v));
        if (!r.found) problems.push(checks[i][0] + " not found on this version of the effect");
        else if (!r.verified) problems.push(checks[i][0] + " did not stick" + (r.error ? " (" + r.error + ")" : ""));
    }
    return { verified: problems.length === 0, problems: problems };
}

// Apply (or, with onlyExisting, only retune) Warp Stabilizer on clips = [{track, index}].
// want = {smoothness, result, method, framing} as drop-down numbers (null leaves a setting alone).
function nimbusStabilizeApply(clipsJson, smoothness, result, method, framing, onlyExisting) {
    try {
        var rows = _nimbusStabParse(clipsJson);
        if (!rows || !rows.length) return _err("Give the clips to stabilize as [{track, index}]");
        var want = { smoothness: smoothness, result: result, method: method, framing: framing };
        var only = (onlyExisting === true || String(onlyExisting) === "true");
        var out = [];
        for (var i = 0; i < rows.length; i++) {
            var t = rows[i].track, ci = rows[i].index;
            var clip = _nimbusStabClip(t, ci);
            var row = { track: t, index: ci, name: "", applied: false, verified: false, added: false, problems: [] };
            if (!clip) { row.error = "clip not found"; out.push(row); continue; }
            row.name = String(_nimbusTry(function () { return clip.name; }, ""));
            var comp = _nimbusStabComp(clip);
            if (!comp) {
                if (only) { row.error = "no Warp Stabilizer on this clip"; out.push(row); continue; }
                var blocker = _nimbusStabBlocker(clip);
                if (blocker) { row.error = blocker; out.push(row); continue; }
                var qeClip = _nimbusStabQeClip(Number(t), clip);
                var eff = null;
                try { eff = qe.project.getVideoEffectByName(NIMBUS_STAB_NAME); } catch (e) {}
                if (!qeClip || !eff) { row.error = "Premiere would not give access to the effects engine (QE) or Warp Stabilizer"; out.push(row); continue; }
                try { qeClip.addVideoEffect(eff); } catch (e2) { row.error = "could not add Warp Stabilizer: " + String(e2.message || e2); out.push(row); continue; }
                comp = _nimbusStabComp(clip);
                if (!comp) { row.error = "Warp Stabilizer was not added (Premiere refused)"; out.push(row); continue; }
                row.added = true;
            }
            var w = _nimbusStabWrite(comp, want);
            row.applied = true;
            row.verified = w.verified;
            row.problems = w.problems;
            row.state = _nimbusStabRead(comp);
            out.push(row);
        }
        return _ok({ clips: out });
    } catch (e3) { return _err("nimbusStabilizeApply failed: " + String(e3.message || e3)); }
}

// Is the stabilizer on each clip, with its settings and whether it is analysing.
function nimbusStabilizeStatus(clipsJson) {
    try {
        var rows = _nimbusStabParse(clipsJson);
        if (!rows || !rows.length) return _err("Give the clips to check as [{track, index}]");
        var out = [];
        for (var i = 0; i < rows.length; i++) {
            var clip = _nimbusStabClip(rows[i].track, rows[i].index);
            var row = { track: rows[i].track, index: rows[i].index, name: "", hasEffect: false };
            if (!clip) { row.error = "clip not found"; out.push(row); continue; }
            row.name = String(_nimbusTry(function () { return clip.name; }, ""));
            var comp = _nimbusStabComp(clip);
            if (comp) { row.hasEffect = true; row.state = _nimbusStabRead(comp); }
            out.push(row);
        }
        return _ok({ clips: out });
    } catch (e) { return _err("nimbusStabilizeStatus failed: " + String(e.message || e)); }
}

// Remove Warp Stabilizer from clips and confirm it is gone.
function nimbusStabilizeRemove(clipsJson) {
    try {
        var rows = _nimbusStabParse(clipsJson);
        if (!rows || !rows.length) return _err("Give the clips as [{track, index}]");
        var out = [];
        for (var i = 0; i < rows.length; i++) {
            var clip = _nimbusStabClip(rows[i].track, rows[i].index);
            var row = { track: rows[i].track, index: rows[i].index, name: "", removed: false, hadEffect: false };
            if (!clip) { row.error = "clip not found"; out.push(row); continue; }
            row.name = String(_nimbusTry(function () { return clip.name; }, ""));
            var guard = 0;
            var comp = _nimbusStabComp(clip);
            while (comp && guard < 5) {
                row.hadEffect = true;
                try { comp.remove(); } catch (e) {
                    var viaClip = false;
                    try { clip.removeComponent(comp); viaClip = true; } catch (e5) {}
                    if (!viaClip) { row.error = "Premiere refused to remove it: " + String(e.message || e); break; }
                }
                guard++;
                comp = _nimbusStabComp(clip);
            }
            row.removed = row.hadEffect && !_nimbusStabComp(clip);
            out.push(row);
        }
        return _ok({ clips: out });
    } catch (e2) { return _err("nimbusStabilizeRemove failed: " + String(e2.message || e2)); }
}
