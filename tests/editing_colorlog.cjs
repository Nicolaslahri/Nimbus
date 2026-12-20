// nimbusColorlog* (host/nimbus/colorlog.jsx) against a fake Premiere object model with Lumetri components.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

// Dropdowns ("menu") only take a menu index, path properties only take text, like Premiere: the LUT slots are a hidden
// path property plus a dropdown (host/nimbus/lut.jsx). Layout from the section headers: +1 toggle, +2 path, +4 dropdown.
function param(name, value, opts = {}) {
    return { displayName: name, value, kind: opts.kind || 'num', stubborn: !!opts.stubborn, accept: opts.accept,
        getValue() { return this.value },
        setValue(v) {
            if (this.stubborn) return
            if (this.kind === 'menu' && typeof v !== 'number') return
            if (this.kind === 'path' && typeof v !== 'string') return
            if (this.accept && !this.accept(v)) throw new Error('bad value'); this.value = v } }
}
// Basic Correction (toggle, path, filler, Input LUT, Temperature, Tint), Creative (toggle, path, filler, Look), then a Secondary Temperature.
function lumetri(over = {}) {
    const ps = [param('Basic Correction', 0), param('', 0), param('', over.inputLut ?? '', { kind: 'path', stubborn: over.lutStubborn }), param('', 0),
        param('Input LUT', over.inputLut ? 1 : 0, { kind: 'menu', stubborn: over.lutStubborn }),
        param('Temperature', over.temp ?? 0, { stubborn: over.tempStubborn }), param('Tint', 0),
        param('Creative', 0), param('', 0), param('', over.look ?? '', { kind: 'path' }), param('', 0), param('Look', over.look ? 1 : 0, { kind: 'menu' }),
        param('Temperature', 99)]
    return { displayName: 'Lumetri Color', matchName: 'AE.ADBE Lumetri', properties: coll(ps, 'numItems'), ps }
}
function clip(name, s, e, comps) {
    return { name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), components: coll(comps, 'numItems'), comps }
}
const a = clip('A', 0, 5, [{ displayName: 'Motion' }, lumetri({ temp: 12 })])
const b = clip('B', 5, 9, [{ displayName: 'Motion' }])                       // no Lumetri yet
const c = clip('C', 9, 12, [{ displayName: 'Motion' }, lumetri({ lutStubborn: true, tempStubborn: true })])
const d = clip('D', 12, 14, [{ displayName: 'Motion' }, lumetri({ inputLut: 'Old.cube' })])
const clips = [a, b, c, d]
const qeAdds = []
const qe = { project: { getActiveSequence: () => ({ getVideoTrackAt: () => ({ numItems: clips.length,
        getItemAt: i => ({ start: { secs: clips[i].start.seconds }, addVideoEffect: () => { qeAdds.push(clips[i].name); clips[i].comps.push(lumetri()) } }) }) }),
    getVideoEffectByName: n => n === 'Lumetri Color' ? { name: n } : null } }
const seq = { name: 'S', videoTracks: coll([{ clips: coll(clips, 'numItems'), name: 'V1' }], 'numTracks'), audioTracks: coll([], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, qe, Time: function () { this.seconds = 0 },
    File: function (p) { this.exists = !/missing/.test(p) } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const ref = i => ({ t: 0, c: i, name: clips[i].name, start: clips[i].start.seconds })

// ---- read: reports white balance and both slots, and the first Temperature (Basic Correction) wins
let r = call('nimbusColorlogRead', { clipsJson: JSON.stringify([ref(0), ref(1), ref(3)]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].hasLumetri, true)
assert.equal(r.data.results[0].temperature, 12)
assert.equal(r.data.results[0].hasInputSlot, true)
assert.equal(r.data.results[1].hasLumetri, false)
assert.equal(r.data.results[2].inputLut, 'Old.cube')
assert.equal(r.data.results[2].inputMenu, 1)
assert.equal(r.data.results[0].inputLut, '')

// ---- a stale reference is refused, not applied to the wrong clip
r = call('nimbusColorlogRead', { clipsJson: JSON.stringify([{ t: 0, c: 0, name: 'WRONG', start: 0 }]) })
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /timeline changed/)

// ---- set temperature and tint (absolute) and read them back; the Secondary Temperature stays untouched
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(0), { temperature: -18.5, tint: 6 })]) })
assert.equal(r.success, true, JSON.stringify(r))
let row = r.data.results[0]
assert.equal(row.ok, true)
assert.equal(row.tempBefore, 12)
assert.equal(row.tempAfter, -18.5)
assert.equal(row.tempVerified, true)
assert.equal(row.tintVerified, true)
assert.equal(a.comps[1].ps[12].value, 99)
assert.equal(row.steps, 2)

// ---- a clip without Lumetri gets one through QE, then the value is set
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(1), { temperature: 8 })]) })
row = r.data.results[0]
assert.equal(row.ok, true, JSON.stringify(row))
assert.equal(row.added, true)
assert.deepEqual(qeAdds, ['B'])
assert.equal(row.steps, 2)                       // adding the effect and setting the value

// ---- a value Premiere will not hold is reported as unverified, never as success
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(2), { temperature: 20 })]) })
row = r.data.results[0]
assert.equal(row.ok, false)
assert.equal(row.tempVerified, false)

// ---- LUT slots: input and look are separate, verified by the property now naming the file
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(0), { lut: { slot: 'input', path: 'C:\\LUTs\\Nimbus Generated\\Nimbus Sony S-Log3 to Rec709.cube' } })]) })
row = r.data.results[0]
assert.equal(row.lutVerified, true, JSON.stringify(row))
assert.equal(row.lutSlot, 'input')
assert.equal(a.comps[1].ps[9].value, '')                            // the Look slot was not touched
assert.equal(a.comps[1].ps[4].value, 1)                             // the Input LUT dropdown is on custom
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(0), { lut: { slot: 'look', path: '/luts/Nimbus selective sky.cube' } })]) })
row = r.data.results[0]
assert.equal(row.lutVerified, true)
assert.equal(row.lutSlot, 'look')
assert.match(a.comps[1].ps[9].value, /selective sky/)
assert.equal(a.comps[1].ps[11].value, 1)
assert.match(a.comps[1].ps[2].value, /S-Log3/)                      // the Input LUT stayed

// ---- Premiere refusing the path is said plainly
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(2), { lut: { slot: 'input', path: '/luts/x.cube' } })]) })
row = r.data.results[0]
assert.equal(row.ok, false)
assert.equal(row.lutVerified, false)
assert.equal(row.lutState, 'unverified')
assert.match(row.lutError, /^unverified/)

// ---- a missing file or a wrong kind of file is refused up front, nothing written
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(3), { lut: { slot: 'input', path: '/luts/missing.cube' } })]) })
row = r.data.results[0]
assert.equal(row.ok, false)
assert.equal(row.lutState, 'failed')
assert.match(row.lutError, /not found/)
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([Object.assign(ref(3), { lut: { slot: 'look', path: '/luts/x.jpg' } })]) })
assert.match(r.data.results[0].lutError, /not a LUT file/)
assert.equal(d.comps[1].ps[11].value, 0)

// ---- a list, an unknown clip, and bad JSON
r = call('nimbusColorlogApply', { opsJson: JSON.stringify([{ t: 0, c: 99, name: 'x', start: 0, temperature: 1 }]) })
assert.equal(r.data.results[0].ok, false)
r = call('nimbusColorlogApply', { opsJson: 'not json' })
assert.equal(r.success, false)
console.log('colorlog.jsx ok')
