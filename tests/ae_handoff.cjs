// host/nimbus/handoff.jsx (aeHandoffImport) against an inline fake After Effects object model.
// The fake follows the documented API (ImportOptions, project.importFile, items.addComp, layers.add, layer.stretch /
// startTime / inPoint / outPoint). It encodes OUR reading of those semantics; tools/smoke_checks/ae_handoff.py checks
// the same numbers in the real app.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const HOST = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const SRC = ['00_core.jsx', 'handoff.jsx'].map(f => fs.readFileSync(path.join(HOST, f), 'utf8')).join('\n')
const near = (a, b, t = 1e-9) => assert.ok(Math.abs(a - b) <= t, `${a} !~ ${b}`)

class FolderItem { constructor(name, parent) { this.name = name; this.parentFolder = parent } }
class FootageItem { constructor(name, file, dur) { this.name = name; this.mainSource = { file }; this.duration = dur; this.parentFolder = null } }
class CompItem {}

function makeWorld(opts = {}) {
  const exist = new Set((opts.exist || []).map(p => p.replace(/\\/g, '/')))
  const log = []
  class File {
    constructor(p) { this.fsName = String(p).replace(/\\/g, '/'); this.name = this.fsName.split('/').pop() }
    get exists() { return exist.has(this.fsName) }
  }
  class ImportOptions { constructor(f) { this.file = f } }
  const rootFolder = new FolderItem('Root', null)
  const items = { length: 0 }
  const add = it => { items[++items.length] = it; return it }
  items.addFolder = name => add(new FolderItem(name, rootFolder))
  items.addComp = (name, w, h, par, dur, fps) => {
    const comp = Object.assign(new CompItem(), { id: items.length + 1, name, width: w, height: h, frameRate: fps, duration: dur, comment: '', parentFolder: null, viewer: 0 })
    comp.layerList = []
    comp.layers = {
      add: (item) => {
        const L = { index: 1, name: item.name, source: item, _st: 0, _stretch: 100, _in: 0, _out: Math.min(comp.duration, item.duration) }
        const span = () => item.duration * L._stretch / 100
        Object.defineProperties(L, {
          startTime: { get: () => L._st, set: v => { const d = v - L._st; L._st = v; L._in += d; L._out += d } },
          stretch: { get: () => L._stretch, set: v => { const k = v / L._stretch; L._in = L._st + (L._in - L._st) * k; L._out = L._st + (L._out - L._st) * k; L._stretch = v } },
          inPoint: { get: () => L._in, set: v => { L._in = Math.max(v, L._st) } },
          outPoint: { get: () => L._out, set: v => { L._out = Math.min(v, L._st + span(), comp.duration) } }
        })
        comp.layerList.unshift(L)
        comp.layerList.forEach((l, i) => { l.index = i + 1 })
        return L
      }
    }
    comp.openInViewer = () => { comp.viewer++ }
    return add(comp)
  }
  const app = {
    version: '26.0x31', undoLog: log,
    beginUndoGroup: l => log.push('begin:' + l), endUndoGroup: () => log.push('end'),
    beginSuppressDialogs: () => {}, endSuppressDialogs: () => {},
    preferences: { getPrefAsLong: () => (opts.writeOff ? 0 : 1) },
    newProject: () => { app.project = proj(null) },
    project: null
  }
  const proj = file => ({
    file, rootFolder, items, importCalls: [],
    importFile(io) {
      this.importCalls.push(io.file.fsName)
      if (opts.importThrows && opts.importThrows.includes(io.file.fsName)) throw new Error('unsupported format ' + io.file.fsName)
      return add(new FootageItem(io.file.name, io.file, (opts.durations || {})[io.file.fsName] || 60))
    },
    save(f) { log.push('save:' + (f ? f.fsName : '')); if (f) this.file = f }
  })
  if (!opts.noProject) app.project = proj(opts.file === undefined ? new File('C:/p/x.aep') : opts.file)
  const pre = opts.preload || []
  for (const p of pre) { items.length++; items[items.length] = new FootageItem(p.split(/[\\/]/).pop(), new File(p), 60) }
  const sb = { app, File, ImportOptions, FolderItem, FootageItem, CompItem, ImportAsType: { FOOTAGE: 1 }, PREFType: {}, $: {} }
  const ctx = vm.createContext(sb)
  vm.runInContext(SRC, ctx)
  return { ctx, app, log, items, File, call: m => JSON.parse(vm.runInContext('aeHandoffImport', ctx)(typeof m === 'string' ? m : JSON.stringify(m))) }
}

const clip = (o = {}) => Object.assign({ name: 'A', mediaPath: 'C:\\media\\a.mov', inPoint: 2, outPoint: 7, start: 10, end: 15, track: 0, trackType: 'video' }, o)
const man = (clips, o = {}) => Object.assign({ id: 'T1', premiereProject: '', sequence: { name: 'Seq', fps: 25, width: 1920, height: 1080 }, saveAs: null, clips }, o)

let n = 0
const test = (name, fn) => { fn(); n++; console.log('ok', name) }

test('single clip: comp shows exactly the used range at 25 fps', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip()]))
  assert.equal(r.success, true, r.error)
  const d = r.data
  assert.equal(d.comp.width, 1920); assert.equal(d.comp.height, 1080); near(d.comp.fps, 25)
  near(d.comp.duration, 5)
  assert.equal(d.comp.name, 'A (PR T1)')
  const L = d.layers[0]
  near(L.startTime, -2)           // startTime = -inPoint
  near(L.inPoint, 0); near(L.outPoint, 5); near(L.stretch, 100)
  assert.equal(d.verified, true); assert.equal(d.imported, 1); assert.equal(d.folder, 'From Premiere')
  const comp = w.items[3]
  assert.equal(comp.viewer, 1)
  assert.deepEqual([...w.log].filter(x => x.startsWith('begin') || x === 'end').length, 2)   // exactly one undo group
  assert.equal(w.app.project.importCalls.length, 1)
})

test('23.976 fps: NTSC rate, frame-snapped duration, exact in/out', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip({ inPoint: 1.001, outPoint: 4.004, start: 0, end: 3.003 })], { sequence: { name: 'S', fps: 23.976, width: 1280, height: 720 } }))
  const d = r.data
  near(d.comp.fps, 24000 / 1001)
  near(d.comp.duration, 72 / (24000 / 1001))           // 3.003 s is 72 frames
  near(d.layers[0].startTime, -1.001, 1e-9)
  near(d.layers[0].inPoint, 0); near(d.layers[0].outPoint, 3.003, 1e-6)
  assert.equal(d.verified, true)
})

test('several clips: relative offsets, stacking by track, one comp, one undo group', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov', 'C:/media/b.mov', 'C:/media/c.mov'] })
  const r = w.call(man([
    clip({ name: 'top', mediaPath: 'C:\\media\\c.mov', start: 12, end: 14, inPoint: 0, outPoint: 2, track: 2 }),
    clip({ name: 'late', mediaPath: 'C:\\media\\b.mov', start: 20, end: 25, inPoint: 1, outPoint: 6, track: 0 }),
    clip({ name: 'first', mediaPath: 'C:\\media\\a.mov', start: 10, end: 15, inPoint: 4, outPoint: 9, track: 0 })
  ]))
  const d = r.data
  near(d.comp.duration, 15); assert.equal(d.comp.name, 'first +2 more (PR T1)')
  const by = Object.fromEntries(d.layers.map(l => [l.clip, l]))
  near(by.first.inPoint, 0); near(by.first.outPoint, 5); near(by.first.startTime, -4)
  near(by.late.inPoint, 10); near(by.late.outPoint, 15); near(by.late.startTime, 9)
  near(by.top.inPoint, 2); near(by.top.outPoint, 4); near(by.top.startTime, 2)
  assert.equal(by.top.index, 1)      // track 2 is on top
  assert.ok(by.late.index > by.top.index)
  assert.equal(d.placeAt, 10); assert.equal(d.track, 0)
  assert.equal(w.log.filter(x => x.startsWith('begin')).length, 1)
})

test('constant speed becomes layer stretch and is reported', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  // 5 s of source over 2.5 s on the timeline: 200 percent speed, stretch 50
  const r = w.call(man([clip({ inPoint: 2, outPoint: 7, start: 0, end: 2.5 })]))
  const d = r.data, L = d.layers[0]
  near(L.stretch, 50); near(L.startTime, -1)       // -inPoint * 50 / 100
  near(L.inPoint, 0); near(L.outPoint, 2.5)
  assert.match(d.flagged[0].lost[0], /speed 200% applied as a constant layer stretch/)
})

test('reversed or ramped speed is flagged, clips outside stretch range stay forward', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip({ speed: -1 })]))
  assert.match(r.data.flagged[0].lost[0], /reverse/)
  const r2 = makeWorld({ exist: ['C:/media/a.mov'] }).call(man([clip({ inPoint: 0, outPoint: 1000, start: 0, end: 1 })]))
  assert.match(r2.data.flagged[0].lost.join(' '), /outside what a layer can stretch/)
  near(r2.data.layers[0].stretch, 100)
})

test('unsupported sources are skipped with a reason, the rest still comes in', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip({ name: 'nested', mediaPath: '' }), clip({ name: 'title', mediaPath: 'C:\\g\\Title.mogrt' }), clip({ name: 'good' })]))
  assert.equal(r.success, true)
  assert.equal(r.data.skipped.length, 2); assert.match(r.data.skipped[0].reason, /nested sequence/); assert.match(r.data.skipped[1].reason, /MOGRT/)
  assert.equal(r.data.layers.length, 1)
})

test('offline media and import failures are reported per clip without aborting the rest', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov', 'C:/media/bad.xyz'], importThrows: ['C:/media/bad.xyz'] })
  const r = w.call(man([clip({ name: 'gone', mediaPath: 'C:\\media\\gone.mov' }), clip({ name: 'bad', mediaPath: 'C:\\media\\bad.xyz' }), clip({ name: 'ok' })]))
  assert.equal(r.success, true)
  assert.equal(r.data.missing.length, 2)
  assert.match(r.data.missing[0].reason, /offline or missing/); assert.match(r.data.missing[1].reason, /could not import/)
  assert.equal(r.data.layers.length, 1)
  // all offline: no comp, no folder junk beyond nothing created
  const none = makeWorld({}).call(man([clip()]))
  assert.equal(none.data.comp, null); assert.equal(none.data.missing.length, 1)
})

test('an existing footage item with the same path is reused, never imported twice', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'], preload: ['c:\\Media\\A.MOV'] })
  const r = w.call(man([clip(), clip({ name: 'again', start: 20, end: 22, inPoint: 0, outPoint: 2 })]))
  assert.equal(w.app.project.importCalls.length, 0)
  assert.equal(r.data.reused, 2); assert.equal(r.data.imported, 0)
  // two clips of one new file import once
  const w2 = makeWorld({ exist: ['C:/media/a.mov'] })
  w2.call(man([clip(), clip({ name: 'again', start: 20, end: 22 })]))
  assert.equal(w2.app.project.importCalls.length, 1)
})

test('items go in the From Premiere folder, reused when it exists', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  w.call(man([clip()])); w.call(man([clip({ name: 'B' })], { id: 'T2' }))
  const folders = [1, 2, 3, 4, 5, 6].map(i => w.items[i]).filter(i => i instanceof FolderItem)
  assert.equal(folders.length, 1)
  const comps = [1, 2, 3, 4, 5, 6].map(i => w.items[i]).filter(i => i instanceof CompItem)
  assert.equal(comps.length, 2); assert.ok(comps.every(c => c.parentFolder === folders[0]))
})

test('names with quotes, newlines, backslashes and unicode survive as data', () => {
  const nasty = 'He said "hi"\nline2 \\ \' ); app.quit(); // \u00e9\u4e2d\ud83c\udfac'
  const p = 'C:\\media\\x "q" \u00e9.mov'
  const w = makeWorld({ exist: ['C:/media/x "q" \u00e9.mov'] })
  const r = w.call(man([clip({ name: nasty, mediaPath: p })], { id: 'id-9' }))
  assert.equal(r.success, true, r.error)
  assert.equal(r.data.layers[0].name, nasty)
  assert.equal(r.data.comp.name, nasty + ' (PR id-9)')
  assert.equal(w.app.project.importCalls[0], 'C:/media/x "q" \u00e9.mov')
})

test('comment tag carries id, placeAt and track in the reader format', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip({ track: 3 })], { id: '20261220-101500-ab12cd' }))
  assert.equal(r.data.comment, 'nimbus-handoff {"id":"20261220-101500-ab12cd","placeAt":10,"track":3}')
  assert.equal(w.items[3].comment, r.data.comment)
})

test('no project open creates one; unsaved project is saved beside the Premiere project', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'], noProject: true })
  const r = w.call(man([clip()], { saveAs: 'D:/Work/Shoot_AE.aep' }))
  assert.equal(r.data.projectCreated, true)
  assert.equal(r.data.saved, 'D:/Work/Shoot_AE.aep'); assert.ok(w.log.includes('save:D:/Work/Shoot_AE.aep'))
  // writes not allowed: reported, not fatal
  const w2 = makeWorld({ exist: ['C:/media/a.mov'], file: null, writeOff: true })
  const r2 = w2.call(man([clip()], { saveAs: 'D:/Work/Shoot_AE.aep' }))
  assert.equal(r2.success, true); assert.equal(r2.data.saved, null); assert.match(r2.data.saveNote, /allow scripts to write files/)
  // an already saved project is left alone
  const w3 = makeWorld({ exist: ['C:/media/a.mov'] })
  const r3 = w3.call(man([clip()], { saveAs: 'D:/Work/Shoot_AE.aep' }))
  assert.equal(r3.data.saved, null); assert.ok(!w3.log.some(x => x.startsWith('save')))
})

test('bad input is an error, not a crash', () => {
  const w = makeWorld({})
  assert.equal(w.call('{not json').success, false)
  assert.match(w.call(man([])).error, /no clips/)
  assert.match(w.call(man([clip()], { sequence: { fps: 0 } })).error, /sequence size/)
})

test('a speed hint of 1 never hides a durations mismatch (Premiere answers 1 when it cannot tell)', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip({ inPoint: 2, outPoint: 7, start: 0, end: 2.5, speed: 1 })]))
  near(r.data.layers[0].stretch, 50)
  const r2 = makeWorld({ exist: ['C:/media/a.mov'] }).call(man([clip({ inPoint: 2, outPoint: 7, start: 0, end: 5, speed: -1 })]))
  assert.match(r2.data.flagged[0].lost[0], /reverse/)
})

test('sequence faster than 99 fps gets a comp at half rate (addComp limit 1..99) and says so', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov'] })
  const r = w.call(man([clip({ inPoint: 0, outPoint: 1, start: 0, end: 1 })], { sequence: { name: 'S', fps: 119.88, width: 1280, height: 720 } }))
  assert.equal(r.success, true, r.error)
  near(r.data.comp.fps, 119.88 / 2, 0.001)
  assert.ok(r.data.flagged.some(f => /99/.test(f.lost[0])))
})

test('an existing handoff project file is never overwritten; nothing imported means no folder and no undo step', () => {
  const w = makeWorld({ exist: ['C:/media/a.mov', 'D:/Work/Shoot_AE.aep'], file: null })
  const r = w.call(man([clip()], { saveAs: 'D:/Work/Shoot_AE.aep' }))
  assert.equal(r.data.saved, 'D:/Work/Shoot_AE 2.aep')
  assert.equal(r.data.undoSteps, 1)
  const none = makeWorld({}).call(man([clip()]))
  assert.equal(none.data.undoSteps, 0)
  const w2 = makeWorld({})
  w2.call(man([clip()]))
  assert.equal([1, 2, 3].map(i => w2.items[i]).filter(i => i instanceof FolderItem).length, 0)
})

console.log(`${n} handoff host tests passed`)
