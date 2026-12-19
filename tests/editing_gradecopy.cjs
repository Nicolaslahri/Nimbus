// nimbusGradecopy* (host/nimbus/gradecopy.jsx) against a fake Premiere object model with Lumetri components.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

function param(name, value, opts = {}) {
    const p = { displayName: name, value, keys: opts.keys || [], stubborn: !!opts.stubborn,
        getValue() { return this.value }, setValue(v) { if (!this.stubborn) this.value = v },
        getKeys() { return this.keys.map(k => t(k.t)) },
        getValueAtKey(tm) { return this.keys.find(k => k.t === tm.seconds).v },
        isTimeVarying() { return this.keys.length > 0 }, setTimeVarying(on) { if (!on) this.keys = [] },
        addKey(tm) { this.keys.push({ t: tm.seconds, v: 0 }) },
        setValueAtKey(tm, v) { this.keys.find(k => k.t === tm.seconds).v = v } }
    if (Array.isArray(value)) { p.getColorValue = () => value; p.setColorValue = (a, r, g, b) => { if (!p.stubborn) p.value = [a, r, g, b] } }
    return p
}
function lumetri(over = {}) {
    const ps = [param('Exposure', over.exposure ?? 0), param('Contrast', 0), param('Tint', 0), param('Tint', 0),
        param('Shadow Color', [1, 0.5, 0.5, 0.5]), param('Vibrance', 0, { stubborn: !!over.stubborn }),
        param('Pan', 0, { keys: over.keys || [] })]
    let enabled = true
    return { displayName: 'Lumetri Color', matchName: 'AE.ADBE Lumetri', properties: coll(ps, 'numItems'),
        getEnabled: () => enabled, setEnabled: v => { if (!over.noToggle) enabled = !!v }, remove() { this.gone = true } }
}
function clip(name, s, e, comps) {
    const c = { name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), components: coll(comps, 'numItems') }
    c.comps = comps
    return c
}
function removeGone(c) { for (let i = c.comps.length - 1; i >= 0; i--) if (c.comps[i].gone) c.comps.splice(i, 1) }

const a = clip('A', 0, 5, [{ displayName: 'Motion' }, lumetri({ exposure: 1.5, keys: [{ t: 1, v: 3 }, { t: 2, v: 4 }] })])
a.comps[1].properties[1].value = 25
a.comps[1].properties[5].value = 0.7
a.comps[1].properties[4].value = [1, 0.1, 0.2, 0.3]
const b = clip('B', 5, 9, [{ displayName: 'Motion' }])                    // no Lumetri yet
const c = clip('C', 9, 12, [{ displayName: 'Motion' }, lumetri({ exposure: -2 })])
const d = clip('D', 12, 14, [{ displayName: 'Motion' }, lumetri({ stubborn: true })])
const e = clip('E', 14, 16, [{ displayName: 'Motion' }, lumetri({ noToggle: true })])
const clips = [a, b, c, d, e]
// comps.remove: patch so removing detaches the component
clips.forEach(cl => cl.comps.forEach(k => { const orig = k.remove; k.remove = function () { this.gone = true; removeGone(cl) } }))
const qeAdds = []
const qe = { project: { getActiveSequence: () => ({ getVideoTrackAt: () => ({ numItems: clips.length,
        getItemAt: i => ({ start: { secs: clips[i].start.seconds }, addVideoEffect: fx => { qeAdds.push(clips[i].name); const l = lumetri(); l.remove = function () { this.gone = true; removeGone(clips[i]) }; clips[i].comps.push(l) } }) }) }),
    getVideoEffectByName: n => n === 'Lumetri Color' ? { name: n } : null } }
const seq = { name: 'S', videoTracks: coll([{ clips: coll(clips, 'numItems'), name: 'V1' }], 'numTracks'), audioTracks: coll([], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, qe, Time: function () { this.seconds = 0 } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const ref = (i) => ({ t: 0, c: i, name: clips[i].name, start: clips[i].start.seconds })

// ---- read
let r = call('nimbusGradecopyRead', { clipsJson: JSON.stringify([ref(0), ref(1)]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].hasLumetri, true)
assert.equal(r.data.results[0].params.length, 7)
assert.equal(r.data.results[0].params[0].v, 1.5)
assert.equal(r.data.results[0].params[6].k, 2)
assert.equal(r.data.results[1].hasLumetri, false)
r = call('nimbusGradecopyRead', { clipsJson: JSON.stringify([ref(0)]), brief: true })
assert.equal(r.data.results[0].params, undefined)
assert.equal(r.data.results[0].count, 7)
// stale clip is refused
r = call('nimbusGradecopyRead', { clipsJson: JSON.stringify([{ t: 0, c: 0, name: 'WRONG', start: 0 }]) })
assert.equal(r.data.results[0].ok, false)

// ---- apply: B gets Lumetri added, C replaced, D has a stubborn param, E fine
r = call('nimbusGradecopyApply', { srcJson: JSON.stringify(ref(0)), destsJson: JSON.stringify([ref(1), ref(2), ref(3), ref(0)]), optsJson: '{"keyframes":true}' })
assert.equal(r.success, true, JSON.stringify(r))
const rows = r.data.results
assert.equal(rows[0].ok, true); assert.equal(rows[0].added, true); assert.deepEqual(qeAdds, ['B'])
assert.equal(rows[0].failed.length, 0)
assert.equal(rows[0].verified, 7)
assert.equal(b.comps[1].properties[0].value, 1.5)
assert.equal(b.comps[1].properties[1].value, 25)
assert.equal(JSON.stringify(b.comps[1].properties[4].value), "[1,0.1,0.2,0.3]")
assert.equal(b.comps[1].properties[6].keys.length, 2)                      // keyframes copied
assert.equal(c.comps[1].properties[0].value, 1.5)                          // replaced the old -2
assert.equal(rows[2].ok, true); assert.equal(JSON.stringify(rows[2].failed), JSON.stringify(["Vibrance"]))  // stubborn param reported, not claimed
assert.equal(rows[3].ok, false)                                            // source itself refused

// ---- reset
r = call('nimbusGradecopyReset', { clipsJson: JSON.stringify([ref(2), ref(4)]) })
assert.equal(r.data.results[0].ok, true); assert.equal(r.data.results[0].removed, 1)
assert.equal(c.comps.length, 1)
assert.equal(e.comps.length, 1)

// ---- bypass (a Lumetri with a working toggle, one without)
const f = lumetri({ noToggle: true }); b.comps[1].noToggle = true
r = call('nimbusGradecopyBypass', { clipsJson: JSON.stringify([ref(0), ref(1)]), enabled: false })
assert.equal(r.data.results[0].ok, true); assert.equal(a.comps[1].getEnabled(), false)
assert.equal(r.data.results[1].ok, true)     // b's fake still toggles (noToggle flag is only read at creation)
r = call('nimbusGradecopyBypass', { clipsJson: JSON.stringify([ref(2)]), enabled: true })
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /no Lumetri/)
// disabled-state readback reported in read
r = call('nimbusGradecopyRead', { clipsJson: JSON.stringify([ref(0)]), brief: true })
assert.equal(r.data.results[0].enabled, false)
// a Premiere that cannot toggle says so instead of claiming success
const g = clip('G', 16, 18, [{ displayName: 'Motion' }, { displayName: 'Lumetri Color', matchName: 'AE.ADBE Lumetri', properties: coll([], 'numItems') }])
clips.push(g)
r = call('nimbusGradecopyBypass', { clipsJson: JSON.stringify([{ t: 0, c: 5, name: 'G', start: 16 }]), enabled: false })
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /does not allow toggling/)
console.log('Passed: gradecopy (read, apply with add/verify/keyframes, reset, bypass)')
