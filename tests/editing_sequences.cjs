// host/nimbus/sequences.jsx against a fake Premiere object model (sequences, clones, nests, scale, render).
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

let nextId = 1
const prop = (name, value) => ({ displayName: name, _v: value, getValue() { return this._v }, setValue(v) { this._v = v; return 0 } })
function mkClip(name, s, e, sel = false, size = '1920 x 1080') {
    const motion = { properties: coll([prop('Position', [0.5, 0.5]), prop('Scale', 100), prop('Uniform Scale', true)], 'numItems') }
    const c = { name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), _sel: sel, isSelected() { return this._sel },
        components: coll([motion], 'numItems'), remove() { c._removed = true; c._track.clips.splice(c._track.clips.indexOf(c), 1); return true },
        projectItem: { nodeId: 'n-' + name, name, getMediaPath: () => 'D:/' + name + '.mov', getMediaColumnData: k => (k === 'Column.Intrinsic.VideoInfo' ? size : '') } }
    return c
}
function mkTrack(clips) {
    const tr = { name: 'T', clips: coll(clips, 'numItems'), overwriteClip(item, time) {
        if (tr._failOverwrite) throw new Error('overwrite failed')
        const c = mkClip(item.name, time.seconds, time.seconds + item._len)
        c._track = tr; clips.push(c); return true } }
    clips.forEach(c => { c._track = tr })
    return tr
}
let projectSequences, active, rootItem
function mkSeq(name, w, h, videoClips, audioClips = [], fps = 30) {
    const id = 'ID' + nextId++
    const vt = [mkTrack(videoClips)], at = [mkTrack(audioClips)]
    const s = { name, sequenceID: id, frameSizeHorizontal: w, frameSizeVertical: h, timebase: String(Math.round(T / fps)),
        end: String(Math.round(9 * T)), videoTracks: coll(vt, 'numTracks'), audioTracks: coll(at, 'numTracks'),
        markers: { numMarkers: 2 }, _in: 0, _out: 9, _settings: { videoFrameWidth: w, videoFrameHeight: h, videoPixelAspectRatio: 1,
            videoFieldType: 0, audioSampleRate: 48000, audioChannelCount: 2, maximumBitDepth: false, maximumRenderQuality: true },
        getSettings() { return this._settings }, setSettings(st) { this._settings = st; this.frameSizeHorizontal = st.videoFrameWidth; this.frameSizeVertical = st.videoFrameHeight },
        getInPointAsTime() { return t(this._in) }, getOutPointAsTime() { return t(this._out) },
        setInPoint(x) { this._in = Number(x) }, setOutPoint(x) { this._out = Number(x) },
        clone() { const c = mkSeq(name + ' Copy', this.frameSizeHorizontal, this.frameSizeVertical, videoClips.map(x => mkClip(x.name, x.start.seconds, x.end.seconds)), []); return true },
        createSubsequence() {
            if (s._failSub) return null
            const sel = []
            ;[s.videoTracks, s.audioTracks].forEach(tr => { for (let i = 0; i < tr.numTracks; i++) tr[i].clips.forEach(c => c._sel && sel.push(c)) })
            const n = mkSeq('Sub of ' + name, w, h, sel.map(c => mkClip(c.name, 0, c.end.seconds - c.start.seconds)))
            n.projectItem._len = sel.reduce((a, c) => Math.max(a, c.end.seconds), 0) - sel.reduce((a, c) => Math.min(a, c.start.seconds), 1e9)
            if (s._subWrongCount) n.videoTracks[0].clips.push(mkClip('extra', 0, 1))
            return n } }
    s.projectItem = { get name() { return s.name }, _len: 1 }
    s._vt = vt
    projectSequences.push(s)
    return s
}
const reset = () => {
    projectSequences = []
    const clipsA = [mkClip('A', 0, 5, true), mkClip('B', 5, 9)]
    mkSeq('Main', 1920, 1080, clipsA, [mkClip('A', 0, 5)], 29.97)
    mkSeq('Other', 1080, 1920, [mkClip('X', 0, 3)])
    active = projectSequences[0]
}
reset()
let qeRendered = []
const renderCtx = { enableQE() {}, project: { activeSequence: null } }
const app = {
    enableQE() {},
    getCurrentProjectViewSelection: () => app._projSel || [],
    project: {
        get activeSequence() { return active }, set activeSequence(s) { active = s },
        get sequences() { return Object.defineProperty(projectSequences, 'numSequences', { get() { return projectSequences.length }, configurable: true }) },
        rootItem: { children: coll([], 'numItems') },
        openSequence(id) { const s = projectSequences.find(x => x.sequenceID === id); if (!s) return false; active = s; return true },
        createNewSequenceFromClips(name, items) { const sq = mkSeq(name + '!', 1280, 720, items.map((it, i) => mkClip(it.name, i, i + 1))); active = sq; return sq.sequenceID },
        deleteSequence(s) { projectSequences.splice(projectSequences.indexOf(s), 1) }
    }
}
const qe = { project: { getActiveSequence: () => ({ renderWorkArea() { qeRendered.push([active._in, active._out]) } }) } }
function Time() { this.seconds = 0; this.ticks = '0' }
const ctx = { app, qe, Time }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => { const r = JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {}))); return r }
const ok = (fn, args) => { const r = call(fn, args); assert.equal(r.success, true, fn + ': ' + JSON.stringify(r)); return r.data }

// ---- list and info
let list = ok('nimbusSequencesList')
assert.equal(list.sequences.length, 2)
assert.equal(list.sequences[0].name, 'Main')
assert.equal(list.sequences[0].active, true)
assert.equal(list.sequences[1].width, 1080)
assert.equal(list.sequences[0].videoClips, 2)
assert.equal(list.sequences[0].fps, 29.97)
const info = ok('nimbusSequencesInfo', {})
assert.equal(info.name, 'Main')
assert.equal(info.audioSampleRate, 48000)
assert.equal(info.markers, 2)
assert.equal(info.maxRenderQuality, true)
assert.equal(call('nimbusSequencesInfo', { sequenceID: 'nope' }).success, false)

// ---- rename and open
let r = ok('nimbusSequencesRename', { sequenceID: list.sequences[1].id, newName: 'Reel' })
assert.equal(r.verified, true)
assert.equal(projectSequences[1].name, 'Reel')
assert.equal(call('nimbusSequencesRename', { sequenceID: 'zzz', newName: 'x' }).success, false)
assert.equal(call('nimbusSequencesRename', { newName: '' }).success, false)
r = ok('nimbusSequencesOpen', { sequenceID: projectSequences[1].sequenceID })
assert.equal(active.name, 'Reel')
assert.equal(r.verified, true)
assert.equal(call('nimbusSequencesOpen', { sequenceID: 'nope' }).success, false)
active = projectSequences[0]

// ---- duplicate (plain, and resized + opened)
r = ok('nimbusSequencesDuplicate', { sequenceID: projectSequences[0].sequenceID, newName: 'Main backup', activate: false })
assert.equal(projectSequences.length, 3)
assert.equal(r.name, 'Main backup')
assert.equal(r.verified, true)
assert.equal(active.name, 'Main')
r = ok('nimbusSequencesDuplicate', { sequenceID: projectSequences[0].sequenceID, newName: 'Main - 9x16', activate: true, width: 1080, height: 1920 })
assert.equal(projectSequences.length, 4)
assert.equal(r.width, 1080); assert.equal(r.height, 1920)
assert.equal(active.name, 'Main - 9x16')
assert.equal(projectSequences[0].frameSizeHorizontal, 1920)          // the original is untouched
active = projectSequences[0]

// ---- new sequence from clips
app._projSel = []
r = ok('nimbusSequencesFromClips', { name: 'Fresh', source: 'auto' })
assert.equal(r.from, 'timeline')
assert.equal(r.items, 1)                                              // only clip A is selected
assert.equal(r.verified, true)
assert.equal(active.name, 'Fresh')
app._projSel = [{ name: 'P1', nodeId: 'p1', type: 1 }, { name: 'Bin', nodeId: 'b', type: 2 }, { name: 'P2', nodeId: 'p2', type: 1 }]
r = ok('nimbusSequencesFromClips', { name: 'FromProject', source: 'auto' })
assert.equal(r.from, 'project'); assert.equal(r.items, 2)
app._projSel = []
active = projectSequences[0]
active.videoTracks[0].clips.forEach(c => { c._sel = false })
assert.equal(call('nimbusSequencesFromClips', { name: 'None' }).success, false)
active.videoTracks[0].clips[0]._sel = true

// ---- nest
let sel = active.videoTracks[0].clips
sel[1]._sel = true
r = ok('nimbusSequencesNest', { name: 'Intro', replace: true })
assert.equal(r.subClips, 2)
assert.equal(r.replaced, true)
assert.equal(r.verified, true)
assert.equal(r.placedStart, 0)
assert.equal(active.name, 'Main')                                     // back on the original
assert.equal(active.videoTracks[0].clips.length, 1)                   // two clips replaced by one nest
assert.equal(active.videoTracks[0].clips[0].name, 'Intro')
// wrong sub-sequence: nothing removed
reset()
projectSequences[0]._subWrongCount = true
projectSequences[0].videoTracks[0].clips[1]._sel = true
r = ok('nimbusSequencesNest', { replace: true })
assert.equal(r.replaced, false)
assert.match(r.problems.join(' '), /holds 3 clips, expected 2/)
assert.equal(projectSequences[0].videoTracks[0].clips.length, 2)
// nothing selected / unsupported
reset()
projectSequences[0].videoTracks[0].clips[0]._sel = false
assert.equal(call('nimbusSequencesNest', {}).success, false)
projectSequences[0].videoTracks[0].clips[0]._sel = true
projectSequences[0].createSubsequence = null
assert.match(call('nimbusSequencesNest', {}).error, /cannot nest/)
// sub-sequence without keeping the clips
reset()
r = ok('nimbusSequencesNest', { replace: false })
assert.equal(r.replaced, false)
assert.equal(r.verified, true)
assert.equal(projectSequences[0].videoTracks[0].clips.length, 2)
// placement failure is reported
reset()
projectSequences[0].videoTracks[0]._failOverwrite = true
r = ok('nimbusSequencesNest', { replace: true })
assert.equal(r.replaced, false)
assert.match(r.problems.join(' '), /could not place the nest/)

// ---- clip sizes and scale
reset()
const sizes = ok('nimbusSequencesClipSizes').clips
assert.equal(sizes.length, 2)
assert.equal(sizes[0].width, 1920); assert.equal(sizes[0].height, 1080)
r = ok('nimbusSequencesApplyScale', { entriesJson: JSON.stringify([{ track: 0, index: 0, scale: 177.78 }, { track: 0, index: 1, scale: 50 }]) })
assert.equal(r.done, 2); assert.equal(r.verified, true)
assert.equal(active.videoTracks[0].clips[0].components[0].properties[1]._v, 177.78)
r = ok('nimbusSequencesApplyScale', { entriesJson: JSON.stringify([{ track: 0, index: 9, scale: 10 }]) })
assert.equal(r.done, 0); assert.equal(r.verified, false); assert.equal(r.failed.length, 1)
// uniform scale gets switched on
active.videoTracks[0].clips[0].components[0].properties[2]._v = false
ok('nimbusSequencesApplyScale', { entriesJson: JSON.stringify([{ track: 0, index: 0, scale: 120 }]) })
assert.equal(active.videoTracks[0].clips[0].components[0].properties[2]._v, true)

// ---- render: range set, then in/out restored
active._in = 1; active._out = 4
r = ok('nimbusSequencesRender', { inSeconds: 2, outSeconds: 3, whole: false })
assert.deepEqual(qeRendered[0], [2, 3])
assert.equal(active._in, 1); assert.equal(active._out, 4); assert.equal(r.restoredInOut, true)
r = ok('nimbusSequencesRender', { inSeconds: 0, outSeconds: 0, whole: true })
assert.deepEqual(qeRendered[1], [0, 9])
assert.equal(call('nimbusSequencesRender', { inSeconds: 5, outSeconds: 5, whole: false }).success, false)
ctx.app.project.activeSequence = null
assert.equal(call('nimbusSequencesRender', { inSeconds: 0, outSeconds: 1 }).success, false)
assert.equal(call('nimbusSequencesInfo', {}).success, false)
console.log('Passed: editing sequences (list, info, rename, open, duplicate, new from clips, nest, scale, render)')
