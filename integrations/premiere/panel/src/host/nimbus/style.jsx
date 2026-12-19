// Nimbus style skill (editing/style.py): read how sequences are edited, so Python can learn the editor's habits.
// ES3 ExtendScript. One function, one bridge call, read-only: nimbusStyleScan never changes the project.
//   spec: {mode: "active" | "names" | "last", names: ["lower case part of a name"], last: N, maxClips: 800}
// It reads any sequence in the project without opening it (app.project.sequences), per clip: times, speed, source
// range, effects, Lumetri, Scale keyframes, volume level and keyframes; per track: transitions; per sequence: captions.
// Component and keyframe reading follows ideas from ayushozha/AdobePremiereProMCP and hetpatel-11/adobe_premiere_pro_mcp (MIT).

// Components every clip has; they are not "effects the editor added".
var NIMBUS_ST_INTRINSIC = { "Motion": 1, "Opacity": 1, "Time Remapping": 1, "Volume": 1, "Channel Volume": 1, "Panner": 1 };

function _nimbusStParse(json) {
    try { var v = JSON.parse(String(json || "{}")); return v || {}; } catch (e) { return null; }
}

function _nimbusStRound(v, places) {
    var k = Math.pow(10, places === undefined ? 3 : places);
    return Math.round(Number(v) * k) / k;
}

// Number of keyframes on a parameter (0 when it is not animated or this build cannot say).
function _nimbusStKeyTimes(p) {
    var keys = null;
    try { if (p.isTimeVarying && p.isTimeVarying()) keys = p.getKeys(); } catch (e) { keys = null; }
    return keys || [];
}

function _nimbusStValueAtKey(p, key) {
    try { var v = p.getValueAtKey(key); return (typeof v === "number" && isFinite(v)) ? v : null; } catch (e) { return null; }
}

function _nimbusStParamNamed(comp, name) {
    try {
        for (var i = 0; i < comp.properties.numItems; i++) {
            var p = comp.properties[i];
            if (String(p.displayName) === name) return p;
        }
    } catch (e) {}
    return null;
}

function _nimbusStIsLumetri(comp) {
    var mn = String(_nimbusTry(function () { return comp.matchName; }, ""));
    var dn = String(_nimbusTry(function () { return comp.displayName; }, ""));
    return mn === "AE.ADBE Lumetri" || mn === "AdjustmentLumetriEffect" || dn === "Lumetri Color";
}

function _nimbusStAmpToDb(v) {
    v = Number(v);
    if (!(v > 0)) return -96;
    var db = 20 * Math.log(v) / Math.LN10;
    return db < -96 ? -96 : (db > 15 ? 15 : db);
}

// What the editor did to one video clip: effects, Lumetri, Scale (value and keyframes), Opacity keyframes.
function _nimbusStVideoFacts(clip, row) {
    var comps = _nimbusTry(function () { return clip.components; }, null);
    row.fx = []; row.lum = false; row.sk = 0; row.pk = 0; row.ak = 0;
    if (!comps) return;
    for (var i = 0; i < comps.numItems; i++) {
        var comp = comps[i];
        var dn = String(_nimbusTry(function () { return comp.displayName; }, ""));
        if (dn === "Motion") {
            var sc = _nimbusStParamNamed(comp, "Scale");
            if (sc) {
                var keys = _nimbusStKeyTimes(sc);
                row.sk = keys.length;
                if (keys.length) {
                    var first = _nimbusStValueAtKey(sc, keys[0]), last = _nimbusStValueAtKey(sc, keys[keys.length - 1]);
                    if (first !== null && last !== null) { row.sv = [_nimbusStRound(first, 1), _nimbusStRound(last, 1)]; }
                } else {
                    var cur = _nimbusTry(function () { return sc.getValue(); }, null);
                    if (typeof cur === "number" && isFinite(cur)) row.scale = _nimbusStRound(cur, 1);
                }
            }
            var ps = _nimbusStParamNamed(comp, "Position");
            if (ps) row.pk = _nimbusStKeyTimes(ps).length;
        } else if (dn === "Opacity") {
            var op = _nimbusStParamNamed(comp, "Opacity");
            if (op) row.ak = _nimbusStKeyTimes(op).length;
        } else if (_nimbusStIsLumetri(comp)) {
            row.lum = true;
        } else if (dn && !NIMBUS_ST_INTRINSIC[dn]) {
            row.fx.push(dn);
        }
    }
}

// What the editor did to one audio clip: the volume level in dB, and how far keyframes move it (ducking, fades).
function _nimbusStAudioFacts(clip, row) {
    var comps = _nimbusTry(function () { return clip.components; }, null);
    row.db = null; row.keys = 0;
    if (!comps) return;
    for (var i = 0; i < comps.numItems; i++) {
        var comp = comps[i];
        var dn = String(_nimbusTry(function () { return comp.displayName; }, ""));
        if (dn !== "Volume") continue;
        var lv = _nimbusStParamNamed(comp, "Level");
        if (!lv) return;
        var keys = _nimbusStKeyTimes(lv);
        row.keys = keys.length;
        if (keys.length) {
            var lo = 999, hi = -999;
            var step = keys.length > 60 ? Math.ceil(keys.length / 60) : 1;
            for (var k = 0; k < keys.length; k += step) {
                var v = _nimbusStValueAtKey(lv, keys[k]);
                if (v === null) continue;
                var d = _nimbusStAmpToDb(v);
                if (d < lo) lo = d;
                if (d > hi) hi = d;
            }
            if (hi >= lo) { row.kmin = _nimbusStRound(lo, 1); row.kmax = _nimbusStRound(hi, 1); row.db = row.kmax; }
        } else {
            var cur = _nimbusTry(function () { return lv.getValue(); }, null);
            if (typeof cur === "number" && isFinite(cur)) row.db = _nimbusStRound(_nimbusStAmpToDb(cur), 1);
        }
        return;
    }
}

function _nimbusStTransitions(track) {
    var rows = [];
    var list = _nimbusTry(function () { return track.transitions; }, null);
    if (!list) return rows;
    for (var i = 0; i < list.numItems; i++) {
        var t = list[i];
        var nm = String(_nimbusTry(function () { return t.displayName || t.name || t.matchName || ""; }, ""));
        rows.push({ n: nm, s: _nimbusStRound(_nimbusSecs(_nimbusTry(function () { return t.start; }, 0))),
                    e: _nimbusStRound(_nimbusSecs(_nimbusTry(function () { return t.end; }, 0))) });
    }
    return rows;
}

// budget = {left: clips whose components may still be read}; past it only times are read, so a huge sequence stays quick.
function _nimbusStTrackRows(collection, kind, budget) {
    var rows = [];
    for (var t = 0; t < collection.numTracks; t++) {
        var tr = collection[t];
        var row = {
            index: t, name: String(_nimbusTry(function () { return tr.name; }, (kind === "video" ? "V" : "A") + (t + 1))),
            muted: !!_nimbusTry(function () { return tr.isMuted(); }, false), clips: [], tr: _nimbusStTransitions(tr)
        };
        for (var i = 0; i < tr.clips.numItems; i++) {
            var c = tr.clips[i];
            var item = _nimbusTry(function () { return c.projectItem; }, null);
            var cr = {
                n: String(_nimbusTry(function () { return c.name; }, "")),
                s: _nimbusStRound(_nimbusSecs(c.start)), e: _nimbusStRound(_nimbusSecs(c.end)),
                i: _nimbusStRound(_nimbusSecs(_nimbusTry(function () { return c.inPoint; }, 0))),
                o: _nimbusStRound(_nimbusSecs(_nimbusTry(function () { return c.outPoint; }, 0))),
                sp: _nimbusStRound(Number(_nimbusTry(function () { return c.getSpeed(); }, 1)), 3),
                off: !!_nimbusTry(function () { return c.disabled; }, false),
                m: String(_nimbusTry(function () { return item ? item.getMediaPath() : ""; }, ""))
            };
            if (budget.left > 0) {
                budget.left--;
                try { if (kind === "video") _nimbusStVideoFacts(c, cr); else _nimbusStAudioFacts(c, cr); } catch (e) {}
            } else { budget.truncated = true; }
            row.clips.push(cr);
        }
        rows.push(row);
    }
    return rows;
}

// Native caption tracks, where this Premiere exposes them (not all builds do).
function _nimbusStCaptions(seq) {
    var out = { tracks: 0, clips: 0, known: false };
    var ct = _nimbusTry(function () { return seq.captionTracks; }, null);
    if (!ct) return out;
    out.known = true;
    var n = Number(_nimbusTry(function () { return ct.numTracks; }, _nimbusTry(function () { return ct.numItems; }, 0)));
    out.tracks = n;
    for (var i = 0; i < n; i++) {
        var tr = _nimbusTry(function () { return ct[i]; }, null);
        if (!tr) continue;
        var cl = _nimbusTry(function () { return tr.clips; }, null);
        if (cl) out.clips += Number(_nimbusTry(function () { return cl.numItems; }, 0));
    }
    return out;
}

function _nimbusStSequenceRow(seq, budget) {
    var timebase = Number(_nimbusTry(function () { return seq.timebase; }, 0));
    var fps = timebase > 0 ? 254016000000 / timebase : 30;
    var settings = _nimbusTry(function () { return seq.getSettings(); }, null);
    return {
        name: String(seq.name), id: String(_nimbusTry(function () { return seq.sequenceID; }, "")),
        fps: _nimbusStRound(fps, 3),
        width: Number(_nimbusTry(function () { return settings.videoFrameWidth; }, _nimbusTry(function () { return seq.frameSizeHorizontal; }, 0))),
        height: Number(_nimbusTry(function () { return settings.videoFrameHeight; }, _nimbusTry(function () { return seq.frameSizeVertical; }, 0))),
        seconds: _nimbusStRound(_nimbusSecs(_nimbusTry(function () { return { ticks: seq.end }; }, 0))),
        captions: _nimbusStCaptions(seq),
        tracks: { video: _nimbusStTrackRows(seq.videoTracks, "video", budget), audio: _nimbusStTrackRows(seq.audioTracks, "audio", budget) },
        truncated: !!budget.truncated
    };
}

function _nimbusStHasClips(seq) {
    for (var v = 0; v < seq.videoTracks.numTracks; v++) if (seq.videoTracks[v].clips.numItems > 0) return true;
    return false;
}

function nimbusStyleScan(specJson) {
    var spec = _nimbusStParse(specJson);
    if (!spec) return _err("Invalid style scan request");
    try {
        if (!app.project) return _err("No project is open");
        var mode = String(spec.mode || "active");
        var maxClips = Number(spec.maxClips) > 0 ? Number(spec.maxClips) : 800;
        var picked = [], skipped = [];
        var all = app.project.sequences;
        if (mode === "active") {
            var act = app.project.activeSequence;
            if (!act) return _err("No active sequence: open a sequence in the timeline");
            picked.push(act);
        } else if (mode === "names") {
            var wanted = spec.names || [];
            for (var w = 0; w < wanted.length; w++) {
                var want = String(wanted[w]).toLowerCase(), hit = null, exact = null;
                for (var i = 0; i < all.numSequences; i++) {
                    var nm = String(all[i].name).toLowerCase();
                    if (nm === want) { exact = all[i]; break; }
                    if (!hit && nm.split(want).length > 1) hit = all[i];
                }
                var found = exact || hit;
                if (found) picked.push(found); else skipped.push("no sequence named '" + wanted[w] + "'");
            }
        } else if (mode === "last") {
            // The project's own order is creation order, so the last ones are the newest. Empty sequences are passed over.
            var n = Number(spec.last) > 0 ? Number(spec.last) : 3;
            for (var j = all.numSequences - 1; j >= 0 && picked.length < n; j--) {
                if (_nimbusStHasClips(all[j])) picked.push(all[j]); else skipped.push("'" + String(all[j].name) + "' is empty");
            }
        } else { return _err("Unknown mode " + mode); }
        if (!picked.length) return _err(skipped.length ? skipped.join("; ") : "No sequence to read");
        var rows = [];
        for (var k = 0; k < picked.length; k++) rows.push(_nimbusStSequenceRow(picked[k], { left: maxClips, truncated: false }));
        return _ok({ sequences: rows, skipped: skipped });
    } catch (e) { return _err("nimbusStyleScan failed: " + (e.message || String(e))); }
}
