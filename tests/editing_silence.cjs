// nimbusSilenceDuplicate / Cut / Shift (host/nimbus/silence.jsx) against a fake Premiere that really splits, deletes and moves clips.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 25

function Time() { this.seconds = 0; this.ticks = '0' }

function makeClip(track, name, s, e, inp = 0, ctl = {}) {
    const st = { s, e, i: inp, o: inp + (e - s) }
    const t = x => ({ seconds: x, ticks: String(Math.round(x * T)) })
    const clip = { name, _st: st, isSelected: () => false, getSpeed: () => 1, disabled: false,
        projectItem: { nodeId: 'n-' + name, getMediaPath: () => '/m/' + name },
        remove: () => { const k = track.clips.indexOf(clip); if (k < 0) throw new Error('gone'); track.clips.splice(k, 1) } }
    for (const [prop, key] of [['start', 's'], ['end', 'e'], ['inPoint', 'i'], ['outPoint', 'o']])
        Object.defineProperty(clip, prop, { get: () => t(st[key]), set: v => { if (ctl.frozen) return; st[key] = Number(v.seconds) } })
    return clip
}
function makeTrack(name, spec, opts = {}) {
    const track = { name, locked: !!opts.locked, isLocked() { return this.locked }, isMuted: () => false, isTargeted: () => true, clips: [] }
    Object.defineProperty(track.clips, 'numItems', { get() { return track.clips.length } })
    for (const [n, s, e] of spec) track.clips.push(makeClip(track, n, s, e, 0, opts))
    return track
}
const coll = (arr, key) => Object.defineProperty(arr, key, { get() { return arr.length } })

function world(video, audio) {
    const vt = coll(video, 'numTracks'), at = coll(audio, 'numTracks')
    const mk = (v = vt, a = at) => ({ name: 'Edit', sequenceID: 'S1', timebase: String(T / FPS), videoTracks: v, audioTracks: a, clone() { return true } })
    const seq = mk()
    const sequences = coll([seq], 'numSequences')
    const razor = tr => ticks => {
        const at = Number(ticks) / T
        const clip = tr.clips.find(c => c._st.s < at && c._st.e > at)
        if (!clip) return
        const right = makeClip(tr, clip.name, at, clip._st.e, clip._st.i + (at - clip._st.s))
        clip._st.e = at; clip._st.o = clip._st.i + (at - clip._st.s)
        tr.clips.splice(tr.clips.indexOf(clip) + 1, 0, right)
    }
    const qeSeq = { getVideoTrackAt: i => ({ razor: razor(video[i]) }), getAudioTrackAt: i => ({ razor: razor(audio[i]) }) }
    const project = { activeSequence: seq, sequences,
        openSequence(id) { const s = sequences.find(x => x.sequenceID === id); if (!s) return false; project.activeSequence = s; return true } }
    seq.clone = () => { const c = mk(coll([], 'numTracks'), coll([], 'numTracks')); c.sequenceID = 'S2'; c.name = 'Edit Copy'; sequences.push(c); return true }
    const ctx = { Time, app: { project, enableQE() {} }, qe: { project: { getActiveSequence: () => qeSeq } } }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args)))
    return { seq, project, sequences, call }
}
const spans = tr => tr.clips.map(c => [c.name, +c._st.s.toFixed(3), +c._st.e.toFixed(3)])
const cutsJson = c => JSON.stringify(c)

// 1. razor + delete two pauses on V1, V2 and A1; the title on V2 is cut at the same times
{
    const v1 = makeTrack('V1', [['A', 0, 20]]), v2 = makeTrack('V2', [['T', 2, 18]]), a1 = makeTrack('A1', [['A', 0, 20]])
    const w = world([v1, v2], [a1])
    const cuts = [[4, 6], [10, 11]]
    const r = w.call('nimbusSilenceCut', { cutsJson: cutsJson(cuts) })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(spans(v1), [['A', 0, 4], ['A', 6, 10], ['A', 11, 20]])
    assert.deepEqual(spans(v2), [['T', 2, 4], ['T', 6, 10], ['T', 11, 18]])
    assert.deepEqual(spans(a1), spans(v1))
    assert.equal(r.data.razored, 4 + 4 + 4)
    assert.equal(r.data.removed, 6)
    // 2. shift each track: everything closes up, in/out points untouched
    for (const [type, index] of [['video', 0], ['video', 1], ['audio', 0]]) {
        const s = w.call('nimbusSilenceShift', { cutsJson: cutsJson(cuts), type, index })
        assert.equal(s.data.verified, true, JSON.stringify(s.data))
    }
    assert.deepEqual(spans(v1), [['A', 0, 4], ['A', 4, 8], ['A', 8, 17]])
    assert.deepEqual(spans(v2), [['T', 2, 4], ['T', 4, 8], ['T', 8, 15]])
    assert.deepEqual(spans(a1), spans(v1))
    assert.equal(v1.clips[1]._st.i, 6, 'source in point kept')
    assert.equal(v1.clips[2]._st.i, 11)
    assert.equal(v1.clips[2]._st.o, 20)
}

// 3. a cut that starts at 0 and one that ends at the clip end need no razor on that edge
{
    const v1 = makeTrack('V1', [['A', 0, 10]]), a1 = makeTrack('A1', [['A', 0, 10]])
    const w = world([v1], [a1])
    const cuts = [[0, 2], [8, 10]]
    const r = w.call('nimbusSilenceCut', { cutsJson: cutsJson(cuts) })
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(spans(v1), [['A', 2, 8]])
    const s = w.call('nimbusSilenceShift', { cutsJson: cutsJson(cuts), type: 'video', index: 0 })
    assert.equal(s.data.verified, true)
    assert.deepEqual(spans(v1), [['A', 0, 6]])
}

// 4. a locked track holding clips after the first cut stops everything before any change
{
    const v1 = makeTrack('V1', [['A', 0, 10]]), v2 = makeTrack('V2', [['T', 1, 9]], { locked: true })
    const w = world([v1, v2], [])
    const r = w.call('nimbusSilenceCut', { cutsJson: cutsJson([[4, 5]]) })
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /V2 is locked/)
    assert.deepEqual(spans(v1), [['A', 0, 10]])
}

// 5. bad input is reported, not guessed
{
    const w = world([makeTrack('V1', [['A', 0, 10]])], [])
    assert.equal(w.call('nimbusSilenceCut', { cutsJson: '[[5,4]]' }).data.verified, false)
    assert.equal(w.call('nimbusSilenceCut', { cutsJson: '[[1,5],[4,6]]' }).data.verified, false)
    assert.equal(w.call('nimbusSilenceCut', { cutsJson: 'nope' }).data.verified, false)
    assert.match(w.call('nimbusSilenceShift', { cutsJson: '[[1,2]]', type: 'audio', index: 3 }).data.problems[0], /A4 does not exist/)
}

// 6. shift refuses while a clip still overlaps a cut; a write Premiere ignores is restored and reported
{
    const v1 = makeTrack('V1', [['A', 0, 10]])
    const w = world([v1], [])
    const s = w.call('nimbusSilenceShift', { cutsJson: cutsJson([[4, 5]]), type: 'video', index: 0 })
    assert.equal(s.data.verified, false)
    assert.match(s.data.problems[0], /still overlaps/)
    const frozen = makeTrack('V1', [['A', 0, 4], ['B', 5, 9]], { frozen: true })
    const w2 = world([frozen], [])
    const s2 = w2.call('nimbusSilenceShift', { cutsJson: cutsJson([[4, 5]]), type: 'video', index: 0 })
    assert.equal(s2.data.verified, false)
    assert.match(s2.data.problems[0], /could not move/)
}

// 7. duplicate: the copy is made, renamed and opened; the original is left alone
{
    const v1 = makeTrack('V1', [['A', 0, 10]])
    const w = world([v1], [])
    const r = w.call('nimbusSilenceDuplicate', { sequenceID: 'S1', newName: 'Edit (no silence)' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.name, 'Edit (no silence)')
    assert.equal(r.data.opened, true, JSON.stringify(r.data))
    assert.equal(w.project.activeSequence.sequenceID, 'S2')
    assert.equal(w.sequences[0].name, 'Edit')
}

console.log('Passed: silence (razor, delete, ripple shift, locked tracks, duplicate)')
