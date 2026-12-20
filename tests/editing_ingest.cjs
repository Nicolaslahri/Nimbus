// host/nimbus/ingest.jsx against a fake Premiere project (bins, importFiles, changeMediaPath, attachProxy, labels):
// bin tree, one-call apply, skip-existing, idempotent second run, rename, proxies, scan, remap with readback, scratch bin.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')

const coll = (items) => Object.defineProperty(items, 'numItems', { get() { return items.length } })
let nextId = 1
const mkBin = (name) => {
    const b = { type: 2, name, nodeId: 'b' + nextId++, children: coll([]) }
    b.createBin = (n) => { if (state.failCreate) return null; const c = mkBin(n); b.children.push(c); return c }
    b.deleteBin = () => { const i = b.parent.children.indexOf(b); b.parent.children.splice(i, 1) }
    return b
}
const state = { failCreate: false, importCalls: [], importFalse: false, changeCode: 0, changeLies: false, attachCode: 0, noHasProxy: false, ignoreBin: false, onePath: false, attachArgs: [] }
const mkClip = (path, extra) => {
    const c = Object.assign({ type: 1, name: path.split(/[\\/]/).pop(), nodeId: 'c' + nextId++, path, offline: false, proxy: null, label: null,
        getMediaPath() { return this.path }, isOffline() { return this.offline }, canProxy() { return true },
        hasProxy() { return !!this.proxy }, setColorLabel(i) { this.label = i },
        attachProxy(p, hi) { state.attachArgs.push(hi); if (state.attachCode !== 0) return state.attachCode; this.proxy = p; return 0 },
        changeMediaPath(p, over) { if (state.changeCode !== 0) return state.changeCode; if (!state.changeLies) { this.path = p; this.offline = false } return 0 },
        moveBin(b) { const i = this.parentBin.children.indexOf(this); this.parentBin.children.splice(i, 1); b.children.push(this); this.parentBin = b },
        canChangeMediaPath() { return !this.locked },
        getOutPoint() { return { seconds: 5 } }, getInPoint() { return { seconds: 0 } } }, extra || {})
    return c
}
const root = mkBin('root')
root.parent = null
const origCreate = root.createBin
const fixParents = (b) => { const f = b.createBin; b.createBin = (n) => { const c = f(n); if (c) { c.parent = b; fixParents(c) } return c }; return b }
fixParents(root)
const exists = new Set()
const ctx = {
    app: { project: { rootItem: root, path: '/proj/a.prproj',
        importFiles(paths, ui, bin, numbered) {
            state.importCalls.push({ paths: paths.slice(), ui, bin: bin.name, numbered })
            if (state.importFalse) return false
            const target = state.ignoreBin ? root : bin
            for (const p of state.onePath ? paths.slice(0, 1) : paths) { const c = mkClip(p); c.parentBin = target; target.children.push(c) }
            return true } } },
    ProjectItemType: { BIN: 2, CLIP: 1 },
    File: function (p) { this.exists = exists.has(p) || (!/missing/.test(p) && !/^NOFILE/.test(p)); this.fsName = p },
    Time: function () { this.seconds = 0 },
    $: { os: 'Linux' },
}
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const D = '/shoot/DayOne/', P = '/shoot/DayOne/Proxy/'
const plan = (extra) => Object.assign({
    bins: ['Footage', 'Footage/Sony', 'Footage/DJI', 'Audio', 'Music', 'Graphics', 'Stills', 'Sequences', 'Exports'],
    imports: [{ bin: 'Footage/Sony', paths: [D + 'A.mp4', D + 'B.mp4'] }, { bin: 'Footage/DJI', paths: [D + 'D.mp4'] }, { bin: 'Audio', paths: [D + 'v.wav'] },
              { bin: 'Stills', paths: [D + 'missing.jpg'] }],
    items: [{ path: D + 'A.mp4', name: 'Sony_2026-12-01_001', label: 4, proxy: P + 'A.mp4' }, { path: D + 'B.mp4', name: 'Sony_2026-12-01_002', label: 4, proxy: null },
            { path: D + 'D.mp4', name: null, label: 4, proxy: P + 'missing-proxy.mp4' }, { path: D + 'v.wav', name: null, label: 5, proxy: null }] }, extra || {})

const binAt = (path) => path.split('/').reduce((cur, n) => cur.children.find(c => c.type === 2 && c.name === n), root)

// ---- first run: bin tree, one importFiles per bin, rename + label + proxy, readback counts
let r = call('nimbusIngestApply', { planJson: JSON.stringify(plan()) })
assert.equal(r.success, true, JSON.stringify(r))
let d = r.data
assert.equal(d.binsCreated, 9)
assert.equal(d.imported, 4)
assert.equal(d.skippedExisting, 0)
assert.deepEqual(d.missing, [D + 'missing.jpg'])
assert.equal(state.importCalls.length, 3)                           // 3 bins with real files: one call each
assert.deepEqual(JSON.parse(JSON.stringify(state.importCalls[0])), { paths: [D + 'A.mp4', D + 'B.mp4'], ui: true, bin: 'Sony', numbered: false })
assert.equal(d.renamed, 2)
assert.equal(d.labeled, 4)
assert.equal(d.proxiesAttached, 1)
assert.match(d.errors.join('|'), /proxy for \/shoot\/DayOne\/D\.mp4: proxy file not found/)
assert.equal(d.counts['Footage/Sony'], 2)
assert.equal(d.counts['Footage/DJI'], 1)
assert.equal(d.counts['Stills'], 0)
assert.equal(d.counts['Footage'], 0)
assert.ok(d.undoSteps >= 9 + 3 + 2)
const sony = binAt('Footage').children.find(c => c.name === 'Sony')
assert.equal(sony.children[0].name, 'Sony_2026-12-01_001')          // project item renamed, path untouched
assert.equal(sony.children[0].path, D + 'A.mp4')
assert.equal(sony.children[0].label, 4)
assert.equal(sony.children[0].proxy, P + 'A.mp4')
assert.equal(sony.children[1].name, 'Sony_2026-12-01_002')
assert.equal(binAt('Audio').children[0].label, 5)

// ---- second run: nothing imported, nothing created, nothing renamed again
state.importCalls.length = 0
r = call('nimbusIngestApply', { planJson: JSON.stringify(plan()) })
d = r.data
assert.equal(d.imported, 0)
assert.equal(d.skippedExisting, 4)
assert.equal(d.binsCreated, 0)
assert.equal(d.renamed, 0)
assert.equal(d.labeled, 0)
assert.equal(d.proxiesAttached, 0)                                  // already attached
assert.equal(state.importCalls.length, 0)
assert.equal(sony.children.length, 2)

// ---- a file already in the project elsewhere (other case, backslashes) is not imported twice
const elsewhere = mkClip('E:\\Shoots\\New.mov')
root.children.push(elsewhere)
r = call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Footage'], imports: [{ bin: 'Footage', paths: ['e:/shoots/new.mov', '/shoot/DayOne/N.mov'] }],
    items: [{ path: '/shoot/DayOne/N.mov', name: 'N', label: null, proxy: null }] }) })
assert.equal(r.data.skippedExisting, 1)
assert.equal(r.data.imported, 1)
assert.equal(binAt('Footage').children.filter(c => c.type !== 2).length, 1)

// ---- real-build quirks: target bin ignored (items land in root) -> moved into the bin; one path per call -> retried per file
state.ignoreBin = true
r = call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Quirk'], imports: [{ bin: 'Quirk', paths: ['/shoot/q1.mp4', '/shoot/q2.mp4'] }], items: [] }) })
assert.equal(r.data.imported, 2); assert.equal(r.data.moved, 2); assert.equal(r.data.counts['Quirk'], 2)
assert.equal(root.children.some(c => c.type !== 2 && /q[12]\.mp4/.test(c.path)), false)
state.ignoreBin = false; state.onePath = true; state.importCalls.length = 0
r = call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Quirk'], imports: [{ bin: 'Quirk', paths: ['/shoot/q3.mp4', '/shoot/q4.mp4', '/shoot/q5.mp4'] }], items: [] }) })
assert.equal(r.data.imported, 3); assert.equal(r.data.counts['Quirk'], 5); assert.equal(state.importCalls.length, 3)
state.onePath = false
// more than 40 files: chunked
state.importCalls.length = 0
const many = []; for (let i = 0; i < 95; i++) many.push('/shoot/many/m' + i + '.mp4')
r = call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Many'], imports: [{ bin: 'Many', paths: many }], items: [] }) })
assert.equal(r.data.imported, 95); assert.deepEqual(state.importCalls.map(c => c.paths.length), [40, 40, 15])
// the proxy is attached as a proxy (isHiRes 0), never as hi-res
assert.ok(state.attachArgs.length > 0 && state.attachArgs.every(x => x === 0))
// canChangeMediaPath false is respected
const locked = mkClip('E:\\Lock\\l.mov', { offline: true, locked: true }); binAt('Stills').children.push(locked)
exists.add('F:\\Lock\\l.mov')
r = call('nimbusIngestRemap', { planJson: JSON.stringify({ items: [{ id: locked.nodeId, path: 'F:\\Lock\\l.mov' }] }) })
assert.match(r.data.results[0].error, /cannot change its media path/); assert.equal(locked.offline, true)
locked.offline = false; binAt('Stills').children.splice(binAt('Stills').children.indexOf(locked), 1)

// ---- importFiles refusing: reported, nothing counted as imported
state.importFalse = true
r = call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Footage'], imports: [{ bin: 'Footage', paths: ['/shoot/x1.mp4'] }], items: [] }) })
assert.equal(r.data.imported, 0)
assert.deepEqual(r.data.failed, ['/shoot/x1.mp4'])
assert.match(r.data.errors.join('|'), /importFiles returned false/)
state.importFalse = false
state.failCreate = true
r = call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Nope/Deeper'], imports: [{ bin: 'Nope/Deeper', paths: ['/shoot/x2.mp4'] }], items: [] }) })
assert.match(r.data.errors.join('|'), /could not create bin Nope\/Deeper/)
assert.equal(r.data.imported, 0)
state.failCreate = false
r = call('nimbusIngestApply', { planJson: '{not json' })
assert.equal(r.success, false)

// ---- scan
const off1 = mkClip('E:\\Gone\\a.mov', { offline: true }), off2 = mkClip('E:\\Gone\\b.mov', { offline: true })
binAt('Stills').children.push(off1, off2)
r = call('nimbusIngestScan', { optionsJson: '{}' })
assert.equal(r.success, true)
assert.equal(r.data.project, '/proj/a.prproj')
assert.equal(r.data.offline, 2)
const row = r.data.items.find(i => i.path === 'E:\\Gone\\a.mov')
assert.deepEqual([row.offline, row.bin, row.id === off1.nodeId, row.duration, row.hasProxy], [true, 'Stills', true, 5, false])
assert.ok(r.data.bins.indexOf('Footage/Sony') >= 0)
assert.ok(r.data.items.every(i => i.path))

// ---- remap: offline items to F:, readback decides; unknown id, missing file, lying changeMediaPath, error code
exists.add('F:\\Gone\\a.mov'); exists.add('F:\\Gone\\b.mov')
r = call('nimbusIngestRemap', { planJson: JSON.stringify({ items: [{ id: off1.nodeId, path: 'F:\\Gone\\a.mov' }, { id: 'zzz', path: 'F:\\Gone\\q.mov' },
    { id: off2.nodeId, path: 'F:\\missing\\b.mov' }] }) })
assert.equal(r.data.relinked, 1)
assert.equal(off1.path, 'F:\\Gone\\a.mov')
assert.equal(off1.offline, false)
assert.deepEqual(r.data.results.map(x => x.ok), [true, false, false])
assert.match(r.data.results[1].error, /not found in the project/)
assert.match(r.data.results[2].error, /file not found/)
assert.equal(r.data.results[0].was, 'E:\\Gone\\a.mov')
state.changeLies = true
r = call('nimbusIngestRemap', { planJson: JSON.stringify({ items: [{ id: off2.nodeId, path: 'F:\\Gone\\b.mov' }] }) })
assert.equal(r.data.relinked, 0)
assert.match(r.data.results[0].error, /read back shows E:\\Gone\\b\.mov/)
state.changeLies = false
state.changeCode = 3
r = call('nimbusIngestRemap', { planJson: JSON.stringify({ items: [{ id: off2.nodeId, path: 'F:\\Gone\\b.mov' }] }) })
assert.match(r.data.results[0].error, /changeMediaPath returned 3/)
state.changeCode = 0
r = call('nimbusIngestRemap', { planJson: JSON.stringify({ items: [{ id: off2.nodeId, path: 'F:/Gone/b.mov' }] }) })    // slash style differs: still read back equal
assert.equal(r.data.relinked, 1)
assert.equal(off2.offline, false)

// ---- attach proxies by id
const clip = sony.children[1]
r = call('nimbusIngestAttach', { planJson: JSON.stringify({ items: [{ id: clip.nodeId, proxy: P + 'B.mp4' }, { id: 'nope', proxy: P + 'x.mp4' }, { id: clip.nodeId, proxy: P + 'missing.mp4' }] }) })
assert.equal(r.data.attached, 1)
assert.equal(clip.proxy, P + 'B.mp4')
assert.equal(r.data.results[1].ok, false)
assert.equal(r.data.results[2].already, true)                       // hasProxy now: second attach is a no-op
state.attachCode = -1
const fresh = mkClip('/shoot/DayOne/Z.mp4'); binAt('Audio').children.push(fresh)
r = call('nimbusIngestAttach', { planJson: JSON.stringify({ items: [{ id: fresh.nodeId, proxy: P + 'Z.mp4' }] }) })
assert.equal(r.data.attached, 0)
assert.match(r.data.results[0].error, /attachProxy returned -1/)
state.attachCode = 0
// no hasProxy(): attach succeeds but cannot be confirmed -> counted as unverified
delete fresh.hasProxy
r = call('nimbusIngestAttach', { planJson: JSON.stringify({ items: [{ id: fresh.nodeId, proxy: P + 'Z.mp4' }] }) })
assert.equal(r.data.attached, 1)
assert.equal(r.data.unverified, 1)

// ---- scratch bin: only "Nimbus Smoke*" names
r = call('nimbusIngestDropBin', { name: 'Footage' })
assert.equal(r.success, false)
assert.match(r.error, /refusing/)
call('nimbusIngestApply', { planJson: JSON.stringify({ bins: ['Nimbus Smoke ingest/Footage'], imports: [], items: [] }) })
assert.ok(binAt('Nimbus Smoke ingest'))
r = call('nimbusIngestDropBin', { name: 'Nimbus Smoke ingest' })
assert.equal(r.data.removed, true)
assert.equal(root.children.some(c => c.name === 'Nimbus Smoke ingest'), false)
assert.equal(call('nimbusIngestDropBin', { name: 'Nimbus Smoke none' }).data.removed, false)

// ---- caps: typeof only
r = call('nimbusIngestCaps', {})
assert.equal(r.data.importFiles, true)
assert.equal(r.data.attachProxy, true)
assert.equal(r.data.sampleItem, true)
console.log('Passed: ingest host (bins, import, idempotent rerun, rename, label, proxy, scan, remap readback, scratch bin, caps)')
