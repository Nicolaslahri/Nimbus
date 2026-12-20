// host/nimbus/animate.jsx against an inline fake After Effects Property that behaves like the documented one:
// keys with 1-based indices, interpolation per side, temporal ease arrays of the RIGHT length, setValue throws on a
// keyed property, setTemporalEase throws unless that side is BEZIER, KeyframeEase rejects influence outside 0.1..100.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const deq = (a, b) => assert.deepEqual(JSON.parse(JSON.stringify(a)), b)
const near = (a, b, e = 0.011) => assert.ok(Math.abs(a - b) <= e, `${a} !~ ${b}`)

const src = fs.readFileSync(path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus', 'animate.jsx'), 'utf8')

const KIT = { LINEAR: 6612, BEZIER: 6613, HOLD: 6614 }
const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }
class KeyframeEase {
  constructor(speed, influence) {
    if (typeof speed !== 'number' || typeof influence !== 'number') throw new Error('KeyframeEase needs numbers')
    if (influence < 0.1 || influence > 100) throw new Error('influence out of range 0.1..100: ' + influence)
    this.speed = speed; this.influence = influence
  }
}

const eq = (a, b) => Math.abs(a - b) < 1e-6
function lerp(a, b, f) { return Array.isArray(a) ? a.map((x, i) => x + (b[i] - x) * f) : a + (b - a) * f }

// kind: 'oneD' | 'twoD' | 'threeD' | 'spatial2' | 'spatial3'
function makeProp(name, matchName, value, kind, log) {
  const spatial = kind.startsWith('spatial')
  const dims = Array.isArray(value) ? value.length : 1
  const easeLen = spatial ? 1 : dims
  const p = { name, matchName, value, keys: [], propertyType: PropertyType.PROPERTY, isSpatial: spatial, selectedKeys: [],
    propertyDepth: 2, dimensionsSeparated: false, expressionEnabled: false, log, stats: { setValue: 0, setValueAtTime: 0 } }
  const defEase = () => Array.from({ length: easeLen }, () => new KeyframeEase(0, 16.67))
  const key = k => { if (!Number.isInteger(k) || k < 1 || k > p.keys.length) throw new Error('key index out of range: ' + k); return p.keys[k - 1] }
  const checkLen = (arr, what) => {
    if (!Array.isArray(arr) || arr.length !== easeLen) throw new Error(`${what}: ease array needs ${easeLen} element(s), got ${arr && arr.length}`)
    arr.forEach(e => { if (!(e instanceof KeyframeEase)) throw new Error(what + ': not a KeyframeEase') })
  }
  Object.defineProperty(p, 'numKeys', { get() { return p.keys.length } })
  p.setValue = v => { p.stats.setValue++; if (p.keys.length) throw new Error('Cannot set a value on a property with keyframes'); p.value = v }
  p.setValueAtTime = (t, v) => {
    p.stats.setValueAtTime++
    if (Array.isArray(p.value) !== Array.isArray(v) || (Array.isArray(v) && v.length !== dims)) throw new Error('value shape mismatch for ' + name)
    log.push(['setValueAtTime', name, t])
    const e = p.keys.find(k => eq(k.t, t))
    if (e) { e.v = v; return }
    p.keys.push({ t, v, inI: KIT.LINEAR, outI: KIT.LINEAR, inE: defEase(), outE: defEase(), cont: false, auto: false, rove: false,
      inT: spatial ? new Array(dims).fill(0) : null, outT: spatial ? new Array(dims).fill(0) : null })
    p.keys.sort((a, b) => a.t - b.t)
  }
  p.valueAtTime = (t) => {
    if (!p.keys.length) return p.value
    if (t <= p.keys[0].t) return p.keys[0].v
    const last = p.keys[p.keys.length - 1]
    if (t >= last.t) return last.v
    for (let i = 0; i < p.keys.length - 1; i++) {
      const a = p.keys[i], b = p.keys[i + 1]
      if (t >= a.t && t <= b.t) return lerp(a.v, b.v, (t - a.t) / (b.t - a.t))
    }
  }
  p.keyTime = k => key(k).t
  p.keyValue = k => key(k).v
  p.nearestKeyIndex = t => { let bi = 1, bd = 1e9; p.keys.forEach((k, i) => { if (Math.abs(k.t - t) < bd) { bd = Math.abs(k.t - t); bi = i + 1 } }); return bi }
  p.removeKey = k => { key(k); log.push(['removeKey', name, k]); p.keys.splice(k - 1, 1) }
  p.keyInInterpolationType = k => key(k).inI
  p.keyOutInterpolationType = k => key(k).outI
  p.setInterpolationTypeAtKey = (k, inT, outT) => {
    const kk = key(k); if (outT === undefined) outT = inT
    ;[inT, outT].forEach(t => { if (![6612, 6613, 6614].includes(t)) throw new Error('bad interpolation type ' + t) })
    log.push(['interp', name, k, inT, outT]); kk.inI = inT; kk.outI = outT
  }
  p.keyInTemporalEase = k => key(k).inE.map(e => new KeyframeEase(e.speed, e.influence))
  p.keyOutTemporalEase = k => key(k).outE.map(e => new KeyframeEase(e.speed, e.influence))
  p.setTemporalEaseAtKey = (k, inE, outE) => {
    const kk = key(k)
    checkLen(inE, 'in'); if (outE !== undefined) checkLen(outE, 'out')
    const same = (a, b) => a.length === b.length && a.every((e, i) => e.speed === b[i].speed && e.influence === b[i].influence)
    if (kk.inI !== KIT.BEZIER && !same(inE, kk.inE)) throw new Error('temporal ease needs BEZIER interpolation first')
    if (outE !== undefined && kk.outI !== KIT.BEZIER && !same(outE, kk.outE)) throw new Error('temporal ease needs BEZIER interpolation first')
    log.push(['ease', name, k, inE.length])
    kk.inE = inE.map(e => new KeyframeEase(e.speed, e.influence)); kk.outE = (outE !== undefined ? outE : inE).map(e => new KeyframeEase(e.speed, e.influence))   // pessimistic: omitted out copies in
  }
  p.setTemporalContinuousAtKey = (k, b) => { key(k).cont = b }
  p.setTemporalAutoBezierAtKey = (k, b) => { key(k).auto = b }
  p.keyTemporalContinuous = k => key(k).cont
  p.keyTemporalAutoBezier = k => key(k).auto
  p.setRovingAtKey = (k, b) => {
    if (!spatial) throw new Error('roving is for spatial properties')
    if (k === 1 || k === p.keys.length) throw new Error('first and last keys cannot rove')
    key(k).rove = b
  }
  p.keyInSpatialTangent = k => key(k).inT
  p.keyOutSpatialTangent = k => key(k).outT
  p.keySpatialContinuous = () => false
  p.keySpatialAutoBezier = () => false
  p.setSpatialTangentsAtKey = (k, a, b) => { key(k).inT = a; key(k).outT = b }
  p.addKeys = (list) => list.forEach(([t, v]) => p.setValueAtTime(t, v))
  return p
}

function group(matchName, props) {
  const g = { matchName, name: matchName, propertyType: PropertyType.NAMED_GROUP, props }
  g.property = n => typeof n === 'number' ? props[n - 1] : props.find(p => p.matchName === n || p.name === n) || null
  Object.defineProperty(g, 'numProperties', { get() { return props.length } })
  props.forEach(p => { p.propertyGroup = d => d === 2 ? g.layerRef : g })
  return g
}

function makeLayer(index, o = {}) {
  const log = o.log
  const pos = makeProp('Position', 'ADBE Position', o.pos || [960, 540], 'spatial2', log)
  const scale = makeProp('Scale', 'ADBE Scale', o.scale || [100, 100], 'twoD', log)
  const rot = makeProp('Rotation', 'ADBE Rotate Z', 0, 'oneD', log)
  const op = makeProp('Opacity', 'ADBE Opacity', o.opacity === undefined ? 100 : o.opacity, 'oneD', log)
  const anchor = makeProp('Anchor Point', 'ADBE Anchor Point', [0, 0], 'spatial2', log)
  const tg = group('ADBE Transform Group', [anchor, pos, scale, rot, op])
  const L = { index, name: o.name || 'Layer ' + index, inPoint: o.inPoint || 0, outPoint: o.outPoint === undefined ? 5 : o.outPoint,
    pos, scale, rot, op, anchor, tg }
  tg.layerRef = L
  L.property = n => n === 'ADBE Transform Group' ? tg : null
  Object.defineProperty(L, 'numProperties', { get() { return 1 } })
  L.sourceRectAtTime = () => ({ left: 0, top: 0, width: 200, height: 100 })
  return L
}

function build(o = {}) {
  const log = []
  const n = o.layers || 1
  const layers = Array.from({ length: n }, (_, i) => makeLayer(i + 1, Object.assign({ log }, o.layer && o.layer(i))))
  const comp = { frameDuration: 1 / (o.fps || 25), time: o.time || 0, width: 1920, height: 1080, duration: 10, selectedProperties: [], layers: {} }
  comp.layer = i => layers[i - 1]
  comp.layers.addSolid = () => { const l = makeLayer(layers.length + 1, { log }); layers.push(l); return l }
  const ctx = { KeyframeInterpolationType: KIT, PropertyType, KeyframeEase, JSON, Math, Object, Array, String, Number, Error, isNaN, parseFloat }
  ctx.undoDepth = 0
  vm.runInNewContext(`
    var app = {};
    function _aeOk(d) { return JSON.stringify({ success: true, data: d === undefined ? null : d }); }
    function _aeErr(m) { return JSON.stringify({ success: false, error: String(m) }); }
    function _aeTry(f, fb) { try { var v = f(); return (v === undefined || v === null) ? fb : v; } catch (e) { return fb; } }
    function _aeGroup(label, fn) { __groups.push(label); try { return fn(); } finally { __ended++; } }
    function _aeComp() { return __comp; }
  `, Object.assign(ctx, { __groups: [], __ended: 0, __comp: comp }))
  vm.runInNewContext(src, ctx)
  const call = (fn, spec) => { const r = JSON.parse(ctx[fn](typeof spec === 'string' ? spec : JSON.stringify(spec))); return r }
  return { ctx, comp, layers, log, call, groups: ctx.__groups }
}
const SC = ['ADBE Transform Group', 'ADBE Scale']
const POS = ['ADBE Transform Group', 'ADBE Position']
const OP = ['ADBE Transform Group', 'ADBE Opacity']
const ROT = ['ADBE Transform Group', 'ADBE Rotate Z']
// sides exactly as ae/easing.py produces them
const SNAPPY = { out: { influence: 20, ratio: 0 }, in: { influence: 100, ratio: 0 } }
const EXPO = { out: { influence: 16, ratio: 6.25 }, in: { influence: 70, ratio: 0 } }
const EASY = { influence: 33.33, ratio: 0 }

// ---- the fake itself: wrong ease length and setValue on keyed are rejected
{
  const h = build()
  const sc = h.layers[0].scale
  sc.addKeys([[0, [0, 0]], [1, [100, 100]]])
  assert.throws(() => sc.setValue([5, 5]), /keyframes/)
  sc.setInterpolationTypeAtKey(1, KIT.BEZIER, KIT.BEZIER)
  assert.throws(() => sc.setTemporalEaseAtKey(1, [new KeyframeEase(0, 33)], [new KeyframeEase(0, 33)]), /2 element/)
  assert.throws(() => new KeyframeEase(0, 0), /out of range/)
  assert.throws(() => h.layers[0].pos.setTemporalEaseAtKey(1, [], []), /./)
}

// ---- aeEaseKeys: snappy on scale (2D, 2-element arrays), BEZIER set before ease
{
  const h = build()
  const L = h.layers[0]
  L.scale.addKeys([[0, [0, 0]], [0.5, [100, 100]]])
  const r = h.call('aeEaseKeys', { targets: [{ layer: 1, path: SC }], interp: 'bezier', out: SNAPPY.out, in: SNAPPY.in })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(r.data.changed, 2)
  assert.equal(r.data.verified, true)
  const k1 = L.scale.keys[0], k2 = L.scale.keys[1]
  assert.equal(k1.outI, KIT.BEZIER); assert.equal(k2.inI, KIT.BEZIER)
  assert.equal(k1.outE.length, 2); assert.equal(k2.inE.length, 2)
  near(k1.outE[0].influence, 20); near(k1.outE[0].speed, 0)
  near(k2.inE[0].influence, 100); near(k2.inE[0].speed, 0)
  // BEZIER came before the ease call, per key
  const iInterp = h.log.findIndex(e => e[0] === 'interp'), iEase = h.log.findIndex(e => e[0] === 'ease')
  assert.ok(iInterp >= 0 && iEase > iInterp)
  // one undo group
  assert.equal(h.groups.length, 1)
  // every selected key gets both sides, like Easy Ease does
  assert.equal(k1.inI, KIT.BEZIER); near(k1.inE[1].influence, 100); near(k2.outE[0].influence, 20)
  // readback is in the result
  assert.equal(r.data.props[0].keys[0].outInterp, 'bezier')
}

// ---- aeEaseKeys: speed = ratio * average, 1D
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 0], [1, 100]])
  const r = h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EXPO.out, in: EXPO.in })
  assert.equal(r.success, true, JSON.stringify(r))
  near(L.op.keys[0].outE[0].speed, 625, 0.5)           // 6.25 * (100 / 1 s)
  near(L.op.keys[0].outE[0].influence, 16)
  near(L.op.keys[1].inE[0].influence, 70)
  near(L.op.keys[1].inE[0].speed, 0)
}

// ---- spatial position: ONE element, speed along the path
{
  const h = build()
  const L = h.layers[0]
  L.pos.addKeys([[0, [0, 0]], [1, [300, 400]]])
  const r = h.call('aeEaseKeys', { targets: [{ layer: 1, path: POS }], out: EXPO.out, in: EXPO.in })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(L.pos.keys[0].outE.length, 1)
  near(L.pos.keys[0].outE[0].speed, 6.25 * 500, 0.5)    // path length 500 in 1 s
  assert.deepEqual(h.log.filter(e => e[0] === 'ease').map(e => e[3]), [1, 1])
  assert.equal(r.data.verified, true)
}

// ---- negative change keeps the sign; zero change gives speed 0
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 100], [2, 0]])
  h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EXPO.out, in: EXPO.in })
  near(L.op.keys[0].outE[0].speed, 6.25 * -50, 0.5)
  const h2 = build(); const L2 = h2.layers[0]
  L2.op.addKeys([[0, 50], [2, 50]])
  h2.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EXPO.out, in: EXPO.in })
  assert.equal(L2.op.keys[0].outE[0].speed, 0)
}

// ---- selected keys only; with none selected on explicit targets it is all of them
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 0], [1, 100], [2, 50]])
  L.op.selectedKeys = [2]
  const r = h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EASY, in: EASY })
  assert.equal(r.data.changed, 1)
  assert.equal(L.op.keys[1].inI, KIT.BEZIER); assert.equal(L.op.keys[0].inI, KIT.LINEAR)
  near(L.op.keys[1].inE[0].influence, 33.33); near(L.op.keys[1].outE[0].influence, 33.33)
  L.op.selectedKeys = []
  assert.equal(h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EASY, in: EASY }).data.changed, 3)
}

// ---- no targets: comp.selectedProperties, else a plain error
{
  const h = build()
  const L = h.layers[0]
  assert.equal(h.call('aeEaseKeys', { out: EASY, in: EASY }).success, false)
  L.op.addKeys([[0, 0], [1, 100]])
  L.op.selectedKeys = [1, 2]
  h.comp.selectedProperties = [L.op]
  const r = h.call('aeEaseKeys', { out: EASY, in: EASY })
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.changed, 2)
  assert.equal(r.data.props[0].layer, 1)
}

// ---- ease in only: the out side of the key is left alone
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 0], [1, 100]])
  L.op.keys[1].outI = KIT.HOLD
  h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], in: EASY, out: null })
  assert.equal(L.op.keys[1].inI, KIT.BEZIER); assert.equal(L.op.keys[1].outI, KIT.HOLD)
}

// ---- linear and hold
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 0], [1, 100]])
  h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EASY, in: EASY })
  assert.equal(h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], interp: 'linear' }).data.verified, true)
  assert.deepEqual(L.op.keys.map(k => [k.inI, k.outI]), [[6612, 6612], [6612, 6612]])
  h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], interp: 'hold' })
  assert.deepEqual(L.op.keys.map(k => [k.inI, k.outI]), [[6614, 6614], [6614, 6614]])
}

// ---- roving off + continuous flag
{
  const h = build()
  const L = h.layers[0]
  L.pos.addKeys([[0, [0, 0]], [1, [50, 50]], [2, [100, 0]]])
  L.pos.keys[1].rove = true
  h.call('aeEaseKeys', { targets: [{ layer: 1, path: POS }], out: EASY, in: EASY, continuous: true })
  assert.equal(L.pos.keys[1].rove, false)
  assert.equal(L.pos.keys[1].cont, true)
}

// ---- aeAnimate: scale 0 -> 100 on an UNKEYED property, snappy, never setValue
{
  const h = build()
  const L = h.layers[0]
  const r = h.call('aeAnimate', { targets: [{ layer: 1, path: SC }], from: 0, to: 100, duration: 0.5, at: 'in',
    keys: [{ frac: 0, v: 0, in: null, out: SNAPPY.out }, { frac: 1, v: 1, in: SNAPPY.in, out: null }] })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(L.scale.stats.setValue, 0)
  assert.equal(L.scale.stats.setValueAtTime, 2)
  assert.equal(L.scale.keys.length, 2)
  deq(L.scale.keys[0].v, [0, 0]); deq(L.scale.keys[1].v, [100, 100])
  near(L.scale.keys[1].t, 0.52, 1e-6)                   // 0.5 s at 25 fps is 12.5 frames: rounds to 13
  near(L.scale.keys[0].outE[1].influence, 20)
  near(L.scale.keys[1].inE[0].influence, 100)
  assert.equal(r.data.verified, true)
  assert.equal(h.groups.length, 1)
}

// ---- only "to" on an unkeyed property: A is the current value
{
  const h = build({ layer: () => ({ opacity: 80 }) })
  const L = h.layers[0]
  const r = h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], to: 0, duration: 0.4, at: 'in' })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(L.op.keys[0].v, 80); assert.equal(L.op.keys[1].v, 0)
  near(L.op.keys[1].t - L.op.keys[0].t, 0.4, 1e-6)
}

// ---- keyed property: A = value AT t0 (not the stored value), keys inside the span are replaced, never setValue
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 0], [1, 100], [2, 40], [3, 10]])
  const r = h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], to: 0, duration: 1, at: 1.0 })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(L.op.stats.setValue, 0)
  assert.equal(r.data.props[0].removed, 0)                // nothing strictly between 1.0 and 2.0
  assert.equal(L.op.keys.find(k => eq(k.t, 1)).v, 100)    // value at t0 = 100
  assert.equal(L.op.keys.find(k => eq(k.t, 2)).v, 0)
  const h2 = build()
  h2.layers[0].op.addKeys([[0, 0], [1, 100], [2, 40], [3, 10]])
  const r2 = h2.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 100, to: 0, duration: 2, at: 0.52 })
  assert.equal(r2.data.props[0].removed, 2)               // keys at 1 and 2 were inside (0.52, 2.52)
  assert.equal(h2.layers[0].op.stats.setValue, 0)
}

// ---- relative values: by (move up 200 px), mul (double), orig fallback (fade in)
{
  const h = build({ layer: () => ({ pos: [500, 500], scale: [50, 50], opacity: 100 }) })
  const L = h.layers[0]
  h.call('aeAnimate', { targets: [{ layer: 1, path: POS }], to: { by: [0, -200] }, duration: 0.8, at: 'in' })
  deq(L.pos.keys[0].v, [500, 500]); deq(L.pos.keys[1].v, [500, 300])
  h.call('aeAnimate', { targets: [{ layer: 1, path: SC }], to: { mul: 2 }, duration: 0.8, at: 'in' })
  deq(L.scale.keys[1].v, [100, 100])
  h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 0, to: { orig: 100 }, duration: 0.4, at: 'in' })
  assert.equal(L.op.keys[0].v, 0); assert.equal(L.op.keys[1].v, 100)
  const h2 = build({ layer: () => ({ opacity: 0 }) })       // already invisible: fade in goes to the fallback
  h2.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 0, to: { orig: 100 }, duration: 0.4, at: 'in' })
  assert.equal(h2.layers[0].op.keys[1].v, 100)
}

// ---- slide in from the left (offscreen), only "from" given: B = where it sits
{
  const h = build({ layer: () => ({ pos: [960, 540] }) })
  const L = h.layers[0]
  h.call('aeAnimate', { targets: [{ layer: 1, path: POS }], from: { offscreen: 'left' }, duration: 1, at: 'in' })
  assert.equal(L.pos.keys[0].v[0], -200)                   // rect right edge at 200, anchor 0, scale 100
  assert.equal(L.pos.keys[0].v[1], 540)
  deq(L.pos.keys[1].v, [960, 540])
}

// ---- rotate 360 over 2 seconds
{
  const h = build()
  const L = h.layers[0]
  h.call('aeAnimate', { targets: [{ layer: 1, path: ROT }], to: { by: 360 }, duration: 2, at: 'in' })
  assert.equal(L.rot.keys[1].v, 360); near(L.rot.keys[1].t, 2, 1e-6)
}

// ---- times: playhead, align end ("fade out at the end"), auto, frame snapping, stagger
{
  const h = build({ time: 1.234, layer: () => ({ inPoint: 0, outPoint: 5 }) })
  const L = h.layers[0]
  h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 100, to: 0, duration: 0.5, at: 'playhead' })
  near(L.op.keys[0].t, 1.24, 1e-6)                          // 1.234 snapped to the 25 fps grid
  const h2 = build()
  h2.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 100, to: 0, duration: 1, at: 'out', align: 'end' })
  near(h2.layers[0].op.keys[1].t, 4.96, 1e-6)               // last visible frame, not the exclusive out point
  near(h2.layers[0].op.keys[0].t, 3.96, 1e-6)
  const h3 = build({ time: 7 })                             // playhead outside the layer: use its in point
  h3.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 0, to: 100, duration: 1 })
  near(h3.layers[0].op.keys[0].t, 0, 1e-6)
  const h4 = build({ time: 2 })
  h4.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 0, to: 100, duration: 1 })
  near(h4.layers[0].op.keys[0].t, 2, 1e-6)
}
{
  const h = build({ layers: 3 })
  const r = h.call('aeAnimate', { targets: [1, 2, 3].map(l => ({ layer: l, path: OP })), from: 0, to: 100, duration: 0.4, at: 'in', stagger: 0.12 })
  assert.equal(r.success, true)
  const starts = h.layers.map(L => L.op.keys[0].t)
  near(starts[0], 0, 1e-6); near(starts[1], 0.12, 1e-6); near(starts[2], 0.24, 1e-6)
}

// ---- overshoot: a generated 3rd key past B, every key easy-eased (speed 0 at the peak)
{
  const h = build()
  const L = h.layers[0]
  const E = { influence: 33.33, ratio: 0 }
  const r = h.call('aeAnimate', { targets: [{ layer: 1, path: SC }], from: 0, to: 100, duration: 1, at: 'in',
    keys: [{ frac: 0, v: 0, in: null, out: E }, { frac: 0.6, v: 1.1, in: E, out: E }, { frac: 1, v: 1, in: E, out: null }] })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(L.scale.keys.length, 3)
  near(L.scale.keys[1].t, 0.6, 1e-6)
  deq(L.scale.keys[1].v.map(x => Math.round(x * 1000) / 1000), [110, 110])
  deq(L.scale.keys[2].v, [100, 100])
  assert.equal(L.scale.keys[1].inE[0].speed, 0); assert.equal(L.scale.keys[1].outE[1].speed, 0)
  near(L.scale.keys[1].inE[0].influence, 33.33)
  assert.equal(r.data.verified, true)
  assert.equal(L.scale.stats.setValue, 0)
}

// ---- hold/linear A to B
{
  const h = build()
  h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], from: 0, to: 100, duration: 1, at: 'in', interp: 'hold' })
  assert.deepEqual(h.layers[0].op.keys.map(k => k.outI), [6614, 6614])
}

// ---- errors: no from/to, no duration, bad layer, separated dimensions
{
  const h = build()
  assert.equal(h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], duration: 1 }).success, false)
  assert.equal(h.call('aeAnimate', { targets: [{ layer: 1, path: OP }], to: 0 }).success, false)
  const bad = h.call('aeAnimate', { targets: [{ layer: 9, path: OP }], to: 0, duration: 1 })
  assert.equal(bad.success, false); assert.match(bad.error, /no layer 9/)
  h.layers[0].pos.dimensionsSeparated = true
  const sep = h.call('aeAnimate', { targets: [{ layer: 1, path: POS }], to: { by: [10, 0] }, duration: 1 })
  assert.equal(sep.success, false); assert.match(sep.error, /separated/)
  // one layer fails, the other still animates, and it is reported
  const h2 = build({ layers: 2 })
  const r = h2.call('aeAnimate', { targets: [{ layer: 1, path: OP }, { layer: 5, path: OP }], to: 0, duration: 1 })
  assert.equal(r.success, true); assert.equal(r.data.failed.length, 1); assert.equal(r.data.verified, false)
}

// ---- spec passed as an object / {specJson}
{
  const h = build()
  assert.equal(JSON.parse(h.ctx.aeAnimate({ targets: [{ layer: 1, path: OP }], from: 0, to: 100, duration: 1, at: 'in' })).success, true)
  const h2 = build()
  assert.equal(JSON.parse(h2.ctx.aeAnimate({ specJson: JSON.stringify({ targets: [{ layer: 1, path: OP }], from: 0, to: 100, duration: 1, at: 'in' }) })).success, true)
}

// ---- shift / scale / reverse / delete keep value, interpolation and ease
{
  const h = build()
  const L = h.layers[0]
  L.op.addKeys([[0, 0], [1, 100], [2, 40], [3, 10]])
  h.call('aeEaseKeys', { targets: [{ layer: 1, path: OP }], out: EXPO.out, in: EXPO.in })
  const t = () => L.op.keys.map(k => +k.t.toFixed(3))
  const sel = ks => { L.op.selectedKeys = ks }
  const T = { targets: [{ layer: 1, path: OP }] }
  const inf0 = L.op.keys[0].outE[0].influence
  sel([1, 2])
  let r = h.call('aeKeysShift', Object.assign({ seconds: 0.5 }, T))
  assert.equal(r.success, true, JSON.stringify(r))
  assert.deepEqual(t(), [0.52, 1.52, 2, 3])                          // frame snapped (0.5 -> 13 frames at 25 fps)
  assert.deepEqual(L.op.keys.map(k => k.v), [0, 100, 40, 10])
  near(L.op.keys[0].outE[0].influence, inf0)
  assert.equal(L.op.keys[0].outI, KIT.BEZIER)
  const sp = L.op.keys[0].outE[0].speed
  assert.ok(sp !== 0)
  // frames
  sel([1, 2]); h.call('aeKeysShift', Object.assign({ frames: -13 }, T))
  assert.deepEqual(t(), [0, 1, 2, 3])
  // stretch the selected keys to 4 s (keys 1..3 at 1, 2, 3 -> 1, 3, 5)
  sel([2, 3, 4]); r = h.call('aeKeysScale', Object.assign({ duration: 4 }, T))
  assert.equal(r.success, true, JSON.stringify(r))
  assert.deepEqual(t(), [0, 1, 3, 5])
  sel([2, 3, 4]); h.call('aeKeysScale', Object.assign({ factor: 0.5 }, T))
  assert.deepEqual(t(), [0, 1, 2, 3])
  // scale needs 2 keys
  sel([2]); assert.equal(h.call('aeKeysScale', Object.assign({ factor: 2 }, T)).success, false)
  // reverse keys 1..2: times swap, sides swap, bezier speed negated
  const before = L.op.keys.slice(0, 2).map(k => ({ v: k.v, inE: k.inE[0].influence, outE: k.outE[0].influence, outS: k.outE[0].speed }))
  sel([1, 2]); r = h.call('aeKeysReverse', Object.assign({}, T))
  assert.equal(r.success, true, JSON.stringify(r))
  assert.deepEqual(t(), [0, 1, 2, 3])
  assert.deepEqual(L.op.keys.slice(0, 2).map(k => k.v), [100, 0])      // values swapped between the two times
  near(L.op.keys[1].inE[0].influence, before[1].outE === undefined ? 0 : before[0].outE)   // old out side of key at t=0 is now the in side at t=1
  near(L.op.keys[1].inE[0].speed, -before[0].outS, 0.01)
  // delete: high to low, only selected; nothing selected is an error, not "delete all"
  sel([2, 3]); r = h.call('aeKeysDelete', Object.assign({}, T))
  assert.equal(r.data.deleted, 2); assert.equal(L.op.keys.length, 2)
  assert.deepEqual(t(), [0, 3])
  sel([]); assert.equal(h.call('aeKeysDelete', Object.assign({ keys: undefined }, T)).success, true)   // explicit target + nothing selected = that property's keys
}
{
  const h = build()
  h.layers[0].op.addKeys([[0, 0], [1, 100]])
  h.comp.selectedProperties = [h.layers[0].op]
  assert.equal(h.call('aeKeysDelete', {}).success, false)               // selection-driven delete with no selected keys: refuse
  assert.equal(h.layers[0].op.keys.length, 2)
}

// ---- aeKeysRead and the smoke solid
{
  const h = build()
  h.layers[0].op.addKeys([[0, 0], [1, 100]])
  const r = h.call('aeKeysRead', { targets: [{ layer: 1, path: OP }] })
  assert.equal(r.success, true); assert.equal(r.data.props[0].keys.length, 2)
  assert.equal(r.data.props[0].keys[1].value, 100)
  const s = JSON.parse(h.ctx.aeAnSmokeSolid())
  assert.equal(s.success, true); assert.equal(s.data.layer, 2)
}

// ---- reverse also swaps spatial tangents and keeps position ease length 1
{
  const h = build()
  const L = h.layers[0]
  L.pos.addKeys([[0, [0, 0]], [1, [100, 0]]])
  L.pos.keys[0].outT = [10, 0]; L.pos.keys[1].inT = [-20, 0]
  L.pos.selectedKeys = [1, 2]
  const r = h.call('aeKeysReverse', { targets: [{ layer: 1, path: POS }] })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(L.pos.keys[0].outE.length, 1)
  deq(L.pos.keys[0].v, [100, 0]); deq(L.pos.keys[1].v, [0, 0])
}
console.log('ae_animate ok')
