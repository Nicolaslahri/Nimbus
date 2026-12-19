// nimbusColormatch* (host/nimbus/colormatch.jsx) against a fake Premiere object model: Lumetri Input LUT slots,
// QE effect add, sequence duplicate, scan and clear.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const P = (name, value, stubborn = false) => ({ displayName: name, _v: value, stubborn, getValue() { return this._v }, setValue(v) { if (!this.stubborn) this._v = v } })

// Lumetri as Premiere 23.4+ lays it out: header, enable toggle, custom LUT path, a spare slot, the Input LUT menu, intensity.
function lumetri(over = {}) {
    const props = [P('Basic Correction', 0), P('', 1), P('', over.path || ''), P('Look', 0), P('Input LUT', over.menu || 0, !!over.stubbornMenu), P('Intensity', 100)]
    if (over.noInputLut) props[4].displayName = 'Something else'
    return { displayName: 'Lumetri Color', matchName: 'AE.ADBE Lumetri', properties: coll(props, 'numItems') }
}
function clip(name, s, e, comps = []) {
    return { name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), comps, components: coll(comps, 'numItems') }
}

function world(osName = 'Linux') {
    const files = new Set(['/luts/nimbus_cm_a.cube', '/luts/nimbus_cm_b.cube', '/luts/mine.cube', 'C:\\luts\\nimbus_cm_a.cube'])
    const A = clip('A', 0, 5, [{ displayName: 'Motion' }])                              // no Lumetri yet
    const B = clip('B', 5, 9, [{ displayName: 'Motion' }, lumetri()])
    const C = clip('C', 9, 12, [{ displayName: 'Motion' }, lumetri({ path: '/luts/mine.cube/', menu: 1 })])   // the user's own LUT
    const D = clip('D', 12, 14, [{ displayName: 'Motion' }, lumetri({ path: '/luts/nimbus_cm_a.cube/', menu: 1 })])   // ours
    const E = clip('E', 14, 16, [{ displayName: 'Motion' }, lumetri({ stubbornMenu: true })])
    const F = clip('F', 16, 18, [{ displayName: 'Motion' }, lumetri({ noInputLut: true })])
    const clips = [A, B, C, D, E, F]
    const qe = { adds: [], fail: false }
    const qeApi = { project: { getActiveSequence: () => ({ getVideoTrackAt: () => ({ numItems: clips.length,
        getItemAt: i => ({ start: { secs: clips[i].start.seconds }, addVideoEffect: fx => {
            if (qe.fail) return
            qe.adds.push(clips[i].name); clips[i].comps.push(lumetri()) } }) }) }),
        getVideoEffectByName: n => n === 'Lumetri Color' ? { name: n } : null } }
    let nextId = 2
    const seqs = []
    const mkSeq = (name, id, cl) => ({ name, sequenceID: id, videoTracks: coll([{ clips: coll(cl, 'numItems') }], 'numTracks'),
        audioTracks: coll([], 'numTracks'), timebase: String(T / 25), frameSizeHorizontal: 1920, frameSizeVertical: 1080,
        getSettings() { return { videoFrameWidth: 1920, videoFrameHeight: 1080 } },
        clone() { const n = mkSeq(name + ' Copy', 'ID' + nextId++, cl.map(c => clip(c.name, c.start.seconds, c.end.seconds))); seqs.push(n); return true } })
    const main = mkSeq('Main', 'ID1', clips)
    seqs.push(main)
    let active = main
    const app = { enableQE() {}, project: { get activeSequence() { return active }, set activeSequence(s) { active = s },
        get sequences() { return Object.defineProperty(seqs, 'numSequences', { get() { return seqs.length }, configurable: true }) },
        openSequence(id) { const s = seqs.find(x => x.sequenceID === id); if (!s) return false; active = s; return true } } }
    const ctx = { app, qe: qeApi, File: function (p) { this.exists = files.has(p) }, $: { os: osName }, Time: function () { this.seconds = 0 } }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
    const ref = (i, extra = {}) => Object.assign({ t: 0, c: i, name: clips[i].name, start: clips[i].start.seconds }, extra)
    return { ctx, call, ref, clips, A, B, C, D, E, F, qe, seqs, files, app, setActive: s => { active = s }, active: () => active }
}

// ---- scan
let w = world()
let r = w.call('nimbusColormatchScan')
assert.equal(r.success, true, JSON.stringify(r))
let rows = r.data.clips
assert.equal(rows.length, 6)
assert.equal(rows[0].hasLumetri, false)
assert.equal(rows[1].hasLumetri, true); assert.equal(rows[1].lut, ''); assert.equal(rows[1].ours, false)
assert.equal(rows[2].lut, '/luts/mine.cube/'); assert.equal(rows[2].ours, false)
assert.equal(rows[3].ours, true)
assert.equal(rows[5].readable, false)                            // Input LUT slot not where we expect it
w.app.project.activeSequence = null
assert.equal(w.call('nimbusColormatchScan').success, false)

// ---- apply: B (fresh Lumetri), A (Lumetri added through QE), C (replaces the user's LUT), D (re-run over ours)
w = world()
const ops = [w.ref(1, { lut: '/luts/nimbus_cm_a.cube' }), w.ref(0, { lut: '/luts/nimbus_cm_b.cube' }), w.ref(2, { lut: '/luts/nimbus_cm_a.cube' }),
    w.ref(3, { lut: '/luts/nimbus_cm_b.cube' })]
r = w.call('nimbusColormatchApply', { opsJson: JSON.stringify(ops) })
assert.equal(r.success, true, JSON.stringify(r))
let res = r.data.results
assert.deepEqual(res.map(x => x.ok), [true, true, true, true], JSON.stringify(res))
assert.deepEqual(res.map(x => x.verified), [true, true, true, true])
const bProps = w.B.comps[1].properties
assert.equal(bProps[2].getValue(), '/luts/nimbus_cm_a.cube/')    // path kept with the trailing separator
assert.equal(bProps[4].getValue(), 1)
assert.equal(bProps[1].getValue(), 1)
assert.deepEqual(w.qe.adds, ['A'])
assert.equal(res[1].added, true)
assert.equal(w.A.comps[1].properties[2].getValue(), '/luts/nimbus_cm_b.cube/')
assert.equal(res[0].replaced, undefined)
assert.equal(res[2].replaced, '/luts/mine.cube/')                 // the user's LUT is named when it is overwritten
assert.equal(res[3].replaced, undefined)                          // our own LUT replaced by ours: not worth mentioning
assert.equal(w.D.comps[1].properties[2].getValue(), '/luts/nimbus_cm_b.cube/')

// ---- apply: refusals
r = w.call('nimbusColormatchApply', { opsJson: JSON.stringify([w.ref(1, { lut: '/luts/missing.cube' }), w.ref(1, { name: 'WRONG', lut: '/luts/nimbus_cm_a.cube' }),
    w.ref(4, { lut: '/luts/nimbus_cm_a.cube' }), w.ref(5, { lut: '/luts/nimbus_cm_a.cube' }), { t: 3, c: 0, lut: '/luts/nimbus_cm_a.cube' },
    w.ref(1, { start: 99, lut: '/luts/nimbus_cm_a.cube' })]) })
res = r.data.results
assert.equal(res.length, 6)
assert.ok(res.every(x => x.ok === false && x.verified === false), JSON.stringify(res))
assert.match(res[0].error, /LUT file not found/)
assert.match(res[1].error, /timeline changed/)
assert.match(res[2].error, /did not keep/)                        // stubborn menu: Premiere ignored the write
assert.match(res[3].error, /not where this Premiere keeps it/)
assert.match(res[4].error, /does not exist/)
assert.match(res[5].error, /moved/)
// a failed QE add is reported, not swallowed
w = world(); w.qe.fail = true
r = w.call('nimbusColormatchApply', { opsJson: JSON.stringify([w.ref(0, { lut: '/luts/nimbus_cm_a.cube' })]) })
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /did not appear|Could not add Lumetri/)
assert.equal(w.call('nimbusColormatchApply', { opsJson: 'not json' }).success, false)
// Windows paths end in a backslash
w = world('Windows 11')
r = w.call('nimbusColormatchApply', { opsJson: JSON.stringify([w.ref(1, { lut: 'C:\\luts\\nimbus_cm_a.cube' })]) })
assert.equal(r.data.results[0].ok, true, JSON.stringify(r))
assert.equal(w.B.comps[1].properties[2].getValue(), 'C:\\luts\\nimbus_cm_a.cube\\')

// ---- clear: only ours
w = world()
w.call('nimbusColormatchApply', { opsJson: JSON.stringify([w.ref(1, { lut: '/luts/nimbus_cm_a.cube' })]) })
r = w.call('nimbusColormatchClear', { opsJson: JSON.stringify([w.ref(0), w.ref(1), w.ref(2), w.ref(3), w.ref(4), w.ref(5)]) })
res = r.data.results
assert.equal(res[0].skipped, 'no Lumetri'); assert.equal(res[0].ok, true)
assert.equal(res[1].ok, true); assert.equal(res[1].verified, true); assert.equal(res[1].skipped, undefined)
assert.equal(w.B.comps[1].properties[4].getValue(), 0)
assert.equal(w.B.comps[1].properties[2].getValue(), '')
assert.equal(res[2].skipped, 'not a Nimbus match')
assert.equal(w.C.comps[1].properties[4].getValue(), 1)            // the user's LUT is untouched
assert.equal(w.C.comps[1].properties[2].getValue(), '/luts/mine.cube/')
assert.equal(res[3].ok, true); assert.equal(w.D.comps[1].properties[4].getValue(), 0)
assert.equal(res[4].skipped, 'not a Nimbus match')
assert.equal(res[5].ok, false)
// stubborn menu on one of ours
w = world()
w.E.comps[1].properties[2]._v = '/luts/nimbus_cm_a.cube/'; w.E.comps[1].properties[4]._v = 1
r = w.call('nimbusColormatchClear', { opsJson: JSON.stringify([w.ref(4)]) })
assert.equal(r.data.results[0].ok, false)
assert.match(r.data.results[0].error, /kept the LUT/)

// ---- duplicate: unique name, copy opens, original untouched
w = world()
r = w.call('nimbusColormatchDuplicate', { newName: 'Main - color match' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.name, 'Main - color match')
assert.equal(r.data.verified, true)
assert.equal(r.data.sourceName, 'Main')
assert.equal(w.active().name, 'Main - color match')
assert.equal(w.seqs[0].name, 'Main')
w.setActive(w.seqs[0])
r = w.call('nimbusColormatchDuplicate', { newName: 'Main - color match' })
assert.equal(r.data.name, 'Main - color match 2')                  // a second run does not collide
assert.equal(w.seqs.length, 3)
w.app.project.activeSequence = null
assert.equal(w.call('nimbusColormatchDuplicate', { newName: 'x' }).success, false)
console.log('Passed: colormatch (scan, apply Input LUT, clear, duplicate)')
