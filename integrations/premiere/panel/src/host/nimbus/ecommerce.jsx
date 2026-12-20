// Nimbus ecommerce skill (editing/ecommerce.py): one template sequence x N products. ES3 ExtendScript.
// nimbusEcomSlots   read the template's slots by NAME ({title} {price} {compare} {discount} {cta} text, {image} {video} media)
// nimbusEcomBuild   ONE product: clone the template, fill text slots, swap placeholder media, read everything back
// nimbusEcomOverlay put a rendered overlay where a stubborn text slot was (Pillow fallback)
// nimbusEcomExport  queue many sequences in Media Encoder, start the queue ONCE
// nimbusEcomProbe   which of the UNVERIFIED calls this Premiere version has (see tools/smoke_checks/pr_ecommerce.py); changes nothing unless tryAssign=true
//
// UNVERIFIED (not confirmed in Adobe's docs; every one is read back, and the smoke script checks each on the real app):
//   - getMGTComponent().properties displayName == the name the template author gave the text field (non-AE-authored MOGRTs)
//   - Source Text property: getValue() is the JSON string with textEditValue, and setValue(json, true) takes it
//   - TrackItem.projectItem = otherItem (swap in place); fallback is remove + Track.overwriteClip at the same start
//   - ProjectItem.getProjectMetadata() XMP carries Column.Intrinsic.VideoInfo "W x H" (media pixel size for fit scale)
//   - Motion component props named "Scale", "Position", "Rotation"; Opacity component prop named "Opacity"

var NIMBUS_ECOM_TICKS = 254016000000;

function _nimbusEcomNorm(s) {
    return String(s === undefined || s === null ? "" : s).toLowerCase().replace(/[^a-z0-9]+/g, "");
}

// A name people give a slot -> 'title' | 'price' | 'compare' | 'discount' | 'cta' | 'image' | 'video' | "".
function _nimbusEcomSlotKey(name) {
    var n = _nimbusEcomNorm(name);
    var table = {
        title: "title", name: "title", productname: "title", producttitle: "title",
        price: "price", saleprice: "price", offerprice: "price", sellingprice: "price",
        compare: "compare", compareat: "compare", compareatprice: "compare", compareprice: "compare", mrp: "compare",
        oldprice: "compare", originalprice: "compare", wasprice: "compare",
        discount: "discount", discountpercent: "discount", off: "discount", save: "discount",
        cta: "cta", button: "cta", calltoaction: "cta",
        image: "image", img: "image", photo: "image", productimage: "image",
        video: "video", clip: "video", productvideo: "video"
    };
    return table.hasOwnProperty(n) ? table[n] : "";
}

function _nimbusEcomIsMedia(key) { return key === "image" || key === "video"; }

// '{image}' inside a clip or item name -> the slot key; "" when the name has no {token}.
function _nimbusEcomBraceKey(name) {
    var m = /\{([^{}]+)\}/.exec(String(name || ""));
    return m ? _nimbusEcomSlotKey(m[1]) : "";
}

function _nimbusEcomById(id) {
    if (!app.project || !id) return null;
    for (var i = 0; i < app.project.sequences.numSequences; i++) if (String(app.project.sequences[i].sequenceID || "") === String(id)) return app.project.sequences[i];
    return null;
}

function _nimbusEcomFindSequence(template, templateId) {
    if (!app.project) return null;
    var seqs = app.project.sequences, i;
    if (templateId) {
        for (i = 0; i < seqs.numSequences; i++) if (String(seqs[i].sequenceID || "") === String(templateId)) return seqs[i];
    }
    var want = String(template || "Product Template");
    if (want === "@active") return app.project.activeSequence;
    var low = want.toLowerCase();
    for (i = 0; i < seqs.numSequences; i++) if (String(seqs[i].name).toLowerCase() === low) return seqs[i];
    var hit = null;
    for (i = 0; i < seqs.numSequences; i++) {
        if (String(seqs[i].name).toLowerCase().lastIndexOf(low) >= 0) {
            if (hit) return null;      // two sequences contain the words: do not guess
            hit = seqs[i];
        }
    }
    return hit;
}

function _nimbusEcomSeqSize(seq) {
    var w = 0, h = 0;
    try { var s = seq.getSettings(); w = parseInt(s.videoFrameWidth, 10) || 0; h = parseInt(s.videoFrameHeight, 10) || 0; } catch (e) {}
    if (!w) w = parseInt(_nimbusTry(function () { return seq.frameSizeHorizontal; }, 0), 10) || 0;
    if (!h) h = parseInt(_nimbusTry(function () { return seq.frameSizeVertical; }, 0), 10) || 0;
    var tb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    return { width: w, height: h, fps: tb > 0 ? Math.round(NIMBUS_ECOM_TICKS / tb * 1000) / 1000 : 30 };
}

// Every slot in a sequence: [{field, kind, track, index, start, end, prop (text) , clipName}].
function _nimbusEcomScan(seq) {
    var slots = [];
    for (var t = 0; t < seq.videoTracks.numTracks; t++) {
        var tr = seq.videoTracks[t];
        for (var i = 0; i < tr.clips.numItems; i++) {
            var clip = tr.clips[i];
            var cname = String(_nimbusTry(function () { return clip.name; }, ""));
            var item = _nimbusTry(function () { return clip.projectItem; }, null);
            var iname = item ? String(_nimbusTry(function () { return item.name; }, "")) : "";
            var base = { track: t, index: i, start: _nimbusSecs(clip.start), end: _nimbusSecs(clip.end), clipName: cname };
            var comp = null;
            try { comp = clip.getMGTComponent(); } catch (e0) { comp = null; }
            var found = 0, p;
            if (comp && comp.properties) {
                for (p = 0; p < comp.properties.numItems; p++) {
                    var prop = comp.properties[p];
                    var key = _nimbusEcomSlotKey(_nimbusTry(function () { return prop.displayName; }, ""));
                    if (key && !_nimbusEcomIsMedia(key) && _nimbusEcomLooksText(prop)) {
                        slots.push({ field: key, kind: "text", track: t, index: i, start: base.start, end: base.end,
                            clipName: cname, prop: String(_nimbusTry(function () { return prop.displayName; }, "")), propIndex: p, mgt: true });
                        found++;
                    }
                }
                // a clip named {title} with one text field and no field of that name: the single field is the slot
                var bk = _nimbusEcomBraceKey(cname);
                if (!found && bk && !_nimbusEcomIsMedia(bk)) {
                    for (p = 0; p < comp.properties.numItems; p++) {
                        var pr2 = comp.properties[p];
                        if (_nimbusEcomLooksText(pr2)) {
                            slots.push({ field: bk, kind: "text", track: t, index: i, start: base.start, end: base.end, clipName: cname,
                                prop: String(_nimbusTry(function () { return pr2.displayName; }, "")), propIndex: p, mgt: true });
                            found++;
                            break;
                        }
                    }
                }
            }
            if (!found) {
                var mk = _nimbusEcomBraceKey(cname) || _nimbusEcomBraceKey(iname);
                if (mk && _nimbusEcomIsMedia(mk)) {
                    slots.push({ field: mk, kind: "media", track: t, index: i, start: base.start, end: base.end, clipName: cname, mgt: false });
                }
            }
        }
    }
    return slots;
}

// ---- Source Text values: a JSON string (sometimes after a binary header) holding textEditValue, or plain text.

function _nimbusEcomParse(raw) {
    var s = String(raw), obj = null, header = "";
    try { obj = JSON.parse(s); } catch (e1) { obj = null; }
    if (!obj || typeof obj !== "object") {
        var brace = s.search(/\{/);
        if (brace < 0) return null;
        try { obj = JSON.parse(s.substring(brace)); header = s.substring(0, brace); } catch (e2) { return null; }
    }
    return { header: header, obj: obj };
}

function _nimbusEcomTextOf(obj) {
    if (!obj) return null;
    if (obj.textEditValue !== undefined) return String(obj.textEditValue);
    if (obj.mTextParam && obj.mTextParam.mStyleSheet && obj.mTextParam.mStyleSheet.mText !== undefined) return String(obj.mTextParam.mStyleSheet.mText);
    if (obj.mTextString !== undefined) return String(obj.mTextString);
    return null;
}

function _nimbusEcomLooksText(prop) {
    var v = null;
    try { v = prop.getValue(); } catch (e) { return false; }
    if (typeof v !== "string") return false;
    var parts = _nimbusEcomParse(v);
    if (parts) return _nimbusEcomTextOf(parts.obj) !== null;
    // UNVERIFIED: some templates expose Source Text as the plain string; accept it when the field says it is text
    return /text/.test(_nimbusEcomNorm(_nimbusTry(function () { return prop.displayName; }, "")));
}

function _nimbusEcomReadText(prop) {
    try {
        var v = prop.getValue();
        var parts = _nimbusEcomParse(v);
        if (parts) return _nimbusEcomTextOf(parts.obj);
        return typeof v === "string" ? v : null;
    } catch (e) { return null; }
}

// One way to write text. method: "json" (replace textEditValue in the JSON) | "plain" (the value is the text).
function _nimbusEcomWriteWith(prop, text, method) {
    try {
        if (method === "json") {
            var parts = _nimbusEcomParse(prop.getValue());
            if (!parts) return false;
            var o = parts.obj, touched = false;
            if (o.textEditValue !== undefined) { o.textEditValue = text; o.fontTextRunLength = [text.length]; touched = true; }
            if (o.mTextParam && o.mTextParam.mStyleSheet && o.mTextParam.mStyleSheet.mText !== undefined) { o.mTextParam.mStyleSheet.mText = text; touched = true; }
            if (o.mTextString !== undefined) { o.mTextString = text; touched = true; }
            if (!touched) return false;
            prop.setValue(parts.header + JSON.stringify(o), true);
        } else {
            // never overwrite a styled JSON value with bare text: that wipes the template's font and colour
            var cur = _nimbusEcomParse(prop.getValue());
            if (cur && _nimbusEcomTextOf(cur.obj) !== null) return false;
            prop.setValue(text, true);
        }
        return _nimbusEcomReadText(prop) === text;
    } catch (e) { return false; }
}

// Try each method in order until a read-back matches. Returns the method that worked, or "".
function _nimbusEcomWriteText(prop, text, order) {
    for (var i = 0; i < order.length; i++) if (_nimbusEcomWriteWith(prop, text, order[i])) return order[i];
    return "";
}

// ---- components and properties

function _nimbusEcomComp(clip, name) {
    var comps = _nimbusTry(function () { return clip.components; }, null);
    if (!comps) return null;
    for (var i = 0; i < comps.numItems; i++) {
        var c = comps[i];
        if (String(_nimbusTry(function () { return c.displayName; }, "")).toLowerCase() === name.toLowerCase()) return c;
    }
    return null;
}

function _nimbusEcomProp(clip, compName, propName) {
    var comp = _nimbusEcomComp(clip, compName);
    if (!comp || !comp.properties) return null;
    for (var i = 0; i < comp.properties.numItems; i++) {
        var p = comp.properties[i];
        if (String(_nimbusTry(function () { return p.displayName; }, "")).toLowerCase() === propName.toLowerCase()) return p;
    }
    return null;
}

// ---- project items

function _nimbusEcomBin(name) {
    var root = app.project.rootItem, i;
    for (i = 0; i < root.children.numItems; i++) {
        var ch = root.children[i];
        if (ch && ch.name === name && ch.type === ProjectItemType.BIN) return ch;
    }
    var made = null;
    try { made = root.createBin(name); } catch (e) { made = null; }
    if (made) return made;
    for (i = 0; i < root.children.numItems; i++) {
        var c2 = root.children[i];
        if (c2 && c2.name === name && c2.type === ProjectItemType.BIN) return c2;
    }
    return null;
}

function _nimbusEcomKey(path) {
    return String(new File(String(path)).fsName).toLowerCase().replace(/\\/g, "/");
}

function _nimbusEcomFindItem(bin, key) {
    for (var i = 0; i < bin.children.numItems; i++) {
        var ch = bin.children[i];
        var p = "";
        try { p = ch && ch.getMediaPath ? String(ch.getMediaPath() || "") : ""; } catch (e) { p = ""; }
        if (p && _nimbusEcomKey(p) === key) return ch;
    }
    return null;
}

// The project item for a media file, imported once into `binName`. {item, imported}.
function _nimbusEcomImport(path, binName) {
    var file = new File(String(path));
    if (!file.exists) return { error: "file is missing: " + path };
    var bin = _nimbusEcomBin(binName);
    if (!bin) return { error: "could not make the bin " + binName };
    var key = _nimbusEcomKey(path);
    var item = _nimbusEcomFindItem(bin, key);
    var imported = false;
    if (!item) {
        var ok = false;
        try { ok = app.project.importFiles([file.fsName], true, bin, false); } catch (e) { return { error: "Premiere could not import " + path + ": " + e.message }; }
        if (ok === false) return { error: "Premiere refused to import " + path };
        item = _nimbusEcomFindItem(bin, key);
        imported = true;
    }
    if (!item) return { error: "imported " + path + " but could not find it in the bin" };
    return { item: item, imported: imported };
}

// Pixel size of a project item: [w, h] or null. UNVERIFIED: the XMP metadata string.
function _nimbusEcomItemSize(item) {
    if (!item) return null;
    var xmp = "";
    try { xmp = String(item.getProjectMetadata()); } catch (e) { return null; }
    var m = /VideoInfo[^0-9]{0,40}(\d{2,5})\s*x\s*(\d{2,5})/.exec(xmp);
    return m ? [parseInt(m[1], 10), parseInt(m[2], 10)] : null;
}

// A Time at the same tick as an existing one: seconds round-trip through floats and can land half a frame off.
function _nimbusEcomTimeAt(ticks, secs) {
    var t = new Time();
    if (ticks !== "" && ticks !== null && ticks !== undefined) {
        try { t.ticks = String(ticks); } catch (e) {}
        if (Math.abs(Number(t.seconds) - secs) < 0.001) return t;
    }
    t = new Time();
    t.seconds = secs;
    return t;
}

function _nimbusEcomClipAt(track, start, tol) {
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - start) <= tol) return { clip: c, index: i };
    }
    return null;
}

// ---- nimbusEcomSlots

function nimbusEcomSlots(template, templateId) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = _nimbusEcomFindSequence(template, templateId);
        if (!seq) {
            return _err("No sequence named '" + String(template || "Product Template") + "' (or the name matches more than one): name the template sequence");
        }
        var size = _nimbusEcomSeqSize(seq);
        var slots = _nimbusEcomScan(seq);
        var clean = [];
        for (var i = 0; i < slots.length; i++) {
            var s = slots[i];
            clean.push({ field: s.field, kind: s.kind, track: s.track, index: s.index, start: s.start, end: s.end, clip: s.clipName, prop: s.prop || "", mgt: !!s.mgt });
        }
        return _ok({ sequenceId: String(seq.sequenceID || ""), name: String(seq.name), width: size.width, height: size.height,
            fps: size.fps, slots: clean });
    } catch (e) { return _err("nimbusEcomSlots failed: " + e.message); }
}

// ---- cloning

function _nimbusEcomSeqNames() {
    var names = {};
    for (var i = 0; i < app.project.sequences.numSequences; i++) names[String(app.project.sequences[i].name)] = true;
    return names;
}

function _nimbusEcomClone(src, wanted) {
    var before = {}, i;
    for (i = 0; i < app.project.sequences.numSequences; i++) before[String(app.project.sequences[i].sequenceID || i)] = true;
    var count = app.project.sequences.numSequences;
    var res;
    try { res = src.clone(); } catch (e) { return { error: "Premiere could not clone the template: " + e.message }; }
    if (res === false) return { error: "Premiere refused to clone the template" };
    if (app.project.sequences.numSequences !== count + 1) return { error: "Cloning added " + (app.project.sequences.numSequences - count) + " sequences, expected 1" };
    var copy = null;
    for (i = 0; i < app.project.sequences.numSequences; i++) {
        var id = String(app.project.sequences[i].sequenceID || "");
        if (id && !before[id] && id !== String(src.sequenceID || "")) { copy = app.project.sequences[i]; break; }
    }
    if (!copy) return { error: "Cloned the template but could not find the copy" };
    var names = _nimbusEcomSeqNames();
    var name = wanted, n = 1;
    delete names[String(copy.name)];
    while (names[name]) { n++; name = wanted + " (" + n + ")"; }
    try { copy.name = name; } catch (e2) { return { error: "Could not rename the clone to " + name, copy: copy }; }
    if (String(copy.name) !== name) return { error: "Rename of the clone did not stick (" + String(copy.name) + ")", copy: copy };
    return { seq: copy, name: name };
}

// ---- text slots

function _nimbusEcomFillText(seq, slots, texts, order) {
    var out = [];
    for (var i = 0; i < slots.length; i++) {
        var s = slots[i];
        if (s.kind !== "text") continue;
        var want = texts.hasOwnProperty(s.field) && texts[s.field] !== null ? String(texts[s.field]) : "";
        var row = { field: s.field, kind: "text", track: s.track, clipIndex: s.index, start: s.start, end: s.end, ok: false, verified: false,
            method: "", note: "", stubborn: false };
        var clip = null;
        try { clip = seq.videoTracks[s.track].clips[s.index]; } catch (e) { clip = null; }
        var comp = null;
        try { comp = clip ? clip.getMGTComponent() : null; } catch (e2) { comp = null; }
        var prop = comp && comp.properties && s.propIndex < comp.properties.numItems ? comp.properties[s.propIndex] : null;
        if (!prop) { row.note = "text field not found on the clone"; out.push(row); continue; }
        if (_nimbusEcomReadText(prop) === want) { row.ok = true; row.verified = true; row.method = "already"; out.push(row); continue; }
        var how = _nimbusEcomWriteText(prop, want, order);
        if (how) { row.ok = true; row.verified = true; row.method = how; }
        else { row.note = "the template field would not take the text (read back: " + String(_nimbusEcomReadText(prop)) + ")"; row.stubborn = true; }
        out.push(row);
    }
    return out;
}

// ---- media slots

// Copy of the placeholder's Motion/Opacity values worth keeping (Position, Rotation, Opacity), read before it goes.
function _nimbusEcomLook(clip) {
    var look = { scale: null, position: null, rotation: null, opacity: null };
    var p = _nimbusEcomProp(clip, "Motion", "Scale"); if (p) look.scale = _nimbusTry(function () { return p.getValue(); }, null);
    var q = _nimbusEcomProp(clip, "Motion", "Position"); if (q) look.position = _nimbusTry(function () { return q.getValue(); }, null);
    var r = _nimbusEcomProp(clip, "Motion", "Rotation"); if (r) look.rotation = _nimbusTry(function () { return r.getValue(); }, null);
    var o = _nimbusEcomProp(clip, "Opacity", "Opacity"); if (o) look.opacity = _nimbusTry(function () { return o.getValue(); }, null);
    return look;
}

function _nimbusEcomApplyLook(clip, look, scalePct) {
    var done = { scale: null, kept: [] };
    var s = _nimbusEcomProp(clip, "Motion", "Scale");
    if (s && scalePct !== null && scalePct !== undefined) {
        try { s.setValue(scalePct, true); done.scale = Number(s.getValue()); } catch (e) { done.scale = null; }
    }
    var pairs = [["Motion", "Position", look.position], ["Motion", "Rotation", look.rotation], ["Opacity", "Opacity", look.opacity]];
    for (var i = 0; i < pairs.length; i++) {
        if (pairs[i][2] === null || pairs[i][2] === undefined) continue;
        var p = _nimbusEcomProp(clip, pairs[i][0], pairs[i][1]);
        if (!p) continue;
        try { p.setValue(pairs[i][2], true); done.kept.push(pairs[i][1]); } catch (e2) {}
    }
    return done;
}

// Percent scale that fits (or fills) newSize into the box the placeholder showed; box = placeholder size x its scale, or the frame.
function _nimbusEcomScaleFor(newSize, boxW, boxH, mode) {
    if (!newSize || !newSize[0] || !newSize[1] || !boxW || !boxH) return null;
    var a = boxW / newSize[0], b = boxH / newSize[1];
    return 100 * (mode === "fill" ? Math.max(a, b) : Math.min(a, b));
}

function _nimbusEcomSwapMedia(seq, slot, path, opts, size, seqSize) {
    var row = { field: slot.field, kind: "media", track: slot.track, clipIndex: slot.index, start: slot.start, end: slot.end, ok: false,
        verified: false, method: "", note: "" };
    var imp = _nimbusEcomImport(path, opts.bin || "Nimbus Products");
    if (imp.error) { row.note = imp.error; return row; }
    var track = seq.videoTracks[slot.track];
    var clip = track.clips[slot.index];
    var origItem = _nimbusTry(function () { return clip.projectItem; }, null);
    var oldSize = _nimbusEcomItemSize(origItem);
    var look = _nimbusEcomLook(clip);
    var newSize = size && size.length === 2 ? size : _nimbusEcomItemSize(imp.item);
    var boxW = seqSize.width, boxH = seqSize.height;
    if (oldSize && look.scale !== null && !isNaN(Number(look.scale))) { boxW = oldSize[0] * Number(look.scale) / 100; boxH = oldSize[1] * Number(look.scale) / 100; }
    var pct = _nimbusEcomScaleFor(newSize, boxW, boxH, opts.fit === "fill" ? "fill" : "fit");
    var want = _nimbusEcomKey(path);
    var order = opts.swapOrder && opts.swapOrder.length ? opts.swapOrder : ["projectitem", "remove_overwrite"];
    var start = slot.start, end = slot.end;
    var startTicks = _nimbusTry(function () { return String(clip.start.ticks); }, "");
    var endTicks = _nimbusTry(function () { return String(clip.end.ticks); }, "");
    for (var k = 0; k < order.length; k++) {
        var method = order[k];
        var target = null;
        if (method === "projectitem") {
            // UNVERIFIED: assigning TrackItem.projectItem swaps the media in place and keeps effects and position.
            try { clip.projectItem = imp.item; } catch (e) { continue; }
            var back = _nimbusTry(function () { return clip.projectItem.getMediaPath(); }, "");
            if (!back || _nimbusEcomKey(back) !== want) continue;
            target = clip;
        } else if (method === "remove_overwrite") {
            try { clip.remove(false, false); } catch (e2) { row.note = "could not remove the placeholder: " + e2.message; continue; }
            var placed = false;
            try { track.overwriteClip(imp.item, _nimbusEcomTimeAt(startTicks, start)); placed = true; } catch (e3) { placed = false; }
            var at = placed ? _nimbusEcomClipAt(track, start, 0.05) : null;
            if (!at) {
                // put the placeholder back so the template is not left with a hole
                try { if (origItem) track.overwriteClip(origItem, _nimbusEcomTimeAt(startTicks, start)); } catch (e4) {}
                row.note = "overwriteClip did not place the media";
                clip = _nimbusTry(function () { var a = _nimbusEcomClipAt(track, start, 0.05); return a ? a.clip : null; }, null) || clip;
                continue;
            }
            target = at.clip;
            try { target.end = _nimbusEcomTimeAt(endTicks, end); } catch (e5) {}
        }
        if (!target) continue;
        var back2 = _nimbusTry(function () { return target.projectItem.getMediaPath(); }, "");
        var landed = back2 && _nimbusEcomKey(back2) === want;
        var done = _nimbusEcomApplyLook(target, look, pct);
        row.method = method;
        row.ok = !!landed;
        row.verified = !!landed && Math.abs(_nimbusSecs(target.start) - start) < 0.1;
        row.scale = done.scale;
        row.scaleWanted = pct;
        row.keptLook = done.kept;
        row.end = _nimbusSecs(target.end);
        row.imported = imp.imported;
        row.note = "";
        if (pct === null) row.note = "media size unknown, scale left as the placeholder had it";
        else if (done.scale === null) row.note = "scale not applied";
        if (Math.abs(row.end - end) > 0.1) row.note += (row.note ? "; " : "") + "length differs from the placeholder (" + row.end + " vs " + end + ")";
        return row;
    }
    if (!row.note) row.note = "no swap method worked (" + order.join(", ") + ")";
    return row;
}

// ---- nimbusEcomBuild: rowJson {handle, texts:{title,price,compare,discount,cta}, media:{image,video}, mediaSize:{image:[w,h]}}
// optionsJson {template, templateId, fit, swapOrder, textOrder, bin}

function nimbusEcomBuild(rowJson, optionsJson) {
    try {
        if (!app.project) return _err("No project is open");
        var row, opts;
        try { row = JSON.parse(String(rowJson || "{}")); } catch (e0) { return _err("rowJson is not valid JSON"); }
        try { opts = JSON.parse(String(optionsJson || "{}")); } catch (e1) { return _err("optionsJson is not valid JSON"); }
        if (!row.handle) return _err("row has no handle");
        var src = _nimbusEcomFindSequence(opts.template, opts.templateId);
        if (!src) return _err("Template sequence not found: " + String(opts.template || "Product Template"));
        var tplName = String(src.name);
        var cl = _nimbusEcomClone(src, tplName + " - " + row.handle);
        if (cl.error) return _err(cl.error);
        var seq = cl.seq;
        var size = _nimbusEcomSeqSize(seq);
        var slots = _nimbusEcomScan(seq);
        var order = opts.textOrder && opts.textOrder.length ? opts.textOrder : ["json", "plain"];
        var results = _nimbusEcomFillText(seq, slots, row.texts || {}, order);
        // media: most track items first so a removed placeholder never shifts a later one's index
        var media = [];
        var s;
        for (s = 0; s < slots.length; s++) if (slots[s].kind === "media") media.push(slots[s]);
        media.sort(function (a, b) { return a.track !== b.track ? b.track - a.track : b.index - a.index; });
        var m;
        for (m = 0; m < media.length; m++) {
            var slot = media[m];
            var path = row.media && row.media[slot.field] ? row.media[slot.field] : "";
            if (!path) {
                results.push({ field: slot.field, kind: "media", track: slot.track, clipIndex: slot.index, start: slot.start, end: slot.end,
                    ok: false, verified: false, method: "", note: "this row has no " + slot.field });
                continue;
            }
            var sz = row.mediaSize && row.mediaSize[slot.field] ? row.mediaSize[slot.field] : null;
            results.push(_nimbusEcomSwapMedia(seq, slot, path, opts, sz, size));
        }
        var writes = 0, swaps = 0;
        for (var r = 0; r < results.length; r++) {
            if (results[r].kind === "text" && results[r].ok && results[r].method !== "already") writes++;
            if (results[r].kind === "media" && results[r].ok) swaps++;
        }
        return _ok({ sequenceId: String(seq.sequenceID || ""), name: cl.name, handle: row.handle, template: tplName,
            width: size.width, height: size.height, fps: size.fps, slots: results,
            undoSteps: 2 + writes + swaps * 4 });          // clone + rename + each write + (remove, place, trim, scale) per swap: an estimate
    } catch (e) { return _err("nimbusEcomBuild failed: " + e.message); }
}

// ---- nimbusEcomOverlay: Pillow fallback for a text field that would not set

function nimbusEcomOverlay(sequenceId, path, bin, track, start, seconds, replaceClip) {
    try {
        var seq = _nimbusEcomById(sequenceId);
        if (!seq) return _err("Sequence not found");
        start = Number(start); seconds = Number(seconds); track = parseInt(track, 10);
        if (isNaN(start) || isNaN(track) || track < 0 || track >= seq.videoTracks.numTracks) return _err("bad track or start");
        var tr = seq.videoTracks[track];
        var steps = 0;
        if (replaceClip === true || String(replaceClip) === "true") {
            var at = _nimbusEcomClipAt(tr, start, 0.05);
            if (at) { try { at.clip.remove(false, false); steps++; } catch (e) { return _err("Could not remove the stubborn template clip: " + e.message); } }
        }
        var imp = _nimbusEcomImport(path, bin || "Nimbus Graphics");
        if (imp.error) return _err(imp.error);
        if (imp.imported) steps++;
        try { tr.overwriteClip(imp.item, _secondsToTime(start)); steps++; } catch (e2) { return _err("overwriteClip failed: " + e2.message); }
        var found = _nimbusEcomClipAt(tr, start, 0.1);
        if (!found) return _err("Placed the overlay but could not find it on V" + (track + 1));
        if (seconds > 0) { try { found.clip.end = _secondsToTime(start + seconds); steps++; } catch (e3) {} }
        return _ok({ trackIndex: track, start: _nimbusSecs(found.clip.start), end: _nimbusSecs(found.clip.end), undoSteps: steps, verified: true });
    } catch (e4) { return _err("nimbusEcomOverlay failed: " + e4.message); }
}

// ---- nimbusEcomExport: queue every job in Media Encoder, then startBatch ONCE
// jobsJson [{sequenceId, outputPath}], presetPath, removeOnDone

function nimbusEcomExport(jobsJson, presetPath, removeOnDone) {
    try {
        var jobs;
        try { jobs = JSON.parse(String(jobsJson || "[]")); } catch (e0) { return _err("jobsJson is not valid JSON"); }
        var preset = new File(String(presetPath || ""));
        if (!preset.exists) return _err("Export preset not found: " + presetPath);
        var enc = _nimbusTry(function () { return app.encoder; }, null);
        if (!enc || typeof enc.encodeSequence !== "function" || typeof enc.startBatch !== "function")
            return _err("Adobe Media Encoder export is not available in this Premiere version");
        var launched = enc.launchEncoder();
        if (launched !== undefined && launched !== 0 && launched !== true) return _err("Could not launch Adobe Media Encoder (status " + launched + ")");
        var queued = [], failed = [];
        for (var i = 0; i < jobs.length; i++) {
            var j = jobs[i];
            var seq = _nimbusEcomById(j.sequenceId);
            if (!seq) { failed.push({ sequenceId: j.sequenceId, why: "sequence not found" }); continue; }
            var out = new File(String(j.outputPath));
            if (out.parent && !out.parent.exists) { try { out.parent.create(); } catch (e1) {} }
            var id = enc.encodeSequence(seq, out.fsName, preset.fsName, 0, (removeOnDone === false || String(removeOnDone) === "false") ? 0 : 1);
            id = (typeof id === "string") ? id.replace(/^\s+|\s+$/g, "") : "";
            if (!id || id === "0") { failed.push({ sequenceId: j.sequenceId, handle: String(seq.name), why: "Media Encoder gave no job id" }); continue; }
            queued.push({ sequenceId: j.sequenceId, outputPath: String(out.fsName), jobID: id });
        }
        var started = false;
        if (queued.length) {
            var st = enc.startBatch();
            started = (st === undefined || st === 0 || st === true);
        }
        return _ok({ queued: queued, failed: failed, started: started });
    } catch (e) { return _err("nimbusEcomExport failed: " + e.message); }
}

// ---- nimbusEcomProbe: which UNVERIFIED calls exist on this Premiere. Changes nothing (tryAssign=true also tests TrackItem.projectItem assignment).

function nimbusEcomProbe(templateName, tryAssign) {
    try {
        var out = { seqClone: false, seqImportMGT: false, trackOverwrite: false, clipRemove: false, getMGTComponent: null,
            projectItemAssignable: null, metadataXmp: null, mediaSize: null, importFiles: false, encoder: false, startBatch: false,
            motionScale: null, textFields: null, notes: [] };
        if (!app.project) return _err("No project is open");
        var seq = (templateName ? _nimbusEcomFindSequence(templateName, "") : null) || app.project.activeSequence;
        out.importFiles = typeof app.project.importFiles === "function";
        var enc = _nimbusTry(function () { return app.encoder; }, null);
        out.encoder = !!(enc && typeof enc.encodeSequence === "function");
        out.startBatch = !!(enc && typeof enc.startBatch === "function");
        if (!seq) { out.notes.push("no sequence to probe"); return _ok(out); }
        out.seqClone = typeof seq.clone === "function";
        out.seqImportMGT = typeof seq.importMGT === "function";
        var tr = seq.videoTracks.numTracks ? seq.videoTracks[0] : null;
        out.trackOverwrite = !!(tr && typeof tr.overwriteClip === "function");
        var clip = null, t, i;
        for (t = 0; t < seq.videoTracks.numTracks && !clip; t++) if (seq.videoTracks[t].clips.numItems) clip = seq.videoTracks[t].clips[0];
        if (!clip) { out.notes.push("the sequence has no clips: clip-level calls not probed"); return _ok(out); }
        out.clipRemove = typeof clip.remove === "function";
        var item = _nimbusTry(function () { return clip.projectItem; }, null);
        if (item) {
            out.metadataXmp = typeof item.getProjectMetadata === "function";
            var sz = _nimbusEcomItemSize(item);
            out.mediaSize = sz ? sz : null;
            // assigning the clip's own item to itself is an edit (it may add an undo step): only when asked
            if (tryAssign === true || String(tryAssign) === "true") try { clip.projectItem = item; out.projectItemAssignable = true; } catch (e1) { out.projectItemAssignable = false; out.notes.push("projectItem assignment: " + e1.message); }
        }
        out.motionScale = !!_nimbusEcomProp(clip, "Motion", "Scale");
        try { out.getMGTComponent = typeof clip.getMGTComponent === "function"; } catch (e2) { out.getMGTComponent = false; }
        var slots = _nimbusEcomScan(seq), fields = [];
        for (i = 0; i < slots.length; i++) fields.push(slots[i].field + ":" + slots[i].kind);
        out.textFields = fields;
        return _ok(out);
    } catch (e) { return _err("nimbusEcomProbe failed: " + e.message); }
}
