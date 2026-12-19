// host/nimbus/gain.jsx against a fake Premiere object model: level read/set with readback, mute, solo, effect add.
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
const track = (clips) => ({ clips: coll(clips, 'numItems'), muted: false, setMute(v) { this.muted = !!v }, isMuted() { return this.muted } })

const p1 = param(1), p2 = param(1, 2)
const a1 = track([clip('Voice', 0, 5, p1), clip('Music', 5, 9, p2)])
const a2 = track([])
const seq = { audioTracks: coll([a1, a2], 'numTracks') }
// QE: a track whose items mirror a1; addAudioEffect appends a component to the matching clip
const qeItem = c => ({ start: { secs: c.start.seconds }, addAudioEffect(ef) { c.components.push({ displayName: ef.name }) } })
const qeTrack = (tr, solo) => ({ numItems: tr.clips.length, getItemAt: i => qeItem(tr.clips[i]), solo: false,
    setSolo(v) { this.solo = v }, isSolo() { return this.solo } })
const qa1 = qeTrack(a1), qa2 = qeTrack(a2)
const ctx = { app: { project: { activeSequence: seq }, enableQE() {} },
    qe: { project: { getActiveSequence: () => ({ getAudioTrackAt: i => [qa1, qa2][i], }), getAudioEffectByName: n => ({ name: n }) } } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const db = a => 20 * Math.log10(a)

// read: level and keyframes, and the identity guard
let r = call('nimbusGainRead', { clipsJson: JSON.stringify([{ t: 0, c: 0, name: 'Voice', start: 0 }, { t: 0, c: 1, name: 'Music', start: 5 }, { t: 0, c: 0, name: 'Other' }, { t: 0, c: 9 }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].levelDb, 0)
assert.equal(r.data.results[1].keyframes, 2)
assert.equal(r.data.results[2].ok, false)
assert.match(r.data.results[2].error, /timeline changed/)
assert.equal(r.data.results[3].ok, false)

// set: writes, reads back, refuses keyframed clips and out-of-range levels
r = call('nimbusGainSet', { opsJson: JSON.stringify([{ t: 0, c: 0, name: 'Voice', start: 0, levelDb: -6 }, { t: 0, c: 1, name: 'Music', start: 5, levelDb: 3 }, { t: 0, c: 0, name: 'Voice', start: 0, levelDb: 40 }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].ok, true)
assert.equal(r.data.results[0].verified, true)
assert.ok(Math.abs(db(p1.v) + 6) < 0.01)
assert.equal(r.data.results[1].ok, false)
assert.match(r.data.results[1].error, /keyframes/)
assert.equal(r.data.results[2].ok, false)
assert.equal(p2.v, 1)

// clip enable/disable
r = call('nimbusGainClipEnabled', { opsJson: JSON.stringify([{ t: 0, c: 0, name: 'Voice', start: 0, enabled: false }]) })
assert.equal(r.data.results[0].verified, true)
assert.equal(a1.clips[0].disabled, true)
call('nimbusGainClipEnabled', { opsJson: JSON.stringify([{ t: 0, c: 0, name: 'Voice', start: 0, enabled: true }]) })
assert.equal(a1.clips[0].disabled, false)

// track mute
r = call('nimbusGainTrackMute', { tracksJson: '[0, 7]', muted: true })
assert.equal(r.data.results[0].verified, true)
assert.equal(a1.muted, true)
assert.equal(r.data.results[1].ok, false)
call('nimbusGainTrackMute', { tracksJson: '[0]', muted: false })
assert.equal(a1.muted, false)

// solo
r = call('nimbusGainSolo', { opsJson: JSON.stringify([{ index: 0, solo: false }, { index: 1, solo: true }]) })
assert.equal(r.data.results[1].verified, true)
assert.equal(qa2.solo, true)
assert.equal(qa1.solo, false)
r = call('nimbusGainSolo', { opsJson: JSON.stringify([{ index: 5, solo: true }]) })
assert.equal(r.data.results[0].ok, false)

// fix mono: adds the effect once, then reports it is already there
r = call('nimbusGainFixMono', { t: 0, c: 0, name: 'Voice', start: 0, effectName: 'Fill Right with Left' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.already, false)
assert.equal(r.data.verified, true)
r = call('nimbusGainFixMono', { t: 0, c: 0, name: 'Voice', start: 0, effectName: 'Fill Right with Left' })
assert.equal(r.data.already, true)
r = call('nimbusGainFixMono', { t: 0, c: 0, name: 'Wrong', start: 0, effectName: 'Fill Right with Left' })
assert.equal(r.success, false)

// the whole thing in one batch round trip
const b = call('nimbusBatch', { stepsJson: JSON.stringify([{ fn: 'nimbusGainFixMono', args: { t: 0, c: 1, name: 'Music', start: 5, effectName: 'Fill Left with Right' } }]), stopOnError: false })
assert.equal(b.data.results[0].ok, true)
console.log('Passed: gain host (level read/set, clip + track mute, solo, one-sided fix)')
