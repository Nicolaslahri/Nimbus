// host/nimbus/loudness.jsx against a fake Premiere object model: level read/set with readback, clipping markers.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

const param = (amp = 1, keys = 0) => ({ v: amp, getValue() { return this.v }, setValue(x) { this.v = x; return true },
    getKeys() { return keys ? new Array(keys).fill(0) : [] }, isTimeVarying() { return keys > 0 } })
const volume = p => ({ displayName: 'Volume', matchName: 'audioGain', properties: Object.assign(coll([p], 'numItems'), { getParamForDisplayName: n => (n === 'Level' ? p : null) }) })
const clip = (name, s, e, p) => ({ name, start: t(s), end: t(e), disabled: false, components: coll([volume(p)], 'numItems') })
const track = clips => ({ clips: coll(clips, 'numItems') })

const p1 = param(1), p2 = param(1, 2)
const a1 = track([clip('Voice', 0, 5, p1), clip('Music', 5, 9, p2)])
// markers: a linked list like Premiere's, createMarker can be made to fail
const markerList = []
let failAfter = 99
const markers = {
    createMarker(time) { if (markerList.length >= failAfter) throw new Error('no more markers'); const m = { start: time, name: '', comments: '' }; markerList.push(m); return m },
    getFirstMarker() { return markerList[0] || null },
    getNextMarker(m) { const i = markerList.indexOf(m); return i >= 0 && i + 1 < markerList.length ? markerList[i + 1] : null }
}
const seq = { audioTracks: coll([a1], 'numTracks'), markers }
const ctx = { app: { project: { activeSequence: seq } } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const db = a => 20 * Math.log10(a)

// read: level, keyframes, and the identity guard
let r = call('nimbusLoudnessRead', { clipsJson: JSON.stringify([{ t: 0, c: 0, name: 'Voice', start: 0 }, { t: 0, c: 1, name: 'Music', start: 5 },
    { t: 0, c: 0, name: 'Other' }, { t: 0, c: 0, name: 'Voice', start: 3 }, { t: 4, c: 0 }, { t: 0, c: 9 }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].ok, true)
assert.equal(r.data.results[0].levelDb, 0)
assert.equal(r.data.results[1].keyframes, 2)
assert.match(r.data.results[2].error, /timeline changed/)
assert.match(r.data.results[3].error, /moved/)
assert.match(r.data.results[4].error, /does not exist/)
assert.match(r.data.results[5].error, /not on A1/)

// set: writes and reads back; refuses keyframed clips and levels outside Premiere's range
r = call('nimbusLoudnessSet', { opsJson: JSON.stringify([{ t: 0, c: 0, name: 'Voice', start: 0, levelDb: -6 }, { t: 0, c: 1, name: 'Music', start: 5, levelDb: 3 },
    { t: 0, c: 0, name: 'Voice', start: 0, levelDb: 40 }, { t: 0, c: 0, name: 'Voice', start: 0, levelDb: 4.5 }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].ok, true)
assert.equal(r.data.results[0].verified, true)
assert.ok(Math.abs(r.data.results[0].levelDb + 6) < 0.01)
assert.equal(r.data.results[1].ok, false)
assert.match(r.data.results[1].error, /keyframes/)
assert.match(r.data.results[2].error, /outside/)
assert.equal(r.data.results[3].ok, true)
assert.ok(Math.abs(db(p1.v) - 4.5) < 0.01)
assert.equal(p2.v, 1)

// a clip whose volume cannot be written back is reported, not claimed
const bad = param(1); bad.setValue = function () { return true }
a1.clips.push(clip('Stuck', 9, 12, bad))
r = call('nimbusLoudnessSet', { opsJson: JSON.stringify([{ t: 0, c: 2, name: 'Stuck', start: 9, levelDb: -6 }]) })
assert.equal(r.data.results[0].ok, false)

// markers: counted before and after
r = call('nimbusLoudnessMarkers', { marksJson: JSON.stringify([{ time: 1.5, name: 'Clipping', comment: 'Voice peaks at -0.2 dB', color: 3 }, { time: 4, name: 'Clipping' }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.made, 2)
assert.equal(r.data.verified, true)
assert.equal(markerList.length, 2)
assert.equal(markerList[0].name, 'Clipping')
assert.equal(markerList[0].comments, 'Voice peaks at -0.2 dB')
failAfter = 3
r = call('nimbusLoudnessMarkers', { marksJson: JSON.stringify([{ time: 6 }, { time: 7 }]) })
assert.equal(r.data.made, 1)
assert.equal(r.data.failed, 1)
assert.equal(r.data.verified, false)
assert.match(r.data.error, /no more markers/)
assert.equal(call('nimbusLoudnessMarkers', { marksJson: 'nope' }).success, false)
ctx.app.project.activeSequence = null
assert.equal(call('nimbusLoudnessRead', { clipsJson: JSON.stringify([{ t: 0, c: 0 }]) }).data.results[0].ok, false)
assert.equal(call('nimbusLoudnessMarkers', { marksJson: '[]' }).success, false)
console.log('Passed: editing loudness (level read/set with readback, clipping markers)')
