// effects.jsx (with the real 00_core.jsx) against a fake Effect Parade that behaves like the documented one:
// addProperty / remove / moveTo invalidate EVERY earlier reference (they throw "Object is invalid"), and the reference
// addProperty returns only answers propertyIndex. A host that kept a reference across an add would fail here.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const hostDir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const coreSrc = fs.readFileSync(path.join(hostDir, '00_core.jsx'), 'utf8')
const fxSrc = fs.readFileSync(path.join(hostDir, 'effects.jsx'), 'utf8')

const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }
const PropertyValueType = { NO_VALUE: 6612, ThreeD_SPATIAL: 6613, ThreeD: 6614, TwoD_SPATIAL: 6615, TwoD: 6616, OneD: 6417, COLOR: 6418, CUSTOM_VALUE: 6419, LAYER_INDEX: 6421, MASK_INDEX: 6422 }
class CompItem {}
class AVLayer {}

// [display name, matchName, value type, default value]
const TEMPLATES = {
  'ADBE Gaussian Blur 2': ['Gaussian Blur', [['Blurriness', 'ADBE Gaussian Blur 2-0001', 'OneD', 0], ['Blur Dimensions', 'ADBE Gaussian Blur 2-0002', 'OneD', 1], ['Repeat Edge Pixels', 'ADBE Gaussian Blur 2-0003', 'OneD', 0]]],
  'ADBE Glo2': ['Glow', [['Glow Based On', 'ADBE Glo2-0001', 'OneD', 1], ['Glow Threshold', 'ADBE Glo2-0002', 'OneD', 60], ['Glow Radius', 'ADBE Glo2-0003', 'OneD', 10], ['Glow Intensity', 'ADBE Glo2-0004', 'OneD', 1], ['Color A', 'ADBE Glo2-0012', 'COLOR', [1, 1, 1, 1]]]],
  'ADBE Tint': ['Tint', [['Map Black To', 'ADBE Tint-0001', 'COLOR', [0, 0, 0, 1]], ['Map White To', 'ADBE Tint-0002', 'COLOR', [1, 1, 1, 1]], ['Amount to Tint', 'ADBE Tint-0003', 'OneD', 100]]],
  'ADBE CurvesCustom': ['Curves', [['Channel', 'ADBE CurvesCustom-0001', 'OneD', 1], ['Curve', 'ADBE CurvesCustom-0002', 'CUSTOM_VALUE', null]]],
  'Keylight 906': ['Keylight (1.2)', [['Screen Colour', 'Keylight 906-0002', 'COLOR', [0, 1, 0, 1]], ['View', 'Keylight 906-0001', 'OneD', 1]]]
}

function makeApp(opts = {}) {
  const log = { begin: 0, end: 0, depth: 0, maxDepth: 0 }
  const installed = opts.installed || Object.keys(TEMPLATES)
  function leaf(def) {
    const [name, matchName, vt, value] = def
    const p = { name, matchName, propertyType: PropertyType.PROPERTY, propertyValueType: PropertyValueType[vt], value, keys: [], hasMin: false, hasMax: false, unitsText: '',
      canSetExpression: true, expressionEnabled: false, expression: '', expressionError: '' }
    Object.defineProperty(p, 'numKeys', { get() { return p.keys.length } })
    p.setValue = v => { if (p.keys.length) throw new Error('setValue on a keyed property'); p.value = v }
    p.setValueAtTime = (t, v) => { const k = p.keys.find(x => x.time === t); if (k) k.value = v; else { p.keys.push({ time: t, value: v }); p.keys.sort((a, b) => a.time - b.time) } }
    p.valueAtTime = t => { let r = p.keys[0].value; for (const k of p.keys) if (k.time <= t) r = k.value; return r }
    p.keyTime = i => p.keys[i - 1].time
    p.keyValue = i => p.keys[i - 1].value
    return p
  }
  const comp = new CompItem()
  const st = { epoch: 0 }
  function guard(o, epoch) {
    return new Proxy(o, { get(t, k) { if (st.epoch !== epoch && k !== 'then') throw new Error('Object is invalid'); const v = Reflect.get(t, k, t); return typeof v === 'function' ? v.bind(t) : v },
      set(t, k, v) { if (st.epoch !== epoch) throw new Error('Object is invalid'); if (k === 'name' && v === 'BOOM') throw new Error('boom'); t[k] = v; return true } })
  }
  function makeLayer(index, name, extra = {}) {
    const list = []
    const layer = Object.assign(new AVLayer(), { index, name, locked: false }, extra)
    const parade = { list, name: 'Effects', matchName: 'ADBE Effect Parade', propertyType: PropertyType.INDEXED_GROUP }
    Object.defineProperty(parade, 'numProperties', { get() { return list.length } })
    function mkEffect(matchName) {
      const [label, params] = TEMPLATES[matchName]
      const fx = { name: label, matchName, enabled: true, propertyType: PropertyType.NAMED_GROUP, children: params.map(leaf) }
      Object.defineProperty(fx, 'numProperties', { get() { return fx.children.length } })
      Object.defineProperty(fx, 'propertyIndex', { get() { return list.indexOf(fx) + 1 } })
      fx.property = x => { const c = typeof x === 'number' ? fx.children[x - 1] : fx.children.find(k => k.matchName === x); return c ? guard(c, st.epoch) : null }
      fx.remove = () => { list.splice(list.indexOf(fx), 1); st.epoch++ }
      fx.moveTo = n => { list.splice(list.indexOf(fx), 1); list.splice(n - 1, 0, fx); st.epoch++ }
      return fx
    }
    parade.canAddProperty = mn => installed.includes(mn) && !layer.noEffects
    parade.addProperty = mn => {
      if (!parade.canAddProperty(mn)) throw new Error('Unable to add property')
      const fx = mkEffect(mn); list.push(fx); st.epoch++
      const idx = list.length
      return new Proxy({}, { get(_, k) { if (k === 'propertyIndex' && !opts.deadHandle) return idx; throw new Error('Object is invalid') } })
    }
    parade.property = x => { const fx = typeof x === 'number' ? list[x - 1] : list.find(k => k.matchName === x); return fx ? guard(fx, st.epoch) : null }
    layer.parade = parade
    layer.property = mn => (mn === 'ADBE Effect Parade' && !layer.noEffects) ? guard(parade, st.epoch) : null
    layer.remove = () => {}
    return layer
  }
  const layers = (opts.layers || ['Title', 'BG', 'Logo']).map((n, i) => makeLayer(i + 1, n))
  Object.assign(comp, { name: 'Main', id: 1, time: 1, numLayers: layers.length, layers, selectedLayers: opts.selected === undefined ? [layers[0]] : opts.selected.map(i => layers[i - 1]) })
  comp.layer = i => { if (!layers[i - 1]) throw new Error('Layer index out of range'); return layers[i - 1] }
  const effects = installed.map(m => ({ displayName: TEMPLATES[m] ? TEMPLATES[m][0] : m, matchName: m, category: 'Test' }))
  const items = Object.assign([null], {})
  items.addComp = name => {
    if (name === 'Nimbus Smoke') {                     // the scratch comp the smoke script uses: a real CompItem with solids
      const sc = Object.assign(new CompItem(), { name, id: 9, time: 0, selectedLayers: [], openInViewer() { app.project.activeItem = sc } })
      sc.layers = Object.assign([], { addSolid: (color, lname) => { const l = makeLayer(1, lname); sc.layers.unshift(l); sc.layers.forEach((x, i) => { x.index = i + 1 }); l.remove = () => { sc.layers.splice(sc.layers.indexOf(l), 1); sc.layers.forEach((x, i) => { x.index = i + 1 }) }; return l } })
      Object.defineProperty(sc, 'numLayers', { get() { return sc.layers.length } })
      sc.layer = i => sc.layers[i - 1]
      items.push(sc); items.length = items.length; return sc
    }
    const pc = { name, remove() {}, layers: { addShape: () => makeLayer(1, 'Shape') } }; return pc
  }
  const app = { version: '26.0x31', project: { activeItem: comp, file: null, items }, effects,
    beginUndoGroup() { log.begin++; log.depth++; log.maxDepth = Math.max(log.maxDepth, log.depth) }, endUndoGroup() { log.end++; log.depth-- },
    beginSuppressDialogs() {}, endSuppressDialogs() {} }
  return { app, comp, layers, log, st, makeLayer }
}

function load(o) {
  const ctx = { app: o.app, CompItem, AVLayer, PropertyType, PropertyValueType, $: { os: 'Windows' } }
  vm.runInNewContext(coreSrc + '\n' + fxSrc, ctx)
  const call = (fn, spec) => JSON.parse(ctx.aeDispatch(fn, JSON.stringify({ specJson: JSON.stringify(spec || {}) })))
  const raw = (fn, args) => JSON.parse(ctx.aeDispatch(fn, JSON.stringify(args || {})))      // plain named arguments, as the smoke script sends them
  return { ctx, call, raw }
}
const fresh = (opts) => { const o = makeApp(opts); return Object.assign(o, load(o)) }
const names = layer => layer.parade.list.map(f => f.name)

function runTests() {
// ---- 1. two effects on a layer, params set on the right ones after the parade rebuilt (re-fetch proves itself)
{
  const o = fresh()
  // sanity of the fake: a reference kept across an add is dead, and so is the handle addProperty returns
  const P = () => o.layers[1].property('ADBE Effect Parade')
  const handle = P().addProperty('ADBE Tint'); const held = P().property(1); const oldParade = P()
  P().addProperty('ADBE Glo2')
  assert.throws(() => held.name, /invalid/); assert.throws(() => handle.name, /invalid/); assert.throws(() => oldParade.numProperties, /invalid/); assert.equal(handle.propertyIndex, 1)
  const r = o.call('aeEffectApply', { layer: 1, effects: [
    { matchName: 'ADBE Gaussian Blur 2', params: [{ alias: 'blurriness', matchName: 'ADBE Gaussian Blur 2-0001', value: 20 }] },
    { matchName: 'ADBE Glo2', params: [{ alias: 'intensity', matchName: 'ADBE Glo2-0004', value: 2.5 }, { alias: 'color_a', matchName: 'ADBE Glo2-0012', value: [1, 0.5, 0] }] }] })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.deepEqual(names(o.layers[0]), ['Gaussian Blur', 'Glow'])
  const rows = r.data.layers
  assert.equal(rows.length, 2); assert.equal(rows[0].effect, 1); assert.equal(rows[1].effect, 2)
  assert.equal(rows[0].failed.length, 0); assert.equal(rows[1].failed.length, 0, JSON.stringify(rows[1]))
  assert.equal(rows[0].set[0].value, 20); assert.equal(rows[0].set[0].verified, true)
  assert.equal(rows[1].set[0].value, 2.5)
  assert.deepEqual(rows[1].set[1].value, [1, 0.5, 0, 1])               // colour got its alpha
  assert.equal(o.layers[0].parade.list[1].children[3].value, 2.5)      // really on the Glow, not the Blur
  assert.equal(o.layers[0].parade.list[0].children[0].value, 20)
  assert.equal(r.data.applied, 2)
  assert.equal(o.log.begin, 1); assert.equal(o.log.end, 1)
}

// ---- 1b. the handle addProperty returns is dead even for propertyIndex: the effect is still found, by matchName
{
  const o = fresh({ deadHandle: true })
  const r = o.call('aeEffectApply', { layer: 1, effects: [{ matchName: 'ADBE Tint' }, { matchName: 'ADBE Glo2', params: [{ matchName: 'ADBE Glo2-0004', value: 3 }] }] })
  assert.equal(r.success, true, JSON.stringify(r))
  assert.deepEqual(names(o.layers[0]), ['Tint', 'Glow']); assert.equal(r.data.layers[1].effect, 2); assert.equal(o.layers[0].parade.list[1].children[3].value, 3)
}

// ---- 2. one undo group per call, closed also when something throws
{
  const o = fresh()
  const b0 = o.log.begin
  const r = o.call('aeEffectApply', { layer: 1, effect: { matchName: 'ADBE Tint', name: 'BOOM' } })
  assert.equal(r.data.layers[0].error, 'boom')
  assert.equal(o.log.begin - b0, 1); assert.equal(o.log.end, o.log.begin); assert.equal(o.log.depth, 0)
  o.call('aeEffectApply', { layers: [1, 2, 3], effect: { matchName: 'ADBE Tint' } })
  assert.equal(o.log.begin - b0, 2, 'three layers, one group'); assert.equal(o.log.maxDepth, 1)
}

// ---- 3. canAddProperty false path: not installed / layer cannot take effects / locked
{
  const o = fresh()
  const r = o.call('aeEffectApply', { layers: [1, 2], effect: { matchName: 'ADBE Not Installed' } })
  assert.equal(r.success, true)
  for (const row of r.data.layers) assert.match(row.error, /cannot add "ADBE Not Installed"/)
  assert.equal(r.data.applied, 0); assert.deepEqual(names(o.layers[0]), [])
  o.layers[1].noEffects = true; o.layers[2].locked = true
  const r2 = o.call('aeEffectApply', { layers: [2, 3, 1], effect: { matchName: 'ADBE Tint' } })
  assert.match(r2.data.layers[0].error, /cannot take effects/); assert.match(r2.data.layers[1].error, /locked/)
  assert.equal(r2.data.layers[2].effect, 1); assert.equal(r2.data.applied, 1)
}

// ---- 4. selection default, names, bad layers
{
  const o = fresh({ selected: [2, 3] })
  const r = o.call('aeEffectApply', { effect: { matchName: 'ADBE Tint' } })
  assert.deepEqual(r.data.layers.map(x => x.layer), [2, 3])
  const r2 = o.call('aeEffectApply', { layer: 'logo', effect: { matchName: 'ADBE Glo2' } })
  assert.equal(r2.data.layers[0].layer, 3)
  const none = fresh({ selected: [] })
  assert.match(none.call('aeEffectApply', { effect: { matchName: 'ADBE Tint' } }).error, /select a layer first/)
  assert.match(o.call('aeEffectApply', { layer: 9, effect: { matchName: 'ADBE Tint' } }).error, /no layer 9|out of range/)
  assert.match(o.call('aeEffectApply', { layer: 1 }).error, /no effect given/)
}

// ---- 5. parameter by matchName, then by display name (resolved is reported), then failure
{
  const o = fresh()
  const r = o.call('aeEffectApply', { layer: 1, effect: { matchName: 'ADBE Glo2', params: [
    { alias: 'radius', matchName: 'ADBE Glo2-0099', name: 'Glow Radius', value: 33 },       // wrong matchName, right display name
    { alias: 'radius2', matchName: null, name: 'radius', value: 34 },                          // loose: prefix of nothing, contains "radius"
    { alias: 'nothing', matchName: null, name: 'Zzz', value: 1 }] } })
  const row = r.data.layers[0]
  assert.equal(row.set.length, 2); assert.equal(row.set[0].matchName, 'ADBE Glo2-0003'); assert.equal(row.set[0].resolved, true)
  assert.equal(row.failed.length, 1); assert.match(row.failed[0].error, /no parameter nothing/)
  assert.deepEqual(r.data.resolved.map(x => [x.effect, x.alias, x.matchName]), [['ADBE Glo2', 'radius', 'ADBE Glo2-0003'], ['ADBE Glo2', 'radius2', 'ADBE Glo2-0003']])
  assert.equal(o.layers[0].parade.list[0].children[2].value, 34)
}

// ---- 6. keyed properties: setValueAtTime, never setValue; keys spec; mul/add; expression
{
  const o = fresh()
  o.call('aeEffectApply', { layer: 1, effect: { matchName: 'ADBE Glo2', params: [
    { alias: 'intensity', matchName: 'ADBE Glo2-0004', keys: [{ time: 0, value: 0 }, { time: 2, value: 4 }] }] } })
  const intensity = o.layers[0].parade.list[0].children[3]
  assert.equal(intensity.keys.length, 2)
  const r = o.call('aeEffectSet', { layer: 1, effect: 'Glow', params: [{ alias: 'intensity', matchName: 'ADBE Glo2-0004', value: 3 }] })   // comp.time is 1
  assert.equal(r.success, true, JSON.stringify(r))
  assert.equal(r.data.layers[0].effects[0].failed.length, 0, 'setValue on a keyed property would have thrown')
  assert.equal(intensity.keys.length, 3); assert.equal(intensity.keys[1].time, 1); assert.equal(intensity.keys[1].value, 3)
  const m = o.call('aeEffectSet', { layer: 1, effect: 'Glow', params: [{ alias: 'radius', matchName: 'ADBE Glo2-0003', op: 'mul', value: 1.5 }] })
  assert.equal(m.data.layers[0].effects[0].set[0].value, 15)
  const a = o.call('aeEffectSet', { layer: 1, effect: 'Glow', params: [{ alias: 'radius', matchName: 'ADBE Glo2-0003', op: 'add', value: -5 }] })
  assert.equal(a.data.layers[0].effects[0].set[0].value, 10)
  const x = o.call('aeEffectSet', { layer: 1, effect: 'Glow', params: [{ alias: 'radius', matchName: 'ADBE Glo2-0003', expression: 'wiggle(2,10)' }] })
  assert.equal(x.data.layers[0].effects[0].set[0].expression, true)
  const bad = o.call('aeEffectSet', { layer: 1, effect: 'Glow', params: [{ alias: 'radius', matchName: 'ADBE Glo2-0003', op: 'mul', value: 2 }] })
  assert.equal(bad.success, true)
}

// ---- 7. reuse: asking twice never stacks; selectors by name, matchName, index
{
  const o = fresh()
  const spec = v => ({ layer: 1, reuse: true, effect: { matchName: 'ADBE Gaussian Blur 2', params: [{ alias: 'blurriness', matchName: 'ADBE Gaussian Blur 2-0001', value: v }] } })
  o.call('aeEffectApply', spec(10)); const r = o.call('aeEffectApply', spec(40))
  assert.equal(names(o.layers[0]).length, 1); assert.equal(r.data.layers[0].reused, true)
  assert.equal(o.layers[0].parade.list[0].children[0].value, 40)
  o.call('aeEffectApply', { layer: 1, effect: { matchName: 'ADBE Glo2' } })
  const p = [{ alias: 'k', matchName: 'ADBE Tint-0003', value: 1 }]
  for (const sel of ['Glow', 'ADBE Glo2', 'glow', 2, { matchName: 'ADBE Glo2' }, { index: 2 }, 'gau']) {
    const s = o.call('aeEffectSet', { layer: 1, effect: sel, params: [{ alias: 'i', matchName: 'ADBE Glo2-0004', value: 1.25 }] })
    if (sel === 'gau') assert.equal(s.data.layers[0].effects[0].matchName, 'ADBE Gaussian Blur 2', 'loose name')
    else assert.equal(s.data.layers[0].effects[0].matchName, 'ADBE Glo2', String(JSON.stringify(sel)))
  }
  assert.match(o.call('aeEffectSet', { layer: 1, effect: 'Tint', params: p }).data.layers[0].error, /no effect Tint/)
  assert.match(o.call('aeEffectSet', { layer: 1, effect: 7, params: p }).data.layers[0].error, /no effect 7/)
}

// ---- 8. list: depths, values, probe use
{
  const o = fresh()
  o.call('aeEffectApply', { layer: 1, effects: [{ matchName: 'ADBE Glo2' }, { matchName: 'ADBE CurvesCustom' }] })
  o.layers[0].parade.list[0].enabled = false
  const d1 = o.call('aeEffectList', { layer: 1, depth: 1 }).data
  assert.deepEqual(d1.layers[0].effects.map(e => [e.index, e.name, e.matchName, e.enabled, e.params]), [[1, 'Glow', 'ADBE Glo2', false, undefined], [2, 'Curves', 'ADBE CurvesCustom', true, undefined]])
  const d2 = o.call('aeEffectList', { layer: 1 }).data
  const glow = d2.layers[0].effects[0]
  assert.equal(d2.version, 26)
  assert.deepEqual(glow.params.map(p => p.matchName), ['ADBE Glo2-0001', 'ADBE Glo2-0002', 'ADBE Glo2-0003', 'ADBE Glo2-0004', 'ADBE Glo2-0012'])
  assert.equal(glow.params[2].kind, 'number'); assert.equal(glow.params[2].value, 10); assert.equal(glow.params[4].kind, 'color')
  const curve = d2.layers[0].effects[1].params[1]
  assert.equal(curve.kind, 'custom'); assert.equal('value' in curve, false)
  const one = o.call('aeEffectList', { layer: 1, effect: 'Curves', values: false }).data.layers[0]
  assert.equal(one.effects.length, 1); assert.equal('value' in one.effects[0].params[0], false)
  assert.match(o.call('aeEffectList', { layer: 2 }).data.layers[0].effects.length === 0 ? 'ok-empty' : 'x', /ok-empty/)
  o.layers[1].noEffects = true
  assert.match(o.call('aeEffectList', { layers: [2] }).data.layers[0].error, /cannot take effects/)
}

// ---- 9. remove / toggle / reorder
{
  const o = fresh()
  o.call('aeEffectApply', { layer: 1, effects: [{ matchName: 'ADBE Gaussian Blur 2' }, { matchName: 'ADBE Glo2' }, { matchName: 'ADBE Tint' }, { matchName: 'ADBE Glo2' }] })
  const t = o.call('aeEffectToggle', { layer: 1, effect: { matchName: 'ADBE Glo2', which: 'all' }, enabled: false }).data
  assert.equal(t.changed, 2); assert.deepEqual(o.layers[0].parade.list.map(f => f.enabled), [true, false, true, false])
  o.call('aeEffectToggle', { layer: 1, effect: 'Tint', enabled: 'toggle' })
  assert.equal(o.layers[0].parade.list[2].enabled, false)
  o.call('aeEffectReorder', { layer: 1, effect: 'Tint', to: 'top' }); assert.deepEqual(names(o.layers[0]), ['Tint', 'Gaussian Blur', 'Glow', 'Glow'])
  o.call('aeEffectReorder', { layer: 1, effect: 'Tint', to: 'down' }); assert.deepEqual(names(o.layers[0]), ['Gaussian Blur', 'Tint', 'Glow', 'Glow'])
  o.call('aeEffectReorder', { layer: 1, effect: 'Tint', to: 'bottom' }); assert.deepEqual(names(o.layers[0]), ['Gaussian Blur', 'Glow', 'Glow', 'Tint'])
  o.call('aeEffectReorder', { layer: 1, effect: 'Tint', to: 'up' }); assert.deepEqual(names(o.layers[0]), ['Gaussian Blur', 'Glow', 'Tint', 'Glow'])
  o.call('aeEffectReorder', { layer: 1, effect: 'Tint', to: 99 }); assert.equal(names(o.layers[0])[3], 'Tint')
  assert.match(o.call('aeEffectReorder', { layer: 1, effect: 'Nope', to: 1 }).data.layers[0].error, /no such effect/)
  const r = o.call('aeEffectRemove', { layer: 1, effect: { matchName: 'ADBE Glo2', which: 'all' } }).data
  assert.equal(r.removed, 2); assert.deepEqual(names(o.layers[0]), ['Gaussian Blur', 'Tint'])
  assert.equal(o.call('aeEffectRemove', { layer: 1, effect: 'Nope' }).data.removed, 0)
  const all = o.call('aeEffectRemove', { layer: 1, effect: 'all' }).data
  assert.equal(all.removed, 2); assert.deepEqual(names(o.layers[0]), [])
  assert.equal(o.log.depth, 0); assert.equal(o.log.begin, o.log.end)
}

// ---- 10. copy: values, keys, expressions, names, enabled; custom skipped; source untouched; not onto itself
{
  const o = fresh()
  o.call('aeEffectApply', { layer: 1, effects: [
    { matchName: 'ADBE Glo2', name: 'My Glow', params: [{ alias: 'r', matchName: 'ADBE Glo2-0003', value: 77 }, { alias: 'i', matchName: 'ADBE Glo2-0004', keys: [{ time: 0, value: 1 }, { time: 3, value: 2 }] }] },
    { matchName: 'ADBE CurvesCustom' }] })
  o.layers[0].parade.list[0].children[1].expressionEnabled = true; o.layers[0].parade.list[0].children[1].expression = 'time*10'
  o.layers[0].parade.list[1].enabled = false
  const r = o.call('aeEffectCopy', { from: { layer: 1 }, to: [1, 2, 3] }).data
  assert.equal(r.copied, 4); assert.deepEqual(r.layers.map(x => x.layer), [2, 3])
  assert.deepEqual(names(o.layers[1]), ['My Glow', 'Curves'])
  const g = o.layers[1].parade.list[0]
  assert.equal(g.children[2].value, 77); assert.equal(g.children[3].keys.length, 2); assert.equal(g.children[3].keys[1].value, 2)
  assert.equal(g.children[1].expression, 'time*10')
  assert.equal(o.layers[1].parade.list[1].enabled, false)
  assert.deepEqual(r.layers[0].effects[1].skipped, ['Curve'])
  assert.equal(o.layers[0].parade.list.length, 2)
  const only = o.call('aeEffectCopy', { from: { layer: 1, effect: 'Curves' }, to: [3] }).data
  assert.equal(only.copied, 1)
  assert.match(o.call('aeEffectCopy', { from: { layer: 2, effect: 'Tint' }, to: [3] }).error, /no effects/)
  o.layers[2].locked = true
  assert.match(o.call('aeEffectCopy', { from: { layer: 1 }, to: [3] }).data.layers[0].error, /locked/)
}

// ---- 11. catalog, capabilities
{
  const o = fresh({ installed: ['ADBE Glo2', 'ADBE Tint', 'CC Light Rays'] })
  const c = o.call('aeEffectCatalog').data
  assert.equal(c.count, 3); assert.deepEqual(c.effects[2], { displayName: 'CC Light Rays', matchName: 'CC Light Rays', category: 'Test' })
  const o2 = fresh(); o2.app.effects = undefined
  assert.match(load(o2).call('aeEffectCatalog').error, /no app.effects/)
  const caps = o.call('aeEffectCaps')
  assert.equal(caps.success, true, JSON.stringify(caps)); const c2 = caps.data
  assert.equal(c2.version, 26); assert.equal(c2.appEffects, true); assert.equal(c2.appEffectsCount, 3)
  assert.deepEqual(c2.canAddProperty, { present: true, blur: false, bogus: false })     // Gaussian Blur is not in this fake's installed list
  assert.equal(c2.moveTo, null, 'Gaussian Blur is not installed here: the probe reports unknown, not an error')
  assert.equal(c2.refsSurvive, false, 'the strict fake kills references on add: the probe sees it')
  assert.ok(c2.unverified.length >= 5)
  const full = fresh()
  const c3 = full.call('aeEffectCaps').data
  assert.deepEqual(c3.canAddProperty, { present: true, blur: true, bogus: false }); assert.equal(c3.moveTo, true)
}
// ---- 12. scratch comp for the smoke script
{
  const o = fresh()
  const a = o.raw('aeEffectScratch', { action: 'create' }).data
  assert.equal(a.comp, 'Nimbus Smoke'); assert.equal(a.layer, 1)
  assert.equal(o.app.project.activeItem.name, 'Nimbus Smoke')
  o.raw('aeEffectScratch', { action: 'create' })
  assert.equal(o.app.project.activeItem.numLayers, 2)
  assert.equal(o.app.project.items.filter(Boolean).length, 1, 'the comp is re-used, not duplicated')
  assert.equal(o.raw('aeEffectScratch', { action: 'clean' }).data.removed, 2)
  assert.equal(o.app.project.activeItem.numLayers, 0)
}
console.log('Passed: ae effects')
}
module.exports = { makeApp, load, fresh }
if (require.main === module) runTests()
