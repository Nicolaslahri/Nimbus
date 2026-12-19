// nimbusTransitionsInspect / Apply / Remove / Installed (host/nimbus/transitions.jsx) against a fake Premiere + QE object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 30
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

let nodeCounter = 0
function makeTrack(name, clipSpecs, opts = {}) {
    const track = { name, transitions: coll([], 'numItems'), locked: !!opts.locked }
    track.isLocked = () => track.locked
    track.clips = coll(clipSpecs.map(c => ({
        name: c.name, start: t(c.start), end: t(c.end), inPoint: t(c.inPoint || 0), outPoint: t(c.outPoint !== undefined ? c.outPoint : c.end - c.start),
        getSpeed: () => c.speed || 1,
        projectItem: { getMediaPath: () => c.path || ('D:/' + c.name + '.mov'), getMediaDuration: () => (c.media === undefined ? t(20) : c.media === null ? null : t(c.media)) }
    })), 'numItems')
    return track
}
function addDomTransition(track, name, start, end) {
    const tr = { displayName: name, name, matchName: name, nodeId: 'tr-' + (++nodeCounter), start: t(start), end: t(end) }
    tr.remove = () => { const i = track.transitions.indexOf(tr); track.transitions.splice(i, 1); return 0 }
    track.transitions.push(tr)
    return tr
}
// QE track: clips plus (as QE does) a separate item for each transition, so QE indexes differ from DOM indexes
function qeTrackFor(track, behaviour) {
    const items = () => {
        const out = []
        for (let i = 0; i < track.clips.length; i++) {
            const c = track.clips[i]
            out.push({ type: 'Clip', name: c.name, start: { secs: c.start.seconds }, end: { secs: c.end.seconds }, addTransition(tr, addToStart, dur) {
                if (behaviour.reject) return false
                const [ss, ff] = String(dur).split('.')
                const d = Number(ss) + Number(ff) / FPS
                behaviour.calls.push({ tr: tr.name, addToStart, dur, d, clip: c.name })
                const cut = addToStart ? c.start.seconds : c.end.seconds
                if (behaviour.edge) addDomTransition(track, tr.name, addToStart ? cut : cut - d, addToStart ? cut + d : cut)
                else addDomTransition(track, tr.name, cut - d / 2, cut + d / 2)
                return true
            } })
            if (i < track.clips.length - 1 && track.transitions.some(x => Math.abs(x.start.seconds + (x.end.seconds - x.start.seconds) / 2 - c.end.seconds) < 0.01)) out.push({ type: 'Transition', name: 'x', start: { secs: c.end.seconds } })
        }
        return out
    }
    return { get numItems() { return items().length }, getItemAt: i => items()[i] }
}

function build(videoClips, opts = {}) {
    const behaviour = { calls: [], reject: false, edge: false }
    const v1 = makeTrack('V1', videoClips, opts)
    const a1 = makeTrack('A1', [{ name: 'AA', start: 0, end: 5 }, { name: 'AB', start: 5, end: 9 }])
    const seq = { name: 'S', sequenceID: 'S1', timebase: String(T / FPS), end: String(9 * T), getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
        videoTracks: coll([v1], 'numTracks'), audioTracks: coll([a1], 'numTracks') }
    const qeTracks = { v: [qeTrackFor(v1, behaviour)], a: [qeTrackFor(a1, behaviour)] }
    const catalogs = { video: opts.videoCatalog || 'Cross Dissolve|Dip to Black|Film Dissolve', audio: 'Constant Power|Constant Gain' }
    const byName = (list, n) => String(list).split('|').indexOf(n) >= 0 ? { name: n } : null
    const qe = { project: {
        getActiveSequence: () => ({ getVideoTrackAt: i => qeTracks.v[i], getAudioTrackAt: i => qeTracks.a[i] }),
        getVideoTransitionByName: n => byName(catalogs.video, n), getAudioTransitionByName: n => byName(catalogs.audio, n),
        getVideoTransitionList: () => catalogs.video, getAudioTransitionList: () => catalogs.audio } }
    const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, qe, Time: function () { this.seconds = 0 } }
    vm.runInNewContext(host(), ctx)
    return { ctx, v1, a1, behaviour, call: (fn, spec) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify({ specJson: JSON.stringify(spec || {}) }))) }
}

const CLIPS = [
    { name: 'A', start: 0, end: 5, inPoint: 2, outPoint: 7, media: 10 },       // 2 s head, 3 s tail
    { name: 'B', start: 5, end: 9, inPoint: 0, outPoint: 4, media: 4.2 },      // 0 head, 0.2 s tail
    { name: 'C', start: 9, end: 12, path: 'D:/logo.png' },                    // still: unlimited
    { name: 'D', start: 12, end: 14, inPoint: 4, outPoint: 8, speed: 2, media: 12 },   // 2x: 4/2 = 2 s head, (12-8)/2 = 2 s tail
    { name: 'E', start: 14, end: 15, media: null }]                            // media length unreadable

// ---- inspect
{
    const { call, v1 } = build(CLIPS)
    addDomTransition(v1, 'Cross Dissolve', 4.5, 5.5)
    const r = call('nimbusTransitionsInspect', { kinds: ['video', 'audio'] })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.fps, FPS)
    assert.equal(r.data.qe, true)
    const c = r.data.tracks.video[0].clips
    assert.deepEqual([c[0].head, c[0].tail], [2, 3])
    assert.deepEqual([c[1].head, c[1].tail.toFixed(1)], [0, '0.2'])
    assert.equal(c[2].still, true)
    assert.ok(c[2].head > 1000 && c[2].tail > 1000)
    assert.deepEqual([c[3].head, c[3].tail, c[3].speed], [2, 2, 2])
    assert.equal(c[4].tail, null)
    assert.equal(r.data.tracks.video[0].transitions[0].name, 'Cross Dissolve')
    assert.equal(r.data.tracks.video[0].transitions[0].start, 4.5)
    assert.equal(r.data.tracks.audio[0].clips.length, 2)
    assert.equal(r.data.tracks.video[0].locked, false)
    assert.equal(call('nimbusTransitionsInspect', { kinds: ['video'] }).data.tracks.audio.length, 0)
}

// ---- apply: two cuts, latest first, centred, verified; QE indexes shift (transition items) without breaking the second
{
    const { call, v1, behaviour } = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }, { name: 'C', start: 9, end: 14 }])
    const r = call('nimbusTransitionsApply', { items: [
        { kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'Cross Dissolve', frames: 30, clipName: 'A' },
        { kind: 'video', track: 0, time: 9, start: 5, side: 'end', name: 'Film Dissolve', frames: 15, clipName: 'B' }] })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.applied, 2)
    assert.equal(v1.transitions.length, 2)
    const byTime = {}
    r.data.results.forEach(x => { byTime[x.time] = x })
    assert.equal(byTime[5].ok, true)
    assert.equal(byTime[5].frames, 30)
    assert.equal(byTime[5].alignment, 'center')
    assert.equal(byTime[5].verified, true)
    assert.equal(byTime[9].name, 'Film Dissolve')
    assert.equal(byTime[9].frames, 15)
    assert.deepEqual(behaviour.calls.map(c => c.clip), ['B', 'A'])          // latest first
    assert.equal(behaviour.calls[1].dur, '1.00')                           // QE wants SS.FF
    assert.equal(behaviour.calls[0].dur, '0.15')
    assert.equal(behaviour.calls[0].addToStart, false)
}

// ---- apply: replace removes the old transition first
{
    const { call, v1 } = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }])
    addDomTransition(v1, 'Cross Dissolve', 4.8, 5.2)
    const r = call('nimbusTransitionsApply', { items: [{ kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'Dip to Black', frames: 30, clipName: 'A', replace: true }] })
    assert.equal(r.data.applied, 1, JSON.stringify(r))
    assert.equal(r.data.results[0].replaced, 'Cross Dissolve')
    assert.equal(v1.transitions.length, 1)
    assert.equal(v1.transitions[0].displayName, 'Dip to Black')
}

// ---- apply: edge (one-sided) at the clip start, and honest failures
{
    const { call, v1, behaviour } = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }])
    behaviour.edge = true
    const r = call('nimbusTransitionsApply', { items: [{ kind: 'video', track: 0, time: 0, start: 0, side: 'start', name: 'Dip to Black', frames: 15, clipName: 'A', edge: true }] })
    assert.equal(r.data.applied, 1, JSON.stringify(r))
    assert.equal(behaviour.calls[0].addToStart, true)
    assert.equal(r.data.results[0].edge, true)
    assert.equal(v1.transitions[0].end.seconds, 0.5)
    behaviour.edge = false
    const bad = call('nimbusTransitionsApply', { items: [
        { kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'Star Wipe', frames: 30, clipName: 'A' },
        { kind: 'video', track: 0, time: 5, start: 99, side: 'end', name: 'Cross Dissolve', frames: 30, clipName: 'Z' },
        { kind: 'video', track: 3, time: 5, start: 0, side: 'end', name: 'Cross Dissolve', frames: 30, clipName: 'A' }] })
    assert.equal(bad.success, true)
    assert.equal(bad.data.applied, 0)
    const errs = bad.data.results.map(x => x.error).join(' | ')
    assert.match(errs, /not installed/)
    assert.match(errs, /moved or is gone/)
    assert.match(errs, /does not exist/)
    behaviour.reject = true
    const rej = call('nimbusTransitionsApply', { items: [{ kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'Cross Dissolve', frames: 30, clipName: 'A' }] })
    assert.equal(rej.data.applied, 0)
    assert.match(rej.data.results[0].error, /rejected/)
}

// ---- apply: locked track, case-insensitive catalog match, audio
{
    const { call } = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }], { locked: true })
    const r = call('nimbusTransitionsApply', { items: [{ kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'Cross Dissolve', frames: 30, clipName: 'A' }] })
    assert.match(r.data.results[0].error, /locked/)
    const b = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }])
    const lc = b.call('nimbusTransitionsApply', { items: [{ kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'cross dissolve', frames: 30, clipName: 'A' }] })
    assert.equal(lc.data.applied, 1, JSON.stringify(lc))
    assert.equal(lc.data.results[0].name, 'Cross Dissolve')
    const au = b.call('nimbusTransitionsApply', { items: [{ kind: 'audio', track: 0, time: 5, start: 0, side: 'end', name: 'Constant Power', frames: 15, clipName: 'AA' }] })
    assert.equal(au.data.applied, 1, JSON.stringify(au))
    assert.equal(b.a1.transitions.length, 1)
    assert.equal(b.ctx.app.project.activeSequence.audioTracks[0].transitions[0].displayName, 'Constant Power')
    assert.equal(b.call('nimbusTransitionsApply', { items: [] }).data.applied, 0)
}

// ---- remove: by time, verified by count; a vanished transition is reported
{
    const { call, v1 } = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }, { name: 'C', start: 9, end: 14 }])
    addDomTransition(v1, 'Cross Dissolve', 4.5, 5.5)
    addDomTransition(v1, 'Film Dissolve', 8.5, 9.5)
    const r = call('nimbusTransitionsRemove', { items: [{ kind: 'video', track: 0, start: 4.5, end: 5.5 }, { kind: 'video', track: 0, start: 8.5, end: 9.5 }, { kind: 'video', track: 0, start: 20, end: 21 }] })
    assert.equal(r.data.removed, 2, JSON.stringify(r))
    assert.equal(r.data.failed, 1)
    assert.equal(v1.transitions.length, 0)
    assert.match(r.data.results.filter(x => !x.ok)[0].error, /no longer there/)
    const locked = build([{ name: 'A', start: 0, end: 5 }, { name: 'B', start: 5, end: 9 }], { locked: true })
    addDomTransition(locked.v1, 'Cross Dissolve', 4.5, 5.5)
    assert.match(locked.call('nimbusTransitionsRemove', { items: [{ kind: 'video', track: 0, start: 4.5, end: 5.5 }] }).data.results[0].error, /locked/)
}

// ---- installed list, and no QE
{
    const { call, ctx } = build([{ name: 'A', start: 0, end: 5 }])
    const r = call('nimbusTransitionsInstalled')
    assert.deepEqual(r.data.video, ['Cross Dissolve', 'Dip to Black', 'Film Dissolve'])
    assert.deepEqual(r.data.audio, ['Constant Power', 'Constant Gain'])
    ctx.qe = undefined
    assert.equal(call('nimbusTransitionsApply', { items: [{ kind: 'video', track: 0, time: 5, start: 0, side: 'end', name: 'Cross Dissolve', frames: 30 }] }).success, false)
    ctx.app.project.activeSequence = null
    assert.equal(call('nimbusTransitionsInspect', {}).success, false)
}
console.log('Passed: transitions (handles, apply, replace, edges, remove, installed)')
