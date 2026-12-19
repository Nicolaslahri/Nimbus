// nimbusZoomRead / nimbusZoomApply (host/nimbus/zoom.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
class Time { constructor() { this.seconds = 0 } }

// A property: plain value, or keyframes. Options: stuck (ignores writes), strayKey (turning keys on adds one at 0),
// dropAfter (keys later than this are silently not kept), noKeys (no keyframe support).
const prop = (name, value, opts = {}) => ({
    displayName: name, value, animated: false, keys: [], opts,
    getValue() { return this.animated && this.keys.length ? this.keys[0].v : this.value },
    isTimeVarying() { return this.animated },
    setTimeVarying(v) {
        if (v && opts.noKeys) throw new Error('not supported')
        this.animated = v
        if (!v) this.keys = []
        if (v && opts.strayKey) this.keys.push({ t: 0, v: this.value })
    },
    setValue(v) { if (!opts.stuck) { this.value = v; if (this.animated && this.keys.length) this.keys[0].v = v } return 0 },
    addKey(time) {
        if (opts.dropAfter !== undefined && time.seconds > opts.dropAfter) return
        if (!this.keys.some(k => Math.abs(k.t - time.seconds) < 1e-9)) this.keys.push({ t: time.seconds, v: this.value })
        this.keys.sort((a, b) => a.t - b.t)
    },
    setValueAtKey(time, v) { const k = this.keys.find(k => Math.abs(k.t - time.seconds) < 1e-6); if (k) k.v = v },
    getKeys() { return this.keys.map(k => t(k.t)) },
    getValueAtKey(time) { return this.keys.find(k => Math.abs(k.t - time.seconds) < 1e-6).v },
    removeKey(time) { this.keys = this.keys.filter(k => Math.abs(k.t - time.seconds) > 1e-6) },
})
const motion = () => {
    const props = [prop('Position', [0.5, 0.5]), prop('Scale', 100), prop('Uniform Scale', true), prop('Anchor Point', [0.5, 0.5])]
    return { displayName: 'Motion', matchName: 'AE.ADBE Motion', properties: Object.assign([...props], {
        numItems: props.length, getParamForDisplayName(n) { return props.find(p => p.displayName === n) || null } }) }
}
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const mkClip = (name, s, e, inPoint = 0, meta = '<x:Column.Intrinsic.VideoInfo>3840 x 2160 (1.0)</x:Column.Intrinsic.VideoInfo>') => ({
    name, start: t(s), end: t(e), inPoint: t(inPoint), outPoint: t(inPoint + e - s),
    projectItem: { getProjectMetadata: () => meta }, components: Object.assign([motion()], { numItems: 1 }) })
const clips = [mkClip('A', 0, 10), mkClip('B', 10, 20, 4, 'no size here'), mkClip('C', 20, 30)]
const seq = { videoTracks: coll([{ clips: coll(clips, 'numItems') }], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq } }, Time }
vm.runInNewContext(host(), ctx)
const dispatch = (fn, spec) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify({ specJson: JSON.stringify(spec) })))
const read = clipsSpec => dispatch('nimbusZoomRead', { clips: clipsSpec })
const apply = items => dispatch('nimbusZoomApply', { clips: items })
const P = (clip, name) => clip.components[0].properties.getParamForDisplayName(name)

// ---- read
let r = read([{ track: 0, clip: 0 }, { track: 0, clip: 1 }, { track: 0, clip: 9 }, { track: 3, clip: 0 }])
assert.equal(r.success, true, JSON.stringify(r))
let rows = r.data.clips
assert.equal(rows[0].ok, true)
assert.equal(rows[0].scale, 100)
assert.equal(JSON.stringify(rows[0].position), '[0.5,0.5]')
assert.equal(JSON.stringify(rows[0].source), '{"w":3840,"h":2160}')
assert.equal(rows[1].source, null)                       // no size in the metadata: Python falls back to ffmpeg
assert.equal(rows[0].name, 'A')
assert.equal(rows[0].scaleKeys.length, 0)
assert.equal(rows[2].ok, false)
assert.equal(rows[3].ok, false)

// ---- static set, read back
r = apply([{ track: 0, clip: 0, start: 0, scale: 115, position: [0.55, 0.5] }])
assert.equal(r.success, true, JSON.stringify(r))
let row = r.data.clips[0]
assert.equal(row.ok, true)
assert.equal(row.verified, true)
assert.equal(row.before.scale, 100)
assert.equal(row.after.scale, 115)
assert.equal(JSON.stringify(row.after.position), '[0.55,0.5]')
assert.equal(P(clips[0], 'Scale').value, 115)

// ---- a write Premiere ignores is reported, not claimed
const sc = P(clips[2], 'Scale')
sc.opts.stuck = true
row = apply([{ track: 0, clip: 2, scale: 120 }]).data.clips[0]
assert.equal(row.ok, true)
assert.equal(row.verified, false)
assert.match(row.notes[0], /Scale: Premiere read back 100 instead of 120/)
sc.opts.stuck = false

// ---- the timeline moved under us
row = apply([{ track: 0, clip: 1, start: 3, scale: 120 }]).data.clips[0]
assert.equal(row.ok, false)
assert.match(row.reason, /timeline changed/)

// ---- uniform scale gets switched on
P(clips[0], 'Uniform Scale').value = false
row = apply([{ track: 0, clip: 0, scale: 100 }]).data.clips[0]
assert.equal(P(clips[0], 'Uniform Scale').value, true)
assert.match(row.notes.join(' '), /Uniform Scale/)

// ---- keyframes: source-time origin adds the in point; a stray key from turning keys on is removed
const keysFor = [{ t: 0, v: 100 }, { t: 2.5, v: 104 }, { t: 5, v: 110 }]
P(clips[1], 'Scale').opts.strayKey = true
row = apply([{ track: 0, clip: 1, start: 10, origin: 'source', speed: 1, clear: true, scaleKeys: keysFor, position: [0.5, 0.5] }]).data.clips[0]
assert.equal(row.ok, true, JSON.stringify(row))
assert.equal(row.verified, true, JSON.stringify(row))
assert.equal(row.scaleKeys, 3)
assert.equal(JSON.stringify(P(clips[1], 'Scale').keys.map(k => k.t)), '[4,6.5,9]')       // in point 4 + t
assert.equal(JSON.stringify(P(clips[1], 'Scale').keys.map(k => k.v)), '[100,104,110]')
assert.equal(row.after.scaleAnimated, true)
rows = read([{ track: 0, clip: 1 }]).data.clips
assert.equal(JSON.stringify(rows[0].scaleKeys.map(k => k.v)), '[100,104,110]')

// ---- other time origins
apply([{ track: 0, clip: 1, clear: true, origin: 'clip', scaleKeys: keysFor }])
assert.equal(JSON.stringify(P(clips[1], 'Scale').keys.map(k => k.t)), '[0,2.5,5]')
apply([{ track: 0, clip: 1, clear: true, origin: 'sequence', scaleKeys: keysFor }])
assert.equal(JSON.stringify(P(clips[1], 'Scale').keys.map(k => k.t)), '[10,12.5,15]')
apply([{ track: 0, clip: 1, clear: true, origin: 'source', speed: 2, scaleKeys: keysFor }])
assert.equal(JSON.stringify(P(clips[1], 'Scale').keys.map(k => k.t)), '[4,9,14]')        // a 2x clip: media time runs twice as fast

// ---- position keys are [x, y] pairs
row = apply([{ track: 0, clip: 0, clear: true, origin: 'clip', scaleKeys: keysFor, positionKeys: [{ t: 0, v: [0.5, 0.5] }, { t: 5, v: [0.54, 0.5] }] }]).data.clips[0]
assert.equal(row.verified, true, JSON.stringify(row))
assert.equal(JSON.stringify(P(clips[0], 'Position').keys[1].v), '[0.54,0.5]')

// ---- setting a plain value on an animated property is refused, clearing first works
row = apply([{ track: 0, clip: 0, scale: 100 }]).data.clips[0]
assert.equal(row.ok, false)
assert.match(row.reason, /animated/)
row = apply([{ track: 0, clip: 0, clear: 'scale', scale: 100 }]).data.clips[0]
assert.equal(row.ok, true, JSON.stringify(row))
assert.equal(row.verified, true)
assert.equal(P(clips[0], 'Scale').isTimeVarying(), false)                    // only the scale was cleared
assert.equal(P(clips[0], 'Position').isTimeVarying(), true)
row = apply([{ track: 0, clip: 0, clear: true, position: [0.5, 0.5] }]).data.clips[0]
assert.equal(P(clips[0], 'Position').isTimeVarying(), false)

// ---- keys Premiere does not keep, and keyframes that are not supported at all
const sc1 = P(clips[2], 'Scale')
sc1.opts.dropAfter = 3
row = apply([{ track: 0, clip: 2, clear: true, origin: 'clip', scaleKeys: keysFor }]).data.clips[0]
assert.equal(row.ok, true)
assert.equal(row.verified, false)
assert.match(row.notes.join(' '), /kept 2 of 3 keyframes/)
sc1.opts.dropAfter = undefined
sc1.opts.noKeys = true
row = apply([{ track: 0, clip: 2, clear: true, origin: 'clip', scaleKeys: keysFor }]).data.clips[0]
assert.equal(row.ok, false)
assert.match(row.reason, /not supported/)
console.log('Passed: zoom (read, static set, keyframes, time origins, verification)')
