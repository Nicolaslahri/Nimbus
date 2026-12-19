// host/nimbus/expressions.jsx against a fake After Effects object model.
// The fake validates expression text with a tiny rule set so the restore-on-error path can be proven:
//   "@@" anywhere            -> syntax error on that line
//   effect("X") / thisComp.layer("L").effect("X") that does not exist -> "couldn't find" error
// The messages follow the shape AE documents for expressionError (cause, "Expression disabled.", "Error occurred at line N.", then
// Comp / Layer / Property lines). The REAL texts are recorded by tools/smoke_checks/ae_expressions.py on the laptop.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const host = ['00_core.jsx', 'expressions.jsx'].map(f => fs.readFileSync(path.join(dir, f), 'utf8')).join('\n')

const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }
const PropertyValueType = { NO_VALUE: 6412, ThreeD_SPATIAL: 6413, ThreeD: 6414, TwoD_SPATIAL: 6415, TwoD: 6416, OneD: 6417, COLOR: 6418, CUSTOM_VALUE: 6419, MARKER: 6420, SHAPE: 6423, TEXT_DOCUMENT: 6424 }
class CompItem { constructor(o) { Object.assign(this, { time: 0, workAreaStart: 0, workAreaDuration: 1, frameRate: 10 }, o); this.layers = []; this.id = o.id || 1 } get numLayers() { return this.layers.length } layer(i) { return this.layers[i - 1] } }

class Group {
  constructor(name, matchName, type = PropertyType.NAMED_GROUP) { Object.assign(this, { name, matchName, propertyType: type, children: [], parentProperty: null, propertyIndex: 1 }) }
  get numProperties() { return this.children.length }
  add(c) { c.parentProperty = this; c.propertyIndex = this.children.length + 1; c.comp = this.comp; c.layerRef = this.layerRef; this.children.push(c); return c }
  property(k) {
    if (typeof k === 'number') return this.children[k - 1] || null
    return this.children.find(c => c.matchName === k) || this.children.find(c => c.name === k) || null
  }
}
class Parade extends Group {
  addProperty(matchName) {
    const e = new Group(matchName.replace('ADBE ', ''), matchName, PropertyType.NAMED_GROUP)
    const v = new Prop('Value', matchName + '-0001', { vt: PropertyValueType.OneD, value: 0 })
    this.add(e); e.add(v)
    this.comp.log.push('addProperty ' + matchName)
    // a STALE copy comes back: renaming it does nothing, so the host must re-fetch by propertyIndex
    const stale = new Group(e.name, matchName); stale.propertyIndex = e.propertyIndex; stale.parentProperty = this
    stale.property = () => null
    return stale
  }
}
class Prop {
  constructor(name, matchName, o = {}) {
    Object.assign(this, { name, matchName, propertyType: PropertyType.PROPERTY, propertyValueType: o.vt ?? PropertyValueType.OneD, canSetExpression: o.can ?? true,
      keys: [], value: o.value ?? 0, _expr: '', _enabled: false, _error: '', lazy: !!o.lazy, sampler: o.sampler || null, parentProperty: null, propertyIndex: 1 })
  }
  get numKeys() { return this.keys.length }
  get propertyDepth() { let d = 0, c = this; while (c.parentProperty && c.parentProperty.parentProperty !== undefined && c.parentProperty.matchName !== '__layer') { d++; c = c.parentProperty } return d + 1 }
  propertyGroup(d) { let c = this; for (let i = 0; i < d; i++) c = c.parentProperty; return c }
  get expression() { return this._expr }
  set expression(t) {
    if (this.layerRef && this.layerRef.locked) throw new Error('layer is locked')
    this._expr = t; this._pending = true
    if (!this.lazy) this._eval()
  }
  _eval() {
    this._pending = false
    const t = this._expr
    if (t === '') { this._enabled = false; this._error = ''; return }
    const L = this.layerRef, comp = this.comp
    const where = `\nComp: '${comp.name}'\nLayer: ${L.index} ('${L.name}')\nProperty: '${this.name}'`
    const lines = t.split('\n')
    const bad = lines.findIndex(l => l.includes('@@'))
    if (bad >= 0) { this._enabled = false; this._error = `Error: Syntax Error\nExpression disabled.\nError occurred at line ${bad + 1}.${where}`; return }
    const re = /(?:thisComp\.layer\("([^"]+)"\)\.)?effect\("([^"]+)"\)/g
    let m
    while ((m = re.exec(t))) {
      const target = m[1] ? comp.layers.find(l => l.name === m[1]) : L
      const parade = target && target.property('ADBE Effect Parade')
      const found = parade && parade.children.find(e => e.name === m[2])
      if (!found) {
        const line = lines.findIndex(l => l.includes(`effect("${m[2]}")`)) + 1
        this._enabled = false
        this._error = `Error: couldn't find effect named '${m[2]}'\nExpression disabled.\nError occurred at line ${line}.${where}`
        return
      }
    }
    this._enabled = true; this._error = ''
  }
  get expressionError() { return this._error }
  get expressionEnabled() { return this._enabled }
  set expressionEnabled(v) {
    if (v) { this._eval(); if (this._expr === '') this._enabled = false } else this._enabled = false
  }
  valueAtTime(t, pre) {
    if (this._pending) this._eval()                      // lazy engines evaluate here
    if (!pre && this._enabled && this.sampler) return this.sampler(t)
    if (this.sampler && pre) return this.sampler(t)
    return this.value
  }
  setValue(v) { this.value = v }
  setValueAtTime(t, v) { this.keys.push({ t, v }) }
  removeKey(i) { this.keys.splice(i - 1, 1) }
}

function makeLayer(comp, name, o = {}) {
  const L = new Group(name, '__layer')
  L.parentProperty = undefined
  L.layerRef = L; L.comp = comp; L.index = comp.layers.length + 1; L.locked = !!o.locked; L.threeDLayer = !!o.threeD
  const tr = L.add(new Group('Transform', 'ADBE Transform Group'))
  tr.add(new Prop('Position', 'ADBE Position', { vt: PropertyValueType.TwoD_SPATIAL, value: [10, 20], sampler: o.posSampler }))
  tr.add(new Prop('Scale', 'ADBE Scale', { vt: PropertyValueType.TwoD, value: [100, 100] }))
  tr.add(new Prop('Rotation', 'ADBE Rotate Z', { vt: PropertyValueType.OneD, value: 0, lazy: o.lazy }))
  tr.add(new Prop('Opacity', 'ADBE Opacity', { vt: PropertyValueType.OneD, value: 100, sampler: o.opSampler }))
  tr.add(new Prop('Anchor Point', 'ADBE Anchor Point', { vt: PropertyValueType.TwoD, can: false }))
  L.add(new Parade('Effects', 'ADBE Effect Parade', PropertyType.INDEXED_GROUP))
  comp.layers.push(L)
  L.remove = () => {}
  return L
}

function build(opts = {}) {
  const log = []
  const comp = new CompItem({ name: 'Main', frameRate: opts.fps || 10, workAreaStart: opts.ws || 0, workAreaDuration: opts.wd || 1 })
  comp.log = log
  const layers = (opts.layers || ['Title', 'Box']).map((n, i) => makeLayer(comp, n, (opts.layerOpts || {})[n] || {}))
  const groups = []
  const app = {
    version: opts.version || '26.0x30', project: { activeItem: comp, items: [comp], numItems: 1, item: i => app.project.items[i - 1], expressionEngine: opts.engine ?? 'javascript-1.0', file: null },
    beginUndoGroup: n => groups.push({ n, open: true }), endUndoGroup: () => { groups[groups.length - 1].open = false },
    beginSuppressDialogs() {}, endSuppressDialogs() {}
  }
  comp.layers.addNull = null
  const layerList = comp.layers
  // real AE inserts a new layer at the TOP of the stack and every other index moves down by one
  layerList.addNull = () => { const l = makeLayer(comp, 'Null 1'); l.isNull = true; layerList.pop(); layerList.unshift(l); layerList.forEach((x, i) => { x.index = i + 1 }); return l }
  const ctx = { app, CompItem, PropertyType, PropertyValueType, console }
  vm.runInNewContext(host, ctx)
  // comp.layers must act like AE's collection: indexed array plus addNull
  const call = (fn, spec) => JSON.parse(ctx[fn](JSON.stringify(spec)))
  const data = (fn, spec) => { const r = call(fn, spec); assert.equal(r.success, true, JSON.stringify(r)); return r.data }
  return { ctx, app, comp, layers, groups, call, data, log }
}
const P = (L, name) => L.property('ADBE Transform Group').property(name)
const POS = ['ADBE Transform Group', 'ADBE Position']
const ROT = ['ADBE Transform Group', 'ADBE Rotate Z']
const OPA = ['ADBE Transform Group', 'ADBE Opacity']

let n = 0
function test(name, fn) { n++; try { fn() } catch (e) { console.error('FAIL ' + name + '\n' + (e.stack || e)); process.exitCode = 1; return } }

test('set ok: reads back enabled + no error, one undo group', () => {
  const t = build()
  const d = t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'wiggle(2, 30)' }] })
  assert.equal(d.ok, true); assert.equal(d.applied, 1)
  assert.equal(d.results[0].ok, true); assert.equal(d.results[0].enabled, true); assert.equal(d.results[0].error, '')
  assert.equal(d.results[0].engine, 'javascript'); assert.equal(d.engine, 'javascript'); assert.equal(d.results[0].property, 'Transform > Position')
  assert.equal(P(t.layers[0], 'ADBE Position').expression, 'wiggle(2, 30)')
  assert.equal(t.groups.length, 1); assert.equal(t.groups[0].open, false)
})

test('syntax error: AE text verbatim, line parsed, previous expression restored', () => {
  const t = build()
  const pos = P(t.layers[0], 'ADBE Position')
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'value + [1, 1]' }] })
  const d = t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'var a = 1;\nwiggle(@@, 3)' }] })
  const r = d.results[0]
  assert.equal(r.ok, false); assert.equal(d.ok, false); assert.equal(d.failed, 1)
  assert.equal(r.error, "Error: Syntax Error\nExpression disabled.\nError occurred at line 2.\nComp: 'Main'\nLayer: 1 ('Title')\nProperty: 'Position'")
  assert.equal(r.line, 2); assert.equal(r.restored, true); assert.equal(r.previous, 'value + [1, 1]')
  assert.equal(pos.expression, 'value + [1, 1]'); assert.equal(pos.expressionEnabled, true); assert.equal(pos.expressionError, '')
})

test('missing effect reference fails and, with no previous expression, leaves the property clean', () => {
  const t = build()
  const pos = P(t.layers[0], 'ADBE Position')
  const d = t.data('aeExpressionSet', { targets: [{ layer: 'Title', path: POS, code: 'effect("Nope")(1)' }] })
  assert.match(d.results[0].error, /couldn't find effect named 'Nope'/); assert.equal(d.results[0].line, 1); assert.equal(d.results[0].restored, true)
  assert.equal(pos.expression, ''); assert.equal(pos.expressionEnabled, false)
})

test('a restore keeps a previously switched-off expression off', () => {
  const t = build()
  const pos = P(t.layers[0], 'ADBE Position')
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'time' }] })
  pos._enabled = false
  const d = t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: '@@' }] })
  assert.equal(d.results[0].ok, false); assert.equal(pos.expression, 'time'); assert.equal(pos.expressionEnabled, false)
})

test('lazy engines: the host forces an evaluation before reading the error', () => {
  const t = build({ layerOpts: { Title: { lazy: true } } })
  const rot = P(t.layers[0], 'ADBE Rotate Z')
  const d = t.data('aeExpressionSet', { targets: [{ layer: 1, path: ROT, code: '@@' }] })
  assert.equal(d.results[0].ok, false); assert.match(d.results[0].error, /Syntax Error/); assert.equal(rot.expression, '')
  const ok = t.data('aeExpressionSet', { targets: [{ layer: 1, path: ROT, code: 'time * 90' }] })
  assert.equal(ok.results[0].ok, true)
})

test('empty string clears; clearing nothing is fine', () => {
  const t = build()
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'time' }] })
  const d = t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: '' }] })
  assert.equal(d.results[0].ok, true); assert.equal(d.results[0].previous, 'time'); assert.equal(P(t.layers[0], 'ADBE Position').expression, '')
  assert.equal(t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: '' }] }).results[0].ok, true)
})

test('refusals: cannot hold an expression, locked layer, missing property, missing layer', () => {
  const t = build({ layerOpts: { Box: { locked: true } } })
  const d = t.data('aeExpressionSet', { targets: [
    { layer: 1, path: ['ADBE Transform Group', 'ADBE Anchor Point'], code: 'value' },
    { layer: 2, path: POS, code: 'value' },
    { layer: 1, path: ['ADBE Transform Group', 'ADBE Nope'], code: 'value' },
    { layer: 'Ghost', path: POS, code: 'value' },
    { layer: 9, path: POS, code: 'value' }] })
  assert.match(d.results[0].error, /cannot hold an expression/)
  assert.match(d.results[1].error, /locked/)
  assert.match(d.results[2].error, /property not found/)
  assert.match(d.results[3].error, /no layer named "Ghost"/)
  assert.match(d.results[4].error, /layer 9 does not exist/)
  assert.equal(d.applied, 0)
})

test('several targets: per-property results, partial failure reported', () => {
  const t = build()
  const d = t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'value' }, { layer: 2, path: POS, code: '@@' }, { layer: 2, path: OPA, code: 'value' }] })
  assert.deepEqual(d.results.map(r => r.ok), [true, false, true]); assert.equal(d.applied, 2); assert.equal(d.failed, 1); assert.equal(d.ok, false)
})

test('slider control: added, re-fetched by propertyIndex, renamed, valued, referenced; repeating does not stack', () => {
  const t = build()
  const spec = { targets: [{ layer: 1, path: OPA, code: 'effect("Amount")(1)' }], controls: [{ type: 'slider', name: 'Amount', value: 42 }] }
  const d = t.data('aeExpressionSet', spec)
  assert.equal(d.results[0].ok, true, JSON.stringify(d)); assert.equal(d.controls[0].created, true); assert.equal(d.controls[0].value, 42)
  const parade = t.layers[0].property('ADBE Effect Parade')
  assert.equal(parade.numProperties, 1); assert.equal(parade.property(1).name, 'Amount'); assert.equal(parade.property(1).property(1).value, 42)
  const again = t.data('aeExpressionSet', spec)
  assert.equal(again.controls[0].created, undefined); assert.equal(parade.numProperties, 1)
  assert.equal(t.log.filter(l => l === 'addProperty ADBE Slider Control').length, 1)
})

test('controller null is created when missing, other control types map to match names', () => {
  const t = build()
  const code = 'thisComp.layer("Ctrl").effect("Angle")(1)'
  const d = t.data('aeExpressionSet', { targets: [{ layer: 'Box', path: ROT, code }],
    controls: [{ type: 'angle', name: 'Angle', layer: 'Ctrl', create: true, value: 45 }, { type: 'checkbox', name: 'On', layer: 'Ctrl', create: true, value: true },
               { type: 'point', name: 'Pt', layer: 'Ctrl' }, { type: 'color', name: 'Col', layer: 'Ctrl' }] })
  assert.equal(d.results[0].ok, true, JSON.stringify(d)); assert.equal(d.controls[0].createdLayer, true)
  assert.equal(d.controls[1].createdLayer, false)
  const log = t.log.join('|')
  for (const m of ['ADBE Angle Control', 'ADBE Checkbox Control', 'ADBE Point Control', 'ADBE Color Control']) assert.ok(log.includes(m), m)
  assert.equal(t.comp.layers.length, 3)
})

test('controller null created on top does not shift numeric targets (layer 2 stays the same layer)', () => {
  const t = build()
  const box = t.layers[1]
  const d = t.data('aeExpressionSet', { targets: [{ layer: 2, path: ROT, code: 'thisComp.layer("Ctrl").effect("Angle")(1)' }],
    controls: [{ type: 'angle', name: 'Angle', layer: 'Ctrl', create: true, value: 10 }] })
  assert.equal(d.results[0].ok, true, JSON.stringify(d))
  assert.equal(P(box, 'ADBE Rotate Z').expression, 'thisComp.layer("Ctrl").effect("Angle")(1)')
  assert.equal(P(t.layers[0], 'ADBE Rotate Z').expression, '')
  assert.equal(box.index, 3); assert.equal(d.results[0].layer, 3)
})

test('a control that cannot be made aborts before any expression is set', () => {
  const t = build()
  const r = t.call('aeExpressionSet', { targets: [{ layer: 1, path: OPA, code: 'value' }], controls: [{ type: 'bogus', name: 'X' }] })
  assert.equal(r.success, false); assert.match(r.error, /unknown control type bogus/); assert.equal(P(t.layers[0], 'ADBE Opacity').expression, '')
})

test('useSelected targets the selected properties', () => {
  const t = build()
  t.comp.selectedProperties = [P(t.layers[1], 'ADBE Opacity'), P(t.layers[0], 'ADBE Anchor Point')]
  const d = t.data('aeExpressionSet', { useSelected: true, code: 'value', targets: [] })
  assert.equal(d.results.length, 1); assert.equal(d.results[0].layer, 2)
})

test('read: kinds, dims, keys, expression state, engine and version', () => {
  const t = build({ version: '26.0x30', engine: 'extendscript' })
  P(t.layers[0], 'ADBE Position').keys = [{}, {}]
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'loopOut("cycle")' }] })
  const d = t.data('aeExpressionRead', { targets: [{ layer: 1, path: POS }, { layer: 1, path: OPA }, { layer: 1, path: ['ADBE Transform Group', 'ADBE Anchor Point'] }, { layer: 5, path: POS }] })
  assert.equal(d.engine, 'legacy'); assert.equal(d.version, 26)
  const [pos, opa, anc] = d.items
  assert.deepEqual([pos.kind, pos.dims, pos.numKeys, pos.expression, pos.enabled, pos.error], ['2d', 2, 2, 'loopOut("cycle")', true, ''])
  assert.deepEqual([opa.kind, opa.dims, opa.canSetExpression], ['1d', 1, true]); assert.equal(anc.canSetExpression, false)
  assert.equal(d.problems.length, 1); assert.match(d.problems[0].error, /layer 5 does not exist/)
  assert.equal(d.comp.fps, 10); assert.equal(d.comp.workEnd, 1)
})

test('engine names', () => {
  assert.equal(build({ engine: 'javascript-1.0' }).data('aeExpressionRead', { targets: [] }).engine, 'javascript')
  assert.equal(build({ engine: '' }).data('aeExpressionRead', { targets: [] }).engine, 'unknown')
})

test('toggle: off, on, flip; turning a broken expression on is reported', () => {
  const t = build()
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'time' }, { layer: 2, path: POS, code: 'time' }] })
  const off = t.data('aeExpressionToggle', { scope: 'comp', enabled: false })
  assert.equal(off.changed, 2); assert.equal(P(t.layers[0], 'ADBE Position').expressionEnabled, false)
  const on = t.data('aeExpressionToggle', { targets: [{ layer: 1, path: POS }], enabled: true })
  assert.equal(on.changed, 1); assert.equal(P(t.layers[0], 'ADBE Position').expressionEnabled, true); assert.equal(P(t.layers[1], 'ADBE Position').expressionEnabled, false)
  const flip = t.data('aeExpressionToggle', { scope: 'layers', layers: [1], enabled: 'toggle' })
  assert.equal(flip.changed, 1); assert.equal(P(t.layers[0], 'ADBE Position').expressionEnabled, false)
  const brk = P(t.layers[1], 'ADBE Position'); brk._expr = 'effect("Gone")(1)'; brk._enabled = false
  const bad = t.data('aeExpressionToggle', { targets: [{ layer: 2, path: POS }], enabled: true })
  assert.equal(bad.failed, 1); assert.equal(bad.items[0].ok, false); assert.match(bad.items[0].error, /Gone/)
  assert.equal(t.groups.every(g => !g.open), true)
})

test('clear: by target, by layer scope, by comp scope', () => {
  const t = build()
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'time' }, { layer: 1, path: OPA, code: 'time' }, { layer: 2, path: POS, code: 'time' }] })
  assert.equal(t.data('aeExpressionClear', { targets: [{ layer: 1, path: OPA }] }).removed, 1)
  assert.equal(t.data('aeExpressionClear', { scope: 'layers', layers: ['Title'] }).removed, 1)
  assert.equal(P(t.layers[1], 'ADBE Position').expression, 'time')
  const all = t.data('aeExpressionClear', { scope: 'comp' })
  assert.equal(all.removed, 1); assert.equal(P(t.layers[1], 'ADBE Position').expression, '')
  assert.equal(t.data('aeExpressionClear', { scope: 'comp' }).removed, 0)
})

test('bake: samples the evaluated value every frame of the work area, writes keys, clears the expression', () => {
  const t = build({ fps: 10, wd: 1, layerOpts: { Title: { opSampler: x => x * 10 } } })
  const op = P(t.layers[0], 'ADBE Opacity')
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: OPA, code: 'time * 10' }] })
  op.keys = [{ t: 0.5, v: 1 }]                                      // an old key is replaced
  const d = t.data('aeExpressionBake', { targets: [{ layer: 1, path: OPA }] })
  const r = d.items[0]
  assert.equal(r.ok, true, JSON.stringify(r)); assert.equal(r.sampled, 10); assert.equal(r.keys, 10); assert.equal(r.expressionCleared, true); assert.equal(r.verified, true)
  assert.equal(op.expression, ''); assert.equal(op.keys.length, 10)
  assert.ok(Math.abs(op.keys[3].t - 0.3) < 1e-9 && Math.abs(op.keys[3].v - 3) < 1e-9)
  assert.ok(Math.abs(op.keys[9].t - 0.9) < 1e-9)                    // work area end is exclusive
  assert.equal(d.baked, 1); assert.equal(t.groups.length, 2)
})

test('bake with setValuesAtTimes, step and an explicit range', () => {
  const t = build({ fps: 10, wd: 2, layerOpts: { Title: { opSampler: x => x } } })
  const op = P(t.layers[0], 'ADBE Opacity')
  let bulk = null
  op.setValuesAtTimes = (times, values) => { bulk = { times, values }; op.keys = times.map((x, i) => ({ t: x, v: values[i] })) }
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: OPA, code: 'time' }] })
  const d = t.data('aeExpressionBake', { targets: [{ layer: 1, path: OPA }], step: 5, from: 0, to: 2 })
  assert.equal(d.items[0].ok, true); assert.equal(JSON.stringify(Array.from(bulk.times).map(x => Math.round(x * 10) / 10)), "[0,0.5,1,1.5]"); assert.equal(op.keys.length, 4)
})

test('bake refuses: no expression, broken expression, shape-like property, too many frames', () => {
  const t = build({ fps: 10, wd: 1 })
  assert.match(t.data('aeExpressionBake', { targets: [{ layer: 1, path: OPA }] }).items[0].error, /no expression to bake/)
  const op = P(t.layers[0], 'ADBE Opacity'); op._expr = 'effect("Gone")(1)'; op._enabled = false; op._error = 'Error: couldn\'t find effect'
  assert.match(t.data('aeExpressionBake', { targets: [{ layer: 1, path: OPA }] }).items[0].error, /off or broken .*couldn't find effect/)
  const big = build({ fps: 100, wd: 1000 })
  big.data('aeExpressionSet', { targets: [{ layer: 1, path: OPA, code: 'time' }] })
  assert.match(big.data('aeExpressionBake', { targets: [{ layer: 1, path: OPA }] }).items[0].error, /more than 20000 frames/)
})

test('error scan: every property of every layer, nested groups, disabled ones listed apart', () => {
  const t = build()
  t.data('aeExpressionSet', { targets: [{ layer: 1, path: POS, code: 'time' }, { layer: 2, path: OPA, code: 'time' }] })
  const parade = t.layers[1].property('ADBE Effect Parade')
  const eff = parade.addProperty('ADBE Gaussian Blur 2')
  const fx = parade.property(1)
  const blur = fx.add(new Prop('Blurriness', 'ADBE Gaussian Blur 2-0001', { vt: PropertyValueType.OneD }))
  blur._expr = 'wiggle(@@)'; blur._enabled = false; blur._error = "Error: Syntax Error\nExpression disabled.\nError occurred at line 1.\nComp: 'Main'\nLayer: 2 ('Box')\nProperty: 'Blurriness'"
  P(t.layers[0], 'ADBE Rotate Z')._expr = 'time'; P(t.layers[0], 'ADBE Rotate Z')._enabled = false
  const d = t.data('aeExpressionErrors', {})
  assert.equal(d.scanned, 4); assert.equal(d.errors.length, 1); assert.equal(d.ok, false)
  assert.equal(d.errors[0].layerName, 'Box'); assert.equal(d.errors[0].line, 1); assert.deepEqual(d.errors[0].path, ['ADBE Effect Parade', 'ADBE Gaussian Blur 2', 'ADBE Gaussian Blur 2-0001'])
  assert.equal(d.errors[0].property, 'Effects > Gaussian Blur 2 > Blurriness'); assert.match(d.errors[0].error, /Syntax Error/)
  assert.equal(d.disabled.length, 1); assert.equal(d.disabled[0].property, 'Transform > Rotation')
  const clean = build()
  assert.equal(clean.data('aeExpressionErrors', {}).ok, true)
})

test('error scan, project scope visits every comp', () => {
  const t = build()
  const c2 = new CompItem({ name: 'Second', id: 2 }); c2.log = t.log
  const l = makeLayer(c2, 'Solo'); const o = P(l, 'ADBE Opacity'); o._expr = 'x'; o._enabled = false; o._error = 'Error: boom'
  t.app.project.items.push(c2, { name: 'footage' }); t.app.project.numItems = 3
  const d = t.data('aeExpressionErrors', { scope: 'project' })
  assert.equal(d.comps, 2); assert.equal(d.errors.length, 1); assert.equal(d.errors[0].comp, 'Second')
})

test('aeDispatch maps {specJson: object} onto the spec parameter', () => {
  const t = build()
  const raw = JSON.parse(t.ctx.aeDispatch('aeExpressionSet', JSON.stringify({ specJson: { targets: [{ layer: 1, path: POS, code: 'value' }] } })))
  assert.equal(raw.success, true); assert.equal(raw.data.applied, 1)
  const viaBatch = JSON.parse(t.ctx.aeBatch(JSON.stringify([{ fn: 'aeExpressionRead', args: { specJson: JSON.stringify({ targets: [{ layer: 1, path: POS }] }) } }]), true))
  assert.equal(viaBatch.data.results[0].ok, true); assert.equal(viaBatch.data.results[0].data.items[0].expression, 'value')
})

test('no targets is an error, not a silent no-op', () => {
  const t = build()
  const r = t.call('aeExpressionSet', { targets: [] })
  assert.equal(r.success, false); assert.match(r.error, /no target properties/)
})

if (!process.exitCode) console.log(`ok ${n} host tests`)
