// tracks.jsx (host/nimbus/tracks.jsx) against a fake Premiere object model: set flags, add/delete, move clips, sync lock.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })

function mkClip(name, s, e, extra = {}) {
    return Object.assign({ name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), disabled: false, components: { numItems: 2, 0: { displayName: 'Motion' }, 1: { displayName: 'Opacity' } },
        projectItem: { nodeId: 'n' + name, _in: t(0), _out: t(99), getInPoint() { return this._in }, getOutPoint() { return this._out },
            setInPoint(v) { this._in = t(Number(v)) }, setOutPoint(v) { this._out = t(Number(v)) } } }, extra)
}
function mkTrack(name, clips, opts = {}) {
    const tr = { name, _locked: false, _muted: false, _targeted: false, _sync: opts.sync,
        isLocked() { return this._locked }, setLocked(v) { if (!opts.stuckLock) this._locked = !!v },
        isMuted() { return this._muted }, setMute(v) { this._muted = !!v },
        isTargeted() { return this._targeted }, setTargeted(v) { this._targeted = !!v },
        clips: { numItems: 0 } }
    tr.setClips = list => { list.forEach((c, i) => { tr.clips[i] = c; c._track = tr }); for (let i = list.length; i < 20; i++) delete tr.clips[i]; tr.clips.numItems = list.length; tr._list = list }
    tr.setClips(clips)
    tr.overwriteClip = (item, time) => {
        const start = time.seconds, len = item._out.seconds - item._in.seconds
        const nc = mkClip('placed:' + item.nodeId, start, start + len)
        tr.setClips(tr._list.concat([nc]).sort((a, b) => a.start.seconds - b.start.seconds))
        if (opts.sideEffect) opts.sideEffect(start, start + len)
    }
    return tr
}
const coll = tracks => { tracks.numTracks = tracks.length; return tracks }
const mkClipRemovable = (c) => { c.remove = () => { const tr = c._track; tr.setClips(tr._list.filter(x => x !== c)) }; return c }

const A = mkClipRemovable(mkClip('A', 0, 5)), B = mkClipRemovable(mkClip('B', 5, 9)), Fx = mkClipRemovable(mkClip('Fx', 10, 12))
Fx.components = { numItems: 3, 0: { displayName: 'Motion' }, 1: { displayName: 'Opacity' }, 2: { displayName: 'Gaussian Blur' } }
const v1 = mkTrack('Video 1', [A, B, Fx]), v2 = mkTrack('Video 2', [mkClipRemovable(mkClip('Over', 2, 4))]), v3 = mkTrack('Video 3', [])
const a1 = mkTrack('Audio 1', [mkClipRemovable(mkClip('A', 0, 5))]), a2 = mkTrack('Audio 2', [])
const seq = { name: 'Edit', videoTracks: coll([v1, v2, v3]), audioTracks: coll([a1, a2]) }
let soloed = { 0: false, 1: false }
const qeSeq = {
    addTracks(nv, vi, na, ct, ai) { for (let i = 0; i < nv; i++) { seq.videoTracks.splice(vi, 0, mkTrack('Video ' + (seq.videoTracks.length + 1), [])); seq.videoTracks.numTracks = seq.videoTracks.length }
        for (let i = 0; i < na; i++) { seq.audioTracks.splice(ai, 0, mkTrack('Audio ' + (seq.audioTracks.length + 1), [])); seq.audioTracks.numTracks = seq.audioTracks.length } },
    removeVideoTrack(i) { seq.videoTracks.splice(i, 1); seq.videoTracks.numTracks = seq.videoTracks.length },
    removeAudioTrack(i) { seq.audioTracks.splice(i, 1); seq.audioTracks.numTracks = seq.audioTracks.length },
    getAudioTrackAt(i) { return { setSolo(v) { soloed[i] = !!v }, isSolo() { return soloed[i] }, setSyncLock(v) { a1._sync = !!v }, isSyncLocked() { return !!a1._sync } } },
    getVideoTrackAt(i) { return { setLock() { } } }
}
function Time() { this.seconds = 0 }
const ctx = { app: { project: { activeSequence: seq }, enableQE() { } }, qe: { project: { getActiveSequence: () => qeSeq } }, Time }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// ---- set flags, read back
let r = call('nimbusTracksSet', { opsJson: JSON.stringify([
    { kind: 'video', index: 0, locked: true }, { kind: 'audio', index: 0, muted: true, solo: true },
    { kind: 'video', index: 1, targeted: true, name: 'B-Roll' }]) })
assert.equal(r.success, true, JSON.stringify(r))
assert.ok(r.data.results.every(x => x.verified), JSON.stringify(r.data))
assert.equal(v1._locked, true); assert.equal(a1._muted, true); assert.equal(soloed[0], true)
assert.equal(v2.name, 'B-Roll'); assert.equal(v2._targeted, true)
assert.equal(r.data.results[1].state.solo, true)
r = call('nimbusTracksSet', { opsJson: JSON.stringify([{ kind: 'video', index: 9, locked: true }, { kind: 'video', index: 2, solo: true }]) })
assert.equal(r.data.results[0].verified, false)
assert.match(r.data.results[1].errors[0], /only audio/)
assert.equal(call('nimbusTracksSet', { opsJson: 'nope' }).success, false)

// a lock that does not stick is reported, not claimed
const stuck = mkTrack('Video 4', [], { stuckLock: true }); seq.videoTracks.push(stuck); seq.videoTracks.numTracks = 4
r = call('nimbusTracksSet', { opsJson: JSON.stringify([{ kind: 'video', index: 3, locked: true }]) })
assert.equal(r.data.results[0].verified, false)
assert.match(r.data.results[0].errors[0], /lock did not change/)
seq.videoTracks.pop(); seq.videoTracks.numTracks = 3

// ---- add tracks
r = call('nimbusTracksAdd', { kind: 'video', count: 2, position: 'above', name: 'FX' })
assert.equal(r.data.added, 2); assert.equal(r.data.firstIndex, 3); assert.equal(r.data.verified, true)
assert.deepEqual(r.data.named, ['FX 1', 'FX 2'])
assert.equal(seq.videoTracks.numTracks, 5)
r = call('nimbusTracksAdd', { kind: 'audio', count: 1, channelType: 'mono' })
assert.equal(r.data.firstIndex, 2); assert.equal(seq.audioTracks.numTracks, 3)
assert.equal(call('nimbusTracksAdd', { kind: 'video', count: 99 }).success, false)

// ---- delete tracks
r = call('nimbusTracksDelete', { kind: 'video', indexesJson: '[3,4]', force: false })
assert.equal(r.data.verified, true); assert.equal(seq.videoTracks.numTracks, 3)
r = call('nimbusTracksDelete', { kind: 'video', indexesJson: '[0]', force: false })
assert.equal(r.success, false); assert.match(r.error, /still has 3 clip/)
assert.equal(call('nimbusTracksDelete', { kind: 'video', indexesJson: '[0,1,2]', force: true }).success, false)   // would remove every track
r = call('nimbusTracksDelete', { kind: 'audio', indexesJson: '[2]', force: false }); assert.equal(r.data.removed, 1)

// ---- move clips
v1._locked = false
const mv = (m, loss) => call('nimbusTracksMove', { movesJson: JSON.stringify(m), allowLoss: !!loss })
r = mv([{ kind: 'video', from: 0, to: 2, start: 5, end: 9, name: 'B' }])
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.results[0].ok, true, JSON.stringify(r.data))
assert.equal(r.data.sideEffects, 0)
assert.equal(v1.clips.numItems, 2); assert.equal(v3.clips.numItems, 1)
assert.equal(v3.clips[0].start.seconds, 5); assert.equal(v3.clips[0].end.seconds, 9)
assert.equal(v1.clips[0].projectItem._out.seconds, 99)          // source item's own range restored
// occupied destination: nothing moves
r = mv([{ kind: 'video', from: 0, to: 1, start: 0, end: 5, name: 'A' }])
assert.equal(r.success, false); assert.match(r.error, /OCCUPIED/)
assert.equal(v1.clips.numItems, 2)
// locked destination
v3._locked = true
r = mv([{ kind: 'video', from: 0, to: 2, start: 0, end: 5, name: 'A' }])
assert.match(r.error, /LOCKED/); v3._locked = false
// stale clip position
r = mv([{ kind: 'video', from: 0, to: 2, start: 50, end: 55, name: 'Nope' }])
assert.match(r.error, /Could not find/)
// effects need approval, then go through
r = mv([{ kind: 'video', from: 0, to: 2, start: 10, end: 12, name: 'Fx' }])
assert.equal(r.success, false); assert.match(r.error, /EFFECTS: 'Fx': Gaussian Blur/)
assert.equal(v1.clips.numItems, 2)
r = mv([{ kind: 'video', from: 0, to: 2, start: 10, end: 12, name: 'Fx' }], true)
assert.equal(r.data.results[0].ok, true); assert.equal(v3.clips.numItems, 2)
// Premiere adding linked audio is surfaced
const v4 = mkTrack('Video 4', [], { sideEffect: (s, e) => a2.setClips(a2._list.concat([mkClipRemovable(mkClip('linked', s, e))])) })
seq.videoTracks.push(v4); seq.videoTracks.numTracks = 4
r = mv([{ kind: 'video', from: 0, to: 3, start: 0, end: 5, name: 'A' }])
assert.equal(r.data.results[0].ok, true); assert.equal(r.data.sideEffects, 1); assert.equal(r.data.verified, false)

// ---- sync lock
r = call('nimbusTracksSync', {})
assert.equal(r.data.available, true)
assert.equal(r.data.tracks.find(x => x.kind === 'audio' && x.index === 0).syncLocked, false)
r = call('nimbusTracksSync', { setJson: JSON.stringify([{ kind: 'audio', index: 0, syncLocked: true }]) })
assert.equal(r.data.errors.length, 0)
assert.equal(r.data.tracks.find(x => x.kind === 'audio' && x.index === 0).syncLocked, true)

ctx.app.project.activeSequence = null
for (const [fn, a] of [['nimbusTracksSet', {}], ['nimbusTracksAdd', {}], ['nimbusTracksDelete', {}], ['nimbusTracksMove', {}], ['nimbusTracksSync', {}]])
    assert.equal(call(fn, a).success, false, fn)
console.log('Passed: tracks (flags, add/delete, move, sync lock)')
