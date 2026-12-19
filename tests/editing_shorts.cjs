// host/nimbus/shorts.jsx against a fake Premiere object model: ranges copied with createSubsequence, resized, scaled.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

let nextId = 1
const prop = (name, value, extra = {}) => Object.assign({ displayName: name, _v: value, _tv: false,
    getValue() { return this._v }, setValue(v) { this._v = v; return 0 }, isTimeVarying() { return this._tv } }, extra)
// media: '3840 x 2160' or '' for graphics; path '' for a title
function mkClip(name, s, e, media = '1920 x 1080', path = 'D:/' + name + '.mov', scale = 100) {
    const motion = { displayName: 'Motion', properties: coll([prop('Position', [0.5, 0.5]), prop('Scale', scale), prop('Uniform Scale', true)], 'numItems') }
    return { name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), components: coll([motion], 'numItems'),
        isSelected: () => false,
        projectItem: { nodeId: 'n-' + name, name, getMediaPath: () => path, isSequence: () => false,
            getMediaColumnData: k => (k === 'Column.Intrinsic.VideoInfo' ? media : '') } }
}
const mkTrack = clips => ({ name: 'T', clips: coll(clips, 'numItems') })
let projectSequences, active
function mkSeq(name, w, h, vclips, aclips = [], fps = 30, seconds = 600) {
    const id = 'ID' + nextId++
    const vt = [mkTrack(vclips)], at = [mkTrack(aclips)]
    const s = { name, sequenceID: id, frameSizeHorizontal: w, frameSizeVertical: h, timebase: String(Math.round(T / fps)),
        end: String(Math.round(seconds * T)), videoTracks: coll(vt, 'numTracks'), audioTracks: coll(at, 'numTracks'),
        _in: 0, _out: seconds, _failSub: false, _wrongLen: false, _inOutLog: [],
        _settings: { videoFrameWidth: w, videoFrameHeight: h, videoPixelAspectRatio: 1, audioSampleRate: 48000 },
        getSettings() { return Object.assign({}, this._settings) },
        setSettings(st) { if (s._refuseResize) return; this._settings = st; this.frameSizeHorizontal = st.videoFrameWidth; this.frameSizeVertical = st.videoFrameHeight },
        getInPointAsTime() { return t(this._in) }, getOutPointAsTime() { return t(this._out) },
        setInPoint(x) { this._in = Number(x); this._inOutLog.push(['in', Number(x)]) },
        setOutPoint(x) { this._out = Number(x); this._inOutLog.push(['out', Number(x)]) },
        // copies the in/out range of every track, clips cut at the edges and moved to zero
        createSubsequence() {
            if (s._failSub) return null
            const a = s._in, b = s._out
            const nv = []
            vt[0].clips.forEach(c => {
                const cs = c.start.seconds, ce = c.end.seconds
                if (ce <= a || cs >= b) return
                const n = mkClip(c.name, Math.max(cs, a) - a, Math.min(ce, b) - a, c._media, c._path, c.components[0].properties[1]._v)
                nv.push(n)
            })
            const len = s._wrongLen ? (b - a) / 2 : b - a
            const sub = mkSeq(name + ' Copy', w, h, nv, [], fps, len)
            return sub } }
    s.projectItem = { get name() { return s.name } }
    projectSequences.push(s)
    return s
}
// clips remember media/path so subsequence copies keep them
function addClip(seq, name, s, e, media, path, scale) {
    const c = mkClip(name, s, e, media, path, scale)
    c._media = media === undefined ? '1920 x 1080' : media
    c._path = path === undefined ? 'D:/' + name + '.mov' : path
    seq.videoTracks[0].clips.push(c)
    return c
}
const reset = () => {
    projectSequences = []
    const main = mkSeq('Talk', 1920, 1080, [], [], 29.97, 600)
    addClip(main, 'Cam', 0, 300, '1920 x 1080', 'D:/cam.mov', 100)
    addClip(main, '4K', 300, 600, '3840 x 2160', 'D:/4k.mov', 50)          // 4K shown at 50% fills a 1080p frame
    active = main
}
reset()
const app = {
    enableQE() {},
    project: {
        get activeSequence() { return active }, set activeSequence(s) { active = s },
        get sequences() { return Object.defineProperty(projectSequences, 'numSequences', { get() { return projectSequences.length }, configurable: true }) },
        openSequence(id) { const s = projectSequences.find(x => x.sequenceID === id); if (!s) return false; active = s; return true },
        deleteSequence(s) { projectSequences.splice(projectSequences.indexOf(s), 1) }
    },
    encoder: { _jobs: [], _started: false, launchEncoder() {}, startBatch() { this._started = true },
        encodeSequence(seq, out, preset, work, remove) { if (this._fail) throw new Error('boom'); this._jobs.push({ name: seq.name, out, preset, work, remove }); return 'job' + this._jobs.length } }
}
function Time() { this.seconds = 0; this.ticks = '0' }
const files = { 'C:/p/high.epr': true }
function File(p) { this.exists = !!files[p] }
function Folder(p) { this.exists = !!files[p]; this.create = () => { files[p] = true; return true } }
const ctx = { app, qe: {}, Time, File, Folder }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const ok = (fn, args) => { const r = call(fn, args); assert.equal(r.success, true, fn + ': ' + JSON.stringify(r)); return r.data }
const make = spec => ({ specJson: JSON.stringify(Object.assign({ sourceId: projectSequences[0].sequenceID, name: 'Talk - Short 01', width: 1080, height: 1920, focus: 0.5 }, spec)) })
const clipScale = (seq, i) => seq.videoTracks[0].clips[i].components[0].properties[1]._v
const clipPos = (seq, i) => seq.videoTracks[0].clips[i].components[0].properties[0]._v

// ---- a short that lies inside one clip: 9:16, 1080p source filled by height (x1.7778)
let r = ok('nimbusShortsMake', make({ start: 10, end: 40 }))
assert.equal(r.verified, true)
assert.equal(r.name, 'Talk - Short 01')
assert.equal(r.width, 1080); assert.equal(r.height, 1920)
assert.equal(Math.round(r.seconds), 30)
assert.equal(r.scaled, 1)
assert.equal(projectSequences.length, 2)
const s1 = projectSequences[1]
assert.ok(Math.abs(clipScale(s1, 0) - 100 * 1920 / 1080) < 1e-6, 'scale ' + clipScale(s1, 0))
assert.deepEqual(clipPos(s1, 0), [0.5, 0.5])                              // centred when no focus given
assert.equal(active.name, 'Talk')                                         // the user's sequence is open again
const src = projectSequences[0]
assert.equal(src._in, 0); assert.equal(src._out, 600)                     // in/out restored
assert.equal(src.frameSizeHorizontal, 1920)                               // the source is untouched
assert.ok(r.undoSteps >= 3)

// ---- a short across both clips: the 4K clip at 50% scales relative to what it already was
r = ok('nimbusShortsMake', make({ start: 290, end: 320, name: 'Talk - Short 02' }))
const s2 = projectSequences[2]
assert.equal(r.scaled, 2)
assert.ok(Math.abs(clipScale(s2, 0) - 100 * 1920 / 1080) < 1e-6)
assert.ok(Math.abs(clipScale(s2, 1) - 50 * 1920 / 1080) < 1e-6)

// ---- focus: speaker on the left third shifts the picture right but never past the edge
r = ok('nimbusShortsMake', make({ start: 10, end: 40, name: 'Talk - Short 03', focus: 0.3 }))
const s3 = projectSequences[3]
const shown = 1920 * (100 * 1920 / 1080) / 100                            // picture width in px at the new scale
const want = Math.max(1080 - shown / 2, Math.min(shown / 2, 540 - (0.3 - 0.5) * shown)) / 1080
assert.ok(Math.abs(clipPos(s3, 0)[0] - want) < 1e-6, 'pos ' + clipPos(s3, 0))
assert.ok(clipPos(s3, 0)[0] > 0.5)
assert.ok(clipPos(s3, 0)[0] * 1080 - shown / 2 <= 1e-6)                    // left edge still covers the frame
r = ok('nimbusShortsMake', make({ start: 10, end: 40, name: 'Talk - Short 04', focus: 0.0 }))
assert.ok(Math.abs(clipPos(projectSequences[4], 0)[0] * 1080 - shown / 2) < 1e-6)   // fully clamped

// ---- the name is made unique
r = ok('nimbusShortsMake', make({ start: 10, end: 40, name: 'Talk - Short 01' }))
assert.equal(r.name, 'Talk - Short 01 2')
assert.equal(new Set(projectSequences.map(s => s.name)).size, projectSequences.length)

// ---- graphics and titles are left alone and counted
reset()
projectSequences[0].videoTracks[0].clips.splice(0, 2)                      // drop the camera clips
addClip(projectSequences[0], 'Cam', 0, 600, '1920 x 1080', 'D:/cam.mov', 100)
addClip(projectSequences[0], 'Title', 0, 600, '', '', 100)                 // no media path: a graphic
r = ok('nimbusShortsMake', make({ start: 5, end: 30 }))
const sub = projectSequences[1]
const titleIdx = sub.videoTracks[0].clips.findIndex(c => c.name === 'Title')
assert.ok(titleIdx >= 0)
assert.equal(clipScale(sub, titleIdx), 100)                               // the title did not grow
assert.equal(r.skipped, 1); assert.equal(r.scaled, 1)

// ---- an animated scale is reported and not overwritten
reset()
addClip(projectSequences[0], 'Anim', 0, 600, '1920 x 1080', 'D:/anim.mov', 100)
projectSequences[0].videoTracks[0].clips.splice(0, 2)                      // only Anim remains
const origSub = projectSequences[0].createSubsequence
projectSequences[0].createSubsequence = function () {
    const sq = origSub.call(this)
    sq.videoTracks[0].clips[0].components[0].properties[1]._tv = true
    return sq
}
r = ok('nimbusShortsMake', make({ start: 5, end: 30 }))
assert.equal(r.scaled, 0)
assert.equal(r.verified, true)
assert.ok(r.problems.some(p => /animated/.test(p)), JSON.stringify(r.problems))

// ---- width/height 0 keeps the wide frame (the copy Auto Reframe will use)
reset()
r = ok('nimbusShortsMake', make({ start: 10, end: 40, width: 0, height: 0, name: 'Tmp ~nimbus-tmp' }))
assert.equal(r.width, 1920); assert.equal(r.scaled, 0)
assert.equal(clipScale(projectSequences[1], 0), 100)

// ---- failures leave nothing behind and say why
reset()
projectSequences[0]._failSub = true
let e = call('nimbusShortsMake', make({ start: 10, end: 40 }))
assert.equal(e.success, false)
assert.equal(projectSequences.length, 1)
assert.equal(projectSequences[0]._in, 0); assert.equal(projectSequences[0]._out, 600)
projectSequences[0]._failSub = false

projectSequences[0]._wrongLen = true                                      // copy comes out the wrong length: removed
e = call('nimbusShortsMake', make({ start: 10, end: 40 }))
assert.equal(e.success, false)
assert.match(e.error, /expected 30/)
assert.equal(projectSequences.length, 1)
assert.equal(active.name, 'Talk')
projectSequences[0]._wrongLen = false

const origCreate = projectSequences[0].createSubsequence
projectSequences[0].createSubsequence = function () { const q = origCreate.call(this); q._refuseResize = true; return q }
e = call('nimbusShortsMake', make({ start: 10, end: 40 }))                 // resize refused: copy removed, no half-made short
assert.equal(e.success, false)
assert.match(e.error, /removed the copy/)
assert.equal(projectSequences.length, 1)
projectSequences[0].createSubsequence = origCreate

for (const bad of [{ start: 40, end: 10 }, { start: 700, end: 720 }, { start: -1, end: 5 }]) {
    assert.equal(call('nimbusShortsMake', make(bad)).success, false, JSON.stringify(bad))
}
assert.equal(call('nimbusShortsMake', make({ start: 10, end: 40, sourceId: 'nope' })).success, false)
assert.equal(call('nimbusShortsMake', { specJson: '{oops' }).success, false)
assert.equal(projectSequences.length, 1)

// ---- a range running past the end is clipped to the end
r = ok('nimbusShortsMake', make({ start: 580, end: 640 }))
assert.equal(Math.round(r.seconds), 20)

// ---- reshape, rename, open, delete temp
reset()
r = ok('nimbusShortsMake', make({ start: 10, end: 40, width: 0, height: 0, name: 'Talk - Short 01 ~nimbus-tmp' }))
const tmpId = r.id
let q = ok('nimbusShortsRename', { id: tmpId, newName: 'Talk - Short 01' })
assert.equal(q.name, 'Talk - Short 01'); assert.equal(q.verified, true)
q = ok('nimbusShortsReshape', { specJson: JSON.stringify({ id: tmpId, sourceId: projectSequences[0].sequenceID, width: 1080, height: 1920, focus: 0.5 }) })
assert.equal(q.width, 1080); assert.equal(q.scaled, 1); assert.equal(q.verified, true)
assert.equal(call('nimbusShortsDeleteTemp', { id: tmpId, tag: '~nimbus-tmp' }).success, false)   // the name has no tag any more: refused
assert.equal(projectSequences.length, 2)
ok('nimbusShortsRename', { id: tmpId, newName: 'X ~nimbus-tmp' })
q = ok('nimbusShortsDeleteTemp', { id: tmpId, tag: '~nimbus-tmp' })
assert.equal(q.deleted, true)
assert.equal(projectSequences.length, 1)
assert.equal(call('nimbusShortsDeleteTemp', { id: projectSequences[0].sequenceID, tag: '~nimbus-tmp' }).success, false)   // never the real one
ok('nimbusShortsOpen', { id: projectSequences[0].sequenceID })
assert.equal(call('nimbusShortsOpen', { id: 'nope' }).success, false)

// ---- range markers
projectSequences[0].markers = (() => {
    const list = [{ start: t(50), end: t(80), name: 'Story', comments: 'c' }, { start: t(10), end: t(10), name: 'point', comments: '' }, { start: t(20), end: t(45), name: '', comments: '' }]
    return { getFirstMarker: () => list[0], getNextMarker: m => list[list.indexOf(m) + 1] || null }
})()
r = ok('nimbusShortsMarkerRanges')
assert.deepEqual(r.ranges.map(x => [x.start, x.end]), [[20, 45], [50, 80]])        // point marker ignored, sorted
assert.equal(r.ranges[1].name, 'Story')

// ---- queue in Media Encoder
reset()
const a = ok('nimbusShortsMake', make({ start: 10, end: 40 }))
const b = ok('nimbusShortsMake', make({ start: 50, end: 80, name: 'Talk - Short 02' }))
q = ok('nimbusShortsQueue', { specJson: JSON.stringify({ ids: [a.id, b.id], presetPath: 'C:/p/high.epr', outputDir: 'C:/out/Shorts', start: false }) })
assert.equal(q.queued, 2); assert.equal(q.verified, true); assert.equal(q.started, false)
assert.equal(app.encoder._jobs[0].out, 'C:/out/Shorts/Talk - Short 01.mp4')
assert.equal(app.encoder._jobs[0].preset, 'C:/p/high.epr')
assert.equal(app.encoder._started, false)
q = ok('nimbusShortsQueue', { specJson: JSON.stringify({ ids: [a.id], presetPath: 'C:/p/high.epr', outputDir: 'C:/out/Shorts/', start: true }) })
assert.equal(app.encoder._started, true); assert.equal(q.started, true)
assert.equal(call('nimbusShortsQueue', { specJson: JSON.stringify({ ids: [a.id], presetPath: 'C:/nope.epr', outputDir: 'C:/out' }) }).success, false)
q = ok('nimbusShortsQueue', { specJson: JSON.stringify({ ids: [a.id, 'ghost'], presetPath: 'C:/p/high.epr', outputDir: 'C:/out' }) })
assert.equal(q.verified, false); assert.equal(q.queued, 1)                           // a missing sequence is reported, not hidden
app.encoder._fail = true
q = ok('nimbusShortsQueue', { specJson: JSON.stringify({ ids: [a.id], presetPath: 'C:/p/high.epr', outputDir: 'C:/out' }) })
assert.equal(q.queued, 0); assert.equal(q.verified, false)

console.log('editing_shorts: ok')
