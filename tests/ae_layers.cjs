// layers.jsx (A07) against an inline After Effects object model whose parenting preserves the visual transform.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const hostDir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const core = fs.readFileSync(path.join(hostDir, '00_core.jsx'), 'utf8')
const layersSrc = fs.readFileSync(path.join(hostDir, 'layers.jsx'), 'utf8')
const near = (a, b, eps = 1e-6, msg) => assert.ok(Math.abs(a - b) <= eps, (msg || '') + ' expected ' + b + ' got ' + a)
const nearV = (a, b, eps = 1e-6, msg) => { assert.equal(a.length, b.length, msg); a.forEach((x, i) => near(x, b[i], eps, msg)) }

// ---------------------------------------------------------------- the fake object model
class CompItem {
  constructor(o) {
    Object.assign(this, { name: 'Comp', width: 1920, height: 1080, pixelAspect: 1, frameRate: 25, duration: 10, time: 0, motionBlur: false }, o)
    this._layers = []
    const comp = this
    this.layers = {
      addShape() { return comp._add(new Layer({ name: 'Shape Layer 1', w: 100, h: 100, outP: comp.duration })) },
      addText(t) { return comp._add(new Layer({ name: t, w: 80, h: 20 })) },
      addCamera(n) { return comp._add(new Layer({ name: n, noSize: true })) },
      addNull(d) { return comp._add(new Layer({ name: 'Null 1', nullLayer: true, w: 100, h: 100, outP: d === undefined ? comp.duration : d })) },
      addSolid(color, name, w, h, pa, d) { return comp._add(new Layer({ name, w, h, color, source: { name, isSolid: true }, outP: d })) },
      precompose(indexes, name, moveAll) {
        if (indexes.length > 1 && !moveAll) throw new Error('Unable to call "precompose" with these arguments')
        const sub = new CompItem({ name, width: comp.width, height: comp.height, frameRate: comp.frameRate, duration: comp.duration })
        const taken = indexes.map(i => comp._layers[i - 1])
        taken.forEach(l => { comp._layers.splice(comp._layers.indexOf(l), 1); l.comp = sub; sub._layers.push(l) })
        const outer = new Layer({ name, source: sub, w: comp.width, h: comp.height, outP: comp.duration })
        outer.comp = comp
        comp._layers.splice(Math.min.apply(null, indexes) - 1, 0, outer)
        return sub
      }
    }
  }
  _add(l) { l.comp = this; this._layers.unshift(l); return l }
  get numLayers() { return this._layers.length }
  layer(i) { return this._layers[i - 1] }
  openInViewer() { this.opened = true }
}
const mkProp = (matchName, value) => {
  const p = {
    matchName, value, keys: [], dimensionsSeparated: false,
    get numKeys() { return this.keys.length },
    valueAtTime(t) {
      if (!this.keys.length) return this.value
      const ks = this.keys.slice().sort((a, b) => a.t - b.t)
      if (t <= ks[0].t) return ks[0].v
      if (t >= ks[ks.length - 1].t) return ks[ks.length - 1].v
      for (let i = 0; i < ks.length - 1; i++) if (t >= ks[i].t && t <= ks[i + 1].t) {
        const f = (t - ks[i].t) / (ks[i + 1].t - ks[i].t)
        return Array.isArray(ks[i].v) ? ks[i].v.map((x, j) => x + (ks[i + 1].v[j] - x) * f) : ks[i].v + (ks[i + 1].v - ks[i].v) * f
      }
    },
    setValue(v) { if (this.keys.length) throw new Error('setValue on a keyed property'); this.value = v },
    setValueAtTime(t, v) { this.keys = this.keys.filter(k => k.t !== t); this.keys.push({ t, v }) }
  }
  return p
}
class Layer {
  constructor(o = {}) {
    this.name = o.name || 'Layer'
    this.source = o.source || null
    this.nullLayer = !!o.nullLayer
    this.adjustmentLayer = false
    this.threeDLayer = false
    Object.assign(this, { solo: false, shy: false, locked: false, enabled: true, motionBlur: false, collapseTransformation: false,
      guideLayer: false, effectsActive: true, quality: 1, blendingMode: 5212, startTime: 0 })
    this._in = 0; this._out = o.outP === undefined ? 10 : o.outP
    this._parent = null
    this._rect = o.rect || { left: 0, top: 0, width: o.w || 100, height: o.h || 100 }
    this._noRect = !!o.noRect
    const w = o.w || 100, h = o.h || 100
    this._t = {
      'ADBE Anchor Point': mkProp('ADBE Anchor Point', o.anchor || [w / 2, h / 2]),
      'ADBE Position': mkProp('ADBE Position', o.pos || [960, 540]),
      'ADBE Scale': mkProp('ADBE Scale', o.scale || [100, 100]),
      'ADBE Rotate Z': mkProp('ADBE Rotate Z', o.rot || 0),
      'ADBE Opacity': mkProp('ADBE Opacity', o.opacity === undefined ? 100 : o.opacity),
      'ADBE Position_0': mkProp('ADBE Position_0', 0), 'ADBE Position_1': mkProp('ADBE Position_1', 0)
    }
    if (o.noSize) this.sourceRectAtTime = undefined
  }
  get index() { return this.comp._layers.indexOf(this) + 1 }
  get inPoint() { return this.startTime + this._in }
  set inPoint(v) { this._in = v - this.startTime }
  get outPoint() { return this.startTime + this._out }
  set outPoint(v) { this._out = v - this.startTime }
  get parent() { return this._parent }
  set parent(p) {          // After Effects keeps the visual position of the anchor: compensate
    const a = this._t['ADBE Anchor Point'].value
    const world = toComp(this, a[0], a[1])
    this._parent = p
    if (p) { const local = fromComp(p, world[0], world[1]); this._t['ADBE Position'].value = [local[0], local[1]].concat(this._t['ADBE Position'].value.slice(2)) }
    else this._t['ADBE Position'].value = [world[0], world[1]].concat(this._t['ADBE Position'].value.slice(2))
  }
  setParentWithJump(p) { this._parent = p }   // values untouched
  property(mn) { return mn === 'ADBE Transform Group' ? { property: m => this._t[m] || null } : null }
  sourceRectAtTime() { if (this._noRect) throw new Error('no rect'); return this._rect }
  _move(i) { const l = this.comp._layers; l.splice(l.indexOf(this), 1); l.splice(i, 0, this) }
  moveToBeginning() { this._move(0) }
  moveToEnd() { this._move(this.comp._layers.length) }
  moveBefore(o) { const l = this.comp._layers; l.splice(l.indexOf(this), 1); l.splice(l.indexOf(o), 0, this) }
  moveAfter(o) { const l = this.comp._layers; l.splice(l.indexOf(this), 1); l.splice(l.indexOf(o) + 1, 0, this) }
  duplicate() {
    const d = new Layer({ name: this.name, source: this.source, w: this._rect.width, h: this._rect.height, rect: this._rect })
    Object.assign(d, { startTime: this.startTime, _in: this._in, _out: this._out, _parent: this._parent, threeDLayer: this.threeDLayer })
    for (const k in this._t) { d._t[k] = mkProp(k, JSON.parse(JSON.stringify(this._t[k].value))) }
    d.comp = this.comp
    this.comp._layers.splice(this.comp._layers.indexOf(this), 0, d)
    return d
  }
  remove() { this.comp._layers.splice(this.comp._layers.indexOf(this), 1) }
}
CompItem.prototype.remove = function () {}
const rot = (x, y, r) => [x * Math.cos(r) - y * Math.sin(r), x * Math.sin(r) + y * Math.cos(r)]
function toComp(l, x, y) {
  const t = l._t, a = t['ADBE Anchor Point'].value, s = t['ADBE Scale'].value, p = t['ADBE Position'].value
  const v = rot((x - a[0]) * s[0] / 100, (y - a[1]) * s[1] / 100, t['ADBE Rotate Z'].value * Math.PI / 180)
  const q = [v[0] + p[0], v[1] + p[1]]
  return l._parent ? toComp(l._parent, q[0], q[1]) : q
}
function fromComp(l, x, y) {   // comp point -> l's layer space... used for "position in parent space": inverse of toComp(l, ., .)
  const t = l._t, a = t['ADBE Anchor Point'].value, s = t['ADBE Scale'].value, p = t['ADBE Position'].value
  let q = [x, y]
  if (l._parent) q = fromComp(l._parent, x, y)
  const v = rot(q[0] - p[0], q[1] - p[1], -t['ADBE Rotate Z'].value * Math.PI / 180)
  return [v[0] / (s[0] / 100) + a[0], v[1] / (s[1] / 100) + a[1]]
}

function boot(setup) {
  const log = { begin: 0, end: 0 }
  const app = { project: { activeItem: null, items: { addComp: (n, w, h, pa, d, f) => new CompItem({ name: n, width: w, height: h, duration: d, frameRate: f }) } }, version: '26.0x1',
    beginUndoGroup() { log.begin++ }, endUndoGroup() { log.end++ }, beginSuppressDialogs() {}, endSuppressDialogs() {} }
  const ctx = { app, CompItem, BlendingMode: { NORMAL: 5212, MULTIPLY: 5220, SCREEN: 5213, SILHOUETE_ALPHA: 5300 }, LayerQuality: { BEST: 1, DRAFT: 2, WIREFRAME: 3 }, Math, Infinity }
  vm.runInNewContext(core + '\n' + layersSrc, ctx)
  const comp = new CompItem({})
  app.project.activeItem = comp
  setup && setup(comp, app)
  const call = (fn, args) => { const r = JSON.parse(ctx.aeDispatch(fn, JSON.stringify(args || {}))); return r }
  return { comp, app, ctx, call, log }
}
const solid = (comp, name, pos, o = {}) => { const l = comp.layers.addSolid([1, 0, 0], name, o.w || 200, o.h || 100, 1, 10); l._t['ADBE Position'].value = pos; Object.assign(l._t['ADBE Scale'].value, o.scale || [100, 100]); if (o.rot) l._t['ADBE Rotate Z'].value = o.rot; return l }
const ok = r => { assert.equal(r.success, true, JSON.stringify(r)); return r.data }
const bad = (r, re) => { assert.equal(r.success, false, JSON.stringify(r)); assert.match(r.error, re); return r.error }
const names = comp => comp._layers.map(l => l.name)

// ---------------------------------------------------------------- 1. null + parent keeps the visual position
{
  const h = boot(c => { solid(c, 'B', [800, 500]); solid(c, 'A', [400, 300]); solid(c, 'Z', [100, 100]) })   // index: Z=3? addSolid unshifts: Z=1, A=2, B=3
  const { comp, call } = h
  const A = comp._layers.find(l => l.name === 'A'), B = comp._layers.find(l => l.name === 'B')
  const wa = toComp(A, 100, 50), wb = toComp(B, 100, 50)
  const d = ok(call('aeNullParent', { targets: [A.index, B.index] }))
  assert.equal(d.verified, true)
  nearV(d.position, [600, 400])
  const nul = comp._layers.find(l => l.name === 'Control')
  assert.ok(nul.nullLayer)
  assert.equal(nul.index, d.index)
  assert.ok(nul.index < A.index && nul.index < B.index, 'null is above the targets')
  assert.equal(nul.index, 2, 'directly above the top target (A) which was index 2')
  assert.equal(A.parent, nul); assert.equal(B.parent, nul)
  nearV(toComp(A, 100, 50), wa, 1e-9, 'A has not moved'); nearV(toComp(B, 100, 50), wb, 1e-9, 'B has not moved')
  nearV(nul._t['ADBE Position'].value, [600, 400])
  assert.equal(h.log.begin, 1); assert.equal(h.log.end, 1, 'one undo group')
  // jump variant keeps the VALUES, so the layer jumps
  const h2 = boot(c => { solid(c, 'B', [800, 500]); solid(c, 'A', [400, 300]) })
  const A2 = h2.comp._layers.find(l => l.name === 'A')
  ok(h2.call('aeNullParent', { targets: [1, 2], jump: true, name: 'Rig' }))
  nearV(A2._t['ADBE Position'].value, [400, 300]); assert.equal(A2.parent.name, 'Rig')
  assert.notEqual(toComp(A2, 100, 50)[0], 400, 'jumped')
}
// target that already has a scaled, offset parent; 3D match
{
  const h = boot(c => { const p = solid(c, 'P', [1000, 600], { scale: [50, 50] }); const k = solid(c, 'K', [150, 20]); k._parent = p; k.threeDLayer = true; k._t['ADBE Position'].value = [150, 20, 30] })
  const K = h.comp._layers.find(l => l.name === 'K')
  const before = toComp(K, 100, 50)
  const d = ok(h.call('aeNullParent', { targets: [K.index], match3d: true }))
  nearV(d.position, before, 1e-9)
  assert.equal(d.threeD, true)
  nearV(toComp(K, 100, 50), before, 1e-9)
  assert.equal(h.comp._layers.find(l => l.name === 'Control')._t['ADBE Position'].value[2], 30)
  const lone = ok(h.call('aeNullParent', { targets: [] }))
  nearV(lone.position, [960, 540]); assert.equal(lone.targets.length, 0)
  const np = ok(h.call('aeNullParent', { targets: [K.index], parent: false, name: 'Mark' }))
  assert.equal(K.parent && K.parent.name === 'Mark', false, 'parent:false adds the null only')
  assert.equal(np.verified, true)
  bad(h.call('aeNullParent', { targets: [9] }), /layer 9 does not exist/)
}

// ---------------------------------------------------------------- 2. aeParent, unparent, cycles
{
  const h = boot(c => { solid(c, 'C', [300, 300]); solid(c, 'B', [200, 200], { scale: [200, 200] }); solid(c, 'A', [100, 100]) })  // A=1 B=2 C=3
  const { comp, call } = h
  const [A, B, C] = comp._layers
  const wc = toComp(C, 100, 50)
  let d = ok(call('aeParent', { childIndexes: [3], parentIndex: 2 }))
  assert.equal(C.parent, B); assert.equal(d.verified, true)
  nearV(toComp(C, 100, 50), wc, 1e-9, 'parenting keeps the visual')
  ok(call('aeParent', { childIndexes: [2], parentIndex: 1 }))
  const e = bad(call('aeParent', { childIndexes: [1], parentIndex: 3 }), /loop/)
  assert.match(e, /A.*C|C.*A/)
  bad(call('aeParent', { childIndexes: [2], parentIndex: 2 }), /own parent/)
  bad(call('aeParent', { childIndexes: [1], parentIndex: 2 }), /already a child/)
  assert.equal(A.parent, null, 'refused: nothing changed')
  const wc2 = toComp(C, 100, 50)
  d = ok(call('aeParent', { childIndexes: [3], parentIndex: null }))
  assert.equal(C.parent, null); assert.equal(d.parent, null); assert.equal(d.verified, true)
  nearV(toComp(C, 100, 50), wc2, 1e-9, 'unparent keeps the transform')
  nearV(C._t['ADBE Position'].value, wc2, 1e-9, 'position equals the comp position of the anchor again')
  // jump
  const wa = toComp(B, 100, 50)
  ok(call('aeParent', { childIndexes: [2], parentIndex: null }))
  ok(call('aeParent', { childIndexes: [1], parentIndex: 2, jump: true }))
  nearV(A._t['ADBE Position'].value, [100, 100])
  assert.ok(wa)
}

// ---------------------------------------------------------------- 3. adjustment layer, solid
{
  const h = boot(c => { const a = solid(c, 'low', [0, 0]); a.startTime = 1; a._out = 3; const b = solid(c, 'hi', [0, 0]); b._out = 6; solid(c, 'top', [0, 0]) })  // top=1 hi=2 low=3
  const { comp, call } = h
  const d = ok(call('aeAdjustmentLayer', { targets: [2, 3] }))
  const adj = comp.layer(d.index)
  assert.equal(adj.adjustmentLayer, true); assert.equal(d.verified, true)
  assert.equal(adj.index, 2, 'above the top target (hi, was 2)')
  near(adj.inPoint, 0); near(adj.outPoint, 6)
  assert.deepEqual(adj.source.name, 'Adjustment Layer')
  const d2 = ok(call('aeAdjustmentLayer', { name: 'Grade' }))
  assert.equal(comp.layer(d2.index).name, 'Grade'); assert.equal(d2.index, 1)
  assert.equal(comp.layer(d2.index)._out, 10, 'whole comp')
  const s = ok(call('aeSolid', { color: [0, 0, 0], name: 'Black' }))
  assert.equal(comp.layer(s.index).name, 'Black'); assert.equal(s.width, 1920); assert.equal(s.height, 1080)
  const s2 = ok(call('aeSolid', { color: [1, 0.5, 0], width: 100, height: 50, duration: 2 }))
  assert.equal(s2.width, 100)
}

// ---------------------------------------------------------------- 4. precompose rules
{
  const h = boot(c => { const a = solid(c, 'c', [0, 0]); a.startTime = 2; a._out = 4; const b = solid(c, 'b', [0, 0]); b.startTime = 3; b._out = 5; solid(c, 'a', [0, 0]) })  // a=1 b=2 c=3
  const { comp, call } = h
  bad(call('aePrecompose', { indexes: [2, 3], name: 'hero', moveAllAttributes: false }), /ONE layer/)
  assert.equal(comp.numLayers, 3, 'nothing changed after the refusal')
  const d = ok(call('aePrecompose', { indexes: [2, 3], name: 'hero', trim: true, open: true }))
  assert.equal(d.comp, 'hero'); assert.equal(d.layers, 2); assert.equal(d.trimmed, true); assert.equal(d.verified, true)
  const outer = comp.layer(d.layer); assert.equal(outer.name, 'hero'); assert.equal(outer.index, 2)
  const sub = outer.source
  assert.equal(sub.opened, true)
  near(sub.duration, 6, 1e-9, 'span 2..8 -> 6 s')
  near(outer.inPoint, 2); near(outer.outPoint, 8)
  const inner = sub._layers.map(l => l.inPoint).sort((x, y) => x - y)
  near(inner[0], 0); near(inner[1], 1)
  // single layer + leave attributes is fine; default keeps all
  const h2 = boot(c => { solid(c, 'x', [0, 0]); solid(c, 'y', [0, 0]) })
  ok(h2.call('aePrecompose', { indexes: [1], name: 'solo', moveAllAttributes: false }))
  const h3 = boot(c => { solid(c, 'x', [0, 0]); solid(c, 'y', [0, 0]) })
  ok(h3.call('aePrecompose', { indexes: [1, 2], name: 'both' }))
  assert.equal(h3.comp.numLayers, 1)
}

// ---------------------------------------------------------------- 5. duplicate, delete, rename, reorder
{
  const h = boot(c => { solid(c, 'e', [0, 0]); solid(c, 'd', [0, 0]); solid(c, 'c', [0, 0]); solid(c, 'b', [0, 0]); solid(c, 'a', [0, 0]) })  // a b c d e
  const { comp, call } = h
  assert.deepEqual(names(comp), ['a', 'b', 'c', 'd', 'e'])
  let d = ok(call('aeDuplicate', { indexes: [2] })); assert.equal(d.count, 1)
  assert.deepEqual(names(comp), ['a', 'b', 'b', 'c', 'd', 'e'])
  d = ok(call('aeDuplicate', { indexes: [1], copies: 2, name: 'dup' }))
  assert.deepEqual(names(comp).filter(n => n.startsWith('dup')).sort(), ['dup 1', 'dup 2'])
  assert.equal(d.count, 2)
  ok(call('aeDelete', { indexes: [1, 2] }))
  assert.deepEqual(names(comp), ['a', 'b', 'b', 'c', 'd', 'e'])
  d = ok(call('aeRename', { indexes: [3], name: 'title' })); assert.equal(comp.layer(3).name, 'title'); assert.equal(d.verified, true)
  ok(call('aeRename', { indexes: [1, 2], name: 'bar' })); assert.deepEqual(names(comp).slice(0, 2), ['bar 1', 'bar 2'])
  ok(call('aeRename', { renames: [{ index: 4, name: 'C!' }] })); assert.equal(comp.layer(4).name, 'C!')
  bad(call('aeRename', { indexes: [1] }), /rename/)
  // reorder: names now bar 1, bar 2, title, C!, d, e
  ok(call('aeReorder', { indexes: [5, 6], mode: 'top' })); assert.deepEqual(names(comp), ['d', 'e', 'bar 1', 'bar 2', 'title', 'C!'])
  ok(call('aeReorder', { indexes: [1, 2], mode: 'bottom' })); assert.deepEqual(names(comp), ['bar 1', 'bar 2', 'title', 'C!', 'd', 'e'])
  ok(call('aeReorder', { indexes: [6], mode: 'up' })); assert.deepEqual(names(comp), ['bar 1', 'bar 2', 'title', 'C!', 'e', 'd'])
  ok(call('aeReorder', { indexes: [1, 2], mode: 'down' })); assert.deepEqual(names(comp), ['title', 'bar 1', 'bar 2', 'C!', 'e', 'd'])
  ok(call('aeReorder', { indexes: [1], mode: 'up' })); assert.deepEqual(names(comp).slice(0, 2), ['title', 'bar 1'], 'already on top')
  ok(call('aeReorder', { indexes: [5, 6], mode: 'before', ref: 1 })); assert.deepEqual(names(comp), ['e', 'd', 'title', 'bar 1', 'bar 2', 'C!'])
  ok(call('aeReorder', { indexes: [1, 2], mode: 'after', ref: 6 })); assert.deepEqual(names(comp), ['title', 'bar 1', 'bar 2', 'C!', 'e', 'd'])
  bad(call('aeReorder', { indexes: [1], mode: 'before', ref: 1 }), /itself/)
  bad(call('aeReorder', { indexes: [1], mode: 'sideways' }), /unknown reorder/)
}

// ---------------------------------------------------------------- 6. switches
{
  const h = boot(c => { solid(c, 'b', [0, 0]); solid(c, 'a', [0, 0]) })
  const { comp, call } = h
  let d = ok(call('aeSwitches', { indexes: [1, 2], solo: true, shy: true, lock: true, motionBlur: true, compMotionBlur: true, threeD: true,
    collapse: true, guide: true, quality: 'draft', blendingMode: 'multiply' }))
  assert.equal(d.verified, true)
  comp._layers.forEach(l => { assert.equal(l.solo, true); assert.equal(l.shy, true); assert.equal(l.locked, true); assert.equal(l.motionBlur, true)
    assert.equal(l.threeDLayer, true); assert.equal(l.collapseTransformation, true); assert.equal(l.guideLayer, true); assert.equal(l.quality, 2); assert.equal(l.blendingMode, 5220) })
  assert.equal(comp.motionBlur, true)
  ok(call('aeSwitches', { indexes: [1], enabled: false, solo: false }))
  assert.equal(comp.layer(1).enabled, false); assert.equal(comp.layer(1).solo, false); assert.equal(comp.layer(2).solo, true, 'untouched')
  bad(call('aeSwitches', { indexes: [1], blendingMode: 'nonsense' }), /unknown blending mode/)
  bad(call('aeSwitches', { indexes: [1], quality: 'ultra' }), /quality/)
  ok(call('aeSwitches', { indexes: [], compMotionBlur: false })); assert.equal(comp.motionBlur, false)
  bad(call('aeSwitches', { indexes: [] , solo: true }), /no layers/)
  // a layer type that rejects a switch is reported, not fatal
  const strict = comp.layer(2); Object.defineProperty(strict, 'shy', { get() { return false }, set() { throw new Error('no shy here') } })
  d = ok(call('aeSwitches', { indexes: [2], shy: true }))
  assert.equal(d.skipped.length, 1); assert.match(d.skipped[0].reason, /no shy/)
}

// ---------------------------------------------------------------- 7. trim and split
{
  const h = boot(c => { solid(c, 'a', [0, 0]); c.time = 4 })
  const { comp, call } = h
  let d = ok(call('aeTrim', { indexes: [1], mode: 'in' }))
  near(comp.layer(1).inPoint, 4); assert.equal(d.verified, true); near(comp.layer(1).outPoint, 10)
  ok(call('aeTrim', { indexes: [1], mode: 'out', time: 7 })); near(comp.layer(1).outPoint, 7)
  bad(call('aeTrim', { indexes: [1], mode: 'in', time: 9 }), /past the end/)
  const h2 = boot(c => { solid(c, 'a', [0, 0]); c.time = 3 })
  d = ok(h2.call('aeTrim', { indexes: [1], mode: 'split' }))
  assert.equal(h2.comp.numLayers, 2); assert.equal(d.splits.length, 1)
  const right = h2.comp.layer(d.splits[0].right), left = h2.comp.layer(d.splits[0].left)
  near(left.inPoint, 0); near(left.outPoint, 3); near(right.inPoint, 3); near(right.outPoint, 10)
  assert.equal(h2.log.begin, 1)
  bad(h2.call('aeTrim', { indexes: [1], mode: 'split', time: 99 }), /not inside/)
}

// ---------------------------------------------------------------- 8. sequence and stagger at 23.976 / 25 / 30
for (const fps of [23.976, 25, 30]) {
  const h = boot(c => { c.frameRate = fps; solid(c, 'c', [0, 0]); solid(c, 'b', [0, 0]); solid(c, 'a', [0, 0]) })   // a=1 b=2 c=3
  const { comp, call } = h
  comp._layers.forEach((l, i) => { l._out = 2 + i * 0.5 })   // a 2s, b 2.5s, c 3s
  let d = ok(call('aeSequence', { indexes: [1, 2, 3] }))
  assert.equal(d.verified, true)
  near(comp.layer(1).inPoint, 0); near(comp.layer(2).inPoint, 2); near(comp.layer(3).inPoint, 4.5)
  near(comp.layer(3).outPoint, 7.5)
  // overlap 6 frames + crossfade, starting from 1 s
  d = ok(call('aeSequence', { indexes: [1, 2, 3], overlapFrames: 6, crossfade: true, startAt: 1 }))
  const ov = 6 / fps
  near(comp.layer(1).inPoint, 1)
  near(comp.layer(2).inPoint, comp.layer(1).outPoint - ov, 1e-9)
  near(comp.layer(3).inPoint, comp.layer(2).outPoint - ov, 1e-9)
  near(Math.round(ov * fps), 6, 1e-9)
  const op2 = comp.layer(2)._t['ADBE Opacity']
  near(op2.valueAtTime(comp.layer(2).inPoint), 0); near(op2.valueAtTime(comp.layer(1).outPoint), 100)
  near(comp.layer(1)._t['ADBE Opacity'].valueAtTime(comp.layer(1).outPoint), 0)
  assert.equal(d.crossfade, true)
  bad(call('aeSequence', { indexes: [1] }), /two or more/)
  bad(call('aeSequence', { indexes: [1, 2], overlapFrames: 9999 }), /shorter than the overlap/)
  // stagger by 3 frames
  const g = boot(c => { c.frameRate = fps; solid(c, 'c', [900, 0]); solid(c, 'b', [100, 0]); solid(c, 'a', [500, 0]) })   // a(500) b(100) c(900)
  d = ok(g.call('aeStagger', { indexes: [1, 2, 3], frames: 3 }))
  assert.equal(d.verified, true)
  near(g.comp.layer(1).inPoint, 0); near(g.comp.layer(2).inPoint, 3 / fps, 1e-9); near(g.comp.layer(3).inPoint, 6 / fps, 1e-9)
  near(g.comp.layer(3).outPoint, 10 + 6 / fps, 1e-9, 'out moves with in')
  d = ok(g.call('aeStagger', { indexes: [1, 2, 3], frames: -2, sortBy: 'position' }))   // left to right: b(100), a(500), c(900); relative to their current starts
  assert.deepEqual(d.order, [2, 1, 3])
  near(d.offsets[0], 0); near(d.offsets[1], -2 / fps, 1e-9); near(d.offsets[2], -4 / fps, 1e-9)
  bad(g.call('aeStagger', { indexes: [1, 2], frames: 0 }), /how many frames/)
}

// ---------------------------------------------------------------- 9. align and distribute
{
  const h = boot(c => { solid(c, 'big', [1500, 800], { w: 400, h: 200 }); solid(c, 'mid', [900, 400], { w: 200, h: 100 }); solid(c, 'small', [300, 200], { w: 100, h: 100 }) })  // small=1 mid=2 big=3
  const { comp, call } = h
  const bnd = l => { const r = l._rect, p = [[r.left, r.top], [r.left + r.width, r.top], [r.left, r.top + r.height], [r.left + r.width, r.top + r.height]].map(q => toComp(l, q[0], q[1])); const xs = p.map(q => q[0]), ys = p.map(q => q[1]); return { l: Math.min(...xs), r: Math.max(...xs), t: Math.min(...ys), b: Math.max(...ys) } }
  ok(call('aeAlign', { indexes: [1, 2, 3], edge: 'left' }))
  comp._layers.forEach(l => near(bnd(l).l, 0, 1e-9))
  ok(call('aeAlign', { indexes: [1, 2, 3], edge: 'right' }))
  comp._layers.forEach(l => near(bnd(l).r, 1920, 1e-9))
  ok(call('aeAlign', { indexes: [1, 2, 3], edge: 'top' })); comp._layers.forEach(l => near(bnd(l).t, 0, 1e-9))
  ok(call('aeAlign', { indexes: [1, 2, 3], edge: 'bottom' })); comp._layers.forEach(l => near(bnd(l).b, 1080, 1e-9))
  ok(call('aeAlign', { indexes: [1, 2], edge: 'center' }))
  ;[1, 2].forEach(i => { const b = bnd(comp.layer(i)); near((b.l + b.r) / 2, 960, 1e-9); near((b.t + b.b) / 2, 540, 1e-9) })
  // scaled + rotated layer: bounds are the rotated box
  const h2 = boot(c => { solid(c, 'r', [500, 500], { w: 200, h: 100, scale: [200, 50], rot: 90 }); solid(c, 'p', [100, 100], { w: 50, h: 50 }) })   // p=1 r=2
  const R = h2.comp.layer(2)
  ok(h2.call('aeAlign', { indexes: [2], edge: 'left' }))
  near(bnd(R).l, 0, 1e-9)
  // 90 degrees: width 100*0.5=50 becomes the horizontal extent
  near(bnd(R).r - bnd(R).l, 50, 1e-9); near(bnd(R).b - bnd(R).t, 400, 1e-9)
  ok(h2.call('aeAlign', { indexes: [1, 2], edge: 'right', to: 'selection' }))
  near(bnd(h2.comp.layer(1)).r, bnd(R).r, 1e-9)
  bad(h2.call('aeAlign', { indexes: [1], edge: 'left', to: 'selection' }), /two or more/)
  // distribute: three layers, equal gaps between them
  const h3 = boot(c => { solid(c, 'c', [1000, 0], { w: 100, h: 100 }); solid(c, 'b', [210, 0], { w: 300, h: 100 }); solid(c, 'a', [50, 0], { w: 100, h: 100 }) })  // a(0..100) b(60..360) c(950..1050)... centres: anchors at centre
  const bs = [1, 2, 3].map(i => bnd(h3.comp.layer(i)))
  const d = ok(h3.call('aeAlign', { indexes: [1, 2, 3], distribute: 'horizontal' }))
  const after = [1, 2, 3].map(i => bnd(h3.comp.layer(i))).sort((x, y) => x.l - y.l)
  near(after[0].l, Math.min(...bs.map(b => b.l)), 1e-9); near(after[2].r, Math.max(...bs.map(b => b.r)), 1e-9)
  near(after[1].l - after[0].r, after[2].l - after[1].r, 1e-9)
  near(d.gap, after[1].l - after[0].r, 1e-9)
  bad(h3.call('aeAlign', { indexes: [1, 2], distribute: 'vertical' }), /three or more/)
  const v = ok(h3.call('aeAlign', { indexes: [1, 2, 3], distribute: 'vertical' })); assert.equal(v.distributed, 'vertical')
  // parented layer: comp-space move converted into parent space
  const h4 = boot(c => { const p = solid(c, 'P', [300, 300], { scale: [200, 200], rot: 90 }); const k = solid(c, 'K', [10, 10], { w: 40, h: 40 }); k._parent = p })   // K=1
  ok(h4.call('aeAlign', { indexes: [1], edge: 'left' }))
  near(bnd(h4.comp.layer(1)).l, 0, 1e-6)
  // separated position dimensions are written per axis
  const h5 = boot(c => { solid(c, 's', [500, 400], { w: 100, h: 100 }) })
  const sl = h5.comp.layer(1); sl._t['ADBE Position'].dimensionsSeparated = true; sl._t['ADBE Position_0'].value = 500; sl._t['ADBE Position_1'].value = 400
  ok(h5.call('aeAlign', { indexes: [1], edge: 'left' }))
  near(sl._t['ADBE Position_0'].value, 50, 1e-9)
}

// ---------------------------------------------------------------- 10. fit to comp, centre anchor
{
  const h = boot(c => { solid(c, 'img', [100, 100], { w: 1000, h: 500 }); solid(c, 'tall', [100, 100], { w: 500, h: 1000 }) })   // tall=1 img=2
  const { comp, call } = h
  const dim = l => { const r = l._rect, a = toComp(l, r.left, r.top), b = toComp(l, r.left + r.width, r.top + r.height); return [Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]), (a[0] + b[0]) / 2, (a[1] + b[1]) / 2] }
  ok(call('aeFitToComp', { indexes: [2], mode: 'fit' }))
  nearV(dim(comp.layer(2)), [1920, 960, 960, 540], 1e-6)
  ok(call('aeFitToComp', { indexes: [2], mode: 'fill' })); nearV(dim(comp.layer(2)).slice(0, 2), [2160, 1080], 1e-6)
  ok(call('aeFitToComp', { indexes: [2], mode: 'height' })); near(dim(comp.layer(2))[1], 1080, 1e-6)
  ok(call('aeFitToComp', { indexes: [2], mode: 'width' })); near(dim(comp.layer(2))[0], 1920, 1e-6)
  const t = ok(call('aeFitToComp', { indexes: [1], mode: 'fit' })); assert.equal(t.verified, true)
  nearV(dim(comp.layer(1)).slice(0, 2), [540, 1080], 1e-6)
  assert.equal(comp.layer(1)._t['ADBE Scale'].value[0], 108)
  ok(call('aeFitToComp', { indexes: [2], mode: 'fit', center: false }))
  bad(call('aeFitToComp', { indexes: [2], mode: 'stretchy' }), /unknown fit mode/)
  // centre anchor: layer does not move; works with scale + rotation
  const g = boot(c => { solid(c, 'x', [700, 300], { w: 400, h: 200, scale: [150, 80], rot: 30 }); const l = c.layer(1); l._t['ADBE Anchor Point'].value = [0, 0] })
  const X = g.comp.layer(1)
  const centre = toComp(X, 200, 100)
  const d = ok(g.call('aeCenterAnchor', { indexes: [1] }))
  assert.equal(d.verified, true); nearV(X._t['ADBE Anchor Point'].value, [200, 100])
  nearV(toComp(X, 200, 100), centre, 1e-9)
  nearV(X._t['ADBE Position'].value, centre, 1e-9, 'position now sits on the centre')
  X.threeDLayer = true; X._t['ADBE Rotate X'] = mkProp('ADBE Rotate X', 20)
  bad(g.call('aeCenterAnchor', { indexes: [1] }), /rotated in 3D/)
  // keyed scale is never setValue'd
  const k = boot(c => { solid(c, 'k', [0, 0], { w: 960, h: 540 }); const s = c.layer(1)._t['ADBE Scale']; s.setValueAtTime(0, [100, 100]); s.setValueAtTime(5, [50, 50]) })
  ok(k.call('aeFitToComp', { indexes: [1], mode: 'fit' }))
}

// ---------------------------------------------------------------- 10b. review fixes
{
  // Adobe's enum is spelled SILHOUETE_ALPHA; "silhouette alpha" must still work
  const h = boot(c => { solid(c, 'a', [0, 0]) })
  ok(h.call('aeSwitches', { indexes: [1], blendingMode: 'silhouette alpha' })); assert.equal(h.comp.layer(1).blendingMode, 5300)
  // a sequence refused for a too-long overlap moves nothing
  const g = boot(c => { solid(c, 'b', [0, 0]); solid(c, 'a', [0, 0]); c.layer(2)._out = 0.1 })
  const before = g.comp._layers.map(l => l.inPoint)
  bad(g.call('aeSequence', { indexes: [1, 2], overlapFrames: 100 }), /shorter than the overlap/)
  assert.deepEqual(g.comp._layers.map(l => l.inPoint), before, 'refusal leaves the comp untouched')
  // precompose trim when AE has ALREADY cut the new comp to the span (inner layers start at 0): no double shift
  const p = boot(c => { const a = solid(c, 'a', [0, 0]); a.startTime = 2; a._out = 4 })
  const orig = p.comp.layers.precompose
  p.comp.layers.precompose = function (idx, name, all) { const sub = orig(idx, name, all); sub._layers.forEach(l => { l.startTime -= 2 }); return sub }
  ok(p.call('aePrecompose', { indexes: [1], name: 'pre', trim: true }))
  const outer = p.comp.layer(1)
  near(outer.source._layers[0].inPoint, 0); near(outer.inPoint, 2); near(outer.outPoint, 6)
  // centre anchor on a camera is a plain sentence
  const cam = boot(c => { c.layers.addCamera('Cam') })
  bad(cam.call('aeCenterAnchor', { indexes: [1] }), /camera or light/)
  // reorder read-back is real
  const r = boot(c => { solid(c, 'c', [0, 0]); solid(c, 'b', [0, 0]); solid(c, 'a', [0, 0]) })
  assert.equal(ok(r.call('aeReorder', { indexes: [3], mode: 'top' })).verified, true)
  assert.equal(ok(r.call('aeReorder', { indexes: [1], mode: 'bottom' })).verified, true)
}

// ---------------------------------------------------------------- 11. the dispatcher and batch work with these names
{
  const h = boot(c => { solid(c, 'b', [800, 500]); solid(c, 'a', [400, 300]) })
  const r = JSON.parse(h.ctx.aeBatch(JSON.stringify([{ fn: 'aeNullParent', args: { targets: [1, 2] } }, { fn: 'aeParent', args: { childIndexes: [2], parentIndex: null } },
    { fn: 'aeReorder', args: { indexes: [1], mode: 'bottom' } }]), true, 'Nimbus rig'))
  assert.equal(r.success, true)
  assert.deepEqual(r.data.results.map(x => x.ok), [true, true, true])
  assert.equal(h.log.begin, 1, 'a batch with a label is one undo group')
  bad(h.call('aeParent', { childIndexes: [1], parentIndex: 7 }), /does not exist/)
  const nocomp = boot(null); nocomp.app.project.activeItem = null
  bad(nocomp.call('aeSolid', {}), /open a composition/)
}

// ---------------------------------------------------------------- 11b. read-only bounds
{
  const h = boot(c => { const p = solid(c, 'P', [500, 300], { w: 200, h: 100 }); const k = solid(c, 'K', [100, 50], { w: 100, h: 50 }); k._parent = p })
  const d = ok(h.call('aeLayerBounds', { indexes: [1, 2] }))
  assert.equal(d.bounds[0].parent, 2); assert.equal(d.bounds[1].parent, null)
  nearV([d.bounds[1].left, d.bounds[1].top, d.bounds[1].width, d.bounds[1].height], [400, 250, 200, 100])
  assert.equal(h.log.begin, 0, 'a read opens no undo group')
}

// ---------------------------------------------------------------- 12. capability probe
{
  const h = boot()
  const d = ok(h.call('aeLayersProbe'))
  for (const k of ['parentKeepsVisual', 'unparentKeepsVisual', 'setParentWithJump', 'addNull', 'adjustmentSwitch', 'duplicateGoesAbove', 'sourceRectSolid',
    'sourceRectShape', 'sourceRectText', 'sourceRectCamera', 'moveBeforeAfter', 'layerQuality', 'blendingModeEnum', 'collapseOnPrecomp', 'compMotionBlur'])
    assert.equal(d[k], true, k + ': ' + d[k])
  assert.equal(h.log.begin, 1, 'the probe is one undo group')
}

console.log('Passed: ae layers')
