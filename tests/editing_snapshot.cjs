// host/nimbus/snapshot.jsx against a fake Premiere object model: sequences with clone(), bins, moveBin, openSequence, File.copy.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

let nextId = 1, projectSequences, active, rootItem, files, folders, saves, behaviour
const mkBin = (name, parent) => {
    const kids = []
    const b = { name, type: 2, nodeId: 'bin-' + name, children: coll(kids, 'numItems'), _kids: kids, parent,
        createBin(n) { if (behaviour.noCreateBin) return null; const nb = mkBin(n, b); kids.push(nb); return nb } }
    return b
}
function mkSeq(name, nclips) {
    const id = 'SEQ' + nextId++
    const clips = []
    for (let i = 0; i < nclips; i++) clips.push({ name: 'c' + i })
    const s = { name, sequenceID: id, timebase: String(Math.round(T / 30)), _pos: 12, _in: 1, _out: 8,
        videoTracks: coll([{ clips: coll(clips, 'numItems') }], 'numTracks'), audioTracks: coll([{ clips: coll([], 'numItems') }], 'numTracks'),
        getPlayerPosition() { return t(this._pos) }, setPlayerPosition(ticks) { this._pos = Number(ticks) / T },
        getInPointAsTime() { return t(this._in) }, getOutPointAsTime() { return t(this._out) },
        setInPoint(x) { if (!behaviour.marksIgnored) this._in = Number(x) }, setOutPoint(x) { if (!behaviour.marksIgnored) this._out = Number(x) },
        clone() {
            if (behaviour.cloneFails) return false
            const c = mkSeq(name + ' Copy', nclips)
            c._pos = this._pos; c._in = this._in; c._out = this._out
            if (behaviour.cloneActivates) active = c
            if (behaviour.cloneResetsMarks) { this._in = 0; this._out = 99 }
            return true
        } }
    s.projectItem = { get name() { return s.name }, _bin: rootItem, moveBin(bin) { if (behaviour.moveFails) throw new Error('moveBin refused'); s.projectItem._bin = bin; s.projectItem.parent = bin } , parent: rootItem }
    projectSequences.push(s)
    return s
}
const reset = (b = {}) => {
    behaviour = b; nextId = 1; projectSequences = []; files = { 'D:\\Edits\\Show.prproj': 'data' }; folders = {}; saves = 0
    rootItem = mkBin('root', null)
    const main = mkSeq('Main', 5); mkSeq('Other', 2)
    active = main
}
reset()
// ExtendScript takes both separators; the fake stores native Windows keys so the code's forward-slash form must resolve to them
const nat = p => String(p).replace(/\//g, '\\')
function File(path) { this.path = nat(path); Object.defineProperty(this, 'exists', { get: () => this.path in files }) }
File.prototype.copy = function (dest) { if (behaviour.copyFails) return false; files[nat(dest)] = files[this.path]; return true }
function Folder(path) { this.path = nat(path); Object.defineProperty(this, 'exists', { get: () => !!folders[this.path] }) }
Folder.prototype.create = function () { if (behaviour.noFolder) return false; folders[this.path] = true; return true }
const app = { enableQE() {}, project: {
    get activeSequence() { return active }, set activeSequence(s) { active = s },
    get sequences() { return Object.defineProperty(projectSequences, 'numSequences', { get() { return projectSequences.length }, configurable: true }) },
    get rootItem() { return rootItem },
    path: 'D:\\Edits\\Show.prproj',
    save() { saves++; return behaviour.saveFalse ? false : true },
    openSequence(id) { const s = projectSequences.find(x => x.sequenceID === id); if (!s || behaviour.openFails) return false; active = s; return true },
    deleteSequence(s) { projectSequences.splice(projectSequences.indexOf(s), 1) } } }
const ctx = { app, File, Folder, Time: function () {} }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const ok = (fn, args) => { const r = call(fn, args); assert.equal(r.success, true, fn + ': ' + JSON.stringify(r)); return r.data }
const bins = () => rootItem._kids.filter(k => k.type === 2)
const snapBin = () => bins().find(b => b.name === 'Nimbus Snapshots')

// ---- probe
let p = ok('nimbusSnapshotProbe')
assert.equal(p.sequenceClone, true); assert.equal(p.itemMoveBin, true); assert.equal(p.fileCopy, true); assert.equal(p.rootCreateBin, true)

// ---- take: clone found by id diff, renamed, binned, original stays active with playhead and marks
const main = projectSequences[0]
let r = ok('nimbusSnapshotTake', { label: 'Silence | cut', bulk: false, keep: 20 })
assert.equal(projectSequences.length, 3)
assert.match(r.name, /^SNAP \d{6} Silence cut \| Main$/)
assert.equal(r.label, 'Silence cut'); assert.equal(r.origName, 'Main'); assert.equal(r.origId, main.sequenceID)
assert.equal(r.inBin, true); assert.equal(snapBin()._kids.length, 0, 'moveBin only sets the item bin in this fake')
assert.equal(projectSequences[2].projectItem._bin.name, 'Nimbus Snapshots')
assert.equal(active, main); assert.equal(main._pos, 12)
assert.equal(r.clips, 5); assert.equal(r.backup, null)
assert.equal(bins().length, 1)
const snap1 = r.id

// bin is reused, not duplicated
ok('nimbusSnapshotTake', { label: 'Second', bulk: false, keep: 20 })
assert.equal(bins().length, 1)
assert.equal(projectSequences.length, 4)

// clone that steals the active sequence: reopened, playhead restored
reset({ cloneActivates: true })
projectSequences[0]._pos = 33
r = ok('nimbusSnapshotTake', { label: 'x' })
assert.equal(active, projectSequences[0]); assert.equal(active._pos, 33)
assert.equal(r.activeKept, true)

// marks the clone disturbed are put back and read back; a silent setInPoint is reported, not trusted
reset({ cloneResetsMarks: true })
r = ok('nimbusSnapshotTake', { label: 'x' })
assert.equal(projectSequences[0]._in, 1); assert.equal(projectSequences[0]._out, 8); assert.deepEqual(r.problems, [])
reset({ cloneResetsMarks: true, marksIgnored: true })
r = ok('nimbusSnapshotTake', { label: 'x' })
assert.ok(r.problems.includes('in point not restored') && r.problems.includes('out point not restored'), JSON.stringify(r.problems))

// failure paths: nothing half-made
reset({ cloneFails: true })
assert.equal(call('nimbusSnapshotTake', { label: 'x' }).success, false)
assert.equal(projectSequences.length, 2)
reset({ moveFails: true })
r = ok('nimbusSnapshotTake', { label: 'x' })
assert.equal(r.inBin, false); assert.ok(r.problems.length >= 1)
assert.equal(projectSequences.length, 3, 'snapshot still exists when the move fails')
reset({ noCreateBin: true })
r = ok('nimbusSnapshotTake', { label: 'x' })
assert.equal(r.inBin, false)
active = null
assert.equal(call('nimbusSnapshotTake', { label: 'x' }).success, false)

// ---- bulk: save + copy into Nimbus Backups
reset()
r = ok('nimbusSnapshotTake', { label: 'before bulk', bulk: true })
assert.equal(saves, 1)
assert.equal(r.backup.ok, true)
assert.match(r.backup.path, /^D:\\Edits\\Nimbus Backups\\Show_\d{8}-\d{6}\.prproj$/)
assert.ok(files[r.backup.path])
assert.ok(folders['D:\\Edits\\Nimbus Backups'])
reset({ copyFails: true })
r = ok('nimbusSnapshotTake', { label: 'net', bulk: true })
assert.equal(r.backup.ok, false); assert.match(r.backup.error, /File\.copy failed/)
assert.ok(r.id, 'snapshot still succeeded when backup failed')
reset({ saveFalse: true })
r = ok('nimbusSnapshotTake', { label: 'net', bulk: true })
assert.equal(r.backup.ok, false)

// backup path building (same algorithm as editing/snapshot.py backup_path)
const bp = (a, b) => ctx._snapBackupPath(a, b)
assert.equal(bp('D:\\Edits\\Show.prproj', '20261220-101500'), 'D:\\Edits\\Nimbus Backups\\Show_20261220-101500.prproj')
assert.equal(bp('/home/n/Show.PRPROJ', '20261220-101500'), '/home/n/Nimbus Backups/Show_20261220-101500.prproj')
assert.equal(bp('\\\\nas\\share\\proj\\A B.prproj', 's'), '\\\\nas\\share\\proj\\Nimbus Backups\\A B_s.prproj')
assert.equal(bp('Show.prproj', 's'), 'Nimbus Backups/Show_s.prproj')

// ---- list
reset()
ok('nimbusSnapshotTake', { label: 'one' }); ok('nimbusSnapshotTake', { label: 'two words' })
let list = ok('nimbusSnapshotList')
assert.equal(list.snapshots.length, 2)
assert.deepEqual(list.snapshots.map(x => x.label), ['one', 'two words'])
assert.equal(list.snapshots[0].origName, 'Main'); assert.equal(list.snapshots[0].clips, 5)
assert.equal(list.activeId, projectSequences[0].sequenceID)
projectSequences[2].name = 'SNAP garbage'                                     // not a snapshot name: ignored
assert.equal(ok('nimbusSnapshotList').snapshots.length, 1)
projectSequences[2].name = 'SNAP 000000 one | Main'

// ---- restore never deletes; the snapshot itself stays (a clone becomes live)
reset()
const live = projectSequences[0]
ok('nimbusSnapshotTake', { label: 'before cut' })
const snapSeq = projectSequences[2]
live.videoTracks[0].clips.length = 2                                          // the "edit" that happened afterwards
const countBefore = projectSequences.length
r = ok('nimbusSnapshotRestore', { id: snapSeq.sequenceID, originalId: live.sequenceID })
assert.equal(projectSequences.length, countBefore + 1, 'only added: one restored copy')
assert.ok(projectSequences.includes(live), 'the edited sequence is still there')
assert.equal(active.name, 'Main'); assert.notEqual(active, snapSeq); assert.notEqual(active, live)
assert.equal(active.sequenceID, r.id); assert.equal(r.snapshotId, snapSeq.sequenceID)
assert.match(live.name, /^Main \(before restore \d{6}\)$/)
assert.equal(r.previousId, live.sequenceID); assert.equal(r.clips, 5); assert.equal(r.verified, true)
assert.equal(active.projectItem._bin, rootItem, 'restored copy sits next to the original, not in the snapshot bin')
assert.match(snapSeq.name, /^SNAP \d{6} before cut \| Main$/, 'snapshot untouched, can be restored again')
assert.equal(ok('nimbusSnapshotList').snapshots.length, 1)
// restoring twice works (undo history keeps pointing at the same snapshot id)
r = ok('nimbusSnapshotRestore', { id: snapSeq.sequenceID })
assert.equal(active.name, 'Main'); assert.equal(r.clips, 5)
assert.equal(projectSequences.filter(s => /before restore/.test(s.name)).length, 2)
// restoring a missing or non-snapshot id changes nothing
assert.equal(call('nimbusSnapshotRestore', { id: 'nope' }).success, false)
assert.equal(call('nimbusSnapshotRestore', { id: projectSequences[1].sequenceID }).success, false)
// restore when openSequence fails: error says where things are, nothing deleted
reset()
ok('nimbusSnapshotTake', { label: 'a' })
const s2 = projectSequences[2]; behaviour.openFails = true
r = call('nimbusSnapshotRestore', { id: s2.sequenceID })
assert.equal(r.success, false); assert.match(r.error, /before restore/)
assert.equal(projectSequences.length, 4)
// clone fails: the current sequence gets its name back, nothing changes
reset()
ok('nimbusSnapshotTake', { label: 'a' })
behaviour.cloneFails = true
r = call('nimbusSnapshotRestore', { id: projectSequences[2].sequenceID })
assert.equal(r.success, false); assert.equal(projectSequences[0].name, 'Main'); assert.equal(projectSequences.length, 3)
// the current sequence cannot be renamed: abort before anything changes
reset()
ok('nimbusSnapshotTake', { label: 'a' })
Object.defineProperty(projectSequences[0], 'name', { get() { return 'Main' }, set() {}, configurable: true })
assert.equal(call('nimbusSnapshotRestore', { id: projectSequences[2].sequenceID }).success, false)
assert.equal(projectSequences.length, 3)

// ---- prune: oldest beyond keep go to Nimbus Snapshots/Old, never deleted
reset()
for (let i = 0; i < 5; i++) ok('nimbusSnapshotTake', { label: 'n' + i, keep: 20 })
const total = projectSequences.length
r = ok('nimbusSnapshotPrune', { keep: 2 })
assert.equal(r.count, 3); assert.equal(r.deleted, 0)
assert.equal(projectSequences.length, total)
const old = snapBin()._kids.find(b => b.name === 'Old')
assert.ok(old, 'Old bin created inside Nimbus Snapshots')
const moved = projectSequences.filter(s => s.projectItem._bin === old).map(s => s.name.split(' ')[3])
assert.ok(projectSequences.filter(s => s.projectItem._bin === old).every(s => s.name.startsWith('OLD SNAP ')))
assert.deepEqual(moved, ['n0', 'n1', 'n2'])
// keep= inside take prunes in the same call
reset()
for (let i = 0; i < 4; i++) r = ok('nimbusSnapshotTake', { label: 'k' + i, keep: 2 })
assert.equal(r.pruned.length, 1)
assert.equal(projectSequences.length, 6)
// pruning one original sequence never touches snapshots of another
reset()
ok('nimbusSnapshotTake', { label: 'a' }); ok('nimbusSnapshotTake', { label: 'b' })
active = projectSequences[1]
ok('nimbusSnapshotTake', { label: 'o1' })
r = ok('nimbusSnapshotPrune', { keep: 1 })
assert.equal(r.count, 1)

// ---- delete: snapshots only
reset()
ok('nimbusSnapshotTake', { label: 'a' }); ok('nimbusSnapshotTake', { label: 'b' })
const ids = ok('nimbusSnapshotList').snapshots.map(x => x.id)
r = ok('nimbusSnapshotDelete', { idsJson: JSON.stringify(ids.concat([projectSequences[0].sequenceID])) })
assert.equal(r.deleted.length, 2); assert.equal(r.skipped.length, 1)
assert.equal(projectSequences.length, 2, 'the real sequences survive')
console.log('editing_snapshot.cjs ok')
