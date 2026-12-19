// nimbusReframeRead / nimbusReframeApply (host/nimbus/reframe.jsx) against a fake Premiere object model.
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
const mkClip = (name, s, e, inPoint = 0, meta = '<x:Column.Intrinsic.VideoInfo>1920 x 1080 (1.0)</x:Column.Intrinsic.VideoInfo>') => ({
    name, start: t(s), end: t(e), inPoint: t(inPoint), outPoint: t(inPoint + e - s),
    projectItem: { getProjectMetadata: () => meta }, components: Object.assign([motion()], { numItems: 1 }) })
const clips = [mkClip('A', 0, 10), mkClip('B', 10, 20, 4, 'no size here'), mkClip('C', 20, 30)]
clips.push({ name: 'Bars', start: t(30), end: t(32), inPoint: t(0), outPoint: t(2), components: Object.assign([], { numItems: 0 }) })
const seq = { videoTracks: coll([{ clips: coll(clips, 'numItems') }], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq } }, Time }
vm.runInNewContext(host(), ctx)
const dispatch = (fn, spec) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify({ specJson: JSON.stringify(spec) })))
const read = list => dispatch('nimbusReframeRead', { clips: list })
const apply = items => dispatch('nimbusReframeApply', { clips: items })
const P = (clip, name) => clip.components[0].properties.getParamForDisplayName(name)
const keyTimes = (c, n = 'Position') => JSON.stringify(P(c, n).keys.map(k => k.t))

// ---- read
let r = read([{ track: 0, clip: 0 }, { track: 0, clip: 1 }, { track: 0, clip: 9 }, { track: 3, clip: 0 }, { track: 0, clip: 3 }])
assert.equal(r.success, true, JSON.stringify(r))
let rows = r.data.clips
assert.equal(rows[0].ok, true)
assert.equal(rows[0].scale, 100)
assert.equal(JSON.stringify(rows[0].position), '[0.5,0.5]')
assert.equal(JSON.stringify(rows[0].anchor), '[0.5,0.5]')
assert.equal(JSON.stringify(rows[0].source), '{"w":1920,"h":1080}')
assert.equal(rows[0].scaleAnimated, false)
assert.equal(rows[0].positionKeys.length, 0)
assert.equal(rows[1].source, null)                       // no size in the metadata: Python falls back to ffmpeg
assert.equal(rows[2].ok, false)                          // no such clip
assert.equal(rows[3].ok, false)                          // no such track
assert.equal(rows[4].ok, false)                          // a clip without Motion (bars and tone)
assert.match(rows[4].error, /no Motion/)

// ---- scale and a static position, read back
r = apply([{ track: 0, clip: 0, start: 0, scale: 177.78, position: [0.62, 0.5], clearPosition: true }])
assert.equal(r.success, true, JSON.stringify(r))
let row = r.data.clips[0]
assert.equal(row.ok, true, JSON.stringify(row))
assert.equal(row.verified, true, JSON.stringify(row))
assert.equal(row.before.scale, 100)
assert.equal(row.after.scale, 177.78)
assert.equal(JSON.stringify(row.after.position), '[0.62,0.5]')
assert.equal(row.after.positionAnimated, false)

// ---- Position keyframes: source clock adds the in point; the stray key from turning keys on is removed
const keys = [{ t: 0, v: [0.9, 0.5] }, { t: 2.5, v: [0.7, 0.5] }, { t: 5, v: [0.4, 0.5] }]
P(clips[1], 'Position').opts.strayKey = true
row = apply([{ track: 0, clip: 1, start: 10, origin: 'source', speed: 1, scale: 150, positionKeys: keys }]).data.clips[0]
assert.equal(row.ok, true, JSON.stringify(row))
assert.equal(row.verified, true, JSON.stringify(row))
assert.equal(row.positionKeys, 3)
assert.equal(keyTimes(clips[1]), '[4,6.5,9]')                                    // in point 4 + t
assert.equal(JSON.stringify(P(clips[1], 'Position').keys.map(k => k.v[0])), '[0.9,0.7,0.4]')
assert.equal(row.after.positionAnimated, true)
assert.equal(P(clips[1], 'Scale').value, 150)
rows = read([{ track: 0, clip: 1 }]).data.clips
assert.equal(rows[0].positionKeys.length, 3)
assert.equal(JSON.stringify(rows[0].positionKeys[2].v), '[0.4,0.5]')

// ---- applying again replaces the old keys (idempotent), other clock origins, a 2x clip
apply([{ track: 0, clip: 1, origin: 'source', speed: 1, positionKeys: keys }])
assert.equal(P(clips[1], 'Position').keys.length, 3)
apply([{ track: 0, clip: 1, origin: 'clip', positionKeys: keys }])
assert.equal(keyTimes(clips[1]), '[0,2.5,5]')
apply([{ track: 0, clip: 1, origin: 'sequence', positionKeys: keys }])
assert.equal(keyTimes(clips[1]), '[10,12.5,15]')
apply([{ track: 0, clip: 1, origin: 'source', speed: 2, positionKeys: keys }])
assert.equal(keyTimes(clips[1]), '[4,9,14]')                                     // 2x: media time runs twice as fast

// ---- clearPosition alone removes the animation and sets a plain value
row = apply([{ track: 0, clip: 1, clearPosition: true, position: [0.5, 0.5] }]).data.clips[0]
assert.equal(row.verified, true, JSON.stringify(row))
assert.equal(P(clips[1], 'Position').animated, false)
assert.equal(row.after.positionAnimated, false)

// ---- keys Premiere drops are reported, not claimed
P(clips[2], 'Position').opts.dropAfter = 3
row = apply([{ track: 0, clip: 2, origin: 'clip', positionKeys: keys }]).data.clips[0]
assert.equal(row.ok, true)
assert.equal(row.verified, false)
assert.match(row.notes.join(' '), /kept 2 of 3 keyframes/)
P(clips[2], 'Position').opts.dropAfter = undefined

// ---- no keyframe support
P(clips[2], 'Position').opts.noKeys = true
row = apply([{ track: 0, clip: 2, origin: 'clip', positionKeys: keys }]).data.clips[0]
assert.equal(row.ok, false)
assert.match(row.reason, /not supported/)
P(clips[2], 'Position').opts.noKeys = false

// ---- a Scale write Premiere ignores is reported
const sc = P(clips[2], 'Scale')
sc.opts.stuck = true
row = apply([{ track: 0, clip: 2, scale: 120 }]).data.clips[0]
assert.equal(row.ok, true)
assert.equal(row.verified, false)
assert.match(row.notes[0], /Scale: Premiere read back 100 instead of 120/)
sc.opts.stuck = false

// ---- animated Scale is refused; the timeline moving under us is refused; uniform scale gets switched on
sc.animated = true
sc.keys = [{ t: 0, v: 100 }]
row = apply([{ track: 0, clip: 2, scale: 120 }]).data.clips[0]
assert.equal(row.ok, false)
assert.match(row.reason, /animated/)
sc.animated = false
sc.keys = []
row = apply([{ track: 0, clip: 1, start: 3, scale: 120 }]).data.clips[0]
assert.equal(row.ok, false)
assert.match(row.reason, /timeline changed/)
P(clips[0], 'Uniform Scale').value = false
row = apply([{ track: 0, clip: 0, scale: 160 }]).data.clips[0]
assert.equal(P(clips[0], 'Uniform Scale').value, true)
assert.match(row.notes.join(' '), /Uniform Scale/)

// ---- bad input and one bad clip does not stop the rest
assert.equal(JSON.parse(ctx.mcpDispatch('nimbusReframeApply', JSON.stringify({ specJson: '{nope' }))).success, false)
rows = apply([{ track: 0, clip: 99, scale: 100 }, { track: 0, clip: 0, scale: 130 }]).data.clips
assert.equal(rows[0].ok, false)
assert.equal(rows[1].verified, true)
console.log('Passed: editing reframe (Motion read, scale, Position keyframes, verification)')
