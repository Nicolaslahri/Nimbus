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
    p.setTimeVarying = b => { if (b && !p.varying) p.tvFirst = true; p.varying = b; if (!b) { p.keys = []; p.tvFirst = false } }
    p.getKeys = () => p.keys.map(k => t(k.s))
    p.addKey = tm => {
        if (opts.loseOnTvFirst && p.tvFirst) return                     // keyframing switched on first: the key is silently dropped
        if (opts.maxParamTime !== undefined && tm.seconds > opts.maxParamTime) return   // only clip-relative times are accepted
        if (!p.keys.some(k => Math.abs(k.s - tm.seconds) < 1e-6)) p.keys.push({ s: tm.seconds, v: p.value, i: 0 })
        if (opts.loseOnTvFirst) p.varying = true
    }
    p.removeKey = tm => { p.keys = p.keys.filter(k => Math.abs(k.s - tm.seconds) > 1e-6) }
    p.setValueAtKey = (tm, v) => { const k = p.keys.find(k => Math.abs(k.s - tm.seconds) < 1e-6); if (!k) throw new Error('no key'); k.v = v; p.value = v }
    p.getValueAtKey = tm => { const k = p.keys.find(k => Math.abs(k.s - tm.seconds) < 1e-6); if (!k) throw new Error('no key'); return k.v }
    p.setInterpolationTypeAtKey = (tm, code) => {
        if (opts.refuseInterp) throw new Error('nope')
        if (opts.strictCodes && [0, 4, 5, 6].indexOf(code) < 0) throw new Error('obsolete or unknown interpolation code ' + code)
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
    const inP = opts.inPoint === undefined ? 5 : opts.inPoint
    const clip = { name: 'A', start: t(10), end: t(20), inPoint: t(inP), outPoint: t(inP + 10), components: coll(clipComps, 'numItems') }
    const seq = { timebase: String(T / 25), getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
        videoTracks: coll([{ clips: coll([clip], 'numItems') }], 'numTracks'), audioTracks: coll([], 'numTracks') }
    const ctx = { app: { project: { activeSequence: seq } }, Time: function () { this.seconds = 0 } }
    ctx.applyVideoEffect = undefined
    vm.runInNewContext(host(), ctx)
    if (opts.caps) assert.equal(JSON.parse(ctx.nimbusCapsSet(JSON.stringify(opts.caps))).success, true)   // P01's capability table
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
const sorted = ks => ks.slice().sort((a, b) => a.s - b.s)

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
assert.equal(r.success, false)           // unknown modes are an error, never a guess
assert.match(r.error, /Unknown interpolation/)
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [0, 0, 0, 0])   // nothing was touched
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

// ================================================================ P05: codes, call order, time bases, sampled ease

// ---- interpolation code table: documented defaults, never the obsolete 1..3; "time" is 6
h = build({ strictCodes: true })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 120 }]), interp: 'time', timeBase: 'media' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [6, 6])
assert.equal(r.data.verified, true)
for (const [mode, code] of [['linear', 0], ['hold', 4], ['bezier', 5], ['time', 6]]) {
    r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode, side: 'both', fromSec: -1, toSec: -1 }))
    assert.equal(r.success, true, mode + JSON.stringify(r))
    assert.equal(r.data.code, code)
    assert.deepEqual(scaleOf(h).keys.map(k => k.i), [code, code])
}
// the old guesses are errors now: "auto_bezier", "continuous_bezier", "ease"
for (const m of ['auto_bezier', 'continuous_bezier', 'ease', 'Time2', '']) {
    r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: m, side: 'both', fromSec: -1, toSec: -1 }))
    assert.equal(r.success, false, m)
}
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 12, value: 100 }]), interp: 'ease', timeBase: 'media' }))
assert.equal(r.success, false)
assert.equal(scaleOf(h).keys.length, 2)      // refused before touching anything
// a capability table can move the codes, but never onto an obsolete one
h = build({ strictCodes: true, caps: { interp_codes: { linear: 0, hold: 4, bezier: 2, time: 7 } } })
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 120 }]), interp: 'bezier', timeBase: 'media' }))
assert.deepEqual(scaleOf(h).keys.map(k => k.i), [5, 5])      // 2 is obsolete: default kept
r = h.call('nimbusKeyframesInterp', keys({ prop: 'scale', mode: 'time', side: 'both', fromSec: -1, toSec: -1 }))
assert.equal(r.data.code, 7)                                  // a sane override is used

// ---- call order: setTimeVarying first loses the keys on this Premiere; add-first works and is reported
h = build({ loseOnTvFirst: true })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 110 }, { time: 19.96, value: 120 }]), interp: 'linear', timeBase: 'media' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true, JSON.stringify(r.data.tried))
assert.equal(r.data.order, 'add_first')
assert.equal(r.data.tried[0].order, 'tv_first')
assert.ok(r.data.tried[0].missing > 0)
assert.deepEqual(scaleOf(h).keys.map(k => k.v), [100, 110, 120])
assert.equal(r.data.added, 3)
assert.ok(r.data.ops > 1 + 3 + 3, 'a retried write counts every call it made: ' + r.data.ops)
// writing over keys that already exist adds no key and does not throw
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 15, value: 111 }]), interp: '', timeBase: 'media' }))
assert.equal(r.data.verified, true, JSON.stringify(r))
assert.equal(scaleOf(h).keys.length, 3)
// the capability can say add-first is the known-good order: tried first, no failed attempt
h = build({ loseOnTvFirst: true, caps: { time_varying_first: false } })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 110 }]), interp: '', timeBase: 'media' }))
assert.equal(r.data.order, 'add_first')
assert.equal(r.data.tried.length, 1)
// a normal Premiere: tv_first is tried first and works
h = build()
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 110 }]), interp: '', timeBase: 'media' }))
assert.equal(r.data.order, 'tv_first')
assert.equal(r.data.tried.length, 1)
assert.equal(r.data.ops, 5)                                   // setTimeVarying + 2 addKey + 2 setValueAtKey: what undo has to step back over
// no order works: honest failure, no keys left behind
h = build({ loseOnTvFirst: true, maxParamTime: 1 })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 110 }]), interp: '', timeBase: 'media' }))
assert.equal(r.success, true)
assert.equal(r.data.verified, false)
assert.ok(r.data.failed.length > 0)

// ---- generated media: adjustment layer / title with a one-hour in-point. Sequence time goes through the in-point.
h = build({ inPoint: 3600 })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 130 }]), interp: 'linear', timeBase: 'media' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(r.data.timeBase, 'media')
assert.deepEqual(scaleOf(h).keys.map(k => k.s), [3600, 3605])
assert.deepEqual(r.data.keys.map(k => k.time), [10, 15])        // reported back in sequence seconds
// this build only takes clip-relative times for generated media: the second time base is found and reported
h = build({ inPoint: 3600, maxParamTime: 100 })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 130 }]), interp: 'linear', timeBase: 'media' }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true, JSON.stringify(r.data.tried))
assert.equal(r.data.timeBase, 'clip')
assert.deepEqual(scaleOf(h).keys.map(k => k.s), [0, 5])
assert.deepEqual(r.data.keys.map(k => k.time), [10, 15])
// later calls find the keys again whichever base they are in
r = h.call('nimbusKeyframesInspect', keys({ prop: 'scale' }))
assert.deepEqual(r.data.keys.map(k => k.time), [10, 15])
r = h.call('nimbusKeyframesEase', keys({ prop: 'scale', style: 'in_out', fromSec: -1, toSec: -1 }))
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true, JSON.stringify(r.data))
assert.equal(r.data.timeBase, 'clip')
assert.ok(scaleOf(h).keys.every(k => k.s >= 0 && k.s <= 5 + 1e-9))
// ease on the one-hour clip in media time
h = build({ inPoint: 3600 })
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 130 }]), interp: 'linear', timeBase: 'media' }))
r = h.call('nimbusKeyframesEase', keys({ prop: 'scale', style: 'in_out', fromSec: -1, toSec: -1 }))
assert.equal(r.data.verified, true)
assert.ok(scaleOf(h).keys.length > 4 && scaleOf(h).keys.every(k => k.s >= 3600 && k.s <= 3605 + 1e-9))

// ---- sampled ease: true curve, monotonic, exact ends, whole frames, at most 16 keys
function easeRun(style, from, to, a = 10, b = 15) {
    const hh = build({ strictCodes: true })
    hh.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: a, value: from }, { time: b, value: to }]), interp: 'bezier', timeBase: 'media' }))
    const rr = hh.call('nimbusKeyframesEase', keys({ prop: 'scale', style, fromSec: -1, toSec: -1 }))
    return { hh, rr, ks: sorted(scaleOf(hh).keys) }
}
for (const style of ['in', 'out', 'in_out', 'smooth', 'ease', 'easy ease']) {
    for (const [from, to] of [[100, 130], [130, 100], [0, 1]]) {
        const { rr, ks } = easeRun(style, from, to)
        assert.equal(rr.success, true, style + JSON.stringify(rr))
        assert.equal(rr.data.verified, true, style + JSON.stringify(rr.data))
        assert.ok(ks.length > 2 && ks.length <= 16, style + ' keys ' + ks.length)
        assert.equal(ks[0].v, from)                       // first and last exact
        assert.equal(ks[ks.length - 1].v, to)
        assert.ok(Math.abs(ks[0].s - 5) < 1e-9 && Math.abs(ks[ks.length - 1].s - 10) < 1e-9)
        const sign = Math.sign(to - from)
        for (let i = 1; i < ks.length; i++) {
            assert.ok(sign * (ks[i].v - ks[i - 1].v) > 0, `${style}: not monotonic at ${i}`)
            assert.ok(ks[i].s > ks[i - 1].s)
            // whole frames at 25 fps (seconds into the clip, clip start 10 - in-point 5 offsets are whole seconds)
            assert.ok(Math.abs(ks[i].s * 25 - Math.round(ks[i].s * 25)) < 1e-6, 'frame grid ' + ks[i].s)
        }
        assert.ok(ks.every(k => k.i === 0), 'every key linear')
    }
}
// shape: in is slower than linear early, out is faster early, in_out is symmetric, smooth is gentler than in_out at the ends
const mid = (style) => { const { ks } = easeRun(style, 0, 100); return ks[Math.floor(ks.length / 2) - 1].v }
const early = (style) => easeRun(style, 0, 100).ks[1].v
assert.ok(early('in') < early('out'))
assert.ok(early('in') < 10 && early('out') > 10)
const io = easeRun('in_out', 0, 100).ks
assert.ok(Math.abs((io[1].v - 0) - (100 - io[io.length - 2].v)) < 1e-6)       // symmetric
{
    const sm = easeRun('smooth', 0, 100).ks, peak = ks => Math.max.apply(null, ks.slice(1).map((k, i) => (k.v - ks[i].v) / (k.s - ks[i].s)))
    assert.ok(sm[1].v > io[1].v)                          // sine leaves the start sooner than the cubic ...
    assert.ok(peak(sm) < peak(io))                        // ... and never runs as fast: the softer ease
}
assert.ok(Math.abs(mid('in_out') - 50) < 12)
// a short move: fewer frames than keys, still whole frames and monotonic
{
    const { rr, ks } = easeRun('in_out', 100, 120, 10, 10.2)                   // 5 frames
    assert.equal(rr.success, true)
    assert.equal(ks.length, 6)
    assert.ok(ks.every((k, i) => i === 0 || k.v > ks[i - 1].v))
}
{
    const { rr, ks } = easeRun('in_out', 100, 120, 10, 10.04)                  // 1 frame: nothing to sample
    assert.equal(rr.success, true)
    assert.equal(ks.length, 2)
    assert.equal(rr.data.added, 0)
}
// vectors (position) ease component-wise; both ends exact
h = build()
h.call('nimbusKeyframesSet', keys({ prop: 'position', keysJson: JSON.stringify([{ time: 10, value: [0.2, 0.8] }, { time: 15, value: [0.6, 0.4] }]), interp: 'bezier', timeBase: 'media' }))
r = h.call('nimbusKeyframesEase', keys({ prop: 'position', style: 'out', fromSec: -1, toSec: -1 }))
assert.equal(r.success, true, JSON.stringify(r))
{
    const ks = sorted(h.motion.properties[0].keys)
    assert.deepEqual(Array.from(ks[0].v), [0.2, 0.8])
    assert.deepEqual(Array.from(ks[ks.length - 1].v), [0.6, 0.4])
    for (let i = 1; i < ks.length; i++) assert.ok(ks[i].v[0] > ks[i - 1].v[0] && ks[i].v[1] < ks[i - 1].v[1])
}
// a flat move and a non-numeric property are skipped, said so, and nothing is added
h = build()
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 100 }]), interp: '', timeBase: 'media' }))
r = h.call('nimbusKeyframesEase', keys({ prop: 'scale', style: 'in_out', fromSec: -1, toSec: -1 }))
assert.equal(r.data.added, 0)
assert.equal(r.data.properties[0].skipped, 'values do not change')
r = h.call('nimbusKeyframesEase', keys({ prop: 'scale', style: 'wobble', fromSec: -1, toSec: -1 }))
assert.equal(r.success, false)
assert.match(r.error, /Unknown ease/)
// range limits: only the move inside the range is sampled
h = build()
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 12, value: 110 }, { time: 15, value: 120 }, { time: 19, value: 150 }]), interp: 'linear', timeBase: 'media' }))
r = h.call('nimbusKeyframesEase', keys({ prop: 'scale', style: 'out', fromSec: 12, toSec: 15 }))
assert.equal(r.data.properties[0].segments, 1)
{
    const ks = sorted(scaleOf(h).keys)
    assert.equal(ks.filter(k => k.s < 7 + 1e-9).length, 2)        // the first move untouched (10 -> 12)
    assert.equal(ks.filter(k => k.s > 10 + 1e-9).length, 1)       // and the last (15 -> 19): one key
    assert.ok(ks.length > 5)
}
// no keys at all: nothing to ease
h = build()
r = h.call('nimbusKeyframesEase', keys({ prop: 'all', style: 'in_out', fromSec: -1, toSec: -1 }))
assert.equal(r.success, false)

// ---- Interp/Clear/Inspect keep working after Ease wrote many keys
h = build()
h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 130 }]), interp: 'linear', timeBase: 'media' }))
h.call('nimbusKeyframesEase', keys({ prop: 'scale', style: 'smooth', fromSec: -1, toSec: -1 }))
r = h.call('nimbusKeyframesClear', keys({ prop: 'scale', fromSec: -1, toSec: -1, atSec: 15 }))
assert.equal(r.data.verified, true)
assert.equal(scaleOf(h).varying, false)
assert.equal(scaleOf(h).value, 130)

// ---- read-back is not proof unless the capability table says so
h = build()
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 130 }]), interp: 'linear', timeBase: 'media' }))
assert.equal(r.data.verified, true)
assert.equal(r.data.readbackProof, null)
h = build({ caps: { keys_readback: true } })
r = h.call('nimbusKeyframesSet', keys({ prop: 'scale', keysJson: JSON.stringify([{ time: 10, value: 100 }, { time: 15, value: 130 }]), interp: 'linear', timeBase: 'media' }))
assert.equal(r.data.readbackProof, true)

// ---- speed ramp goes through the same writer
h = build({ loseOnTvFirst: true })
r = h.call('nimbusKeyframesRemap', { trackIndex: 0, clipIndex: 0, pointsJson: JSON.stringify([{ time: 10, speed: 100 }, { time: 15, speed: 25 }]), interp: 'bezier', timeBase: 'media' })
assert.equal(r.data.verified, true, JSON.stringify(r.data))
assert.equal(r.data.order, 'add_first')

console.log('Passed: keyframes (add, interpolation, clear, time remap, shutter angle, codes, call order, time bases, sampled ease)')
