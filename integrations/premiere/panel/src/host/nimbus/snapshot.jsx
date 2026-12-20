// Nimbus snapshot skill (editing/snapshot.py): cheap safety copies of the active sequence. ES3 ExtendScript.
//   nimbusSnapshotTake(label, bulk, keep)   clone the active sequence into bin "Nimbus Snapshots" (one call)
//   nimbusSnapshotRestore(id, originalId)   make a snapshot the live sequence; the current one is renamed, never deleted
//   nimbusSnapshotList()                    every snapshot sequence in the project
//   nimbusSnapshotPrune(keep, idsJson)      move old snapshots to "Nimbus Snapshots/Old" (never deletes)
//   nimbusSnapshotDelete(idsJson)           delete snapshot sequences (Python asks the user first)
//   nimbusSnapshotProbe()                   which API calls this Premiere really has (capability probe)
// Snapshot sequence name: "SNAP <HHMMSS> <label> | <sequence name>". Calls marked UNVERIFIED are not confirmed in Adobe's docs;
// tools/smoke_checks/pr_snapshot.py exercises each one against the live app.

var NIMBUS_SNAP_BIN = "Nimbus Snapshots";
var NIMBUS_SNAP_OLD = "Old";
var NIMBUS_SNAP_PREFIX = "SNAP ";
var NIMBUS_SNAP_ARCHIVED = "OLD SNAP ";   // pruned snapshots get this prefix, so "kept" counts stay checkable by name alone

function _snapPad(n, w) {
    var s = String(n);
    while (s.length < (w || 2)) s = "0" + s;
    return s;
}

function _snapStamp(d, sep) {
    d = d || new Date();
    return String(d.getFullYear()) + _snapPad(d.getMonth() + 1) + _snapPad(d.getDate()) + sep + _snapPad(d.getHours()) + _snapPad(d.getMinutes()) + _snapPad(d.getSeconds());
}

function _snapHms(d) {
    d = d || new Date();
    return _snapPad(d.getHours()) + _snapPad(d.getMinutes()) + _snapPad(d.getSeconds());
}

function _snapClean(s, max) {
    s = String(s === undefined || s === null ? "" : s).replace(/[\r\n\t|]+/g, " ").replace(/^\s+|\s+$/g, "").replace(/\s{2,}/g, " ");
    if (max && s.length > max) s = s.substring(0, max).replace(/\s+$/, "");
    return s;
}

function _snapIsBin(item) {
    var t = _nimbusTry(function () { return item.type; }, -1);
    if (t === 2) return true;
    return typeof ProjectItemType !== "undefined" && ProjectItemType.BIN !== undefined && t === ProjectItemType.BIN;
}

function _snapFindBin(parent, name) {
    var kids = _nimbusTry(function () { return parent.children; }, null);
    if (!kids) return null;
    for (var i = 0; i < kids.numItems; i++) {
        var c = kids[i];
        if (_snapIsBin(c) && String(c.name) === name) return c;
    }
    return null;
}

// createBin on a ProjectItem (parent.createBin(name)) is documented; its return value is not trusted: look the bin up again.
function _snapEnsureBin(parent, name) {
    var b = _snapFindBin(parent, name);
    if (b) return b;
    try { parent.createBin(name); } catch (e) { return null; }
    return _snapFindBin(parent, name);
}

function _snapSeqs() {
    var rows = [];
    if (!app.project || !app.project.sequences) return rows;
    for (var i = 0; i < app.project.sequences.numSequences; i++) rows.push(app.project.sequences[i]);
    return rows;
}

function _snapSeqById(id) {
    var want = String(id || "");
    if (!want) return null;
    var all = _snapSeqs();
    for (var i = 0; i < all.length; i++) if (String(all[i].sequenceID || "") === want) return all[i];
    return null;
}

// "SNAP 101530 silence cut | Main" (or "OLD SNAP ...") -> {time, label, origName, archived} or null when it is not a snapshot name.
function _snapParse(name) {
    name = String(name || "");
    var archived = name.substring(0, NIMBUS_SNAP_ARCHIVED.length) === NIMBUS_SNAP_ARCHIVED;
    var cut = archived ? NIMBUS_SNAP_ARCHIVED.length : NIMBUS_SNAP_PREFIX.length;
    if (!archived && name.substring(0, cut) !== NIMBUS_SNAP_PREFIX) return null;
    var m = name.substring(cut).match(/^(\d{6}) (.*?) \| (.*)$/);
    if (!m) return null;
    return { time: m[1], label: m[2], origName: m[3], archived: archived };
}

function _snapClipCount(seq) {
    var n = 0, t;
    for (t = 0; t < seq.videoTracks.numTracks; t++) n += seq.videoTracks[t].clips.numItems;
    for (t = 0; t < seq.audioTracks.numTracks; t++) n += seq.audioTracks[t].clips.numItems;
    return n;
}

function _snapMoveTo(seq, bin) {
    var item = _nimbusTry(function () { return seq.projectItem; }, null);   // UNVERIFIED: Sequence.projectItem
    if (!item || !bin) return false;
    try { item.moveBin(bin); return true; } catch (e) { return false; }      // UNVERIFIED on sequence items
}

// Same algorithm as editing/snapshot.py backup_path(): "<project folder>/Nimbus Backups/<name>_<YYYYMMDD-HHMMSS>.prproj".
function _snapBackupPath(projectPath, stamp) {
    var p = String(projectPath || "");
    var cut = Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\"));
    var sep = cut >= 0 ? p.charAt(cut) : "/";
    var dir = cut >= 0 ? p.substring(0, cut) : "";
    var file = cut >= 0 ? p.substring(cut + 1) : p;
    var base = file.replace(/\.prproj$/i, "");
    return (dir ? dir + sep : "") + "Nimbus Backups" + sep + (base || "project") + "_" + stamp + ".prproj";
}

// bulk backup: save, then File.copy the .prproj. UNVERIFIED on network paths; a failure is reported, never thrown.
function _snapBackup(now) {
    var res = { ok: false, path: "", error: "" };
    try {
        var path = String(app.project.path || "");
        if (!path) { res.error = "project has no saved path"; return res; }
        var saved = app.project.save();
        if (saved === false) { res.error = "project save refused"; return res; }
        var dest = _snapBackupPath(path, _snapStamp(now, "-"));
        var cut = Math.max(dest.lastIndexOf("/"), dest.lastIndexOf("\\"));
        // ExtendScript File/Folder always accept "D:/x/y" and "//server/share/x"; native backslashes are accepted less reliably.
        var uri = dest.replace(/\\/g, "/");
        var folder = new Folder(uri.substring(0, cut));
        if (!folder.exists && !folder.create()) { res.error = "could not create " + dest.substring(0, cut); return res; }
        var src = new File(path.replace(/\\/g, "/"));
        if (!src.exists) { res.error = "project file not found: " + path; return res; }
        if (!src.copy(uri)) { res.error = "File.copy failed (network or read-only path?): " + dest; return res; }
        res.path = dest;
        res.ok = !!(new File(uri)).exists;
        if (!res.ok) res.error = "copy not found afterwards: " + dest;
    } catch (e) { res.error = "backup failed: " + e.message; }
    return res;
}

function _snapRows() {
    var rows = [], all = _snapSeqs();
    for (var i = 0; i < all.length; i++) {
        var p = _snapParse(all[i].name);
        if (!p) continue;
        rows.push({ id: String(all[i].sequenceID || ""), name: String(all[i].name), label: p.label, time: p.time,
                    origName: p.origName, archived: p.archived, order: i, clips: _nimbusTry(function () { return _snapClipCount(all[i]); }, -1) });
    }
    return rows;
}

// Move snapshots of one original sequence beyond the newest `keep` into "Nimbus Snapshots/Old". Oldest = lowest project order.
function _snapPrune(keep, onlyIds) {
    var rows = _snapRows(), moved = [], i;
    var root = app.project.rootItem;
    var snapBin = _snapFindBin(root, NIMBUS_SNAP_BIN);
    if (!snapBin) return moved;
    var drop = [];
    if (onlyIds) {
        for (i = 0; i < rows.length; i++) { for (var k = 0; k < onlyIds.length; k++) if (onlyIds[k] === rows[i].id && !rows[i].archived) drop.push(rows[i]); }
    } else {
        var groups = {}, names = [];
        for (i = 0; i < rows.length; i++) {
            if (rows[i].archived) continue;
            var key = "n:" + rows[i].origName;
            if (!groups[key]) { groups[key] = []; names.push(key); }
            groups[key].push(rows[i]);
        }
        for (i = 0; i < names.length; i++) {
            var g = groups[names[i]];
            for (var j = 0; j < g.length - keep; j++) drop.push(g[j]);
        }
    }
    if (!drop.length) return moved;
    var oldBin = _snapEnsureBin(snapBin, NIMBUS_SNAP_OLD);
    if (!oldBin) return moved;
    for (i = 0; i < drop.length; i++) {
        var s = _snapSeqById(drop[i].id);
        if (!s) continue;
        var archivedName = NIMBUS_SNAP_ARCHIVED + String(s.name).substring(NIMBUS_SNAP_PREFIX.length);
        try { s.name = archivedName; } catch (eName) { continue; }
        _snapMoveTo(s, oldBin);
        moved.push(drop[i].id);
    }
    return moved;
}

function nimbusSnapshotTake(label, bulk, keep) {
    if (!app.project) return _err("No project is open");
    var seq = app.project.activeSequence;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var t0 = new Date();
    var origId = String(seq.sequenceID || ""), origName = String(seq.name || "");
    if (!origId) return _err("The active sequence has no id");
    var before = _mcpCaptureSequenceIds();
    var count = app.project.sequences.numSequences;
    var pos = _nimbusTry(function () { return seq.getPlayerPosition(); }, null);
    var inP = _nimbusTry(function () { return _nimbusSecs(seq.getInPointAsTime()); }, null);
    var outP = _nimbusTry(function () { return _nimbusSecs(seq.getOutPointAsTime()); }, null);
    var res;
    try { res = seq.clone(); } catch (e) { return _err("Premiere could not clone the sequence: " + e.message); }
    if (res === false) return _err("Premiere refused to clone the sequence");
    var after = _snapSeqs(), clone = null, i;
    if (after.length !== count + 1) return _err("Clone did not add exactly one sequence; inspect the project before retrying");
    for (i = 0; i < after.length; i++) {
        var id = String(after[i].sequenceID || "");
        if (id && !before[id]) { clone = after[i]; break; }
    }
    if (!clone || String(clone.sequenceID || "") === origId) return _err("Could not find the cloned sequence");
    var problems = [];
    var cleanLabel = _snapClean(label, 60) || "snapshot";
    var newName = NIMBUS_SNAP_PREFIX + _snapHms(t0) + " " + cleanLabel + " | " + origName;
    try { clone.name = newName; } catch (e2) { problems.push("rename refused"); }
    if (String(clone.name || "") !== newName) problems.push("name not applied");
    var bin = _snapEnsureBin(app.project.rootItem, NIMBUS_SNAP_BIN);
    var moved = bin ? _snapMoveTo(clone, bin) : false;
    if (!moved) problems.push("could not move the snapshot into the " + NIMBUS_SNAP_BIN + " bin");
    // The original stays the live sequence: reopen it (clone() may have switched the timeline), then put playhead and marks back.
    var activated = true;
    var active = app.project.activeSequence;
    if (!active || String(active.sequenceID || "") !== origId) {
        var act = _mcpActivateSequenceAndVerify(seq);
        activated = !act.error;
        if (act.error) problems.push(act.error);
    }
    var live = app.project.activeSequence;
    if (live && String(live.sequenceID || "") === origId) {
        // Read every restore back: setPlayerPosition/setInPoint/setOutPoint return nothing, so a silent failure is only visible by reading.
        if (pos && pos.ticks !== undefined) {
            try { live.setPlayerPosition(String(pos.ticks)); } catch (e3) { problems.push("playhead not restored"); }
            var back = _nimbusTry(function () { return live.getPlayerPosition(); }, null);
            if (!back || String(back.ticks) !== String(pos.ticks)) problems.push("playhead not restored");
        }
        // In/Out wants seconds, ticks or a Time depending on build: reuse the marks skill's try-each-until-it-reads-back helper.
        var marks = [["in", inP], ["out", outP]];
        for (var mi = 0; mi < marks.length; mi++) {
            var want = marks[mi][1];
            if (want === null) continue;
            var nowAt = _nimbusTry(function () { return _nimbusSecs(marks[mi][0] === "in" ? live.getInPointAsTime() : live.getOutPointAsTime()); }, null);
            if (nowAt !== null && Math.abs(nowAt - want) <= 0.0005) continue;
            var fixed = (typeof _nimbusMarksApply === "function") ? _nimbusMarksApply(live, marks[mi][0], want, 0.0005) : false;
            if (!fixed) problems.push(marks[mi][0] + " point not restored");
        }
    }
    var backup = null;
    if (bulk === true || String(bulk) === "true") backup = _snapBackup(t0);
    var pruned = [];
    var k = parseInt(keep, 10);
    if (k > 0) pruned = _nimbusTry(function () { return _snapPrune(k, null); }, []);
    return _ok({ id: String(clone.sequenceID || ""), name: String(clone.name || ""), label: cleanLabel, origId: origId, origName: origName,
                 time: _snapHms(t0), clips: _nimbusTry(function () { return _snapClipCount(clone); }, -1), inBin: moved,
                 activeKept: activated, backup: backup, pruned: pruned, problems: problems, ms: (new Date()).getTime() - t0.getTime(),
                 projectPath: String(_nimbusTry(function () { return app.project.path; }, "")) });
}

// Make snapshot `id` the live sequence. The snapshot itself stays untouched (so it can be restored again, and undo history ids stay
// valid): a clone of it takes the original name and becomes active. Nothing is deleted: the current sequence (originalId, default the
// active one) is renamed "<name> (before restore <HHMMSS>)" and stays in the project.
function nimbusSnapshotRestore(id, originalId) {
    if (!app.project) return _err("No project is open");
    var snap = _snapSeqById(id);
    if (!snap) return _err("Snapshot not found (was it deleted?)");
    var parsed = _snapParse(snap.name);
    if (!parsed) return _err("That sequence is not a Nimbus snapshot");
    var now = new Date(), hms = _snapHms(now);
    var cur = _snapSeqById(originalId) || app.project.activeSequence;
    if (cur && String(cur.sequenceID || "") === String(snap.sequenceID || "")) return _err("That snapshot is already the live sequence");
    var problems = [], prevName = "", prevId = "", oldName = "";
    var finalName = parsed.origName;
    var parentBin = null;
    if (cur) {
        prevId = String(cur.sequenceID || "");
        oldName = String(cur.name || "");
        finalName = _snapParse(oldName) ? parsed.origName : oldName;
        // Same bin as the current sequence, when Premiere tells us (UNVERIFIED: ProjectItem.parent / treeNodeParent).
        var ci = _nimbusTry(function () { return cur.projectItem; }, null);
        if (ci) parentBin = _nimbusTry(function () { return ci.parent; }, null) || _nimbusTry(function () { return ci.treeNodeParent; }, null);
        prevName = finalName + " (before restore " + hms + ")";
        try { cur.name = prevName; } catch (e) { return _err("Could not rename the current sequence, so nothing was changed: " + e.message); }
        if (String(cur.name || "") !== prevName) return _err("Could not rename the current sequence, so nothing was changed");
    }
    var undoRename = function () { if (cur) { try { cur.name = oldName; } catch (eU) {} } };
    var before = _mcpCaptureSequenceIds();
    var count = app.project.sequences.numSequences;
    var res;
    try { res = snap.clone(); } catch (e1) { undoRename(); return _err("Premiere could not copy the snapshot, so nothing was changed: " + e1.message); }
    var after = _snapSeqs(), made = null, i;
    if (res === false || after.length !== count + 1) { undoRename(); return _err("Copying the snapshot did not work, so nothing was changed"); }
    for (i = 0; i < after.length; i++) {
        var nid = String(after[i].sequenceID || "");
        if (nid && !before[nid]) { made = after[i]; break; }
    }
    if (!made) { undoRename(); return _err("Could not find the restored copy, so nothing was changed"); }
    try { made.name = finalName; } catch (e2) { problems.push("restored copy rename refused"); }
    if (String(made.name || "") !== finalName) problems.push("restored copy name not applied");
    if (!_snapMoveTo(made, parentBin || app.project.rootItem)) problems.push("restored copy stays in the snapshot bin");
    var act = _mcpActivateSequenceAndVerify(made);
    if (act.error) return _err("Restored as '" + String(made.name) + "', but " + act.error + ". Open it from the Project panel. Your previous version is '" + prevName + "'");
    var live = app.project.activeSequence;
    return _ok({ id: String(made.sequenceID || ""), snapshotId: String(snap.sequenceID || ""), name: String(live.name || ""),
                 previousId: prevId, previousName: prevName,
                 clips: _nimbusTry(function () { return _snapClipCount(live); }, -1), verified: true, problems: problems });
}

function nimbusSnapshotList() {
    if (!app.project) return _err("No project is open");
    var active = app.project.activeSequence;
    return _ok({ snapshots: _snapRows(), activeId: active ? String(active.sequenceID || "") : "",
                 projectPath: String(_nimbusTry(function () { return app.project.path; }, "")) });
}

function nimbusSnapshotPrune(keep, idsJson) {
    if (!app.project) return _err("No project is open");
    var ids = null;
    if (idsJson) { try { ids = JSON.parse(String(idsJson)); } catch (e) { return _err("Bad ids: " + e.message); } }
    var k = parseInt(keep, 10);
    if (!ids && !(k >= 0)) return _err("keep must be a number");
    var moved = _snapPrune(k >= 0 ? k : 0, ids);
    return _ok({ moved: moved, count: moved.length, deleted: 0 });
}

// Remove our own "Nimbus Snapshots" bin when nothing is left in it (and its "Old" sub-bin is empty too). Other bins are never touched.
function _snapDropEmptyBin() {
    try {
        var root = app.project.rootItem, bin = _snapFindBin(root, NIMBUS_SNAP_BIN);
        if (!bin) return false;
        var kids = _nimbusTry(function () { return bin.children; }, null), n = kids ? kids.numItems : 0, old = null, i;
        for (i = 0; i < n; i++) {
            var k = kids[i];
            if (_snapIsBin(k) && String(k.name) === "Old") { old = k; continue; }
            return false;                                  // something else lives in there
        }
        if (old) {
            var ok = _nimbusTry(function () { return old.children.numItems; }, 1);
            if (ok > 0) return false;
        }
        // ProjectItem.deleteBin() is the scripting call for a bin; app.project.deleteAsset does not exist on Premiere 27.0.1
        // (typeof "undefined"), so the empty bin was always left behind. Keep deleteAsset as the fallback.
        if (old && typeof old.deleteBin === "function") _nimbusTry(function () { return old.deleteBin(); }, null);
        if (typeof bin.deleteBin === "function") bin.deleteBin();
        else if (typeof app.project.deleteAsset === "function") app.project.deleteAsset(bin);
        else return false;
        return !_snapFindBin(root, NIMBUS_SNAP_BIN);
    } catch (e) { return false; }
}

// Deletes snapshot sequences only (never media, never non-snapshot sequences). The caller must have asked the user.
function nimbusSnapshotDelete(idsJson, dropEmptyBin) {
    if (!app.project) return _err("No project is open");
    var ids;
    try { ids = JSON.parse(String(idsJson || "[]")); } catch (e) { return _err("Bad ids: " + e.message); }
    var gone = [], skipped = [];
    for (var i = 0; i < ids.length; i++) {
        var s = _snapSeqById(ids[i]);
        if (!s || !_snapParse(s.name)) { skipped.push(ids[i]); continue; }
        if (_mcpDeleteSequenceQuietly(s)) gone.push(ids[i]); else skipped.push(ids[i]);
    }
    var binGone = false;
    if (gone.length && (dropEmptyBin === true || String(dropEmptyBin) === "true")) binGone = _snapDropEmptyBin();
    return _ok({ deleted: gone, skipped: skipped, binRemoved: binGone });
}

// Capability probe: which calls the snapshot skill relies on exist in this Premiere. Nothing is changed.
function nimbusSnapshotProbe() {
    var seq = app.project ? app.project.activeSequence : null;
    var item = seq ? _nimbusTry(function () { return seq.projectItem; }, null) : null;
    var root = app.project ? app.project.rootItem : null;
    return _ok({
        sequenceClone: !!(seq && typeof seq.clone === "function"),
        sequenceProjectItem: !!item,
        itemMoveBin: !!(item && typeof item.moveBin === "function"),
        itemParent: !!(item && (_nimbusTry(function () { return item.parent; }, null) || _nimbusTry(function () { return item.treeNodeParent; }, null))),
        rootCreateBin: !!(root && typeof root.createBin === "function"),
        openSequence: !!(app.project && typeof app.project.openSequence === "function"),
        projectSave: !!(app.project && typeof app.project.save === "function"),
        fileCopy: typeof File !== "undefined" && typeof (new File("x")).copy === "function",
        setPlayerPosition: !!(seq && typeof seq.setPlayerPosition === "function"),
        projectPath: String(_nimbusTry(function () { return app.project.path; }, ""))
    });
}
