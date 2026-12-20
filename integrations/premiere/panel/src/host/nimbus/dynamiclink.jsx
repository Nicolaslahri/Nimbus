// Nimbus Dynamic Link / After Effects (editing/aelink.py). ES3 ExtendScript, loaded after premiere.jsx, so every function
// below that shares a name with one in premiere.jsx wins (mcpDispatch looks names up with eval; last declaration wins).
//
// What is real and what is not (Adobe documents no public "Replace With After Effects Composition" call):
//   - sendToAfterEffects no longer pretends: it used to make a blank comp through BridgeTalk with the item name pasted
//     unescaped into script text. Use nimbusAeHandoff: it collects the clips and Python writes pr2ae-<id>.json for the
//     After Effects side to pick up.
//   - importAEComps(path, [names], bin) / importAllAEComps(path, bin) are in the Premiere scripting reference but were
//     never run against a live Premiere here: UNVERIFIED, typeof-guarded, and listed by nimbusDlCaps (smoke check).
//   - Dynamic Link items report the .aep as their media path: UNVERIFIED. Matching is by exact extension (.aep/.aepx),
//     so "x.aep.bak" and "my.aeps" are never taken for a link, and every bin is walked, not just the top level.
// Nothing here builds script text for another app: names and paths only travel as data.

function _nimbusDlHas(obj, name) {
    try { var t = typeof obj[name]; return t === "function" || t === "object"; } catch (e) { return false; }
}

function _nimbusDlIsBin(item) {
    try { return item.type === ProjectItemType.BIN; } catch (e) { return false; }
}

// Exactly .aep or .aepx (any case), nothing after it.
function _nimbusDlIsAe(path) {
    var p = String(path || "").toLowerCase();
    var i = p.lastIndexOf(".");
    if (i < 0) return false;
    var ext = p.substring(i);
    if (ext !== ".aep" && ext !== ".aepx") return false;
    return p.length > ext.length && p.charAt(i - 1) !== "/" && p.charAt(i - 1) !== "\\";
}

function _nimbusDlMediaPath(item) {
    var p = "";
    try { p = String(item.getMediaPath() || ""); } catch (e) { p = ""; }
    return p;
}

function _nimbusDlKey(path) {
    return String(path || "").toLowerCase().replace(/\\/g, "/");
}

// Every non-bin item of the project, depth first through all bins (guarded depth). Each entry:
// {item, index (position in this flat list), bin (path of bin names like "Footage/AE"), parent, parentIndex}.
function _nimbusDlWalk(bin, path, out, depth) {
    if (depth > 24) return out;
    var kids = null;
    try { kids = bin.children; } catch (e) { kids = null; }
    if (!kids) return out;
    var n = 0;
    try { n = kids.numItems; } catch (e2) { n = 0; }
    for (var i = 0; i < n; i++) {
        var item = kids[i];
        if (!item) continue;
        if (_nimbusDlIsBin(item)) {
            _nimbusDlWalk(item, path ? path + "/" + String(item.name) : String(item.name), out, depth + 1);
        } else {
            out.push({ item: item, index: out.length, bin: path, parent: bin, parentIndex: i });
        }
    }
    return out;
}

function _nimbusDlFindBin(root, name, depth) {
    if (depth > 24) return null;
    for (var i = 0; i < root.children.numItems; i++) {
        var ch = root.children[i];
        if (ch && _nimbusDlIsBin(ch)) {
            if (String(ch.name) === name) return ch;
            var deeper = _nimbusDlFindBin(ch, name, depth + 1);
            if (deeper) return deeper;
        }
    }
    return null;
}

// The bin called name (found anywhere, created at the top when missing); the root when name is empty.
// info (optional object) gets info.created = true when a new bin was made: creating a bin is its own undo step.
function _nimbusDlBin(name, info) {
    var root = app.project.rootItem;
    name = String(name || "");
    if (name === "" || name === "root") return root;
    var found = _nimbusDlFindBin(root, name, 0);
    if (found) return found;
    var made = null;
    try { made = root.createBin(name); } catch (e) { made = null; }
    if (made) { if (info) info.created = true; return made; }
    found = _nimbusDlFindBin(root, name, 0);
    if (found && info) info.created = true;
    return found;
}

function _nimbusDlLinked() {
    var all = _nimbusDlWalk(app.project.rootItem, "", [], 0);
    var rows = [];
    for (var i = 0; i < all.length; i++) {
        var p = _nimbusDlMediaPath(all[i].item);
        if (p && _nimbusDlIsAe(p)) rows.push({ entry: all[i], mediaPath: p });
    }
    return { scanned: all.length, rows: rows };
}

function _nimbusDlNow() { return (new Date()).getTime(); }

// ---------------------------------------------------------------- capability probe (smoke + P01)

// Which Dynamic Link calls this Premiere has, as typeof strings, plus the scan time over the real project.
function nimbusDlCaps() {
    try {
        var t0 = _nimbusDlNow();
        var caps = {
            importAEComps: "absent", importAllAEComps: "absent", refreshMedia: "absent", createBin: "absent",
            hasProject: !!app.project
        };
        if (app.project) {
            caps.importAEComps = _nimbusDlHas(app.project, "importAEComps") ? typeof app.project.importAEComps : "absent";
            caps.importAllAEComps = _nimbusDlHas(app.project, "importAllAEComps") ? typeof app.project.importAllAEComps : "absent";
            caps.createBin = _nimbusDlHas(app.project.rootItem, "createBin") ? "function" : "absent";
            var all = _nimbusDlWalk(app.project.rootItem, "", [], 0);
            caps.items = all.length;
            for (var i = 0; i < all.length; i++) {
                if (_nimbusDlHas(all[i].item, "refreshMedia")) { caps.refreshMedia = "function"; break; }
            }
        }
        caps.scanMs = _nimbusDlNow() - t0;
        return _ok(caps);
    } catch (e) { return _err("nimbusDlCaps failed: " + e.message); }
}

// ---------------------------------------------------------------- send to After Effects

function sendToAfterEffects(projectItemIndex) {
    // The old version made an empty comp through BridgeTalk and reported success. There is no public API for
    // Replace With After Effects Composition, so say so instead of faking it.
    return _err("sendToAfterEffects is not available: Premiere has no scripting call for it. Use nimbusAeHandoff (Nimbus writes a handoff file that After Effects picks up)");
}

function _nimbusDlSeqInfo(seq) {
    var timebase = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = timebase > 0 ? 254016000000 / timebase : 30;
    var settings = _nimbusTry(function () { return seq.getSettings(); }, null);
    return {
        name: String(_nimbusTry(function () { return seq.name; }, "")),
        fps: Math.round(fps * 1000) / 1000,
        width: Number(_nimbusTry(function () { return settings.videoFrameWidth; }, _nimbusTry(function () { return seq.frameSizeHorizontal; }, 0))),
        height: Number(_nimbusTry(function () { return settings.videoFrameHeight; }, _nimbusTry(function () { return seq.frameSizeVertical; }, 0)))
    };
}

function _nimbusDlClipRow(clip, trackIndex) {
    var item = _nimbusTry(function () { return clip.projectItem; }, null);
    return {
        name: String(_nimbusTry(function () { return clip.name; }, "")),
        mediaPath: String(_nimbusTry(function () { return item ? item.getMediaPath() : ""; }, "")),
        inPoint: _nimbusSecs(_nimbusTry(function () { return clip.inPoint; }, 0)),
        outPoint: _nimbusSecs(_nimbusTry(function () { return clip.outPoint; }, 0)),
        start: _nimbusSecs(_nimbusTry(function () { return clip.start; }, 0)),
        end: _nimbusSecs(_nimbusTry(function () { return clip.end; }, 0)),
        track: trackIndex,
        trackType: "video"
    };
}

// selectionJson: {"scope":"auto"|"selected"|"playhead"|"all", "clips":[{"track":0,"index":2}]} ("clips" wins when given).
// Returns {premiereProject, sequence:{name,fps,width,height}, clips:[...], skipped:[names without a media file], source}.
// Read only: Python writes the pr2ae-<id>.json file.
function nimbusAeHandoff(selectionJson) {
    try {
        var sel = {};
        try { sel = JSON.parse(String(selectionJson || "{}")) || {}; } catch (pe) { return _err("Invalid selection: " + pe.message); }
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        var scope = String(sel.scope || "auto");
        var picked = [];   // {clip, track}
        var source = scope;
        var tracks = seq.videoTracks;
        var t, i;
        if (sel.clips && sel.clips.length) {
            source = "explicit";
            for (i = 0; i < sel.clips.length; i++) {
                var w = sel.clips[i];
                var ti = parseInt(w.track, 10), ci = parseInt(w.index, 10);
                if (isNaN(ti) || isNaN(ci) || ti < 0 || ti >= tracks.numTracks) return _err("Video track out of range: " + w.track);
                if (ci < 0 || ci >= tracks[ti].clips.numItems) return _err("Clip index out of range on V" + (ti + 1));
                picked.push({ clip: tracks[ti].clips[ci], track: ti });
            }
        } else {
            if (scope === "auto" || scope === "selected" || scope === "all") {
                for (t = 0; t < tracks.numTracks; t++) {
                    for (i = 0; i < tracks[t].clips.numItems; i++) {
                        var c = tracks[t].clips[i];
                        if (scope === "all" || _nimbusTry(function () { return c.isSelected(); }, false)) picked.push({ clip: c, track: t });
                    }
                }
                if (scope === "all") source = "all";
                else if (picked.length) source = "selected";
            }
            if (!picked.length && scope !== "selected" && scope !== "all") {
                var ph = _nimbusSecs(_nimbusTry(function () { return seq.getPlayerPosition(); }, 0));
                for (t = tracks.numTracks - 1; t >= 0 && !picked.length; t--) {   // topmost clip under the playhead
                    for (i = 0; i < tracks[t].clips.numItems; i++) {
                        var pc = tracks[t].clips[i];
                        if (_nimbusSecs(pc.start) - 0.0005 <= ph && ph < _nimbusSecs(pc.end) - 0.0005) { picked.push({ clip: pc, track: t }); break; }
                    }
                }
                source = "playhead";
            }
        }
        if (!picked.length) return _err("Select a clip (or put the playhead over one) first");
        var clips = [], skipped = [];
        for (i = 0; i < picked.length; i++) {
            var row = _nimbusDlClipRow(picked[i].clip, picked[i].track);
            if (!row.mediaPath) { skipped.push(row.name); continue; }
            clips.push(row);
        }
        if (!clips.length) return _err("None of the clips has a media file After Effects could open (" + skipped.join(", ") + ")");
        return _ok({
            premiereProject: String(_nimbusTry(function () { return app.project.path; }, "")),
            sequence: _nimbusDlSeqInfo(seq),
            clips: clips, skipped: skipped, source: source
        });
    } catch (e) { return _err("nimbusAeHandoff failed: " + e.message); }
}

// ---------------------------------------------------------------- import comps

function _nimbusDlCount(bin) { return _nimbusDlWalk(bin, "", [], 0).length; }

function _nimbusDlNames(bin) {
    var all = _nimbusDlWalk(bin, "", [], 0), names = [];
    for (var i = 0; i < all.length; i++) names.push(String(all[i].item.name));
    return names;
}

function _nimbusDlNewNames(before, after) {
    var used = {}, fresh = [], i;
    for (i = 0; i < before.length; i++) used[before[i]] = (used[before[i]] || 0) + 1;
    for (i = 0; i < after.length; i++) {
        if (used[after[i]]) used[after[i]]--;
        else fresh.push(after[i]);
    }
    return fresh;
}

function importAEComp(aepPath, compName, targetBin) {
    try {
        if (!app.project) return _err("No project is open");
        aepPath = String(aepPath || "");
        compName = String(compName || "");
        if (aepPath === "") return _err("aepPath is required");
        if (compName === "") return _err("compName is required");
        if (!_nimbusDlIsAe(aepPath)) return _err("aepPath must be a .aep or .aepx file: " + aepPath);
        var f = new File(aepPath);
        if (!f.exists) return _err("The After Effects project is missing: " + aepPath);
        // UNVERIFIED: Project.importAEComps(path, compNames[], targetBin) from the Premiere scripting reference.
        if (!_nimbusDlHas(app.project, "importAEComps")) return _err("This Premiere has no importAEComps (cannot pick one comp). Import the whole project with importAllAEComps");
        var binInfo = { created: false };
        var bin = _nimbusDlBin(targetBin, binInfo);
        if (!bin) return _err("Could not find or create the bin " + targetBin);
        var before = _nimbusDlNames(app.project.rootItem);
        var ok = false;
        try { ok = app.project.importAEComps(f.fsName, [compName], bin); }
        catch (ie) { return _err("Premiere could not import comp " + compName + ": " + ie.message); }
        if (ok === false) return _err("Premiere did not import comp " + compName + " (is the name exact? it is case sensitive)");
        var fresh = _nimbusDlNewNames(before, _nimbusDlNames(app.project.rootItem));
        return _ok({
            aepPath: aepPath, compName: compName, targetBin: String(targetBin || "root"),
            imported: fresh.length, newItems: fresh, verified: fresh.length > 0, returned: String(ok),
            undoSteps: (fresh.length > 0 ? 1 : 0) + (binInfo.created ? 1 : 0),
            status: fresh.length > 0 ? "ae_comp_imported" : "ae_comp_import_unconfirmed"
        });
    } catch (e) { return _err("importAEComp failed: " + e.message); }
}

// compNamesJson (optional): JSON array of comp names to import; empty imports every comp of the project.
function importAllAEComps(aepPath, targetBin, compNamesJson) {
    try {
        if (!app.project) return _err("No project is open");
        aepPath = String(aepPath || "");
        if (aepPath === "") return _err("aepPath is required");
        if (!_nimbusDlIsAe(aepPath)) return _err("aepPath must be a .aep or .aepx file: " + aepPath);
        var f = new File(aepPath);
        if (!f.exists) return _err("The After Effects project is missing: " + aepPath);
        var names = null;
        if (compNamesJson) {
            try { names = JSON.parse(String(compNamesJson)); } catch (pe) { return _err("Invalid comp names: " + pe.message); }
        }
        var binInfo = { created: false };
        var bin = _nimbusDlBin(targetBin, binInfo);
        if (!bin) return _err("Could not find or create the bin " + targetBin);
        var before = _nimbusDlNames(app.project.rootItem);
        var ok = false;
        try {
            // UNVERIFIED: Project.importAllAEComps(path, targetBin) and Project.importAEComps(path, names[], targetBin).
            if (names && names.length) {
                if (!_nimbusDlHas(app.project, "importAEComps")) return _err("This Premiere has no importAEComps");
                ok = app.project.importAEComps(f.fsName, names, bin);
            } else if (_nimbusDlHas(app.project, "importAllAEComps")) {
                ok = app.project.importAllAEComps(f.fsName, bin);
            } else {
                return _err("This Premiere has no importAllAEComps and no comp list was given");
            }
        } catch (ie) { return _err("Premiere could not import the comps: " + ie.message); }
        if (ok === false) return _err("Premiere did not import the comps of " + aepPath);
        var fresh = _nimbusDlNewNames(before, _nimbusDlNames(app.project.rootItem));
        return _ok({
            aepPath: aepPath, targetBin: String(targetBin || "root"),
            imported: fresh.length, newItems: fresh, verified: fresh.length > 0, returned: String(ok),
            undoSteps: (fresh.length > 0 ? 1 : 0) + (binInfo.created ? 1 : 0),
            status: fresh.length > 0 ? "all_ae_comps_imported" : "ae_comp_import_unconfirmed"
        });
    } catch (e) { return _err("importAllAEComps failed: " + e.message); }
}

// ---------------------------------------------------------------- status / refresh (whole bin tree)

function getDynamicLinkStatus() {
    try {
        if (!app.project) return _err("No project is open");
        var t0 = _nimbusDlNow();
        var scan = _nimbusDlLinked();
        var linked = [];
        for (var i = 0; i < scan.rows.length; i++) {
            var r = scan.rows[i];
            linked.push({
                index: r.entry.index, name: String(r.entry.item.name), mediaPath: r.mediaPath, bin: r.entry.bin,
                nodeId: String(_nimbusTry(function () { return r.entry.item.nodeId; }, "")),
                offline: !!_nimbusTry(function () { return r.entry.item.isOffline(); }, false),
                type: "dynamic_link"
            });
        }
        return _ok({
            dynamicLinkCount: linked.length, linkedItems: linked, scanned: scan.scanned,
            scanMs: _nimbusDlNow() - t0, status: linked.length > 0 ? "active" : "no_dynamic_links"
        });
    } catch (e) { return _err("getDynamicLinkStatus failed: " + e.message); }
}

// projectItemIndex: the "index" getDynamicLinkStatus reports (position in the walk of every bin, bins not counted).
function refreshAEComp(projectItemIndex) {
    try {
        if (!app.project) return _err("No project is open");
        projectItemIndex = parseInt(projectItemIndex, 10);
        if (isNaN(projectItemIndex) || projectItemIndex < 0) return _err("Invalid projectItemIndex");
        var all = _nimbusDlWalk(app.project.rootItem, "", [], 0);
        if (projectItemIndex >= all.length) return _err("Project item index out of range");
        var item = all[projectItemIndex].item;
        var p = _nimbusDlMediaPath(item);
        if (!_nimbusDlIsAe(p)) return _err("Item " + projectItemIndex + " (" + String(item.name) + ") is not an After Effects link");
        if (!_nimbusDlHas(item, "refreshMedia")) return _err("This Premiere cannot refresh media from a script");
        item.refreshMedia();
        return _ok({ projectItemIndex: projectItemIndex, itemName: String(item.name), mediaPath: p, status: "ae_comp_refreshed" });
    } catch (e) { return _err("refreshAEComp failed: " + e.message); }
}

function refreshAllDynamicLinks() {
    try {
        if (!app.project) return _err("No project is open");
        var scan = _nimbusDlLinked();
        var refreshed = 0, failed = [];
        for (var i = 0; i < scan.rows.length; i++) {
            var it = scan.rows[i].entry.item;
            try {
                if (!_nimbusDlHas(it, "refreshMedia")) throw new Error("no refreshMedia");
                it.refreshMedia();
                refreshed++;
            } catch (re) { failed.push(String(it.name)); }
        }
        return _ok({
            refreshedCount: refreshed, linked: scan.rows.length, failed: failed, scanned: scan.scanned,
            status: scan.rows.length === 0 ? "no_dynamic_links" : (failed.length ? "dynamic_links_partly_refreshed" : "dynamic_links_refreshed")
        });
    } catch (e) { return _err("refreshAllDynamicLinks failed: " + e.message); }
}

// ---------------------------------------------------------------- place an After Effects render

function _nimbusDlFindByPath(bin, key) {
    var all = _nimbusDlWalk(bin, "", [], 0);
    for (var i = 0; i < all.length; i++) {
        var p = _nimbusDlMediaPath(all[i].item);
        if (p && _nimbusDlKey(p) === key) return all[i].item;
    }
    return null;
}

function _nimbusDlFree(track, a, b) {
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        var s = _nimbusSecs(c.start), e = _nimbusSecs(c.end);
        if (s < b - 0.001 && e > a + 0.001) return false;
    }
    return true;
}

function _nimbusDlEnsureTrack(seq, index) {
    var first = seq.videoTracks.numTracks;
    if (first > index) return 0;
    if (index + 1 - first > 12) return -1;
    try {
        app.enableQE();
        var q = qe.project.getActiveSequence();
        q.addTracks(index + 1 - first, first, 0, 1, 0, 0, 0);   // UNVERIFIED argument order, same call titles.jsx uses
    } catch (e0) { }
    var guard = 0;
    while (seq.videoTracks.numTracks <= index && guard < 12) {
        var before = seq.videoTracks.numTracks;
        try { addVideoTrack(""); } catch (e) { return -1; }
        if (seq.videoTracks.numTracks <= before) return -1;
        guard++;
    }
    return seq.videoTracks.numTracks > index ? seq.videoTracks.numTracks - first : -1;
}

// Import the render (once per file) into bin and overwrite it onto the first unlocked video track with room, above
// `track` (the source clip's track; -1/empty = above the highest clip under placeAt). seconds <= 0: the file's own length.
// An AE render is picture only; a file that carries audio would also land on A1.
function nimbusAePlace(path, bin, placeAt, track, seconds, label) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        path = String(path || "");
        var at = Number(placeAt);
        if (isNaN(at) || at < 0) return _err("placeAt must be a time in seconds, 0 or more");
        var file = new File(path);
        if (!file.exists) return _err("The After Effects render is missing: " + path);
        var binInfo = { created: false };
        var binItem = _nimbusDlBin(String(bin || "After Effects Renders"), binInfo);
        if (!binItem) return _err("Could not create the After Effects Renders bin");

        var key = _nimbusDlKey(file.fsName);
        var item = _nimbusDlFindByPath(binItem, key);
        var imported = false;
        if (!item) {
            var beforeNames = _nimbusDlNames(binItem);
            try { app.project.importFiles([file.fsName], true, binItem, false); }
            catch (ie) { return _err("Premiere could not import the render: " + ie.message); }
            item = _nimbusDlFindByPath(binItem, key);
            if (!item) {
                // Premiere may report the media path differently (8.3 names, case, drive mapping): take the one new
                // item whose name is the file name (with or without extension).
                var fresh = _nimbusDlNewNames(beforeNames, _nimbusDlNames(binItem));
                var fbase = String(file.name || "").toLowerCase();
                var fstem = fbase.lastIndexOf(".") > 0 ? fbase.substring(0, fbase.lastIndexOf(".")) : fbase;
                var all = _nimbusDlWalk(binItem, "", [], 0);
                for (var k = 0; k < all.length && !item; k++) {
                    var nm = String(all[k].item.name).toLowerCase();
                    var isNew = false;
                    for (var q = 0; q < fresh.length; q++) if (fresh[q] === String(all[k].item.name)) isNew = true;
                    if (isNew && (nm === fbase || nm === fstem)) item = all[k].item;
                }
            }
            if (!item) return _err("Premiere imported the render but it is not in the bin " + String(bin));
            imported = true;
        }
        var span = Number(seconds);
        if (isNaN(span) || span <= 0) {
            span = 0;
            try { span = _nimbusSecs(item.getOutPoint()) - _nimbusSecs(item.getInPoint()); } catch (de) { span = 0; }
            if (!(span > 0)) span = 3;
        }

        var base = parseInt(track, 10);
        var t;
        if (isNaN(base) || base < 0) {   // no source track: go above whatever is under the placement time
            base = -1;
            for (t = 0; t < seq.videoTracks.numTracks; t++) {
                if (!_nimbusDlFree(seq.videoTracks[t], at, at + 0.04)) base = t;
            }
        }
        var cand = base + 1;
        while (cand < seq.videoTracks.numTracks) {
            var tr0 = seq.videoTracks[cand];
            if (!_nimbusTry(function () { return tr0.isLocked(); }, false) && _nimbusDlFree(tr0, at, at + span)) break;
            cand++;
        }
        var added = _nimbusDlEnsureTrack(seq, cand);
        if (added < 0) return _err("Could not add video track V" + (cand + 1));

        var tr = seq.videoTracks[cand];
        try { seq.overwriteClip(item, _secondsToTime(at), cand, 0); }
        catch (oe) { return _err("Premiere refused to place the render: " + oe.message); }

        var found = null, foundIndex = -1;
        for (var i = 0; i < tr.clips.numItems; i++) {
            if (Math.abs(_nimbusSecs(tr.clips[i].start) - at) <= 0.05) { found = tr.clips[i]; foundIndex = i; }
        }
        if (!found) return _err("Placed the render but could not find it on V" + (cand + 1) + "; check the timeline");
        if (label) { try { found.name = String(label); } catch (ne) { } }
        return _ok({
            trackIndex: cand, clipIndex: foundIndex, name: String(_nimbusTry(function () { return found.name; }, "")),
            start: _nimbusSecs(found.start), end: _nimbusSecs(found.end),
            imported: imported, addedTracks: added, undoSteps: 1 + (imported ? 1 : 0) + added + (binInfo.created ? 1 : 0), verified: true
        });
    } catch (e) { return _err("nimbusAePlace failed: " + e.message); }
}
