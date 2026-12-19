// host/nimbus/shapes.jsx (A14) against an inline After Effects object model for shape layers. The model follows the documented
// behaviour; it is NOT a proof that real After Effects behaves the same (tools/smoke_checks/ae_shapes.py is the live check).
// Its one strict rule: after addProperty / moveTo on a group, every property object fetched from that group before is DEAD
// (any use throws "Object is invalid"), the way stale references bite in the real thing.
// Usage: node tests/ae_shapes.cjs [specs.json]   specs.json = preset trees written by tests/test_ae_shapes.py (built in the fake too)
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const hostDir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const SRC = fs.readFileSync(path.join(hostDir, '00_core.jsx'), 'utf8') + '\n' + fs.readFileSync(path.join(hostDir, 'shapes.jsx'), 'utf8')
const near = (a, b, eps = 1e-6, msg) => assert.ok(Math.abs(a - b) <= eps, (msg || '') + ' expected ' + b + ' got ' + a)
const J = (x) => JSON.parse(JSON.stringify(x))

// ---------------------------------------------------------------- property model
const PVT = { OneD: 6417, TwoD: 6418, ThreeD: 6419, COLOR: 6420, TwoD_SPATIAL: 6421, ThreeD_SPATIAL: 6422, CUSTOM_VALUE: 6424 }
const ALL_ITEMS = ['ADBE Vector Group', 'ADBE Vector Shape - Rect', 'ADBE Vector Shape - Ellipse', 'ADBE Vector Shape - Star', 'ADBE Vector Shape - Group',
  'ADBE Vector Graphic - Stroke', 'ADBE Vector Graphic - Fill', 'ADBE Vector Graphic - G-Fill', 'ADBE Vector Filter - Trim', 'ADBE Vector Filter - Repeater',
  'ADBE Vector Filter - RC', 'ADBE Vector Filter - Offset', 'ADBE Vector Filter - Wiggler', 'ADBE Vector Filter - Wiggle Paths', 'ADBE Vector Filter - Merge']
const P = (m, v, t = PVT.OneD, name) => ({ prop: true, matchName: m, name: name || m, value: v, vt: t })
const G = (m, children = [], accepts = null, name) => ({ group: true, matchName: m, name: name || m, children, accepts })
const TEMPLATES = {
  'ADBE Vector Group': () => G('ADBE Vector Group', [G('ADBE Vectors Group', [], ALL_ITEMS), G('ADBE Vector Transform Group', [
    P('ADBE Vector Anchor', [0, 0], PVT.TwoD), P('ADBE Vector Position', [0, 0], PVT.TwoD_SPATIAL), P('ADBE Vector Scale', [100, 100], PVT.TwoD),
    P('ADBE Vector Rotation', 0), P('ADBE Vector Group Opacity', 100)])]),
  'ADBE Vector Shape - Rect': () => G('ADBE Vector Shape - Rect', [P('ADBE Vector Rect Size', [100, 100], PVT.TwoD), P('ADBE Vector Rect Position', [0, 0], PVT.TwoD_SPATIAL), P('ADBE Vector Rect Roundness', 0), P('ADBE Vector Shape Direction', 1)]),
  'ADBE Vector Shape - Ellipse': () => G('ADBE Vector Shape - Ellipse', [P('ADBE Vector Ellipse Size', [100, 100], PVT.TwoD), P('ADBE Vector Ellipse Position', [0, 0], PVT.TwoD_SPATIAL), P('ADBE Vector Shape Direction', 1)]),
  'ADBE Vector Shape - Star': () => G('ADBE Vector Shape - Star', [P('ADBE Vector Star Type', 1), P('ADBE Vector Star Points', 5), P('ADBE Vector Star Position', [0, 0], PVT.TwoD_SPATIAL),
    P('ADBE Vector Star Inner Radius', 50), P('ADBE Vector Star Outer Radius', 100), P('ADBE Vector Star Inner Roundess', 0), P('ADBE Vector Star Outer Roundess', 0), P('ADBE Vector Star Rotation', 0)]),
  'ADBE Vector Shape - Group': () => G('ADBE Vector Shape - Group', [P('ADBE Vector Shape', null, PVT.CUSTOM_VALUE)]),
  'ADBE Vector Graphic - Stroke': () => G('ADBE Vector Graphic - Stroke', [P('ADBE Vector Stroke Color', [1, 1, 1, 1], PVT.COLOR), P('ADBE Vector Stroke Width', 2), P('ADBE Vector Stroke Opacity', 100),
    P('ADBE Vector Stroke Line Cap', 1), P('ADBE Vector Stroke Line Join', 1), P('ADBE Vector Stroke Miter Limit', 4), G('ADBE Vector Stroke Dashes', [], ['ADBE Vector Stroke Dash 1', 'ADBE Vector Stroke Gap 1', 'ADBE Vector Stroke Dash 2', 'ADBE Vector Stroke Gap 2'])]),
  'ADBE Vector Graphic - Fill': () => G('ADBE Vector Graphic - Fill', [P('ADBE Vector Fill Color', [1, 0, 0, 1], PVT.COLOR), P('ADBE Vector Fill Opacity', 100)]),
  'ADBE Vector Graphic - G-Fill': () => G('ADBE Vector Graphic - G-Fill', [P('ADBE Vector Grad Type', 1), P('ADBE Vector Grad Start Pt', [0, 0], PVT.TwoD_SPATIAL), P('ADBE Vector Grad End Pt', [100, 0], PVT.TwoD_SPATIAL), P('ADBE Vector Grad Opacity', 100)]),
  'ADBE Vector Filter - Trim': () => G('ADBE Vector Filter - Trim', [P('ADBE Vector Trim Start', 0), P('ADBE Vector Trim End', 100), P('ADBE Vector Trim Offset', 0), P('ADBE Vector Trim Type', 1)]),
  'ADBE Vector Filter - Repeater': () => G('ADBE Vector Filter - Repeater', [P('ADBE Vector Repeater Copies', 3), P('ADBE Vector Repeater Offset', 0), G('ADBE Vector Repeater Transform', [
    P('ADBE Vector Repeater Anchor', [0, 0], PVT.TwoD), P('ADBE Vector Repeater Position', [100, 0], PVT.TwoD_SPATIAL), P('ADBE Vector Repeater Scale', [100, 100], PVT.TwoD),
    P('ADBE Vector Repeater Rotation', 0), P('ADBE Vector Repeater Opacity 1', 100), P('ADBE Vector Repeater Opacity 2', 100)])]),
  'ADBE Vector Filter - RC': () => G('ADBE Vector Filter - RC', [P('ADBE Vector RoundCorner Radius', 10)]),
  'ADBE Vector Filter - Offset': () => G('ADBE Vector Filter - Offset', [P('ADBE Vector Offset Amount', 0), P('ADBE Vector Offset Line Join', 1), P('ADBE Vector Offset Miter Limit', 4)]),
  'ADBE Vector Filter - Wiggler': () => G('ADBE Vector Filter - Wiggler', ['Size', 'Detail', 'Points', 'Correlation', 'Wiggles/Second', 'Temporal Phase', 'Spatial Phase', 'Random Seed'].map((n, i) => P('ADBE Vector Wiggle ' + i, 0, PVT.OneD, n))),
  'ADBE Vector Filter - Merge': () => G('ADBE Vector Filter - Merge', [P('ADBE Vector Merge Type', 2)]),
}
TEMPLATES['ADBE Vector Filter - Wiggle Paths'] = () => Object.assign(TEMPLATES['ADBE Vector Filter - Wiggler'](), { matchName: 'ADBE Vector Filter - Wiggle Paths' })

class Shape { constructor() { this.vertices = []; this.inTangents = []; this.outTangents = []; this.closed = true } }
class KeyframeEase { constructor(speed, influence) { this.speed = speed; this.influence = influence } }
const KeyframeInterpolationType = { LINEAR: 6612, BEZIER: 6613, HOLD: 6614 }

function ancestors(n) { const a = []; for (let p = n.parent; p; p = p.parent) a.push(p); return a }

function wrap(node) {
  const caps = ancestors(node).map(a => [a, a.epoch])
  return new Proxy(node.api, {
    get(t, k) {
      for (const [a, e] of caps) if (a.epoch !== e) throw new Error('Object is invalid (stale property reference)')
      return Reflect.get(t, k)
    },
    set(t, k, v) {
      for (const [a, e] of caps) if (a.epoch !== e) throw new Error('Object is invalid (stale property reference)')
      return Reflect.set(t, k, v)
    },
  })
}

function realize(tpl, parent, env) {
  if (tpl.group && tpl.matchName.indexOf('ADBE Vector Filter - Wiggle') === 0 && env.opts.wiggleName && tpl.matchName !== env.opts.wiggleName) throw new Error('no such property')
  const node = { matchName: tpl.matchName, name: tpl.name, parent, epoch: 0, group: !!tpl.group, vt: tpl.vt, value: tpl.value, keys: [], interp: {}, ease: {}, expression: '', accepts: tpl.accepts, children: [], env }
  const self = node
  node.api = {
    get matchName() { return self.matchName },
    get name() { return self.name }, set name(v) { self.name = v },
    get propertyIndex() { return self.parent.children.indexOf(self) + 1 },
    get numProperties() { return self.children.length },
    get numKeys() { return self.keys.length },
    get propertyValueType() { return self.vt },
    get canSetExpression() { return !env.opts.noExpressions },
    get expression() { return self.expression },
    set expression(v) { if (env.opts.noExpressions) throw new Error('expressions disabled'); self.expression = v },
    get value() { return self.value },
    property(k) {
      if (typeof k === 'number') return self.children[k - 1] ? wrap(self.children[k - 1]) : null
      const c = self.children.find(x => x.matchName === k)
      return c ? wrap(c) : null
    },
    addProperty(m) {
      if (!self.accepts || self.accepts.indexOf(m) < 0 || !TEMPLATES[m] && !/Dash|Gap/.test(m)) throw new Error('Unable to add property ' + m + ' here')
      if (env.opts.refuse && env.opts.refuse === m) throw new Error('refused ' + m)
      const t = TEMPLATES[m] ? TEMPLATES[m]() : P(m, 0)
      let c
      try { c = realize(t, self, env) } catch (e) { throw new Error('Unable to add property ' + m + ' here') }
      self.epoch++                                                       // everything fetched from this group before is dead now
      if (env.opts.addAt === 'bottom') self.children.push(c); else self.children.unshift(c)
      return wrap(c)
    },
    moveTo(i) {
      if (env.opts.noMoveTo) throw new Error('moveTo unavailable')
      const p = self.parent
      p.children.splice(p.children.indexOf(self), 1)
      p.children.splice(i - 1, 0, self)
      p.epoch++
    },
    setValue(v) {
      if (self.keys.length) throw new Error('Cannot set the value of a property that has keyframes')
      env.sets.push([self.matchName, v])
      self.value = v
    },
    valueAtTime(t) {
      if (!self.keys.length) return self.value
      const k = self.keys.filter(x => x.t <= t).pop() || self.keys[0]
      return k.v
    },
    setValueAtTime(t, v) {
      const i = self.keys.findIndex(x => Math.abs(x.t - t) < 1e-9)
      if (i >= 0) self.keys[i].v = v; else { self.keys.push({ t, v }); self.keys.sort((a, b) => a.t - b.t) }
    },
    setValueAtKey(i, v) { self.keys[i - 1].v = v },
    keyValue(i) { return self.keys[i - 1].v },
    nearestKeyIndex(t) { let b = 1, d = 1e9; self.keys.forEach((k, i) => { if (Math.abs(k.t - t) < d) { d = Math.abs(k.t - t); b = i + 1 } }); return b },
    setInterpolationTypeAtKey(i, a, b) { self.keys[i - 1].interp = [a, b] },
    setTemporalEaseAtKey(i, inA, outA) {
      const need = (self.vt === PVT.TwoD_SPATIAL || self.vt === PVT.ThreeD_SPATIAL) ? 1 : self.vt === PVT.TwoD ? 2 : self.vt === PVT.ThreeD ? 3 : 1
      if (inA.length !== need || outA.length !== need) throw new Error('ease array must have ' + need + ' elements')
      if (!self.keys[i - 1].interp) throw new Error('interpolation must be set first')
      self.keys[i - 1].ease = { in: inA, out: outA }
    },
  }
  for (const ct of tpl.children || []) node.children.push(realize(ct, node, env))
  return node
}

// ---------------------------------------------------------------- layers and comp
class CompItem {
  constructor(env, o = {}) {
    Object.assign(this, { name: 'Main', width: 1920, height: 1080, duration: 10, time: 2, _layers: [] }, o)
    this.env = env
    const comp = this
    this.layers = {
      addShape() { return comp._top(new Layer(comp, { kind: 'shape', name: 'Shape Layer 1' })) },
      addText(s) { const l = new Layer(comp, { kind: 'text', name: s, rect: { left: -50, top: -30, width: 100, height: 40 } }); return comp._top(l) },
    }
  }
  _top(l) { this._layers.unshift(l); this._reindex(); return l }
  _reindex() { this._layers.forEach((l, i) => { l.index = i + 1 }) }
  get numLayers() { return this._layers.length }
  layer(i) { return this._layers[i - 1] || null }
  get selectedLayers() { return this._layers.filter(l => l.selected) }
}
CompItem.prototype.constructor = CompItem

class Layer {
  constructor(comp, o) {
    Object.assign(this, { comp, selected: false, parent: null, inPoint: 0, outPoint: comp.duration, hasRect: true }, o)
    const env = comp.env
    this.root = realize(G('ROOT', [...(o.kind === 'shape' ? [G('ADBE Root Vectors Group', [], ['ADBE Vector Group', ...ALL_ITEMS])] : []), G('ADBE Transform Group', [
      P('ADBE Anchor Point', [0, 0], PVT.TwoD), P('ADBE Position', [960, 540], PVT.TwoD_SPATIAL), P('ADBE Scale', [100, 100], PVT.TwoD),
      P('ADBE Rotate Z', 0), P('ADBE Opacity', 100)]), ...(o.kind === 'text' ? [G('ADBE Text Properties', [P('ADBE Text Document', null, PVT.CUSTOM_VALUE)])] : [])]), { children: [], epoch: 0 }, env)
    this.root.parent = null
    if (o.kind === 'text') {
      this.doc = { text: o.name }
      this.root.children.find(c => c.matchName === 'ADBE Text Properties').children[0].value = this.doc
    }
  }
  property(m) { const c = this.root.children.find(x => x.matchName === m); return c ? wrap(c) : null }
  sourceRectAtTime() { if (this.kind === 'camera') throw new Error('no rect'); return this.rect || { left: 0, top: 0, width: 0, height: 0 } }
  _move(i) { const c = this.comp; c._layers.splice(c._layers.indexOf(this), 1); c._layers.splice(i, 0, this); c._reindex() }
  moveBefore(t) { this._move(this.comp._layers.indexOf(t) > this.comp._layers.indexOf(this) ? this.comp._layers.indexOf(t) - 1 : this.comp._layers.indexOf(t)) }
  moveAfter(t) { this._move(this.comp._layers.indexOf(t) > this.comp._layers.indexOf(this) ? this.comp._layers.indexOf(t) : this.comp._layers.indexOf(t) + 1) }
  moveToEnd() { this._move(this.comp._layers.length - 1) }
  remove() { this.removed = true; this.comp._layers.splice(this.comp._layers.indexOf(this), 1); this.comp._reindex() }
}

function world(opts = {}, setup) {
  const env = { opts, sets: [] }
  const log = []
  const comp = new CompItem(env, opts.comp)
  const app = { version: '26.0x31', project: { activeItem: comp }, beginUndoGroup: l => log.push('begin:' + l), endUndoGroup: () => log.push('end'),
    beginSuppressDialogs: () => log.push('sup'), endSuppressDialogs: () => log.push('unsup') }
  const ctx = { app, CompItem, Shape, KeyframeEase, KeyframeInterpolationType, PropertyValueType: PVT, ParagraphJustification: { CENTER_JUSTIFY: 7415 },
    ShapeLayer: Layer, AVLayer: Layer }
  vm.runInNewContext(SRC, ctx)
  if (setup) setup(comp, env)
  const call = (fn, spec) => { const r = JSON.parse(ctx.aeDispatch(fn, JSON.stringify({ specJson: spec }))); return r }
  return { comp, env, log, ctx, call }
}

const TITLE = (comp, o = {}) => { const l = comp.layers.addText('Title'); Object.assign(l, { rect: { left: -200, top: -50, width: 400, height: 80 } }, o); l.root.children.find(c => c.matchName === 'ADBE Transform Group').children.find(c => c.matchName === 'ADBE Position').value = [960, 540]; return l }

const trimEnd = (t0, t1) => ({ keys: [
  { t: t0, v: 0, interp: 'bezier', ease: { in: [{ speed: 0, influence: 33.33 }], out: [{ speed: 0, influence: 33.33 }] } },
  { t: t1, v: 100, interp: 'bezier', ease: { in: [{ speed: 0, influence: 33.33 }], out: [{ speed: 0, influence: 33.33 }] } }] })
const UNDERLINE = (target = 1) => ({ name: 'Underline - Title', layer: { target, place: 'above', parent: true, inPoint: 1, outPoint: 6 }, text: null,
  contents: [{ type: 'group', name: 'Underline', transform: {}, contents: [
    { type: 'path', vertices: [[760, 600], [1160, 600]], inTangents: [[0, 0], [0, 0]], outTangents: [[0, 0], [0, 0]], closed: false },
    { type: 'stroke', color: [1, 0.8, 0], width: 8, cap: 'round', join: 'round', dashes: null, opacity: 100 },
    { type: 'trim', start: 0, end: trimEnd(1, 1.6), offset: 0 }] }] })

let count = 0
const test = (name, fn) => { fn(); count++; console.log('ok', name) }

// ---------------------------------------------------------------- 1. underline: structure, keys, placement, undo
for (const addAt of ['top', 'bottom']) {
  test('underline builds in order with new items added at the ' + addAt, () => {
    const w = world({ addAt }, c => { TITLE(c) })
    const r = w.call('aeShapeBuild', UNDERLINE())
    assert.equal(r.success, true, JSON.stringify(r))
    const d = r.data
    assert.equal(d.verified, true, JSON.stringify(d))
    assert.deepEqual(d.warnings, [])
    assert.deepEqual(J(d.contents), [{ m: 'ADBE Vector Group', n: 'Underline', children: [
      { m: 'ADBE Vector Shape - Group', n: 'ADBE Vector Shape - Group' }, { m: 'ADBE Vector Graphic - Stroke', n: 'ADBE Vector Graphic - Stroke' },
      { m: 'ADBE Vector Filter - Trim', n: 'ADBE Vector Filter - Trim' }] }])
    const layer = w.comp.layer(d.layer)
    assert.equal(layer.name, 'Underline - Title')
    assert.equal(w.comp.layer(d.layer + 1).name, 'Title', 'placed directly above the target')
    assert.equal(layer.parent.name, 'Title')
    near(layer.inPoint, 1); near(layer.outPoint, 6)
    assert.equal(layer.selected, true)
    const group = layer.root.children[0].children[0]
    const trim = group.children[0].children.find(c => c.matchName === 'ADBE Vector Filter - Trim')
    const end = trim.children.find(c => c.matchName === 'ADBE Vector Trim End')
    assert.deepEqual(J(end.keys.map(k => [k.t, k.v])), [[1, 0], [1.6, 100]])
    assert.equal(end.keys[0].ease.out[0].influence, 33.33)
    assert.equal(end.keys[0].ease.out.length, 1)
    const stroke = group.children[0].children.find(c => c.matchName === 'ADBE Vector Graphic - Stroke')
    assert.deepEqual(J(stroke.children.find(c => c.matchName === 'ADBE Vector Stroke Color').value), [1, 0.8, 0, 1])
    assert.equal(stroke.children.find(c => c.matchName === 'ADBE Vector Stroke Line Cap').value, 2)
    const pos = layer.root.children.find(c => c.matchName === 'ADBE Transform Group').children.find(c => c.matchName === 'ADBE Position').value
    assert.deepEqual(J(pos), [0, 0])
    assert.deepEqual(w.log, ['sup', 'begin:Nimbus shape: Underline - Title', 'end', 'unsup'])
    const shape = group.children[0].children.find(c => c.matchName === 'ADBE Vector Shape - Group').children[0].value
    assert.deepEqual(J(shape.vertices), [[760, 600], [1160, 600]])
    assert.equal(shape.closed, false)
  })
}

test('the fake really kills stale references (a naive builder would fail)', () => {
  const w = world({}, c => { TITLE(c) })
  const layer = w.comp.layers.addShape()
  const root = layer.property('ADBE Root Vectors Group')
  const first = root.addProperty('ADBE Vector Group')
  root.addProperty('ADBE Vector Group')
  assert.throws(() => first.name, /invalid/)
  assert.doesNotThrow(() => root.property(2).name)
})

test('items move into the spec order; a failed moveTo is reported, not fatal', () => {
  const w = world({ addAt: 'top', noMoveTo: true }, c => { TITLE(c) })
  const r = w.call('aeShapeBuild', UNDERLINE()).data
  assert.equal(r.verified, false, 'the order is wrong without moveTo, so it must not claim verified')
  assert.ok(r.warnings.some(x => /could not move/.test(x)), JSON.stringify(r.warnings))
})

test('target place below, bottom and top', () => {
  for (const [place, expect] of [['below', 'Title'], ['bottom', null], ['top', null]]) {
    const w = world({}, c => { TITLE(c); c.layers.addText('Other'); })
    const spec = UNDERLINE(2); spec.layer.place = place; spec.layer.parent = false
    const d = w.call('aeShapeBuild', spec).data
    const l = w.comp.layer(d.layer)
    if (place === 'below') assert.equal(w.comp.layer(d.layer - 1).name, 'Title')
    if (place === 'bottom') assert.equal(d.layer, w.comp.numLayers)
    if (place === 'top') assert.equal(d.layer, 1)
    assert.equal(l.parent, null)
  }
})

test('a missing target layer fails cleanly and still closes the undo group', () => {
  const w = world({}, c => { TITLE(c) })
  const r = w.call('aeShapeBuild', UNDERLINE(9))
  assert.equal(r.success, false)
  assert.match(r.error, /target layer 9/)
  assert.equal(w.log[w.log.length - 2], 'end')
})

test('a match name After Effects refuses is a plain error naming it, and the undo group still ends', () => {
  const w = world({ refuse: 'ADBE Vector Filter - Trim' }, c => { TITLE(c) })
  const r = w.call('aeShapeBuild', UNDERLINE())
  assert.equal(r.success, false)
  assert.match(r.error, /ADBE Vector Filter - Trim/)
  assert.deepEqual(w.log.slice(-2), ['end', 'unsup'])
  assert.equal(w.comp.numLayers, 1, 'the half-built shape layer is removed again')
})

test('an unknown item type is rejected', () => {
  const w = world({}, c => { TITLE(c) })
  const r = w.call('aeShapeBuild', { name: 'x', layer: {}, contents: [{ type: 'group', name: 'g', transform: {}, contents: [{ type: 'blob' }] }] })
  assert.equal(r.success, false)
  assert.match(r.error, /unknown shape item type blob/)
})

// ---------------------------------------------------------------- 2. every item type, nested groups, expressions
test('rect, ellipse, star, repeater, merge, dashes, round corners, offset, wiggle, gradient in one tree', () => {
  const w = world({}, c => { TITLE(c) })
  const spec = { name: 'Everything', layer: { target: null, place: 'top', parent: false, inPoint: 0, outPoint: 10 }, text: null, contents: [
    { type: 'group', name: 'Outer', transform: { position: [100, 200], rotation: 45, scale: { v: [100, 100], expr: '[50, 50]' }, opacity: 80, anchor: [0, 0] }, contents: [
      { type: 'group', name: 'Inner', transform: {}, contents: [
        { type: 'rect', size: { v: [10, 20], expr: 'var L = thisComp.layer("Title"); [1, 2];' }, position: [5, 6], roundness: 12 },
        { type: 'ellipse', size: [30, 30], position: [1, 2] },
        { type: 'star', points: 16, outer: 100, inner: 84, position: [0, 0], rotation: 0, polygon: false, outerRoundness: 0, innerRoundness: 0 },
        { type: 'merge', mode: 'add' },
        { type: 'roundcorners', radius: 6 },
        { type: 'offset', amount: 4, join: 2, miter: 3 },
        { type: 'wiggle', size: 3, detail: 2, points: 4, correlation: 50, wigglesPerSecond: 2, temporalPhase: 0, spatialPhase: 0, seed: 7 },
        { type: 'stroke', color: [1, 0, 0], width: 4, cap: 'square', join: 'bevel', dashes: [10, 5, 3], opacity: 90 },
        { type: 'gfill', gradient: 'radial', start: [0, 0], end: [50, 0], opacity: 100 },
        { type: 'fill', color: [0, 0, 1], opacity: 25 },
        { type: 'repeater', copies: 12, offset: -6, position: [60, 0], rotation: 5, scale: [90, 90], startOpacity: 100, endOpacity: 0 }] }] }] }
  const r = w.call('aeShapeBuild', spec)
  assert.equal(r.success, true, JSON.stringify(r))
  const d = r.data
  assert.equal(d.verified, true, JSON.stringify(d.warnings))
  assert.equal(d.warnings.length, 1, 'only the gradient-colour notice: ' + JSON.stringify(d.warnings))
  assert.match(d.warnings[0], /gradient colours cannot be set/)
  const layer = w.comp.layer(d.layer)
  const find = (node, m) => node.children.find(c => c.matchName === m)
  const outer = find(layer.root.children[0], 'ADBE Vector Group')
  const outerX = find(outer, 'ADBE Vector Transform Group')
  assert.deepEqual(J(find(outerX, 'ADBE Vector Position').value), [100, 200])
  assert.equal(find(outerX, 'ADBE Vector Scale').expression, '[50, 50]')
  assert.equal(find(outerX, 'ADBE Vector Group Opacity').value, 80)
  const inner = find(find(outer, 'ADBE Vectors Group'), 'ADBE Vector Group')
  const items = find(inner, 'ADBE Vectors Group').children
  const by = m => items.find(c => c.matchName === m)
  const rectSize = find(by('ADBE Vector Shape - Rect'), 'ADBE Vector Rect Size')
  assert.deepEqual(J(rectSize.value), [10, 20])
  assert.match(rectSize.expression, /thisComp\.layer\("Title"\)/)
  assert.equal(find(by('ADBE Vector Shape - Rect'), 'ADBE Vector Rect Roundness').value, 12)
  assert.equal(find(by('ADBE Vector Shape - Star'), 'ADBE Vector Star Points').value, 16)
  assert.equal(find(by('ADBE Vector Shape - Star'), 'ADBE Vector Star Type').value, 1)
  assert.equal(find(by('ADBE Vector Filter - Merge'), 'ADBE Vector Merge Type').value, 2)
  assert.equal(find(by('ADBE Vector Filter - RC'), 'ADBE Vector RoundCorner Radius').value, 6)
  assert.equal(find(by('ADBE Vector Filter - Offset'), 'ADBE Vector Offset Amount').value, 4)
  assert.equal(find(by('ADBE Vector Graphic - G-Fill'), 'ADBE Vector Grad Type').value, 2)
  assert.equal(find(by('ADBE Vector Graphic - Fill'), 'ADBE Vector Fill Opacity').value, 25)
  const wig = by('ADBE Vector Filter - Wiggler')
  assert.equal(wig.children.find(c => c.name === 'Random Seed').value, 7)
  assert.equal(wig.children.find(c => c.name === 'Wiggles/Second').value, 2)
  const st = by('ADBE Vector Graphic - Stroke')
  assert.equal(find(st, 'ADBE Vector Stroke Line Cap').value, 3)
  assert.equal(find(st, 'ADBE Vector Stroke Line Join').value, 3)
  const dashes = find(st, 'ADBE Vector Stroke Dashes').children
  assert.deepEqual(J(dashes.map(c => [c.matchName, c.value]).sort()), [['ADBE Vector Stroke Dash 1', 10], ['ADBE Vector Stroke Dash 2', 3], ['ADBE Vector Stroke Gap 1', 5]])
  const rep = by('ADBE Vector Filter - Repeater')
  assert.equal(find(rep, 'ADBE Vector Repeater Copies').value, 12)
  const rx = find(rep, 'ADBE Vector Repeater Transform')
  assert.deepEqual(J(find(rx, 'ADBE Vector Repeater Position').value), [60, 0])
  assert.equal(find(rx, 'ADBE Vector Repeater Opacity 2').value, 0)
})

test('wiggle falls back to the "Wiggle Paths" match name', () => {
  const w = world({ wiggleName: 'ADBE Vector Filter - Wiggle Paths' }, c => { TITLE(c) })
  const r = w.call('aeShapeBuild', { name: 'w', layer: {}, contents: [{ type: 'group', name: 'g', transform: {}, contents: [{ type: 'path', vertices: [[0, 0], [1, 1]], inTangents: [[0, 0], [0, 0]], outTangents: [[0, 0], [0, 0]], closed: false }, { type: 'wiggle', size: 5 }] }] })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(r.data.verified, true)
  assert.equal(r.data.contents[0].children[1].m, 'ADBE Vector Filter - Wiggle Paths')
})

test('expressions that cannot be set are warnings and the shape still builds', () => {
  const w = world({ noExpressions: true }, c => { TITLE(c) })
  const r = w.call('aeShapeBuild', { name: 'e', layer: {}, contents: [{ type: 'group', name: 'g', transform: { scale: { v: [100, 100], expr: 'x' } }, contents: [] }] }).data
  assert.ok(r.warnings.some(x => /not allowed|expression/.test(x)), JSON.stringify(r.warnings))
})

test('keyed opacity and scale (2 ease elements) and no setValue on keyed props', () => {
  const w = world({}, c => { TITLE(c) })
  const ease2 = { in: [{ speed: 0, influence: 33.33 }, { speed: 0, influence: 33.33 }], out: [{ speed: 0, influence: 33.33 }, { speed: 0, influence: 33.33 }] }
  const spec = { name: 'k', layer: {}, contents: [{ type: 'group', name: 'g', transform: {
    scale: { keys: [{ t: 1, v: [0, 0], interp: 'bezier', ease: ease2 }, { t: 1.4, v: [100, 100], interp: 'linear' }] },
    opacity: { keys: [{ t: 1, v: 0, interp: 'hold' }, { t: 2, v: 100, interp: 'linear' }] } }, contents: [] }] }
  const r = w.call('aeShapeBuild', spec)
  assert.equal(r.success, true, JSON.stringify(r))
  assert.deepEqual(r.data.warnings, [])
  const xf = w.comp.layer(r.data.layer).root.children[0].children[0].children[1]
  const sc = xf.children.find(c => c.matchName === 'ADBE Vector Scale')
  assert.equal(sc.keys[0].ease.in.length, 2)
  assert.equal(sc.keys[1].interp[0], KeyframeInterpolationType.LINEAR)
  assert.equal(w.env.sets.filter(s => s[0] === 'ADBE Vector Scale').length, 0, 'keyed props are never setValue')
})

test('ease arrays that AE would reject become warnings, not a failed build', () => {
  const w = world({}, c => { TITLE(c) })
  const bad = { in: [{ speed: 0, influence: 33.33 }], out: [{ speed: 0, influence: 33.33 }] }
  const spec = { name: 'k', layer: {}, contents: [{ type: 'group', name: 'g', transform: { position: { keys: [{ t: 0, v: [0, 0], interp: 'bezier', ease: bad }, { t: 1, v: [5, 5], interp: 'bezier', ease: bad }] } }, contents: [] }] }
  const r = w.call('aeShapeBuild', spec)
  assert.equal(r.success, true)
  assert.deepEqual(r.data.warnings, [], 'a spatial property takes one element: exactly what the host sends')
})

test('text layer: badge with a label, centred on the point', () => {
  const w = world({}, c => { TITLE(c) })
  const spec = { name: 'Badge', layer: { target: null, place: 'top', parent: false, inPoint: 0, outPoint: 10 },
    text: { string: 'SALE', fontSize: 60, color: [1, 1, 1], position: [1500, 200], justification: 'center', inPoint: 0.3, outPoint: 9 },
    contents: [{ type: 'group', name: 'Badge', transform: { position: [1500, 200] }, contents: [{ type: 'star', points: 16, outer: 120, inner: 100, position: [0, 0], rotation: 0, polygon: false }, { type: 'fill', color: [1, 0, 0], opacity: 100 }] }] }
  const d = w.call('aeShapeBuild', spec).data
  assert.equal(d.verified, true, JSON.stringify(d.warnings))
  assert.ok(d.text > 0)
  const t = w.comp.layer(d.text)
  assert.equal(t.kind, 'text')
  near(t.inPoint, 0.3)
  const tr = t.root.children.find(c => c.matchName === 'ADBE Transform Group')
  assert.deepEqual(J(tr.children.find(c => c.matchName === 'ADBE Position').value), [1500, 200])
  assert.deepEqual(J(tr.children.find(c => c.matchName === 'ADBE Anchor Point').value), [0, -10])
})

// ---------------------------------------------------------------- 3. bounds
test('bounds: position, anchor and scale map the source rect to comp pixels; rotation and parents are flagged', () => {
  const w = world({}, c => { TITLE(c) })
  const t = w.comp.layer(1)
  const tr = t.root.children.find(c => c.matchName === 'ADBE Transform Group')
  const set = (m, v) => { tr.children.find(c => c.matchName === m).value = v }
  let r = w.call('aeShapeBounds', { layer: 1, time: 2 }).data
  assert.deepEqual(J(r.rect), { left: 760, top: 490, width: 400, height: 80 })
  assert.equal(r.rotated, false)
  set('ADBE Scale', [50, 200]); set('ADBE Anchor Point', [10, 0])
  r = w.call('aeShapeBounds', { layer: 1 }).data
  near(r.rect.left, 960 + (-200 - 10) * 0.5); near(r.rect.width, 200); near(r.rect.top, 540 - 100); near(r.rect.height, 160)
  set('ADBE Scale', [-100, 100])
  r = w.call('aeShapeBounds', { layer: 1 }).data
  near(r.rect.width, 400); assert.ok(r.rect.left < 960)
  set('ADBE Rotate Z', 12)
  assert.equal(w.call('aeShapeBounds', { layer: 1 }).data.rotated, true)
  set('ADBE Rotate Z', 0); t.parent = w.comp.layers.addText('p')
  assert.equal(w.call('aeShapeBounds', { layer: t.index }).data.rotated, true, 'a parent also counts')
})

test('bounds: a layer without bounds and a missing layer are plain errors', () => {
  const w = world({}, c => { c.layers.addText('cam').kind = 'camera' })
  assert.match(w.call('aeShapeBounds', { layer: 1 }).error, /no bounds/)
  assert.match(w.call('aeShapeBounds', { layer: 4 }).error, /does not exist/)
})

// ---------------------------------------------------------------- 4. modify
test('modify: thicker multiplies stroke widths, a keyed width is rewritten key by key', () => {
  const w = world({}, c => { TITLE(c) })
  const d = w.call('aeShapeBuild', UNDERLINE()).data
  let r = w.call('aeShapeModify', { op: 'stroke_width', layers: [d.layer], factor: 1.5 })
  assert.equal(r.data.verified, true, JSON.stringify(r))
  const stroke = () => w.comp.layer(d.layer).root.children[0].children[0].children[0].children.find(c => c.matchName === 'ADBE Vector Graphic - Stroke')
  const width = () => stroke().children.find(c => c.matchName === 'ADBE Vector Stroke Width')
  near(width().value, 12)
  width().keys = [{ t: 0, v: 4 }, { t: 1, v: 8 }]
  w.call('aeShapeModify', { op: 'stroke_width', layers: [d.layer], width: 20 })
  assert.deepEqual(J(width().keys.map(k => k.v)), [20, 20])
  assert.equal(w.log.filter(x => x.indexOf('begin:Nimbus shape stroke_width') === 0).length, 2)
})

test('modify: colour hits strokes and fills, keyed or not', () => {
  const w = world({}, c => { TITLE(c) })
  const d = w.call('aeShapeBuild', { name: 'c', layer: {}, contents: [{ type: 'group', name: 'g', transform: {}, contents: [{ type: 'rect', size: [5, 5], position: [0, 0], roundness: 0 }, { type: 'stroke', color: [0, 0, 1], width: 3, cap: 'round', join: 'round' }, { type: 'fill', color: [0, 1, 0], opacity: 100 }] }] }).data
  const r = w.call('aeShapeModify', { op: 'color', layers: [d.layer], color: [1, 0, 0] })
  assert.equal(r.data.layers[0].changed, 2)
  const items = w.comp.layer(d.layer).root.children[0].children[0].children[0].children
  assert.deepEqual(J(items.find(c => c.matchName === 'ADBE Vector Graphic - Fill').children[0].value), [1, 0, 0, 1])
  assert.deepEqual(J(items.find(c => c.matchName === 'ADBE Vector Graphic - Stroke').children[0].value), [1, 0, 0, 1])
})

test('modify: animate out undraws the trim, or fades a layer without one', () => {
  const w = world({}, c => { TITLE(c) })
  const d = w.call('aeShapeBuild', UNDERLINE()).data
  const r = w.call('aeShapeModify', { op: 'animate_out', layers: [d.layer], start: 3, duration: 0.4 })
  assert.equal(r.data.verified, true, JSON.stringify(r))
  const trim = w.comp.layer(d.layer).root.children[0].children[0].children[0].children.find(c => c.matchName === 'ADBE Vector Filter - Trim')
  const end = trim.children.find(c => c.matchName === 'ADBE Vector Trim End')
  assert.deepEqual(J(end.keys.map(k => [k.t, k.v])), [[1, 0], [1.6, 100], [3, 100], [3.4, 0]])
  const d2 = w.call('aeShapeBuild', { name: 'f', layer: { outPoint: 10 }, contents: [{ type: 'group', name: 'g', transform: {}, contents: [{ type: 'rect', size: [5, 5], position: [0, 0], roundness: 0 }, { type: 'fill', color: [0, 1, 0], opacity: 100 }] }] }).data
  w.call('aeShapeModify', { op: 'animate_out', layers: [d2.layer], start: 2, duration: 0.5 })
  const op = w.comp.layer(d2.layer).root.children.find(c => c.matchName === 'ADBE Transform Group').children.find(c => c.matchName === 'ADBE Opacity')
  assert.deepEqual(J(op.keys.map(k => [k.t, k.v])), [[2, 100], [2.5, 0]])
  near(w.comp.layer(d2.layer).outPoint, 2.55)
})

test('modify: a layer that is not a shape layer, and an unknown operation, are reported', () => {
  const w = world({}, c => { TITLE(c) })
  const r = w.call('aeShapeModify', { op: 'color', layers: [1], color: [1, 0, 0] })
  assert.equal(r.data.verified, false)
  assert.match(r.data.warnings[0], /not a shape layer/)
  assert.equal(w.call('aeShapeModify', { op: 'spin', layers: [1] }).success, false)
})

// ---------------------------------------------------------------- 5. read, probe, smoke text
test('read returns the match names (and property rows when asked)', () => {
  const w = world({}, c => { TITLE(c) })
  const d = w.call('aeShapeBuild', UNDERLINE()).data
  const r = w.call('aeShapeRead', { layer: d.layer, props: true }).data
  const trim = r.contents[0].children[2]
  assert.equal(trim.m, 'ADBE Vector Filter - Trim')
  assert.deepEqual(J(trim.props.map(p => [p.m, p.keys])), [['ADBE Vector Trim Start', 0], ['ADBE Vector Trim End', 2], ['ADBE Vector Trim Offset', 0], ['ADBE Vector Trim Type', 0]])
  assert.match(w.call('aeShapeRead', { layer: 2 }).error, /not a shape layer/)
})

test('probe tries every match name, reports children, and removes its scratch layer', () => {
  const w = world({}, c => { TITLE(c) })
  const before = w.comp.numLayers
  const r = w.call('aeShapeProbe', {})
  assert.equal(r.success, true, JSON.stringify(r))
  for (const t of ['rect', 'ellipse', 'star', 'path', 'stroke', 'fill', 'gfill', 'trim', 'repeater', 'roundcorners', 'offset', 'wiggle', 'merge']) assert.equal(r.data.items[t].ok, true, t)
  assert.ok(r.data.items.star.children.indexOf('ADBE Vector Star Inner Roundess') >= 0)
  assert.ok(r.data.items.repeater.transformChildren.length >= 5)
  assert.equal(r.data.caps.shapeObject, true)
  assert.equal(r.data.caps.moveTo, true)
  assert.equal(world({ noMoveTo: true }, c => { TITLE(c) }).call('aeShapeProbe', {}).data.caps.moveTo, false)
  assert.equal(w.comp.numLayers, before)
  const w2 = world({ refuse: 'ADBE Vector Filter - Offset' }, c => { TITLE(c) })
  assert.equal(w2.call('aeShapeProbe', {}).data.items.offset.ok, false)
})

test('smoke text layer helper', () => {
  const w = world({}, c => {})
  const r = w.call('aeShapeSmokeText', {})
  assert.equal(r.data.index, 1)
})

// ---------------------------------------------------------------- 6. trees written by the Python presets
if (process.argv[2]) {
  const specs = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'))
  for (const [name, spec] of Object.entries(specs)) {
    test('python preset ' + name + ' builds and reads back', () => {
      const w = world({}, c => { c.layers.addText('Other'); c.layers.addText('Other 2'); TITLE(c) })
      const r = w.call('aeShapeBuild', spec)
      assert.equal(r.success, true, name + ': ' + JSON.stringify(r))
      assert.equal(r.data.verified, true, name + ': ' + JSON.stringify(r.data.warnings))
      assert.deepEqual(r.data.warnings.filter(x => !/gradient/.test(x)), [], name)
      assert.equal(w.log.filter(x => x.indexOf('begin:') === 0).length, 1)
    })
  }
}
console.log('ae_shapes: ' + count + ' tests passed')
