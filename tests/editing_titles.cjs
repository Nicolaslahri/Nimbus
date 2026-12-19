// nimbusTitlesPlace and nimbusTitlesMogrt (host/nimbus/titles.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const mkclip = (name, s, e, item) => ({ name, start: t(s), end: t(e), projectItem: item })
const mktrack = (name, clips = [], locked = false) => ({ name, isLocked: () => locked, isMuted: () => false, isTargeted: () => true, clips: coll(clips, 'numItems') })

const files = new Set(['/tmp/lt-ann.mov', '/tmp/tx-hi.mov', '/tmp/Fancy.mogrt'])
const bins = coll([], 'numItems')
const rootChildren = coll([], 'numItems')
const root = { children: rootChildren, createBin(name) { const b = { name, type: 2, children: coll([], 'numItems') }; rootChildren.push(b); return b } }
let imports = 0
const videoTracks = coll([mktrack('V1', [mkclip('Cam', 0, 30, null)])], 'numTracks')
let mgtText = JSON.stringify({ textEditValue: 'Placeholder', fontTextRunLength: [11] })
let mgtClip = null
const seq = {
    name: 'Edit', videoTracks, audioTracks: coll([mktrack('A1')], 'numTracks'),
    addTrack() { videoTracks.push(mktrack('V' + (videoTracks.length + 1))) },
    overwriteClip(item, time, v, a) { videoTracks[v].clips.push(mkclip(item.name, time.seconds, time.seconds + 4, item)) },
    importMGT(path, ticks, v, a) {
        const s = Number(ticks) / T
        mgtClip = mkclip('Fancy', s, s + 5, null)
        mgtClip.getMGTComponent = () => ({ properties: coll([{ displayName: 'Opacity', getValue: () => 100, setValue() {} },
            { displayName: 'Source Text', getValue: () => mgtText, setValue(v) { mgtText = v } }], 'numItems') })
        videoTracks[v].clips.push(mgtClip)
        return true
    },
}
const ctx = {
    app: { project: { activeSequence: seq, rootItem: root,
        importFiles(paths, suppress, bin) { imports++; const p = paths[0]; bin.children.push({ name: p.split('/').pop(), getMediaPath: () => p, getInPoint: () => t(0), getOutPoint: () => t(4) }); return true } },
        enableQE() {} },
    Time: function () { this.seconds = 0 },
    ProjectItemType: { BIN: 2 },
    File: function (p) { this.fsName = p; this.exists = files.has(p) },
    qe: { project: { getActiveSequence: () => null } },
}
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// first title: imports into a new Nimbus Graphics bin, adds V2, overwrites, verifies
let r = call('nimbusTitlesPlace', { path: '/tmp/lt-ann.mov', bin: 'Nimbus Graphics', start: 10, track: 1, seconds: 4, label: 'Lower third Ann' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(r.data.trackIndex, 1)
assert.equal(r.data.addedTracks, 1)
assert.equal(r.data.imported, true)
assert.equal(r.data.start, 10)
assert.equal(r.data.name, 'Lower third Ann')
assert.equal(r.data.undoSteps, 3)
assert.equal(rootChildren[0].name, 'Nimbus Graphics')
assert.equal(videoTracks.length, 2)

// the same file again: not imported twice, bin not duplicated; a different time on the same track
r = call('nimbusTitlesPlace', { path: '/tmp/lt-ann.mov', bin: 'Nimbus Graphics', start: 20, track: 1, seconds: 4 })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.imported, false)
assert.equal(imports, 1)
assert.equal(rootChildren.length, 1)
assert.equal(r.data.undoSteps, 1)

// busy track: refuses and changes nothing
const before = videoTracks[1].clips.length
r = call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', bin: 'Nimbus Graphics', start: 11, track: 1, seconds: 2 })
assert.equal(r.success, false)
assert.match(r.error, /already has a clip/)
assert.equal(videoTracks[1].clips.length, before)
r = call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', bin: 'Nimbus Graphics', start: 5, track: 0, seconds: 2 })
assert.equal(r.success, false)

// locked track, missing file, bad numbers
videoTracks.push(mktrack('V3', [], true))
r = call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', bin: 'Nimbus Graphics', start: 1, track: 2, seconds: 2 })
assert.match(r.error, /locked/)
r = call('nimbusTitlesPlace', { path: '/tmp/nope.mov', bin: 'Nimbus Graphics', start: 1, track: 1, seconds: 2 })
assert.match(r.error, /missing/)
assert.equal(call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', start: -1, track: 1 }).success, false)
assert.equal(call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', start: 1, track: 'x' }).success, false)

// a track far above: every missing track is added
r = call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', bin: 'Nimbus Graphics', start: 2, track: 5, seconds: 2 })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.addedTracks, 3)
assert.equal(videoTracks.length, 6)

// MOGRT: inserted, text written through the JSON text parameter and read back
r = call('nimbusTitlesMogrt', { path: '/tmp/Fancy.mogrt', start: 40, track: 3, seconds: 3, textsJson: JSON.stringify(['Ann Lee', 'Host']) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.textFields, 1)
assert.equal(r.data.texts[0].ok, true)
assert.equal(r.data.texts[1].ok, false)            // the template has only one text field
assert.equal(r.data.verified, false)               // so the result admits not everything went in
assert.equal(JSON.parse(mgtText).textEditValue, 'Ann Lee')
assert.equal(r.data.resized, true)
assert.equal(r.data.end, 43)
r = call('nimbusTitlesMogrt', { path: '/tmp/Fancy.mogrt', start: 50, track: 3, seconds: 0, textsJson: JSON.stringify(['Only one']) })
assert.equal(r.data.verified, true)
assert.equal(r.data.resized, null)
assert.equal(call('nimbusTitlesMogrt', { path: '/tmp/none.mogrt', start: 1, track: 1 }).success, false)
assert.equal(call('nimbusTitlesMogrt', { path: '/tmp/Fancy.mogrt', start: 1, track: 1, textsJson: 'not json' }).success, false)

// no sequence
ctx.app.project.activeSequence = null
assert.equal(call('nimbusTitlesPlace', { path: '/tmp/tx-hi.mov', start: 1, track: 1 }).success, false)
console.log('Passed: titles (place, reuse, busy/locked guards, track add, MOGRT text)')
