// host/nimbus/ducking.jsx against a fake Premiere object model: keyframe write + readback, replace guard, restore, clear.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
function Time() { this.seconds = 0 }
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const db = a => 20 * Math.log10(a)
const amp = d => Math.pow(10, d / 20)

// A volume Level parameter with a real keyframe store. opts.failAdd: throw on the Nth addKey; opts.ignoreValues: setValueAtKey does nothing.
function param(flat = 1, keys = [], opts = {}) {
    const p = { flat, store: keys.map(k => ({ t: k[0], v: k[1] })), tv: keys.length > 0, adds: 0 }
    const find = tm => p.store.find(k => Math.abs(k.t - tm.seconds) < 1e-6)
    p.getValue = () => p.flat
    p.setValue = x => { p.flat = x; return true }
    p.isTimeVarying = () => p.tv
    p.setTimeVarying = x => { p.tv = !!x; return 0 }
    p.getKeys = () => p.store.map(k => t(k.t))
    p.getValueAtKey = tm => { const k = find(tm); if (!k) throw new Error('no key'); return k.v }
    p.addKey = tm => { p.adds++; if (opts.failAdd && p.adds === opts.failAdd) throw new Error('boom'); if (!find(tm)) p.store.push({ t: tm.seconds, v: p.flat }); p.store.sort((a, b) => a.t - b.t); return 0 }
    p.setValueAtKey = (tm, v) => { if (!opts.ignoreValues) find(tm).v = v; return 0 }
    p.removeKey = tm => { const i = p.store.findIndex(k => Math.abs(k.t - tm.seconds) < 1e-6); if (i < 0) throw new Error('no key'); p.store.splice(i, 1); return 0 }
    return p
}
const volume = p => ({ displayName: 'Volume', matchName: 'audioGain', properties: Object.assign(coll([p], 'numItems'), { getParamForDisplayName: n => (n === 'Level' ? p : null) }) })
const clip = (name, s, e, inP, p) => ({ name, start: t(s), end: t(e), inPoint: t(inP), disabled: false, components: p ? coll([volume(p)], 'numItems') : coll([], 'numItems') })

const pClean = param(amp(-6)), pKeyed = param(1, [[10, amp(-3)], [11, amp(-3)], [12, 1], [14, amp(-3)]]), pFlaky = param(1, [[5, 0.5], [6, 1]], { failAdd: 3 })
const pIgnore = param(1, [], { ignoreValues: true })
const a1 = { clips: coll([clip('Bed', 0, 60, 10, pClean), clip('Keyed', 60, 120, 0, pKeyed), clip('Flaky', 120, 180, 0, pFlaky), clip('NoVol', 180, 200, 0, null), clip('Ignore', 200, 260, 0, pIgnore)], 'numItems') }
const seq = { audioTracks: coll([{ clips: a1.clips }], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq } }, Time }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const item = (c, name, start, end, keys) => ({ t: 0, c, name, start, end, keys: keys.map(([tt, d]) => ({ t: tt, db: d })) })
const KEYS = [[0, 0], [5, 0], [5.5, -12], [20, -12], [20.5, 0]]
const spec = (items, extra = {}) => JSON.stringify(Object.assign({ timeBase: 'source', tol: 0.017, replace: 'refuse', items }, extra))

// 1. clean clip: keys land at in-point + offset, level = base * dB, read back verified
let r = call('nimbusDuckingApply', { specJson: spec([item(0, 'Bed', 0, 60, KEYS)]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].ok, true, JSON.stringify(r.data))
assert.equal(r.data.results[0].verified, true)
assert.equal(r.data.results[0].keys, 5)
assert.equal(r.data.results[0].baseDb, -6)
assert.deepEqual(pClean.store.map(k => k.t), [10, 15, 15.5, 30, 30.5])
assert.ok(Math.abs(db(pClean.store[2].v) + 18) < 0.01)
assert.ok(Math.abs(db(pClean.store[0].v) + 6) < 0.01)
assert.equal(pClean.tv, true)

// 2. timeline time base
const pTl = param(1); a1.clips[3].components = coll([volume(pTl)], 'numItems')
r = call('nimbusDuckingApply', { specJson: spec([item(3, 'NoVol', 180, 200, [[180, 0], [185, -12]])], { timeBase: 'timeline' }) })
assert.equal(r.data.results[0].verified, true, JSON.stringify(r.data))
assert.deepEqual(pTl.store.map(k => k.t), [180, 185])

// 3. existing keyframes: refused without replace, nothing touched
const before = JSON.stringify(pKeyed.store)
r = call('nimbusDuckingApply', { specJson: spec([item(1, 'Keyed', 60, 120, KEYS)]) })
assert.equal(r.success, true)
assert.equal(r.data.needsReplace.length, 1)
assert.equal(r.data.needsReplace[0].keys, 4)
assert.equal(JSON.stringify(pKeyed.store), before)

// 4. replace: the old highest key (0 dB) is the normal level; old keys gone, only ours remain
r = call('nimbusDuckingApply', { specJson: spec([item(1, 'Keyed', 60, 120, KEYS)], { replace: 'replace' }) })
assert.equal(r.data.results[0].verified, true, JSON.stringify(r.data))
assert.equal(r.data.results[0].existing, 4)
assert.equal(pKeyed.store.length, 5)
assert.ok(Math.abs(db(Math.max(...pKeyed.store.map(k => k.v)))) < 0.01)
assert.ok(Math.abs(db(Math.min(...pKeyed.store.map(k => k.v))) + 12) < 0.01)

// 5. a write that fails halfway puts the old keyframes back
const oldFlaky = JSON.stringify(pFlaky.store)
r = call('nimbusDuckingApply', { specJson: spec([item(2, 'Flaky', 120, 180, KEYS)], { replace: 'replace' }) })
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /keyframe failed/)
assert.equal(r.data.results[0].restored, true)
assert.equal(JSON.stringify(pFlaky.store), oldFlaky)
assert.equal(r.data.verified, false)

// 6. values that do not stick are reported, never claimed
r = call('nimbusDuckingApply', { specJson: spec([item(4, 'Ignore', 200, 260, KEYS)]) })
assert.equal(r.data.results[0].ok, true)
assert.equal(r.data.results[0].verified, false)
assert.match(r.data.results[0].error, /did not read back/)

// 7. guards: wrong name, moved clip, bad track, no Volume
const g = call('nimbusDuckingApply', { specJson: spec([item(0, 'Other', 0, 60, KEYS), item(0, 'Bed', 5, 60, KEYS), { t: 5, c: 0, name: 'x', start: 0, end: 1, keys: [] }]) })
assert.match(g.data.results[0].error, /timeline changed/)
assert.match(g.data.results[1].error, /moved/)
assert.match(g.data.results[2].error, /does not exist/)
a1.clips[3].components = coll([], 'numItems')
const nv = call('nimbusDuckingApply', { specJson: spec([item(3, 'NoVol', 180, 200, KEYS)], { replace: 'replace' }) })
assert.match(nv.data.results[0].error, /no keyframeable Volume/)

// 8. clear: keys removed, flat level back at the highest key, verified
r = call('nimbusDuckingClear', { specJson: JSON.stringify({ tol: 0.017, items: [{ t: 0, c: 0, name: 'Bed', start: 0, end: 60 }, { t: 0, c: 3, name: 'NoVol', start: 180, end: 200 }] }) })
assert.equal(r.data.results[0].ok, true, JSON.stringify(r.data))
assert.equal(r.data.results[0].verified, true)
assert.equal(r.data.results[0].removed, 5)
assert.equal(pClean.store.length, 0)
assert.equal(pClean.tv, false)
assert.ok(Math.abs(db(pClean.flat) + 6) < 0.01)
assert.equal(r.data.results[1].ok, false)

// clearing a clip with no keyframes is a harmless no-op
r = call('nimbusDuckingClear', { specJson: JSON.stringify({ tol: 0.017, items: [{ t: 0, c: 0, name: 'Bed', start: 0, end: 60 }] }) })
assert.equal(r.data.results[0].skipped, 'no keyframes')

// no sequence
ctx.app.project.activeSequence = null
assert.equal(call('nimbusDuckingApply', { specJson: spec([]) }).success, false)
assert.equal(call('nimbusDuckingClear', { specJson: '{}' }).success, false)
console.log('Passed: editing ducking (keyframe write/readback, replace guard, restore, clear)')
