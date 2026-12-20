// Nimbus capability probe (editing/capabilities.py). ES3 ExtendScript. Loaded right after 00_core.jsx.
//
// nimbusProbe(optionsJson): ONE round trip. It builds a scratch sequence "Nimbus Probe" from any clip already in the
// project (or a generated matte when there is none), tries every call form the editing skills have to choose between,
// verifies each by reading the timeline back, deletes the scratch sequence and returns one row per probe:
//   {id, label, doc, ok: true|false|null, form, error, ms}     ok null = untested (and why, in error)
// plus the derived table (caps), the per-rung status (rungs) and what happened to the scratch sequence.
//
// doc "unverified" = the call form is NOT confirmed in Adobe's documentation. Nothing here has run on a real Premiere
// yet: every row is unverified until tools/editing_smoke.py (tools/smoke_checks/pr_capabilities.py) has run on the laptop.
//
// Other .jsx read the result with _nimbusCap(key) (null until a probe ran or Python pushed the table with nimbusCapsSet).
// Public helper for razor code: _nimbusCapTimecode(seq, seconds, sep) builds the timecode string for track.razor.

var NIMBUS_CAP_TPS = 254016000000;
var NIMBUS_CAPS_LOCAL = null;

function _nimbusCapsRaw() {
    try { if ($.global.__nimbusCaps) return $.global.__nimbusCaps; } catch (e) {}
    return NIMBUS_CAPS_LOCAL;
}

function _nimbusCapsStore(caps) {
    NIMBUS_CAPS_LOCAL = caps;
    try { $.global.__nimbusCaps = caps; } catch (e) {}
}

// One capability from the cached table, or null (unknown). Never throws, never probes.
function _nimbusCap(key) {
    var c = _nimbusCapsRaw();
    if (!c || !c.hasOwnProperty(String(key))) return null;
    var v = c[String(key)];
    return (v === undefined) ? null : v;
}

// Python pushes the table it cached for this Premiere version (so a fresh panel does not re-probe).
function nimbusCapsSet(capsJson) {
    var caps;
    try { caps = JSON.parse(String(capsJson || "{}")); } catch (e) { return _err("Invalid capability table: " + e.message); }
    if (caps === null || typeof caps !== "object") return _err("Capability table must be an object");
    _nimbusCapsStore(caps);
    return _ok({ stored: true });
}

function nimbusCapsGet() {
    return _ok({ caps: _nimbusCapsRaw() });
}

// ---------------------------------------------------------------- timecode for track.razor

// DF/NDF: Premiere's sequence display format (videoDisplayFormat). Same table as 01_razor.jsx: 100 = 29.97 drop, 106 = 59.94 drop
// (the numbers are remembered from the scripting guide, UNVERIFIED: the smoke script prints displayFormat). When the format
// cannot be read, or is a code not in the table, 29.97 / 59.94 are assumed drop-frame (Premiere's default for those rates).
function _nimbusCapIsDrop(seq, fps) {
    if (!(Math.abs(fps - 29.97) < 0.02 || Math.abs(fps - 59.94) < 0.02)) return false;
    var f = _nimbusTry(function () { return Number(seq.getSettings().videoDisplayFormat); }, -1);
    if (f === 100 || f === 106) return true;
    if (f >= 101 && f <= 113) return false;
    return true;
}

// "HH;MM;SS;FF" (sep ";") or "HH:MM:SS:FF" (sep ":") for a sequence time. Drop-frame numbering is applied for 29.97/59.94
// when the display format says drop-frame; 23.976, 24, 25, 30, 50, 60 count straight frames at the nominal rate.
function _nimbusCapTimecode(seq, seconds, sep) {
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? NIMBUS_CAP_TPS / tb : 30;
    var nominal = Math.round(fps);
    var frames = Math.round(Number(seconds) * fps);
    if (frames < 0) frames = 0;
    // the ruler shows the sequence start offset (zeroPoint, ticks string) too; 0 for a sequence that starts at 00:00:00:00
    var zp = Number(_nimbusTry(function () { return seq.zeroPoint; }, 0));
    if (zp > 0 && tb > 0) frames += Math.round(zp / tb);
    if (_nimbusCapIsDrop(seq, fps)) {
        var drop = (nominal >= 60) ? 4 : 2;
        var per10 = nominal * 60 * 10 - drop * 9;
        var perMin = nominal * 60 - drop;
        var d = Math.floor(frames / per10), m = frames % per10;
        frames += drop * 9 * d;
        if (m > drop) frames += drop * Math.floor((m - drop) / perMin);
    }
    var ff = frames % nominal;
    var total = Math.floor(frames / nominal);
    var ss = total % 60, mm = Math.floor(total / 60) % 60, hh = Math.floor(total / 3600);
    function two(n) { return (n < 10 ? "0" : "") + n; }
    var s = sep || ";";
    return two(hh) + s + two(mm) + s + two(ss) + s + two(ff);
}

// Diagnostics for the active sequence: the razor timecode string, the rate and the display format Premiere reports
// (the 100 = drop-frame number is UNVERIFIED; tools/smoke_checks/pr_capabilities.py prints it so it can be checked).
function nimbusCapsTimecode(seconds, sep) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = tb > 0 ? NIMBUS_CAP_TPS / tb : 30;
    return _ok({ timecode: _nimbusCapTimecode(seq, Number(seconds) || 0, String(sep || ";")), fps: Math.round(fps * 1000) / 1000,
                 displayFormat: _nimbusTry(function () { return Number(seq.getSettings().videoDisplayFormat); }, null),
                 drop: _nimbusCapIsDrop(seq, fps) });
}

// ---------------------------------------------------------------- scratch sequence helpers

function _nimbusPrMs() { return new Date().getTime(); }

function _nimbusPrClips(track) {
    var rows = [];
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        rows.push({ clip: c, start: _nimbusSecs(c.start), end: _nimbusSecs(c.end) });
    }
    return rows;
}

function _nimbusPrSeqIds() {
    var s = "|";
    try {
        for (var i = 0; i < app.project.sequences.numSequences; i++) s += String(app.project.sequences[i].sequenceID) + "|";
    } catch (e) {}
    return s;
}

// First footage item in the project (not a bin, not a sequence). Walks bins; stops at 400 items.
function _nimbusPrFindMedia() {
    var stack = [app.project.rootItem], seen = 0;
    while (stack.length && seen < 400) {
        var node = stack.shift();
        var kids = _nimbusTry(function () { return node.children; }, null);
        for (var i = 0; kids && i < kids.numItems; i++) {
            var it = kids[i];
            seen++;
            if (it.type === ProjectItemType.BIN) { stack.push(it); continue; }
            if (it.type !== ProjectItemType.CLIP) continue;
            var p = String(_nimbusTry(function () { return it.getMediaPath(); }, ""));
            if (p === "") continue;                                            // sequences and generated items have no path
            if (/\.(wav|mp3|aac|aif|aiff|m4a|flac|ogg|wma)$/i.test(p)) continue;   // audio only: V1 would stay empty
            if (_nimbusTry(function () { return it.isOffline(); }, false)) continue;
            if (_nimbusTry(function () { return it.isMulticamClip(); }, false)) continue;
            return it;
        }
    }
    return null;
}

// No media in the project: ask QE for a generated clip. UNVERIFIED: these QE project calls come from community dumps of the
// QE object, not Adobe docs; every one is optional and the probe reports "no media" when none works.
function _nimbusPrMakeMatte(c) {
    var before = _nimbusPrCountItems(), idsBefore = _nimbusPrRootIds();
    var names = ["newBarsAndTone", "newColorMatte", "newBlackVideo"];
    for (var i = 0; i < names.length; i++) {
        try {
            if (typeof qe.project[names[i]] === "function") {
                qe.project[names[i]]();
                if (_nimbusPrCountItems() > before) break;
            }
        } catch (e) {}
    }
    // only an item that was NOT in the project before counts as ours (the first clip in the root may be the user's own)
    var kids = _nimbusTry(function () { return app.project.rootItem.children; }, null);
    for (var k = 0; kids && k < kids.numItems; k++) {
        var it = kids[k];
        if (it.type === ProjectItemType.CLIP && idsBefore.indexOf("|" + _nimbusPrItemId(it) + "|") < 0) { c.matteItem = it; return it; }
    }
    return null;
}

function _nimbusPrItemId(it) {
    var id = String(_nimbusTry(function () { return it.nodeId; }, ""));
    return id !== "" ? id : String(_nimbusTry(function () { return it.name; }, "")) + "#" + String(_nimbusTry(function () { return it.type; }, ""));
}

// "|id|id|" of everything at the root of the project right now (what the probe must leave exactly as it found it).
function _nimbusPrRootIds() {
    var s = "|", kids = _nimbusTry(function () { return app.project.rootItem.children; }, null);
    for (var i = 0; kids && i < kids.numItems; i++) s += _nimbusPrItemId(kids[i]) + "|";
    return s;
}

function _nimbusPrCountItems() {
    var n = 0;
    try { n = app.project.rootItem.children.numItems; } catch (e) {}
    return n;
}

function _nimbusPrFindGenerated() {
    var kids = _nimbusTry(function () { return app.project.rootItem.children; }, null);
    for (var i = 0; kids && i < kids.numItems; i++) {
        var it = kids[i];
        if (it.type === ProjectItemType.CLIP) return it;
    }
    return null;
}

function _nimbusPrSetup(c) {
    c.rootBefore = _nimbusPrRootIds();       // before anything is made: the probe puts the root back to exactly this
    var prev = app.project.activeSequence;
    c.prevId = prev ? String(_nimbusTry(function () { return prev.sequenceID; }, "")) : "";
    c.media = "none";
    var item = _nimbusPrFindMedia();
    if (item) c.media = "project";
    else { item = _nimbusPrMakeMatte(c); if (item) c.media = "matte"; }
    if (!item) return { ok: false, error: "no media in this project and a generated clip could not be made: import any clip, then recheck" };
    c.item = item;
    var ids = _nimbusPrSeqIds();
    c.idsBefore = ids;
    var made;
    try { made = app.project.createNewSequenceFromClips("Nimbus Probe", [item], app.project.rootItem); }
    catch (e) { return { ok: false, error: "could not create the scratch sequence: " + (e.message || e) }; }
    var seq = null;
    // Premiere may rename a duplicate name, so the new sequence is the one whose id was not there before
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        var id = "|" + String(s.sequenceID) + "|";
        if (ids.split(id).length === 1) seq = s;
    }
    if (!seq && made && made.sequenceID) seq = made;
    if (!seq) return { ok: false, error: "the scratch sequence was not created" };
    c.seq = seq;
    c.created = true;
    try { app.project.openSequence(seq.sequenceID); } catch (e2) {}
    var act = app.project.activeSequence;
    if (!act || String(act.sequenceID) !== String(seq.sequenceID)) return { ok: false, error: "the scratch sequence could not be made active" };
    c.seq = act;
    c.tb = Number(_nimbusTry(function () { return act.timebase; }, 0));
    c.fps = c.tb > 0 ? NIMBUS_CAP_TPS / c.tb : 30;
    try { app.enableQE(); } catch (e3) {}
    c.hasQe = _nimbusTry(function () { return typeof qe !== "undefined" && !!qe && !!qe.project; }, false);
    if (c.hasQe) c.qeSeq = _nimbusTry(function () { return qe.project.getActiveSequence(); }, null);
    var tr = act.videoTracks[0];
    if (!tr || tr.clips.numItems < 1) return { ok: false, error: "the scratch sequence has no clip on V1" };
    return { ok: true };
}

// Delete one project item (a sequence's project item, or a generated clip) the probe made. True when it is gone.
function _nimbusPrDeleteItem(it) {
    if (!it) return true;
    var id = _nimbusPrItemId(it);
    try { if (typeof app.project.deleteAsset === "function") app.project.deleteAsset(it); } catch (e) {}
    return _nimbusPrRootIds().indexOf("|" + id + "|") < 0;
}

// The probe made a scratch sequence (and maybe a generated clip) in the user's open project. Everything it made goes, and
// nothing else is touched: no bin is created, moved or deleted. What could not be removed is reported by name.
function _nimbusPrCleanup(c, out) {
    out.created = !!c.created;
    out.deleted = false;
    out.restored = true;
    var left = [];
    // 1. the user's own sequence is the open one again BEFORE the scratch one goes
    if (c.prevId) {
        try { app.project.openSequence(c.prevId); } catch (e2) { out.restored = false; }
        var a = app.project.activeSequence;
        if (!a || String(a.sequenceID) !== String(c.prevId)) out.restored = false;
    }
    // 2. every sequence that was not there before and is named "Nimbus Probe*" (Premiere may number a duplicate name)
    if (c.created) {
        var guard = 0, removed = 0, again = true;
        while (again && guard++ < 6) {
            again = false;
            for (var i = 0; i < app.project.sequences.numSequences; i++) {
                var sq = app.project.sequences[i];
                var sid = "|" + String(sq.sequenceID) + "|";
                if ((c.idsBefore || "|").indexOf(sid) >= 0) continue;
                if (!/^Nimbus Probe/.test(String(_nimbusTry(function () { return sq.name; }, "")))) continue;
                var gone = false;
                try { gone = !!app.project.deleteSequence(sq); } catch (e3) { out.deleteError = String(e3.message || e3); }
                if (!gone && typeof _mcpDeleteSequenceQuietly === "function") gone = _mcpDeleteSequenceQuietly(sq);
                if (!gone) {   // some builds only delete a sequence through its project item
                    var pi = _nimbusTry(function () { return sq.projectItem; }, null);
                    try { if (pi && typeof app.project.deleteAsset === "function") app.project.deleteAsset(pi); } catch (e4) {}
                }
                again = true; removed++;
                break;           // the collection changed: rescan
            }
        }
        var still = false;
        for (var j = 0; j < app.project.sequences.numSequences; j++) {
            var s2 = app.project.sequences[j];
            if ((c.idsBefore || "|").indexOf("|" + String(s2.sequenceID) + "|") < 0 && /^Nimbus Probe/.test(String(_nimbusTry(function () { return s2.name; }, "")))) still = true;
        }
        out.deleted = !still;
        if (still) left.push("sequence 'Nimbus Probe' (delete it by hand)");
    }
    // 3. a generated clip the probe had to make because the project had no media
    if (c.matteItem && !_nimbusPrDeleteItem(c.matteItem)) left.push("a generated clip in the project root (delete it by hand)");
    // 4. report anything at the root that was not there before (never delete it: it might be the user's)
    var rootNow = _nimbusPrRootIds();
    var kids = _nimbusTry(function () { return app.project.rootItem.children; }, null);
    for (var k = 0; kids && c.rootBefore && k < kids.numItems; k++) {
        var rid = _nimbusPrItemId(kids[k]);
        if (c.rootBefore.indexOf("|" + rid + "|") < 0 && /^Nimbus Probe/.test(String(_nimbusTry(function () { return kids[k].name; }, "")))) left.push("'" + String(kids[k].name) + "' in the project root");
    }
    out.rootUnchanged = !!(c.rootBefore) && rootNow === c.rootBefore;
    if (left.length) out.leftover = left.join("; ");
}

// Put V1 back to exactly one clip at 0 (between probes).
function _nimbusPrReset(c) {
    c.keysTried = false; c.keyProp = null; c.tvFirst = false;
    var tr = c.seq.videoTracks[0], guard = 0;
    try {
        while (tr.clips.numItems > 0 && guard++ < 30) tr.clips[tr.clips.numItems - 1].remove(false, false);
        tr.overwriteClip(c.item, _secondsToTime(0));
    } catch (e) { c.broken = String(e.message || e); return false; }
    if (tr.clips.numItems < 1) { c.broken = "V1 is empty after reset"; return false; }
    c.broken = "";
    return true;
}

function _nimbusPrQeTrack(c) {
    return _nimbusTry(function () { return c.qeSeq.getVideoTrackAt(0); }, null);
}

// A frame-aligned time (ticks string) about `secs` after the first clip's start, at least 2 frames inside the clip.
function _nimbusPrCutPoint(c) {
    var clip = c.seq.videoTracks[0].clips[0];
    var startF = Math.round(_nimbusSecs(clip.start) * c.fps);
    var endF = Math.round(_nimbusSecs(clip.end) * c.fps);
    var k = Math.min(Math.round(2 * c.fps), Math.floor((endF - startF) / 2));
    if (k < 2) k = 2;
    var frames = startF + k;
    return { frames: frames, seconds: frames / c.fps, ticks: String(frames * c.tb) };
}

function _nimbusPrHasEdge(track, seconds, tol) {
    var rows = _nimbusPrClips(track);
    for (var i = 0; i < rows.length; i++) { if (Math.abs(rows[i].start - seconds) <= tol) return true; }
    return false;
}

// Motion > Scale on the first clip (or the first numeric property found).
function _nimbusPrScaleProp(clip) {
    try {
        for (var i = 0; i < clip.components.numItems; i++) {
            var comp = clip.components[i];
            if (String(comp.displayName) !== "Motion" && String(_nimbusTry(function () { return comp.matchName; }, "")) !== "AE.ADBE Motion") continue;
            for (var j = 0; j < comp.properties.numItems; j++) {
                if (String(comp.properties[j].displayName) === "Scale") return comp.properties[j];
            }
        }
    } catch (e) {}
    return null;
}

// ---------------------------------------------------------------- the probes: each returns {ok, form, error, detail}

function _nimbusPrNeedClip(c) {
    if (c.broken) return { ok: null, error: "scratch sequence could not be reset: " + c.broken };
    return null;
}

function _nimbusPrQeEnable(c) {
    var r = "";
    try { r = String(app.enableQE()); } catch (e) { return { ok: false, error: "app.enableQE() threw: " + (e.message || e) }; }
    var has = _nimbusTry(function () { return typeof qe !== "undefined" && !!qe && !!qe.project; }, false);
    if (!has) return { ok: false, form: "enableQE=" + r, error: "app.enableQE() returned " + r + " but the qe object is missing" };
    return { ok: true, form: "enableQE=" + r };
}

function _nimbusPrQeSequence(c) {
    if (!c.hasQe) return { ok: false, error: "QE is off" };
    if (!c.qeSeq) return { ok: false, error: "qe.project.getActiveSequence() returned nothing" };
    var nm = String(_nimbusTry(function () { return c.qeSeq.name; }, ""));
    return { ok: true, form: nm === "" ? "unnamed" : nm };
}

function _nimbusPrRazor(c, form) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    if (!c.qeSeq) return { ok: false, error: "QE is off" };
    var qt = _nimbusPrQeTrack(c);
    if (!qt || typeof qt.razor !== "function") return { ok: false, error: "qe track has no razor" };
    var tr = c.seq.videoTracks[0];
    var seps = (form === "timecode") ? [";", ":"] : [""];
    var errs = [];
    for (var s = 0; s < seps.length; s++) {
        var cut = _nimbusPrCutPoint(c);
        var n0 = tr.clips.numItems;
        var arg = (form === "timecode") ? _nimbusCapTimecode(c.seq, cut.seconds, seps[s]) : cut.ticks;
        var label = (form === "timecode") ? ("timecode '" + seps[s] + "' " + arg) : ("ticks " + arg);
        try {
            if (form === "timecode") qt.razor(arg, true, true); else qt.razor(arg);
        } catch (e) { errs.push(label + " threw: " + (e.message || e)); _nimbusPrReset(c); continue; }
        var n1 = tr.clips.numItems;
        if (n1 === n0 + 1 && _nimbusPrHasEdge(tr, cut.seconds, 0.5 / c.fps)) {
            return { ok: true, form: form, detail: seps[s], label: label };
        }
        errs.push(label + " gave " + n0 + " -> " + n1 + " clips" + (n1 === n0 + 1 ? ", edge at the wrong time" : ""));
        _nimbusPrReset(c);
    }
    return { ok: false, error: errs.join("; ") };
}

function _nimbusPrStartWrite(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    var clip = c.seq.videoTracks[0].clips[0];
    var s0 = _nimbusSecs(clip.start), want = s0 + 1;
    try { clip.start = _secondsToTime(want); } catch (e) { return { ok: false, error: "trackItem.start = Time threw: " + (e.message || e) }; }
    var got = _nimbusSecs(c.seq.videoTracks[0].clips[0].start);
    if (Math.abs(got - want) <= 1 / c.fps) return { ok: true, form: "start=Time" };
    return { ok: false, error: "start write did not stick: wanted " + want + " s, read " + got + " s" };
}

function _nimbusPrSetValue(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    var clip = c.seq.videoTracks[0].clips[0];
    var p = _nimbusPrScaleProp(clip);
    if (!p) return { ok: null, error: "no Motion > Scale property to test on" };
    var before = Number(_nimbusTry(function () { return p.getValue(); }, NaN));
    var want = (before > 120 || before < 80) ? 100 : 123;
    try { p.setValue(want, true); } catch (e) { return { ok: false, error: "setValue threw: " + (e.message || e) }; }
    var got = Number(_nimbusTry(function () { return p.getValue(); }, NaN));
    if (Math.abs(got - want) < 0.01) return { ok: true, form: "setValue(v,true)" };
    return { ok: false, error: "setValue did not stick: wanted " + want + ", read " + got };
}

function _nimbusPrSpeed(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    var qt = _nimbusPrQeTrack(c);
    if (!qt) return { ok: false, error: "QE is off" };
    var clip = c.seq.videoTracks[0].clips[0];
    var d0 = _nimbusSecs(clip.end) - _nimbusSecs(clip.start);
    var qc = null;
    for (var i = 0; i < 6; i++) {
        var cand = _nimbusTry(function () { return qt.getItemAt(i); }, null);
        if (cand && typeof cand.setSpeed === "function") { qc = cand; break; }
    }
    if (!qc) return { ok: false, error: "qe clip has no setSpeed" };
    try { qc.setSpeed(2, "", false, true, false); } catch (e) { return { ok: false, error: "setSpeed(2,'',false,true,false) threw: " + (e.message || e) }; }
    var now = c.seq.videoTracks[0].clips[0];
    var d1 = _nimbusSecs(now.end) - _nimbusSecs(now.start);
    var sp = Number(_nimbusTry(function () { return now.getSpeed(); }, 1));
    if (Math.abs(sp - 2) < 0.01 || Math.abs(d1 - d0 / 2) <= 2 / c.fps) return { ok: true, form: "qe.setSpeed(x,'',rev,pitch,ripple)" };
    return { ok: false, error: "setSpeed returned but the clip is " + d0 + " s -> " + d1 + " s, speed " + sp };
}

// Two clips back to back on V1 (second placed with overwriteClip at the first one's end).
function _nimbusPrTwoClips(c) {
    var tr = c.seq.videoTracks[0];
    if (tr.clips.numItems >= 2) return true;
    try { tr.overwriteClip(c.item, _secondsToTime(_nimbusSecs(tr.clips[0].end))); } catch (e) { return false; }
    return tr.clips.numItems >= 2;
}

function _nimbusPrRipple(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    if (!_nimbusPrTwoClips(c)) return { ok: null, error: "could not place a second clip to test on" };
    var tr = c.seq.videoTracks[0];
    var s0 = _nimbusSecs(tr.clips[0].start);
    try { tr.clips[0].remove(true, true); } catch (e) { return { ok: false, error: "remove(true,true) threw: " + (e.message || e) }; }
    if (tr.clips.numItems !== 1) return { ok: false, error: "remove(true,true) left " + tr.clips.numItems + " clips" };
    var s1 = _nimbusSecs(tr.clips[0].start);
    if (Math.abs(s1 - s0) <= 1 / c.fps) return { ok: true, form: "remove(true,true)" };
    return { ok: false, error: "remove(true,true) did not close the gap: next clip starts at " + s1 + " s, expected " + s0 + " s" };
}

// move(Time): is the argument a delta or an absolute position? Told apart on the second clip (it starts well after 0).
function _nimbusPrMove(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    if (!_nimbusPrTwoClips(c)) return { ok: null, error: "could not place a second clip to test on" };
    var tr = c.seq.videoTracks[0];
    var clip = tr.clips[1];
    if (typeof clip.move !== "function") return { ok: false, error: "trackItem.move is not a function" };
    var s0 = _nimbusSecs(clip.start);
    if (s0 < 2 / c.fps) return { ok: null, error: "second clip starts at 0, cannot tell a delta from a position" };
    try { clip.move(_secondsToTime(s0 + 1)); } catch (e) { return { ok: false, error: "move(Time) threw: " + (e.message || e) }; }
    var s1 = _nimbusSecs(tr.clips[tr.clips.numItems - 1].start);
    var tol = 1 / c.fps;
    if (Math.abs(s1 - (s0 + 1)) <= tol) return { ok: true, form: "move(Time)", detail: "absolute" };
    if (Math.abs(s1 - (2 * s0 + 1)) <= tol) return { ok: true, form: "move(Time)", detail: "delta" };
    return { ok: false, error: "move(Time " + (s0 + 1) + " s) left the clip at " + s1 + " s (was " + s0 + " s)" };
}

// Keys on Motion > Scale, shared by the time-varying and interpolation probes. Four keys, each proved by reading getKeys()
// back and matching its TIME (a count alone would pass keys that landed an hour away). Tries setTimeVarying(true) then
// addKey first, then addKey then setTimeVarying(true); then the same with the other time base (media time = inPoint + offset,
// clip time = offset: generated media and stills have a one-hour in-point). c.tvFirst records which order worked,
// c.keyBase "media" | "clip" which base, c.keyTimes the key times Premiere reports.
function _nimbusPrKeys(c) {
    if (c.keysTried) return c.keyProp;
    c.keysTried = true;
    var clip = c.seq.videoTracks[0].clips[0];
    var p = _nimbusPrScaleProp(clip);
    if (!p) { c.keyError = "no Motion > Scale property"; return null; }
    var inPt = _nimbusSecs(clip.inPoint);
    var dur = _nimbusSecs(clip.end) - _nimbusSecs(clip.start);
    var step = Math.max(2 / c.fps, Math.min(0.5, dur / 6));
    var bases = [["media", inPt]];
    if (Math.abs(inPt) > 1e-6) bases.push(["clip", 0]);
    var tol = 0.5 / c.fps, i, b, errs = [];
    function have() {
        var k = _nimbusTry(function () { return p.getKeys(); }, null), out = [];
        for (var j = 0; k && j < k.length; j++) out.push(_nimbusSecs(k[j]));
        return out;
    }
    function matched(times) {
        var h = have(), out = [];
        for (var a = 0; a < times.length; a++) {
            var hit = null;
            for (var q = 0; q < h.length; q++) { if (Math.abs(h[q] - times[a]) <= tol) hit = h[q]; }
            if (hit === null) return null;
            out.push(hit);
        }
        return out;
    }
    function addAll(times) { for (var a = 0; a < times.length; a++) p.addKey(_secondsToTime(times[a])); }
    function clear() { try { p.setTimeVarying(false); } catch (e0) {} }
    c.tvFirst = false;
    for (b = 0; b < bases.length; b++) {
        var times = [];
        for (i = 1; i <= 4; i++) times.push(bases[b][1] + step * i);
        var m = null;
        try { p.setTimeVarying(true); addAll(times); } catch (e) { errs.push(bases[b][0] + " tv-first threw: " + (e.message || e)); }
        m = matched(times);
        if (m) { c.tvFirst = true; }
        else {
            if (b === 0) c.tvFirstError = "setTimeVarying(true) then addKey x4 kept " + have().length + " of 4 keys at the asked times (" + bases[b][0] + " time)";
            clear();
            try { addAll(times); p.setTimeVarying(true); } catch (e2) { errs.push(bases[b][0] + " add-first threw: " + (e2.message || e2)); }
            m = matched(times);
        }
        if (m) { c.keyProp = p; c.keyTimes = m; c.keyBase = bases[b][0]; return p; }
        clear();
    }
    c.keyProp = null;
    c.keyError = "could not create 4 keyframes at the asked times in either order or time base" + (errs.length ? " (" + errs.join("; ") + ")" : "");
    return null;
}

function _nimbusPrTimeVarying(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    var p = _nimbusPrKeys(c);
    if (c.tvFirst) return { ok: true, form: "setTimeVarying(true) then addKey", detail: c.keyBase };
    if (!p && c.keyError && !c.tvFirstError) return { ok: null, error: c.keyError };
    if (!p) return { ok: false, error: c.tvFirstError + "; " + c.keyError };
    return { ok: false, error: c.tvFirstError, detail: c.keyBase };
}

// Set a decoy code first, then the code under test, and read both back: a getter that answers 0 (= linear) after a failed set,
// or always the key's default, must not pass as "works".
function _nimbusPrInterp(c, code, idx) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    var p = _nimbusPrKeys(c);
    if (!p) return { ok: null, error: "no keyframes to test on (" + (c.keyError || "unknown") + ")" };
    var t = _secondsToTime(c.keyTimes[idx]);
    var decoy = (code === 5) ? 4 : 5;
    try { p.setInterpolationTypeAtKey(t, decoy, true); } catch (e0) { /* the decoy is only there to make the read-back meaningful */ }
    var dgot = _nimbusTry(function () { return Number(p.getInterpolationTypeAtKey(t)); }, NaN);
    try { p.setInterpolationTypeAtKey(t, code, true); } catch (e) { return { ok: false, error: "setInterpolationTypeAtKey(" + code + ") threw: " + (e.message || e) }; }
    var got = _nimbusTry(function () { return Number(p.getInterpolationTypeAtKey(t)); }, NaN);
    if (isNaN(got) && isNaN(dgot)) return { ok: null, form: "code " + code, detail: "unreadable", error: "this Premiere cannot read the interpolation back (getInterpolationTypeAtKey gave NaN) and the set did not throw: the documented code " + code + " is used, unverified" };
    if (got === code && dgot === code) return { ok: null, error: "read-back says " + code + " even after setting " + decoy + " first: cannot tell whether the set worked" };
    if (got === code) return { ok: true, form: "code " + code };
    return { ok: false, error: "set " + code + ", read back " + got + " (decoy " + decoy + " read back " + dgot + ")" };
}

function _nimbusPrTypeof(c, what) {
    var seq = c.seq || app.project.activeSequence;
    if (what === "importMGT" || what === "createCaptionTrack") {
        if (!seq) return { ok: null, error: "no sequence to look at" };
        var t = typeof seq[what];
        return t === "function" ? { ok: true, form: "typeof seq." + what + " = function" } : { ok: false, error: "typeof seq." + what + " = " + t };
    }
    var enc = _nimbusTry(function () { return app.encoder; }, null);
    if (!enc) return { ok: false, error: "app.encoder is missing" };
    var te = typeof enc[what];
    return te === "function" ? { ok: true, form: "typeof app.encoder." + what + " = function" } : { ok: false, error: "typeof app.encoder." + what + " = " + te };
}

function _nimbusPrLut(c) {
    var bad = _nimbusPrNeedClip(c); if (bad) return bad;
    var qt = _nimbusPrQeTrack(c);
    if (!qt) return { ok: false, error: "QE is off" };
    var qc = _nimbusTry(function () { return qt.getItemAt(0); }, null);
    if (!qc || typeof qc.addVideoEffect !== "function") return { ok: false, error: "qe clip cannot add video effects" };
    try {
        var fx = qe.project.getVideoEffectByName("Lumetri Color");
        if (!fx) return { ok: false, error: "Lumetri Color effect not found" };
        qc.addVideoEffect(fx);
    } catch (e) { return { ok: false, error: "adding Lumetri Color threw: " + (e.message || e) }; }
    var clip = c.seq.videoTracks[0].clips[0];
    try {
        for (var i = 0; i < clip.components.numItems; i++) {
            var comp = clip.components[i];
            if (String(comp.displayName) !== "Lumetri Color") continue;
            for (var j = 0; j < comp.properties.numItems; j++) {
                var nm = String(comp.properties[j].displayName);
                if (nm === "Input LUT" || nm === "LUT") return { ok: true, form: "path_index", detail: nm };
            }
            return { ok: false, error: "Lumetri Color has no Input LUT property" };
        }
    } catch (e2) { return { ok: false, error: "reading Lumetri components threw: " + (e2.message || e2) }; }
    return { ok: false, error: "Lumetri Color did not appear on the clip" };
}

// ---------------------------------------------------------------- the table

// id, label, doc status, needs scratch media/sequence ("scratch"), or "none"
var NIMBUS_PR_PROBES = [
    ["qe_enable", "app.enableQE() gives a qe object", "documented", "none"],
    ["qe_sequence", "qe.project.getActiveSequence()", "unverified", "scratch"],
    ["razor_timecode", "QE track.razor('HH;MM;SS;FF', true, true)", "unverified", "scratch"],
    ["razor_ticks", "QE track.razor(ticks string)", "unverified", "scratch"],
    ["clip_start_write", "trackItem.start = Time", "unverified", "scratch"],
    ["set_value", "component param setValue + readback", "documented", "scratch"],
    ["speed_set", "QE clip.setSpeed", "unverified", "scratch"],
    ["ripple_remove", "trackItem.remove(true, true) closes the gap", "documented", "scratch"],
    ["move", "trackItem.move(Time)", "unverified", "scratch"],
    ["time_varying_first", "setTimeVarying(true) before addKey keeps keys", "unverified", "scratch"],
    ["interp_0", "setInterpolationTypeAtKey code 0 (linear)", "documented", "scratch"],
    ["interp_4", "setInterpolationTypeAtKey code 4 (hold)", "documented", "scratch"],
    ["interp_5", "setInterpolationTypeAtKey code 5 (bezier)", "documented", "scratch"],
    ["interp_6", "setInterpolationTypeAtKey code 6 (time)", "documented", "scratch"],
    ["import_mgt", "sequence.importMGT exists", "documented", "any"],
    ["caption_track", "sequence.createCaptionTrack exists", "unverified", "any"],
    ["encoder_batch", "app.encoder.startBatch exists", "documented", "none"],
    ["encoder_encode", "app.encoder.encodeSequence exists", "documented", "none"],
    ["lut_recipe", "Lumetri Color 'Input LUT' property present", "unverified", "scratch"]
];

function _nimbusPrRun(id, c) {
    switch (id) {
        case "qe_enable": return _nimbusPrQeEnable(c);
        case "qe_sequence": return _nimbusPrQeSequence(c);
        case "razor_timecode": return _nimbusPrRazor(c, "timecode");
        case "razor_ticks": return _nimbusPrRazor(c, "ticks");
        case "clip_start_write": return _nimbusPrStartWrite(c);
        case "set_value": return _nimbusPrSetValue(c);
        case "speed_set": return _nimbusPrSpeed(c);
        case "ripple_remove": return _nimbusPrRipple(c);
        case "move": return _nimbusPrMove(c);
        case "time_varying_first": return _nimbusPrTimeVarying(c);
        case "interp_0": return _nimbusPrInterp(c, 0, 0);
        case "interp_4": return _nimbusPrInterp(c, 4, 1);
        case "interp_5": return _nimbusPrInterp(c, 5, 2);
        case "interp_6": return _nimbusPrInterp(c, 6, 3);
        case "import_mgt": return _nimbusPrTypeof(c, "importMGT");
        case "caption_track": return _nimbusPrTypeof(c, "createCaptionTrack");
        case "encoder_batch": return _nimbusPrTypeof(c, "startBatch");
        case "encoder_encode": return _nimbusPrTypeof(c, "encodeSequence");
        case "lut_recipe": return _nimbusPrLut(c);
    }
    return { ok: null, error: "unknown probe" };
}

function _nimbusPrOk(rows, id) {
    for (var i = 0; i < rows.length; i++) { if (rows[i].id === id) return rows[i].ok; }
    return null;
}

function _nimbusPrRow(rows, id) {
    for (var i = 0; i < rows.length; i++) { if (rows[i].id === id) return rows[i]; }
    return null;
}

// Rung status from the rows: true works, false failed, null untested.
function _nimbusPrDerive(rows) {
    var caps = {}, rungs = {};
    var qeOk = (_nimbusPrOk(rows, "qe_enable") === true && _nimbusPrOk(rows, "qe_sequence") === true);
    var qeOn = _nimbusPrOk(rows, "qe_enable"), qeSeq = _nimbusPrOk(rows, "qe_sequence");
    var qeCap = (qeOn === false || qeSeq === false) ? false : (qeOk ? true : null);
    caps.qe = qeCap;
    rungs.qe = { "native": qeCap };
    var rt = _nimbusPrOk(rows, "razor_timecode"), rk = _nimbusPrOk(rows, "razor_ticks");
    rungs.razor_form = { timecode: rt, ticks: rk, clone_trim: null };
    caps.razor_form = (rt === true) ? "timecode" : ((rk === true) ? "ticks" : null);
    var tcRow = _nimbusPrRow(rows, "razor_timecode");
    caps.razor_tc_sep = (tcRow && tcRow.ok === true && tcRow.detail) ? tcRow.detail : null;
    var simple = [["set_value", "set_value"], ["clip_start_write", "clip_start_write"], ["speed_set", "speed_set"],
                  ["time_varying_first", "time_varying_first"], ["import_mgt", "import_mgt"], ["caption_track", "caption_track"]];
    for (var i = 0; i < simple.length; i++) {
        var v = _nimbusPrOk(rows, simple[i][0]);
        caps[simple[i][1]] = v;
        rungs[simple[i][1]] = { "native": v };
    }
    var tvRow = _nimbusPrRow(rows, "time_varying_first");
    caps.keys_time_base = (tvRow && tvRow.detail) ? tvRow.detail : null;
    var rr = _nimbusPrOk(rows, "ripple_remove"), mv = _nimbusPrOk(rows, "move");
    rungs.ripple_remove = { remove_ripple: rr, move: mv, rewrite: null };
    caps.ripple_remove = (rr === true) ? "remove_ripple" : ((mv === true) ? "move" : "rewrite");
    var mvRow = _nimbusPrRow(rows, "move");
    caps.move_semantics = (mvRow && mvRow.ok === true && mvRow.detail) ? mvRow.detail : null;
    var names = [["linear", 0], ["hold", 4], ["bezier", 5], ["time", 6]];
    var codes = {}, irungs = {};
    for (var k = 0; k < names.length; k++) {
        var ok = _nimbusPrOk(rows, "interp_" + names[k][1]);
        var irow = _nimbusPrRow(rows, "interp_" + names[k][1]);
        // a getter that only answers NaN cannot prove the set, but a set that did not throw still takes the documented code
        codes[names[k][0]] = (ok === true || (ok === null && irow && irow.detail === "unreadable")) ? names[k][1] : null;
        irungs[names[k][0]] = ok;
    }
    caps.interp_codes = codes;
    rungs.interp_codes = irungs;
    var eb = _nimbusPrOk(rows, "encoder_batch"), ee = _nimbusPrOk(rows, "encoder_encode");
    var enc = (eb === true && ee === true) ? true : ((eb === false || ee === false) ? false : null);
    caps.encoder_batch = enc;
    rungs.encoder_batch = { "native": enc };
    var lt = _nimbusPrOk(rows, "lut_recipe");
    caps.lut_recipe = (lt === true) ? "path_index" : null;
    rungs.lut_recipe = { path_index: lt };
    return { caps: caps, rungs: rungs };
}

// nimbusProbe(optionsJson): {known: ["26.0.2|84", ...], force: bool}. When the connected Premiere is in `known` and not
// forced, nothing is touched and {skipped: true, key} comes back (Python already holds that table).
function nimbusProbe(optionsJson) {
    var opts = {};
    try { opts = JSON.parse(String(optionsJson || "{}")) || {}; } catch (e) { return _err("Invalid probe options: " + e.message); }
    var t0 = _nimbusPrMs();
    var version = String(_nimbusTry(function () { return app.version; }, ""));
    var build = String(_nimbusTry(function () { return app.build; }, ""));
    var key = version + "|" + build;
    if (!opts.force && opts.known) {
        for (var q = 0; q < opts.known.length; q++) {
            if (String(opts.known[q]) === key) return _ok({ skipped: true, key: key, version: version, build: build });
        }
    }
    if (!app.project) return _err("No project is open: open a project and recheck");
    var c = { created: false, broken: "" };
    var scratch = { media: "none", created: false, deleted: false, restored: true, error: "" };
    var rows = [];
    var setup = { ok: false, error: "" };
    try {
        // QE first: it needs no scratch sequence for the on/off answer.
        var qeRow = _nimbusPrRowRun("qe_enable", c);
        rows.push(qeRow);
        setup = _nimbusPrSetup(c);
        scratch.media = c.media || "none";
        scratch.error = setup.ok ? "" : setup.error;
        if (setup.ok) { scratch.fps = Math.round(c.fps * 1000) / 1000; scratch.timebase = c.tb; }
        for (var i = 1; i < NIMBUS_PR_PROBES.length; i++) {
            var spec = NIMBUS_PR_PROBES[i];
            var row;
            if (spec[3] === "scratch" && !setup.ok) {
                row = { id: spec[0], label: spec[1], doc: spec[2], ok: null, form: "", error: "untested: " + setup.error, ms: 0 };
            } else {
                row = _nimbusPrRowRun(spec[0], c);
                var keep = (spec[0] === "time_varying_first" || spec[0] === "interp_0" || spec[0] === "interp_4" || spec[0] === "interp_5");
                if (spec[3] === "scratch" && setup.ok && !keep) _nimbusPrReset(c);
            }
            rows.push(row);
        }
    } catch (ex) {
        scratch.error = "probe stopped: " + (ex.message || ex);
    }
    _nimbusPrCleanup(c, scratch);
    var d = _nimbusPrDerive(rows);
    d.caps = _nimbusCapsMerge(d.caps, version, build);
    _nimbusCapsStore(d.caps);
    return _ok({ skipped: false, key: key, version: version, build: build, rows: rows, caps: d.caps, rungs: d.rungs,
                 scratch: scratch, totalMs: _nimbusPrMs() - t0 });
}

function _nimbusCapsMerge(caps, version, build) {
    var out = {};
    for (var k in caps) { if (caps.hasOwnProperty(k)) out[k] = caps[k]; }
    out.version = version;
    out.build = build;
    return out;
}

function _nimbusPrRowRun(id, c) {
    var spec = null;
    for (var i = 0; i < NIMBUS_PR_PROBES.length; i++) { if (NIMBUS_PR_PROBES[i][0] === id) spec = NIMBUS_PR_PROBES[i]; }
    var t = _nimbusPrMs();
    var r;
    try { r = _nimbusPrRun(id, c); } catch (e) { r = { ok: false, error: "threw: " + (e.message || e) }; }
    var row = { id: id, label: spec[1], doc: spec[2], ok: (r.ok === true) ? true : ((r.ok === false) ? false : null),
                form: r.form || "", error: r.error || "", ms: _nimbusPrMs() - t };
    if (r.detail) row.detail = r.detail;
    return row;
}
