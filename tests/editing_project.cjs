// host/nimbus/project.jsx (scan, apply, find files) against a fake Premiere project panel.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

// ---- project tree
let nid = 0
function mkItem(name, opts = {}) {
    const it = {
        name, nodeId: opts.nodeId || 'n' + (++nid), type: opts.bin ? 2 : 1, label: opts.label || 0, offline: !!opts.offline,
        mediaPath: opts.path || '', parent: null,
        getMediaPath() { return this.mediaPath }, isOffline() { return this.offline },
        getColorLabel() { return this.label }, setColorLabel(i) { this.label = i },
        moveBin(dest) { this.parent.kids.splice(this.parent.kids.indexOf(this), 1); dest.kids.push(this); this.parent = dest },
        canChangeMediaPath() { return !opts.locked },
        changeMediaPath(p) { this.mediaPath = p; this.offline = false; return true },
        deleteBin() { this.parent.kids.splice(this.parent.kids.indexOf(this), 1) },
        createBin(n) { const b = mkItem(n, { bin: true }); b.parent = this; this.kids.push(b); return b },
        kids: [],
    }
    it.kids = []
    Object.defineProperty(it, 'children', { get() { const c = this.kids.slice(); return Object.defineProperty(c, 'numItems', { get() { return c.length } }) } })
    if (opts.badRename) Object.defineProperty(it, 'name', { get() { return name }, set() { } })
    return it
}
const root = mkItem('root', { bin: true })
const add = (parent, it) => { it.parent = parent; parent.kids.push(it); return it }
const day1 = add(root, mkItem('Day 1', { bin: true }))
const clipA = add(day1, mkItem('A.mov', { path: '/m/A.mov', nodeId: 'A' }))
const clipB = add(root, mkItem('B.mov', { path: '/m/B.mov', nodeId: 'B' }))
const clipOff = add(root, mkItem('Off.mov', { path: '/old/Off.mov', offline: true, nodeId: 'OFF' }))
const seqItem = add(root, mkItem('Main', { nodeId: 'SEQ' }))
const emptyBin = add(root, mkItem('Empty', { bin: true }))
const fullBin = add(root, mkItem('Full', { bin: true }))
add(fullBin, mkItem('Inner', { bin: true }))
add(fullBin, mkItem('x.wav', { path: '/m/x.wav', nodeId: 'X' }))

const mkClip = (item, s, e) => ({ projectItem: item, start: t(s), end: t(e) })
const track = clips => ({ clips: coll(clips, 'numItems') })
const seq = { name: 'Main', projectItem: seqItem,
    videoTracks: coll([track([mkClip(clipA, 0, 5), mkClip(clipA, 10, 12)])], 'numTracks'),
    audioTracks: coll([track([mkClip(clipA, 0, 5)])], 'numTracks') }
const seq2 = { name: 'Teaser', projectItem: mkItem('Teaser', { nodeId: 'SEQ2' }),
    videoTracks: coll([track([mkClip(clipA, 1, 2), mkClip(seqItem, 2, 3)])], 'numTracks'), audioTracks: coll([], 'numTracks') }

// ---- files for the search
function mkFolder(name, kids) { const f = new FakeFolder(name); f.kids = kids; return f }
class FakeFile { constructor(p) { this.path = p; const nm = p.split('/').pop(); this.name = nm; this.fsName = p; this.exists = disk.has(p); this.length = 1234; this.modified = { getTime: () => 1700000000000 } } }
class FakeFolder { constructor(p) { this.path = p; this.name = p.split('/').pop(); this.fsName = p; this.kids = tree[p] || []; this.exists = p in tree || !!this.kids.length } getFiles() { return this.kids.map(k => k.endsWith('/') ? new FakeFolder(k.slice(0, -1)) : new FakeFile(k)) } }
const tree = { '/search': ['/search/sub/', '/search/.hidden/', '/search/Off.mov', '/search/readme.txt'], '/search/sub': ['/search/sub/off.MOV', '/search/sub/Off.mp4'], '/search/.hidden': ['/search/.hidden/Off.mov'] }
const disk = new Set(['/search/Off.mov', '/search/sub/off.MOV', '/search/sub/Off.mp4', '/search/.hidden/Off.mov', '/m/good.mov'])

const ctx = { app: { project: { rootItem: root, name: 'P', sequences: coll([seq, seq2], 'numSequences') }, getCurrentProjectViewSelection: () => [clipB, day1] },
    File: FakeFile, Folder: FakeFolder, ProjectItemType: { CLIP: 1, BIN: 2, ROOT: 3, FILE: 4 } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const scan = spec => { const r = call('nimbusProjectScan', { specJson: JSON.stringify(spec || {}) }); assert.equal(r.success, true, JSON.stringify(r)); return r.data }
const apply = ops => { const r = call('nimbusProjectApply', { specJson: JSON.stringify({ ops }) }); assert.equal(r.success, true, JSON.stringify(r)); return r.data }

// ---- scan
let d = scan({ usage: 'full' })
const by = id => d.items.filter(i => i.id === id)[0]
assert.equal(d.items.length, 9)
assert.deepEqual(d.selection, ['B', day1.nodeId])
assert.equal(by('A').bin, 'Day 1')
assert.equal(by('A').uses, 3)                       // 2 video clips in Main + 1 in Teaser (audio link not double counted)
assert.deepEqual(by('A').sequences, { Main: 3, Teaser: 1 })
assert.equal(by('A').usedAt.length, 4)
assert.equal(by('A').usedAt[0].kind, 'video')
assert.equal(by('B').uses, 0)
assert.equal(by('SEQ').isSequence, true)
assert.equal(by('SEQ').uses, 1)                     // nested in Teaser
assert.equal(by('OFF').offline, true)
assert.equal(by('X').bin, 'Full')
assert.equal(d.items.filter(i => i.isBin).length, 4)
assert.equal(d.items.filter(i => i.name === 'Empty')[0].children, 0)
assert.equal(d.items.filter(i => i.name === 'Inner')[0].bin, 'Full')
d = scan({ usage: 'none' })
assert.equal(by('A').uses, undefined)
d = scan({ files: true })
assert.equal(by('A').size, undefined)                // /m/A.mov does not exist on the fake disk
assert.equal(scan({}).items.length, 9)

// ---- apply: ensure bins, move (creates nested bins), verify by rescan
let r = apply([{ op: 'move', id: 'B', bin: 'Video/2025-03' }, { op: 'move', id: 'A', bin: 'Day 1' }])
assert.equal(r.results[0].ok, true)
assert.equal(r.results[0].changed, true)
assert.equal(r.results[0].verified, true)
assert.equal(r.results[1].changed, false)             // already there: no change, no undo step
assert.equal(r.binsCreated, 2)
assert.equal(r.undoSteps, 3)                          // 2 bins + 1 move
assert.equal(by('B') === undefined, false)
assert.equal(scan().items.filter(i => i.id === 'B')[0].bin, 'Video/2025-03')
assert.equal(r.verified, true)

// ---- rename / label with read-back
r = apply([{ op: 'rename', id: 'A', name: 'Interview A' }, { op: 'rename', id: 'A', name: 'Interview A' }, { op: 'label', id: 'A', color: 13 }, { op: 'label', id: 'A', color: 13 }])
assert.deepEqual(r.results.map(x => x.changed), [true, false, true, false])
assert.equal(clipA.name, 'Interview A')
assert.equal(clipA.label, 13)
assert.equal(r.undoSteps, 2)
const stuck = mkItem('Locked name', { badRename: true, nodeId: 'STUCK' }); add(root, stuck)
r = apply([{ op: 'rename', id: 'STUCK', name: 'New' }])
assert.equal(r.results[0].ok, true)
assert.equal(r.results[0].verified, false)            // the name did not change: never claimed
assert.equal(r.verified, false)

// ---- relink
r = apply([{ op: 'relink', id: 'OFF', path: '/search/Off.mov' }, { op: 'relink', id: 'B', path: '/nope/missing.mov' }])
assert.equal(r.results[0].ok, true)
assert.equal(r.results[0].verified, true)
assert.equal(clipOff.mediaPath, '/search/Off.mov')
assert.equal(clipOff.offline, false)
assert.equal(r.results[1].ok, false)
assert.match(r.results[1].error, /not found/)
const locked = add(root, mkItem('Locked', { path: '/old/l.mov', offline: true, locked: true, nodeId: 'LOCK' }))
r = apply([{ op: 'relink', id: 'LOCK', path: '/m/good.mov' }])
assert.equal(r.results[0].ok, false)

// ---- delete bins: only empty ones, deepest first, rescan verifies
r = apply([{ op: 'deleteBin', id: 'n' + 0 }, { op: 'deleteBin', id: emptyBin.nodeId }, { op: 'deleteBin', id: fullBin.nodeId }])
assert.equal(r.results[0].ok, false)                  // unknown id
assert.equal(r.results[1].ok, true)
assert.equal(r.results[1].verified, true)
assert.equal(r.results[2].ok, false)
assert.match(r.results[2].error, /not empty/)
assert.equal(root.kids.indexOf(emptyBin), -1)
r = apply([{ op: 'bogus', id: 'A' }])
assert.equal(r.results[0].ok, false)
assert.equal(call('nimbusProjectApply', { specJson: '{bad' }).success, false)

// ---- find files: names, stems, hidden folders skipped, depth, time limit
let f = call('nimbusProjectFindFiles', { specJson: JSON.stringify({ roots: ['/search', '/nowhere'], names: ['Off.mov'] }) })
assert.equal(f.success, true)
const names = f.data.found.map(x => x.path).sort()
assert.deepEqual(names, ['/search/Off.mov', '/search/sub/Off.mp4', '/search/sub/off.MOV'])
assert.equal(f.data.found.filter(x => x.path === '/search/sub/Off.mp4')[0].match, 'stem')
assert.equal(f.data.found.filter(x => x.path === '/search/sub/off.MOV')[0].match, 'name')
assert.deepEqual(f.data.badRoots, ['/nowhere'])
assert.equal(f.data.truncated, false)
f = call('nimbusProjectFindFiles', { specJson: JSON.stringify({ roots: ['/search'], names: ['Off.mov'], maxDepth: 0 }) })
assert.deepEqual(f.data.found.map(x => x.path), ['/search/Off.mov'])
f = call('nimbusProjectFindFiles', { specJson: JSON.stringify({ roots: ['/search'], names: ['Off.mov'], maxFiles: 1 }) })
assert.equal(f.data.truncated, true)

// ---- no project
ctx.app.project = null
assert.equal(call('nimbusProjectScan', { specJson: '{}' }).success, false)
assert.equal(call('nimbusProjectApply', { specJson: '{}' }).success, false)
console.log('Passed: project skill (scan, apply, relink, find files)')
