// Nimbus clip properties: opacity, blend mode, rotation, scale / fit to frame, flip, crop, enable, rename, label, reset.
// ES3 ExtendScript. One call changes many clips and reads every value back (verified:true/false per property).
// Ideas for Motion/Opacity/Crop lookups adapted from ayushozha/AdobePremiereProMCP (MIT).

var NIMBUS_CP_BLEND = ["Normal", "Darken", "Multiply", "Color Burn", "Linear Burn", "Lighten", "Screen", "Color Dodge",
    "Linear Dodge (Add)", "Overlay", "Soft Light", "Hard Light", "Vivid Light", "Linear Light", "Pin Light", "Hard Mix",
    "Difference", "Exclusion", "Hue", "Saturation", "Color", "Luminosity"];
var NIMBUS_CP_LABELS = ["Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango", "Purple", "Blue",
    "Teal", "Magenta", "Tan", "Green", "Brown", "Yellow"];

function _nimbusCpClip(kind, ti, ci) {
    var seq = app.project ? app.project.activeSequence : null;
    if (!seq) return null;
    var tracks = (kind === "audio") ? seq.audioTracks : seq.videoTracks;
    ti = Number(ti); ci = Number(ci);
    if (isNaN(ti) || isNaN(ci) || ti < 0 || ti >= tracks.numTracks) return null;
    var tr = tracks[ti];
    if (ci < 0 || ci >= tr.clips.numItems) return null;
    return tr.clips[ci];
}

// A component (effect) on the clip by its display name, or null.
function _nimbusCpComp(clip, name) {
    try {
        for (var i = 0; i < clip.components.numItems; i++) {
            if (String(clip.components[i].displayName) === name) return clip.components[i];
        }
    } catch (e) {}
    return null;
}

function _nimbusCpProp(comp, name) {
    if (!comp) return null;
    try { var p = comp.properties.getParamForDisplayName(name); if (p) return p; } catch (e) {}
    try {
        for (var i = 0; i < comp.properties.numItems; i++) {
            if (String(comp.properties[i].displayName) === name) return comp.properties[i];
        }
    } catch (e2) {}
    return null;
}

function _nimbusCpGet(prop) { try { return prop.getValue(); } catch (e) { return null; } }

// Numbers (or [x, y] pairs) equal within a small tolerance.
function _nimbusCpSame(a, b) {
    if (a === null || a === undefined || b === null || b === undefined) return false;
    if (typeof b === "object" && b.length !== undefined) {
        if (typeof a !== "object" || a.length !== b.length) return false;
        for (var i = 0; i < b.length; i++) { if (!_nimbusCpSame(a[i], b[i])) return false; }
        return true;
    }
    if (typeof b === "boolean" || typeof a === "boolean") return (a ? 1 : 0) === (b ? 1 : 0);
    var tol = Math.max(0.01, Math.abs(Number(b)) * 0.001);
    return Math.abs(Number(a) - Number(b)) <= tol;
}

// Set one property and read it back. force: clear keyframes first. Never claims what it did not verify.
function _nimbusCpSet(op, prop, value, force) {
    var row = { op: op, ok: false, verified: false };
    if (!prop) { row.reason = "property not found"; return row; }
    row.before = _nimbusCpGet(prop);
    var anim = false;
    try { anim = !!prop.isTimeVarying(); } catch (e) {}
    if (anim) {
        if (!force) { row.reason = "animated"; return row; }
        try { prop.setTimeVarying(false); } catch (e2) { row.reason = "could not clear keyframes"; return row; }
    }
    try { prop.setValue(value, true); } catch (e3) { row.reason = "setValue failed: " + (e3.message || e3); return row; }
    row.after = _nimbusCpGet(prop);
    row.value = value;
    row.ok = true;
    row.verified = _nimbusCpSame(row.after, value);
    return row;
}

function _nimbusCpFail(op, reason) { return { op: op, ok: false, verified: false, reason: reason }; }

// Add an effect to a clip through the QE DOM (the only way to add one). Returns "" or a reason.
function _nimbusCpQeAdd(kind, ti, clip, effectName) {
    try { app.enableQE(); } catch (e) { return "QE scripting is not available"; }
    try {
        var qs = qe.project.getActiveSequence();
        var qt = (kind === "audio") ? qs.getAudioTrackAt(Number(ti)) : qs.getVideoTrackAt(Number(ti));
        var want = _nimbusSecs(clip.start);
        var item = null;
        for (var k = 0; k < qt.numItems; k++) {
            var it = qt.getItemAt(k);
            var kindName = String(_nimbusTry(function () { return it.type; }, ""));
            if (/Transition/.test(kindName)) continue;
            var s = Number(_nimbusTry(function () { return it.start.secs; }, -1));
            if (Math.abs(s - want) < 0.05) { item = it; break; }
        }
        if (!item) return "clip not found in the QE timeline";
        var fx = qe.project.getVideoEffectByName(effectName);
        if (!fx) return "effect not found: " + effectName;
        item.addVideoEffect(fx);
        return "";
    } catch (e2) { return "QE failed: " + (e2.message || e2); }
}

// Source size (pixel aspect applied) from the project item's metadata, or null.
function _nimbusCpSourceSize(clip) {
    var item = null;
    try { item = clip.projectItem; } catch (e) {}
    if (!item) return null;
    var xmp = "";
    try { xmp = String(item.getProjectMetadata()); } catch (e2) { return null; }
    var m = /Column\.Intrinsic\.VideoInfo[^>]*>\s*(\d+)\s*x\s*(\d+)(?:\s*\(([0-9.]+)\))?/.exec(xmp);
    if (!m) return null;
    var par = m[3] ? Number(m[3]) : 1;
    if (!(par > 0)) par = 1;
    return { w: Number(m[1]) * par, h: Number(m[2]) };
}

function _nimbusCpRound(v, places) { var f = Math.pow(10, places); return Math.round(v * f) / f; }

// Apply every requested op to one video clip; rows are pushed onto res.ops.
function _nimbusCpVideoOps(clip, kind, ti, o, res) {
    var motion = _nimbusCpComp(clip, "Motion");
    var opac = _nimbusCpComp(clip, "Opacity");
    var force = !!o.clearKeyframes;
    var i;

    if (o.opacity !== undefined && o.opacity !== null) {
        var ov = Math.max(0, Math.min(100, Number(o.opacity)));
        res.ops.push(_nimbusCpSet("opacity", _nimbusCpProp(opac, "Opacity"), ov, force));
    }
    if (o.blend !== undefined && o.blend !== null) {
        var bi = -1;
        for (i = 0; i < NIMBUS_CP_BLEND.length; i++) { if (NIMBUS_CP_BLEND[i].toLowerCase() === String(o.blend).toLowerCase()) bi = i; }
        if (bi < 0) res.ops.push(_nimbusCpFail("blend", "unknown blend mode " + o.blend));
        else {
            var brow = _nimbusCpSet("blend", _nimbusCpProp(opac, "Blend Mode"), bi + 1, force);
            brow.name = NIMBUS_CP_BLEND[bi];
            res.ops.push(brow);
        }
    }
    if (o.rotation !== undefined && o.rotation !== null) {
        res.ops.push(_nimbusCpSet("rotation", _nimbusCpProp(motion, "Rotation"), Number(o.rotation), force));
    }
    if (o.rotateBy !== undefined && o.rotateBy !== null) {
        var rp = _nimbusCpProp(motion, "Rotation");
        var cur = rp ? _nimbusCpGet(rp) : null;
        if (cur === null) res.ops.push(_nimbusCpFail("rotateBy", "could not read the current rotation"));
        else {
            var rr = _nimbusCpSet("rotateBy", rp, (Number(cur) + Number(o.rotateBy)) % 360, force);
            res.ops.push(rr);
        }
    }
    if (o.scale !== undefined && o.scale !== null) {
        var up = _nimbusCpProp(motion, "Uniform Scale");
        if (up) { try { up.setValue(true, true); } catch (e) {} }
        res.ops.push(_nimbusCpSet("scale", _nimbusCpProp(motion, "Scale"), Math.max(0.01, Number(o.scale)), force));
    }
    if (o.fit) {
        var f = o.fit;
        var sw = Number(f.srcW), sh = Number(f.srcH);
        if (!(sw > 0 && sh > 0)) { var sz = _nimbusCpSourceSize(clip); if (sz) { sw = sz.w; sh = sz.h; } }
        if (!(sw > 0 && sh > 0)) res.ops.push(_nimbusCpFail("fit", "nosource"));
        else {
            var rotp = _nimbusCpProp(motion, "Rotation");
            var rot = rotp ? Number(_nimbusCpGet(rotp)) || 0 : 0;
            if (Math.abs(Math.abs(rot) % 180 - 90) < 1) { var tmp = sw; sw = sh; sh = tmp; }
            var kx = Number(f.seqW) / sw, ky = Number(f.seqH) / sh;
            var upf = _nimbusCpProp(motion, "Uniform Scale");
            if (f.mode === "stretch") {
                if (upf) { try { upf.setValue(false, true); } catch (e1) {} }
                var wr = _nimbusCpSet("fit", _nimbusCpProp(motion, "Scale Width"), _nimbusCpRound(kx * 100, 2), force);
                var hr = _nimbusCpSet("fit", _nimbusCpProp(motion, "Scale Height"), _nimbusCpRound(ky * 100, 2), force);
                wr.steps = (wr.ok ? 1 : 0) + (hr.ok ? 1 : 0);
                wr.ok = wr.ok && hr.ok; wr.verified = wr.verified && hr.verified;
                if (!hr.ok) wr.reason = hr.reason;
                wr.value = _nimbusCpRound(kx * 100, 2) + " x " + _nimbusCpRound(ky * 100, 2);
                res.ops.push(wr);
            } else {
                if (upf) { try { upf.setValue(true, true); } catch (e2) {} }
                var pct = _nimbusCpRound((f.mode === "fill" ? Math.max(kx, ky) : Math.min(kx, ky)) * 100, 2);
                res.ops.push(_nimbusCpSet("fit", _nimbusCpProp(motion, "Scale"), pct, force));
            }
        }
    }
    if (o.flipH || o.flipV) {
        var fl = o.flipH ? "Horizontal Flip" : "Vertical Flip";
        var opn = o.flipH ? "flipH" : "flipV";
        if (_nimbusCpComp(clip, fl)) res.ops.push({ op: opn, ok: true, verified: true, already: true });
        else {
            var why = _nimbusCpQeAdd(kind, ti, clip, fl);
            if (why) res.ops.push(_nimbusCpFail(opn, why));
            else {
                var had = !!_nimbusCpComp(clip, fl);
                res.ops.push({ op: opn, ok: had, verified: had, added: true, reason: had ? undefined : "effect did not appear" });
            }
        }
    }
    if (o.crop || o.cropReset) {
        var crop = _nimbusCpComp(clip, "Crop");
        var sides = o.cropReset ? { left: 0, right: 0, top: 0, bottom: 0 } : o.crop;
        if (!crop && o.cropReset) res.ops.push({ op: "crop", ok: true, verified: true, already: true });
        else {
            var added = false;
            if (!crop) {
                var cw = _nimbusCpQeAdd(kind, ti, clip, "Crop");
                crop = _nimbusCpComp(clip, "Crop");
                added = !!crop;
                if (!crop) res.ops.push(_nimbusCpFail("crop", cw || "Crop effect did not appear"));
            }
            if (crop) {
                var names = { left: "Left", right: "Right", top: "Top", bottom: "Bottom" };
                var all = { op: "crop", ok: true, verified: true, value: {}, added: added, steps: added ? 1 : 0 };
                for (var key in names) {
                    if (sides[key] === undefined || sides[key] === null) continue;
                    var r = _nimbusCpSet("crop", _nimbusCpProp(crop, names[key]), Math.max(0, Math.min(100, Number(sides[key]))), force);
                    all.value[key] = r.after;
                    if (r.ok) all.steps++;
                    if (!r.ok) { all.ok = false; all.reason = key + ": " + r.reason; }
                    if (!r.verified) all.verified = false;
                }
                res.ops.push(all);
            }
        }
    }
    if (o.resetMotion) {
        var plan = [["Position", [0.5, 0.5]], ["Scale", 100], ["Rotation", 0], ["Anchor Point", [0.5, 0.5]], ["Anti-flicker Filter", 0]];
        var upr = _nimbusCpProp(motion, "Uniform Scale");
        if (upr) { try { upr.setValue(true, true); } catch (e3) {} }
        var rm = { op: "resetMotion", ok: true, verified: true, skipped: [], steps: 0 };
        for (i = 0; i < plan.length; i++) {
            var p = _nimbusCpProp(motion, plan[i][0]);
            if (!p) { rm.skipped.push(plan[i][0]); continue; }
            var rw = _nimbusCpSet("resetMotion", p, plan[i][1], force);
            if (rw.ok) rm.steps++;
            if (!rw.ok) { rm.ok = false; rm.reason = plan[i][0] + ": " + rw.reason; }
            if (!rw.verified) rm.verified = false;
        }
        res.ops.push(rm);
    }
    if (o.resetOpacity) {
        var a = _nimbusCpSet("resetOpacity", _nimbusCpProp(opac, "Opacity"), 100, force);
        var b = _nimbusCpSet("resetOpacity", _nimbusCpProp(opac, "Blend Mode"), 1, force);
        a.steps = (a.ok ? 1 : 0) + (b.ok ? 1 : 0);
        a.ok = a.ok && b.ok; a.verified = a.verified && b.verified;
        if (!b.ok && !a.reason) a.reason = b.reason;
        res.ops.push(a);
    }
}

// spec = {targets:[{kind, track, clip, ops:{...}}]}. ops: name, enabled, label (index), opacity, blend, rotation,
// rotateBy, scale, fit:{mode, seqW, seqH, srcW?, srcH?}, flipH, flipV, crop:{left,right,top,bottom}, cropReset,
// resetMotion, resetOpacity, clearKeyframes. Returns {results:[{kind, track, clip, name, ops:[rows]}], steps}.
function nimbusClipPropsApply(specJson) {
    var spec;
    try { spec = (typeof specJson === "string") ? JSON.parse(specJson) : specJson; } catch (e) { return _err("Invalid spec: " + e.message); }
    if (!app.project || !app.project.activeSequence) return _err("No active sequence: open a sequence in the timeline");
    var out = [], steps = 0;
    for (var n = 0; n < spec.targets.length; n++) {
        var t = spec.targets[n], o = t.ops || {};
        var res = { kind: t.kind, track: t.track, clip: t.clip, name: "", ops: [] };
        var clip = _nimbusCpClip(t.kind, t.track, t.clip);
        if (!clip) { res.error = "clip not found"; out.push(res); continue; }
        res.name = String(_nimbusTry(function () { return clip.name; }, ""));
        if (o.probeAnimated) {
            // Look only: how many Motion / Opacity / Crop properties carry keyframes.
            var cnt = 0, want = [["Motion", ["Position", "Scale", "Rotation", "Anchor Point"]], ["Opacity", ["Opacity"]], ["Crop", ["Left", "Right", "Top", "Bottom"]]];
            for (var w = 0; w < want.length; w++) {
                var cm = _nimbusCpComp(clip, want[w][0]);
                for (var q = 0; q < want[w][1].length; q++) {
                    var pp = _nimbusCpProp(cm, want[w][1][q]);
                    if (pp && _nimbusTry(function () { return pp.isTimeVarying(); }, false)) cnt++;
                }
            }
            res.ops.push({ op: "animated", ok: true, verified: true, already: true, value: cnt });
            out.push(res);
            continue;
        }
        if (o.name !== undefined && o.name !== null) {
            var nr = { op: "name", ok: false, verified: false };
            try { clip.name = String(o.name); nr.ok = true; nr.after = String(clip.name); nr.verified = (nr.after === String(o.name)); }
            catch (e1) { nr.reason = "rename failed: " + (e1.message || e1); }
            if (nr.ok && !nr.verified) nr.reason = "Premiere kept the old name";
            res.ops.push(nr);
        }
        if (o.enabled !== undefined && o.enabled !== null) {
            var er = { op: "enabled", ok: false, verified: false };
            try { clip.disabled = !o.enabled; er.ok = true; er.after = !clip.disabled; er.verified = (er.after === !!o.enabled); }
            catch (e2) { er.reason = "could not change: " + (e2.message || e2); }
            if (er.ok && !er.verified) er.reason = "Premiere did not change it";
            res.ops.push(er);
        }
        if (o.label !== undefined && o.label !== null) {
            var lr = { op: "label", ok: false, verified: false };
            try {
                var item = clip.projectItem;
                item.setColorLabel(Number(o.label));
                lr.ok = true;
                lr.after = Number(_nimbusTry(function () { return item.getColorLabel(); }, -1));
                lr.verified = (lr.after === Number(o.label));
            } catch (e3) { lr.reason = "label failed: " + (e3.message || e3); }
            res.ops.push(lr);
        }
        if (t.kind === "video") _nimbusCpVideoOps(clip, t.kind, t.track, o, res);
        else {
            var vo = ["opacity", "blend", "rotation", "rotateBy", "scale", "fit", "flipH", "flipV", "crop", "cropReset", "resetMotion", "resetOpacity"];
            for (var v = 0; v < vo.length; v++) { if (o[vo[v]]) res.ops.push(_nimbusCpFail(vo[v], "audio clip has no video properties")); }
        }
        for (var k = 0; k < res.ops.length; k++) {
            if (res.ops[k].ok && !res.ops[k].already) {
                steps += (res.ops[k].steps !== undefined) ? res.ops[k].steps : (res.ops[k].added ? 2 : 1);
            }
        }
        out.push(res);
    }
    return _ok({ results: out, steps: steps });
}

// Read the properties back for the same targets: spec = {targets:[{kind, track, clip}]}.
function nimbusClipPropsRead(specJson) {
    var spec;
    try { spec = (typeof specJson === "string") ? JSON.parse(specJson) : specJson; } catch (e) { return _err("Invalid spec: " + e.message); }
    if (!app.project || !app.project.activeSequence) return _err("No active sequence: open a sequence in the timeline");
    var out = [];
    for (var n = 0; n < spec.targets.length; n++) {
        var t = spec.targets[n];
        var clip = _nimbusCpClip(t.kind, t.track, t.clip);
        var row = { kind: t.kind, track: t.track, clip: t.clip };
        if (!clip) { row.error = "clip not found"; out.push(row); continue; }
        row.name = String(_nimbusTry(function () { return clip.name; }, ""));
        row.enabled = !_nimbusTry(function () { return clip.disabled; }, false);
        row.label = Number(_nimbusTry(function () { return clip.projectItem.getColorLabel(); }, -1));
        if (t.kind === "video") {
            var motion = _nimbusCpComp(clip, "Motion"), opac = _nimbusCpComp(clip, "Opacity"), crop = _nimbusCpComp(clip, "Crop");
            row.opacity = _nimbusCpGet(_nimbusCpProp(opac, "Opacity"));
            var bm = _nimbusCpGet(_nimbusCpProp(opac, "Blend Mode"));
            row.blend = (bm !== null && NIMBUS_CP_BLEND[Number(bm) - 1]) ? NIMBUS_CP_BLEND[Number(bm) - 1] : bm;
            row.position = _nimbusCpGet(_nimbusCpProp(motion, "Position"));
            row.scale = _nimbusCpGet(_nimbusCpProp(motion, "Scale"));
            row.rotation = _nimbusCpGet(_nimbusCpProp(motion, "Rotation"));
            row.anchor = _nimbusCpGet(_nimbusCpProp(motion, "Anchor Point"));
            row.flipH = !!_nimbusCpComp(clip, "Horizontal Flip");
            row.flipV = !!_nimbusCpComp(clip, "Vertical Flip");
            row.crop = crop ? { left: _nimbusCpGet(_nimbusCpProp(crop, "Left")), right: _nimbusCpGet(_nimbusCpProp(crop, "Right")),
                top: _nimbusCpGet(_nimbusCpProp(crop, "Top")), bottom: _nimbusCpGet(_nimbusCpProp(crop, "Bottom")) } : null;
            var sz = _nimbusCpSourceSize(clip);
            if (sz) { row.sourceW = sz.w; row.sourceH = sz.h; }
        }
        out.push(row);
    }
    return _ok({ clips: out });
}
