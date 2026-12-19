// nimbusMulticamApply (host/nimbus/multicam.jsx) against a fake Premiere with stacked camera tracks that really razor
// and whose clips have a writable `disabled` flag.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 25

function makeClip(track, name, s, e, inp = 0, opts = {}) {
    const st = { s, e, i: inp, o: inp + (e - s), off: false }
    const t = x => ({ seconds: x, ticks: String(Math.round(x * T)) })
    const clip = { name, _st: st, isSelected: () => false, getSpeed: () => 1,
        projectItem: { nodeId: 'n-' + name, getMediaPath: () => '/m/' + name } }
    for (const [prop, key] of [['start', 's'], ['end', 'e'], ['inPoint', 'i'], ['outPoint', 'o']])
        Object.defineProperty(clip, prop, { get: () => t(st[key]), set: v => { st[key] = Number(v.seconds) } })
    Object.defineProperty(clip, 'disabled', { get: () => st.off, set: v => { if (!opts.stuck) st.off = !!v } })
    return clip
}
function makeTrack(name, spec, opts = {}) {
    const track = { name, locked: !!opts.locked, isLocked() { return this.locked }, isMuted: () => false, isTargeted: () => true, clips: [] }
    Object.defineProperty(track.clips, 'numItems', { get() { return track.clips.length } })
    for (const [n, s, e] of spec) track.clips.push(makeClip(track, n, s, e, 0, opts))
    return track
}
const coll = tracks => Object.defineProperty(tracks, 'numTracks', { get() { return tracks.length } })

function world(video, opts = {}) {
    const seq = { name: 'Edit', timebase: String(T / FPS), videoTracks: coll(video), audioTracks: coll([]) }
    let razors = 0
    const razor = tr => ticks => {
        if (opts.brokenRazor) return
        const at = Number(ticks) / T
        const clip = tr.clips.find(c => c._st.s < at && c._st.e > at)
        if (!clip) return
        razors++
        const right = makeClip(tr, clip.name, at, clip._st.e, clip._st.i + (at - clip._st.s))
        right._st.off = clip._st.off
        clip._st.e = at; clip._st.o = clip._st.i + (at - clip._st.s)
        tr.clips.splice(tr.clips.indexOf(clip) + 1, 0, right)
    }
    const qeSeq = { getVideoTrackAt: i => ({ razor: razor(video[i]) }) }
    const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, qe: { project: { getActiveSequence: () => qeSeq } } }
    vm.runInNewContext(host(), ctx)
    return { run: plan => JSON.parse(ctx.mcpDispatch('nimbusMulticamApply', JSON.stringify({ planJson: JSON.stringify(plan) }))),
        razors: () => razors }
}
// What is on screen at time t: the topmost enabled clip, as { name } or null.
const shown = (video, t) => { for (let i = video.length - 1; i >= 0; i--) { const c = video[i].clips.find(c => !c._st.off && c._st.s <= t && t < c._st.e); if (c) return c.name } return null }
const off = tr => tr.clips.map(c => [c._st.s, c._st.e, c._st.off])

// 1. three stacked cameras, four shots: each shot shows exactly its camera, read back
{
    const video = [makeTrack('V1', [['A', 0, 60]]), makeTrack('V2', [['B', 0, 60]]), makeTrack('V3', [['W', 0, 60]])]
    const w = world(video)
    const plan = { cams: [0, 1, 2], segments: [{ start: 0, end: 3, cam: 2 }, { start: 3, end: 20, cam: 0 }, { start: 20, end: 35, cam: 1 }, { start: 35, end: 60, cam: 0 }] }
    const r = w.run(plan)
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(r.data.problems, [])
    assert.equal(r.data.switches, 3)
    for (const [t, want] of [[1, 'W'], [10, 'A'], [30, 'B'], [50, 'A'], [3.5, 'A'], [19.9, 'A'], [20.1, 'B'], [59.9, 'A']]) assert.equal(shown(video, t), want, 'at ' + t)
    // razors only where a camera is involved: V2 is not cut at 3 or 35 (it is off on both sides), V1 not cut at 3? (A starts at 3)
    assert.equal(video[1].clips.length, 3)       // 0-20 off, 20-35 on, 35-60 off
    assert.deepEqual(off(video[1]).map(x => x[2]), [true, false, true])
    assert.equal(video[2].clips.length, 2)       // wide: 0-3 on, rest off
    assert.equal(r.data.undoSteps, w.razors() + r.data.enabled + r.data.disabled)
    // second run changes nothing and still verifies
    const again = w.run(plan)
    assert.equal(again.data.verified, true)
    assert.equal(again.data.razors, 0)
    assert.equal(again.data.enabled + again.data.disabled, 0)
}

// 2. a cut range inside longer clips leaves the rest of the timeline alone
{
    const video = [makeTrack('V1', [['A', 0, 100]]), makeTrack('V2', [['B', 0, 100]])]
    const w = world(video)
    const r = w.run({ cams: [0, 1], segments: [{ start: 40, end: 50, cam: 0 }, { start: 50, end: 60, cam: 1 }] })
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.equal(shown(video, 10), 'B')           // outside the range: V2 untouched and on top
    assert.equal(video[1].clips[0]._st.off, false)
    assert.equal(shown(video, 45), 'A')
    assert.equal(shown(video, 55), 'B')
    assert.equal(shown(video, 80), 'B')
}

// 3. a camera with no footage in a shot is reported, not hidden
{
    const video = [makeTrack('V1', [['A', 0, 10]]), makeTrack('V2', [['B', 0, 30]])]
    const r = world(video).run({ cams: [0, 1], segments: [{ start: 0, end: 5, cam: 1 }, { start: 15, end: 20, cam: 0 }] })
    assert.equal(r.data.verified, false)
    assert.equal(r.data.uncovered.length, 1)
    assert.equal(r.data.uncovered[0].cam, 0)
}

// 4. problems stop the run before anything changes
{
    const video = [makeTrack('V1', [['A', 0, 30]]), makeTrack('V2', [['B', 0, 30]], { locked: true })]
    const w = world(video)
    const r = w.run({ cams: [0, 1], segments: [{ start: 0, end: 10, cam: 0 }, { start: 10, end: 20, cam: 1 }] })
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /V2 is locked/)
    assert.equal(w.razors(), 0)
    assert.equal(video[0].clips.length, 1)
    const r2 = w.run({ cams: [0, 5], segments: [{ start: 0, end: 10, cam: 0 }] })
    assert.match(r2.data.problems[0], /V6 does not exist/)
    const r3 = w.run({ cams: [0, 1], segments: [{ start: 0, end: 10, cam: 0 }, { start: 5, end: 15, cam: 1 }] })
    assert.match(r3.data.problems.join(' '), /overlap/)
    const r4 = w.run({ cams: [0, 1], segments: [{ start: 0, end: 10, cam: 7 }] })
    assert.match(r4.data.problems.join(' '), /not in the plan/)
    assert.equal(w.run({ cams: [0], segments: [{ start: 0, end: 1, cam: 0 }] }).success, false)
}

// 5. a razor that does nothing, and a clip that refuses to switch, are caught
{
    const video = [makeTrack('V1', [['A', 0, 30]]), makeTrack('V2', [['B', 0, 30]])]
    const r = world(video, { brokenRazor: true }).run({ cams: [0, 1], segments: [{ start: 0, end: 10, cam: 0 }, { start: 10, end: 20, cam: 1 }] })
    assert.equal(r.data.verified, false)
    assert.match(r.data.problems[0], /could not be verified/)
    const stuck = [makeTrack('V1', [['A', 0, 20]], { stuck: true }), makeTrack('V2', [['B', 0, 20]], { stuck: true })]
    const r2 = world(stuck).run({ cams: [0, 1], segments: [{ start: 0, end: 20, cam: 0 }] })
    assert.equal(r2.data.verified, false)
    assert.match(r2.data.problems.join(' '), /would not switch off/)
}

// 6. cuts on the frame grid: a time between frames lands on a frame
{
    const video = [makeTrack('V1', [['A', 0, 30]]), makeTrack('V2', [['B', 0, 30]])]
    const r = world(video).run({ cams: [0, 1], segments: [{ start: 0, end: 10.0, cam: 0 }, { start: 10.0, end: 30, cam: 1 }] })
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.deepEqual(video[0].clips.map(c => c._st.s), [0, 10])
}
console.log('Passed: editing multicam (razor stacked cameras, enable/disable per shot, verify)')
