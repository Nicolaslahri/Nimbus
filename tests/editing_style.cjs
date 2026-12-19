// nimbusStyleScan (host/nimbus/style.jsx) against a fake Premiere object model with two sequences.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const param = (name, value, keys = []) => ({ displayName: name, getValue: () => value, isTimeVarying: () => keys.length > 0,
    getKeys: () => keys.map(k => t(k.t)), getValueAtKey: tm => keys.find(k => k.t === tm.seconds).v })
const comp = (name, params, matchName = '') => ({ displayName: name, matchName, properties: coll(params, 'numItems') })
const clip = (name, s, e, comps = [], inP = 0) => ({ name, start: t(s), end: t(e), inPoint: t(inP), outPoint: t(inP + e - s), getSpeed: () => 1, disabled: false,
    components: coll(comps, 'numItems'), projectItem: { getMediaPath: () => 'D:/' + name + '.mov' } })
const track = (name, clips, trans = [], muted = false) => ({ name, isMuted: () => muted, clips: coll(clips, 'numItems'),
    transitions: coll(trans.map(x => ({ displayName: x[0], start: t(x[1]), end: t(x[2]) })), 'numItems') })
const seq = (name, id, v, a, extra = {}) => Object.assign({ name, sequenceID: id, timebase: String(T / 25), end: String(30 * T),
    getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
    videoTracks: coll(v, 'numTracks'), audioTracks: coll(a, 'numTracks') }, extra)

const zoomed = clip('A', 0, 3, [comp('Motion', [param('Scale', 100, [{ t: 0, v: 100 }, { t: 3, v: 112 }]), param('Position', [0.5, 0.5])]),
    comp('Lumetri Color', [], 'AE.ADBE Lumetri'), comp('Gaussian Blur', []), comp('Opacity', [param('Opacity', 100)])])
const punched = clip('B', 3, 6, [comp('Motion', [param('Scale', 115)])], 5)
const music = clip('song', 0, 6, [comp('Volume', [param('Level', 0.5, [{ t: 0, v: 1 }, { t: 2, v: 0.25 }])])])
const voice = clip('A', 0, 3, [comp('Volume', [param('Level', 1)])])
const main = seq('Main', 'S1', [track('V1', [zoomed, punched], [['Cross Dissolve', 2.75, 3.25]]), track('V2', [])],
    [track('A1', [voice]), track('Music', [music], [['Constant Power', 3, 6]])], { captionTracks: coll([{ clips: coll([1, 2], 'numItems') }], 'numTracks') })
const empty = seq('Empty', 'S2', [track('V1', [])], [])
const other = seq('Weekly Vlog', 'S3', [track('V1', [clip('X', 0, 2)])], [])
let active = main
const project = { get activeSequence() { return active }, sequences: coll([other, empty, main], 'numSequences') }
const ctx = { app: { project } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const scan = spec => call('nimbusStyleScan', { specJson: JSON.stringify(spec) })

// active sequence: times, Scale keys, static scale, Lumetri, effect names, volume in dB, transitions, captions
const r = scan({ mode: 'active' })
assert.equal(r.success, true, JSON.stringify(r))
const s = r.data.sequences[0]
assert.equal(s.name, 'Main')
assert.equal(s.fps, 25)
assert.equal(s.tracks.video[0].clips.length, 2)
const a = s.tracks.video[0].clips[0]
assert.equal(a.sk, 2)
assert.deepEqual(a.sv, [100, 112])
assert.equal(a.lum, true)
assert.deepEqual(a.fx, ['Gaussian Blur'])
assert.equal(a.pk, 0)
const b = s.tracks.video[0].clips[1]
assert.equal(b.scale, 115)
assert.equal(b.i, 5)
assert.equal(b.o, 8)
assert.equal(s.tracks.video[0].tr[0].n, 'Cross Dissolve')
assert.equal(s.tracks.video[0].tr[0].e, 3.25)
assert.equal(s.tracks.audio[0].clips[0].db, 0)
const m = s.tracks.audio[1].clips[0]
assert.equal(m.keys, 2)
assert.equal(m.kmax, 0)
assert.equal(m.kmin, -12)
assert.equal(s.tracks.audio[1].tr[0].n, 'Constant Power')
assert.deepEqual(s.captions, { tracks: 1, clips: 2, known: true })

// named, partial, and not found
const named = scan({ mode: 'names', names: ['weekly', 'nothing here'] })
assert.equal(named.data.sequences.length, 1)
assert.equal(named.data.sequences[0].name, 'Weekly Vlog')
assert.equal(named.data.skipped.length, 1)
assert.equal(scan({ mode: 'names', names: ['nothing here'] }).success, false)

// last N skips empty sequences, newest first
const last = scan({ mode: 'last', last: 2 })
assert.deepEqual(last.data.sequences.map(x => x.name), ['Main', 'Weekly Vlog'])
assert.equal(last.data.skipped[0], "'Empty' is empty")

// a clip budget keeps a huge sequence quick: only times past it
const small = scan({ mode: 'active', maxClips: 1 })
assert.equal(small.data.sequences[0].truncated, true)
assert.equal(small.data.sequences[0].tracks.video[0].clips[1].sk, undefined)

// no active sequence / bad request / read-only
active = null
assert.equal(scan({ mode: 'active' }).success, false)
assert.equal(scan({ mode: 'bogus' }).success, false)
assert.equal(call('nimbusStyleScan', { specJson: '{nope' }).success, false)
console.log('Passed: editing style (sequence scan)')
