// Nimbus ingest skill (ES3 ExtendScript): bins from a template, import by plan, proxies, project scan, drive remap.
//   nimbusIngestApply(planJson)   bins + importFiles per bin + rename/label/proxy of the new items: ONE call, read back
//   nimbusIngestScan(optionsJson) every media item: id, path, offline, bin, hasProxy, duration (for reports and remap)
//   nimbusIngestRemap(planJson)   changeMediaPath for [{id, path}], each read back
//   nimbusIngestAttach(planJson)  attachProxy for [{id, proxy}], each read back
//   nimbusIngestDropBin(name)     delete a scratch bin that Nimbus made (name must start with "Nimbus Smoke")
//   nimbusIngestCaps()            which of the calls used here exist in this Premiere build (typeof only, no changes)
// Python does all the thinking (editing/ingest.py: classify, group, verify files on disk). Nothing here touches files
// on disk: rename changes the project item name only. ONE shared import helper (_nimbusIngImport) is used for every
// import in this file; the copies in captions/cleanup/titles are left alone.
// UNVERIFIED against a real Premiere (docs only): importFiles(paths, true, bin, false) and createBin return values,
// ProjectItem.name write, attachProxy / changeMediaPath return codes (0 or true on success: the read back decides),
// canProxy/hasProxy/isOffline/getOutPoint availability. tools/smoke_checks/pr_ingest.py checks each on the live app.

function _nimbusIngIsBin(item) {
    var t = _nimbusTry(function () { return item.type; }, -1);
    if (t === 2) return true;
    return typeof ProjectItemType !== "undefined" && ProjectItemType.BIN !== undefined && t === ProjectItemType.BIN;
}

// Normalised media path: forward slashes, no doubled or trailing slash (a leading // for UNC stays), lower case.
function _nimbusIngNorm(p) {
    var s = String(p === undefined || p === null ? "" : p).replace(/\\/g, "/");
    var unc = s.substr(0, 2) === "//";
    s = s.replace(/\/{2,}/g, "/");
    if (unc) s = "/" + s;
    s = s.replace(/\/+$/, "");
    return s.toLowerCase();
}

function _nimbusIngPath(item) {
    return String(_nimbusTry(function () { return item.getMediaPath(); }, ""));
}

// Every item under parent, depth first: {item, bin ("A/B"), isBin}.
function _nimbusIngWalk(parent, binPath, out) {
    var kids = parent.children;
    if (!kids) return out;
    for (var i = 0; i < kids.numItems; i++) {
        var child = kids[i];
        var isBin = _nimbusIngIsBin(child);
        out.push({ item: child, bin: binPath, isBin: isBin });
        if (isBin) _nimbusIngWalk(child, binPath ? binPath + "/" + String(child.name) : String(child.name), out);
    }
    return out;
}

function _nimbusIngMediaMap(root) {
    var rows = _nimbusIngWalk(root, "", []);
    var map = {};
    for (var i = 0; i < rows.length; i++) {
        if (rows[i].isBin) continue;
        var p = _nimbusIngNorm(_nimbusIngPath(rows[i].item));
        if (p && !map[p]) map[p] = rows[i].item;
    }
    return map;
}

function _nimbusIngChildBin(parent, name) {
    var kids = parent.children;
    if (!kids) return null;
    for (var i = 0; i < kids.numItems; i++) {
        if (_nimbusIngIsBin(kids[i]) && String(kids[i].name) === name) return kids[i];
    }
    return null;
}

// The bin at "A/B/C", created level by level. cache: normalised bin path -> bin item. created: counter object.
function _nimbusIngEnsureBin(binPath, cache, counter) {
    var parts = String(binPath || "").replace(/\\/g, "/").split("/");
    var cur = app.project.rootItem, acc = "";
    for (var i = 0; i < parts.length; i++) {
        var name = parts[i];
        if (name === "") continue;
        acc = acc ? acc + "/" + name : name;
        var key = acc.toLowerCase();
        if (cache[key]) { cur = cache[key]; continue; }
        var next = _nimbusIngChildBin(cur, name);
        if (!next) {
            var made = null;
            try { made = cur.createBin(name); } catch (e) { made = null; }
            next = (made && _nimbusIngIsBin(made)) ? made : _nimbusIngChildBin(cur, name);
            if (!next) return null;
            counter.created++;
        }
        cache[key] = next;
        cur = next;
    }
    return cur;
}

// Normalised bin path "a/b/c" (lower case) for comparing where an item landed with where it was meant to go.
function _nimbusIngBinKey(binPath) {
    var parts = String(binPath || "").replace(/\\/g, "/").split("/"), out = [];
    for (var i = 0; i < parts.length; i++) { if (parts[i] !== "") out.push(parts[i]); }
    return out.join("/").toLowerCase();
}

// One importFiles call (suppressUI true, numbered stills false). Records the outcome on res; never throws.
function _nimbusIngCall(files, bin, res) {
    var ok = true;
    res.calls++;
    try { ok = app.project.importFiles(files, true, bin, false); }
    catch (e) { ok = false; res.error = String(e.message || e); }
    if (ok === false && !res.error) res.error = "importFiles returned false";
    return ok;
}

// Finds the just-imported files ANYWHERE in the project (importFiles returns only a boolean, and some builds ignore the
// target bin, so the bin alone is not trusted), moves strays into `bin`, records them in res/map. Returns the paths
// still not found.
function _nimbusIngLocate(files, bin, want, map, res) {
    var rows = _nimbusIngWalk(app.project.rootItem, "", []);
    var found = {};
    for (var r = 0; r < rows.length; r++) {
        if (rows[r].isBin) continue;
        var pk = _nimbusIngNorm(_nimbusIngPath(rows[r].item));
        if (pk && !found[pk]) found[pk] = rows[r];
    }
    var left = [];
    for (var k = 0; k < files.length; k++) {
        var nk = _nimbusIngNorm(files[k]);
        if (res.items[nk]) continue;
        var row = found[nk];
        if (!row) { left.push(files[k]); continue; }
        if (_nimbusIngBinKey(row.bin) !== want) {
            var moved = false;
            try { row.item.moveBin(bin); moved = true; } catch (e) { moved = false; }   // UNVERIFIED: moveBin on a clip item
            if (moved) { res.moved++; res.undoSteps++; }
            else res.misplaced.push(String(files[k]));
        }
        map[nk] = row.item; res.items[nk] = row.item; res.imported++;
    }
    return left;
}

// The one import helper. Skips files already in the project (map), imports the rest into `bin` (binPath "A/B") in chunks of
// 40 (one importFiles call blocks the UI), then finds each new item by media path anywhere in the project and moves it
// into the bin when the build ignored the target. A chunk that came back short is retried one file per call (Adobe staff:
// some builds take effectively one path per call). Returns {imported, skipped, moved, missing, failed, misplaced, items,
// calls, undoSteps}. map is updated in place.
function _nimbusIngImport(bin, binPath, paths, map) {
    var res = { imported: 0, skipped: 0, moved: 0, missing: [], failed: [], misplaced: [], items: {}, calls: 0, undoSteps: 0 };
    var fresh = [], seen = {};
    for (var i = 0; i < paths.length; i++) {
        var key = _nimbusIngNorm(paths[i]);
        if (seen[key]) continue;
        seen[key] = true;
        if (map[key]) { res.skipped++; continue; }
        var f = new File(String(paths[i]));
        if (!f.exists) { res.missing.push(String(paths[i])); continue; }
        fresh.push(f.fsName);
    }
    if (!fresh.length) return res;
    var want = _nimbusIngBinKey(binPath), CHUNK = 40;
    var left = [];
    for (var s = 0; s < fresh.length; s += CHUNK) {
        var chunk = fresh.slice(s, s + CHUNK);
        _nimbusIngCall(chunk, bin, res);
        var miss = _nimbusIngLocate(chunk, bin, want, map, res);
        if (miss.length && chunk.length > 1) {
            for (var m = 0; m < miss.length; m++) _nimbusIngCall([miss[m]], bin, res);
            miss = _nimbusIngLocate(miss, bin, want, map, res);
        }
        for (var q = 0; q < miss.length; q++) left.push(miss[q]);
    }
    res.failed = left;
    if (res.imported) res.error = res.failed.length ? res.error : "";   // a late success clears an early error
    res.undoSteps += res.calls;
    return res;
}

function _nimbusIngOk(code) { return code === undefined || code === null || code === 0 || code === true; }

function _nimbusIngAttach(item, proxyPath) {
    if (typeof item.hasProxy === "function" && item.hasProxy()) return { ok: true, already: true, verified: true };
    var f = new File(String(proxyPath));
    if (!f.exists) return { ok: false, error: "proxy file not found: " + proxyPath };   // a missing path pops a modal dialog
    if (typeof item.canProxy === "function" && !item.canProxy()) return { ok: false, error: "this item cannot take a proxy" };
    var code;
    try { code = item.attachProxy(f.fsName, 0); } catch (e) { return { ok: false, error: String(e.message || e) }; }
    if (!_nimbusIngOk(code)) return { ok: false, error: "attachProxy returned " + code };
    var verified = typeof item.hasProxy === "function" ? !!item.hasProxy() : null;   // null: cannot confirm
    return { ok: verified !== false, verified: verified, error: verified === false ? "attached but hasProxy() is false" : "" };
}

function nimbusIngestApply(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson || "{}")); } catch (e) { return _err("Invalid ingest plan: " + e.message); }
    if (!app.project) return _err("No project open");
    var out = { binsCreated: 0, imported: 0, skippedExisting: 0, renamed: 0, moved: 0, labeled: 0, proxiesAttached: 0,
                proxiesUnverified: 0, missing: [], failed: [], errors: [], counts: {}, undoSteps: 0, unverified: [] };
    var cache = {}, counter = { created: 0 };
    var binItems = {};
    var binList = plan.bins || [];
    for (var b = 0; b < binList.length; b++) {
        var bi = _nimbusIngEnsureBin(binList[b], cache, counter);
        if (!bi) { out.errors.push("could not create bin " + binList[b]); continue; }
        binItems[binList[b]] = bi;
    }
    out.binsCreated = counter.created;
    out.undoSteps += counter.created;
    var map = _nimbusIngMediaMap(app.project.rootItem);
    var isNew = {};
    var groups = plan.imports || [];
    for (var g = 0; g < groups.length; g++) {
        var grp = groups[g];
        var bin = binItems[grp.bin] || _nimbusIngEnsureBin(grp.bin, cache, counter);
        if (!bin) { out.errors.push("no bin " + grp.bin); continue; }
        var r = _nimbusIngImport(bin, grp.bin, grp.paths || [], map);
        out.imported += r.imported; out.skippedExisting += r.skipped;
        out.undoSteps += r.undoSteps; out.moved += r.moved;
        for (var mp = 0; mp < r.misplaced.length; mp++) out.errors.push("imported but could not move into " + grp.bin + ": " + r.misplaced[mp]);
        for (var m = 0; m < r.missing.length; m++) out.missing.push(r.missing[m]);
        for (var fl = 0; fl < r.failed.length; fl++) out.failed.push(r.failed[fl]);
        if (r.error) out.errors.push(grp.bin + ": " + r.error);
        for (var key in r.items) { if (r.items.hasOwnProperty(key)) isNew[key] = true; }
    }
    // Per item: rename (project item only, new items only), label colour (new items), proxy (new and existing).
    var items = plan.items || [];
    for (var i = 0; i < items.length; i++) {
        var it = items[i];
        var nk = _nimbusIngNorm(it.path);
        var pi = map[nk];
        if (!pi) continue;
        if (isNew[nk] && it.name) {
            try {
                pi.name = String(it.name);
                if (String(pi.name) === String(it.name)) { out.renamed++; out.undoSteps++; }
                else out.errors.push("rename not kept for " + it.path);
            } catch (e1) { out.errors.push("rename failed for " + it.path + ": " + (e1.message || e1)); }
        }
        if (isNew[nk] && it.label !== undefined && it.label !== null) {
            try { pi.setColorLabel(Number(it.label)); out.labeled++; out.undoSteps++; }
            catch (e2) { out.errors.push("label failed for " + it.path + ": " + (e2.message || e2)); }
        }
        if (it.proxy) {
            var pr = _nimbusIngAttach(pi, it.proxy);
            if (pr.ok && !pr.already) { out.proxiesAttached++; if (pr.verified === null) out.proxiesUnverified++; }
            else if (!pr.ok) out.errors.push("proxy for " + it.path + ": " + pr.error);
        }
    }
    // Read back: item counts per bin, straight from the project.
    var names = [];
    for (var n in binItems) { if (binItems.hasOwnProperty(n)) names.push(n); }
    for (var q = 0; q < names.length; q++) {
        var kids = binItems[names[q]].children, c = 0;
        for (var z = 0; z < kids.numItems; z++) { if (!_nimbusIngIsBin(kids[z])) c++; }
        out.counts[names[q]] = c;
    }
    if (out.proxiesUnverified) out.unverified.push("proxy attach: hasProxy() not available, attachProxy returned success");
    return _ok(out);
}

function nimbusIngestScan(optionsJson) {
    var opts = {};
    try { opts = JSON.parse(String(optionsJson || "{}")); } catch (e) { opts = {}; }
    if (!app.project) return _err("No project open");
    var rows = _nimbusIngWalk(app.project.rootItem, "", []);
    var items = [], bins = [], offline = 0;
    for (var i = 0; i < rows.length; i++) {
        var row = rows[i], it = row.item;
        if (row.isBin) { bins.push(row.bin ? row.bin + "/" + String(it.name) : String(it.name)); continue; }
        var path = _nimbusIngPath(it);
        if (!path) continue;                      // sequences, generated items
        var off;
        if (typeof it.isOffline === "function") off = !!_nimbusTry(function () { return it.isOffline(); }, false);
        else off = !(new File(path)).exists;
        if (off) offline++;
        var dur = _nimbusTry(function () { return _nimbusSecs(it.getOutPoint()) - _nimbusSecs(it.getInPoint()); }, 0);   // UNVERIFIED for offline items
        items.push({ id: String(_nimbusTry(function () { return it.nodeId; }, "")), name: String(it.name), path: path,
                     offline: off, bin: row.bin,
                     hasProxy: !!_nimbusTry(function () { return it.hasProxy(); }, false),
                     canProxy: !!_nimbusTry(function () { return it.canProxy(); }, false),
                     duration: dur > 0 ? dur : 0 });
    }
    var project = "";
    try { project = String(app.project.path || ""); } catch (e2) { project = ""; }
    return _ok({ project: project, items: items, bins: bins, offline: offline });
}

function _nimbusIngById(root) {
    var rows = _nimbusIngWalk(root, "", []);
    var map = {};
    for (var i = 0; i < rows.length; i++) {
        if (rows[i].isBin) continue;
        var id = String(_nimbusTry(function () { return rows[i].item.nodeId; }, ""));
        if (id) map[id] = rows[i].item;
    }
    return map;
}

function nimbusIngestRemap(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson || "{}")); } catch (e) { return _err("Invalid remap plan: " + e.message); }
    if (!app.project) return _err("No project open");
    var byId = _nimbusIngById(app.project.rootItem);
    var list = plan.items || [], results = [], relinked = 0;
    for (var i = 0; i < list.length; i++) {
        var row = list[i], it = byId[String(row.id)];
        var res = { id: row.id, ok: false, path: row.path };
        if (!it) { res.error = "item not found in the project"; results.push(res); continue; }
        var f = new File(String(row.path));
        if (!f.exists) { res.error = "file not found: " + row.path; results.push(res); continue; }
        if (typeof it.canChangeMediaPath === "function" && !_nimbusTry(function () { return it.canChangeMediaPath(); }, true)) {
            res.error = "Premiere says this item cannot change its media path"; results.push(res); continue;
        }
        res.was = _nimbusIngPath(it);
        try {
            var code = it.changeMediaPath(f.fsName, true);
            if (!_nimbusIngOk(code)) { res.error = "changeMediaPath returned " + code; results.push(res); continue; }
        } catch (e2) { res.error = String(e2.message || e2); results.push(res); continue; }
        var now = _nimbusIngPath(it);
        res.now = now;
        res.ok = _nimbusIngNorm(now) === _nimbusIngNorm(f.fsName);
        res.verified = res.ok;
        if (!res.ok) res.error = "read back shows " + now;
        else relinked++;
        results.push(res);
    }
    // changeMediaPath is not undoable (Adobe docs): Python keeps a journal (id, old path) to revert from.
    return _ok({ results: results, relinked: relinked, undoSteps: 0 });
}

function nimbusIngestAttach(planJson) {
    var plan;
    try { plan = JSON.parse(String(planJson || "{}")); } catch (e) { return _err("Invalid proxy plan: " + e.message); }
    if (!app.project) return _err("No project open");
    var byId = _nimbusIngById(app.project.rootItem);
    var list = plan.items || [], results = [], attached = 0, unverified = 0;
    for (var i = 0; i < list.length; i++) {
        var it = byId[String(list[i].id)];
        if (!it) { results.push({ id: list[i].id, ok: false, error: "item not found in the project" }); continue; }
        var r = _nimbusIngAttach(it, list[i].proxy);
        r.id = list[i].id;
        if (r.ok && !r.already) { attached++; if (r.verified === null) unverified++; }
        results.push(r);
    }
    return _ok({ results: results, attached: attached, unverified: unverified, undoSteps: 0 });
}

// Only for the scratch bin the smoke script creates; refuses every other name.
function nimbusIngestDropBin(name) {
    name = String(name || "");
    if (name.substr(0, 12) !== "Nimbus Smoke") return _err("refusing to delete bin " + name);
    var bin = _nimbusIngChildBin(app.project.rootItem, name);
    if (!bin) return _ok({ removed: false, reason: "no such bin" });
    try { bin.deleteBin(); } catch (e) { return _err("deleteBin failed: " + (e.message || e)); }
    return _ok({ removed: !_nimbusIngChildBin(app.project.rootItem, name) });
}

function nimbusIngestCaps() {
    var root = app.project ? app.project.rootItem : null;
    var sample = null;
    if (root && root.children) {
        var rows = _nimbusIngWalk(root, "", []);
        for (var i = 0; i < rows.length; i++) { if (!rows[i].isBin) { sample = rows[i].item; break; } }
    }
    function has(o, n) { return !!o && typeof o[n] === "function"; }
    return _ok({
        importFiles: has(app.project, "importFiles"), createBin: has(root, "createBin"),
        deleteBin: has(root && root.children && root.children.numItems ? root.children[0] : null, "deleteBin"),
        sampleItem: !!sample,
        changeMediaPath: sample ? has(sample, "changeMediaPath") : null, attachProxy: sample ? has(sample, "attachProxy") : null,
        hasProxy: sample ? has(sample, "hasProxy") : null, canProxy: sample ? has(sample, "canProxy") : null,
        isOffline: sample ? has(sample, "isOffline") : null, setColorLabel: sample ? has(sample, "setColorLabel") : null,
        getOutPoint: sample ? has(sample, "getOutPoint") : null, nodeId: sample ? !!sample.nodeId : null
    });
}
