// host/nimbus/captions.jsx against a fake Premiere: bin + import, free-track choice, placement check, SRT caption track, removal.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

function build({ failOverwrite = false, noCaptionApi = false, lockedV2 = false } = {}) {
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
    const seq = { name: 'Edit', timebase: String(T / 25), videoTracks: coll([v1, mkTrack('V2', lockedV2)], 'numTracks'), audioTracks: coll([], 'numTracks'),
        captionTracks: coll([], 'numTracks') }
    if (!noCaptionApi) seq.createCaptionTrack = (pi, at) => { seq.captionTracks.push({ clips: coll([{}, {}, {}], 'numItems') }); return true }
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
console.log('Passed: editing captions (place, free track, SRT track, remove)')
