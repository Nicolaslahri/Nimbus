// host/nimbus/fades.jsx against a fake Premiere object model: keyframe fades, re-fades, removal, transitions.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 25

// ---- a component parameter that behaves like Premiere's: keys in a time domain, linear interpolation
function Param(initial) {
    const p = { value: initial, varying: false, keys: [] }
    p.isTimeVarying = () => p.varying
    p.setTimeVarying = v => { p.varying = !!v; if (!v) p.keys = [] }
    p.getValue = () => p.value
    p.setValue = v => { p.value = v }
    p.addKey = t => { if (!p.keys.some(k => Math.abs(k.t - t.seconds) < 1e-9)) p.keys.push({ t: t.seconds, v: p.value }); p.keys.sort((a, b) => a.t - b.t) }
    p.setValueAtKey = (t, v) => { const k = p.keys.find(k => Math.abs(k.t - t.seconds) < 1e-9); if (!k) throw new Error('no key'); k.v = v }
    p.getKeys = () => p.keys.map(k => ({ seconds: k.t }))
    p.getValueAtKey = t => p.keys.find(k => Math.abs(k.t - t.seconds) < 1e-9).v
    p.removeKey = t => { p.keys = p.keys.filter(k => Math.abs(k.t - t.seconds) > 1e-9) }
    p.getValueAtTime = t => {
        const s = t.seconds, ks = p.keys
        if (!ks.length) return p.value
        if (s <= ks[0].t) return ks[0].v
        if (s >= ks[ks.length - 1].t) return ks[ks.length - 1].v
        for (let i = 0; i < ks.length - 1; i++) if (s >= ks[i].t && s <= ks[i + 1].t) return ks[i].v + (ks[i + 1].v - ks[i].v) * (s - ks[i].t) / (ks[i + 1].t - ks[i].t)
    }
    return p
}
const comp = (displayName, matchName, paramName, param) => ({ displayName, matchName,
    properties: { numItems: 1, 0: param, getParamForDisplayName: n => n === paramName ? param : null } })
const t = s => ({ seconds: s, ticks: String(s * T) })
function clip(name, s, e, inPoint, kind, level) {
    const param = Param(level)
    const c = { name, start: t(s), end: t(e), inPoint: t(inPoint), outPoint: t(inPoint + e - s), param,
        components: { numItems: 2, 0: comp('Motion', 'AE.ADBE Motion', 'Scale', Param(100)),
            1: kind === 'audio' ? comp('Volume', 'audioGain', 'Level', param) : comp('Opacity', 'AE.ADBE Opacity', 'Opacity', param) } }
    c.components[1] = kind === 'audio' ? comp('Volume', 'audioGain', 'Level', param) : comp('Opacity', 'AE.ADBE Opacity', 'Opacity', param)
    return c
}
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const transitions = [], atransitions = []
const mkTrack = (clips, tr) => ({ clips: coll(clips, 'numItems'), transitions: coll(tr, 'numItems') })

const v1 = [clip('A', 0, 10, 4, 'video', 100), clip('B', 10, 20, 0, 'video', 100)]
const a1 = [clip('A', 0, 10, 4, 'audio', 0.5)]
const seq = { name: 'S', timebase: String(T / FPS), end: String(20 * T),
    getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
    videoTracks: coll([mkTrack(v1, transitions)], 'numTracks'), audioTracks: coll([mkTrack(a1, atransitions)], 'numTracks') }

// QE: adding a transition appends to the DOM track's transitions, like Premiere does
const qeClips = { video: v1, audio: a1 }
// QE lists an empty item first, so QE indexes are the DOM index + 1: the skill must match by start time, not index
const qeTrack = kind => {
    const mk = c => ({ type: 'Clip', name: c.name, start: { secs: c.start.seconds }, addTransition: (tr, toStart, dur) => {
        const secs = Math.floor(Number(dur.split('.')[0])) + Number(dur.split('.')[1]) / FPS
        const edge = toStart ? c.start.seconds : c.end.seconds
        ;(kind === 'audio' ? atransitions : transitions).push({ name: tr.name, displayName: tr.name, nodeId: 'n' + kind + (kind === 'audio' ? atransitions : transitions).length,
            start: t(toStart ? edge : edge - secs), end: t(toStart ? edge + secs : edge) })
    } })
    const items = [{ type: 'Empty', name: '', start: { secs: -1 } }].concat(qeClips[kind].map(mk))
    return { numItems: items.length, getItemAt: i => items[i] }
}
const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, Time: function () { this.seconds = 0 },
    qe: { project: { getActiveSequence: () => ({ getVideoTrackAt: () => qeTrack('video'), getAudioTrackAt: () => qeTrack('audio') }),
        getVideoTransitionByName: n => (n === 'Dip to Black' || n === 'Cross Dissolve') ? { name: n } : null,
        getAudioTransitionByName: n => n === 'Constant Power' ? { name: n } : null } } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const apply = (items, extra = {}) => call('nimbusFadesApply', { specJson: JSON.stringify(Object.assign({ timeBase: 'source', tol: 0.02, items }, extra)) })
const near = (a, b, m) => assert.ok(Math.abs(a - b) < 1e-6, (m || '') + ' expected ' + b + ' got ' + a)

const outGroup = (end, d, keys) => ({ edge: 'out', fullAt: end - d, window: [end - d, end], keys })
const inGroup = (start, d) => ({ edge: 'in', fullAt: start + d, window: [start, start + d], keys: [{ t: start, f: 0 }, { t: start + d, f: 1 }] })

// 1. video fade out over 1 s: keys land in source time (in point 4 + offset), full level read from the clip
let r = apply([{ kind: 'video', track: 0, clip: 0, start: 0, end: 10, groups: [outGroup(10, 1, [{ t: 9, f: 1 }, { t: 10, f: 0 }])] }])
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].verified, true, JSON.stringify(r.data.results[0]))
near(v1[0].param.keys[0].t, 13); near(v1[0].param.keys[0].v, 100)
near(v1[0].param.keys[1].t, 14); near(v1[0].param.keys[1].v, 0)

// 2. audio keeps its own level (0.5), fade in + out in one call
r = apply([{ kind: 'audio', track: 0, clip: 0, start: 0, end: 10, groups: [inGroup(0, 2), outGroup(10, 2, [{ t: 8, f: 1 }, { t: 10, f: 0 }])] }])
assert.equal(r.data.results[0].verified, true, JSON.stringify(r.data.results[0]))
const ak = a1[0].param.keys
assert.equal(ak.length, 4)
near(ak[0].v, 0); near(ak[1].v, 0.5); near(ak[2].v, 0.5); near(ak[3].v, 0)
near(ak[1].t, 6); near(ak[2].t, 12)

// 3. fading out again, shorter: the old ramp goes, the level stays the same (not a % of the old ramp)
r = apply([{ kind: 'audio', track: 0, clip: 0, start: 0, end: 10, groups: [outGroup(10, 1, [{ t: 9, f: 1 }, { t: 10, f: 0 }])] }])
assert.equal(r.data.results[0].verified, true)
assert.equal(a1[0].param.keys.length, 4)
near(a1[0].param.keys[2].t, 13); near(a1[0].param.keys[2].v, 0.5); near(a1[0].param.keys[3].v, 0)
// ... and longer than before
r = apply([{ kind: 'audio', track: 0, clip: 0, start: 0, end: 10, groups: [outGroup(10, 3, [{ t: 7, f: 1 }, { t: 10, f: 0 }])] }])
near(a1[0].param.keys[2].t, 11); near(a1[0].param.keys[2].v, 0.5)
assert.equal(a1[0].param.keys.length, 4)

// 4. stale index: the clip moved, nothing is written
const before = JSON.stringify(v1[1].param.keys)
r = apply([{ kind: 'video', track: 0, clip: 1, start: 12, end: 20, groups: [inGroup(12, 1)] }])
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /moved/)
assert.equal(JSON.stringify(v1[1].param.keys), before)
r = apply([{ kind: 'video', track: 3, clip: 0, start: 0, end: 10, groups: [] }])
assert.equal(r.data.results[0].ok, false)

// 5. remove only the fade out; the fade in stays
let rm = call('nimbusFadesRemove', { specJson: JSON.stringify({ timeBase: 'source', tol: 0.02, items: [{ kind: 'audio', track: 0, clip: 0, edges: ['out'] }] }) })
assert.equal(rm.data.results[0].found, 1, JSON.stringify(rm))
assert.equal(rm.data.results[0].verified, true)
assert.equal(a1[0].param.keys.length, 2)
near(a1[0].param.keys[0].v, 0); near(a1[0].param.keys[1].v, 0.5)
// removing the rest leaves a plain static level of 0.5
rm = call('nimbusFadesRemove', { specJson: JSON.stringify({ timeBase: 'source', tol: 0.02, items: [{ kind: 'audio', track: 0, clip: 0 }] }) })
assert.equal(rm.data.results[0].found, 1)
assert.equal(a1[0].param.varying, false)
near(a1[0].param.value, 0.5)
// nothing to remove: reported, not invented
rm = call('nimbusFadesRemove', { specJson: JSON.stringify({ items: [{ kind: 'audio', track: 0, clip: 0 }] }) })
assert.equal(rm.data.results[0].found, 0)
assert.equal(rm.data.results[0].changed, false)

// 6. timeline-time mode, and a user keyframe inside the window is cleared (it would fight the fade)
v1[1].param.setTimeVarying(true); v1[1].param.addKey({ seconds: 18.5 }); v1[1].param.setValueAtKey({ seconds: 18.5 }, 60)
r = apply([{ kind: 'video', track: 0, clip: 1, start: 10, end: 20, groups: [outGroup(20, 2, [{ t: 18, f: 1 }, { t: 20, f: 0 }])] }], { timeBase: 'timeline' })
assert.equal(r.data.results[0].verified, true, JSON.stringify(r.data.results[0]))
assert.equal(v1[1].param.keys.length, 2)
near(v1[1].param.keys[0].t, 18)

// 7. transitions: Dip to Black on a clip's out edge, verified; a second try is skipped, not duplicated
let tr = call('nimbusFadesTransitions', { specJson: JSON.stringify({ items: [{ kind: 'video', track: 0, clip: 0, atEnd: true, transition: 'Dip to Black', seconds: 1 }] }) })
assert.equal(tr.success, true, JSON.stringify(tr))
assert.equal(tr.data.results[0].verified, true, JSON.stringify(tr.data.results[0]))
near(tr.data.results[0].duration, 1)
assert.equal(transitions.length, 1)
tr = call('nimbusFadesTransitions', { specJson: JSON.stringify({ items: [{ kind: 'video', track: 0, clip: 0, atEnd: true, transition: 'Dip to Black', seconds: 1 }] }) })
assert.match(tr.data.results[0].skipped, /already has/)
assert.equal(transitions.length, 1)
tr = call('nimbusFadesTransitions', { specJson: JSON.stringify({ items: [{ kind: 'audio', track: 0, clip: 0, atEnd: false, transition: 'Constant Power', seconds: 0.5 }] }) })
assert.equal(tr.data.results[0].verified, true, JSON.stringify(tr.data.results[0]))
tr = call('nimbusFadesTransitions', { specJson: JSON.stringify({ items: [{ kind: 'video', track: 0, clip: 1, atEnd: true, transition: 'Nope', seconds: 1 }] }) })
assert.equal(tr.data.results[0].ok, false)
assert.match(tr.data.results[0].error, /not installed/)

ctx.app.project.activeSequence = null
assert.equal(apply([]).success, false)
console.log('Passed: editing fades (keyframes, re-fade, remove, transitions)')
