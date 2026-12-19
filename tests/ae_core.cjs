// host/nimbus/00_core.jsx (aeDispatch, aeBatch, _aeGroup, _aeSnapshot, aeSetupProbe, ...) against a minimal inline fake
// After Effects. Responses mirror the documented object model; nothing here proves real After Effects behaves the same
// (see tools/smoke_checks/ae_setup.py for the live checks).
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const deq = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b))   // host values come from another realm

const SRC = fs.readFileSync(path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus', '00_core.jsx'), 'utf8')

class CompItem { constructor(name) { this.name = name; this.layers = { addShape: () => new ShapeLayer(this) }; this.removed = false } remove() { this.removed = true } }
class AVLayer {}
class ShapeLayer extends AVLayer {
  constructor(comp) { super(); this.comp = comp }
  property(match) {
    if (match !== 'ADBE Effect Parade') return null
    const added = this.comp.fxAdded = this.comp.fxAdded || []
    return { addProperty: (m) => { const p = { matchName: m, name: m === 'ADBE Tint' ? 'Tint' : 'Gaussian Blur' }; added.push(p); return p } }
  }
}
AVLayer.prototype.setTrackMatte = function () {}

// opts: version, prefs (fn(section,key[,type]) -> number | throws), file, templates, hasDialogs
function makeWorld(opts = {}) {
  const log = []
  const fileSys = { exists: new Set(opts.existing || []), copies: [], folders: [] }
  class File {
    constructor(p) { this.fsName = String(p).replace(/\\/g, '/'); this.name = this.fsName.split('/').pop(); this.length = 1234 }
    get exists() { return fileSys.exists.has(this.fsName) }
    get parent() { const f = this.fsName.split('/'); f.pop(); return new Folder(f.join('/')) }
    copy(dest) { if (typeof dest !== 'string') throw new Error('File.copy wants a path string'); dest = dest.replace(/\\/g, '/'); if (opts.copyFails) return false; fileSys.copies.push([this.fsName, dest]); fileSys.exists.add(dest); return true }
  }
  class Folder {
    constructor(p) { this.fsName = String(p).replace(/\\/g, '/') }
    get exists() { return fileSys.exists.has(this.fsName) }
    create() { fileSys.folders.push(this.fsName); fileSys.exists.add(this.fsName); return true }
    get parent() { const f = this.fsName.split('/'); f.pop(); return new Folder(f.join('/')) }
  }
  Folder.appPackage = new Folder('C:/Program Files/Adobe/Adobe After Effects 2026/Support Files')
  if (opts.aerender !== false) fileSys.exists.add('C:/Program Files/Adobe/Adobe After Effects 2026/Support Files/aerender.exe')
  const rqItems = []
  const comps = []
  const app = {
    version: opts.version || '26.0x31', buildName: '26.0', buildNumber: '31', isoLanguage: 'en_US',
    undoLog: log, suppress: [],
    beginUndoGroup: (l) => { if (opts.beginFails) throw new Error('nope'); log.push('begin:' + l) },
    endUndoGroup: () => log.push('end'),
    beginSuppressDialogs: () => app.suppress.push('begin'),
    endSuppressDialogs: (alert) => app.suppress.push('end:' + alert),
    executeCommand: () => {}, findMenuCommandId: () => 0,
    preferences: { getPrefAsLong: opts.prefs || ((s, k) => 1) },
    project: {
      file: opts.file === undefined ? new File('D:/Work/Promo.aep') : opts.file,
      activeItem: opts.activeItem || null, expressionEngine: 'javascript-1.0',
      save() { log.push('save') },
      items: { addComp: (name) => { const c = new CompItem(name); comps.push(c); return c } },
      renderQueue: { items: { add: (comp) => { const it = { comp, removed: false, remove() { this.removed = true }, outputModule: () => ({ templates: opts.templates || ['H.264', '_HIDDEN X', 'Nimbus H264'] }) }; rqItems.push(it); return it } } },
    },
  }
  if (opts.hasFonts) app.fonts = {}
  if (opts.noDialogs) { delete app.beginSuppressDialogs; delete app.endSuppressDialogs }
  const sb = { app, File, Folder, CompItem, AVLayer, $: { os: 'Windows 11', global: {} }, PREFType: { PREF_Type_MACHINE_INDEPENDENT: 1 } }
  const ctx = vm.createContext(sb)
  if (opts.noJSON) vm.runInContext('delete globalThis.JSON', ctx)
  vm.runInContext(SRC, ctx)
  const run = (code) => vm.runInContext(code, ctx)
  return { ctx, run, app, log, fileSys, rqItems, comps, File, Folder }
}
const env = (w, json) => { const r = JSON.parse(json); return r }

let n = 0
const test = (name, fn) => { fn(); n++; console.log('ok', name) }

// ---------------------------------------------------------------- JSON polyfill
test('json polyfill defined only when missing', () => {
  const w = makeWorld({ noJSON: true })
  assert.equal(w.run('typeof JSON'), 'object')
  assert.equal(w.run('JSON.stringify({a:[1,"x\\"y\\n",null,true],b:{c:1.5}})'), '{"a":[1,"x\\"y\\n",null,true],"b":{"c":1.5}}')
  assert.equal(w.run('JSON.parse(\'{"a":[1,2,{"b":"c\\\\n"}]}\').a[2].b'), 'c\n')
  assert.throws(() => w.run('JSON.parse("1;(function(){throw new Error(\'pwned\')})()")'), /Invalid JSON/)
  assert.equal(w.run('JSON.stringify(undefined)'), undefined)
  assert.equal(w.run('JSON.stringify("\\u0001")'), '"\\u0001"')
  const native = makeWorld()
  assert.equal(native.run('JSON === globalThis.JSON'), true)
})

// ---------------------------------------------------------------- envelopes, helpers
test('envelopes and _aeTry', () => {
  const w = makeWorld()
  deq(JSON.parse(w.run('_aeOk({a:1})')), { success: true, data: { a: 1 } })
  deq(JSON.parse(w.run('_aeOk(undefined)')), { success: true, data: null })
  deq(JSON.parse(w.run('_aeErr("bad")')), { success: false, error: 'bad' })
  assert.equal(w.run('_aeTry(function(){throw new Error("x")}, 5)'), 5)
  assert.equal(w.run('_aeTry(function(){return 7}, 5)'), 7)
  assert.equal(w.run('_aeTry(function(){return null}, 5)'), 5)
})

test('version and gate', () => {
  assert.equal(makeWorld({ version: '26.0x31' }).run('_aeVersion()'), 26)
  assert.equal(makeWorld({ version: '23.6x51' }).run('_aeVersion()'), 23.6)
  assert.equal(makeWorld({ version: 'weird' }).run('_aeVersion()'), 0)
  const w = makeWorld({ version: '22.6x1' })
  assert.equal(w.run('_aeGate(22, "Track mattes")'), true)
  assert.throws(() => w.run('_aeGate(23, "Track mattes")'), /Track mattes needs After Effects 23 or newer \(this is 22.6\)/)
})

test('_aeComp', () => {
  const w = makeWorld()
  assert.throws(() => w.run('_aeComp()'), /open a composition/)
  const w2 = makeWorld()
  w2.app.project.activeItem = new w2.ctx.CompItem('Main')
  assert.equal(w2.run('_aeComp().name'), 'Main')
  w2.app.project.activeItem = { name: 'footage' }
  assert.throws(() => w2.run('_aeComp()'), /open a composition/)
})

// ---------------------------------------------------------------- undo group
test('_aeGroup: begin, end, dialogs suppressed around it', () => {
  const w = makeWorld()
  assert.equal(w.run('_aeGroup("Move layer", function(){ return 42 })'), 42)
  deq(w.log, ['begin:Move layer', 'end'])
  deq(w.app.suppress, ['begin', 'end:false'])
})

test('_aeGroup: endUndoGroup runs when fn throws, and the error propagates', () => {
  const w = makeWorld()
  assert.throws(() => w.run('_aeGroup("Boom", function(){ throw new Error("inside") })'), /inside/)
  deq(w.log, ['begin:Boom', 'end'])
  deq(w.app.suppress, ['begin', 'end:false'])
  // and the next group still works (depth was restored)
  w.run('_aeGroup("Again", function(){})')
  deq(w.log, ['begin:Boom', 'end', 'begin:Again', 'end'])
})

test('_aeGroup: nested groups join the outer one', () => {
  const w = makeWorld()
  w.run('_aeGroup("Outer", function(){ _aeGroup("Inner", function(){}); _aeGroup("Inner2", function(){ }) })')
  deq(w.log, ['begin:Outer', 'end'])
})

test('_aeGroup: a failing beginUndoGroup still ends the suppressed dialogs', () => {
  const w = makeWorld({ beginFails: true })
  assert.throws(() => w.run('_aeGroup("X", function(){ return 1 })'), /nope/)
  deq(w.app.suppress, ['begin', 'end:false'])
  const w2 = makeWorld({ noDialogs: true })
  assert.equal(w2.run('_aeGroup("X", function(){ return 1 })'), 1)
})

// ---------------------------------------------------------------- dispatch
const DEFS = `
function aeAdd(a, b) { return _aeOk({sum: a + b}) }
function aeLayerName(layerIndex, newName) { return _aeOk({layerIndex: layerIndex, newName: newName}) }
function aeJsonParam(optionsJson) { return _aeOk(JSON.parse(optionsJson)) }
function aeRaw(args) { return _aeOk({raw: args}) }
function aeNone() { return _aeOk(null) }
function aePlain(x) { return {x: x} }
function aeThrows() { throw new Error("kaput") }
function aeBare() { return 5 }
function nimbusThing(v) { return _aeOk(v) }
function secret(v) { return _aeOk(v) }
var aeNotAFunction = 3
`
test('aeDispatch: name checks', () => {
  const w = makeWorld(); w.run(DEFS)
  const d = (n, a) => JSON.parse(w.run(`aeDispatch(${JSON.stringify(n)}, ${JSON.stringify(a === undefined ? '{}' : JSON.stringify(a))})`))
  assert.match(d('1bad').error, /Invalid command name/)
  assert.match(d('a b').error, /Invalid command name/)
  assert.match(d('alert').error, /Unsupported After Effects command/)
  assert.match(d('secret').error, /Unsupported/)          // only ae* / nimbus* run
  assert.match(d('aeMissing').error, /Unsupported/)
  assert.match(d('aeNotAFunction').error, /Unsupported/)
  assert.equal(d('nimbusThing', { v: 9 }).data, 9)
})

test('aeDispatch: named arguments become positional', () => {
  const w = makeWorld(); w.run(DEFS)
  const d = (n, a) => JSON.parse(w.run(`aeDispatch(${JSON.stringify(n)}, ${JSON.stringify(JSON.stringify(a))})`))
  assert.equal(d('aeAdd', { a: 2, b: 3 }).data.sum, 5)
  assert.equal(d('aeAdd', [4, 5]).data.sum, 9)                                  // array = positional
  deq(d('aeLayerName', { layer_index: 3, new_name: 'Bar' }).data, { layerIndex: 3, newName: 'Bar' })   // snake_case
  deq(d('aeLayerName', { layerIndex: 3 }).data, { layerIndex: 3 })              // missing -> undefined (dropped)
  deq(d('aeJsonParam', { options: { light: true } }).data, { light: true })     // *Json param takes the object
  deq(d('aeJsonParam', { optionsJson: '{"a":1}' }).data, { a: 1 })
  deq(d('aeJsonParam', { light: true }).data, { light: true })                  // whole object when no named field
  assert.equal(d('aeRaw', { q: 1 }).data.raw, '{"q":1}')                       // single "args" parameter gets the JSON text
  assert.equal(d('aeBare', { ignored: 1 }).data, 5)                             // no parameters
  assert.equal(d('aeNone', {}).data, null)
})

test('aeDispatch: results and errors', () => {
  const w = makeWorld(); w.run(DEFS)
  const d = (n, a = '{}') => JSON.parse(w.run(`aeDispatch(${JSON.stringify(n)}, ${JSON.stringify(a)})`))
  deq(d('aePlain', '{"x":1}'), { success: true, data: { x: 1 } })               // plain value gets wrapped
  assert.match(d('aeThrows').error, /aeThrows failed: kaput/)
  assert.match(d('aeAdd', '{not json').error, /Invalid command arguments/)
  assert.equal(JSON.parse(w.run('aeDispatch("aeAdd", "")')).success, true)      // empty args = {}
})

test('aeBatch: runs steps, stops on error by default', () => {
  const w = makeWorld(); w.run(DEFS)
  const steps = JSON.stringify([{ fn: 'aeAdd', args: { a: 1, b: 2 } }, { fn: 'aeThrows' }, { fn: 'aeAdd', args: { a: 5, b: 5 } }])
  const r = JSON.parse(w.run(`aeBatch(${JSON.stringify(steps)}, true)`)).data
  assert.equal(r.done, 2); assert.equal(r.total, 3)
  deq(r.results[0], { ok: true, data: { sum: 3 } })
  assert.equal(r.results[1].ok, false); assert.match(r.results[1].error, /kaput/)
  const r2 = JSON.parse(w.run(`aeBatch(${JSON.stringify(steps)}, false)`)).data
  assert.equal(r2.done, 3); assert.equal(r2.results[2].data.sum, 10)
  const r3 = JSON.parse(w.run(`aeBatch(${JSON.stringify(steps)}, "false")`)).data
  assert.equal(r3.done, 3)
})

test('aeBatch: array steps, nested batches refused, bad input', () => {
  const w = makeWorld(); w.run(DEFS)
  const r = JSON.parse(w.run('aeBatch([{fn:"aeAdd",args:{a:1,b:1}},{fn:"aeBatch",args:{}}], false)')).data
  assert.equal(r.results[0].data.sum, 2)
  assert.match(r.results[1].error, /no nested batches/)
  assert.match(JSON.parse(w.run('aeBatch("{oops", true)')).error, /Invalid batch/)
  assert.match(JSON.parse(w.run('aeBatch("{}", true)')).error, /steps must be a list/)
})

test('aeBatch: groupLabel makes the whole batch one undo step', () => {
  const w = makeWorld(); w.run(DEFS)
  w.run('function aeEdit(){ return _aeGroup("inner", function(){ return _aeOk(1) }) }')
  w.run('aeBatch([{fn:"aeEdit"},{fn:"aeEdit"},{fn:"aeEdit"}], true, "Nimbus batch")')
  deq(w.log, ['begin:Nimbus batch', 'end'])
  const w2 = makeWorld(); w2.run('function aeEdit(){ return _aeGroup("inner", function(){ return _aeOk(1) }) }')
  w2.run('aeBatch([{fn:"aeEdit"},{fn:"aeEdit"}], true)')
  deq(w2.log, ['begin:inner', 'end', 'begin:inner', 'end'])
})

// ---------------------------------------------------------------- scripting preference and snapshot
test('scripting-write preference: both section forms are tried', () => {
  const calls = []
  const w = makeWorld({ prefs: (s, k, t) => { calls.push([s, t]); if (s === 'Main Pref Section' && t === undefined) throw new Error('no such pref'); return 1 } })
  const info = JSON.parse(JSON.stringify(w.run('_aeScriptingWriteInfo()')))
  assert.equal(info.on, true); assert.match(info.section, /machine independent/)
  assert.ok(calls.length >= 2)
  const off = makeWorld({ prefs: () => 0 })
  assert.equal(off.run('_aeScriptingWriteOn()'), false)
  const unknown = makeWorld({ prefs: () => { throw new Error('x') } })
  assert.equal(unknown.run('_aeScriptingWriteOn()'), null)
})

test('_aeSnapshot: saves, then copies next to the project', () => {
  const w = makeWorld({ existing: ['D:/Work'] })
  const r = JSON.parse(JSON.stringify(w.run('_aeSnapshot("before cleanup")')))
  assert.match(r.path, /^D:\/Work\/Nimbus Backups\/Promo_\d{8}-\d{6}\.aep$/)
  assert.equal(r.label, 'before cleanup')
  assert.equal(w.log[0], 'save')
  deq(w.fileSys.folders, ['D:/Work/Nimbus Backups'])
  assert.equal(w.fileSys.copies.length, 1)
  assert.equal(w.fileSys.copies[0][0], 'D:/Work/Promo.aep')
  const again = JSON.parse(JSON.stringify(w.run('_aeSnapshot("again")')))
  assert.notEqual(again.path, r.path)                                         // same second: a suffix, never an overwrite
})

test('aeProjectCopy: envelope around the snapshot', () => {
  const w = makeWorld({ existing: ['D:/Work'] })
  const ok = JSON.parse(w.run('aeDispatch("aeProjectCopy", "{\\"label\\":\\"smoke\\"}")'))
  assert.equal(ok.success, true); assert.match(ok.data.path, /Nimbus Backups\/Promo_/); assert.equal(ok.data.label, 'smoke')
  const bad = JSON.parse(makeWorld({ file: null }).run('aeProjectCopy("x")'))
  assert.equal(bad.success, false); assert.match(bad.error, /save the project once first/)
})

test('_aeSnapshot: clear errors', () => {
  assert.throws(() => makeWorld({ file: null }).run('_aeSnapshot("x")'), /save the project once first/)
  assert.throws(() => makeWorld({ prefs: () => 0 }).run('_aeSnapshot("x")'), /Allow Scripts to Write Files and Access Network/)
  assert.throws(() => makeWorld({ copyFails: true, existing: ['D:/Work'] }).run('_aeSnapshot("x")'), /could not copy the project/)
  const off = makeWorld({ prefs: () => 0 })
  try { off.run('_aeSnapshot("x")') } catch (e) { assert.match(e.message, /Edit > Settings > Scripting & Expressions/) }
  assert.ok(!off.log.includes('save'))                                       // nothing saved when it cannot be copied
})

// ---------------------------------------------------------------- setup probe
test('aePing', () => {
  const w = makeWorld()
  const r = JSON.parse(w.run('aePing()')).data
  assert.equal(r.ae, true); assert.equal(r.version, 26); assert.equal(r.projectOpen, true); assert.equal(r.project, 'Promo.aep')
})

test('aeSetupProbe: everything present', () => {
  const w = makeWorld({ templates: ['H.264', '_HIDDEN x', 'Nimbus ProRes 422', 'Nimbus ProRes 4444 Alpha', 'Nimbus PNG Sequence', 'Nimbus H264'], hasFonts: true })
  const r = JSON.parse(w.run('aeSetupProbe()')).data
  assert.equal(r.version, 26)
  assert.equal(r.build, '26.0 31')
  assert.equal(r.scriptingFileNetwork, true); assert.equal(r.scriptingFileNetworkKnown, true)
  assert.equal(r.expressionEngine, 'javascript-1.0')
  assert.equal(r.language, 'en_US')
  assert.equal(r.aerender, 'C:/Program Files/Adobe/Adobe After Effects 2026/Support Files/aerender.exe')
  deq(r.templates.missing, [])
  assert.equal(r.templates.count, 5)                                         // hidden template left out
  assert.equal(r.caps.trackMatte, true); assert.equal(r.caps.fonts, true); assert.equal(r.caps.refsSurvive, true)
  assert.equal(r.caps.outputTemplates, true); assert.equal(r.caps.nimbusTemplates, true); assert.equal(r.caps.undoGroup, true)
  // probe comps and render queue items are cleaned up
  assert.ok(w.comps.length >= 1 && w.comps.every((c) => c.removed))
  assert.ok(w.rqItems.length === 1 && w.rqItems.every((i) => i.removed))     // template list is probed once, not per question
})

test('aeSetupProbe: missing pieces are reported, not thrown', () => {
  const w = makeWorld({ prefs: () => 0, aerender: false, templates: ['H.264', 'Nimbus H264'] })
  const r = JSON.parse(w.run('aeSetupProbe()')).data
  assert.equal(r.scriptingFileNetwork, false); assert.equal(r.scriptingFileNetworkKnown, true)
  assert.equal(r.aerender, '')
  deq(r.templates.missing, ['Nimbus ProRes 422', 'Nimbus ProRes 4444 Alpha', 'Nimbus PNG Sequence'])
  assert.equal(r.caps.nimbusTemplates, false); assert.equal(r.caps.fonts, false)
  const u = JSON.parse(makeWorld({ prefs: () => { throw new Error('x') } }).run('aeSetupProbe()')).data
  assert.equal(u.scriptingFileNetworkKnown, false); assert.equal(u.scriptingFileNetwork, false)
})

test('_aeCap: cached, unknown keys false, a throwing probe is false', () => {
  const w = makeWorld({ hasFonts: true })
  assert.equal(w.run('_aeCap("fonts")'), true)
  assert.equal(w.run('_aeCap("nonsense")'), false)
  w.run('_aeCapProbes.boom = function(){ throw new Error("x") }')
  assert.equal(w.run('_aeCap("boom")'), false)
  w.run('delete app.fonts')
  assert.equal(w.run('_aeCap("fonts")'), true)                               // remembered
})

test('templates installed after the first check are seen by the next check', () => {
  const opts = { templates: ['H.264'] }
  const w = makeWorld(opts)
  assert.equal(JSON.parse(w.run('aeSetupProbe()')).data.caps.nimbusTemplates, false)
  opts.templates = ['H.264', 'Nimbus ProRes 422', 'Nimbus ProRes 4444 Alpha', 'Nimbus PNG Sequence', 'Nimbus H264']
  const r = JSON.parse(w.run('aeSetupProbe()')).data
  assert.equal(r.caps.nimbusTemplates, true); deq(r.templates.missing, [])
})

test('_aeSnapshot keeps .aepx as .aepx and passes a path string to File.copy', () => {
  const w = makeWorld({ file: null, existing: ['D:/Work', 'D:/Work/Nimbus Backups'] })
  w.app.project.file = new w.File('D:/Work/Promo.aepx')
  const r = w.run('_aeSnapshot("x")')
  assert.match(r.path, /Promo_\d{8}-\d{6}\.aepx$/)
})

console.log(`${n} passed`)
