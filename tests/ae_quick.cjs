// quick.jsx (A15) against an inline After Effects object model (keyed and unkeyed properties, markers, selection, undo groups).
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const hostDir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const core = fs.readFileSync(path.join(hostDir, '00_core.jsx'), 'utf8')
const quick = fs.readFileSync(path.join(hostDir, 'quick.jsx'), 'utf8')
const near = (a, b, eps = 1e-6, msg) => assert.ok(Math.abs(a - b) <= eps, (msg || '') + ' expected ' + b + ' got ' + a)
const nearV = (a, b, eps = 1e-6, msg) => { assert.equal(a.length, b.length, msg); a.forEach((x, i) => near(x, b[i], eps, msg)) }

const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }

// ---------------------------------------------------------------- the fake object model
class Prop {
  constructor(matchName, value, o = {}) {
    Object.assign(this, { matchName, name: matchName, propertyType: PropertyType.PROPERTY, _v: value, _keys: [], expressionEnabled: false,
      dimensionsSeparated: false, log: o.log || null }, o)
  }
  get numKeys() { return this._keys.length }
  get value() { return Array.isArray(this._v) ? this._v.slice() : this._v }
  setValue(v) {
    if (this._keys.length) throw new Error('setValue on a keyed property')
    this._v = Array.isArray(v) ? v.slice() : v
    if (this.log) this.log.sets.push([this.matchName, 'setValue'])
  }
  setValueAtTime(t, v) {
    const k = this._keys.find(x => Math.abs(x.t - t) < 1e-9)
    const val = Array.isArray(v) ? v.slice() : v
    if (k) k.v = val; else { this._keys.push({ t, v: val }); this._keys.sort((a, b) => a.t - b.t) }
    if (this.log) this.log.sets.push([this.matchName, 'setValueAtTime', t])
  }
  valueAtTime(t) {
    let last = this._keys[0]
    for (const k of this._keys) if (k.t <= t + 1e-9) last = k
    return Array.isArray(last.v) ? last.v.slice() : last.v
  }
  keyTime(i) { return this._keys[i - 1].t }
  keyValue(i) { return this._keys[i - 1].v }
  nearestKeyIndex(t) {
    let best = 0, d = Infinity
    this._keys.forEach((k, i) => { if (Math.abs(k.t - t) < d) { d = Math.abs(k.t - t); best = i + 1 } })
    return best
  }
}
class Group {
  constructor(matchName, children = []) { Object.assign(this, { matchName, name: matchName, propertyType: PropertyType.NAMED_GROUP, _c: children }) }
  get numProperties() { return this._c.length }
  property(k) { return typeof k === 'number' ? this._c[k - 1] : this._c.find(c => c.matchName === k) || null }
}
class MarkerValue { constructor(c) { this.comment = c } }

class Layer {
  constructor(comp, name, o = {}) {
    Object.assign(this, { name, inPoint: 0, outPoint: comp.duration, width: 200, height: 100, selected: false, comp, locked: false }, o)
    const log = comp._log
    this._tf = new Group('ADBE Transform Group', [
      new Prop('ADBE Anchor Point', [100, 50, 0], { log }), new Prop('ADBE Position', [960, 540, 0], { log }),
      new Prop('ADBE Scale', [100, 100, 100], { log }), new Prop('ADBE Rotate Z', 0, { log }), new Prop('ADBE Opacity', 100, { log }),
      new Prop('ADBE Position_0', 960, { log }), new Prop('ADBE Position_1', 540, { log })])
    this._marker = new Prop('ADBE Marker', null, { log })
    this._effects = new Group('ADBE Effect Parade', [])
  }
  get index() { return this.comp._layers.indexOf(this) + 1 }
  property(n) { if (typeof n === 'number') return [this._tf, this._effects, this._marker][n - 1] || null; return n === 'ADBE Transform Group' ? this._tf : n === 'ADBE Marker' ? this._marker : n === 'ADBE Effect Parade' ? this._effects : null }
  get numProperties() { return 3 }
  remove() { if (this.locked) throw new Error('layer is locked'); this.comp._layers.splice(this.index - 1, 1) }
  duplicate() {
    const c = new Layer(this.comp, this.name + ' copy'); this.comp._layers.splice(this.index - 1, 0, c); return c
  }
}
class CompItem {
  constructor(o = {}) {
    Object.assign(this, { name: 'Main', id: 7, width: 1920, height: 1080, frameRate: 25, duration: 10, time: 0, workAreaStart: 0, workAreaDuration: 10,
      motionBlur: true, frameBlending: true, resolutionFactor: [1, 1], markerProperty: new Prop('ADBE Marker', null) }, o)
    this._layers = []
    this._log = { sets: [] }
    this.layers = { addShape: () => this.add('Shape Layer 1') }
  }
  remove() {}
  get frameDuration() { return 1 / this.frameRate }
  get numLayers() { return this._layers.length }
  layer(i) { return this._layers[i - 1] }
  get selectedLayers() { return this._layers.filter(l => l.selected) }
  get selectedProperties() { return this._selProps || [] }
  add(name, o) { const l = new Layer(this, name, o); this._layers.push(l); return l }
}

function boot(setup, opts = {}) {
  const log = { begin: 0, end: 0, executed: [], purged: 0, saved: 0, suppress: 0, depth: 0, maxDepth: 0 }
  const comp = new CompItem(opts.comp)
  const app = {
    version: '26.0x31', project: { items: { addComp: (n, w, h, pa, d, f) => new CompItem(Object.assign({ name: n, width: w, height: h, duration: d, frameRate: f }, opts.probeComp || {})) }, activeItem: comp, file: opts.noFile ? null : { name: 'p.aep', fsName: 'C:\\p.aep' }, dirty: true, save() { log.saved++; this.dirty = false } },
    beginUndoGroup() { log.begin++; log.depth++; log.maxDepth = Math.max(log.maxDepth, log.depth) },
    endUndoGroup() { log.end++; log.depth-- },
    beginSuppressDialogs() { log.suppress++ }, endSuppressDialogs() {},
    executeCommand(id) { log.executed.push(id) },
    findMenuCommandId(n) { return (opts.menu || { 'Play/Pause': 4000, 'RAM Preview': 4100 })[n] || 0 },
    purge() { log.purged++ }
  }
  const ctx = { app, CompItem, MarkerValue, PropertyType, PurgeTarget: { ALL_CACHES: 1 }, $: { os: 'Windows' } }
  vm.runInNewContext(core + '\n' + quick, ctx)
  if (setup) setup(comp, app)
  return {
    comp, app, log, ctx,
    call(fn, args) { return JSON.parse(ctx.aeDispatch(fn, JSON.stringify(args === undefined ? {} : args))) }
  }
}
const ok = r => { assert.equal(r.success, true, JSON.stringify(r)); return r.data }
const bad = (r, rx) => { assert.equal(r.success, false, JSON.stringify(r)); assert.match(r.error, rx); return r }
const tf = (comp, i, m) => comp.layer(i)._tf.property(m)

// ---------------------------------------------------------------- 1. time navigation
{
  const h = boot(c => { c.add('A'); c.add('B') })
  let d = ok(h.call('aeQuickTime', { mode: 'set', seconds: 2 }))
  near(h.comp.time, 2); assert.equal(d.verified, true); assert.equal(d.frame, 50)
  d = ok(h.call('aeQuickTime', { mode: 'frame', frame: 48 })); near(h.comp.time, 48 / 25); assert.equal(d.frame, 48)
  d = ok(h.call('aeQuickTime', { mode: 'delta', frames: 10 })); near(h.comp.time, 58 / 25)
  d = ok(h.call('aeQuickTime', { mode: 'delta', seconds: -1 })); near(h.comp.time, 33 / 25)
  ok(h.call('aeQuickTime', { mode: 'delta', seconds: -100 })); near(h.comp.time, 0)
  d = ok(h.call('aeQuickTime', { mode: 'end' })); near(h.comp.time, 10 - 1 / 25)
  d = ok(h.call('aeQuickTime', { mode: 'set', seconds: 99 })); assert.equal(d.clamped, true); near(h.comp.time, 10 - 1 / 25)
  ok(h.call('aeQuickTime', { mode: 'start' })); near(h.comp.time, 0)
  h.comp.workAreaStart = 2; h.comp.workAreaDuration = 3
  ok(h.call('aeQuickTime', { mode: 'workStart' })); near(h.comp.time, 2)
  ok(h.call('aeQuickTime', { mode: 'workEnd' })); near(h.comp.time, 5 - 1 / 25)
  bad(h.call('aeQuickTime', { mode: 'set', seconds: 'x' }), /not a time/)
  bad(h.call('aeQuickTime', { mode: 'nope' }), /unknown time move/)
  assert.equal(h.log.begin, 0, 'navigation is not an undo entry')
  // layer in/out
  h.comp.layer(2).inPoint = 1.6; h.comp.layer(2).outPoint = 4
  ok(h.call('aeQuickTime', { mode: 'layerIn', layer: 2 })); near(h.comp.time, 1.6)
  ok(h.call('aeQuickTime', { mode: 'layerOut', layer: 2 })); near(h.comp.time, 4)
  bad(h.call('aeQuickTime', { mode: 'layerIn' }), /no layer is selected/)
  h.comp.layer(1).selected = true
  ok(h.call('aeQuickTime', { mode: 'layerOut' })); near(h.comp.time, 10 - 1 / 25)   // layer 1 spans the comp
}

// ---------------------------------------------------------------- 2. keyframe and marker navigation
{
  const h = boot(c => {
    const a = c.add('A'), b = c.add('B')
    const pos = a._tf.property('ADBE Position'); pos.setValueAtTime(1, [0, 0, 0]); pos.setValueAtTime(3, [1, 1, 0])
    const op = a._tf.property('ADBE Opacity'); op.setValueAtTime(2, 10); op.setValueAtTime(5, 20)
    b._tf.property('ADBE Scale').setValueAtTime(4, [1, 1, 1])
    a._marker.setValueAtTime(6, new MarkerValue('beat')); c.markerProperty.setValueAtTime(7.6, new MarkerValue('drop'))
    b._marker.setValueAtTime(0.5, new MarkerValue('b'))
    a.selected = true
  })
  const t = h.comp
  const go = mode => { ok(h.call('aeQuickTime', { mode })); return t.time }
  t.time = 0
  near(go('nextKey'), 1); near(go('nextKey'), 2); near(go('nextKey'), 3); near(go('nextKey'), 5)
  bad(h.call('aeQuickTime', { mode: 'nextKey' }), /no next keyframe/)
  near(go('prevKey'), 3); near(go('prevKey'), 2)
  // a key under the playhead is skipped (half a frame tolerance)
  t.time = 1 + 0.01; near(go('nextKey'), 2)
  // selected properties win over the whole layer
  t._selProps = [tf(t, 1, 'ADBE Opacity')]
  t.time = 0; near(go('nextKey'), 2); near(go('nextKey'), 5); t._selProps = []
  // other layer selected: its own keys
  t.layer(1).selected = false; t.layer(2).selected = true; t.time = 0
  near(go('nextKey'), 4)
  // markers: selected layer + comp
  t.layer(2).selected = false; t.layer(1).selected = true; t.time = 0
  near(go('nextMarker'), 6); near(go('nextMarker'), 7.6); bad(h.call('aeQuickTime', { mode: 'nextMarker' }), /no next marker/)
  near(go('prevMarker'), 6)
  t.layer(1).selected = false
  t.time = 0; near(go('nextMarker'), 7.6)
  bad(h.call('aeQuickTime', { mode: 'nextKey' }), /no layer is selected/)
}

// ---------------------------------------------------------------- 3. work area
{
  const h = boot(c => { c.add('A', { inPoint: 2, outPoint: 6 }); c.add('B', { inPoint: 4, outPoint: 9 }) })
  const t = h.comp
  t.time = 3
  let d = ok(h.call('aeQuickWorkArea', { mode: 'startHere' })); assert.equal(d.verified, true); near(t.workAreaStart, 3); near(t.workAreaStart + t.workAreaDuration, 10)
  t.time = 7 - 1 / 25
  d = ok(h.call('aeQuickWorkArea', { mode: 'endHere' })); near(d.end, 7); near(t.workAreaDuration, 4)
  t.time = 1; bad(h.call('aeQuickWorkArea', { mode: 'endHere' }), /cannot end before/)
  t.layer(1).selected = true; t.layer(2).selected = true
  d = ok(h.call('aeQuickWorkArea', { mode: 'layer' })); near(d.start, 2); near(d.end, 9)
  t.layer(2).selected = false; t.layer(1).selected = false; t.layer(2).selected = true
  d = ok(h.call('aeQuickWorkArea', { mode: 'layer' })); near(d.start, 4)
  d = ok(h.call('aeQuickWorkArea', { mode: 'comp' })); near(d.start, 0); near(d.end, 10)
  t.layer(2).selected = false
  bad(h.call('aeQuickWorkArea', { mode: 'layer' }), /no layer is selected/)
  assert.equal(h.log.begin, h.log.end, 'every group closed')
  assert.ok(h.log.begin >= 5)
}

// ---------------------------------------------------------------- 4. markers
{
  const h = boot(c => { c.add('A'); c.add('B') })
  const t = h.comp
  t.time = 2
  bad(h.call('aeQuickMarker', { name: 'x' }), /no layer is selected/)
  t.layer(1).selected = true; t.layer(2).selected = true
  let d = ok(h.call('aeQuickMarker', { name: 'beat' })); assert.equal(d.verified, true); assert.deepEqual(d.targets, ['layer 1', 'layer 2'])
  assert.equal(t.layer(1)._marker.numKeys, 1); near(t.layer(1)._marker.keyTime(1), 2); assert.equal(t.layer(1)._marker.keyValue(1).comment, 'beat')
  d = ok(h.call('aeQuickMarker', { name: 'comp one', scope: 'comp', time: 4 })); assert.deepEqual(d.targets, ['comp'])
  assert.equal(t.markerProperty.numKeys, 1); near(t.markerProperty.keyTime(1), 4)
  d = ok(h.call('aeQuickMarker', { name: '', layers: [2] })); assert.deepEqual(d.targets, ['layer 2'])
  t.layer(1).selected = false; t.layer(2).selected = false
  d = ok(h.call('aeQuickMarker', { name: 'auto', scope: 'auto', time: 6 })); assert.deepEqual(d.targets, ['comp']); assert.equal(d.scope, 'comp')
  t.layer(2).selected = true
  d = ok(h.call('aeQuickMarker', { name: 'auto', scope: 'auto', time: 6 })); assert.deepEqual(d.targets, ['layer 2']); assert.equal(d.scope, 'layer')
  const noMp = boot(c => { c.add('A') }); noMp.comp.markerProperty = null
  bad(noMp.call('aeQuickMarker', { scope: 'comp', name: 'x' }), /no comp markers/)
  assert.equal(h.log.begin, 6, 'one undo group per call (the failed one too, it is closed)')
  assert.equal(h.log.begin, h.log.end)
}

// ---------------------------------------------------------------- 5. transforms: keyed vs unkeyed write path
{
  const h = boot(c => { c.add('A'); c.add('B') })
  const t = h.comp
  t.layer(1).selected = true
  let d = ok(h.call('aeQuickTransform', { op: 'scaleTo', value: 80 }))
  nearV(tf(t, 1, 'ADBE Scale').value, [80, 80, 80]); assert.equal(d.verified, true); assert.deepEqual(d.layers, [{ index: 1, name: 'A' }])
  assert.deepEqual(t._log.sets.slice(-1)[0].slice(0, 2), ['ADBE Scale', 'setValue'])
  ok(h.call('aeQuickTransform', { op: 'scaleBy', factor: 1.25 })); nearV(tf(t, 1, 'ADBE Scale').value, [100, 100, 100])
  ok(h.call('aeQuickTransform', { op: 'flipH' })); nearV(tf(t, 1, 'ADBE Scale').value, [-100, 100, 100])
  ok(h.call('aeQuickTransform', { op: 'flipH' })); nearV(tf(t, 1, 'ADBE Scale').value, [100, 100, 100])
  ok(h.call('aeQuickTransform', { op: 'flipV' })); nearV(tf(t, 1, 'ADBE Scale').value, [100, -100, 100])
  ok(h.call('aeQuickTransform', { op: 'scaleTo', value: 50 })); nearV(tf(t, 1, 'ADBE Scale').value, [50, -50, 50])   // a flip survives a resize
  ok(h.call('aeQuickTransform', { op: 'move', dx: -50, dy: 20 })); nearV(tf(t, 1, 'ADBE Position').value, [910, 560, 0])
  ok(h.call('aeQuickTransform', { op: 'rotateBy', value: 15 })); near(tf(t, 1, 'ADBE Rotate Z').value, 15)
  ok(h.call('aeQuickTransform', { op: 'rotateBy', value: 15 })); near(tf(t, 1, 'ADBE Rotate Z').value, 30)
  ok(h.call('aeQuickTransform', { op: 'rotateTo', value: 45 })); near(tf(t, 1, 'ADBE Rotate Z').value, 45)
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 50 })); near(tf(t, 1, 'ADBE Opacity').value, 50)
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 500 })); near(tf(t, 1, 'ADBE Opacity').value, 100)
  ok(h.call('aeQuickTransform', { op: 'center' })); nearV(tf(t, 1, 'ADBE Position').value, [960, 540, 0])
  assert.equal(tf(t, 2, 'ADBE Opacity').value, 100, 'only the selected layer changed')
  // reset
  ok(h.call('aeQuickTransform', { op: 'move', dx: 300, dy: 0 }))
  d = ok(h.call('aeQuickTransform', { op: 'reset' }))
  nearV(tf(t, 1, 'ADBE Scale').value, [100, 100, 100]); near(tf(t, 1, 'ADBE Rotate Z').value, 0); near(tf(t, 1, 'ADBE Opacity').value, 100)
  nearV(tf(t, 1, 'ADBE Position').value, [960, 540, 0]); nearV(tf(t, 1, 'ADBE Anchor Point').value, [100, 50, 0])
  assert.deepEqual(d.changed[0].reset, ['scale', 'rotation', 'opacity', 'anchor', 'position'])
  // keyed: setValueAtTime at comp.time, never setValue
  const op = tf(t, 1, 'ADBE Opacity'); op.setValueAtTime(0, 100); op.setValueAtTime(4, 0)
  t._log.sets.length = 0; t.time = 2
  d = ok(h.call('aeQuickTransform', { op: 'opacity', value: 30 }))
  assert.deepEqual(t._log.sets, [['ADBE Opacity', 'setValueAtTime', 2]]); assert.equal(d.changed[0].keyed, true); assert.equal(op.numKeys, 3)
  near(op.valueAtTime(2), 30); assert.equal(d.verified, true)
  // explicit layers, several layers in ONE group
  const before = h.log.begin
  t.layer(1).selected = false
  d = ok(h.call('aeQuickTransform', { op: 'scaleTo', value: 10, layers: [1, 2] }))
  assert.equal(h.log.begin, before + 1); assert.equal(d.changed.length, 2); nearV(tf(t, 2, 'ADBE Scale').value, [10, 10, 10])
  bad(h.call('aeQuickTransform', { op: 'scaleTo', value: 10, layers: [9] }), /layer 9 does not exist/)
  bad(h.call('aeQuickTransform', { op: 'scaleTo', value: 10 }), /no layer is selected/)
  bad(h.call('aeQuickTransform', { op: 'warp', layers: [1] }), /none of the layers|unknown transform/)
  // expression-driven property is skipped with the reason, the others still change
  tf(t, 2, 'ADBE Opacity').expressionEnabled = true
  d = ok(h.call('aeQuickTransform', { op: 'opacity', value: 20, layers: [1, 2] }))
  assert.equal(d.changed.length, 1); assert.equal(d.skipped.length, 1); assert.match(d.skipped[0].why, /expression/)
  bad(h.call('aeQuickTransform', { op: 'opacity', value: 20, layers: [2] }), /expression/)
  assert.equal(h.log.begin, h.log.end, 'every group closed, also after errors')
}

// key:true makes a key on an unkeyed property (smoke test helper); aeQuickRead reports values and key counts
{
  const h = boot(c => { c.add('A').selected = true })
  const t = h.comp
  t.time = 1
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 40, key: true }))
  t.time = 3
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 10 }))      // now keyed: a second key, never setValue
  assert.equal(tf(t, 1, 'ADBE Opacity').numKeys, 2)
  let r = ok(h.call('aeQuickRead', {}))
  assert.equal(r.layers[0].keys.opacity, 2); near(r.layers[0].opacity, 10); near(r.time, 3); nearV(r.layers[0].scale, [100, 100, 100])
  t.time = 1; near(ok(h.call('aeQuickRead', { layers: [1] })).layers[0].opacity, 40)
}

// ---------------------------------------------------------------- 6. separated position dimensions and 2D layers
{
  const h = boot(c => { c.add('A') })
  const t = h.comp
  t.layer(1).selected = true
  tf(t, 1, 'ADBE Position').dimensionsSeparated = true
  const d = ok(h.call('aeQuickTransform', { op: 'move', dx: 10, dy: -10 }))
  near(tf(t, 1, 'ADBE Position_0').value, 970); near(tf(t, 1, 'ADBE Position_1').value, 530); assert.equal(d.verified, true)
  ok(h.call('aeQuickTransform', { op: 'center' })); near(tf(t, 1, 'ADBE Position_0').value, 960)
  // 2D vectors keep their length
  const g = boot(c => { const l = c.add('S'); l._tf.property('ADBE Scale')._v = [100, 100]; l._tf.property('ADBE Position')._v = [10, 10]; l.selected = true })
  ok(g.call('aeQuickTransform', { op: 'scaleTo', value: 40 })); nearV(tf(g.comp, 1, 'ADBE Scale').value, [40, 40])
  ok(g.call('aeQuickTransform', { op: 'move', dx: 5, dy: 5 })); nearV(tf(g.comp, 1, 'ADBE Position').value, [15, 15])
}

// ---------------------------------------------------------------- 7. layer fast paths
{
  const h = boot(c => { c.add('A'); c.add('B'); c.add('C') })
  const t = h.comp
  let d = ok(h.call('aeQuickLayer', { op: 'selectAll' })); assert.equal(d.selected, 3); assert.equal(d.verified, true)
  d = ok(h.call('aeQuickLayer', { op: 'deselect' })); assert.equal(d.deselected, 3); assert.equal(d.verified, true)
  d = ok(h.call('aeQuickLayer', { op: 'selectNext' })); assert.deepEqual(d.layers, [{ index: 1, name: 'A' }])    // nothing selected: the top one
  d = ok(h.call('aeQuickLayer', { op: 'selectNext' })); assert.deepEqual(d.layers, [{ index: 2, name: 'B' }]); assert.equal(t.layer(1).selected, false)
  d = ok(h.call('aeQuickLayer', { op: 'selectNext' })); assert.equal(d.layers[0].index, 3)
  bad(h.call('aeQuickLayer', { op: 'selectNext' }), /no layer below/)
  d = ok(h.call('aeQuickLayer', { op: 'selectPrev' })); assert.equal(d.layers[0].index, 2)
  ok(h.call('aeQuickLayer', { op: 'selectPrev' })); bad(h.call('aeQuickLayer', { op: 'selectPrev' }), /no layer above/)
  d = ok(h.call('aeQuickLayer', { op: 'select', layers: [2, 3] })); assert.equal(d.verified, true); assert.deepEqual(t.selectedLayers.map(l => l.name), ['B', 'C'])
  d = ok(h.call('aeQuickLayer', { op: 'duplicate', layers: [1] })); assert.equal(t.numLayers, 4); assert.equal(d.verified, true); assert.equal(t.layer(1).name, 'A copy')
  const g0 = h.log.begin
  d = ok(h.call('aeQuickLayer', { op: 'delete', layers: [1, 3] })); assert.equal(t.numLayers, 2); assert.equal(d.verified, true)
  assert.deepEqual(t._layers.map(l => l.name), ['A', 'C'], 'removed by object, so shifting indexes never matter')
  assert.equal(h.log.begin, g0 + 1)
  t._layers[0].locked = true
  bad(h.call('aeQuickLayer', { op: 'delete', layers: [1] }), /locked/)
  t.layer(2).selected = true
  ok(h.call('aeQuickLayer', { op: 'delete' })); assert.equal(t.numLayers, 1)
  bad(h.call('aeQuickLayer', { op: 'delete' }), /no layer is selected/)
}

// ---------------------------------------------------------------- 8. menu commands, save, purge, view
{
  const h = boot(c => { c.add('A') })
  let d = ok(h.call('aeQuickMenu', { name: 'play' })); assert.deepEqual(h.log.executed, [4000]); assert.equal(d.via, 'name')
  h.comp.time = 5
  d = ok(h.call('aeQuickMenu', { name: 'preview', fromStart: true })); assert.deepEqual(h.log.executed, [4000, 4100]); near(h.comp.time, 0)
  d = ok(h.call('aeQuickMenu', { name: 'undo' })); assert.equal(d.id, 16); assert.equal(d.via, 'fallback id')
  d = ok(h.call('aeQuickMenu', { name: 'redo' })); assert.equal(d.id, 2035)
  bad(h.call('aeQuickMenu', { name: 'quit' }), /unknown command/)
  const nomenu = boot(c => { c.add('A') }, { menu: {} })
  bad(nomenu.call('aeQuickMenu', { name: 'play' }), /could not find the play menu command/)
  const noexec = boot(null); delete noexec.app.executeCommand
  bad(noexec.call('aeQuickMenu', { name: 'undo' }), /cannot run menu commands/)
  assert.equal(h.log.begin, 0, 'menu commands are not undo entries')

  d = ok(h.call('aeQuickSave', {})); assert.equal(h.log.saved, 1); assert.equal(d.verified, true)
  bad(boot(null, { noFile: true }).call('aeQuickSave', {}), /never been saved/)
  ok(h.call('aeQuickPurge')); assert.equal(h.log.purged, 1)
}
{
  const h = boot(c => { c.add('A') })
  const t = h.comp
  let d = ok(h.call('aeQuickView', { op: 'res', factor: 2 })); assert.deepEqual([...t.resolutionFactor], [2, 2]); assert.equal(d.verified, true)
  ok(h.call('aeQuickView', { op: 'res', factor: 1 })); assert.deepEqual([...t.resolutionFactor], [1, 1])
  d = ok(h.call('aeQuickView', { op: 'motionBlur', state: 'toggle' })); assert.equal(t.motionBlur, false)
  ok(h.call('aeQuickView', { op: 'motionBlur', state: 'toggle' })); assert.equal(t.motionBlur, true)
  ok(h.call('aeQuickView', { op: 'motionBlur', state: 'off' })); assert.equal(t.motionBlur, false)
  ok(h.call('aeQuickView', { op: 'motionBlur', state: 'on' })); assert.equal(t.motionBlur, true)
  // fast / full quality: remembered values come back, a second "fast" keeps the originals
  t.resolutionFactor = [3, 3]; t.motionBlur = true; t.frameBlending = true
  d = ok(h.call('aeQuickView', { op: 'fast' }))
  assert.deepEqual([...t.resolutionFactor], [2, 2]); assert.equal(t.motionBlur, false); assert.equal(t.frameBlending, false); assert.equal(d.verified, true)
  ok(h.call('aeQuickView', { op: 'fast' }))
  d = ok(h.call('aeQuickView', { op: 'full' }))
  assert.equal(d.restored, true); assert.deepEqual([...t.resolutionFactor], [3, 3]); assert.equal(t.motionBlur, true); assert.equal(t.frameBlending, true)
  d = ok(h.call('aeQuickView', { op: 'full' }))                      // nothing remembered: resolution only
  assert.equal(d.restored, false); assert.deepEqual([...t.resolutionFactor], [1, 1])
  bad(h.call('aeQuickView', { op: 'zoom' }), /unknown view change/)
  assert.equal(h.log.begin, h.log.end)
}

// ---------------------------------------------------------------- 9. one undo entry across calls
{
  const h = boot(c => { c.add('A'); c.add('B') })
  const t = h.comp
  let d = ok(h.call('aeQuickGroupBegin', { label: 'Repeat' })); assert.equal(d.open, true)
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 10, layers: [1] }))
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 20, layers: [2] }))
  ok(h.call('aeQuickLayer', { op: 'duplicate', layers: [1] }))
  assert.equal(h.log.begin, 1, 'inner groups joined the open one'); assert.equal(h.log.end, 0)
  d = ok(h.call('aeQuickGroupEnd')); assert.equal(d.closed, true); assert.equal(h.log.end, 1)
  assert.equal(ok(h.call('aeQuickGroupEnd')).closed, false)
  ok(h.call('aeQuickTransform', { op: 'opacity', value: 30, layers: [1] })); assert.equal(h.log.begin, 2, 'after the end, groups are separate again')
  // a dead caller left one open: begin closes it first
  ok(h.call('aeQuickGroupBegin', { label: 'a' }))
  d = ok(h.call('aeQuickGroupBegin', { label: 'b' })); assert.equal(d.closedStale, true); assert.equal(h.log.depth, 1)
  ok(h.call('aeQuickGroupEnd')); assert.equal(h.log.depth, 0)
}

// ---------------------------------------------------------------- 10. probe
{
  const h = boot(c => { c.add('A') })
  const d = ok(h.call('aeQuickProbe'))
  for (const k of ['markerProperty', 'layerMarker', 'markerValue', 'frameBlending', 'motionBlur', 'resolutionFactor', 'workArea', 'selectedProperties', 'dimensionsSeparated'])
    assert.equal(d.comp[k], true, k)
  for (const k of ['executeCommand', 'findMenuCommandId', 'purge', 'undoGroup']) assert.equal(d.caps[k], true, k)
  assert.equal(d.menu.play.id, 4000); assert.equal(d.menu.undo.via, 'fallback id'); assert.equal(d.menu.stop.id, 4000)
  assert.equal(d.allPresent, true)
  assert.equal(h.log.depth, 0)
  const old = boot(null, { probeComp: { markerProperty: undefined } }); delete old.app.purge
  const o = ok(old.call('aeQuickProbe')); assert.equal(o.comp.markerProperty, false); assert.equal(o.caps.purge, false); assert.equal(o.allPresent, false)
  // no comp open
  const none = boot(null); none.app.project.activeItem = null
  bad(none.call('aeQuickTime', { mode: 'start' }), /open a composition/)
}

// work area: never let start + duration pass the comp end between the two writes; marker label carries name and comment
{
  const h = boot(c => { c.add('A') })
  let ws = h.comp.workAreaStart, wd = h.comp.workAreaDuration
  Object.defineProperty(h.comp, 'workAreaStart', { get: () => ws, set: v => { if (v + wd > h.comp.duration + 1e-9) throw new Error('out of range'); ws = v }, configurable: true })
  Object.defineProperty(h.comp, 'workAreaDuration', { get: () => wd, set: v => { if (ws + v > h.comp.duration + 1e-9) throw new Error('out of range'); wd = v }, configurable: true })
  h.comp.time = 8
  ok(h.call('aeQuickWorkArea', { mode: 'startHere' })); near(ws, 8); near(wd, 2)
  h.comp.time = 9
  ok(h.call('aeQuickWorkArea', { mode: 'comp' })); near(ws, 0); near(wd, 10)
  h.comp.layer(1).selected = true
  const m = ok(h.call('aeQuickMarker', { name: 'beat', comment: 'hit', scope: 'layer' }))
  assert.equal(m.verified, true)
  assert.equal(h.comp.layer(1)._marker.keyValue(1).comment, 'beat: hit')
}

console.log('Passed: ae quick')
