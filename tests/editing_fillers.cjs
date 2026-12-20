// nimbusFillersApply and nimbusFillersDuplicate (host/nimbus/fillers.jsx) against a fake Premiere that really razors,
// deletes, moves clips, adds audio transitions and clones sequences.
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
    const track = { name, locked: !!opts.locked, isLocked() { return this.locked }, isMuted: () => false, isTargeted: () => true, clips: [], transitions: [] }
    Object.defineProperty(track.clips, 'numItems', { get() { return track.clips.length } })
    Object.defineProperty(track.transitions, 'numItems', { get() { return track.transitions.length } })
    for (const [n, s, e] of spec) track.clips.push(makeClip(track, n, s, e))
    return track
}
const coll = tracks => Object.defineProperty(tracks, 'numTracks', { get() { return tracks.length } })

function world(video, audio, opts = {}) {
    const seq = { name: 'Edit', sequenceID: 'SEQ1', timebase: String(T / FPS), videoTracks: coll(video), audioTracks: coll(audio),
        getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080, videoFrameRate: { ticks: String(T / FPS) } }) }
    const razor = tr => ticks => {
        const at = Number(ticks) / T
        const clip = tr.clips.find(c => c._st.s < at && c._st.e > at)
        if (!clip) return
        const right = makeClip(tr, clip.name, at, clip._st.e, clip._st.i + (at - clip._st.s))
        clip._st.e = at; clip._st.o = clip._st.i + (at - clip._st.s)
        tr.clips.splice(tr.clips.indexOf(clip) + 1, 0, right)
    }
    const fades = []
    const qeAudio = i => ({ razor: razor(audio[i]), getItemAt: k => ({ addTransition: (tr, atStart, dur) => {
        if (opts.failFades) throw new Error('no handle')
        fades.push({ track: i, clip: k, atStart, dur, name: tr.name }); audio[i].transitions.push({ name: tr.name, start: audio[i].clips[k]._st.s })
    } }) })
    const qeSeq = { getVideoTrackAt: i => ({ razor: razor(video[i]) }), getAudioTrackAt: qeAudio }
    const sequences = [seq]
    Object.defineProperty(sequences, 'numSequences', { get() { return sequences.length } })
    let n = 1
    seq.clone = () => { const c = JSON.parse(JSON.stringify({ name: seq.name })); sequences.push({ name: c.name + ' Copy', sequenceID: 'SEQ' + (++n), timebase: seq.timebase }); return true }
    const project = { activeSequence: seq, sequences, openSequence: id => { project.activeSequence = sequences.find(s => s.sequenceID === id) || project.activeSequence; return true } }
    const ctx = { Time, app: { project, enableQE() {} },
        qe: { project: { getActiveSequence: () => qeSeq, getAudioTransitionByName: name => (name === 'Constant Power' ? { name } : null) } } }
    vm.runInNewContext(host(), ctx)
    if (opts.rewrite) ctx._nimbusRippleClose = undefined   // force the rewrite fallback (no native ripple)
    const run = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args)))
    return { seq, fades, project, apply: plan => run('nimbusFillersApply', { planJson: JSON.stringify(plan) }), dup: suffix => run('nimbusFillersDuplicate', { suffix }) }
}
const spans = tr => tr.clips.map(c => [c.name, +c._st.s.toFixed(3), +c._st.e.toFixed(3)])
const both = (ranges, fadeFrames = 1) => ({ ranges, fadeFrames, tracks: [{ type: 'video', index: 0 }, { type: 'audio', index: 0 }] })

// 1. two ranges cut from a linked pair: razor, delete, one move per clip, holes closed on both tracks, music untouched elsewhere
for (const rewrite of [true, false]) {
    const v1 = makeTrack('V1', [['A', 0, 10], ['B', 10, 20]]), a1 = makeTrack('A1', [['A', 0, 10], ['B', 10, 20]])
    const w = world([v1], [a1], { rewrite })
    const r = w.apply(both([{ start: 2, end: 2.6 }, { start: 12, end: 12.4 }]))
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(spans(v1), [['A', 0, 2], ['A', 2, 9.4], ['B', 9.4, 11.4], ['B', 11.4, 19]])
    assert.deepEqual(spans(a1), spans(v1))
    assert.equal(+r.data.removedSeconds.toFixed(3), 1.0)
    assert.equal(v1.clips[1]._st.i.toFixed(3), '2.600', 'in point kept when a piece moves')
    if (rewrite) { assert.equal(r.data.movedClips, 6, 'three moved pieces per track, each moved once'); assert.equal(r.data.rippleMethod, null) }
    else { assert.ok(r.data.movedClips >= 6, 'native ripple closes range by range'); assert.ok(r.data.rippleMethod, 'native method reported') }
    assert.equal(r.data.razorForm, 'ticks', 'the razor form that verified is reported')
    // crossfades: one per join on the audio track only, Constant Power, at the start of the following piece, right to left
    assert.equal(w.fades.length, 2)
    assert.deepEqual(w.fades.map(f => f.clip), [3, 1])
    assert.ok(w.fades.every(f => f.atStart === true && f.name === 'Constant Power' && f.track === 0))
    assert.equal(r.data.fades.applied, 2)
    assert.equal(a1.transitions.length, 2)
    assert.equal(v1.transitions.length, 0)
}

// 2. a locked track stops everything before any change
{
    const v1 = makeTrack('V1', [['A', 0, 10]]), a1 = makeTrack('A1', [['A', 0, 10]], { locked: true })
    const w = world([v1], [a1])
    const r = w.apply(both([{ start: 2, end: 2.5 }]))
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /A1 is locked/)
    assert.deepEqual(spans(v1), [['A', 0, 10]])
}

// 3. a missing track and bad ranges are reported, not thrown
{
    const w = world([makeTrack('V1', [['A', 0, 10]])], [makeTrack('A1', [['A', 0, 10]])])
    assert.match(w.apply({ ranges: [{ start: 1, end: 2 }], tracks: [{ type: 'audio', index: 5 }], fadeFrames: 1 }).data.problems[0], /A6 does not exist/)
    assert.match(w.apply(both([{ start: 1, end: 2 }, { start: 1.5, end: 3 }])).data.problems[0], /overlap/)
    assert.match(w.apply(both([])).data.problems[0], /nothing to cut/)
}

// 4. a range at the very start or end of a clip, and one that spans a cut between two clips
{
    const a1 = makeTrack('A1', [['A', 0, 5], ['B', 5, 10]]), v1 = makeTrack('V1', [['A', 0, 5], ['B', 5, 10]])
    const w = world([v1], [a1])
    const r = w.apply(both([{ start: 0, end: 0.4 }, { start: 4.8, end: 5.4 }], 0))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(spans(a1), [['A', 0, 4.4], ['B', 4.4, 9.0]])
    assert.equal(w.fades.length, 0, 'fadeFrames 0 adds none')
}

// 5. a failing crossfade is reported but the cuts stay verified
{
    const v1 = makeTrack('V1', [['A', 0, 10]]), a1 = makeTrack('A1', [['A', 0, 10]])
    const w = world([v1], [a1], { failFades: true })
    const r = w.apply(both([{ start: 3, end: 3.52 }]))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.equal(r.data.fades.failed, 1)
    assert.equal(r.data.fades.applied, 0)
    assert.match(r.data.fades.note, /no handle/)
    assert.deepEqual(spans(a1), [['A', 0, 3], ['A', 3, 9.48]])
}

// 6. joins whose neighbouring pieces are shorter than one frame of fade are skipped, not failed
{
    const v1 = makeTrack('V1', [['A', 0, 10]]), a1 = makeTrack('A1', [['A', 0, 10]])
    const w = world([v1], [a1])
    const r = w.apply(both([{ start: 0.04, end: 0.4 }], 3))      // left piece is 1 frame long: half a frame of room
    assert.equal(r.data.verified, true)
    assert.equal(r.data.fades.skipped, 1)
    assert.equal(w.fades.length, 0)
}

// 7. duplicate: the copy is made, named, opened and reported; the original id differs
{
    const w = world([makeTrack('V1', [['A', 0, 10]])], [makeTrack('A1', [['A', 0, 10]])])
    const r = w.dup(' - no fillers')
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.sourceName, 'Edit')
    assert.equal(r.data.name, 'Edit - no fillers')
    assert.equal(r.data.active, true)
    assert.notEqual(r.data.id, r.data.sourceId)
    assert.equal(w.project.activeSequence.name, 'Edit - no fillers')
}

// 8. duplicate with no sequence open
{
    const w = world([], [])
    w.project.activeSequence = null
    assert.equal(w.dup(' - x').success, false)
    assert.equal(w.apply(both([{ start: 1, end: 2 }])).success, false)
}
console.log('Passed: editing fillers (razor, delete, ripple, crossfades, duplicate)')
