// host/nimbus/roundtrip.jsx (aeRoundtripInfo, aeRoundtripSaveProject) against an inline minimal After Effects object model,
// loaded on top of 00_core.jsx (the same way the panel bundles them). Responses mirror the documented API; nothing here
// proves real After Effects behaves the same (tools/smoke_checks/ae_roundtrip.py has the live checks).
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const deq = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b))   // host values come from another realm

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const CORE = fs.readFileSync(path.join(dir, '00_core.jsx'), 'utf8')
const SRC = fs.readFileSync(path.join(dir, 'roundtrip.jsx'), 'utf8')

class AVLayer {}
class TextLayer extends AVLayer {}
class ShapeLayer extends AVLayer {}
class CameraLayer {}
class LightLayer {}
class SolidSource {}
class FileSource {}
class FootageSource {}
class FootageItem { constructor(o) { Object.assign(this, o) } }
class CompItem {
  constructor(o) { Object.assign(this, { comment: '', layers: [], markerKeys: [], workAreaStart: 0, frameRate: 25, width: 1920, height: 1080, id: 1 }, o); this.duration = o.duration || 10; if (o.workAreaDuration === undefined) this.workAreaDuration = this.duration }
  get numLayers() { return this.layers.length }
  layer(i) { return this.layers[i - 1] }
  get markerProperty() { const k = this.markerKeys; return { numKeys: k.length, keyValue: i => ({ comment: k[i - 1] }) } }
}
const BlendingMode = { NORMAL: 1, MULTIPLY: 2 }
const TrackMatteType = { NO_TRACK_MATTE: 0, ALPHA: 1 }

function prop(value, keys = 0) { return { value, numKeys: keys } }

// A layer with the transform of a full-frame cover unless overridden.
function layer(o = {}) {
  const l = new AVLayer()
  const kind = o.kind || 'solid'
  let src
  if (kind === 'solid') src = { width: 1920, height: 1080, mainSource: new SolidSource() }
  else if (kind === 'footage') src = new FootageItem({ width: 1920, height: 1080, mainSource: Object.assign(new FileSource(), { hasAlpha: !!o.alpha }) })
  else if (kind === 'precomp') src = o.comp
  const tr = {
    'ADBE Opacity': prop(o.opacity === undefined ? 100 : o.opacity, o.opacityKeys || 0),
    'ADBE Scale': prop(o.scale || [100, 100]),
    'ADBE Position': prop(o.position || [960, 540]),
    'ADBE Anchor Point': prop(o.anchor || [960, 540]),
    'ADBE Rotate Z': prop(o.rotation || 0),
  }
  Object.assign(l, { name: o.name || 'BG', enabled: o.enabled !== false, hasVideo: true, adjustmentLayer: !!o.adjustment, nullLayer: !!o.nul, guideLayer: !!o.guide,
    inPoint: o.inPoint === undefined ? 0 : o.inPoint, outPoint: o.outPoint === undefined ? 10 : o.outPoint, source: src,
    threeDLayer: !!o.threeD, parent: o.parent || null, timeRemapEnabled: !!o.remap, isTrackMatte: !!o.isMatte, solo: !!o.solo,
    blendingMode: o.blend || BlendingMode.NORMAL, trackMatteType: o.matte || TrackMatteType.NO_TRACK_MATTE })
  l.property = (g) => {
    if (g === 'ADBE Transform Group') return { property: n => tr[n] || null }
    if (g === 'ADBE Mask Parade') return { numProperties: o.masks || 0 }
    if (g === 'ADBE Effect Parade') return { numProperties: o.effects || 0 }
    return null
  }
  return l
}
function textLayer(name = 'Title') {
  const l = new TextLayer()
  Object.assign(l, { name, enabled: true, hasVideo: true, inPoint: 0, outPoint: 10, source: null })
  l.property = () => null
  return l
}

function run(setup, fileInfo) {
  const app = { version: '26.0x31', project: { file: fileInfo === undefined ? { fsName: 'C:\\Work\\p.aep' } : fileInfo, dirty: false, activeItem: null, saved: 0,
    save() { this.saved++ } } }
  const ctx = { app, CompItem, FootageItem, SolidSource, FileSource, FootageSource, TextLayer, ShapeLayer, CameraLayer, LightLayer, AVLayer, BlendingMode, TrackMatteType,
    $: { os: 'Windows 11' } }
  vm.runInNewContext(CORE + '\n' + SRC, ctx)
  setup(app, ctx)
  const info = () => JSON.parse(ctx.aeRoundtripInfo())
  return { app, ctx, info }
}

const withComp = (layers, extra = {}) => run(app => { app.project.activeItem = new CompItem(Object.assign({ name: 'Lower Third', layers }, extra)) })
const cover = (layers, extra) => { const r = withComp(layers, extra).info(); assert.equal(r.success, true, JSON.stringify(r)); return r.data.opaqueCover }

// 1. no comp / footage active
let r = run(() => {}).info()
assert.equal(r.success, false)
assert.match(r.error, /open a composition/)
r = run(app => { app.project.activeItem = new FootageItem({ name: 'x.mov' }) }).info()
assert.equal(r.success, false)

// 2. the data
let o = withComp([textLayer(), layer({ name: 'BG Solid' })], { comment: 'nimbus-handoff {"id":"h1","placeAt":12.5,"track":1}', markerKeys: ['note', 'pr2ae:h1'], id: 7, workAreaStart: 1, workAreaDuration: 3 })
let d = o.info().data
deq(d.comp, { id: 7, name: 'Lower Third', width: 1920, height: 1080, fps: 25, duration: 10, workStart: 1, workEnd: 4, numLayers: 2 })
assert.equal(d.project.path, 'C:\\Work\\p.aep'); assert.equal(d.project.saved, true)
assert.equal(d.opaqueCover, 'BG Solid')           // starts at 0, ends at 10: covers the 1..4 work area
deq(d.layers.map(l => [l.index, l.name, l.cover]), [[1, 'Title', ''], [2, 'BG Solid', 'solid']])
deq(d.comments, ['nimbus-handoff {"id":"h1","placeAt":12.5,"track":1}', 'note', 'pr2ae:h1'])
assert.equal(d.caps.comment, true); assert.equal(d.caps.markers, true); assert.equal(d.caps.version, 26)

// 3. unsaved project, empty comp
d = run(app => { app.project.activeItem = new CompItem({ name: 'Empty', layers: [] }) }, null).info().data
assert.equal(d.project.path, null); assert.equal(d.project.saved, false); assert.equal(d.opaqueCover, null); deq(d.layers, [])

// 4. the cover heuristic: what counts and what does not
assert.equal(cover([layer()]), 'BG')                                       // plain full-frame solid
assert.equal(cover([textLayer(), shapeOnly()]), null)                      // text and shape layers never count
assert.equal(cover([layer({ kind: 'footage' })]), 'BG')                    // alpha-less footage
assert.equal(cover([layer({ kind: 'footage', alpha: true })]), null)       // footage with alpha
assert.equal(cover([layer({ enabled: false })]), null)
assert.equal(cover([layer({ opacity: 60 })]), null)
assert.equal(cover([layer({ opacity: 100, opacityKeys: 2 })]), null)       // keyed opacity: could fade out
assert.equal(cover([layer({ blend: BlendingMode.MULTIPLY })]), null)
assert.equal(cover([layer({ matte: TrackMatteType.ALPHA })]), null)
assert.equal(cover([layer({ masks: 1 })]), null)
assert.equal(cover([layer({ adjustment: true })]), null)
assert.equal(cover([layer({ nul: true })]), null)
assert.equal(cover([layer({ guide: true })]), null)
assert.equal(cover([layer({ rotation: 15 })]), null)
assert.equal(cover([layer({ inPoint: 2 })]), null)                         // starts after the work area does
assert.equal(cover([layer({ outPoint: 8 })], { workAreaDuration: 10 }), null)
assert.equal(cover([layer({ outPoint: 5 })], { workAreaStart: 0, workAreaDuration: 4 }), 'BG')   // only the work area counts
assert.equal(cover([layer({ scale: [50, 50] })]), null)                    // shrunk: edges show
assert.equal(cover([layer({ scale: [200, 200], anchor: [960, 540], position: [960, 540] })]), 'BG')   // bigger than the comp is fine
assert.equal(cover([layer({ position: [1200, 540] })]), null)              // slid sideways
assert.equal(cover([layer({ scale: [100, 100], position: [960, 540], anchor: [960, 540] }), textLayer()]), 'BG')   // text above does not matter
// precomp: covers only when what is inside covers
const innerCover = new CompItem({ name: 'Inner', layers: [layer()], id: 3 })
const innerText = new CompItem({ name: 'Inner2', layers: [textLayer()], id: 4 })
assert.equal(cover([layer({ kind: 'precomp', comp: innerCover, name: 'Pre' })]), 'Pre')
assert.equal(cover([layer({ kind: 'precomp', comp: innerText, name: 'Pre' })]), null)
const deep = new CompItem({ name: 'A', layers: [layer({ kind: 'precomp', comp: new CompItem({ name: 'B', layers: [layer({ kind: 'precomp', comp: new CompItem({ name: 'C', layers: [layer()] }) })] }) })] })
assert.equal(cover([layer({ kind: 'precomp', comp: deep, name: 'Deep' })]), null, 'depth is capped so a deep tree cannot stall the host')

function shapeOnly() { const l = new ShapeLayer(); Object.assign(l, { name: 'Shape', enabled: true, hasVideo: true, inPoint: 0, outPoint: 10, source: null }); l.property = () => null; return l }

// 5. one broken property must not break the answer
const bad = layer()
bad.property = () => { throw new Error('boom') }
r = withComp([bad]).info()
assert.equal(r.success, true); assert.equal(r.data.opaqueCover, null)

// 6. layer cap
const many = []
for (let i = 0; i < 260; i++) many.push(textLayer('T' + i))
d = withComp(many).info().data
assert.equal(d.layers.length, 200); assert.equal(d.comp.numLayers, 260)

// 7. through the dispatcher, the way Nimbus calls it
o = withComp([layer()])
let env = JSON.parse(o.ctx.aeDispatch('aeRoundtripInfo', '{}'))
assert.equal(env.success, true); assert.equal(env.data.opaqueCover, 'BG')
env = JSON.parse(o.ctx.aeDispatch('aeRoundtripSaveProject', '{}'))
assert.equal(env.success, true); deq([env.data.path, env.data.compName, env.data.compId, env.data.saved], ['C:\\Work\\p.aep', 'Lower Third', 1, true])
assert.equal(o.app.project.saved, 1)
// batch: info, then save, one round trip
const b = JSON.parse(o.ctx.aeBatch(JSON.stringify([{ fn: 'aeRoundtripInfo', args: {} }, { fn: 'aeRoundtripSaveProject', args: {} }]), true))
assert.equal(b.data.results.length, 2); assert.equal(b.data.results[1].ok, true)

// 8. save refuses an unsaved project and no comp, and saves nothing
o = run(app => { app.project.activeItem = new CompItem({ name: 'X', layers: [] }) }, null)
env = JSON.parse(o.ctx.aeRoundtripSaveProject())
assert.equal(env.success, false); assert.match(env.error, /save the project once first/); assert.equal(o.app.project.saved, 0)
env = JSON.parse(run(() => {}).ctx.aeRoundtripSaveProject())
assert.equal(env.success, false); assert.match(env.error, /open a composition/)

// 8b. things that stop a layer being a cover
assert.equal(cover([layer({ threeD: true })]), null, '3D layer')
assert.equal(cover([layer({ parent: {} })]), null, 'parented layer inherits a transform')
assert.equal(cover([layer({ remap: true })]), null, 'time remap')
assert.equal(cover([layer({ isMatte: true })]), null, 'a layer used as a matte is not drawn')
assert.equal(cover([layer({ effects: 1 })]), null, 'an effect may change the alpha')
assert.equal(cover([layer({ name: 'A' }), layer({ name: 'B', solo: true, enabled: true })]), 'B', 'unsoloed layer is not rendered, the soloed one is')
assert.equal(cover([layer({ name: 'A' }), layer({ name: 'B', solo: true, scale: [50, 50] })]), null, 'only the soloed layer renders and it is small')
// a flipped (negative scale) full-frame layer still covers; a flipped half-size one does not
assert.equal(cover([layer({ scale: [-100, 100] })]), 'BG', 'flip about the centre anchor still covers')
assert.equal(cover([layer({ scale: [-50, 100], position: [960, 540] })]), null)
// precomp: the inner cover must hold for the whole inner comp, not just its work area
const innerShort = new CompItem({ name: 'In', id: 2, duration: 10, layers: [layer({ name: 'S', outPoint: 4 })], workAreaStart: 0, workAreaDuration: 4 })
assert.equal(cover([layer({ kind: 'precomp', comp: innerShort })]), null, 'inner layer ends at 4 s of a 10 s precomp')

// 9. this file never makes an undo group: it only reads, and saving is not an edit
assert.ok(!/beginUndoGroup|_aeGroup\(/.test(SRC.replace(/\/\/[^\n]*/g, '')), 'roundtrip.jsx should not edit the comp')

console.log('Passed: ae roundtrip host')
const hostFile = path.join(__dirname, 'ae_host.cjs')
if (fs.existsSync(hostFile)) {
  try {
    const bundle = require(hostFile)()
    const app = { version: '26.0', project: { file: { fsName: 'C:\\p.aep' }, activeItem: new CompItem({ name: 'B', layers: [layer()] }) } }
    const ctx = { app, CompItem, FootageItem, SolidSource, FileSource, FootageSource, TextLayer, ShapeLayer, CameraLayer, LightLayer, AVLayer, BlendingMode, TrackMatteType, $: { os: 'Windows 11' } }
    vm.runInNewContext(bundle, ctx)
    if (typeof ctx.aeRoundtripInfo === 'function') assert.equal(JSON.parse(ctx.aeRoundtripInfo()).data.opaqueCover, 'BG')
    console.log('Passed: ae roundtrip in the full host bundle')
  } catch (e) { console.log('ae_host bundle run FAILED: ' + e.message); process.exitCode = 1 }
}
