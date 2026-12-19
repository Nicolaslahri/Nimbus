// host/nimbus/captions.jsx against a fake Premiere: bin + import, free-track choice, placement check, SRT caption track, removal.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

function build({ failOverwrite = false, noCaptionApi = false, lockedV2 = false, stuckRemove = false, unreadable = false } = {}) {
    const project = { rootItem: null }
    const bin = name => {
        const b = { name, type: 'BIN', children: coll([], 'numItems'), createBin(n) { const nb = bin(n); this.children.push(nb); return nb } }
        return b
    }
    project.rootItem = bin('root')
    project.importFiles = (paths, suppress, target) => { for (const p of paths) target.children.push({ name: p.split('/').pop(), type: 'CLIP', getMediaPath: () => p, nodeId: 'n' + p }); return true }
    const mkTrack = (name, locked = false) => {
        const tr = { name, clips: coll([], 'numItems'), isLocked: () => locked }
        tr.overwriteClip = (pi, time) => {
            if (failOverwrite) throw new Error('overwrite refused')
            const s = Number(time.seconds !== undefined ? time.seconds : time)
            const c = { name: pi.name, start: t(s), end: t(s + 5), projectItem: pi }
            c.remove = () => { tr.clips.splice(tr.clips.indexOf(c), 1) }
            tr.clips.push(c)
            return true
        }
        return tr
    }
    const v1 = mkTrack('V1')
    v1.clips.push({ name: 'Interview', start: t(0), end: t(20), remove() {} })
    const capTracks = coll([], 'numTracks')
    const seq = { name: 'Edit', timebase: String(T / 25), videoTracks: coll([v1, mkTrack('V2', lockedV2)], 'numTracks'), audioTracks: coll([], 'numTracks'),
        captionTracks: capTracks }
    if (!noCaptionApi) seq.createCaptionTrack = (pi, at) => {
        const tr = { name: 'Captions', clips: coll([], 'numItems') }
        for (let i = 0; i < 3; i++) {
            const c = { name: 'cue' + i, projectItem: { name: pi.name } }
            c.remove = () => { if (stuckRemove) throw new Error('cannot remove'); tr.clips.splice(tr.clips.indexOf(c), 1) }
            tr.clips.push(c)
        }
        capTracks.push(tr)
        return true
    }
    if (unreadable) Object.defineProperty(seq, 'captionTracks', { get() { throw new Error('not readable') } })
    project.activeSequence = seq
    const ctx = {
        app: { project, enableQE() {} },
        qe: { project: { getActiveSequence: () => ({ addTracks: () => { seq.videoTracks.push(mkTrack('V' + (seq.videoTracks.length + 1))) } }) } },
        ProjectItemType: { BIN: 'BIN', CLIP: 'CLIP' },
        Time: function () { this.seconds = 0; this.ticks = '0' },
        File: function (p) { this.exists = !/missing/.test(p); this.fsName = p }
    }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
    return { ctx, call, seq, project, v1 }
}

// 1. place: imports into "Nimbus Graphics", picks the first free track above V1, verifies
{
    const { call, seq, project } = build()
    const items = [{ path: '/g/nimbus-captions-yellow-a.mov', start: 1, end: 6 }, { path: '/g/nimbus-captions-yellow-b.mov', start: 10, end: 15 }]
    const r = call('nimbusCaptionsPlace', { itemsJson: JSON.stringify(items), binName: 'Nimbus Graphics', trackFrom: 1 })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.track, 1)
    assert.equal(r.data.verified, true)
    assert.equal(r.data.verifiedCount, 2)
    assert.equal(r.data.bin, 'Nimbus Graphics')
    assert.equal(seq.videoTracks[1].clips.length, 2)
    const bin = project.rootItem.children[0]
    assert.equal(bin.name, 'Nimbus Graphics')
    assert.equal(bin.children.length, 2)
    // running again reuses the bin and the imported items
    const r2 = call('nimbusCaptionsPlace', { itemsJson: JSON.stringify([items[0]]), binName: 'Nimbus Graphics', trackFrom: 1 })
    assert.equal(project.rootItem.children.length, 1)
    assert.equal(bin.children.length, 2)
    assert.equal(r2.data.track, 2, 'V2 is busy at 1-6 s, so a new track on top is added')
    assert.equal(seq.videoTracks.length, 3)
}

// 2. a track that is not free is skipped and trackFrom is respected
{
    const { call, seq } = build({ lockedV2: true })
    const r = call('nimbusCaptionsPlace', { itemsJson: JSON.stringify([{ path: '/g/nimbus-captions-w-a.mov', start: 0, end: 4 }]), trackFrom: 0 })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.track, 2, 'V1 busy, V2 locked: add V3')
    assert.equal(seq.videoTracks.length, 3)
}

// 3. failures are reported, never claimed
{
    const { call } = build({ failOverwrite: true })
    const r = call('nimbusCaptionsPlace', { itemsJson: JSON.stringify([{ path: '/g/nimbus-captions-w-a.mov', start: 2, end: 4 }]), trackFrom: 1 })
    assert.equal(r.success, true)
    assert.equal(r.data.verified, false)
    assert.match(r.data.placed[0].error, /overwrite refused/)
    const m = build().call('nimbusCaptionsPlace', { itemsJson: JSON.stringify([{ path: '/g/missing.mov', start: 0, end: 1 }]) })
    assert.equal(m.success, false)
    assert.match(m.error, /could not import/)
    assert.equal(build().call('nimbusCaptionsPlace', { itemsJson: '[]' }).success, false)
}

// 4. native caption track from SRT
{
    const { call, seq } = build()
    const r = call('nimbusCaptionsTrackFromSrt', { srtPath: '/g/x.srt', startSeconds: 0, format: 'subtitle' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true)
    assert.equal(r.data.tracksAfter, 1)
    assert.equal(r.data.cues, 3)
    assert.equal(seq.captionTracks.length, 1)
    const old = build({ noCaptionApi: true }).call('nimbusCaptionsTrackFromSrt', { srtPath: '/g/x.srt' })
    assert.equal(old.success, false)
    assert.match(old.error, /22/)
}

// 5. remove: only our clips, only inside the range, read back
{
    const { call, seq } = build()
    call('nimbusCaptionsPlace', { itemsJson: JSON.stringify([{ path: '/g/nimbus-captions-a.mov', start: 1, end: 6 }, { path: '/g/nimbus-captions-b.mov', start: 12, end: 17 }]), trackFrom: 1 })
    const peek = call('nimbusCaptionsRemove', { remove: false })
    assert.equal(peek.data.found, 2)
    assert.equal(peek.data.removed, 0)
    const part = call('nimbusCaptionsRemove', { remove: true, fromSec: 0, toSec: 8 })
    assert.equal(part.data.found, 1)
    assert.equal(part.data.removed, 1)
    assert.equal(part.data.remaining, 0)
    assert.equal(seq.videoTracks[1].clips.length, 1)
    assert.equal(seq.videoTracks[0].clips.length, 1, 'the interview clip is never touched')
    const all = call('nimbusCaptionsRemove', { remove: true })
    assert.equal(all.data.removed, 1)
    assert.equal(seq.videoTracks[1].clips.length, 0)
}

// 6. probe: only typeof and counts, nothing changed
{
    const { call, seq } = build()
    const r = call('nimbusCaptionsProbe', {})
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.createCaptionTrack, 'function')
    assert.equal(r.data.supported, true)
    assert.equal(r.data.captionTrackCount, 0)
    assert.equal(r.data.importFiles, 'function')
    assert.equal(seq.captionTracks.length, 0)
    const none = build({ noCaptionApi: true }).call('nimbusCaptionsProbe', {})
    assert.equal(none.data.createCaptionTrack, 'undefined')
    assert.equal(none.data.supported, false)
}

// 7. apply SRT: import into Nimbus Captions, create the track, read back
{
    const { call, seq, project } = build()
    const r = call('nimbusCaptionsApplySrt', { srtPath: '/c/.applied/nimbus-captions-Edit-aaaa.srt', startSeconds: 0, format: 'subtitle', replace: true })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true)
    assert.equal(r.data.tracksBefore, 0)
    assert.equal(r.data.tracksAfter, 1)
    assert.equal(r.data.cues, 3)
    assert.equal(r.data.replaced, 0)
    assert.equal(r.data.bin, 'Nimbus Captions')
    assert.equal(project.rootItem.children[0].name, 'Nimbus Captions')
    assert.equal(seq.captionTracks.length, 1)

    // a second apply replaces our previous track: its clips go, a new track comes
    const r2 = call('nimbusCaptionsApplySrt', { srtPath: '/c/.applied/nimbus-captions-Edit-bbbb.srt', replace: true })
    assert.equal(r2.data.verified, true, JSON.stringify(r2))
    assert.equal(r2.data.replaced, 1)
    assert.equal(r2.data.removedClips, 3)
    assert.equal(r2.data.staleLeft, 0)
    assert.equal(r2.data.undoSteps, 4)
    assert.equal(seq.captionTracks.length, 2)
    assert.equal(seq.captionTracks[0].clips.length, 0)
    assert.equal(seq.captionTracks[1].clips.length, 3)

    // replace=false leaves the old one alone
    const r3 = call('nimbusCaptionsApplySrt', { srtPath: '/c/.applied/nimbus-captions-Edit-cccc.srt', replace: false })
    assert.equal(r3.data.removedClips, 0)
    assert.equal(seq.captionTracks[1].clips.length, 3)
}

// 8. apply SRT: honest about what it could not do
{
    const stuck = build({ stuckRemove: true })
    stuck.call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-a.srt', replace: true })
    const r = stuck.call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-b.srt', replace: true })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.staleLeft, 1, 'the old track could not be emptied: say so')
    assert.equal(r.data.replaced, 0)

    const foreign = build()
    foreign.seq.captionTracks.push({ name: 'English', clips: Object.defineProperty([{ name: 'x', projectItem: { name: 'client.srt' }, remove() { throw new Error('must not touch') } }], 'numItems', { get() { return 1 } }) })
    const r2 = foreign.call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-a.srt', replace: true })
    assert.equal(r2.data.removedClips, 0, 'caption tracks we did not make are never touched')
    assert.equal(foreign.seq.captionTracks.length, 2)

    const unreadable = build({ unreadable: true }).call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-a.srt', replace: true })
    assert.equal(unreadable.success, true)
    assert.equal(unreadable.data.verified, false)
    assert.equal(unreadable.data.readable, false)

    const none = build({ noCaptionApi: true }).call('nimbusCaptionsApplySrt', { srtPath: '/c/x.srt' })
    assert.equal(none.success, false)
    assert.match(none.error, /cannot create caption tracks/)
    const missing = build().call('nimbusCaptionsApplySrt', { srtPath: '/c/missing.srt' })
    assert.equal(missing.success, false)
    assert.match(missing.error, /could not import/)
}

// 9. createCaptionTrack that throws on the number form is retried with a Time object, once; a normal return is never retried
{
    const b = build()
    let calls = 0
    b.seq.createCaptionTrack = (pi, at, fmt) => {
        calls++
        if (typeof at === 'number') throw new Error('bad time')
        b.seq.captionTracks.push({ name: 'Captions', clips: Object.assign([{}, {}], { numItems: 2 }) })
        return true
    }
    const r = b.call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-a.srt', replace: false })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.how, 'time')
    assert.equal(r.data.verified, true)
    assert.equal(calls, 2)
    const never = build()
    never.seq.createCaptionTrack = () => { throw new Error('nope') }
    const f = never.call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-a.srt' })
    assert.equal(f.success, false)
    assert.match(f.error, /nope/)
    const once = build()
    let n = 0
    once.seq.createCaptionTrack = () => { n++; return false }
    once.call('nimbusCaptionsApplySrt', { srtPath: '/c/nimbus-captions-a.srt' })
    assert.equal(n, 1, 'a call that returns is never repeated')
}
console.log('Passed: editing captions (place, free track, SRT track, apply SRT, probe, remove)')
