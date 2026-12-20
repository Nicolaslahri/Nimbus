// host/nimbus/comps.jsx against a fake After Effects object model (recorded-response style: shapes follow the documented API).
// Run alone with `node tests/ae_comps.cjs`; tests/test_ae_comps.py runs it too.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const deq = (a, b) => assert.deepEqual(JSON.parse(JSON.stringify(a)), JSON.parse(JSON.stringify(b)))
const near = (a, b, t = 1e-6) => assert.ok(Math.abs(a - b) <= t, `${a} vs ${b}`)

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const core = fs.readFileSync(path.join(dir, '00_core.jsx'), 'utf8')
const comps = fs.readFileSync(path.join(dir, 'comps.jsx'), 'utf8')

// ---------------------------------------------------------------- the fake object model
const TEMPLATES = {
  'ADBE Vector Group': ['ADBE Vectors Group'],
  'ADBE Vector Shape - Rect': ['ADBE Vector Rect Size', 'ADBE Vector Rect Position'],
  'ADBE Vector Graphic - Fill': ['ADBE Vector Fill Color'],
  'ADBE Vector Graphic - Stroke': ['ADBE Vector Stroke Color', 'ADBE Vector Stroke Width'],
  'ADBE Gaussian Blur 2': ['ADBE Gaussian Blur 2-0001', 'ADBE Gaussian Blur 2-0002', 'ADBE Gaussian Blur 2-0003']
}
const CONTAINERS = new Set(['ADBE Root Vectors Group', 'ADBE Vectors Group', 'ADBE Effect Parade'])

class Prop {
  constructor(matchName, value) { this.matchName = matchName; this.name = matchName; this.value = value; this.kids = []; this.propertyIndex = 0 }
  get numProperties() { return this.kids.length }
  property(x) { return typeof x === 'number' ? this.kids[x - 1] : this.kids.find(k => k.matchName === x || k.name === x) }
  addProperty(mn) {
    const p = new Prop(mn, null)
    for (const k of TEMPLATES[mn] || []) p.kids.push(Object.assign(new Prop(k, null), { propertyIndex: p.kids.length + 1 }))
    if (CONTAINERS.has(mn)) p.isContainer = true
    p.propertyIndex = this.kids.length + 1
    this.kids.push(p)
    return p
  }
  setValue(v) { this.value = v }
}
const xform = () => {
  const g = new Prop('ADBE Transform Group')
  for (const [k, v] of [['ADBE Anchor Point', [0, 0]], ['ADBE Position', [0, 0]], ['ADBE Scale', [100, 100]], ['ADBE Rotate Z', 0], ['ADBE Opacity', 100]]) g.addProperty(k).value = v
  g.kids.forEach((k, i) => { k.propertyIndex = i + 1 })
  return g
}

class AVItem {}
class CompItem extends AVItem {}
class FootageItem extends AVItem {}
class FolderItem {}
class AVLayer {}
class CameraLayer extends AVLayer {}
class LightLayer extends AVLayer {}
class ShapeLayer extends AVLayer {}

function build(opts = {}) {
  const log = { begin: 0, end: 0, open: [] }
  const items = []
  let nextId = 100
  const project = {
    selection: [], activeItem: null, file: null,
    get numItems() { return items.length },
    item: i => items[i - 1],
    itemByID: id => { const f = items.find(i => i.id === id); if (!f) throw new Error('no item'); return f },
    items: { addComp(name, w, h, pa, dur, fps) {
      if (!(w >= 4 && w <= 30000 && h >= 4 && h <= 30000)) throw new Error('bad size')
      const c = makeComp(name, w, h, pa, dur, fps); items.push(c); return c
    } }
  }
  function makeLayer(comp, kind, name, source, over = {}) {
    const L = kind === 'camera' ? new CameraLayer() : kind === 'light' ? new LightLayer() : kind === 'shape' ? new ShapeLayer() : new AVLayer()
    Object.assign(L, { name, source: source || null, parent: null, locked: false, shy: false, guideLayer: false, enabled: true, startTime: 0,
      _out: null, _comp: comp, threeDLayer: false }, over)
    let st = L.startTime                                   // moving a layer carries its out point (as After Effects does)
    Object.defineProperty(L, 'startTime', { configurable: true, get: () => st, set: v => { if (L._out !== null) L._out += v - st; st = v } })
    L.transform = xform()
    L.effects = new Prop('ADBE Effect Parade'); L.effects.isContainer = true
    L.vectors = new Prop('ADBE Root Vectors Group'); L.vectors.isContainer = true
    L.property = x => x === 'ADBE Transform Group' ? L.transform : x === 'ADBE Effect Parade' ? L.effects : x === 'ADBE Root Vectors Group' ? L.vectors : undefined
    Object.defineProperty(L, 'index', { get: () => comp._layers.indexOf(L) + 1 })
    Object.defineProperty(L, 'inPoint', { get: () => L.startTime })
    Object.defineProperty(L, 'outPoint', { get: () => L._out !== null ? L._out : L.startTime + (source && source.duration > 0 ? source.duration : comp.duration), set: v => { L._out = v } })
    L.remove = () => { comp._layers.splice(comp._layers.indexOf(L), 1) }
    L.moveToBeginning = () => { comp._layers.splice(comp._layers.indexOf(L), 1); comp._layers.unshift(L) }
    return L
  }
  function makeComp(name, w, h, pa, dur, fps) {
    const c = new CompItem()
    Object.assign(c, { id: nextId++, name, width: w, height: h, pixelAspect: pa, duration: dur, frameRate: fps, bgColor: [0, 0, 0],
      workAreaStart: 0, workAreaDuration: dur, hasVideo: true, _layers: [] })
    c.numLayers = 0
    Object.defineProperty(c, 'numLayers', { get: () => c._layers.length })
    c.layer = i => c._layers[i - 1]
    const add = (kind, nm, src, over) => { const L = makeLayer(c, kind, nm, src, over); c._layers.unshift(L); return L }
    c.layers = {
      add(item) { if (!(item instanceof AVItem)) throw new Error('not an AV item'); if (opts.failAdd) throw new Error('add failed'); return add('av', item.name, item) },
      addNull(d) { return add('null', 'Null 1', null, { nullLayer: true, _out: d }) },
      addShape() { return add('shape', 'Shape Layer 1', null) }
    }
    c.openInViewer = () => { log.open.push(c.name); project.activeItem = c }
    c.remove = () => { items.splice(items.indexOf(c), 1) }
    c.duplicate = () => {
      const d = makeComp(c.name + ' 2', c.width, c.height, c.pixelAspect, c.duration, c.frameRate)
      const map = new Map()
      for (const L of [...c._layers].reverse()) {
        const n = makeLayer(d, L instanceof CameraLayer ? 'camera' : L instanceof LightLayer ? 'light' : 'av', L.name, L.source, { locked: L.locked, startTime: L.startTime, parent: null })
        n.transform = L.transform; d._layers.unshift(n); map.set(L, n)
      }
      for (const L of c._layers) if (L.parent) map.get(L).parent = map.get(L.parent)
      items.push(d); return d
    }
    return c
  }
  const footage = (name, w, h, fps, dur, extra = {}) => { const f = Object.assign(new FootageItem(), { id: nextId++, name, width: w, height: h, frameRate: fps, duration: dur, pixelAspect: 1, hasVideo: true, mainSource: {} }, extra); items.push(f); return f }
  const comp = (name, w, h, fps, dur) => { const c = makeComp(name, w, h, 1, dur, fps); items.push(c); return c }
  const app = {
    version: '26.0x31', project,
    beginUndoGroup: () => { log.begin++ }, endUndoGroup: () => { log.end++ },
    beginSuppressDialogs: () => {}, endSuppressDialogs: () => {}
  }
  const ctx = { app, CompItem, FootageItem, FolderItem, AVLayer, CameraLayer, LightLayer, ShapeLayer, ItemCollection: null }
  vm.runInNewContext(core + '\n' + comps, ctx)
  const call = (fn, spec) => JSON.parse(ctx.aeDispatch(fn, JSON.stringify({ specJson: JSON.stringify(spec || {}) })))
  return { app, ctx, log, items, footage, comp, call, project, makeLayer }
}

const ok = r => { assert.equal(r.success, true, JSON.stringify(r)); return r.data }
const bad = (r, rx) => { assert.equal(r.success, false, JSON.stringify(r)); assert.match(r.error, rx) }
const scaleOf = L => L.transform.property('ADBE Scale').value
const posOf = L => L.transform.property('ADBE Position').value
const SAFE_REELS = { top: 0.14, bottom: 0.25, left: 0.06, right: 0.12 }

function scenarios() {
  // ---- create: sized comp, one undo group, opened, verified
  let h = build()
  let d = ok(h.call('aeCompCreate', { name: 'Reels 9x16', width: 1080, height: 1920 }))
  assert.equal(d.name, 'Reels 9x16'); assert.equal(d.width, 1080); assert.equal(d.height, 1920)
  assert.equal(d.fps, 30); assert.equal(d.duration, 10); assert.equal(d.verified, true); assert.equal(d.opened, true)
  assert.equal(h.log.begin, 1); assert.equal(h.log.end, 1); deq(h.log.open, ['Reels 9x16'])

  // ---- create: naming collisions
  assert.equal(ok(h.call('aeCompCreate', { name: 'Reels 9x16', width: 1080, height: 1920 })).name, 'Reels 9x16 2')
  assert.equal(ok(h.call('aeCompCreate', { name: 'reels 9x16', width: 1080, height: 1920 })).name, 'reels 9x16 3')
  assert.equal(ok(h.call('aeCompCreate', {})).name, 'Nimbus Comp')
  assert.equal(ok(h.call('aeCompCreate', {})).name, 'Nimbus Comp 2')

  // ---- create: validation
  bad(h.call('aeCompCreate', { width: 3, height: 1920 }), /width must be/)
  bad(h.call('aeCompCreate', { width: 1080, height: 40000 }), /height must be/)
  bad(h.call('aeCompCreate', { fps: 100 }), /frame rate/)
  bad(h.call('aeCompCreate', { duration: 99999 }), /at most/)
  assert.equal(h.log.begin, h.log.end)                       // a failed call still closes its undo group

  // ---- create from the selected footage: size, fps and length come from it
  h = build()
  const a = h.footage('a.mov', 1920, 1080, 25, 8)
  const b = h.footage('b.mov', 1280, 720, 30, 4)
  const still = h.footage('s.png', 800, 800, 0, 0, { mainSource: { isStill: true } })
  h.project.selection = [a, b]
  d = ok(h.call('aeCompCreate', { fromSelection: true }))
  assert.equal(d.width, 1920); assert.equal(d.height, 1080); assert.equal(d.fps, 25); assert.equal(d.duration, 8)
  assert.equal(d.name, 'Nimbus Comp'); assert.equal(d.layers.length, 2); assert.equal(d.verified, true)
  let comp = h.items.find(i => i.id === d.id)
  assert.equal(comp.numLayers, 2); assert.equal(comp.layer(1).name, 'b.mov')   // last added is on top
  assert.equal(comp.layer(2).startTime, 0)
  // the 720p clip is not the comp size: fitted, same look as "fit"
  near(scaleOf(comp.layer(1))[0], 150)
  // single item names the comp after it
  h.project.selection = [a]
  assert.equal(ok(h.call('aeCompCreate', { fromSelection: true })).name, 'a.mov Comp')

  // ---- sequenced end to end, stills get 5 s
  h.project.selection = [a, b, still]
  d = ok(h.call('aeCompCreate', { fromSelection: true, sequence: true, fit: 'none' }))
  assert.equal(d.duration, 17)
  comp = h.items.find(i => i.id === d.id)
  deq([1, 2, 3].map(i => comp.layer(i).startTime).reverse(), [0, 8, 12])
  assert.equal(comp.layer(1).outPoint, 17)                    // the still holds for its 5 s
  // stacked: comp is as long as the longest
  assert.equal(ok(h.call('aeCompCreate', { fromSelection: true })).duration, 8)
  // explicit size beats footage, explicit duration beats both
  d = ok(h.call('aeCompCreate', { fromSelection: true, width: 1080, height: 1920, duration: 6, fps: 24 }))
  deq([d.width, d.height, d.duration, d.fps], [1080, 1920, 6, 24])
  comp = h.items.find(i => i.id === d.id)
  near(scaleOf(comp.layer(3))[0], 56.25)                      // 1920x1080 fits 1080 wide

  // ---- empty / unusable selection
  h.project.selection = []
  bad(h.call('aeCompCreate', { fromSelection: true }), /select footage/)
  h.project.selection = [new FolderItem()]
  bad(h.call('aeCompCreate', { fromSelection: true }), /select footage/)

  // ---- a failing layer add leaves no half-built comp
  h = build({ failAdd: true })
  const f2 = h.footage('x.mov', 100, 100, 30, 2); h.project.selection = [f2]
  const before = h.items.length
  bad(h.call('aeCompCreate', { fromSelection: true }), /add failed/)
  assert.equal(h.items.length, before); assert.equal(h.log.begin, h.log.end)

  // ---- safe zone + background on create
  h = build()
  d = ok(h.call('aeCompCreate', { width: 1080, height: 1920, bg: [1, 1, 1], safe: SAFE_REELS, safeLabel: 'Instagram Reels' }))
  comp = h.items.find(i => i.id === d.id)
  deq(comp.bgColor, [1, 1, 1]); assert.equal(comp.numLayers, 1); assert.equal(d.verified, true)

  // ---- variants: precomp method, cover and contain, every ratio pair
  h = build()
  const src = h.comp('Main', 1920, 1080, 29.97, 12)
  h.project.activeItem = src
  const T = (key, label, w, h2, safe) => ({ key, label, width: w, height: h2, safe })
  const reels = T('reels', 'Instagram Reels', 1080, 1920, SAFE_REELS)
  d = ok(h.call('aeCompVariant', { compId: src.id, targets: [reels], mode: 'fill' }))
  assert.equal(d.variants.length, 1)
  let v = d.variants[0]
  assert.equal(v.name, 'Main - Instagram Reels'); assert.equal(v.verified, true); assert.equal(v.scale.toFixed(3), '177.778')
  let vc = h.items.find(i => i.id === v.id)
  assert.equal(vc.numLayers, 1); assert.equal(vc.layer(1).source, src)
  near(scaleOf(vc.layer(1))[0], 177.7777777, 1e-4); deq(posOf(vc.layer(1)), [540, 960])
  assert.equal(vc.frameRate, 29.97); assert.equal(vc.duration, 12)
  assert.equal(h.log.begin, 1); assert.equal(h.log.end, 1)
  deq(h.log.open, ['Main - Instagram Reels'])                 // a single variant opens in the viewer
  // second run: names stay unique
  assert.equal(ok(h.call('aeCompVariant', { compId: src.id, targets: [reels] })).variants[0].name, 'Main - Instagram Reels 2')
  // several targets in one undo group
  const b4 = h.log.begin
  d = ok(h.call('aeCompVariant', { compId: src.id, targets: [T('square', 'Square 1:1', 1080, 1080), T('portrait45', 'Portrait 4:5', 1080, 1350)], mode: 'fill' }))
  assert.equal(h.log.begin, b4 + 1)
  near(scaleOf(h.items.find(i => i.id === d.variants[0].id).layer(1))[0], 100)
  near(scaleOf(h.items.find(i => i.id === d.variants[1].id).layer(1))[0], 125)
  // fit with blurred backdrop
  d = ok(h.call('aeCompVariant', { compId: src.id, targets: [reels], mode: 'fit' }))
  v = d.variants[0]; vc = h.items.find(i => i.id === v.id)
  assert.equal(v.blurFill, true); assert.equal(vc.numLayers, 2)
  const top = vc.layer(1), back = vc.layer(2)
  assert.equal(top.name, 'Main'); near(scaleOf(top)[0], 56.25); assert.equal(back.name, 'Blur fill'); near(scaleOf(back)[0], 177.7777777, 1e-4)
  const fx = back.effects.property(1)
  assert.equal(fx.matchName, 'ADBE Gaussian Blur 2'); assert.equal(fx.property(1).value, 96); assert.equal(fx.property(3).value, 1)
  // fit without the blur, and fit where nothing overflows
  const nb = ok(h.call('aeCompVariant', { compId: src.id, targets: [reels], mode: 'fit', blurFill: false })).variants[0]
  assert.equal(h.items.find(i => i.id === nb.id).numLayers, 1)
  const same = ok(h.call('aeCompVariant', { compId: src.id, targets: [T('hd', 'HD', 1280, 720)], mode: 'fit' })).variants[0]
  assert.equal(same.blurFill, false); near(same.scale, 66.6666667, 1e-4)
  // every ratio pair: cover reaches all edges, contain stays inside, scale matches the formula
  const sizes = [[1920, 1080], [1080, 1920], [1080, 1080], [1080, 1350], [3840, 2160], [1000, 3000]]
  for (const [sw, sh] of sizes) for (const [dw, dh] of sizes) {
    const hh = build(); const s = hh.comp('Src', sw, sh, 30, 5); hh.project.activeItem = s
    for (const mode of ['fill', 'fit']) {
      const r = ok(hh.call('aeCompVariant', { compId: src.id, targets: [T('t', 'T', dw, dh)], mode, blurFill: false, open: false })).variants[0]
      const L = hh.items.find(i => i.id === r.id).layer(1)
      const sc = scaleOf(L)[0] / 100
      const want = mode === 'fill' ? Math.max(dw / sw, dh / sh) : Math.min(dw / sw, dh / sh)
      near(sc, want, 1e-9)
      if (mode === 'fill') assert.ok(sw * sc >= dw - 1e-6 && sh * sc >= dh - 1e-6)
      else assert.ok(sw * sc <= dw + 1e-6 && sh * sc <= dh + 1e-6)
      deq(posOf(L), [dw / 2, dh / 2])
    }
  }
  // safe zone drawn into each variant when asked
  d = ok(h.call('aeCompVariant', { compId: src.id, targets: [reels], safeZone: true }))
  vc = h.items.find(i => i.id === d.variants[0].id)
  assert.equal(vc.numLayers, 2); assert.ok(vc.layer(1).name.startsWith('Nimbus Safe Zone'))
  // no comp open
  h = build(); bad(h.call('aeCompVariant', { targets: [reels] }), /open a composition/)
  bad(h.call('aeCompVariant', { targets: [] }), /no target/)

  // ---- variants: deep method (duplicate + Reframe null)
  h = build()
  const deepSrc = h.comp('Deep', 1920, 1080, 30, 10)
  const text = h.makeLayer(deepSrc, 'av', 'Title', null); deepSrc._layers.unshift(text)
  const child = h.makeLayer(deepSrc, 'av', 'Child', null); deepSrc._layers.unshift(child)
  const lockedL = h.makeLayer(deepSrc, 'av', 'Locked', null, { locked: true }); deepSrc._layers.unshift(lockedL)
  const cam = h.makeLayer(deepSrc, 'camera', 'Camera 1', null); deepSrc._layers.unshift(cam)
  child.parent = text
  h.project.activeItem = deepSrc
  d = ok(h.call('aeCompVariant', { compId: deepSrc.id, targets: [reels], method: 'deep', mode: 'fill' }))
  v = d.variants[0]; vc = h.items.find(i => i.id === v.id)
  assert.equal(v.method, 'deep'); assert.equal(vc.width, 1080); assert.equal(vc.height, 1920); assert.equal(v.verified, true)
  assert.equal(vc.name, 'Deep - Instagram Reels'); assert.equal(deepSrc.width, 1920)      // the source is untouched
  const nul = vc._layers.find(L => L.name === 'Reframe')
  assert.ok(nul); deq(posOf(nul), [540, 960]); deq(nul.transform.property('ADBE Anchor Point').value, [960, 540]); near(scaleOf(nul)[0], 177.7777777, 1e-4)
  const byName = n => vc._layers.find(L => L.name === n)
  assert.equal(byName('Title').parent, nul); assert.equal(byName('Locked').parent, nul)
  assert.equal(byName('Locked').locked, true)                                            // relocked
  assert.equal(byName('Child').parent, byName('Title'))                                  // already parented: left alone
  assert.equal(byName('Camera 1').parent, null)                                          // cameras are not moved
  assert.ok(v.warnings.some(w => /Camera 1/.test(w)))
  assert.equal(deepSrc._layers.every(L => L.name !== 'Reframe'), true)
  // fit deep
  d = ok(h.call('aeCompVariant', { compId: deepSrc.id, targets: [reels], method: 'deep', mode: 'fit' }))
  near(scaleOf(h.items.find(i => i.id === d.variants[0].id)._layers.find(L => L.name === 'Reframe'))[0], 56.25)

  // ---- safe zones: pixel rectangles, guide flags, one guide at a time, hide, toggle
  h = build()
  const sc = h.comp('Vert', 1080, 1920, 30, 5); h.project.activeItem = sc
  d = ok(h.call('aeCompSafeZone', { show: true, safe: SAFE_REELS, label: 'Instagram Reels' }))
  deq(d.rect, { x: 65, y: 269, w: 885, h: 1171 }); assert.equal(d.shown, true)
  assert.equal(sc.numLayers, 1)
  const g = sc.layer(1)
  assert.equal(g.name, 'Nimbus Safe Zone - Instagram Reels'); assert.equal(g.guideLayer, true); assert.equal(g.locked, true); assert.equal(g.shy, true)
  deq(posOf(g), [0, 0]); assert.equal(g.transform.property('ADBE Opacity').value, 55)
  const groups = g.vectors.kids
  deq(groups.map(x => x.name), ['Top', 'Bottom', 'Left', 'Right', 'Safe box'])
  const rect = (grp) => { const r = grp.property('ADBE Vectors Group').property('ADBE Vector Shape - Rect'); return { size: r.property('ADBE Vector Rect Size').value, pos: r.property('ADBE Vector Rect Position').value } }
  deq(rect(groups[0]), { size: [1080, 269], pos: [540, 134.5] })
  deq(rect(groups[1]), { size: [1080, 480], pos: [540, 1680] })
  deq(rect(groups[2]), { size: [65, 1171], pos: [32.5, 269 + 585.5] })
  deq(rect(groups[3]), { size: [130, 1171], pos: [1015, 269 + 585.5] })
  deq(rect(groups[4]), { size: [885, 1171], pos: [65 + 442.5, 269 + 585.5] })
  assert.equal(groups[4].property('ADBE Vectors Group').property('ADBE Vector Graphic - Stroke').property('ADBE Vector Stroke Width').value, 4)
  // showing again replaces, never stacks
  ok(h.call('aeCompSafeZone', { show: true, safe: { top: 0.1, bottom: 0.1, left: 0.1, right: 0.1 }, label: 'Other' }))
  assert.equal(sc.numLayers, 1); assert.equal(sc.layer(1).name, 'Nimbus Safe Zone - Other')
  // another comp size scales the same fractions
  const wide = h.comp('Wide', 1920, 1080, 30, 5)
  d = ok(h.call('aeCompSafeZone', { compId: wide.id, show: true, safe: { top: 0.05, bottom: 0.05, left: 0.05, right: 0.05 } }))
  deq(d.rect, { x: 96, y: 54, w: 1728, h: 972 })
  // hide (the guide is locked: unlocked first), toggle
  d = ok(h.call('aeCompSafeZone', { show: false })); assert.equal(d.removed, 1); assert.equal(sc.numLayers, 0)
  assert.equal(ok(h.call('aeCompSafeZone', { show: false })).removed, 0)
  assert.equal(ok(h.call('aeCompSafeZone', { show: 'toggle', safe: SAFE_REELS })).shown, true)
  assert.equal(ok(h.call('aeCompSafeZone', { show: 'toggle', safe: SAFE_REELS })).shown, false)
  bad(h.call('aeCompSafeZone', { show: true }), /fractions/)

  // ---- settings
  h = build()
  const st = h.comp('Set', 1920, 1080, 30, 10); h.project.activeItem = st
  d = ok(h.call('aeCompSettings', { width: 1080, height: 1350, fps: 60, duration: 15, bg: [0.2, 0.2, 0.2], name: 'Renamed' }))
  deq([st.width, st.height, st.frameRate, st.duration, st.name], [1080, 1350, 60, 15, 'Renamed']); assert.equal(d.verified, true)
  deq(st.bgColor, [0.2, 0.2, 0.2]); deq(d.changed, ['name', 'width', 'height', 'fps', 'bg', 'duration'])
  bad(h.call('aeCompSettings', {}), /nothing to change/)
  bad(h.call('aeCompSettings', { fps: 200 }), /frame rate/)
  assert.equal(h.log.begin, h.log.end)
  // work area to the layer span (guide layers ignored)
  const l1 = h.makeLayer(st, 'av', 'One', null, { startTime: 2 }); l1._out = 6; st._layers.unshift(l1)
  const l2 = h.makeLayer(st, 'av', 'Two', null, { startTime: 4 }); l2._out = 9; st._layers.unshift(l2)
  const gl = h.makeLayer(st, 'shape', 'Nimbus Safe Zone', null, { startTime: 0 }); gl._out = 15; st._layers.unshift(gl)
  d = ok(h.call('aeCompSettings', { workToLayers: true }))
  assert.equal(st.workAreaStart, 2); assert.equal(st.workAreaDuration, 7); assert.equal(d.workEnd, 9)
  // trim comp to the work area: layers shift so the work area starts at 0
  d = ok(h.call('aeCompSettings', { trimToWork: true }))
  assert.equal(st.duration, 7); assert.equal(st.workAreaStart, 0); assert.equal(st.workAreaDuration, 7)
  assert.equal(l1.startTime, 0); assert.equal(l2.startTime, 2); assert.equal(l1.outPoint, 4)
  // trimming with the work area at 0 only shortens
  st.workAreaStart = 0; st.workAreaDuration = 3
  ok(h.call('aeCompSettings', { trimToWork: true })); assert.equal(st.duration, 3); assert.equal(l2.startTime, 2)
  // a comp with no layers cannot be fitted
  const empty = h.comp('Empty', 100, 100, 30, 5)
  bad(h.call('aeCompSettings', { compId: empty.id, workToLayers: true }), /no layers/)

  // ---- read back
  h = build(); const ic = h.comp('Info', 640, 360, 24, 3)
  d = ok(h.call('aeCompInfo', { compId: ic.id })); deq([d.name, d.width, d.height, d.fps, d.duration, d.workEnd], ['Info', 640, 360, 24, 3, 3])
  bad(h.call('aeCompInfo', { compId: 12345 }), /no comp/)
  bad(h.call('aeCompInfo', {}), /open a composition/)

  // ---- remove: scratch only
  h = build()
  const k1 = h.comp('Nimbus Smoke 9x16', 1080, 1920, 30, 5), k2 = h.comp('Client Work', 1920, 1080, 30, 5)
  d = ok(h.call('aeCompRemove', { ids: [k1.id, k2.id, 999], namePrefix: 'Nimbus Smoke' }))
  deq(d.removed, ['Nimbus Smoke 9x16']); deq(d.skipped, [k2.id, 999]); assert.equal(h.items.length, 1)

  // ---- capabilities, and the batch round trip
  h = build()
  const caps = ok(JSON.parse(h.ctx.aeCompCaps()))
  for (const k of ['itemByID', 'selection', 'duplicate', 'openInViewer', 'guideLayer', 'addNull', 'gaussianBlur']) assert.equal(caps[k], true, k)
  assert.equal(h.items.length, 0)                                                        // probe comp removed again
  h = build()
  const batch = JSON.parse(h.ctx.aeBatch(JSON.stringify([
    { fn: 'aeCompCreate', args: { specJson: JSON.stringify({ width: 1080, height: 1920, name: 'A' }) } },
    { fn: 'aeCompSettings', args: { specJson: JSON.stringify({ fps: 24 }) } }]), true, 'Nimbus batch'))
  assert.equal(batch.data.results.every(r => r.ok), true)
  assert.equal(h.log.begin, 1)                                                           // one undo step for the whole batch

  console.log('Passed: ae comps')
}

scenarios()
