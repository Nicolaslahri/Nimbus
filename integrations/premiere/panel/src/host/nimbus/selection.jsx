// Nimbus selection skill: set / read the timeline clip selection in one round trip, with read-back.
// ES3 ExtendScript. Relies on _ok/_err (premiere.jsx) and _nimbusTry/_nimbusSecs (00_core.jsx).

var NIMBUS_SEL_LABELS = ["Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango",
    "Purple", "Blue", "Teal", "Magenta", "Tan", "Green", "Brown", "Yellow"];

// The label colour index of a timeline clip (-1 when this Premiere does not expose it).
function _nimbusSelLabel(c) {
    var item = _nimbusTry(function () { return c.projectItem; }, null);
    if (!item) return -1;
    var v = -1;
    try { if (typeof item.getColorLabel === "function") v = Number(item.getColorLabel()); } catch (e) { v = -1; }
    return isNaN(v) ? -1 : v;
}

function _nimbusSelTracks(seq, kind) {
    return kind === "audio" ? seq.audioTracks : seq.videoTracks;
}

function _nimbusSelRow(c, kind, ti, ci, withLabel) {
    var row = {
        kind: kind, track: ti, index: ci,
        name: String(_nimbusTry(function () { return c.name; }, "")),
        start: _nimbusSecs(c.start), end: _nimbusSecs(c.end)
    };
    if (withLabel) row.label = _nimbusSelLabel(c);
    return row;
}

// Every selected clip in the sequence (video then audio), as rows.
function _nimbusSelRead(seq, withLabel) {
    var out = [];
    var kinds = ["video", "audio"];
    for (var k = 0; k < kinds.length; k++) {
        var coll = _nimbusSelTracks(seq, kinds[k]);
        for (var t = 0; t < coll.numTracks; t++) {
            var tr = coll[t];
            for (var i = 0; i < tr.clips.numItems; i++) {
                var c = tr.clips[i];
                var sel = false;
                try { sel = !!c.isSelected(); } catch (e) { sel = false; }
                if (sel) out.push(_nimbusSelRow(c, kinds[k], t, i, withLabel));
            }
        }
    }
    return out;
}

// Current selection with label colours: nimbusSelectionState()
function nimbusSelectionState() {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var rows = _nimbusSelRead(seq, true);
    return _ok({
        playhead: _nimbusSecs(_nimbusTry(function () { return seq.getPlayerPosition(); }, 0)),
        count: rows.length, selected: rows
    });
}

// Change the selection, then read it back.
// specJson: {clear: bool, clips: [{kind, track, index}], label: {indices: [n], kind: "video"|"audio"|"", track: n|-1}}
//   clear true replaces the selection; false adds to it. Clips on locked tracks are skipped by the caller.
function nimbusSelectionApply(specJson) {
    var spec;
    try { spec = JSON.parse(String(specJson || "{}")); } catch (e) { return _err("Invalid selection spec: " + e.message); }
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return _err("No active sequence: open a sequence in the timeline");
    var wanted = {};          // key "kind:track:index" -> true
    var requested = 0;
    var labelsSupported = true;
    var i, k, t, tr, c;

    function want(kind, ti, ci) {
        var key = kind + ":" + ti + ":" + ci;
        if (!wanted[key]) { wanted[key] = true; requested++; }
    }

    var clips = spec.clips || [];
    for (i = 0; i < clips.length; i++) want(clips[i].kind, Number(clips[i].track), Number(clips[i].index));

    // Label colour matching happens here because only Premiere knows the labels.
    if (spec.label && spec.label.indices && spec.label.indices.length) {
        var kinds = ["video", "audio"];
        var probed = 0, unknown = 0;
        for (k = 0; k < kinds.length; k++) {
            if (spec.label.kind && spec.label.kind !== kinds[k]) continue;
            var coll = _nimbusSelTracks(seq, kinds[k]);
            for (t = 0; t < coll.numTracks; t++) {
                if (spec.label.track !== undefined && spec.label.track !== null && Number(spec.label.track) >= 0 && Number(spec.label.track) !== t) continue;
                tr = coll[t];
                if (_nimbusTry(function () { return tr.isLocked(); }, false)) continue;
                for (i = 0; i < tr.clips.numItems; i++) {
                    c = tr.clips[i];
                    var lab = _nimbusSelLabel(c);
                    probed++;
                    if (lab < 0) { unknown++; continue; }
                    for (var q = 0; q < spec.label.indices.length; q++) {
                        if (Number(spec.label.indices[q]) === lab) { want(kinds[k], t, i); break; }
                    }
                }
            }
        }
        if (probed > 0 && unknown === probed) labelsSupported = false;
    }

    // Replace or add.
    // A label search that finds nothing must not wipe the user's current selection.
    var hasLabel = !!(spec.label && spec.label.indices && spec.label.indices.length);
    if (spec.clear && !(hasLabel && requested === 0)) {
        var kinds2 = ["video", "audio"];
        for (k = 0; k < kinds2.length; k++) {
            var coll2 = _nimbusSelTracks(seq, kinds2[k]);
            for (t = 0; t < coll2.numTracks; t++) {
                tr = coll2[t];
                for (i = 0; i < tr.clips.numItems; i++) {
                    try { if (tr.clips[i].isSelected()) tr.clips[i].setSelected(false, true); } catch (e1) {}
                }
            }
        }
    }
    var failed = [];
    for (var key in wanted) {
        if (!wanted.hasOwnProperty(key)) continue;
        var p = key.split(":");
        try {
            var tc = _nimbusSelTracks(seq, p[0])[Number(p[1])];
            tc.clips[Number(p[2])].setSelected(true, true);
        } catch (e2) { failed.push(key); }
    }

    // Read it back: this is the only thing we report as true.
    var rows = _nimbusSelRead(seq, false);
    var matched = 0;
    for (i = 0; i < rows.length; i++) {
        if (wanted[rows[i].kind + ":" + rows[i].track + ":" + rows[i].index]) matched++;
    }
    return _ok({
        requested: requested, matched: matched, failed: failed, labelsSupported: labelsSupported,
        count: rows.length, selected: rows,
        verified: matched === requested && failed.length === 0
    });
}
