// nimbusCutsApply (host/nimbus/cuts.jsx) against a fake Premiere timeline that really splits, deletes and moves clips.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 25

function Time() { this.seconds = 0; this.ticks = '0' }

// A clip with live start/end/in/out; remove() takes it out of its track.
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

function world(video, audio) {
    const seq = { name: 'Edit', timebase: String(T / FPS), videoTracks: coll(video), audioTracks: coll(audio) }
    const razor = tr => ticks => {
        const at = Number(ticks) / T
        const clip = tr.clips.find(c => c._st.s < at && c._st.e > at)
        if (!clip) return
        const right = makeClip(tr, clip.name, at, clip._st.e, clip._st.i + (at - clip._st.s))
        clip._st.e = at; clip._st.o = clip._st.i + (at - clip._st.s)
        tr.clips.splice(tr.clips.indexOf(clip) + 1, 0, right)
    }
    const qeSeq = { getVideoTrackAt: i => ({ razor: razor(video[i]) }), getAudioTrackAt: i => ({ razor: razor(audio[i]) }) }
    const ctx = { Time, app: { project: { activeSequence: seq }, enableQE() {} }, qe: { project: { getActiveSequence: () => qeSeq } } }
    vm.runInNewContext(host(), ctx)
    return { seq, ctx, run: plan => JSON.parse(ctx.mcpDispatch('nimbusCutsApply', JSON.stringify({ planJson: JSON.stringify(plan) }))) }
}
const spans = tr => tr.clips.map(c => [c.name, +c._st.s.toFixed(3), +c._st.e.toFixed(3)])

// 1. razor splits a clip, verified; an existing edit point is "none", not an error
{
    const v1 = makeTrack('V1', [['A', 0, 5], ['B', 5, 9]]), a1 = makeTrack('A1', [['A', 0, 5], ['B', 5, 9]])
    const w = world([v1], [a1])
    const r = w.run({ razors: [{ type: 'video', index: 0, time: 2 }, { type: 'audio', index: 0, time: 2 }, { type: 'video', index: 0, time: 5 }] })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(r.data.razors.map(x => x.status), ['cut', 'cut', 'none'])
    assert.equal(r.data.undoSteps, 2)
    assert.deepEqual(spans(v1), [['A', 0, 2], ['A', 2, 5], ['B', 5, 9]])
    assert.deepEqual(spans(a1), [['A', 0, 2], ['A', 2, 5], ['B', 5, 9]])
}

// 2. extract 3..7 on V1 and A1: razor both edges, remove inside, close the gap; V2 untouched
{
    const v1 = makeTrack('V1', [['A', 0, 5], ['B', 5, 9], ['C', 9, 12]]), a1 = makeTrack('A1', [['A', 0, 5], ['B', 5, 9], ['C', 9, 12]])
    const v2 = makeTrack('V2', [['T', 4, 6]])
    const w = world([v1, v2], [a1])
    const plan = { razors: [], removes: [], shifts: [] }
    for (const [type, index] of [['video', 0], ['audio', 0]]) {
        plan.razors.push({ type, index, time: 3 }, { type, index, time: 7 })
        plan.removes.push({ type, index, start: 3, end: 7 })
        plan.shifts.push({ type, index, start: 3, end: 7 })
    }
    const r = w.run(plan)
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(spans(v1), [['A', 0, 3], ['B', 3, 5], ['C', 5, 8]])
    assert.deepEqual(spans(a1), [['A', 0, 3], ['B', 3, 5], ['C', 5, 8]])
    assert.deepEqual(spans(v2), [['T', 4, 6]])
    assert.equal(v1.clips[2]._st.i, 0, 'in point kept when a clip moves')
    assert.equal(r.data.removed[0].count, 2)
    assert.equal(r.data.shifted[0].count, 2)
}

// 3. lift (no shift) leaves the gap
{
    const v1 = makeTrack('V1', [['A', 0, 5], ['B', 5, 9]])
    const w = world([v1], [])
    const r = w.run({ razors: [{ type: 'video', index: 0, time: 6 }], removes: [{ type: 'video', index: 0, start: 5, end: 6 }] })
    assert.equal(r.data.verified, true)
    assert.deepEqual(spans(v1), [['A', 0, 5], ['B', 6, 9]])
}

// 4. a locked track stops everything before any change
{
    const v1 = makeTrack('V1', [['A', 0, 5]]), a1 = makeTrack('A1', [['A', 0, 5]], { locked: true })
    const w = world([v1], [a1])
    const r = w.run({ razors: [{ type: 'video', index: 0, time: 2 }, { type: 'audio', index: 0, time: 2 }] })
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /A1 is locked/)
    assert.deepEqual(spans(v1), [['A', 0, 5]])
}

// 5. closing a gap with a clip in the way is refused (and nothing moves)
{
    const v1 = makeTrack('V1', [['A', 0, 5], ['B', 6, 9]])
    const w = world([v1], [])
    const r = w.run({ shifts: [{ type: 'video', index: 0, start: 4, end: 7 }] })
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /in the way/)
    assert.deepEqual(spans(v1), [['A', 0, 5], ['B', 6, 9]])
}

// 6. a time with no clip, and a missing track, are reported honestly
{
    const v1 = makeTrack('V1', [['A', 0, 5]])
    const w = world([v1], [])
    const r0 = w.run({ razors: [{ type: 'video', index: 0, time: 9 }] })
    assert.equal(r0.data.razors[0].status, 'none')
    const r1 = w.run({ razors: [{ type: 'video', index: 7, time: 1 }] })
    assert.equal(r1.data.verified, false)
    assert.match(r1.data.problems[0], /does not exist/)
}

// 7. no active sequence
{
    const ctx = { Time, app: { project: { activeSequence: null }, enableQE() {} } }
    vm.runInNewContext(host(), ctx)
    const r = JSON.parse(ctx.mcpDispatch('nimbusCutsApply', JSON.stringify({ planJson: '{}' })))
    assert.equal(r.success, false)
}
// 8. the native ripple hook (P04) is tried first; when it fails or is missing the rewrite closes the hole
for (const mode of ['native', 'fails', 'missing']) {
    const v1 = makeTrack('V1', [['A', 0, 5], ['B', 5, 9], ['C', 9, 12]])
    const w = world([v1], [])
    const calls = []
    if (mode === 'native') w.ctx._nimbusRippleClose = (seq, type, index, s, e) => {
        calls.push([type, index, s, e])
        v1.clips.filter(c => c._st.s >= e - 1e-6).forEach(c => { c._st.s -= e - s; c._st.e -= e - s })
        return { ok: true, method: 'remove_ripple', moved: 2, error: '' }
    }
    else if (mode === 'fails') w.ctx._nimbusRippleClose = () => ({ ok: false, method: '', moved: 0, error: 'nope' })
    else w.ctx._nimbusRippleClose = undefined
    const r = w.run({ razors: [{ type: 'video', index: 0, time: 3 }, { type: 'video', index: 0, time: 7 }],
        removes: [{ type: 'video', index: 0, start: 3, end: 7 }], shifts: [{ type: 'video', index: 0, start: 3, end: 7 }] })
    assert.equal(r.data.verified, true, mode + JSON.stringify(r.data))
    assert.deepEqual(spans(v1), [['A', 0, 3], ['B', 3, 5], ['C', 5, 8]], mode)
    assert.equal(r.data.razorForm, 'ticks')
    if (mode === 'native') { assert.deepEqual(calls, [['video', 0, 3, 7]]); assert.equal(r.data.rippleMethod, 'remove_ripple') }
    else assert.equal(r.data.rippleMethod, null)
}

console.log('Passed: cuts host (razor, remove, ripple shift, locks, verification)')
