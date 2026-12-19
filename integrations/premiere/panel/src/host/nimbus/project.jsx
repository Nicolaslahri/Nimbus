// Nimbus project skill (ES3 ExtendScript): the project panel in few round trips.
//   nimbusProjectScan(specJson)   every item with bin path, media path, offline, label, size/date, usage in sequences
//   nimbusProjectApply(specJson)  bins, moves, renames, labels, relinks, empty-bin deletes: one call, read back after
//   nimbusProjectFindFiles(specJson)  search folders on THIS machine for files by name (for relinking)
// Items are addressed by nodeId (names repeat, so paths are not unique). Bin paths use "/" ("Video/2025-03").

function _nimbusProjIsBin(item) {
    var t = _nimbusTry(function () { return item.type; }, -1);
    if (t === 2) return true;
    return typeof ProjectItemType !== "undefined" && ProjectItemType.BIN !== undefined && t === ProjectItemType.BIN;
}

function _nimbusProjId(item) { return String(_nimbusTry(function () { return item.nodeId; }, "")); }

// Flat list of {item, id, bin, isBin, parent} for the whole tree, depth first.
function _nimbusProjWalk(parent, binPath, out) {
    var kids = parent.children;
    if (!kids) return out;
    for (var i = 0; i < kids.numItems; i++) {
        var child = kids[i];
        var isBin = _nimbusProjIsBin(child);
        out.push({ item: child, id: _nimbusProjId(child), bin: binPath, isBin: isBin, parent: parent });
        if (isBin) _nimbusProjWalk(child, binPath ? binPath + "/" + String(child.name) : String(child.name), out);
    }
    return out;
}

function _nimbusProjSeqIds() {
    var ids = {};
    var n = _nimbusTry(function () { return app.project.sequences.numSequences; }, 0);
    for (var i = 0; i < n; i++) {
        var s = app.project.sequences[i];
        var id = _nimbusTry(function () { return String(s.projectItem.nodeId); }, "");
        if (id) ids[id] = String(s.name);
    }
    return ids;
}

function _nimbusProjSelection() {
    var sel = [];
    var raw = _nimbusTry(function () { return app.getCurrentProjectViewSelection(); }, null);
    if (raw && raw.length) {
        for (var i = 0; i < raw.length; i++) {
            var id = _nimbusProjId(raw[i]);
            if (id) sel.push(id);
        }
    }
    return sel;
}

// How often each item sits in a sequence: {id: {v: video clips, a: audio clips, seqs: {name: n}, uses: [...]}}.
function _nimbusProjUsage(full) {
    var usage = {};
    var n = _nimbusTry(function () { return app.project.sequences.numSequences; }, 0);
    for (var si = 0; si < n; si++) {
        var seq = app.project.sequences[si];
        var seqName = String(seq.name);
        var kinds = ["video", "audio"];
        for (var k = 0; k < 2; k++) {
            var tracks = k === 0 ? seq.videoTracks : seq.audioTracks;
            for (var t = 0; t < tracks.numTracks; t++) {
                var clips = tracks[t].clips;
                for (var c = 0; c < clips.numItems; c++) {
                    var clip = clips[c];
                    var id = _nimbusTry(function () { return String(clip.projectItem.nodeId); }, "");
                    if (!id) continue;
                    var u = usage[id];
                    if (!u) { u = { v: 0, a: 0, seqs: {}, uses: [] }; usage[id] = u; }
                    if (k === 0) u.v++; else u.a++;
                    u.seqs[seqName] = (u.seqs[seqName] || 0) + 1;
                    if (full && u.uses.length < 100) {
                        u.uses.push({ seq: seqName, kind: kinds[k], track: t + 1, start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end) });
                    }
                }
            }
        }
    }
    return usage;
}

function nimbusProjectScan(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid scan spec: " + e.message); }
    if (!app.project) return _err("No project is open");
    var rows = _nimbusProjWalk(app.project.rootItem, "", []);
    var seqIds = _nimbusProjSeqIds();
    var usageMode = spec.usage || "count";
    var usage = usageMode === "none" ? {} : _nimbusProjUsage(usageMode === "full");
    var items = [];
    for (var i = 0; i < rows.length; i++) {
        var r = rows[i], it = r.item;
        var row = { id: r.id, name: String(_nimbusTry(function () { return it.name; }, "")), bin: r.bin, isBin: r.isBin };
        if (r.isBin) {
            row.children = Number(_nimbusTry(function () { return it.children.numItems; }, 0));
        } else {
            row.isSequence = !!seqIds[r.id];
            row.mediaPath = String(_nimbusTry(function () { return it.getMediaPath(); }, ""));
            row.offline = !!_nimbusTry(function () { return it.isOffline(); }, false);
            row.label = Number(_nimbusTry(function () { return it.getColorLabel(); }, -1));
            if (spec.files && row.mediaPath && !row.offline) {
                var f = new File(row.mediaPath);
                if (f.exists) {
                    row.size = Number(_nimbusTry(function () { return f.length; }, 0));
                    row.modified = Number(_nimbusTry(function () { return f.modified.getTime(); }, 0));
                }
            }
            var u = usage[r.id];
            if (usageMode !== "none") {
                row.uses = u ? Math.max(u.v, u.a) : 0;
                row.sequences = u ? u.seqs : {};
                if (usageMode === "full") row.usedAt = u ? u.uses : [];
            }
        }
        items.push(row);
    }
    var out = { items: items, selection: _nimbusProjSelection(), project: String(_nimbusTry(function () { return app.project.name; }, "")) };
    return _ok(out);
}

// ---- apply -------------------------------------------------------------------------------------------------

// The bin at a "/" path, created when missing. Returns {bin, created} or null when something blocks it.
function _nimbusProjEnsureBin(path, state) {
    var cur = app.project.rootItem;
    var parts = String(path || "").split("/");
    var made = 0;
    var built = "";
    for (var i = 0; i < parts.length; i++) {
        var part = parts[i];
        if (!part) continue;
        built = built ? built + "/" + part : part;
        var hit = null;
        for (var c = 0; c < cur.children.numItems; c++) {
            var ch = cur.children[c];
            if (_nimbusProjIsBin(ch) && String(ch.name) === part) { hit = ch; break; }
        }
        if (!hit) {
            hit = cur.createBin(part);
            if (!hit) return null;
            made++;
            state.created++;
        }
        cur = hit;
    }
    return { bin: cur, created: made };
}

function _nimbusProjSamePath(a, b) {
    var fa = (new File(String(a))).fsName, fb = (new File(String(b))).fsName;
    return String(fa).toLowerCase() === String(fb).toLowerCase();
}

function nimbusProjectApply(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid apply spec: " + e.message); }
    if (!app.project) return _err("No project is open");
    var ops = spec.ops || [];
    var byId = {};
    var rows = _nimbusProjWalk(app.project.rootItem, "", []);
    for (var i = 0; i < rows.length; i++) if (rows[i].id) byId[rows[i].id] = rows[i];
    var state = { created: 0 };
    var results = [];
    var undo = 0;
    for (var o = 0; o < ops.length; o++) {
        var op = ops[o];
        var res = { op: op.op, id: op.id || "", ok: false, changed: false, verified: false };
        try {
            var row = op.id ? byId[String(op.id)] : null;
            if (op.op === "bin") {
                var eb = _nimbusProjEnsureBin(op.path, state);
                res.ok = !!eb; res.changed = !!eb && eb.created > 0; res.verified = !!eb;
                if (res.changed) undo += eb.created;
                if (!eb) res.error = "could not create bin " + op.path;
            } else if (!row) {
                res.error = "item not found in the project";
            } else if (op.op === "move") {
                var dest = _nimbusProjEnsureBin(op.bin, state);
                if (!dest) { res.error = "could not reach bin " + op.bin; }
                else if (row.bin === String(op.bin || "")) { res.ok = true; res.verified = true; }
                else { row.item.moveBin(dest.bin); res.ok = true; res.changed = true; undo++; res.pending = true; row.want = String(op.bin || ""); }
                undo += dest ? dest.created : 0;
            } else if (op.op === "rename") {
                if (String(row.item.name) === String(op.name)) { res.ok = true; res.verified = true; }
                else { row.item.name = String(op.name); res.ok = true; res.changed = true; undo++; res.verified = String(row.item.name) === String(op.name); }
            } else if (op.op === "label") {
                var idx = Number(op.color);
                if (Number(row.item.getColorLabel()) === idx) { res.ok = true; res.verified = true; }
                else { row.item.setColorLabel(idx); res.ok = true; res.changed = true; undo++; res.verified = Number(row.item.getColorLabel()) === idx; }
            } else if (op.op === "relink") {
                var target = new File(String(op.path));
                if (!target.exists) { res.error = "file not found: " + op.path; }
                else if (typeof row.item.changeMediaPath !== "function") { res.error = "this Premiere version cannot relink from a script"; }
                else {
                    var can = _nimbusTry(function () { return row.item.canChangeMediaPath(); }, true);
                    if (!can) { res.error = "Premiere says this item cannot be relinked"; }
                    else {
                        row.item.changeMediaPath(target.fsName, true);
                        res.ok = true; res.changed = true; undo++;
                        var now = String(_nimbusTry(function () { return row.item.getMediaPath(); }, ""));
                        res.verified = now !== "" && _nimbusProjSamePath(now, target.fsName) && !_nimbusTry(function () { return row.item.isOffline(); }, false);
                        res.mediaPath = now;
                    }
                }
            } else if (op.op === "deleteBin") {
                if (!row.isBin) { res.error = "not a bin"; }
                else if (Number(row.item.children.numItems) > 0) { res.error = "bin is not empty"; }
                else { row.item.deleteBin(); res.ok = true; res.changed = true; undo++; res.pending = true; res.gone = true; row.gone = true; }
            } else {
                res.error = "unknown op " + op.op;
            }
        } catch (e2) {
            res.ok = false; res.error = String(e2.message || e2);
        }
        results.push(res);
    }
    // One rescan to confirm every move and delete really happened.
    var after = _nimbusProjWalk(app.project.rootItem, "", []);
    var seen = {};
    for (var a = 0; a < after.length; a++) if (after[a].id) seen[after[a].id] = after[a];
    for (var r = 0; r < results.length; r++) {
        var rs = results[r];
        if (!rs.pending) continue;
        var was = byId[rs.id];
        if (rs.gone) rs.verified = !seen[rs.id];
        else rs.verified = !!seen[rs.id] && seen[rs.id].bin === was.want;
        delete rs.pending;
    }
    var okCount = 0, changed = 0, verified = 0;
    for (var q = 0; q < results.length; q++) {
        if (results[q].ok) okCount++;
        if (results[q].changed) changed++;
        if (results[q].ok && results[q].verified) verified++;
    }
    return _ok({ results: results, done: okCount, total: ops.length, changed: changed, verified: verified === okCount,
                 undoSteps: undo, binsCreated: state.created });
}

// ---- find files on disk ------------------------------------------------------------------------------------

function _nimbusProjStem(name) {
    var i = name.lastIndexOf(".");
    return i > 0 ? name.substring(0, i) : name;
}

// spec: {roots: [folders], names: [file names], maxDepth, maxFiles, maxSeconds}
// Returns every file whose name (or name without extension) equals a wanted one, case-insensitive.
function nimbusProjectFindFiles(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid search spec: " + e.message); }
    var wanted = {}, stems = {};
    var names = spec.names || [];
    for (var n = 0; n < names.length; n++) {
        var lower = String(names[n]).toLowerCase();
        wanted[lower] = true;
        stems[_nimbusProjStem(lower)] = true;
    }
    var maxDepth = (spec.maxDepth === undefined || spec.maxDepth === null) ? 8 : Number(spec.maxDepth), maxFiles = spec.maxFiles || 200000;
    var deadline = (new Date()).getTime() + (spec.maxSeconds || 25) * 1000;
    var found = [], scanned = 0, truncated = false, badRoots = [];
    var stack = [];
    var roots = spec.roots || [];
    for (var r = 0; r < roots.length; r++) {
        var rf = new Folder(String(roots[r]));
        if (rf.exists) stack.push({ folder: rf, depth: 0 }); else badRoots.push(String(roots[r]));
    }
    while (stack.length > 0) {
        if (scanned > maxFiles || (new Date()).getTime() > deadline) { truncated = true; break; }
        var cur = stack.pop();
        var kids = _nimbusTry(function () { return cur.folder.getFiles(); }, []);
        for (var k = 0; k < kids.length; k++) {
            var kid = kids[k];
            var nm = String(kid.name);
            if (kid instanceof Folder) {
                var c0 = nm.charAt(0);
                if (cur.depth < maxDepth && c0 !== "." && c0 !== "$") stack.push({ folder: kid, depth: cur.depth + 1 });
                continue;
            }
            scanned++;
            var low = nm.toLowerCase();
            var how = wanted[low] ? "name" : (stems[_nimbusProjStem(low)] ? "stem" : "");
            if (how) {
                found.push({ name: nm, path: kid.fsName, size: Number(_nimbusTry(function () { return kid.length; }, 0)),
                             modified: Number(_nimbusTry(function () { return kid.modified.getTime(); }, 0)), match: how });
            }
        }
    }
    return _ok({ found: found, scanned: scanned, truncated: truncated, badRoots: badRoots });
}
