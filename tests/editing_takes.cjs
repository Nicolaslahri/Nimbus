// nimbusTakesDuplicate / nimbusTakesApply (host/nimbus/takes.jsx) against a fake Premiere that really splits, deletes and moves clips.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 25

function Time() { this.seconds = 0; this.ticks = '0' }

function makeClip(track, name, s, e, inp = 0) {
    const st = { s, e, i: inp, o: inp + (e - s) }
    const t = x => ({ seconds: x, ticks: String(Math.round(x * T)) })
    const clip = { name, _st: st, isSelected: () => false, getSpeed: () => 1, disabled: false,
        projectItem: { nodeId: 'n-' + name, getMediaPath: () => '/m/' + name },
        remove: () => { const k = track.clips.indexOf(clip); if (k < 0) throw new Error('gone'); track.clips.splice(k, 1) } }
    for (const [prop, key] of [['start', 's'], ['end', 'e'], ['inPoint', 'i'], ['outPoint', 'o']])
        Object.defineProperty(clip, prop, { get: () => t(st[key]), set: v => { st[key] = Number(v.seconds) } })
    return clip
}
function makeTrack(name, spec, opts = {}) {
    const track = { name, locked: !!opts.locked, isLocked() { return this.locked }, isMuted: () => false, isTargeted: () => true, clips: [] }
    Object.defineProperty(track.clips, 'numItems', { get() { return track.clips.length } })
    for (const [n, s, e] of spec) track.clips.push(makeClip(track, n, s, e))
    return track
}
const coll = tracks => Object.defineProperty(tracks, 'numTracks', { get() { return tracks.length } })

function world(video, audio, opts = {}) {
    const seq = { name: 'Edit', sequenceID: 'S1', timebase: String(T / FPS), videoTracks: coll(video), audioTracks: coll(audio),
        clone() { if (opts.cloneFails) return false; seqs.push({ name: 'Edit copy', sequenceID: 'S2', timebase: seq.timebase, videoTracks: coll([]), audioTracks: coll([]) }); return true } }
    const seqs = [seq]
    Object.defineProperty(seqs, 'numSequences', { get() { return seqs.length } })
    const project = { sequences: seqs, activeSequence: seq, openSequence(id) { const s = seqs.find(x => x.sequenceID === id); if (!s || opts.openFails) return false; project.activeSequence = s; return true } }
    const razor = tr => ticks => {
        const at = Number(ticks) / T
        const clip = tr.clips.find(c => c._st.s < at && c._st.e > at)
        if (!clip) return
        const right = makeClip(tr, clip.name, at, clip._st.e, clip._st.i + (at - clip._st.s))
        clip._st.e = at; clip._st.o = clip._st.i + (at - clip._st.s)
        tr.clips.splice(tr.clips.indexOf(clip) + 1, 0, right)
    }
    const qeSeq = { getVideoTrackAt: i => ({ razor: razor(video[i]) }), getAudioTrackAt: i => ({ razor: razor(audio[i]) }) }
    const ctx = { Time, app: { project, enableQE() {} }, qe: { project: { getActiveSequence: () => qeSeq } } }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args)))
    return { seq, project, apply: ranges => call('nimbusTakesApply', { planJson: JSON.stringify({ ranges }) }),
        dup: name => call('nimbusTakesDuplicate', { newName: name }) }
}
const spans = tr => tr.clips.map(c => [c.name, +c._st.s.toFixed(3), +c._st.e.toFixed(3)])

// 1. two ranges on V1 + A1 (linked), a music bed on A2 runs under everything: all tracks ripple together, length verified
{
    const v1 = makeTrack('V1', [['talk', 0, 20]]), a1 = makeTrack('A1', [['talk', 0, 20]]), a2 = makeTrack('A2', [['music', 0, 20]])
    const w = world([v1], [a1, a2])
    const r = w.apply([{ start: 2, end: 5 }, { start: 10, end: 12 }])
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.equal(r.data.done, 2)
    assert.equal(r.data.removedSeconds, 5)
    assert.ok(Math.abs(r.data.lengthBefore - 20) < 1e-6 && Math.abs(r.data.lengthAfter - 15) < 1e-6, JSON.stringify(r.data))
    const want = [['talk', 0, 2], ['talk', 2, 7], ['talk', 7, 15]]
    assert.deepEqual(spans(v1), want)
    assert.deepEqual(spans(a1), want)
    assert.deepEqual(spans(a2).map(x => x[0]), ['music', 'music', 'music'])
    assert.equal(a1.clips[1]._st.i, 5, 'file time of the kept middle piece')
    assert.equal(a1.clips[2]._st.i, 12, 'file time of the kept last piece')
}

// 2. a range touching the end of the sequence (last take) and one at the very start
{
    const v1 = makeTrack('V1', [['a', 0, 6], ['b', 6, 10]])
    const w = world([v1], [])
    const r = w.apply([{ start: 0, end: 1 }, { start: 8, end: 10 }])
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(spans(v1), [['a', 0, 5], ['b', 5, 7]])
}

// 3. a whole clip inside a range is deleted, later clips close up
{
    const v1 = makeTrack('V1', [['a', 0, 4], ['b', 4, 7], ['c', 7, 10]])
    const w = world([v1], [])
    const r = w.apply([{ start: 4, end: 7 }])
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.equal(r.data.removedClips, 1)
    assert.deepEqual(spans(v1), [['a', 0, 4], ['c', 4, 7]])
}

// 4. a locked track that would drift out of sync stops everything before any change
{
    const v1 = makeTrack('V1', [['a', 0, 10]]), a1 = makeTrack('A1', [['a', 0, 10]], { locked: true })
    const w = world([v1], [a1])
    const r = w.apply([{ start: 2, end: 3 }])
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /A1 is locked/)
    assert.deepEqual(spans(v1), [['a', 0, 10]])
}

// 5. no ranges is a clean no-op; no sequence is an error
{
    const w = world([makeTrack('V1', [['a', 0, 10]])], [])
    const r = w.apply([])
    assert.equal(r.data.verified, true)
    const ctx = { Time, app: { project: { activeSequence: null }, enableQE() {} } }
    vm.runInNewContext(host(), ctx)
    const e = JSON.parse(ctx.mcpDispatch('nimbusTakesApply', JSON.stringify({ planJson: '{"ranges":[{"start":1,"end":2}]}' })))
    assert.equal(e.success, false)
    const e2 = JSON.parse(ctx.mcpDispatch('nimbusTakesDuplicate', JSON.stringify({ newName: 'x' })))
    assert.equal(e2.success, false)
}

// 6. duplicate: new sequence found by id, renamed, opened and verified; a refusing Premiere is reported
{
    const w = world([makeTrack('V1', [['a', 0, 10]])], [])
    const d = w.dup('Edit - best takes')
    assert.equal(d.success, true, JSON.stringify(d))
    assert.equal(d.data.verified, true, JSON.stringify(d.data))
    assert.equal(d.data.name, 'Edit - best takes')
    assert.equal(d.data.id, 'S2')
    assert.equal(w.project.activeSequence.sequenceID, 'S2')
    const bad = world([makeTrack('V1', [['a', 0, 10]])], [], { cloneFails: true }).dup('x')
    assert.equal(bad.success, false)
    const noOpen = world([makeTrack('V1', [['a', 0, 10]])], [], { openFails: true }).dup('x')
    assert.equal(noOpen.data.verified, false)
    assert.ok(noOpen.data.problems.length > 0)
}
console.log('Passed: takes host (multi-range ripple on all tracks, locks, duplicate, verification)')
