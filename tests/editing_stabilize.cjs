// nimbusStabilize* (host/nimbus/stabilize.jsx) against a fake Premiere object model with a QE DOM.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

const param = (v, opts = {}) => { const p = { v, getValue: () => p.v, setValue: x => { if (!opts.stuck) p.v = x } }; return p }
const warp = () => {
    const props = { Smoothness: param(50), Result: param(1), Method: param(4), Framing: param(2) }
    const c = { displayName: 'Warp Stabilizer', properties: { getParamForDisplayName: n => props[n] || null }, remove() { c.removed = true; c.owner.components.splice(c.owner.components.indexOf(c), 1) } }
    c.props = props
    return c
}
const mkclip = (name, s, e, item) => {
    const c = { name, start: t(s), end: t(e), projectItem: item, components: coll([{ displayName: 'Motion' }, { displayName: 'Opacity' }], 'numItems') }
    return c
}
const media = { getMediaPath: () => 'D:/a.mov', isSequence: () => false }
const nest = { getMediaPath: () => '', isSequence: () => true }
const still = { getMediaPath: () => 'D:/a.png', isSequence: () => false }
const clips = [mkclip('A', 0, 5, media), mkclip('B', 5, 9, nest), mkclip('C', 9, 12, still), mkclip('D', 12, 15, media)]
let refuseAdd = false
const seq = {
    videoTracks: coll([{ clips: coll(clips, 'numItems') }], 'numTracks'),
    audioTracks: coll([], 'numTracks'),
}
const qeItems = clips.map(c => ({ start: c.start, addVideoEffect(e) { if (refuseAdd) throw new Error('nope'); const w = warp(); w.owner = c; c.components.push(w) } }))
const ctx = {
    app: { project: { activeSequence: seq }, enableQE() {} },
    qe: { project: { getActiveSequence: () => ({ getVideoTrackAt: i => ({ numItems: qeItems.length, getItemAt: j => qeItems[j] }) }), getVideoEffectByName: n => (n === 'Warp Stabilizer' ? { name: n } : null) } },
}
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const refs = (...ix) => JSON.stringify(ix.map(i => ({ track: 0, index: i })))

// apply: adds, sets, reads back; nested and still image are refused with a reason
let r = call('nimbusStabilizeApply', { clipsJson: refs(0, 1, 2), smoothness: 30, result: 2, method: 3, framing: 4 })
assert.equal(r.success, true, JSON.stringify(r))
let [a, b, c] = r.data.clips
assert.equal(a.applied, true); assert.equal(a.added, true); assert.equal(a.verified, true)
assert.equal(a.state.smoothness, 30); assert.equal(a.state.method, 3); assert.equal(a.state.framing, 4); assert.equal(a.state.result, 2)
assert.equal(b.applied, false); assert.match(b.error, /nested/)
assert.equal(c.applied, false); assert.match(c.error, /still image/)
assert.equal(clips[1].components.length, 2)

// existing effect is retuned, not added twice
r = call('nimbusStabilizeApply', { clipsJson: refs(0), smoothness: 80 })
assert.equal(r.data.clips[0].added, false)
assert.equal(clips[0].components.length, 3)
assert.equal(r.data.clips[0].state.smoothness, 80)

// onlyExisting on a clip without it is an error row, nothing added
r = call('nimbusStabilizeApply', { clipsJson: refs(3), smoothness: 10, onlyExisting: true })
assert.equal(r.data.clips[0].applied, false); assert.equal(clips[3].components.length, 2)

// a setting that does not stick is reported as not verified
clips[0].components[2].props.Method = param(4, { stuck: true })
r = call('nimbusStabilizeApply', { clipsJson: refs(0), method: 2 })
assert.equal(r.data.clips[0].applied, true); assert.equal(r.data.clips[0].verified, false)
assert.match(r.data.clips[0].problems[0], /Method did not stick/)

// Premiere refusing the add is an error row, not a crash
refuseAdd = true
r = call('nimbusStabilizeApply', { clipsJson: refs(3) })
assert.equal(r.data.clips[0].applied, false); assert.match(r.data.clips[0].error, /could not add/)
refuseAdd = false

// status: analysing shows up through the effect name
clips[0].components[2].displayName = 'Warp Stabilizer (Analyzing in background)'
r = call('nimbusStabilizeStatus', { clipsJson: refs(0, 1) })
assert.equal(r.data.clips[0].hasEffect, true); assert.equal(r.data.clips[0].state.analysis, 'running')
assert.equal(r.data.clips[1].hasEffect, false)
clips[0].components[2].displayName = 'Warp Stabilizer'
assert.equal(call('nimbusStabilizeStatus', { clipsJson: refs(0) }).data.clips[0].state.analysis, 'idle')

// remove: gone and confirmed; second time says it had none
r = call('nimbusStabilizeRemove', { clipsJson: refs(0, 3) })
assert.equal(r.data.clips[0].removed, true); assert.equal(r.data.clips[0].hadEffect, true)
assert.equal(r.data.clips[1].removed, false); assert.equal(r.data.clips[1].hadEffect, false)
assert.equal(clips[0].components.length, 2)

// bad input
assert.equal(call('nimbusStabilizeApply', { clipsJson: '[]' }).success, false)
assert.equal(call('nimbusStabilizeApply', { clipsJson: 'nope' }).success, false)
ctx.app.project.activeSequence = null
assert.equal(call('nimbusStabilizeApply', { clipsJson: refs(0) }).data.clips[0].error, 'clip not found')
console.log('Passed: stabilize (apply, settings, status, remove)')
