// nimbusMarks* (host/nimbus/marks.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const mkclip = (name, s, e) => { const c = { name, start: t(s), end: t(e), sel: false, isSelected: () => c.sel, setSelected: (v) => { c.sel = !!v }, disabled: false }; return c }
const mktrack = (name, clips, locked = false) => ({ name, isLocked: () => locked, isMuted: () => false, isTargeted: () => true, clips: coll(clips, 'numItems') })

// A sequence whose setInPoint only understands ticks strings (like some Premiere versions): the seconds attempt
// must fail the read-back and the ticks attempt must succeed.
let inP = 0, outP = 20
const seq = {
    name: 'Edit', sequenceID: 'S1', timebase: String(T / 25), end: String(20 * T),
    getInPointAsTime: () => t(inP), getOutPointAsTime: () => t(outP),
    setInPoint: v => { if (typeof v === 'string' && (Number(v) > 1e6 || v === '0')) inP = Number(v) / T },
    setOutPoint: v => { if (typeof v === 'string' && (Number(v) > 1e6 || v === '0')) outP = Number(v) / T },
    videoTracks: coll([mktrack('V1', [mkclip('A', 0, 5), mkclip('B', 5, 12), mkclip('C', 12, 20)]), mktrack('V2', [mkclip('L', 0, 20)], true)], 'numTracks'),
    audioTracks: coll([mktrack('A1', [mkclip('A', 0, 5), mkclip('B', 5, 12)])], 'numTracks'),
}
// "Time" class exists in ExtendScript
const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, Time: function () { this.seconds = 0 }, qe: { project: { getActiveSequence: () => null } } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// set both, verified through the ticks fallback
let r = call('nimbusMarksSet', { inSeconds: 4, outSeconds: 9 })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(r.data.after.inPoint, 4)
assert.equal(r.data.after.outPoint, 9)
assert.equal(r.data.before.outPoint, 20)

// only out: in stays
r = call('nimbusMarksSet', { outSeconds: 12 })
assert.equal(r.data.after.inPoint, 4)
assert.equal(r.data.after.outPoint, 12)

// in beyond the old out: widens first, ends up right
r = call('nimbusMarksSet', { inSeconds: 15, outSeconds: 19 })
assert.equal(r.data.verified, true)
assert.equal([inP, outP].join(), '15,19')

// bad ranges and no input are errors, nothing changes
assert.equal(call('nimbusMarksSet', { inSeconds: 10, outSeconds: 5 }).success, false)
assert.equal(call('nimbusMarksSet', {}).success, false)
assert.equal([inP, outP].join(), '15,19')

// clear one end, then both
r = call('nimbusMarksClear', { which: 'out' })
assert.equal(r.data.verified, true)
assert.equal([inP, outP].join(), '15,20')
r = call('nimbusMarksClear', { which: 'both' })
assert.equal(r.data.verified, true)
assert.equal([inP, outP].join(), '0,20')

// a Premiere that ignores every attempt must report verified:false, not success
const stubborn = { ...seq, setInPoint() {}, setOutPoint() {} }
ctx.app.project.activeSequence = stubborn
r = call('nimbusMarksSet', { inSeconds: 3, outSeconds: 8 })
assert.equal(r.data.verified, false)
ctx.app.project.activeSequence = seq

// selection: replaces, skips locked tracks, reads back, honours strict
const all = [...seq.videoTracks[0].clips, ...seq.videoTracks[1].clips, ...seq.audioTracks[0].clips]
all[0].sel = true // stale selection from before
r = call('nimbusMarksSelect', { startSeconds: 10, endSeconds: 20, kind: 'both' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(r.data.selected, 3) // V1: B (straddles 10), C; A1: B
assert.equal(r.data.skippedLocked, 1) // V2 clip L
assert.equal(all[0].sel, false)
assert.equal(seq.videoTracks[1].clips[0].sel, false)
r = call('nimbusMarksSelect', { startSeconds: 10, endSeconds: 20, kind: 'video', strict: true })
assert.equal(r.data.selected, 1) // only C starts inside
r = call('nimbusMarksSelect', { startSeconds: 0, endSeconds: 5, kind: 'audio', add: true })
assert.equal(r.data.selected, 1)
assert.equal(seq.videoTracks[0].clips[2].sel, true) // add kept the earlier selection
assert.equal(call('nimbusMarksSelect', { startSeconds: 5, endSeconds: 5 }).success, false)

// render: QE path, then Time fallback, then a clear error
let rendered = ''
ctx.qe.project.getActiveSequence = () => ({ renderWorkArea() { rendered = 'qe' } })
r = call('nimbusMarksRender')
assert.equal(r.data.started, true)
assert.equal(r.data.method, 'renderWorkArea')
assert.equal(rendered, 'qe')
ctx.qe.project.getActiveSequence = () => null
seq.renderPreviewArea = (a, b) => { rendered = 'api:' + a.seconds + '-' + b.seconds }
r = call('nimbusMarksRender')
assert.equal(r.data.method, 'renderPreviewArea')
inP = 3; outP = 8
call('nimbusMarksRender')
assert.equal(rendered, 'api:3-8')
delete seq.renderPreviewArea
assert.equal(call('nimbusMarksRender').success, false)

ctx.app.project.activeSequence = null
assert.equal(call('nimbusMarksSet', { inSeconds: 1 }).success, false)
console.log('Passed: editing marks (set/clear verify, select, render)')
