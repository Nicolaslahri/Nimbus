// host/nimbus/socialzoom.jsx: nimbusSocialZoomApply (cut / smooth / remove) and nimbusSocialHookApply against a fake Premiere object model:
// clips with a Motion component (Scale, Position, keyframes), a razor that really splits, insertClip that ripples (or does not), markers.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const TB = 8467200000          // 30 fps
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
class Time { constructor() { this.seconds = 0 } }
const eq = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b))

// ---------------------------------------------------------------- Motion properties
const prop = (name, value, opts = {}) => ({
    displayName: name, value, animated: false, keys: [], opts, interp: [],
    getValue() { return this.animated && this.keys.length ? this.keys[0].v : this.value },
    isTimeVarying() { return this.animated },
    setTimeVarying(v) { this.animated = v; if (!v) this.keys = [] },
    setValue(v) { if (!opts.stuck) { this.value = v; if (this.animated && this.keys.length) this.keys[0].v = v } return 0 },
    addKey(time) {
        if (!this.keys.some(k => Math.abs(k.t - time.seconds) < 1e-9)) this.keys.push({ t: time.seconds, v: this.value })
        this.keys.sort((a, b) => a.t - b.t)
    },
    setValueAtKey(time, v) { const k = this.keys.find(k => Math.abs(k.t - time.seconds) < 1e-6); if (k) k.v = v },
    getKeys() { return this.keys.map(k => t(k.t)) },
    getValueAtKey(time) { return this.keys.find(k => Math.abs(k.t - time.seconds) < 1e-6).v },
    removeKey(time) { this.keys = this.keys.filter(k => Math.abs(k.t - time.seconds) > 1e-6) },
    setInterpolationTypeAtKey(time, code) { if (opts.noInterp) throw new Error('not supported'); this.interp.push([time.seconds, code]); this.ikind = this.ikind || {}; this.ikind[time.seconds.toFixed(6)] = opts.wrongInterp ? 5 : code },
    getInterpolationTypeAtKey(time) { return (this.ikind || {})[time.seconds.toFixed(6)] === undefined ? 0 : this.ikind[time.seconds.toFixed(6)] },
})
const motion = (opts = {}, from = null) => {
    const props = [prop('Position', from ? from.pos : [0.5, 0.5], opts), prop('Scale', from ? from.scale : 100, opts),
        prop('Uniform Scale', true), prop('Anchor Point', [0.5, 0.5])]
    return { displayName: 'Motion', matchName: 'AE.ADBE Motion', properties: Object.assign([...props], {
        numItems: props.length, getParamForDisplayName(n) { return props.find(p => p.displayName === n) || null } }) }
}
const P = (clip, name) => clip.components[0].properties.getParamForDisplayName(name)

// ---------------------------------------------------------------- clips, tracks, project items
const meta = '<x:Column.Intrinsic.VideoInfo>1920 x 1080 (1.0)</x:Column.Intrinsic.VideoInfo>'
function mkPi(name) {
    return { nodeId: 'pi-' + name, _in: 0, _out: 600, getMediaPath: () => '/media/' + name + '.mp4', getProjectMetadata: () => meta,
        getInPoint() { return t(this._in) }, getOutPoint() { return t(this._out) },
        setInPoint(v) { this._in = Number(v.seconds) }, setOutPoint(v) { this._out = Number(v.seconds) } }
}
function mkClip(name, s, e, inp = 0, opts = {}, pi = null, from = null) {
    const st = { s, e, i: inp, o: inp + (e - s) }
    const clip = { name, _st: st, isSelected: () => false, getSpeed: () => 1, disabled: false,
        projectItem: pi || mkPi(name), components: Object.assign([motion(opts, from)], { numItems: 1 }) }
    for (const [p, k] of [['start', 's'], ['end', 'e'], ['inPoint', 'i'], ['outPoint', 'o']])
        Object.defineProperty(clip, p, { get: () => t(st[k]), set: v => { st[k] = Number(v.seconds) } })
    return clip
}
const mkTrack = (clips, opts = {}) => {
    const tr = { clips, locked: !!opts.locked, isLocked() { return this.locked }, name: opts.name || 'T' }
    Object.defineProperty(clips, 'numItems', { get() { return clips.length } })
    return tr
}
const coll = tracks => Object.defineProperty(tracks, 'numTracks', { get() { return tracks.length } })

function world(spec, opts = {}) {
    const video = coll(spec.video.map(cs => mkTrack(cs.map(c => mkClip(c[0], c[1], c[2], c[3] || 0, c[4] || opts.motion || {})), opts)))
    const audio = coll((spec.audio || []).map(cs => mkTrack(cs.map(c => mkClip(...c)))))
    const markers = []
    const seq = { name: 'Seq', timebase: String(TB), videoTracks: video, audioTracks: audio,
        markers: { createMarker(at) { const m = { start: at, name: '', end: null }; markers.push(m); return m } },
        insertClip(pi, time, vIdx, aIdx) {
            if (opts.insertThrows) throw new Error('insert is not allowed')
            const at = Number(time.seconds), len = pi._out - pi._in, rip = trs => trs.forEach(tr => tr.clips.forEach(c => { if (c._st.s >= at - 1e-6) { c._st.s += len; c._st.e += len } }))
            rip(video)
            if (!opts.audioNoRipple) rip(audio)
            const v = mkClip('hook-v', at, at + len + (opts.wrongLength ? 1 : 0), pi._in, {}, pi)
            video[vIdx].clips.push(v); video[vIdx].clips.sort((a, b) => a._st.s - b._st.s)
            if (audio.length) { const a = mkClip('hook-a', at, at + len, pi._in, {}, pi); audio[aIdx].clips.push(a); audio[aIdx].clips.sort((x, y) => x._st.s - y._st.s) }
            return true
        } }
    const ctx = { app: { project: { activeSequence: seq } }, Time }
    // a real splitter behind _nimbusRazorAt: the second half gets the first half's Motion values (and keys), like Premiere
    ctx.__splits = []
    ctx.__split = (ti, at) => {
        const tr = video[ti], hit = tr.clips.find(c => at > c._st.s + 1e-4 && at < c._st.e - 1e-4)
        if (opts.razorFails) return { ok: false, error: 'razor refused', already: false }
        if (!hit) {
            const edge = tr.clips.some(c => Math.abs(c._st.s - at) < 1e-3)
            return edge ? { ok: true, already: true, form: 'none' } : { ok: false, error: 'no clip at ' + at, already: false }
        }
        const sc = P(hit, 'Scale').value, po = P(hit, 'Position').value
        const b = mkClip(hit.name, at, hit._st.e, hit._st.i + (at - hit._st.s), opts.stuckPieces ? { stuck: true } : {}, hit.projectItem, { scale: sc, pos: po.slice() })
        hit._st.e = at; hit._st.o = hit._st.i + (at - hit._st.s)
        tr.clips.push(b); tr.clips.sort((x, y) => x._st.s - y._st.s)
        ctx.__splits.push(at)
        return { ok: true, form: 'timecode', already: false }
    }
    vm.runInNewContext(host(), ctx)
    if (!opts.noRazorAt) vm.runInContext('_nimbusRazorAt = function (seq, tt, ti, t) { return __split(ti, t); }', ctx)
    const call = (fn, spec2) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(spec2)))
    return { ctx, seq, video, audio, markers, call, apply: plan => call('nimbusSocialZoomApply', { planJson: JSON.stringify(plan) }),
        hook: plan => call('nimbusSocialHookApply', { planJson: JSON.stringify(plan) }) }
}
const px = (t0, t1, scale, position = [0.5, 0.5]) => ({ t0, t1, scale, position })
const clean = (r) => { assert.equal(r.success, true, JSON.stringify(r)); return r.data }

// ================================================================ cut zoom
{
    const w = world({ video: [[['A', 0, 10], ['B', 10, 20]]], audio: [[['A', 0, 10], ['B', 10, 20]]] })
    const itemA = { track: 0, start: 0, end: 10, clear: true, pieces: [px(0, 4, 100), px(4, 8, 112), px(8, 10, 100)] }
    const itemB = { track: 0, start: 10, end: 20, clear: true, pieces: [px(10, 14, 100), px(14, 17, 120, [0.45, 0.5]), px(17, 20, 100)] }
    const d = clean(w.apply({ style: 'cut', clips: [itemA, itemB] }))
    assert.equal(d.verified, true, JSON.stringify(d))
    assert.equal(d.splits, 4)
    assert.equal(d.undoSteps, 4 + 6 * 2)                         // 4 razors + scale and position on 6 pieces
    assert.equal(w.video[0].clips.length, 6)
    assert.equal(w.audio[0].clips.length, 2)                      // audio untouched: it plays through the cut zoom
    eq(w.video[0].clips.map(c => P(c, 'Scale').value), [100, 112, 100, 100, 120, 100])
    eq(P(w.video[0].clips[4], 'Position').value, [0.45, 0.5])
    const rows = d.clips
    assert.equal(rows[0].start, 10)                                // later clip first, so earlier indexes never shift
    eq(rows[1].pieces.map(p => p.scale), [100, 112, 100])
    assert.equal(rows[1].pieces[1].start, 4)
    eq(w.ctx.__splits.sort((a, b) => a - b), [4, 8, 14, 17])
}

// a piece Premiere will not write is reported, not claimed
{
    const w = world({ video: [[['A', 0, 10]]] })
    const d = clean(w.apply({ style: 'cut', clips: [{ track: 0, start: 0, end: 10, pieces: [px(0, 5, 100), px(5, 10, 115)] }] }))
    // (the first half is the original clip and writes fine; the second half is a clone)
    assert.equal(d.verified, true)
    const w2 = world({ video: [[['A', 0, 10]]] }, { stuckPieces: true })
    const d2 = clean(w2.apply({ style: 'cut', clips: [{ track: 0, start: 0, end: 10, pieces: [px(0, 5, 100), px(5, 10, 115)] }] }))
    assert.equal(d2.verified, false)
    assert.equal(d2.clips[0].ok, true)
    assert.ok(d2.clips[0].notes.length >= 1, JSON.stringify(d2.clips[0]))
    assert.equal(d2.clips[0].pieces[1].scale, 100)                // what Premiere really has
}

// a razor that fails stops that clip with the reason
{
    const w = world({ video: [[['A', 0, 10]]] }, { razorFails: true })
    const d = clean(w.apply({ style: 'cut', clips: [{ track: 0, start: 0, end: 10, pieces: [px(0, 5, 100), px(5, 10, 115)] }] }))
    assert.equal(d.clips[0].ok, false)
    assert.match(d.clips[0].reason, /could not split at 5 s: razor refused/)
    assert.equal(d.verified, false)
}

// no _nimbusRazorAt (P02 not loaded): the inherited razorClip is used instead
{
    const w = world({ video: [[['A', 0, 10]]] }, { noRazorAt: true })
    vm.runInContext('_nimbusRazorAt = undefined; function razorClip(tt, ti, time) { var r = __split(ti, time); return r.ok ? _ok({ cut: true }) : _err(r.error); }', w.ctx)
    const d = clean(w.apply({ style: 'cut', clips: [{ track: 0, start: 0, end: 10, pieces: [px(0, 5, 100), px(5, 10, 115)] }] }))
    assert.equal(d.verified, true, JSON.stringify(d))
    assert.equal(w.video[0].clips.length, 2)
}

// clip not found / locked-style errors, bad plan
{
    const w = world({ video: [[['A', 0, 10]]] })
    const d = clean(w.apply({ style: 'cut', clips: [{ track: 0, start: 55, end: 60, pieces: [px(55, 57, 100), px(57, 60, 112)] }] }))
    assert.equal(d.clips[0].ok, false)
    assert.match(d.clips[0].reason, /clip not found/)
    assert.equal(w.call('nimbusSocialZoomApply', { planJson: '{nope' }).success, false)
    assert.equal(w.call('nimbusSocialZoomApply', { planJson: JSON.stringify({ style: 'wiggle', clips: [] }) }).success, false)
}

// ================================================================ smooth zoom
const keys = [{ t: 0, v: 100 }, { t: 4, v: 100 }, { t: 4.1, v: 105 }, { t: 4.2, v: 111 }, { t: 4.267, v: 112 }, { t: 8, v: 112 }, { t: 8.267, v: 100 }]
{
    const w = world({ video: [[['A', 0, 10], ['B', 10, 20, 4]]] })
    const d = clean(w.apply({ style: 'smooth', clips: [{ track: 0, start: 10, end: 20, speed: 1, origin: 'source', clear: true, scaleKeys: keys, base: { scale: 100, position: [0.5, 0.5] } }] }))
    const r = d.clips[0]
    assert.equal(r.ok, true, JSON.stringify(r))
    assert.equal(r.verified, true, JSON.stringify(r))
    assert.equal(r.scaleKeys, keys.length)
    assert.equal(d.splits, 0)                                      // keys only: the clip is not cut
    assert.equal(w.video[0].clips.length, 2)
    const sc = P(w.video[0].clips[1], 'Scale')
    assert.equal(sc.keys.length, keys.length)
    assert.ok(Math.abs(sc.keys[0].t - 4) < 1e-6, 'source origin: the clip starts at its in point (4 s)')   // clip-time to key-time conversion
    assert.ok(Math.abs(sc.keys[2].t - 8.1) < 1e-6)
    eq(sc.keys.map(k => k.v), keys.map(k => k.v))
    assert.equal(sc.interp.length, keys.length)                    // every key made linear
    assert.ok(sc.interp.every(x => x[1] === 0))
    assert.equal(r.interpolation.failed, 0)
    assert.equal(r.interpolation.confirmed, keys.length)           // read back, not just set
    assert.equal(d.undoSteps, 2 + 2 * keys.length)
    // the first clip is untouched
    assert.equal(P(w.video[0].clips[0], 'Scale').animated, false)
    assert.equal(r.keys.length, keys.length)
}

// the linear code comes from the capability table, but an obsolete code (1..3) is never written
{
    for (const [linear, want] of [[7, 7], [2, 0]]) {
        const w = world({ video: [[['A', 0, 10]]] })
        assert.equal(w.call('nimbusCapsSet', { capsJson: JSON.stringify({ interp_codes: { linear } }) }).success, true)
        clean(w.apply({ style: 'smooth', clips: [{ track: 0, start: 0, end: 10, speed: 1, origin: 'clip', clear: true, scaleKeys: keys.slice(0, 3) }] }))
        assert.ok(P(w.video[0].clips[0], 'Scale').interp.every(x => x[1] === want), `linear ${linear} -> ${want}`)
    }
}

// Premiere without setInterpolationTypeAtKey: still written and verified, the note says linear is not confirmed
{
    const w = world({ video: [[['A', 0, 10]]] }, { motion: { noInterp: true } })
    const r = clean(w.apply({ style: 'smooth', clips: [{ track: 0, start: 0, end: 10, speed: 1, origin: 'clip', clear: true, scaleKeys: keys }] })).clips[0]
    assert.equal(r.ok, true)
    assert.equal(r.verified, true)
    assert.equal(r.interpolation.failed, keys.length)
    assert.ok(r.notes.some(n => /linear interpolation not confirmed/.test(n)), JSON.stringify(r.notes))
}

// the code is set but Premiere reads back another one: not verified
{
    const w = world({ video: [[['A', 0, 10]]] }, { motion: { wrongInterp: true } })
    const r = clean(w.apply({ style: 'smooth', clips: [{ track: 0, start: 0, end: 10, speed: 1, origin: 'clip', clear: true, scaleKeys: keys }] })).clips[0]
    assert.equal(r.ok, true)
    assert.equal(r.verified, false)
    assert.equal(r.interpolation.mismatch, keys.length)
}

// position keys with a face anchor; re-running replaces the old keys (clear: true)
{
    const w = world({ video: [[['A', 0, 10]]] })
    const pk = keys.map(k => ({ t: k.t, v: [0.5 - (k.v - 100) / 400, 0.5] }))
    const item = { track: 0, start: 0, end: 10, speed: 1, origin: 'clip', clear: true, scaleKeys: keys, positionKeys: pk }
    assert.equal(clean(w.apply({ style: 'smooth', clips: [item] })).clips[0].positionKeys, keys.length)
    const again = clean(w.apply({ style: 'smooth', clips: [Object.assign({}, item, { scaleKeys: keys.slice(0, 3), positionKeys: pk.slice(0, 3) })] })).clips[0]
    assert.equal(again.verified, true, JSON.stringify(again))
    assert.equal(P(w.video[0].clips[0], 'Scale').keys.length, 3)
    assert.equal(P(w.video[0].clips[0], 'Position').keys.length, 3)
    // remove: keys gone, framing back
    const rm = clean(w.apply({ style: 'remove', clips: [{ track: 0, start: 0, clear: true, scale: 100, position: [0.5, 0.5] }] }))
    assert.equal(rm.clips[0].verified, true, JSON.stringify(rm))
    assert.equal(P(w.video[0].clips[0], 'Scale').animated, false)
    assert.equal(P(w.video[0].clips[0], 'Scale').value, 100)
    eq(P(w.video[0].clips[0], 'Position').value, [0.5, 0.5])
}

// a clip with no Motion Scale/Position
{
    const w = world({ video: [[['A', 0, 10]]] })
    w.video[0].clips[0].components = Object.assign([], { numItems: 0 })
    const r = clean(w.apply({ style: 'smooth', clips: [{ track: 0, start: 0, end: 10, speed: 1, origin: 'clip', clear: true, scaleKeys: keys }] })).clips[0]
    assert.equal(r.ok, false)
    assert.match(r.reason, /no Motion/)
}

// ================================================================ hook
const hookPlan = { track: 0, audioTrack: 0, clipStart: 0, srcIn: 12, srcOut: 17, seconds: 5, at: 0, marker: 'Hook' }
{
    const w = world({ video: [[['A', 0, 30], ['B', 30, 40]]], audio: [[['A', 0, 30], ['B', 30, 40]], []] })
    const pi = w.video[0].clips[0].projectItem
    pi._in = 2; pi._out = 29
    const d = clean(w.hook(hookPlan))
    assert.equal(d.ok, true, JSON.stringify(d))
    assert.equal(d.verified, true, JSON.stringify(d))
    eq([d.inserted.start, d.inserted.end], [0, 5])
    eq(w.video[0].clips.map(c => [c.name, c._st.s]), [['hook-v', 0], ['A', 5], ['B', 35]])
    eq(w.audio[0].clips.map(c => c._st.s), [0, 5, 35])
    assert.equal(w.markers.length, 1)
    assert.equal(w.markers[0].name, 'Hook')
    assert.equal(w.markers[0].start, 0)
    assert.equal(w.markers[0].end.seconds, 5)
    assert.equal(d.marker, true)
    assert.equal(d.undoSteps, 2)                                   // the insert and the marker
    assert.equal(pi._in, 2)                                        // the user's source marks are back
    assert.equal(pi._out, 29)
}

// a track that did not ripple is moved by hand (when clip start writes work)
{
    const w = world({ video: [[['A', 0, 30]]], audio: [[['A', 0, 30]], []] }, { audioNoRipple: true })
    const d = clean(w.hook(hookPlan))
    assert.equal(d.verified, true, JSON.stringify(d))
    assert.equal(d.shifted.byHand, 1)
    eq(w.audio[0].clips.map(c => c._st.s).sort((a, b) => a - b), [0, 5])
    assert.equal(d.undoSteps, 3)
}
// ... and not when the capability table says it cannot
{
    const w = world({ video: [[['A', 0, 30]]], audio: [[['A', 0, 30]], []] }, { audioNoRipple: true })
    w.call('nimbusCapsSet', { capsJson: JSON.stringify({ clip_start_write: false }) })
    const d = clean(w.hook(hookPlan))
    assert.equal(d.ok, true)
    assert.equal(d.verified, false)
    assert.ok(d.problems.some(p => /cannot be written/.test(p)), JSON.stringify(d.problems))
}
// insertClip refused / wrong length / no source clip
{
    let w = world({ video: [[['A', 0, 30]]], audio: [[['A', 0, 30]]] }, { insertThrows: true })
    let r = w.hook(hookPlan)
    assert.equal(r.success, false)
    assert.match(r.error, /insertClip failed: insert is not allowed/)
    assert.equal(w.video[0].clips[0].projectItem._in, 0)           // marks restored even on failure
    w = world({ video: [[['A', 0, 30]]], audio: [[['A', 0, 30]]] }, { wrongLength: true })
    const d = clean(w.hook(hookPlan))
    assert.equal(d.ok, false)
    assert.ok(d.problems.some(p => /inserted clip did not appear/.test(p)))
    w = world({ video: [[['A', 0, 30]]] })
    assert.equal(w.hook(Object.assign({}, hookPlan, { clipStart: 77 })).success, false)
    assert.equal(w.hook(Object.assign({}, hookPlan, { seconds: 0 })).success, false)
}
console.log('editing_socialzoom: ok')
