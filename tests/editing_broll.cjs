// host/nimbus/broll.jsx against a fake Premiere object model: project index, placing with source ranges, safety checks.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

// ---- project: root > [talk.mp4, B-Roll > [serum.mp4 (10 s), logo.png (still)], Seq (sequence)]
const BIN = 2, CLIP = 1
function projectItem(name, path, dur, extra = {}) {
    const it = { type: CLIP, name, nodeId: 'n-' + name, marks: { in: 0, out: dur }, dur,
        getMediaPath: () => path, isSequence: () => false, isOffline: () => !!extra.offline,
        getInPoint: () => t(it.marks.in), getOutPoint: () => t(it.marks.out),
        setInPoint: (v, mt) => { if (extra.refuseMarks) return false; it.marks.in = Number(v); return true },
        setOutPoint: (v, mt) => { if (extra.refuseMarks) return false; it.marks.out = Number(v); return true },
        getProjectMetadata: () => extra.meta || '' }
    return it
}
const bin = (name, kids) => ({ type: BIN, name, children: coll(kids, 'numItems') })
const serum = projectItem('serum.mp4', 'D:/footage/serum.mp4', 10, { meta: '<x:xmpmeta><dc:description><rdf:Alt><rdf:li>Pouring vitamin C serum</rdf:li></rdf:Alt></dc:description><xmpDM:scene>Kitchen</xmpDM:scene></x:xmpmeta>' })
const logo = projectItem('logo.png', 'D:/footage/logo.png', 5)
const seqItem = projectItem('Seq', '', 0); seqItem.isSequence = () => true
const talk = projectItem('talk.mp4', 'D:/footage/talk.mp4', 60)
const refuse = projectItem('refuse.mp4', 'D:/footage/refuse.mp4', 8, { refuseMarks: true })
const offline = projectItem('gone.mp4', 'D:/footage/gone.mp4', 8, { offline: true })
const root = bin('', [talk, bin('B-Roll', [serum, logo, refuse]), seqItem])
root.children = coll([talk, bin('B-Roll', [serum, logo, refuse, offline]), seqItem], 'numItems')

// ---- sequence: V1 talk 0-60, A1 talk 0-60; overwriteClip on a track brings the item's marked range
function mkTrack(clips) {
    const tr = { clips: coll(clips, 'numItems'), locked: false, isLocked: () => tr.locked }
    tr.overwriteClip = (item, time) => {
        const len = item.marks.out - item.marks.in
        const s = time.seconds
        const keep = tr.clips.filter(c => c.end.seconds <= s || c.start.seconds >= s + len)
        tr.clips.length = 0; keep.forEach(c => tr.clips.push(c))
        const c = { name: item.name, start: t(s), end: t(s + len), inPoint: t(item.marks.in), outPoint: t(item.marks.out) }
        Object.defineProperty(c, 'end', { get() { return this._end }, set(v) { if (tr.noTrim) return; this._end = v }, configurable: true })
        c._end = t(s + len)
        tr.clips.push(c)
    }
    return tr
}
const v1 = mkTrack([{ name: 'talk', start: t(0), end: t(60) }]); const a1 = mkTrack([{ name: 'talk', start: t(0), end: t(60) }])
const v2 = mkTrack([])
const videoTracks = coll([v1, v2], 'numTracks')
let added = 0
const seq = { name: 'S', videoTracks, audioTracks: coll([a1], 'numTracks'), addTrack: () => { videoTracks.push(mkTrack([])); added++ } }
const ctx = { app: { project: { activeSequence: seq, rootItem: root } }, Time: function () { this.seconds = 0 },
    ProjectItemType: { CLIP: 1, BIN: 2, ROOT: 3, FILE: 4 } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const place = items => call('nimbusBrollPlace', { specJson: JSON.stringify({ tolerance: 0.1, items }) })
const near = (a, b, m) => assert.ok(Math.abs(a - b) < 1e-6, (m || '') + ' expected ' + b + ' got ' + a)

// 1. index: footage only (no sequences), bin paths, length, notes; offline flagged
let r = call('nimbusBrollIndex', { optionsJson: JSON.stringify({ meta: true }) })
assert.equal(r.success, true, JSON.stringify(r))
const names = r.data.items.map(i => i.name)
assert.deepEqual(names, ['talk.mp4', 'serum.mp4', 'logo.png', 'refuse.mp4', 'gone.mp4'])
const s = r.data.items[1]
assert.equal(s.bin, 'B-Roll'); assert.equal(s.duration, 10); assert.equal(s.nodeId, 'n-serum.mp4')
assert.match(s.meta, /Pouring vitamin C serum/); assert.match(s.meta, /Kitchen/)
assert.equal(r.data.items[4].offline, true)
assert.equal(r.data.bins['B-Roll'], 4)
r = call('nimbusBrollIndex', { optionsJson: JSON.stringify({ meta: false, limit: 2 }) })
assert.equal(r.data.items.length, 2); assert.equal(r.data.truncated, true); assert.equal(r.data.items[1].meta, '')

// 2. place a piece of a long clip: source range applied, marks restored afterwards, V2 clip at the right time
r = place([{ nodeId: 'n-serum.mp4', mediaPath: 'D:/footage/serum.mp4', name: 'serum.mp4', track: 1, start: 9.72, duration: 3, inSeconds: 2, sourceSeconds: 10 }])
assert.equal(r.success, true, JSON.stringify(r))
let row = r.data.results[0]
assert.equal(row.ok, true, JSON.stringify(row)); assert.equal(row.verified, true, JSON.stringify(row))
near(row.actualStart, 9.72); near(row.length, 3); assert.equal(row.marksRestored, true)
near(v2.clips[0].inPoint.seconds, 2); near(v2.clips[0].outPoint.seconds, 5)
near(serum.marks.in, 0); near(serum.marks.out, 10)
assert.equal(r.data.audioUntouched, true); assert.equal(r.data.undoSteps, 1)
assert.equal(a1.clips.length, 1, 'the dialogue audio is never touched')

// 3. a clip already in the way: refused, nothing changes
r = place([{ nodeId: 'n-serum.mp4', mediaPath: 'D:/footage/serum.mp4', name: 'serum.mp4', track: 1, start: 11, duration: 3, inSeconds: 5, sourceSeconds: 10 }])
row = r.data.results[0]
assert.equal(row.ok, false); assert.match(row.error, /already has a clip/); assert.equal(v2.clips.length, 1)

// 4. locked track and missing footage
v2.locked = true
r = place([{ nodeId: 'n-serum.mp4', name: 'serum.mp4', track: 1, start: 30, duration: 3, inSeconds: 0, sourceSeconds: 10 }])
assert.match(r.data.results[0].error, /locked/)
v2.locked = false
r = place([{ nodeId: 'n-nope', mediaPath: 'D:/nope.mp4', name: 'nope', track: 1, start: 30, duration: 3, inSeconds: 0, sourceSeconds: 10 }])
assert.match(r.data.results[0].error, /not found/)

// 5. a new track is added when the target does not exist yet
r = place([{ nodeId: 'n-serum.mp4', name: 'serum.mp4', track: 2, start: 40, duration: 2, inSeconds: 6, sourceSeconds: 10 }])
assert.equal(r.data.results[0].ok, true, JSON.stringify(r)); assert.equal(added, 1); assert.equal(r.data.addedTracks, 1)
assert.equal(r.data.undoSteps, 2)
assert.equal(videoTracks.length, 3)

// 6. footage that refuses source marks comes in whole and is trimmed to the plan; a still takes the planned length
r = place([{ nodeId: 'n-refuse.mp4', name: 'refuse.mp4', track: 1, start: 20, duration: 3, inSeconds: 0, sourceSeconds: 8 },
           { nodeId: 'n-logo.png', name: 'logo.png', track: 1, start: 25, duration: 2, inSeconds: 0, sourceSeconds: 0 }])
assert.equal(r.data.results[0].ok, true, JSON.stringify(r.data.results[0])); near(r.data.results[0].length, 3)
assert.equal(r.data.results[0].verified, true)
near(r.data.results[1].length, 2)

// 7. when trimming is impossible the result says so instead of claiming success
v2.noTrim = true
r = place([{ nodeId: 'n-refuse.mp4', name: 'refuse.mp4', track: 1, start: 50, duration: 3, inSeconds: 0, sourceSeconds: 8 }])
assert.equal(r.data.results[0].ok, true); assert.equal(r.data.results[0].verified, false); assert.match(r.data.results[0].note, /not the planned/)
v2.noTrim = false

// 8. no sequence / no project
ctx.app.project.activeSequence = null
assert.equal(place([]).success, false)
console.log('Passed: editing broll (index, placing, source ranges, safety)')
