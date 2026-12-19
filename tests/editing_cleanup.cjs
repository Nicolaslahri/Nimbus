// host/nimbus/cleanup.jsx against a fake Premiere object model: import + place cleaned audio, mute originals,
// volume copy, wrong-length rejection, revert, and native effects with parameter readback.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

const param = (amp = 1) => ({ v: amp, getValue() { return this.v }, setValue(x) { this.v = x; return true }, getKeys() { return [] }, isTimeVarying() { return false } })
const volume = p => ({ displayName: 'Volume', matchName: 'audioGain', properties: Object.assign(coll([p], 'numItems'), { getParamForDisplayName: n => (n === 'Level' ? p : null) }) })
const clip = (name, s, e, amp = 1, extra = []) => ({ name, start: t(s), end: t(e), disabled: false, vol: param(amp),
    components: null, remove() { this.gone = true; const i = this.owner.clips.indexOf(this); if (i >= 0) this.owner.clips.splice(i, 1) }, _extra: extra })
const prep = c => { c.components = coll([volume(c.vol)].concat(c._extra), 'numItems'); return c }
const track = (name, clips, host2) => {
    const tr = { name, clips: coll(clips, 'numItems'), isLocked: () => false, isMuted: () => false,
        overwriteClip(item, time) {
            const s = time.seconds
            if (host2.failPlace) throw new Error('boom')
            const c = prep(clip(item.name, s, s + item.dur, 1)); c.owner = tr; tr.clips.push(c)
        } }
    clips.forEach(c => { c.owner = tr; prep(c) })
    return tr
}
const state = { failPlace: false }
const items = []
const rootChildren = coll(items, 'numItems')
const bins = []
const rootItem = { children: rootChildren, createBin(n) { const b = { name: n, type: 2, children: coll([], 'numItems') }; items.push(b); bins.push(b); return b } }
const tracks = coll([], 'numTracks')
const seq = { audioTracks: tracks, addTrack() { tracks.push(track('Audio ' + (tracks.length + 1), [], state)) } }
tracks.push(...[track('A1', [clip('Voice', 0, 5, 1), clip('Music', 5, 9, 1)], state)])
// give the first clip a -6 dB level (0.5 amplitude) so the volume copy can be checked
tracks[0].clips[0].vol.v = Math.pow(10, -6 / 20)
const lens = { 'Voice__nimbus-clean-aaa.wav': 5, 'Music__nimbus-clean-bbb.wav': 4, 'Bad__nimbus-clean-ccc.wav': 3 }
const ctx = {
    app: { project: { activeSequence: seq, rootItem, importFiles(paths, ui, bin) {
        for (const p of paths) { const n = p.split('/').pop(); bin.children.push({ name: n, type: 1, dur: lens[n] || 5, getMediaPath: () => p }) }
        return true } } },
    ProjectItemType: { BIN: 2, CLIP: 1 },
    File: function (p) { this.exists = !/missing/.test(p); this.fsName = p },
    Time: function () { this.seconds = 0 },
    $: { os: 'Linux' },
}
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const op = (c, name, start, end, path) => ({ t: 0, c, name, start, end, path })

// ---- place: Voice and Music cleaned, one destination track named "Clean A1"
let r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([
    op(0, 'Voice', 0, 5, '/cache/Voice__nimbus-clean-aaa.wav'), op(1, 'Music', 5, 9, '/cache/Music__nimbus-clean-bbb.wav')]), binName: 'Nimbus Cleanup' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].verified, true)
assert.equal(r.data.results[1].verified, true)
assert.equal(r.data.results[0].originalMuted, true)
assert.equal(tracks.length, 2)
assert.equal(tracks[1].name, 'Clean A1')
assert.equal(tracks[1].clips.length, 2)
assert.equal(tracks[0].clips[0].disabled, true)
assert.equal(tracks[0].clips[1].disabled, true)
assert.equal(bins.length, 1)
assert.equal(bins[0].name, 'Nimbus Cleanup')
assert.ok(r.data.undoSteps >= 7, 'undo steps counted: ' + r.data.undoSteps)
// the -6 dB volume of Voice was copied onto the cleaned clip
assert.ok(Math.abs(20 * Math.log10(tracks[1].clips[0].vol.v) + 6) < 0.1)
assert.deepEqual(r.data.results[0].warnings, [])

// ---- wrong length: the placed clip is taken off, the original stays on
tracks[0].clips.push(prep(Object.assign(clip('Bad', 9, 13, 1), { owner: tracks[0] })))
r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([op(2, 'Bad', 9, 13, '/cache/Bad__nimbus-clean-ccc.wav')]) })
assert.equal(r.data.results[0].verified, false)
assert.match(r.data.results[0].error, /expected 4/)
assert.equal(tracks[0].clips[2].disabled, false)
assert.equal(tracks[1].clips.length, 2)

// ---- the timeline changed under us, a missing file, a locked-out track
r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([op(0, 'Nope', 0, 5, '/cache/x.wav')]) })
assert.match(r.data.results[0].error, /timeline changed/)
r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([{ t: 9, c: 0, name: 'Voice', start: 0, end: 5, path: '/x.wav' }]) })
assert.match(r.data.results[0].error, /does not exist/)
r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([op(2, 'Bad', 9, 13, '/missing/Bad.wav')]) })
assert.match(r.data.results[0].error, /import/)
assert.equal(tracks[0].clips[2].disabled, false)

// ---- place failure inside Premiere: original stays on
state.failPlace = true
tracks[0].clips[2].vol.v = 1
r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([op(2, 'Bad', 9, 13, '/cache/Bad__nimbus-clean-ccc.wav')]) })
assert.equal(r.data.results[0].verified, false)
assert.equal(tracks[0].clips[2].disabled, false)
state.failPlace = false

// ---- a second run reuses the "Clean A1" track when it is free
tracks[0].clips.push(prep(Object.assign(clip('Late', 20, 25, 1), { owner: tracks[0] })))
lens['Late__nimbus-clean-ddd.wav'] = 5
r = call('nimbusCleanupPlace', { opsJson: JSON.stringify([op(3, 'Late', 20, 25, '/cache/Late__nimbus-clean-ddd.wav')]) })
assert.equal(r.data.results[0].verified, true, JSON.stringify(r))
assert.equal(tracks.length, 2)
assert.equal(tracks[1].clips.length, 3)

// ---- revert: originals back on, cleaned copies removed; unknown originals keep their copy
const cleanVoice = tracks[1].clips[0], cleanMusic = tracks[1].clips[1]
r = call('nimbusCleanupRevert', { opsJson: JSON.stringify([
    { clean: { t: 1, name: cleanVoice.name, start: 0 }, orig: { t: 0, name: 'Voice', start: 0 } },
    { clean: { t: 1, name: cleanMusic.name, start: 5 }, orig: { t: 0, name: 'Ghost', start: 5 } }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].verified, true)
assert.equal(tracks[0].clips[0].disabled, false)
assert.equal(r.data.results[1].ok, false)
assert.match(r.data.results[1].error, /original clip was not found/)
assert.equal(tracks[1].clips.some(c => c === cleanMusic), true)
assert.equal(tracks[1].clips.some(c => c === cleanVoice), false)
r = call('nimbusCleanupRevert', { opsJson: JSON.stringify([{ clean: { t: 1, name: 'gone', start: 0 }, orig: null }]) })
assert.equal(r.data.results[0].ok, false)

// ---- native effect: QE adds the component, parameters are read back; unknown parameter is reported
const dehum = { displayName: 'DeHum', matchName: 'dehum', properties: Object.assign(coll([], 'numItems'), { getParamForDisplayName: n => (n === 'Frequency' ? fp : null) }) }
const fp = param(50)
const qeItem = c => ({ addAudioEffect(ef) { if (ef.name === 'DeHum') c.components.push(dehum); else if (ef.name === 'DeNoise') c.components.push({ displayName: 'DeNoise', properties: Object.assign(coll([], 'numItems'), { getParamForDisplayName: () => null }) }) } })
ctx.app.enableQE = () => {}
ctx.qe = { project: { getActiveSequence: () => ({ getAudioTrackAt: i => ({ getItemAt: j => qeItem(tracks[i].clips[j]) }) }),
    getAudioEffectByName: n => (/^(DeHum|DeNoise)$/.test(n) ? { name: n } : null) } }
const target = tracks[0].clips[1]   // Music, disabled but fine for the test
r = call('nimbusCleanupNative', { opsJson: JSON.stringify([{ t: 0, c: 1, name: 'Music', start: 5, candidates: ['DeHum'], params: { Frequency: 60 } }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].verified, true, JSON.stringify(r))
assert.equal(r.data.results[0].paramsSet.Frequency, 60)
assert.equal(fp.v, 60)
r = call('nimbusCleanupNative', { opsJson: JSON.stringify([{ t: 0, c: 1, name: 'Music', start: 5, candidates: ['DeHum'], params: { Frequency: 60 } }]) })
assert.equal(r.data.results[0].already, true)
r = call('nimbusCleanupNative', { opsJson: JSON.stringify([{ t: 0, c: 1, name: 'Music', start: 5, candidates: ['Nonexistent', 'DeNoise'], params: { Amount: 50 } }]) })
assert.equal(r.data.results[0].verified, true, JSON.stringify(r))
assert.deepEqual(r.data.results[0].paramsMissing, ['Amount'])
r = call('nimbusCleanupNative', { opsJson: JSON.stringify([{ t: 0, c: 1, name: 'Music', start: 5, candidates: ['Nonexistent'], params: {} }]) })
assert.equal(r.data.results[0].ok, false)
r = call('nimbusCleanupNative', { opsJson: JSON.stringify([{ t: 0, c: 1, name: 'Wrong', start: 5, candidates: ['DeHum'] }]) })
assert.match(r.data.results[0].error, /timeline changed/)
void target
console.log('Passed: cleanup host (place, volume copy, revert, native effects)')
