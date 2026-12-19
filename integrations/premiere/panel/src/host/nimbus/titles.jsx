// Nimbus titles skill (editing/titles.py): put a rendered title overlay (or a .mogrt) on the timeline.
// ES3 ExtendScript. Each function does the whole job in one call and reads the result back (verified).
// Reading MOGRT text JSON follows the approach in hetpatel-11/adobe_premiere_pro_mcp (MIT).

function _nimbusTitlesKey(path) {
    return String(new File(String(path)).fsName).toLowerCase().replace(/\\/g, "/");
}

// The bin named name at the top of the project; created when it is missing.
function _nimbusTitlesBin(name) {
    var root = app.project.rootItem;
    for (var i = 0; i < root.children.numItems; i++) {
        var ch = root.children[i];
        if (ch && ch.name === name && ch.type === ProjectItemType.BIN) return ch;
    }
    var made = null;
    try { made = root.createBin(name); } catch (e) { made = null; }
    if (made) return made;
    for (var j = 0; j < root.children.numItems; j++) {
        var c2 = root.children[j];
        if (c2 && c2.name === name && c2.type === ProjectItemType.BIN) return c2;
    }
    return null;
}

// The project item in a bin whose media file is path (so a title rendered twice is imported once).
function _nimbusTitlesFindItem(bin, key) {
    for (var i = 0; i < bin.children.numItems; i++) {
        var ch = bin.children[i];
        var p = "";
        try { p = ch && ch.getMediaPath ? String(ch.getMediaPath() || "") : ""; } catch (e) { p = ""; }
        if (p && _nimbusTitlesKey(p) === key) return ch;
    }
    return null;
}

// Make sure video track index exists. Premiere's DOM cannot add tracks, so the QE interface goes first (all the
// missing tracks in one call, on top); addVideoTrack (premiere.jsx) is the fallback. Returns how many were added, or -1.
function _nimbusTitlesEnsureTrack(seq, index) {
    var first = seq.videoTracks.numTracks;
    if (first > index) return 0;
    if (index + 1 - first > 12) return -1;
    try {
        app.enableQE();
        var q = qe.project.getActiveSequence();
        q.addTracks(index + 1 - first, first, 0, 1, 0, 0, 0);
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

// True when no clip on the track overlaps [a, b].
function _nimbusTitlesFree(track, a, b) {
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        var s = _nimbusSecs(c.start);
        var e = _nimbusSecs(c.end);
        if (s < b - 0.001 && e > a + 0.001) return false;
    }
    return true;
}

// The clip on a track that starts at about t (the newest when several do), or null.
function _nimbusTitlesClipAt(track, t, tol) {
    var best = null;
    for (var i = 0; i < track.clips.numItems; i++) {
        var c = track.clips[i];
        if (Math.abs(_nimbusSecs(c.start) - t) <= tol) best = { clip: c, index: i };
    }
    return best;
}

// Import the overlay file into the bin (once) and overwrite it onto video track `track` at `start` seconds.
// Fails, changing nothing on the timeline, when the track is locked or already has a clip in the way.
function nimbusTitlesPlace(path, bin, start, track, seconds, label) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        start = Number(start);
        track = parseInt(track, 10);
        seconds = Number(seconds);
        if (isNaN(start) || start < 0) return _err("start must be a time in seconds, 0 or more");
        if (isNaN(track) || track < 0) return _err("track must be a video track index, 0 or more");
        var file = new File(String(path));
        if (!file.exists) return _err("The title file is missing: " + path);
        var binItem = _nimbusTitlesBin(String(bin || "Nimbus Graphics"));
        if (!binItem) return _err("Could not create the Nimbus Graphics bin");

        var key = _nimbusTitlesKey(path);
        var item = _nimbusTitlesFindItem(binItem, key);
        var imported = false;
        if (!item) {
            try { app.project.importFiles([file.fsName], true, binItem, false); }
            catch (ie) { return _err("Premiere could not import the title: " + ie.message); }
            item = _nimbusTitlesFindItem(binItem, key);
            if (!item) return _err("Premiere imported the title but it is not in the Nimbus Graphics bin");
            imported = true;
        }

        var span = seconds;
        if (isNaN(span) || span <= 0) {
            span = 0;
            try { span = _nimbusSecs(item.getOutPoint()) - _nimbusSecs(item.getInPoint()); } catch (de) { span = 0; }
            if (!(span > 0)) span = 3;
        }
        if (track < seq.videoTracks.numTracks) {
            var existing = seq.videoTracks[track];
            if (_nimbusTry(function () { return existing.isLocked(); }, false)) return _err("V" + (track + 1) + " is locked");
            if (!_nimbusTitlesFree(existing, start, start + span)) return _err("V" + (track + 1) + " already has a clip there");
        }
        var added = _nimbusTitlesEnsureTrack(seq, track);
        if (added < 0) return _err("Could not add video track V" + (track + 1));

        var tr = seq.videoTracks[track];
        try { seq.overwriteClip(item, _secondsToTime(start), track, 0); }
        catch (oe) { return _err("Premiere refused to place the title: " + oe.message); }

        var found = _nimbusTitlesClipAt(tr, start, 0.05);
        if (!found) return _err("Placed the title but could not find it on V" + (track + 1) + "; check the timeline");
        var clipName = String(_nimbusTry(function () { return found.clip.name; }, ""));
        if (label) {
            try { found.clip.name = String(label); } catch (ne) { /* older versions keep the file name */ }
            clipName = String(_nimbusTry(function () { return found.clip.name; }, clipName));
        }
        return _ok({
            trackIndex: track, clipIndex: found.index, name: clipName,
            start: _nimbusSecs(found.clip.start), end: _nimbusSecs(found.clip.end),
            imported: imported, addedTracks: added, undoSteps: 1 + (imported ? 1 : 0) + added,
            verified: true
        });
    } catch (e) { return _err("nimbusTitlesPlace failed: " + e.message); }
}

// Text-carrying MOGRT properties hold a JSON string (sometimes after a binary header). Returns the parts or null.
function _nimbusTitlesParseText(raw) {
    var s = String(raw);
    var header = "";
    var obj = null;
    try { obj = JSON.parse(s); } catch (e1) { obj = null; }
    if (!obj || typeof obj !== "object") {
        var brace = s.search(/\{/);
        if (brace < 0) return null;
        try { obj = JSON.parse(s.substring(brace)); header = s.substring(0, brace); } catch (e2) { return null; }
    }
    return { header: header, obj: obj };
}

function _nimbusTitlesTextOf(obj) {
    if (!obj) return null;
    if (obj.textEditValue !== undefined) return String(obj.textEditValue);
    if (obj.mTextParam && obj.mTextParam.mStyleSheet && obj.mTextParam.mStyleSheet.mText !== undefined) return String(obj.mTextParam.mStyleSheet.mText);
    if (obj.mTextString !== undefined) return String(obj.mTextString);
    return null;
}

// Write `text` into one text property and read it back. Returns true only when the read-back matches.
function _nimbusTitlesWriteText(prop, text) {
    try {
        var parts = _nimbusTitlesParseText(prop.getValue());
        if (!parts) return false;
        var o = parts.obj;
        var touched = false;
        if (o.textEditValue !== undefined) { o.textEditValue = text; o.fontTextRunLength = [text.length]; touched = true; }
        if (o.mTextParam && o.mTextParam.mStyleSheet && o.mTextParam.mStyleSheet.mText !== undefined) { o.mTextParam.mStyleSheet.mText = text; touched = true; }
        if (o.mTextString !== undefined) { o.mTextString = text; touched = true; }
        if (!touched) return false;
        prop.setValue(parts.header + JSON.stringify(o), true);
        var back = _nimbusTitlesParseText(prop.getValue());
        return !!back && _nimbusTitlesTextOf(back.obj) === text;
    } catch (e) { return false; }
}

// The properties of a MOGRT clip that hold editable text, in panel order.
function _nimbusTitlesTextProps(clip) {
    var out = [];
    var comp = null;
    try { comp = clip.getMGTComponent(); } catch (e) { comp = null; }
    if (!comp || !comp.properties) return out;
    for (var i = 0; i < comp.properties.numItems; i++) {
        var p = comp.properties[i];
        var v = null;
        try { v = p.getValue(); } catch (e2) { v = null; }
        if (typeof v === "string" && _nimbusTitlesParseText(v) && _nimbusTitlesTextOf(_nimbusTitlesParseText(v).obj) !== null) {
            out.push({ prop: p, name: String(_nimbusTry(function () { return p.displayName; }, "")) });
        }
    }
    return out;
}

// Insert a .mogrt at `start` on video track `track` and fill in its text fields (textsJson = ["Name", "Role"]).
// seconds > 0 trims or extends the clip to that length when Premiere allows it.
function nimbusTitlesMogrt(path, start, track, seconds, textsJson) {
    try {
        if (!app.project) return _err("No project is open");
        var seq = app.project.activeSequence;
        if (!seq) return _err("No active sequence");
        start = Number(start);
        track = parseInt(track, 10);
        seconds = Number(seconds);
        if (isNaN(start) || start < 0) return _err("start must be a time in seconds, 0 or more");
        if (isNaN(track) || track < 0) return _err("track must be a video track index, 0 or more");
        var file = new File(String(path));
        if (!file.exists) return _err("The .mogrt file is missing: " + path);
        var texts = [];
        try { texts = JSON.parse(String(textsJson || "[]")); } catch (pe) { return _err("texts must be a JSON list"); }
        if (typeof seq.importMGT !== "function") return _err("This Premiere version cannot insert .mogrt files from a script");

        if (track < seq.videoTracks.numTracks) {
            var existing = seq.videoTracks[track];
            if (_nimbusTry(function () { return existing.isLocked(); }, false)) return _err("V" + (track + 1) + " is locked");
            if (seconds > 0 && !_nimbusTitlesFree(existing, start, start + seconds)) return _err("V" + (track + 1) + " already has a clip there");
        }
        var added = _nimbusTitlesEnsureTrack(seq, track);
        if (added < 0) return _err("Could not add video track V" + (track + 1));

        var ticks = String(Math.round(start * 254016000000));
        var res = false;
        try { res = seq.importMGT(file.fsName, ticks, track, 0); }
        catch (me) { return _err("Premiere could not insert the .mogrt: " + me.message); }
        if (res === false) return _err("Premiere refused the .mogrt (is it made for this version?)");

        var tr = seq.videoTracks[track];
        var found = _nimbusTitlesClipAt(tr, start, 0.1);
        if (!found) return _err("Inserted the .mogrt but could not find it on V" + (track + 1));

        var textResults = [];
        var props = _nimbusTitlesTextProps(found.clip);
        for (var i = 0; i < texts.length; i++) {
            if (i >= props.length) { textResults.push({ index: i, field: "", ok: false, why: "the template has no field " + (i + 1) }); continue; }
            var ok = _nimbusTitlesWriteText(props[i].prop, String(texts[i]));
            textResults.push({ index: i, field: props[i].name, ok: ok });
        }
        var resized = null;
        if (seconds > 0) {
            try {
                found.clip.end = _secondsToTime(start + seconds);
                resized = Math.abs(_nimbusSecs(found.clip.end) - (start + seconds)) < 0.05;
            } catch (re) { resized = false; }
        }
        var allText = true;
        for (var k = 0; k < textResults.length; k++) if (!textResults[k].ok) allText = false;
        return _ok({
            trackIndex: track, clipIndex: found.index,
            start: _nimbusSecs(found.clip.start), end: _nimbusSecs(found.clip.end),
            textFields: props.length, texts: textResults, resized: resized, addedTracks: added,
            undoSteps: 1 + added + (resized ? 1 : 0), verified: allText
        });
    } catch (e) { return _err("nimbusTitlesMogrt failed: " + e.message); }
}
