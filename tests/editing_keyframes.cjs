// host/nimbus/keyframes.jsx against a fake Premiere object model: add / ease / clear keyframes, time remap, shutter angle.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

// A parameter that behaves like Premiere's: keys, values, interpolation, optional missing APIs.
function param(name, value, opts = {}) {
    const p = { displayName: name, value, varying: false, keys: [] }
    p.getValue = () => p.value
    p.setValue = v => { p.value = v }
    p.isTimeVarying = () => p.varying
    p.setTimeVarying = b => { p.varying = b; if (!b) p.keys = [] }
    p.getKeys = () => p.keys.map(k => t(k.s))
    p.addKey = tm => { if (!p.keys.some(k => Math.abs(k.s - tm.seconds) < 1e-6)) p.keys.push({ s: tm.seconds, v: p.value, i: 0 }) }
    p.removeKey = tm => { p.keys = p.keys.filter(k => Math.abs(k.s - tm.seconds) > 1e-6) }
    p.setValueAtKey = (tm, v) => { const k = p.keys.find(k => Math.abs(k.s - tm.seconds) < 1e-6); if (!k) throw new Error('no key'); k.v = v; p.value = v }
    p.getValueAtKey = tm => { const k = p.keys.find(k => Math.abs(k.s - tm.seconds) < 1e-6); if (!k) throw new Error('no key'); return k.v }
    p.setInterpolationTypeAtKey = (tm, code) => {
        if (opts.refuseInterp) throw new Error('nope')
        const k = p.keys.find(k => Math.abs(k.s - tm.seconds) < 1e-6); k.i = code
    }
    if (!opts.noReadback) p.getInterpolationTypeAtKey = tm => p.keys.find(k => Math.abs(k.s - tm.seconds) < 1e-6).i
    if (!opts.noRange) p.removeKeyRange = (a, b) => { p.keys = p.keys.filter(k => k.s < a.seconds - 1e-6 || k.s > b.seconds + 1e-6) }
    return p
}
const comp = (name, params) => ({ displayName: name, matchName: 'AE.' + name, properties: coll(params, 'numItems') })

function build(opts = {}) {
    const motion = comp('Motion', [param('Position', [0.5, 0.5], opts), param('Scale', 100, opts), param('Rotation', 0, opts)])
    const opacity = comp('Opacity', [param('Opacity', 100, opts)])
    const remap = comp('Time Remapping', [param('Speed', 100, opts)])
    const clipComps = [motion, opacity].concat(opts.noRemap ? [] : [remap])
    const clip = { name: 'A', start: t(10), end: t(20), inPoint: t(5), outPoint: t(15), components: coll(clipComps, 'numItems') }
    const seq = { timebase: String(T / 25), getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
        videoTracks: coll([{ clips: coll([clip], 'numItems') }], 'numTracks'), audioTracks: coll([], 'numTracks') }
    const ctx = { app: { project: { activeSequence: seq } }, Time: function () { this.seconds = 0 } }
    ctx.applyVideoEffect = undefined
    vm.runInNewContext(host(), ctx)
    // premiere.jsx defines applyVideoEffect itself; replace with a stub that adds Transform
    ctx.applyVideoEffect = (ti, ci, name) => {
        if (opts.noEffectApi) return JSON.stringify({ success: false, error: 'qe missing' })
        clipComps.push(comp(name, [param('Position', [960, 540], opts), param('Scale', 100, opts), param('Rotation', 0, opts),
            param("Use Composition’s Shutter Angle", true, opts), param('Shutter Angle', 0, opts)]))
        return JSON.stringify({ success: true, data: {} })
    }
    return { ctx, clip, motion, opacity, remap, call: (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {}))) }
}
const keys = extra => Object.assign({ trackType: 'video', trackIndex: 0, clipIndex: 0 }, extra)
const scaleOf = h => h.motion.properties[1]

// ---- inspect on a fresh clip: nothing animated
let h = build()
let r = h.call('nimbusKeyframesInspect', keys({ prop: '' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.deepEqual(r.data.animated, [])
r = h.call('nimbusKeyframesInspect', keys({ prop: 'scale' }))
assert.equal(r.data.animated, false)
assert.equal(r.data.value, 100)

// ---- add two scale keys; times convert through the clip in-point; {mul} is relative to the current value
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: null }, { time: 19.96, value: { mul: 1.2 } }]), interp: 'bezier', timeBase: 'media' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(r.data.added, 2)
assert.deepEqual(scaleOf(h).keys.map(k => Math.round(k.s * 100) / 100), [5, 14.96])   // in-point 5 + offset into the clip
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [5, 5])
assert.ok(Math.abs(scaleOf(h).keys[1].v - 120) < 1e-9)
assert.equal(r.data.keys[1].time, 19.96)
assert.ok(r.data.ops >= 5)

// ---- clip-relative time base
h = build()
r = h.call('nimbusKeyframesSet', keys({ prop: 'opacity', keysJson: JSON.stringify([{ time: 12, value: 0 }]), interp: '', timeBase: 'clip' }))
assert.equal(h.opacity.properties[0].keys[0].s, 2)
assert.equal(r.data.verified, true)

// ---- position moved by a fraction of the frame (normalized, then pixels)
h = build()
r = h.call('nimbusKeyframesSet', keys({ prop: 'position', keysJson: JSON.stringify([{ time: 10, value: null }, { time: 15, value: { dx: 0.1, dy: -0.05 } }]), interp: '', timeBase: 'media' }))
assert.deepEqual(Array.from(h.motion.properties[0].keys[1].v, x => Math.round(x * 1000) / 1000), [0.6, 0.45])
assert.equal(r.data.verified, true)

// ---- refusals: outside the clip, unknown property, no component
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 25, value: 1 }]), interp: '', timeBase: 'media' }))
assert.equal(r.success, false)
assert.match(r.error, /outside the clip/)
r = h.call('nimbusKeyframesSet', keys({ prop: 'blurriness', keysJson: JSON.stringify([{ time: 11, value: 1 }]), interp: '', timeBase: 'media' }))
assert.equal(r.success, false)
assert.match(r.error, /No property called/)
r = h.call('nimbusKeyframesSet', keys({ prop: 'gaussian blur:blurriness', keysJson: JSON.stringify([{ time: 11, value: 1 }]), interp: '', timeBase: 'media' }))
assert.match(r.error, /no gaussian blur/)
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: 'not json', interp: '', timeBase: 'media' }))
assert.equal(r.success, false)

// ---- interpolation: side in skips the first key, out skips the last, range limits
h = build()
for (const [tm, v] of [[10, 100], [13, 110], [16, 120], [19, 130]]) h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: tm, value: v }]), interp: 'linear', timeBase: 'media' }))
r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: 'bezier', side: 'in', fromSec: -1, toSec: -1 }))
assert.equal(r.success, true, JSON.stringify(r))
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [0, 5, 5, 5])
assert.equal(r.data.verified, true)
assert.equal(r.data.applied, 3)
r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: 'hold', side: 'out', fromSec: 12, toSec: 17 }))   // keys at 13 and 16 only
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [0, 4, 5, 5])                                                     // out skips the last of the two
r = h.call('nimbusKeyframesInterp', keys({ prop: 'all', mode: 'linear', side: 'both', fromSec: -1, toSec: -1 }))
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [0, 0, 0, 0])
assert.equal(r.data.properties.length, 1)
r = h.call('nimbusKeyframesInterp', keys({ prop: 'rotation', mode: 'bezier', side: 'both', fromSec: -1, toSec: -1 }))
assert.equal(r.success, true)
assert.equal(r.data.applied, 0)
r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: 'wobble', side: 'both', fromSec: -1, toSec: -1 }))
assert.equal(r.data.verified, false)
// no read-back available: applied but verified is null (never claimed true)
h = build({ noReadback: true })
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 120 }]), interp: '', timeBase: 'media' }))
r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: 'bezier', side: 'both', fromSec: -1, toSec: -1 }))
assert.equal(r.data.verified, null)
// Premiere refuses interpolation: reported, not hidden
h = build({ refuseInterp: true })
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 120 }]), interp: '', timeBase: 'media' }))
r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: 'bezier', side: 'both', fromSec: -1, toSec: -1 }))
assert.equal(r.data.verified, false)
assert.equal(r.data.applied, 0)
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 12, value: 100 }]), interp: 'bezier', timeBase: 'media' }))
assert.equal(r.data.verified, false)

// ---- inspect lists animated properties
h = build()
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 120 }]), interp: '', timeBase: 'media' }))
h.call('nimbusKeyframesSet', keys({ prop: 'opacity', keysJson: JSON.stringify([{ time: 10, value: 0 }]), interp: '', timeBase: 'media' }))
r = h.call('nimbusKeyframesInspect', keys({ prop: 'all' }))
assert.deepEqual(r.data.animated.map(a => a.property + ':' + a.keyCount), ['Scale:2', 'Opacity:1'])

// ---- clear: partial range keeps the animation; full clear stops it and keeps the value of the key nearest atSec
r = h.call('nimbusKeyframesClear', keys({ prop: 'scale', fromSec: 14, toSec: -1, atSec: 12 }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.removed, 1)
assert.equal(scaleOf(h).varying, true)
assert.equal(r.data.verified, true)
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 18, value: 150 }]), interp: '', timeBase: 'media' }))
r = h.call('nimbusKeyframesClear', keys({ prop: 'scale', fromSec: -1, toSec: -1, atSec: 17.5 }))   // nearest key is the 150 one
assert.equal(r.data.removed, 2)
assert.equal(scaleOf(h).varying, false)
assert.equal(scaleOf(h).value, 150)
assert.equal(r.data.verified, true)
r = h.call('nimbusKeyframesClear', keys({ prop: 'all', fromSec: -1, toSec: -1, atSec: 10 }))
assert.equal(r.data.removed, 1)
assert.equal(h.opacity.properties[0].varying, false)
assert.equal(h.opacity.properties[0].value, 0)
r = h.call('nimbusKeyframesClear', keys({ prop: 'all', fromSec: -1, toSec: -1, atSec: 10 }))
assert.equal(r.data.removed, 0)
// without removeKeyRange it removes key by key
h = build({ noRange: true })
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 12, value: 110 }, { time: 15, value: 120 }]), interp: '', timeBase: 'media' }))
r = h.call('nimbusKeyframesClear', keys({ prop: 'scale', fromSec: -1, toSec: -1, atSec: 10 }))
assert.equal(r.data.removed, 3)
assert.equal(r.data.verified, true)

// ---- speed ramp through Time Remapping
h = build()
r = h.call('nimbusKeyframesRemap', { trackIndex: 0, clipIndex: 0, pointsJson: JSON.stringify([{ time: 10, speed: 100 }, { time: 14, speed: 100 }, { time: 15, speed: 25 }, { time: 19.96, speed: 25 }]), interp: 'bezier', timeBase: 'media' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.available, true)
assert.equal(r.data.verified, true)
assert.deepEqual(h.remap.properties[0].keys.map(k => k.v), [100, 100, 25, 25])
assert.equal(r.data.lengthBefore, 10)
r = h.call('nimbusKeyframesRemap', { trackIndex: 0, clipIndex: 0, pointsJson: JSON.stringify([{ time: 10, speed: 100 }, { time: 12, speed: 0 }]), interp: '', timeBase: 'media' })
assert.equal(r.success, false)
assert.match(r.error, /above 0/)
r = h.call('nimbusKeyframesRemap', { trackIndex: 0, clipIndex: 0, pointsJson: JSON.stringify([{ time: 10, speed: 100 }]), interp: '', timeBase: 'media' })
assert.match(r.error, /at least two/)
h = build({ noRemap: true })
r = h.call('nimbusKeyframesRemap', { trackIndex: 0, clipIndex: 0, pointsJson: JSON.stringify([{ time: 10, speed: 100 }, { time: 12, speed: 50 }]), interp: '', timeBase: 'media' })
assert.equal(r.success, true)
assert.equal(r.data.available, false)
// clearing the ramp puts speed back to 100
h = build()
h.call('nimbusKeyframesRemap', { trackIndex: 0, clipIndex: 0, pointsJson: JSON.stringify([{ time: 10, speed: 50 }, { time: 15, speed: 400 }]), interp: '', timeBase: 'media' })
r = h.call('nimbusKeyframesClear', keys({ prop: 'speed', fromSec: -1, toSec: -1, atSec: -1 }))
assert.equal(r.data.removed, 2)
assert.equal(h.remap.properties[0].value, 100)
assert.equal(h.remap.properties[0].varying, false)

// ---- motion blur: adds Transform, unticks "use composition's shutter angle", sets and reads back the angle
h = build()
r = h.call('nimbusKeyframesShutter', { trackIndex: 0, clipIndex: 0, angle: 180 })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.createdTransform, true)
assert.equal(r.data.verified, true)
assert.equal(r.data.angle, 180)
assert.equal(r.data.animatedOnTransform, false)
const tr = h.clip.components[3]
assert.equal(tr.properties[3].value, false)
r = h.call('nimbusKeyframesShutter', { trackIndex: 0, clipIndex: 0, angle: 0 })    // second call reuses Transform
assert.equal(r.data.createdTransform, false)
assert.equal(tr.properties[4].value, 0)
r = h.call('nimbusKeyframesShutter', { trackIndex: 0, clipIndex: 0, angle: 400 })
assert.equal(r.success, false)
h = build({ noEffectApi: true })
r = h.call('nimbusKeyframesShutter', { trackIndex: 0, clipIndex: 0, angle: 180 })
assert.equal(r.success, false)
assert.match(r.error, /Transform/)
// animating on Transform creates it first, so shutter angle can blur the move
h = build()
r = h.call('nimbusKeyframesSet', keys({ prop: 'transform scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 120 }]), interp: 'bezier', timeBase: 'media' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.component, 'Transform')
r = h.call('nimbusKeyframesShutter', { trackIndex: 0, clipIndex: 0, angle: 180 })
assert.equal(r.data.animatedOnTransform, true)

// ---- bad clip addresses
r = h.call('nimbusKeyframesInspect', keys({ prop: '', clipIndex: 5 }))
assert.equal(r.success, false)
assert.match(r.error, /Clip 6/)
h.ctx.app.project.activeSequence = null
assert.equal(h.call('nimbusKeyframesInspect', keys({ prop: '' })).success, false)
console.log('Passed: keyframes (add, interpolation, clear, time remap, shutter angle)')
