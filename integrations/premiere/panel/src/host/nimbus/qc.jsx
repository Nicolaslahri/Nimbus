// Nimbus QC skill (editing/qc.py): what the timeline snapshot cannot tell, and QC markers.
// ES3 ExtendScript (no let/const/arrows). Needs _ok/_err/_timeToSeconds/_secondsToTime from premiere.jsx and
// _nimbusTry/_nimbusSecs from 00_core.jsx. Marker colours: 0 green, 1 red, 2 purple, 3 orange, 4 yellow, 5 white, 6 blue, 7 cyan.

// Linear gain of the Volume > Level parameter at its keyframes: {keys, first, last, max}, or null when not animated.
function _nimbusQcLevelKeys(clip) {
    return _nimbusTry(function () {
        var comps = clip.components;
        for (var c = 0; c < comps.numItems; c++) {
            var comp = comps[c];
            var cname = String(_nimbusTry(function () { return comp.displayName; }, ""));
            if (cname !== "Volume" && cname !== "Level") continue;
            for (var p = 0; p < comp.properties.numItems; p++) {
                var prop = comp.properties[p];
                if (String(_nimbusTry(function () { return prop.displayName; }, "")) !== "Level") continue;
                if (!prop.isTimeVarying()) return null;
                var keys = prop.getKeys();
                if (!keys || keys.length < 2) return null;
                var vals = [], mx = 0;
                for (var k = 0; k < keys.length; k++) {
                    var v = Number(prop.getValueAtKey(keys[k]));
                    vals.push(v);
                    if (v > mx) mx = v;
                }
                return { keys: keys.length, first: vals[0], last: vals[vals.length - 1], max: mx };
            }
        }
        return null;
    }, null);
}

// Caption tracks: [{index, count, emptyText, firstStart, lastEnd}] and whether this Premiere exposes them at all.
function _nimbusQcCaptions(seq) {
    var out = { supported: false, tracks: [] };
    var tracks = _nimbusTry(function () { return seq.captionTracks; }, null);
    if (!tracks) return out;
    out.supported = true;
    var n = Number(_nimbusTry(function () { return tracks.numTracks; }, 0));
    for (var t = 0; t < n; t++) {
        var ct = tracks[t];
        var row = { index: t, count: 0, emptyText: 0, firstStart: -1, lastEnd: -1 };
        var clips = _nimbusTry(function () { return ct.clips; }, null);
        var num = clips ? Number(_nimbusTry(function () { return clips.numItems; }, 0)) : 0;
        for (var i = 0; i < num; i++) {
            var c = clips[i];
            var s = _nimbusSecs(_nimbusTry(function () { return c.start; }, 0));
            var e = _nimbusSecs(_nimbusTry(function () { return c.end; }, 0));
            var txt = String(_nimbusTry(function () { return c.name; }, "")).replace(/^\s+|\s+$/g, "");
            row.count++;
            if (txt === "") row.emptyText++;
            if (row.firstStart < 0 || s < row.firstStart) row.firstStart = s;
            if (e > row.lastEnd) row.lastEnd = e;
        }
        out.tracks.push(row);
    }
    return out;
}

function _nimbusQcClipFacts(kind, t, i, clip, minAudio) {
    var item = _nimbusTry(function () { return clip.projectItem; }, null);
    var row = { kind: kind, t: t, i: i, offline: false, nested: false, noMedia: !item, fade: null };
    if (!item) return row;
    row.nested = !!_nimbusTry(function () { return item.isSequence(); }, false);
    if (row.nested) return row;
    var off = _nimbusTry(function () { return typeof item.isOffline === "function" ? !!item.isOffline() : false; }, false);
    var path = String(_nimbusTry(function () { return item.getMediaPath(); }, ""));
    if (!off && path !== "") off = !_nimbusTry(function () { return new File(path).exists; }, true);
    row.offline = off;
    row.path = path;
    var fps = Number(_nimbusTry(function () { return item.getFootageInterpretation().frameRate; }, 0));
    if (fps > 0) row.interpFps = fps;
    if (kind === "audio") {
        var dur = _nimbusSecs(_nimbusTry(function () { return clip.end; }, 0)) - _nimbusSecs(_nimbusTry(function () { return clip.start; }, 0));
        if (dur >= minAudio) row.fade = _nimbusQcLevelKeys(clip);
    }
    return row;
}

// nimbusQcScan({minAudioSeconds}) -> {sequence, clips:[{kind,t,i,offline,nested,noMedia,path,interpFps,fade}], captions, markers}
// One pass over every clip. Everything numeric about timing already comes from nimbusTimeline.
function nimbusQcScan(paramsJson) {
    try {
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq) return _err("No active sequence: open a sequence in the timeline");
        var p = {};
        try { p = JSON.parse(String(paramsJson || "{}")); } catch (pe) { p = {}; }
        var minAudio = Number(p.minAudioSeconds);
        if (!isFinite(minAudio) || minAudio < 0) minAudio = 8;
        var kinds = ["video", "audio"];
        var rows = [];
        for (var k = 0; k < kinds.length; k++) {
            var coll = kinds[k] === "video" ? seq.videoTracks : seq.audioTracks;
            for (var t = 0; t < coll.numTracks; t++) {
                var tr = coll[t];
                for (var i = 0; i < tr.clips.numItems; i++) rows.push(_nimbusQcClipFacts(kinds[k], t, i, tr.clips[i], minAudio));
            }
        }
        var marks = [];
        if (seq.markers) {
            var m = _nimbusTry(function () { return seq.markers.getFirstMarker(); }, null);
            while (m) {
                marks.push({ start: _nimbusTry(function () { return _timeToSeconds(m.start); }, 0), name: String(_nimbusTry(function () { return m.name; }, "")) });
                m = _nimbusTry(function () { return seq.markers.getNextMarker(m); }, null);
            }
        }
        return _ok({ sequence: String(seq.name), clips: rows, captions: _nimbusQcCaptions(seq), markers: marks });
    } catch (e) {
        return _err("nimbusQcScan failed: " + e.message);
    }
}

function _nimbusQcMarkerList(seq) {
    var list = [];
    var m = _nimbusTry(function () { return seq.markers.getFirstMarker(); }, null);
    while (m) {
        list.push(m);
        m = _nimbusTry(function () { return seq.markers.getNextMarker(m); }, null);
    }
    return list;
}

function _nimbusQcColorOf(m) {
    return Number(_nimbusTry(function () {
        if (typeof m.getColorByIndex === "function") return m.getColorByIndex();
        if (m.colorIndex !== undefined && m.colorIndex !== null) return m.colorIndex;
        return -1;
    }, -1));
}

// nimbusQcMark({prefix, replace, markers:[{time,name,comment,color,duration}]})
// Removes our own old markers (name starts with prefix) when replace is true, adds the new ones, reads each back.
function nimbusQcMark(paramsJson) {
    try {
        var seq = app.project ? app.project.activeSequence : null;
        if (!seq || !seq.markers) return _err("No active sequence with markers");
        var p = JSON.parse(String(paramsJson || "{}"));
        var prefix = String(p.prefix || "QC: ");
        var wanted = p.markers || [];
        var before = _nimbusQcMarkerList(seq).length;
        var removed = 0;
        if (p.replace) {
            var old = _nimbusQcMarkerList(seq), doomed = [];
            for (var i = 0; i < old.length; i++) {
                var nm = String(_nimbusTry(function () { return old[i].name; }, ""));
                if (nm.substr(0, prefix.length) === prefix) doomed.push(old[i]);
            }
            for (var d = 0; d < doomed.length; d++) {
                try { seq.markers.deleteMarker(doomed[d]); } catch (de) { /* the readback below decides */ }
            }
        }
        var afterRemove = _nimbusQcMarkerList(seq).length;
        removed = before - afterRemove;                       // what really went, not what we asked for
        var leftover = 0;
        if (p.replace) {
            var rest = _nimbusQcMarkerList(seq);
            for (var r = 0; r < rest.length; r++) {
                if (String(_nimbusTry(function () { return rest[r].name; }, "")).substr(0, prefix.length) === prefix) leftover++;
            }
        }
        var fpsTb = Number(_nimbusTry(function () { return seq.timebase; }, 0));
        var tol = Math.max(0.001, 1.1 / (fpsTb > 0 ? 254016000000 / fpsTb : 30));
        var added = 0, bad = 0;
        for (var w = 0; w < wanted.length; w++) {
            var it = wanted[w];
            var time = Number(it.time), color = Number(it.color), dur = Number(it.duration || 0);
            if (!isFinite(time) || time < 0 || !isFinite(color) || color < 0 || color > 7) { bad++; continue; }
            var mk = null;
            try { mk = seq.markers.createMarker(time); } catch (ce) { mk = null; }
            if (!mk) { bad++; continue; }
            try {
                mk.name = String(it.name || prefix);
                if (it.comment) mk.comments = String(it.comment);
                if (dur > 0) mk.end = _secondsToTime(time + dur);
            } catch (se) { bad++; continue; }
            try { if (typeof mk.setColorByIndex === "function") mk.setColorByIndex(color); } catch (c1) { /* property below */ }
            if (_nimbusQcColorOf(mk) !== color) { try { mk.colorIndex = color; } catch (c2) { /* readback decides */ } }
            var back = _nimbusTry(function () { return _timeToSeconds(mk.start); }, -1);
            if (Math.abs(back - time) <= tol && _nimbusQcColorOf(mk) === color) added++; else bad++;
        }
        var after = _nimbusQcMarkerList(seq).length;
        return _ok({ before: before, removed: removed, added: added, failed: bad, after: after,
                     verified: bad === 0 && leftover === 0 && after === afterRemove + wanted.length });
    } catch (e) {
        return _err("nimbusQcMark failed: " + e.message);
    }
}
