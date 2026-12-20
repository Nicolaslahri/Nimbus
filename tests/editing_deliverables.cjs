// Deliverables host functions (host/nimbus/deliverables.jsx) against a fake Premiere: sized copy of a sequence
// (clone + resize + fill/fit scale, or autoReframe), .epr rewrite, probe.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000

class Prop {
    constructor(name, v) { this.displayName = name; this.v = v }
    getValue() { return this.v }
    setValue(v) { if (this.frozen) return 1; this.v = Array.isArray(v) ? v.slice() : v; return 0 }
}
const props = list => { const o = { numItems: list.length }; list.forEach((p, i) => { o[i] = p }); return o }
function makeClip(name, srcW, srcH, scale) {
    const motion = { displayName: 'Motion', matchName: 'AE.ADBE Motion',
        properties: props([new Prop('Position', [0.3, 0.3]), new Prop('Scale', scale), new Prop('Uniform Scale', true)]) }
    return { name, components: { numItems: 1, 0: motion }, motion,
        projectItem: { nodeId: 'n' + name, getMediaColumnData: () => `${srcW} x ${srcH}`, getProjectMetadata: () => '' } }
}
const coll = (arr, key) => { const o = { [key]: arr.length }; arr.forEach((x, i) => { o[i] = x }); return o }
let nextId = 2
let state
function makeSeq(id, name, w, h, clipSpecs) {
    const s = { sequenceID: id, name, settings: { videoFrameWidth: w, videoFrameHeight: h }, frozen: false, inP: 0, outP: 10,
        frameSizeHorizontal: w, frameSizeVertical: h,
        getSettings() { return Object.assign({}, this.settings) },
        setSettings(st) { if (this.frozen) return; this.settings = Object.assign({}, st); this.frameSizeHorizontal = st.videoFrameWidth; this.frameSizeVertical = st.videoFrameHeight },
        setInPoint(v) { this.inP = v }, setOutPoint(v) { this.outP = v },
        getInPointAsTime() { return { seconds: this.inP } }, getOutPointAsTime() { return { seconds: this.outP } },
        clone() {
            const copy = makeSeq('S' + nextId++, this.name + ' Copy', this.settings.videoFrameWidth, this.settings.videoFrameHeight, this.clipSpecs)
            copy.frozen = state.freezeNew
            state.list.push(copy); state.refresh(); return true
        } }
    s.clipSpecs = clipSpecs
    const clips = clipSpecs.map(c => makeClip(c[0], c[1], c[2], c[3]))
    s.videoTracks = Object.assign(coll([{ clips: coll(clips, 'numItems') }], 'numTracks'))
    s.audioTracks = coll([], 'numTracks')
    return s
}
function setup(opts = {}) {
    nextId = 2
    state = { list: [], freezeNew: !!opts.freezeNew, openCalls: [], deleted: [] }
    const src = makeSeq('S1', 'Edit', 1920, 1080, [['A', 3840, 2160, 50], ['B', 1920, 1080, 100]])
    state.list.push(src)
    const project = { name: 'Shoot.prproj', activeSequence: src }
    state.refresh = () => { project.sequences = coll(state.list, 'numSequences') }
    state.refresh()
    project.openSequence = id => { state.openCalls.push(id); project.activeSequence = state.list.find(s => s.sequenceID === id); return true }
    project.deleteSequence = s => { state.deleted.push(s.sequenceID); state.list = state.list.filter(x => x !== s); state.refresh() }
    if (opts.autoReframe) src.autoReframeSequence = function (n, d, preset, name, nested) {
        state.autoArgs = [n, d, preset, name, nested]
        const copy = makeSeq('S' + nextId++, name, 1080, 1920, this.clipSpecs)   // Premiere sizes it by the ratio
        state.list.push(copy); state.refresh(); project.activeSequence = copy
        return opts.autoReturnsSeq ? copy : true
    }
    return { project, src }
}
class Time { constructor() { this.ticks = '0' } }
const files = {}
class File {
    constructor(p) { this.path = String(p).replace(/\\/g, '/'); this.encoding = '' }
    get exists() { return this.path in files }
    get fsName() { return this.path }
    get length() { return this.exists ? files[this.path].length : 0 }
    get parent() { return { exists: true, create() {} } }
    open(mode) { this.mode = mode; return this.exists || mode === 'w' }
    read() { return files[this.path] }
    write(t) { files[this.path] = t }
    close() {}
}
function build(opts) {
    const { project, src } = setup(opts)
    const ctx = { app: { project, version: '26.1', encoder: opts && opts.noEncoder ? null : { encodeSequence() {}, startBatch() {}, launchEncoder() {} },
        enableQE() {} }, Time, File, Folder: class {}, $: { os: 'Windows 11' }, qe: undefined }
    vm.runInNewContext(host(), ctx)
    return { ctx, src, call: (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {}))) }
}
const approx = (a, b, m) => assert.ok(Math.abs(a - b) < 1e-6, `${m}: ${a} vs ${b}`)

// ---- clone + resize + fill: 9:16 from a 16:9 sequence
let h = build()
let r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'fill', name: 'Edit 9x16', width: 1080, height: 1920, sequenceID: 'S1' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.method, 'fill')
assert.equal(r.data.width, 1080)
assert.equal(r.data.height, 1920)
assert.equal(r.data.name, 'Edit 9x16')
assert.equal(r.data.verified, true)
assert.equal(r.data.scaled, 2)
assert.equal(r.data.sourceId, 'S1')
const copy = state.list[1]
assert.equal(copy.settings.videoFrameWidth, 1080)
assert.equal(copy.settings.videoFrameHeight, 1920)
// fill scale: max(1080/3840, 1920/2160) = 0.8889 -> 88.888..%, 1920x1080 source: max(1080/1920, 1920/1080) = 1.7778 -> 177.77..%
approx(copy.videoTracks[0].clips[0].motion.properties[1].v, 1920 / 2160 * 100, 'scale of the 4K clip')
approx(copy.videoTracks[0].clips[1].motion.properties[1].v, 1920 / 1080 * 100, 'scale of the 1080p clip')
assert.equal(JSON.stringify(copy.videoTracks[0].clips[0].motion.properties[0].v), '[0.3,0.3]')   // the clip's own position is kept
assert.equal(r.data.undoSteps, 4)                                                    // clone + resize + 2 clip scales
assert.equal(h.src.settings.videoFrameWidth, 1920)                                   // the source is untouched
assert.equal(h.src.videoTracks[0].clips[0].motion.properties[1].v, 50)
assert.equal(h.ctx.app.project.activeSequence.sequenceID, 'S1')                      // the editor stays on the source

// ---- fit scale: smaller of the two ratios
h = build()
r = h.call('nimbusDeliverableSequence', { ratio: '1:1', mode: 'fit', name: 'Edit 1x1', width: 1080, height: 1080 })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.method, 'fit')
approx(state.list[1].videoTracks[0].clips[0].motion.properties[1].v, 1080 / 3840 * 100, 'fit 4K')
approx(state.list[1].videoTracks[0].clips[1].motion.properties[1].v, 1080 / 1920 * 100, 'fit 1080p')

// ---- relative: a clip the editor already zoomed keeps its zoom; an animated Scale is left alone and listed
h = build()
const oc = h.src.clone
h.src.clone = function () { oc.call(this); const c = state.list[state.list.length - 1]; c.videoTracks[0].clips[0].motion.properties[1].v = 120
    c.videoTracks[0].clips[1].motion.properties[1].isTimeVarying = () => true; return true }
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'fill', name: 'Z', width: 1080, height: 1920 })
approx(state.list[1].videoTracks[0].clips[0].motion.properties[1].v, 120 * 1920 / 1080, 'zoomed clip scaled relatively')
assert.equal(state.list[1].videoTracks[0].clips[1].motion.properties[1].v, 100)
assert.match(r.data.failed[0], /animated/)
assert.equal(r.data.verified, false)

// ---- in/out marks carried onto the copy
h = build()
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'fill', name: 'N', width: 1080, height: 1920, inSeconds: 2, outSeconds: 7 })
assert.equal(state.list[1].inP, 2)
assert.equal(state.list[1].outP, 7)
assert.deepEqual(r.data.problems, [])

// ---- auto reframe when this Premiere has it (return value is the new Sequence, or only a status)
for (const returnsSeq of [true, false]) {
    h = build({ autoReframe: true, autoReturnsSeq: returnsSeq })
    r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'auto', name: 'Edit 9x16', width: 1080, height: 1920, motionPreset: 'slower' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.method, 'auto')
    assert.deepEqual(state.autoArgs, [9, 16, 'slower', 'Edit 9x16', false])
    assert.equal(r.data.scaled, 0)                    // auto reframe animates its own motion: no fill scale on top
    assert.equal(r.data.width, 1080)
    assert.equal(state.list.length, 2)                // exactly one new sequence
    assert.equal(h.ctx.app.project.activeSequence.sequenceID, 'S1')
}
// auto reframe sized by the ratio only: the exact size is set afterwards
h = build({ autoReframe: true })
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'auto', name: 'X', width: 720, height: 1280 })
assert.equal(r.data.width, 720)
assert.match(r.data.problems.join('|'), /auto reframe made 1080x1920, resized to 720x1280/)
// auto without the function falls back to clone + fill
h = build()
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'auto', name: 'X', width: 1080, height: 1920 })
assert.equal(r.data.method, 'fill')
// auto reframe throwing falls back too
h = build({ autoReframe: true })
h.src.autoReframeSequence = () => { throw new Error('not licensed') }
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'auto', name: 'X', width: 1080, height: 1920 })
assert.equal(r.data.method, 'fill')
assert.match(r.data.problems.join('|'), /auto reframe refused: not licensed/)

// ---- a resize Premiere ignores: honest failure and the half-made copy is removed
h = build({ freezeNew: true })
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'fill', name: 'X', width: 1080, height: 1920 })
assert.equal(r.success, false)
assert.match(r.error, /Could not set the copy to 1080x1920/)
assert.equal(state.list.length, 1)
assert.deepEqual(state.deleted, ['S2'])

// ---- a clip whose scale will not take is listed, not hidden
h = build()
h.src.clipSpecs = h.src.clipSpecs
const origClone = h.src.clone
h.src.clone = function () { origClone.call(this); const c = state.list[state.list.length - 1]; c.videoTracks[0].clips[1].motion.properties[1].frozen = true; return true }
r = h.call('nimbusDeliverableSequence', { ratio: '9:16', mode: 'fill', name: 'X', width: 1080, height: 1920 })
assert.equal(r.success, true)
assert.equal(r.data.verified, false)
assert.equal(r.data.failed.length, 1)
assert.match(r.data.failed[0], /^V1:1 /)

// ---- bad input
h = build()
assert.equal(h.call('nimbusDeliverableSequence', { ratio: 'tall', mode: 'fill' }).success, false)
assert.match(h.call('nimbusDeliverableSequence', { ratio: '9:16', sequenceID: 'NOPE' }).error, /Sequence not found/)
r = h.call('nimbusDeliverableDelete', { sequenceID: 'NOPE' })
assert.equal(r.success, false)

// ---- .epr rewrite on the host, both XML forms
const eprA = '<PremiereData><ExporterParam><ParamIdentifier>ADBEVideoWidth</ParamIdentifier><ParamValue>1920</ParamValue></ExporterParam>' +
    '<ExporterParam><ParamIdentifier>ADBEVideoHeight</ParamIdentifier><ParamValue>1080</ParamValue></ExporterParam>' +
    '<ExporterParam><ParamIdentifier>ADBEVideoTargetBitrate</ParamIdentifier><ParamValue>16000000</ParamValue></ExporterParam></PremiereData>'
files['C:/t/a.epr'] = eprA
files['C:/t/b.epr'] = '<P><ADBEVideoWidth>1920</ADBEVideoWidth><ADBEVideoHeight>1080</ADBEVideoHeight></P>'
files['C:/t/none.epr'] = '<P><Other>1</Other></P>'
r = h.call('nimbusDeliverableEpr', { templatePath: 'C:/t/a.epr', outputPath: 'C:/o/a2.epr', specJson: JSON.stringify({ width: 1080, height: 1920, bitrateScale: 1 }) })
assert.equal(r.success, true, JSON.stringify(r))
assert.deepEqual(r.data.rewritten, ['width', 'height', 'ADBEVideoTargetBitrate'])
assert.match(files['C:/o/a2.epr'], /ADBEVideoWidth<\/ParamIdentifier><ParamValue>1080</)
assert.match(files['C:/o/a2.epr'], /ADBEVideoHeight<\/ParamIdentifier><ParamValue>1920</)
assert.match(files['C:/o/a2.epr'], /TargetBitrate<\/ParamIdentifier><ParamValue>16000000</)
r = h.call('nimbusDeliverableEpr', { templatePath: 'C:/t/a.epr', outputPath: 'C:/o/a3.epr', specJson: JSON.stringify({ width: 1080, height: 1080, bitrateScale: 0.5 }) })
assert.match(files['C:/o/a3.epr'], /TargetBitrate<\/ParamIdentifier><ParamValue>8000000</)
r = h.call('nimbusDeliverableEpr', { templatePath: 'C:/t/b.epr', outputPath: 'C:/o/b2.epr', specJson: JSON.stringify({ width: 1080, height: 1350 }) })
assert.equal(r.success, true)
assert.equal(files['C:/o/b2.epr'], '<P><ADBEVideoWidth>1080</ADBEVideoWidth><ADBEVideoHeight>1350</ADBEVideoHeight></P>')
r = h.call('nimbusDeliverableEpr', { templatePath: 'C:/t/none.epr', outputPath: 'C:/o/n.epr', specJson: JSON.stringify({ width: 1, height: 2 }) })
assert.equal(r.success, false)
assert.match(r.error, /no width\/height/)
assert.equal('C:/o/n.epr' in files, false)
assert.match(h.call('nimbusDeliverableEpr', { templatePath: 'C:/nope.epr', outputPath: 'C:/o/z.epr', specJson: '{}' }).error, /not found/)

// ---- probe reports what exists
h = build({ autoReframe: true })
r = h.call('nimbusDeliverableProbe', {})
assert.equal(r.success, true)
for (const k of ['clone', 'getSettings', 'setSettings', 'settingsWidthField', 'autoReframeSequence', 'encodeSequence', 'startBatch', 'launchEncoder'])
    assert.equal(r.data[k], true, k)
assert.equal(r.data.exportAsMediaDirect, false)
assert.deepEqual(r.data.queueReaders, [])
h = build({ noEncoder: true })
r = h.call('nimbusDeliverableProbe', {})
assert.equal(r.data.autoReframeSequence, false)
assert.equal(r.data.encoder, false)
console.log('Passed: deliverables host functions (clone+resize+fill/fit, auto reframe, .epr rewrite, probe)')
