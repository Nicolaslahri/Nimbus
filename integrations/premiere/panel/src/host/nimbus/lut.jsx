// Nimbus LUT setter (editing/colorlog.py, premiere.apply_grade, scene_grade, color_grade).
// ES3 ExtendScript. Relies on premiere.jsx (_ok, _err) and 00_core.jsx (_nimbusTry, _nimbusSecs).
//
// Why this file exists: Lumetri's "Input LUT" / "Look" controls are TWO properties each, a hidden string property that
// holds the file path and a dropdown (menu index). Writing a path string straight into the dropdown does nothing
// (premiere.jsx lumetriApplyLUT did exactly that). The working recipe, taken from colormatch.jsx (which follows
// hetpatel-11/adobe_premiere_pro_mcp, MIT, verified on Premiere 23.4+): write the path with a trailing separator
// into the path property, then set the dropdown to index 1 (custom), then read BOTH back.
// Layout, relative to the section header ("Basic Correction" / "Creative"): +1 section toggle, +2 path, +4 dropdown.
// Every lookup that is not documented is marked UNVERIFIED and the result says which lookup hit ("lookup").

var NIMBUS_LUT_MATCH = "AE.ADBE Lumetri";
var NIMBUS_LUT_SLOTS = {
    input: { header: "Basic Correction", menu: "Input LUT", label: "Input LUT", pathNames: ["input lut path", "lut path"] },
    look: { header: "Creative", menu: "Look", label: "Look", pathNames: ["look path", "creative look path"] }
};

function _nimbusLutWin() {
    try { return String($.os).split("Windows").length > 1; } catch (e) { return false; }
}

function _nimbusLutSep() { return _nimbusLutWin() ? "\\" : "/"; }

// Path as Premiere wants it for this OS, with no trailing separator.
function _nimbusLutClean(p) {
    var s = String(p || "");
    if (_nimbusLutWin()) s = s.replace(/\//g, "\\");
    while (s.length > 1 && (s.charAt(s.length - 1) === "/" || s.charAt(s.length - 1) === "\\")) s = s.substring(0, s.length - 1);
    return s;
}

// Same text for comparing two paths (slashes and case do not matter to the comparison).
function _nimbusLutKey(p) {
    return _nimbusLutClean(p).replace(/\\/g, "/").toLowerCase();
}

function _nimbusLutBase(p) {
    var s = String(p || "").replace(/\\/g, "/");
    var i = s.lastIndexOf("/");
    return i >= 0 ? s.substring(i + 1) : s;
}

function _nimbusLutExtOk(p) {
    return /\.(cube|look|3dl)$/i.test(String(p || ""));
}

function _nimbusLutVal(p) {
    if (!p) return null;
    try { var v = p.getValue(); return (v === undefined) ? null : v; } catch (e) { return null; }
}

function _nimbusLutFail(slot, error, extra) {
    var out = { ok: false, verified: false, slot: slot, shows: "", error: error };
    if (extra) { for (var k in extra) { if (extra.hasOwnProperty(k)) out[k] = extra[k]; } }
    return out;
}

// Lumetri on a clip: matchName first, display name only when the matchName is unreadable.
function _nimbusLutFind(clip) {
    var comps = _nimbusTry(function () { return clip.components; }, null);
    if (!comps) return null;
    var byName = null;
    for (var i = 0; i < comps.numItems; i++) {
        var mn = String(_nimbusTry(function () { return comps[i].matchName; }, ""));
        if (mn === NIMBUS_LUT_MATCH) return comps[i];
        if (!byName && mn === "" && String(_nimbusTry(function () { return comps[i].displayName; }, "")) === "Lumetri Color") byName = comps[i];
    }
    return byName;
}

// Add Lumetri Color through the QE DOM (the only way to add an effect); the QE item is matched by start time.
function _nimbusLutAdd(clip) {
    try {
        var seq = app.project.activeSequence;
        var want = _nimbusSecs(clip.start), t = -1, c = -1;
        for (var a = 0; a < seq.videoTracks.numTracks && t < 0; a++) {
            var tr = seq.videoTracks[a];
            for (var b = 0; b < tr.clips.numItems; b++) {
                var k = tr.clips[b];
                if (String(k.name) === String(clip.name) && Math.abs(_nimbusSecs(k.start) - want) < 0.05) { t = a; c = b; break; }
            }
        }
        if (t < 0) return false;
        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        var qeTrack = qeSeq ? qeSeq.getVideoTrackAt(t) : null;
        if (!qeTrack) return false;
        var item = null;
        for (var i = 0; i < qeTrack.numItems; i++) {
            var it = _nimbusTry(function () { return qeTrack.getItemAt(i); }, null);
            if (!it) continue;
            var secs = _nimbusTry(function () { return Number(it.start.secs); }, -1);
            if (secs >= 0 && Math.abs(secs - want) < 0.05) { item = it; break; }
        }
        if (!item) item = qeTrack.getItemAt(c);
        var fx = qe.project.getVideoEffectByName("Lumetri Color");
        if (!item || !fx) return false;
        item.addVideoEffect(fx);
        return true;
    } catch (e) { return false; }
}

// Find the three properties of a slot. lookup says how: "name" (dropdown by display name, path by name or two
// before the dropdown) or "offset" (everything by distance from the section header: UNVERIFIED on versions
// other than the ones colormatch.jsx was proven on). Offsets are the last resort, never the first.
function _nimbusLutLocate(comp, slot) {
    var spec = NIMBUS_LUT_SLOTS[slot];
    var props = comp.properties, n = Number(_nimbusTry(function () { return props.numItems; }, 0));
    var header = -1, i;
    for (i = 0; i < n; i++) {
        if (String(_nimbusTry(function () { return props[i].displayName; }, "")) === spec.header) { header = i; break; }
    }
    var menuIdx = -1;
    for (i = header >= 0 ? header + 1 : 0; i < n; i++) {
        var dn = String(_nimbusTry(function () { return props[i].displayName; }, ""));
        if (dn === spec.menu) {
            var v = _nimbusLutVal(props[i]);
            if (v === null || typeof v === "number") { menuIdx = i; break; }
        }
    }
    var lookup = "name";
    if (menuIdx < 0 && header >= 0 && header + 4 < n) {
        menuIdx = header + 4; lookup = "offset";
        if (String(_nimbusTry(function () { return props[menuIdx].displayName; }, "")) !== spec.menu) {
            return { error: "Lumetri " + spec.label + " is not where this Premiere keeps it" };
        }
    }
    if (menuIdx < 0) return { error: "this Lumetri Color has no " + spec.label + " control" };
    var pathIdx = -1;
    for (i = 0; i < n; i++) {
        var pn = String(_nimbusTry(function () { return props[i].displayName; }, "")).toLowerCase();
        for (var k = 0; k < spec.pathNames.length; k++) { if (pn === spec.pathNames[k]) pathIdx = i; }
    }
    if (pathIdx < 0) { pathIdx = menuIdx - 2; if (lookup === "name") lookup = "name+relative"; }
    if (pathIdx < 0 || pathIdx >= n) return { error: "Lumetri " + spec.label + " has no path property in this Premiere" };
    var pv = _nimbusLutVal(props[pathIdx]);
    // A property found by name may read back null; one guessed from its distance to the dropdown must already hold a
    // string, or we would write a path into some unrelated control (research: Look may have no path property at all).
    if (pv !== null && typeof pv !== "string") return { error: "Lumetri " + spec.label + " path property is not where this Premiere keeps it" };
    if (lookup !== "name" && typeof pv !== "string") return { error: "Lumetri " + spec.label + " has no readable path property in this Premiere" };
    var toggle = (header >= 0 && header + 1 < n && header + 1 !== pathIdx) ? props[header + 1] : null;   // UNVERIFIED for Creative
    var tv = _nimbusLutVal(toggle);
    if (toggle && tv !== null && typeof tv !== "number" && typeof tv !== "boolean") toggle = null;   // not a switch: leave it alone
    return { menu: props[menuIdx], path: props[pathIdx], toggle: toggle, menuIdx: menuIdx, pathIdx: pathIdx, lookup: lookup };
}

// What a slot shows now: {menu, path, shows}. shows is the file name when the dropdown is on custom, else the index.
function _nimbusLutRead(comp, slot) {
    var loc = _nimbusLutLocate(comp, slot);
    if (loc.error) return { ok: false, error: loc.error };
    var menu = _nimbusLutVal(loc.menu), path = _nimbusLutVal(loc.path);
    menu = (menu === null) ? 0 : Number(menu);
    path = (path === null) ? "" : String(path);
    return { ok: true, menu: menu, path: path, lookup: loc.lookup, shows: menu === 1 ? _nimbusLutBase(_nimbusLutClean(path)) : (menu === 0 ? "" : "menu " + menu) };
}

// Put a LUT file on a clip's Lumetri slot ("input" = Basic Correction > Input LUT, "look" = Creative > Look) and
// read both properties back. {ok, verified, slot, shows, error, lookup, added, before}. ok: every write was accepted.
// verified: the readback names this file with the dropdown on custom. Never throws.
function _nimbusLutSet(clip, slot, lutPath) {
    try {
        slot = (slot === "look") ? "look" : "input";
        var raw = String(lutPath || "");
        if (!raw) return _nimbusLutFail(slot, "LUT path is required");
        var cleaned = _nimbusLutClean(raw);
        if (!_nimbusLutExtOk(cleaned)) return _nimbusLutFail(slot, "not a LUT file (need .cube, .look or .3dl): " + _nimbusLutBase(cleaned));
        var f = new File(cleaned);
        if (!f.exists) return _nimbusLutFail(slot, "LUT file not found: " + cleaned);
        var comp = _nimbusLutFind(clip), added = false;
        if (!comp) {
            if (_nimbusLutAdd(clip)) { comp = _nimbusLutFind(clip); added = !!comp; }
            if (!comp) return _nimbusLutFail(slot, "could not add Lumetri Color to this clip");
        }
        var loc = _nimbusLutLocate(comp, slot);
        if (loc.error) return _nimbusLutFail(slot, loc.error, { added: added });
        var beforeMenu = _nimbusLutVal(loc.menu), beforePath = _nimbusLutVal(loc.path);
        var out = { slot: slot, lookup: loc.lookup, added: added, before: beforeMenu === 1 ? String(beforePath || "") : "" };
        if (loc.toggle) { try { loc.toggle.setValue(1, true); out.toggled = true; } catch (e0) { out.toggled = false; } }
        try { loc.path.setValue(cleaned + _nimbusLutSep(), true); }
        catch (e1) { out.ok = false; out.verified = false; out.shows = ""; out.error = "Could not set the LUT path: " + e1; return out; }
        try { loc.menu.setValue(1, true); }
        catch (e2) {
            try { loc.path.setValue(beforePath === null ? "" : String(beforePath), true); } catch (e3) {}   // do not leave a half-set slot
            out.ok = false; out.verified = false; out.shows = ""; out.error = "Could not select the custom " + NIMBUS_LUT_SLOTS[slot].label + ": " + e2; return out;
        }
        var after = _nimbusLutRead(comp, slot);
        out.ok = true;
        out.shows = after.ok ? after.shows : "";
        out.menu = after.menu; out.path = after.path;
        out.verified = !!(after.ok && after.menu === 1 && _nimbusLutKey(after.path) === _nimbusLutKey(cleaned));
        if (!out.verified) {
            out.error = "unverified: Premiere took the writes but " + NIMBUS_LUT_SLOTS[slot].label + " reads " +
                (after.ok ? (after.menu === 1 ? "'" + after.shows + "'" : "dropdown " + after.menu) : "back nothing") + " instead of " + _nimbusLutBase(cleaned);
        }
        return out;
    } catch (e) { return _nimbusLutFail(slot === "look" ? "look" : "input", "LUT set failed: " + (e.message || e)); }
}

// Switch a slot back to None and empty its path; read back. {ok, verified, slot, shows}.
function _nimbusLutClear(clip, slot) {
    try {
        slot = (slot === "look") ? "look" : "input";
        var comp = _nimbusLutFind(clip);
        if (!comp) return { ok: true, verified: true, slot: slot, shows: "", skipped: "no Lumetri" };
        var loc = _nimbusLutLocate(comp, slot);
        if (loc.error) return _nimbusLutFail(slot, loc.error);
        try { loc.menu.setValue(0, true); loc.path.setValue("", true); } catch (e1) { return _nimbusLutFail(slot, "Could not clear the " + NIMBUS_LUT_SLOTS[slot].label + ": " + e1); }
        var after = _nimbusLutRead(comp, slot);
        var good = !!(after.ok && after.menu === 0);
        var out = { ok: good, verified: good, slot: slot, shows: good ? "" : after.shows, lookup: loc.lookup };
        if (!good) out.error = "Premiere kept the " + NIMBUS_LUT_SLOTS[slot].label + " switched on";
        return out;
    } catch (e) { return _nimbusLutFail(slot, "LUT clear failed: " + (e.message || e)); }
}

function _nimbusLutClipAt(trackIndex, clipIndex) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return { error: "No active sequence" };
    var t = parseInt(trackIndex, 10) || 0, c = parseInt(clipIndex, 10) || 0;
    if (t >= seq.videoTracks.numTracks) return { error: "Video track V" + (t + 1) + " does not exist" };
    var tr = seq.videoTracks[t];
    if (!tr.clips || c >= tr.clips.numItems) return { error: "Clip " + c + " is not on V" + (t + 1) };
    return { clip: tr.clips[c], t: t, c: c };
}

// Re-declared over premiere.jsx (same name and parameters; the last declaration wins), so premiere.apply_grade,
// scene_grade and color_grade get the two-property recipe without edits.
function lumetriApplyLUT(trackIndex, clipIndex, lutPath) {
    try {
        if (!app.project) return _err("No project is open");
        var at = _nimbusLutClipAt(trackIndex, clipIndex);
        if (at.error) return _err(at.error);
        var r = _nimbusLutSet(at.clip, "input", lutPath);
        if (!r.ok || !r.verified) return _err("lumetriApplyLUT: " + r.error);
        return _ok({ trackIndex: at.t, clipIndex: at.c, lutPath: String(lutPath), verified: true, shows: r.shows, slot: r.slot, lookup: r.lookup });
    } catch (e) { return _err("lumetriApplyLUT failed: " + e.message); }
}

// Same fix for removal (premiere.jsx wrote "" into the dropdown, which does nothing).
function lumetriRemoveLUT(trackIndex, clipIndex) {
    try {
        if (!app.project) return _err("No project is open");
        var at = _nimbusLutClipAt(trackIndex, clipIndex);
        if (at.error) return _err(at.error);
        var r = _nimbusLutClear(at.clip, "input");
        if (!r.ok) return _err("lumetriRemoveLUT: " + r.error);
        return _ok({ trackIndex: at.t, clipIndex: at.c, lutRemoved: true });
    } catch (e) { return _err("lumetriRemoveLUT failed: " + e.message); }
}

// Read-only probe for the capability table: which lookup hits for each slot on a clip that has Lumetri.
function nimbusLutProbe(trackIndex, clipIndex) {
    try {
        var at = _nimbusLutClipAt(trackIndex, clipIndex);
        if (at.error) return _err(at.error);
        var comp = _nimbusLutFind(at.clip);
        if (!comp) return _ok({ hasLumetri: false });
        var rows = {};
        var names = ["input", "look"];
        for (var i = 0; i < names.length; i++) {
            var r = _nimbusLutRead(comp, names[i]);
            rows[names[i]] = r.ok ? { ok: true, lookup: r.lookup, menu: r.menu, shows: r.shows } : { ok: false, error: r.error };
        }
        return _ok({ hasLumetri: true, slots: rows, recipe: "path_index" });
    } catch (e) { return _err("nimbusLutProbe failed: " + e.message); }
}

// Clear one slot ("input" | "look") on a clip: used by the smoke script to leave the scratch clip as it found it.
function nimbusLutClearSlot(trackIndex, clipIndex, slot) {
    try {
        var at = _nimbusLutClipAt(trackIndex, clipIndex);
        if (at.error) return _err(at.error);
        var r = _nimbusLutClear(at.clip, slot);
        if (!r.ok) return _err("nimbusLutClearSlot: " + r.error);
        return _ok({ trackIndex: at.t, clipIndex: at.c, slot: r.slot, cleared: true });
    } catch (e) { return _err("nimbusLutClearSlot failed: " + e.message); }
}
