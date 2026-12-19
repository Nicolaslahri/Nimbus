// nimbusQcScan and nimbusQcMark (host/nimbus/qc.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

function item(path, opts = {}) {
    return { nodeId: 'n' + path, getMediaPath: () => path, isSequence: () => !!opts.nested,
        isOffline: opts.noIsOffline ? undefined : () => !!opts.offline,
        getFootageInterpretation: () => ({ frameRate: opts.fps || 25 }) }
}
function level(keys) {   // Volume > Level with keyframes [[time, linearGain]]
    const prop = { displayName: 'Level', isTimeVarying: () => keys.length > 0, getKeys: () => keys.map(k => t(k[0])), getValueAtKey: tm => keys.find(k => k[0] === tm.seconds)[1] }
    return coll([{ displayName: 'Volume', properties: coll([prop], 'numItems') }], 'numItems')
}
const clip = (name, s, e, it, comps) => ({ name, start: t(s), end: t(e), projectItem: it, components: comps })
const track = clips => ({ clips: coll(clips, 'numItems') })

function marker(time, name, color = 0) {
    return { start: t(time), name, comments: '', colorIndex: color, end: t(time) }
}
function build(extra = {}) {
    const markers = extra.markers || []
    const files = extra.files || { 'D:/ok.mov': true, 'D:/gone.mov': false, 'D:/song.wav': true }
    const seq = {
        name: 'Edit', timebase: String(T / 25),
        videoTracks: coll([track([clip('ok', 0, 5, item('D:/ok.mov')), clip('gone', 5, 9, item('D:/gone.mov')),
            clip('nest', 9, 12, item('', { nested: true })), clip('title', 12, 14, null)])], 'numTracks'),
        audioTracks: coll([track([clip('song', 0, 20, item('D:/song.wav'), level(extra.keys || [[0, 1], [19, 1], [20, 0]])),
            clip('blip', 20, 21, item('D:/ok.mov'), level([[0, 1], [1, 0]]))])], 'numTracks'),
        captionTracks: extra.noCaptions ? undefined : coll([{ clips: coll([{ name: 'hello', start: t(1), end: t(3) }, { name: ' ', start: t(4), end: t(5) }], 'numItems') }, { clips: coll([], 'numItems') }], 'numTracks'),
        markers: {
            getFirstMarker: () => markers[0] || null,
            getNextMarker: m => markers[markers.indexOf(m) + 1] || null,
            deleteMarker: m => { if (extra.noDelete) return; markers.splice(markers.indexOf(m), 1) },
            createMarker: time => { if (extra.noCreate) return null; const m = marker(time, ''); if (extra.dropColor) Object.defineProperty(m, 'colorIndex', { get() { return 0 }, set() {} }); markers.push(m); return m }
        }
    }
    const ctx = { app: { project: { activeSequence: seq } }, File: function (p) { this.exists = files[p] !== false },
        Time: class { constructor() { this.seconds = 0 } get ticks() { return String(this.seconds * T) } },
        ProjectItemType: { BIN: 2 } }
    vm.runInNewContext(host(), ctx)
    return { ctx, seq, markers }
}
const call = (ctx, fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// scan: offline by flag and by missing file, nested and title clips never offline, captions, fades, markers
{
    const { ctx } = build({ markers: [marker(2, 'QC: gap'), marker(3, 'mine')] })
    const r = call(ctx, 'nimbusQcScan', { minAudioSeconds: 8 })
    assert.equal(r.success, true, JSON.stringify(r))
    const v = r.data.clips.filter(c => c.kind === 'video')
    assert.equal(v[0].offline, false)
    assert.equal(v[1].offline, true)                      // file does not exist
    assert.equal(v[2].nested, true); assert.equal(v[2].offline, false)
    assert.equal(v[3].noMedia, true); assert.equal(v[3].offline, false)
    assert.equal(v[0].interpFps, 25)
    const a = r.data.clips.filter(c => c.kind === 'audio')
    assert.equal(a[0].fade.keys, 3); assert.equal(a[0].fade.last, 0); assert.equal(a[0].fade.max, 1)
    assert.equal(a[1].fade, null)                          // 1 s clip: shorter than minAudioSeconds
    assert.equal(r.data.captions.supported, true)
    assert.deepEqual(r.data.captions.tracks.map(x => [x.count, x.emptyText, x.firstStart, x.lastEnd]), [[2, 1, 1, 5], [0, 0, -1, -1]])
    assert.deepEqual(r.data.markers.map(m => m.name), ['QC: gap', 'mine'])
}
// isOffline true wins even when the file is there; old Premiere without isOffline falls back to the file check
{
    const { ctx, seq } = build()
    seq.videoTracks[0].clips[0].projectItem.isOffline = () => true
    assert.equal(call(ctx, 'nimbusQcScan').data.clips[0].offline, true)
    const b = build()
    b.seq.videoTracks[0].clips[0].projectItem = item('D:/ok.mov', { noIsOffline: true })
    assert.equal(call(b.ctx, 'nimbusQcScan').data.clips[0].offline, false)
}
// no caption support, no sequence
{
    const { ctx } = build({ noCaptions: true })
    assert.equal(call(ctx, 'nimbusQcScan').data.captions.supported, false)
    ctx.app.project.activeSequence = null
    assert.equal(call(ctx, 'nimbusQcScan').success, false)
}
// mark: replaces only our own markers, adds with colour, verifies by readback
{
    const { ctx, markers } = build({ markers: [marker(2, 'QC: gap'), marker(3, 'mine'), marker(4, 'QC: black frames')] })
    const r = call(ctx, 'nimbusQcMark', { prefix: 'QC: ', replace: true, markers: [{ time: 5, name: 'QC: offline media', comment: 'x', color: 1, duration: 2 }, { time: 9, name: 'QC: gap', color: 3 }] })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.removed, 2); assert.equal(r.data.added, 2); assert.equal(r.data.verified, true)
    assert.deepEqual(markers.map(m => m.name), ['mine', 'QC: offline media', 'QC: gap'])
    assert.equal(markers[1].colorIndex, 1); assert.equal(markers[1].end.seconds, 7)
    // clear only
    const c = call(ctx, 'nimbusQcMark', { prefix: 'QC: ', replace: true, markers: [] })
    assert.equal(c.data.removed, 2); assert.equal(c.data.verified, true)
    assert.deepEqual(markers.map(m => m.name), ['mine'])
}
// mark: failures are reported, never claimed
{
    const a = build({ noCreate: true })
    const r = call(a.ctx, 'nimbusQcMark', { markers: [{ time: 1, name: 'QC: x', color: 1 }] })
    assert.equal(r.data.verified, false); assert.equal(r.data.added, 0)
    const b = build({ dropColor: true })
    const r2 = call(b.ctx, 'nimbusQcMark', { markers: [{ time: 1, name: 'QC: x', color: 1 }] })
    assert.equal(r2.data.verified, false)                  // colour did not stick
    const c = build({ markers: [marker(1, 'QC: gap')], noDelete: true })
    const r3 = call(c.ctx, 'nimbusQcMark', { replace: true, markers: [] })
    assert.equal(r3.data.verified, false); assert.equal(r3.data.removed, 0)
    const d = build()
    assert.equal(call(d.ctx, 'nimbusQcMark', { markers: [{ time: -1, name: 'x', color: 1 }] }).data.verified, false)
}
console.log('Passed: editing qc (scan, markers)')
