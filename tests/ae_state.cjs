// aeSnapshot (host/nimbus/state.jsx) against an inline minimal After Effects object model.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const deq = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b))   // host arrays come from another realm

const src = fs.readFileSync(path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus', 'state.jsx'), 'utf8')
const shims = 'function _aeOk(d){return {ok:true,data:d}}\nfunction _aeErr(m){return {ok:false,error:m}}\n'

class CompItem { constructor(o) { Object.assign(this, o) } layer(i) { return this.layers[i - 1] } get numLayers() { return this.layers.length } }
class FootageItem { constructor(o) { Object.assign(this, o) } }
class SolidSource {}
class FileSource {}
class AVLayer {}
class TextLayer extends AVLayer {}
class ShapeLayer extends AVLayer {}
class CameraLayer {}
class LightLayer {}
const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }

function layer(Cls, index, name, o = {}) {
  const l = new Cls()
  Object.assign(l, { index, name, inPoint: 0, outPoint: 5, startTime: 0, stretch: 100, parent: null, enabled: true, solo: false,
    shy: false, locked: false, label: 1, threeDLayer: false, hasVideo: true, hasAudio: false, nullLayer: false, adjustmentLayer: false, source: null }, o)
  return l
}
function prop(name, matchName, parent, depth, o = {}) {
  const p = Object.assign({ name, matchName, parentProperty: parent, propertyDepth: depth, propertyType: PropertyType.PROPERTY, numKeys: 0,
    selectedKeys: [], propertyValueType: 6417, canSetExpression: true }, o)
  p.propertyGroup = d => { let c = p; for (let i = 0; i < d; i++) c = c.parentProperty; return c }
  return p
}

function run(host, setup) {
  const app = { project: { file: null, dirty: false, activeItem: null, renderQueue: { numItems: 0 } } }
  const ctx = { app, CompItem, FootageItem, SolidSource, TextLayer, ShapeLayer, CameraLayer, LightLayer, PropertyType, AVLayer }
  vm.runInNewContext(host, ctx)
  // the full host bundle's real _aeOk returns a JSON envelope string ({success,data,error}); the shim returns {ok,data}
  const raw = ctx.aeSnapshot
  ctx.aeSnapshot = (...a) => { const x = raw(...a); if (typeof x !== 'string') return x; const j = JSON.parse(x); return { ok: j.success === undefined ? j.ok : j.success, data: j.data, error: j.error } }
  setup(app, ctx)
  const r = ctx.aeSnapshot(JSON.stringify(ctx.__opts || {}))
  return { r, ctx, call: opts => ctx.aeSnapshot(JSON.stringify(opts || {})) }
}

function scenarios(host, label) {
  // 1. no comp open
  let o = run(host, () => {})
  assert.equal(o.r.ok, true)
  assert.equal(o.r.data.comp, null)
  assert.equal(o.r.data.activeKind, 'none')
  deq(o.r.data.layers, [])
  assert.equal(o.r.data.project.name, null)

  // 2. footage item active
  o = run(host, app => { app.project.activeItem = new FootageItem({ name: 'clip.mov' }) })
  assert.equal(o.r.data.comp, null)
  assert.equal(o.r.data.activeKind, 'footage')
  assert.equal(o.r.data.activeName, 'clip.mov')

  // 3. comp, 0 / 1 / many selected
  const build = (app, selected, props) => {
    const solidSrc = { name: 'BG', mainSource: new SolidSource(), hasVideo: true }
    const sub = new CompItem({ name: 'Sub', layers: [] })
    const wav = new FootageItem({ name: 'a.wav', hasVideo: false, hasAudio: true, mainSource: new FileSource() })
    const layers = [
      layer(TextLayer, 1, 'Title', { threeDLayer: true, label: 5 }),
      layer(ShapeLayer, 2, 'Bar'),
      layer(AVLayer, 3, 'BG', { source: solidSrc, parent: null }),
      layer(AVLayer, 4, 'Null 1', { nullLayer: true }),
      layer(AVLayer, 5, 'Adj', { adjustmentLayer: true }),
      layer(CameraLayer, 6, 'Camera 1'),
      layer(LightLayer, 7, 'Light 1'),
      layer(AVLayer, 8, 'Sub', { source: sub }),
      layer(AVLayer, 9, 'a.wav', { source: wav, hasVideo: false, hasAudio: true }),
      layer(AVLayer, 10, 'shot', { source: new FootageItem({ name: 'shot.mov', mainSource: new FileSource(), hasVideo: true }), parent: { index: 4 }, solo: true })
    ]
    const comp = new CompItem({ id: 7, name: 'Main', width: 1920, height: 1080, pixelAspect: 1, frameRate: 29.97, duration: 12.5, time: 1.5,
      workAreaStart: 1, workAreaDuration: 4, layers, selectedLayers: selected.map(i => layers[i - 1]), selectedProperties: props ? props(layers) : [] })
    app.project.activeItem = comp
    app.project.file = { name: 'My%20Project.aep', fsName: 'C:\\p\\My Project.aep' }
    app.project.dirty = true
    app.project.renderQueue.numItems = 2
    return comp
  }
  o = run(host, app => build(app, []))
  let d = o.r.data
  assert.equal(d.activeKind, 'comp')
  assert.equal(d.comp.name, 'Main'); assert.equal(d.comp.width, 1920); assert.equal(d.comp.fps, 29.97); assert.equal(d.comp.frameRate, 29.97)
  assert.equal(d.comp.duration, 12.5); assert.equal(d.comp.time, 1.5); assert.equal(d.comp.workStart, 1); assert.equal(d.comp.workEnd, 5)
  assert.equal(d.comp.numLayers, 10); assert.equal(d.project.name, 'My Project.aep'); assert.equal(d.project.dirty, true)
  assert.equal(d.renderQueue, 2)
  deq(d.selection, [])
  deq(d.layers.map(l => l.type), ['text', 'shape', 'solid', 'null', 'adjustment', 'camera', 'light', 'precomp', 'audio', 'footage'])
  assert.equal(d.layers[0].index, 1); assert.equal(d.layers[0].threeD, true); assert.equal(d.layers[0].label, 5)
  assert.equal(d.layers[9].parent, 4); assert.equal(d.layers[9].solo, true); assert.equal(d.layers[9].source, 'shot.mov')
  assert.equal(d.layers[2].source, 'BG'); assert.equal(d.more, false)
  assert.ok(d.layers.every(l => l.selected === false))

  o = run(host, app => build(app, [3]))
  deq(o.r.data.selection, [3]); assert.equal(o.r.data.layers[2].selected, true); assert.equal(o.r.data.layers[1].selected, false)

  o = run(host, app => build(app, [1, 4, 9]))
  deq(o.r.data.selection, [1, 4, 9])
  deq(o.r.data.layers.filter(l => l.selected).map(l => l.index), [1, 4, 9])

  // light skips extras
  const lt = o.call({ light: true }).data
  assert.equal(lt.layers.length, 10); assert.equal(lt.layers[0].threeD, undefined); assert.equal(lt.layers[0].type, 'text')
  assert.equal(lt.layers[0].selected, true); assert.equal(lt.layers[0].outPoint, 5)

  // 4. properties selected across two layers
  o = run(host, app => build(app, [1, 2], ls => {
    const tr1 = prop('Transform', 'ADBE Transform Group', ls[0], 1, { propertyType: PropertyType.NAMED_GROUP })
    const pos = prop('Position', 'ADBE Position', tr1, 2, { numKeys: 3, selectedKeys: [1, 3] })
    // build parent chain: property -> group -> layer
    tr1.parentProperty = ls[0]; ls[0].propertyDepth = 0
    tr1.propertyGroup = d => d === 1 ? ls[0] : tr1
    pos.propertyGroup = d => d === 2 ? ls[0] : tr1
    const tr2 = prop('Transform', 'ADBE Transform Group', ls[1], 1, { propertyType: PropertyType.NAMED_GROUP })
    tr2.propertyGroup = d => ls[1]
    const op = prop('Opacity', 'ADBE Opacity', tr2, 2, { numKeys: 0, canSetExpression: false })
    op.propertyGroup = d => d === 2 ? ls[1] : tr2
    return [pos, op, tr2]
  }))
  d = o.r.data
  assert.equal(d.selectedProperties.length, 3)
  deq(d.selectedProperties[0], { layer: 1, path: ['ADBE Transform Group', 'ADBE Position'], name: 'Position', numKeys: 3,
    selectedKeys: [1, 3], propertyValueType: 6417, canSetExpression: true, isGroup: false })
  assert.equal(d.selectedProperties[1].layer, 2); assert.equal(d.selectedProperties[1].canSetExpression, false)
  assert.equal(d.selectedProperties[2].isGroup, true); assert.equal(d.selectedProperties[2].numKeys, null)

  // broken selectedProperties / selectedLayers must not throw
  o = run(host, app => { const c = build(app, [1]); Object.defineProperty(c, 'selectedProperties', { get() { throw new Error('boom') } }) })
  assert.equal(o.r.ok, true); deq(o.r.data.selectedProperties, [])

  // 5. layer cap + more flag
  o = run(host, app => {
    const layers = []; for (let i = 1; i <= 620; i++) layers.push(layer(AVLayer, i, 'L' + i, { source: new FootageItem({ name: 'f', mainSource: new FileSource() }) }))
    app.project.activeItem = new CompItem({ id: 1, name: 'Big', width: 10, height: 10, frameRate: 24, duration: 1, time: 0, workAreaStart: 0, workAreaDuration: 1, layers, selectedLayers: [layers[600]], selectedProperties: [] })
  })
  assert.equal(o.r.data.layers.length, 500); assert.equal(o.r.data.more, true); assert.equal(o.r.data.comp.numLayers, 620)
  deq(o.r.data.selection, [601])
  // options as the dispatcher's args object, and as a bare string
  assert.equal(o.ctx.aeSnapshot({ optionsJson: '{"light":true,"maxLayers":5}' }).data.layers.length, 5)
  assert.equal(o.ctx.aeSnapshot().data.layers.length, 500)

  // several Project items selected: activeItem is null, projectSelection says why
  o = run(host, app => { app.project.selection = [new FootageItem({ name: 'a' }), new FootageItem({ name: 'b' })] })
  assert.equal(o.r.data.projectSelection, 2); assert.equal(o.r.data.comp, null)
  // audio is read off the layer's own flags, displayStartTime is passed through
  o = run(host, app => {
    const wav = layer(AVLayer, 1, 'v.wav', { hasVideo: false, hasAudio: true, source: null })
    app.project.activeItem = new CompItem({ id: 2, name: 'A', width: 10, height: 10, frameRate: 24, duration: 1, time: 0, displayStartTime: 3600, workAreaStart: 0,
      workAreaDuration: 1, layers: [wav], selectedLayers: [], selectedProperties: [] })
  })
  assert.equal(o.r.data.layers[0].type, 'audio'); assert.equal(o.r.data.comp.displayStartTime, 3600)
  console.log('Passed: ae state (' + label + ')')
}

scenarios(shims + src, 'state.jsx with shims')
{ // through the real dispatcher (00_core.jsx): a *Json parameter must receive the string Python sends
  const core = fs.readFileSync(path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus', '00_core.jsx'), 'utf8')
  const ctx = { app: { project: { file: null, dirty: false, activeItem: null, renderQueue: { numItems: 0 } } }, CompItem, FootageItem, SolidSource, TextLayer, ShapeLayer, CameraLayer, LightLayer, PropertyType, AVLayer }
  vm.runInNewContext(core + '\n' + src, ctx)
  const out = JSON.parse(ctx.aeDispatch('aeSnapshot', JSON.stringify({ optionsJson: JSON.stringify({ light: true }) })))
  assert.equal(out.success, true); assert.equal(out.data.activeKind, 'none')
}
const hostFile = path.join(__dirname, 'ae_host.cjs')
if (fs.existsSync(hostFile)) { try { scenarios(require(hostFile)(), 'full ae host bundle') } catch (e) { console.log('ae_host bundle run FAILED: ' + e.message); process.exitCode = 1 } }
