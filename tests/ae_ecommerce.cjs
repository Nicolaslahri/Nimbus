// host/nimbus/ecommerce.jsx (aeEcomSlots / aeEcomBuild / aeEcomList / aeEcomAdopt / aeEcomDelete) against an inline fake
// After Effects object model: CompItem.duplicate, replaceSource, TextDocument read-modify-write, nested precomps,
// Essential Properties. The fake mirrors the documented API; it proves the host logic, not that real After Effects behaves
// the same (tools/smoke_checks/ae_ecommerce.py checks that live).
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const HOST = fs.readFileSync(path.join(dir, '00_core.jsx'), 'utf8') + '\n' + fs.readFileSync(path.join(dir, 'ecommerce.jsx'), 'utf8')

const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }
const PropertyValueType = { TEXT_DOCUMENT: 6418, TwoD: 6414 }

function world(opts = {}) {
  const log = []
  const copies = []
  const files = new Set(opts.files || ['C:/img/shirt.jpg', 'C:/img/shoe.jpg', 'C:/img/clip.mp4'])
  class File {
    constructor(p) { this.fsName = String(p).replace(/\\/g, '/'); this.name = this.fsName.split('/').pop(); this.length = 99 }
    get exists() { return files.has(this.fsName) }
    get parent() { return { fsName: this.fsName.split('/').slice(0, -1).join('/') } }
    copy(dest) { copies.push([this.fsName, dest.fsName]); files.add(dest.fsName); return true }
  }
  class Folder { constructor(p) { this.fsName = p } }
  class ImportOptions { constructor(f) { this.file = f } }
  let nextId = 1
  const items = []
  class Item {
    constructor(name) { this.id = nextId++; this.name = name; this.comment = ''; this.parentFolder = null }
    remove() { const i = items.indexOf(this); if (i < 0) throw new Error('already removed'); items.splice(i, 1); for (const c of items) if (c instanceof CompItem) c.layersList = c.layersList.filter(l => l.source !== this) }
  }
  class FolderItem extends Item {}
  class FootageItem extends Item { constructor(name, w, h, file) { super(name); this.width = w; this.height = h; this.mainSource = { file } } }
  class Prop {
    constructor(name, matchName, value, o = {}) {
      Object.assign(this, { name, matchName, _v: value, numKeys: 0, expression: '', expressionError: '', canSetExpression: true, propertyType: PropertyType.PROPERTY, keys: [] }, o)
    }
    get value() { return this._v && this._v.__doc ? this._v.clone() : (Array.isArray(this._v) ? this._v.slice() : this._v) }
    setValue(v) { if (this.numKeys > 0) throw new Error('setValue on a keyed property'); this._v = v && v.__doc ? v.clone() : v; if (this.onSet) this.onSet(this._v) }
    setValueAtTime(t, v) { this.timed = (this.timed || 0) + 1; this._v = v && v.__doc ? v.clone() : v; if (this.onSet) this.onSet(this._v) }
    keyTime(k) { return this.keys[k - 1] }
    valueAtTime() { return this._v }
  }
  class Group {
    constructor(name, matchName) { this.name = name; this.matchName = matchName; this.children = []; this.propertyType = PropertyType.NAMED_GROUP }
    get numProperties() { return this.children.length }
    property(k) { return typeof k === 'number' ? this.children[k - 1] : (this.children.find(c => c.matchName === k) || null) }
  }
  class TextDoc {
    constructor(o) { Object.assign(this, { text: '', font: 'Poppins-Bold', fontSize: 80, boxText: false, boxTextSize: [0, 0] }, o); this.__doc = true }
    clone() { return Object.assign(new TextDoc({}), JSON.parse(JSON.stringify(this)), { __doc: true }) }
  }
  class AVLayer extends Group {
    constructor(name, source) {
      super(name, 'ADBE AV Layer')
      Object.assign(this, { source: source || null, enabled: true, comment: '', inPoint: 0 })
      const t = new Group('Transform', 'ADBE Transform Group')
      this.anchor = new Prop('Anchor Point', 'ADBE Anchor Point', [source ? source.width / 2 : 0, source ? source.height / 2 : 0])
      this.scale = new Prop('Scale', 'ADBE Scale', [100, 100])
      t.children.push(this.anchor, new Prop('Position', 'ADBE Position', [540, 960]), this.scale)
      this.children.push(t)
    }
    get width() { return this.source.width }
    get height() { return this.source.height }
    replaceSource(item, fix) { this.source = item; this.replaced = (this.replaced || 0) + 1 }
    sourceRectAtTime() { return { width: this.source ? this.source.width * this.scale._v[0] / 100 : 0, height: 0, left: 0, top: 0 } }
  }
  class TextLayer extends AVLayer {
    constructor(name, doc, o = {}) {
      super(name, null)
      this.doc = new Prop('Source Text', 'ADBE Text Document', new TextDoc(doc))
      if (o.substitute) this.doc.onSet = v => { v.font = o.substitute }
      if (o.keyed) { this.doc.numKeys = 2; this.doc.keys = [0, 1] }
      const tp = new Group('Text', 'ADBE Text Properties')
      tp.children.push(this.doc)
      this.children.push(tp)
    }
    sourceRectAtTime() {
      const d = this.doc._v
      const w = d.text.length * d.fontSize * 0.5
      if (d.boxText) { const lines = Math.max(1, Math.ceil(w / d.boxTextSize[0])); return { width: Math.min(w, d.boxTextSize[0]), height: lines * d.fontSize * 1.2 } }
      return { width: w, height: d.fontSize * 1.2 }
    }
  }
  class CameraLayer extends Group {}
  class LightLayer extends Group {}
  class CompItem extends Item {
    constructor(name, o = {}) { super(name); Object.assign(this, { width: 1080, height: 1920, frameRate: 30, duration: 8, time: 0, renderer: 'ADBE Advanced 3d', layersList: [] }, o); items.push(this); this.parentFolder = app.project.rootFolder }
    get numLayers() { return this.layersList.length }
    layer(i) { return this.layersList[i - 1] }
    add(l) { l.index = this.layersList.length + 1; this.layersList.push(l); return l }
    duplicate() {
      const c = new CompItem(this.name, { width: this.width, height: this.height, frameRate: this.frameRate, duration: this.duration, renderer: this.renderer })
      for (const l of this.layersList) {
        let n
        if (l instanceof TextLayer) { n = new TextLayer(l.name, JSON.parse(JSON.stringify(l.doc._v)), {}); n.doc.onSet = l.doc.onSet; n.doc.numKeys = l.doc.numKeys; n.doc.keys = l.doc.keys }
        else { n = new AVLayer(l.name, l.source); n.scale._v = l.scale._v.slice(); n.anchor._v = l.anchor._v.slice() }
        n.comment = l.comment; n.enabled = l.enabled; n.expressions = l.expressions
        if (l.overrides) { n.overrides = l.overrides.map(o => new Prop(o.name, o.matchName, o._v, { propertyValueType: o.propertyValueType })); const g = new Group('Essential Properties', 'ADBE Layer Overrides'); g.children = n.overrides; n.children.push(g) }
        if (l.exprProp) { const p = n.property('ADBE Transform Group').property('ADBE Position'); p.expression = l.exprProp.expression; p.expressionError = l.exprProp.expressionError }
        c.add(n)
      }
      return c
    }
    openInViewer() { app.project.activeItem = this; log.push('open:' + this.name) }
  }
  const app = {
    version: '26.0x31', fontsMissing: opts.missingFonts || [],
    beginUndoGroup: l => log.push('begin:' + l), endUndoGroup: () => log.push('end'),
    beginSuppressDialogs: () => {}, endSuppressDialogs: () => {},
    preferences: { getPrefAsLong: () => 1 },
    fonts: { missingOrSubstitutedFonts: (opts.missingFonts || []).map(p => ({ postScriptName: p })) },
    project: {
      rootFolder: { name: 'Root' }, file: opts.file === undefined ? new File('D:/Work/Promo.aep') : opts.file, activeItem: null,
      get numItems() { return items.length }, item: i => items[i - 1], itemByID: id => items.find(x => x.id === id),
      save() { log.push('save') }, importFile: io => { const f = new FootageItem(io.file.name, io.file.name.endsWith('.mp4') ? 1920 : 4000, io.file.name.endsWith('.mp4') ? 1080 : 2000, io.file); items.push(f); f.parentFolder = app.project.rootFolder; log.push('import:' + io.file.name); return f },
      items: { addFolder: n => { const f = new FolderItem(n); f.parentFolder = app.project.rootFolder; items.push(f); return f } },
    },
  }
  const ctx = { app, File, Folder, ImportOptions, CompItem, FolderItem, FootageItem, TextLayer, AVLayer, CameraLayer, LightLayer, PropertyType, PropertyValueType, $: { os: 'Windows' } }
  files.add('D:/Work/Nimbus Backups')
  vm.runInNewContext(HOST, ctx)
  // the Folder / File.exists of _aeSnapshot: keep it simple, the snapshot path is covered by ae_core.cjs
  ctx.Folder = class extends Folder { get exists() { return true } create() { return true } }
  const W = { app, ctx, items, log, files, copies, classes: { CompItem, TextLayer, AVLayer, Prop, Group, TextDoc, FootageItem, FolderItem } }
  W.call = (fn, args) => JSON.parse(ctx.aeDispatch(fn, JSON.stringify(args || {})))
  W.mine = () => items.filter(i => i instanceof CompItem)
  return W
}

// A realistic template: Template (bg image placeholder, title box text, price, compare, discount, cta, nested Badge{discount})
function makeTemplate(W, o = {}) {
  const { CompItem, TextLayer, AVLayer, FootageItem } = W.classes
  const solid = new FootageItem('Placeholder', 1000, 1000, null)
  W.items.push(solid)
  const badge = new CompItem('Badge', { width: 400, height: 200 })
  badge.add(new TextLayer('{discount}', { text: '99% OFF', fontSize: 60, font: 'Poppins-Bold' }))
  const tpl = new CompItem('Template', o.comp || {})
  const img = tpl.add(new AVLayer('{image}', solid))
  img.scale._v = [108, 54]            // the placeholder shows a 1080 x 540 box
  if (o.contain) img.comment = 'fit:contain'
  tpl.add(new TextLayer('{title}', { text: 'Product title here', fontSize: 80, boxText: true, boxTextSize: [900, 200] }, { keyed: o.keyedTitle }))
  tpl.add(new TextLayer('{price}', { text: '₹999', fontSize: 120, font: 'Poppins-ExtraBold' }, { substitute: o.priceSubstitute }))
  tpl.add(new TextLayer('{compare}', { text: '₹1999', fontSize: 60 }))
  tpl.add(new TextLayer('{cta}', { text: 'Shop now', fontSize: 70 }))
  const pre = tpl.add(new AVLayer('Badge', badge))
  if (o.expr) { pre.exprProp = { expression: 'thisComp.layer("gone").position', expressionError: 'Layer named gone not found' }; pre.property('ADBE Transform Group').property('ADBE Position').expression = pre.exprProp.expression; pre.property('ADBE Transform Group').property('ADBE Position').expressionError = pre.exprProp.expressionError }
  if (o.video) tpl.add(new AVLayer('{video}', solid))
  return { tpl, badge, solid, img }
}

const row = (handle, o = {}) => ({ handle, n: 1, text: { title: 'Blue Cotton Shirt', price: '₹499', compare: '₹999', discount: '50% OFF', cta: null, ...(o.text || {}) },
  media: { image: 'C:/img/shirt.jpg', video: null, ...(o.media || {}) } })
const build = (W, r, opts) => W.call('aeEcomBuild', { rowJson: r, optionsJson: Object.assign({ template: 'Template', folder: 'Products', shrink: true }, opts || {}) })
const near = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} vs ${b}`)

// ---- 1. slots, including the nested precomp
{
  const W = world(); makeTemplate(W)
  const r = W.call('aeEcomSlots', { optionsJson: { template: 'Template' } })
  assert.equal(r.success, true)
  const names = r.data.slots.map(s => `${s.slot}@${s.comp}`).sort()
  assert.deepEqual(names, ['compare@Template', 'cta@Template', 'discount@Badge', 'image@Template', 'price@Template', 'title@Template'])
  assert.equal(r.data.slots.find(s => s.slot === 'image').kind, 'media')
  assert.equal(r.data.renderer, 'ok')
  // a layer that is not braced is not a slot; a text layer called {image} is not an image slot
  const bad = W.call('aeEcomSlots', { optionsJson: { template: 'nope' } })
  assert.equal(bad.success, false); assert.match(bad.error, /template: no comp named 'nope'/)
}

// ---- 2. one build: duplicate, folder, marker, text via TextDocument, media replace, fit, hide, one undo group
{
  const W = world(); const { tpl } = makeTemplate(W)
  const before = W.items.length
  const r = build(W, row('blue-shirt', { text: { compare: null, discount: null } }))
  assert.equal(r.success, true, r.error)
  const d = r.data
  assert.equal(d.comp.name, 'Template - blue-shirt')
  const made = W.items.find(i => i.name === 'Template - blue-shirt')
  assert.equal(made.parentFolder.name, 'Products')
  assert.equal(made.comment, 'nimbus-ecom:blue-shirt')
  assert.notEqual(made, tpl)
  const L = n => made.layersList.find(l => l.name === n)
  assert.equal(L('{price}').doc._v.text, '₹499')
  assert.equal(L('{price}').doc._v.font, 'Poppins-ExtraBold', 'template font kept')
  assert.equal(L('{price}').doc._v.fontSize, 120, 'template size kept')
  assert.equal(L('{title}').doc._v.text, 'Blue Cotton Shirt')
  assert.equal(L('{cta}').doc._v.text, 'Shop now', 'no cta in the row leaves the template text')
  assert.equal(tpl.layersList.find(l => l.name === '{price}').doc._v.text, '₹999', 'template untouched')
  // hidden when the row has none
  assert.equal(L('{compare}').enabled, false)
  assert.deepEqual(d.hidden.map(h => h.slot).sort(), ['compare', 'discount'])
  // image: imported once, replaceSource, cover: box 1080 x 540, image 4000 x 2000 -> max(0.27, 0.27) = 27%
  const img = L('{image}')
  assert.equal(img.source.name, 'shirt.jpg'); assert.equal(img.replaced, 1)
  near(img.scale._v[0], 27); near(img.scale._v[1], 27)
  assert.equal(JSON.stringify(img.anchor._v), '[2000,1000]', 'anchor re-centred on the new source')
  assert.equal(img.source.parentFolder.name, 'Products')
  // verified, opened, one undo group
  assert.equal(d.verified, true)
  assert.ok(W.log.includes('open:Template - blue-shirt'))
  assert.equal(W.log.filter(x => x.startsWith('begin:')).length, 1)
  assert.equal(W.log.filter(x => x === 'end').length, 1)
  // nothing else leaked into the project: comp + nested badge copy + 1 footage + Products folder
  assert.equal(W.items.length - before, 4)
}

// ---- 3. deep duplicate: the nested precomp is copied per product, texts are independent
{
  const W = world(); const { tpl, badge } = makeTemplate(W)
  const a = build(W, row('one', { text: { discount: '20% OFF' } })).data
  const b = build(W, row('two', { text: { discount: '35% OFF' } })).data
  assert.equal(a.nested, 1); assert.equal(b.nested, 1)
  const ca = W.items.find(i => i.name === 'Template - one'), cb = W.items.find(i => i.name === 'Template - two')
  const na = ca.layersList.find(l => l.name === 'Badge').source, nb = cb.layersList.find(l => l.name === 'Badge').source
  assert.notEqual(na, badge); assert.notEqual(nb, badge); assert.notEqual(na, nb)
  assert.equal(na.name, 'Badge - one'); assert.equal(na.comment, 'nimbus-ecom:one:nested'); assert.equal(na.parentFolder.name, 'Products')
  assert.equal(na.layersList[0].doc._v.text, '20% OFF'); assert.equal(nb.layersList[0].doc._v.text, '35% OFF')
  assert.equal(badge.layersList[0].doc._v.text, '99% OFF', 'the shared template precomp is untouched')
  // the footage import is reused by the second product
  assert.equal(W.log.filter(x => x === 'import:shirt.jpg').length, 1)
  // building the same handle twice makes a uniquely named comp
  const c = build(W, row('one')).data
  assert.equal(c.comp.name, 'Template - one 2')
}

// ---- 4. fit:contain, missing {discount}/{video} layers, video placeholder
{
  const W = world(); makeTemplate(W, { contain: true, video: true })
  const r = build(W, row('x', { media: { video: 'C:/img/clip.mp4' } })).data
  const made = W.items.find(i => i.name === 'Template - x')
  const img = made.layersList.find(l => l.name === '{image}')
  near(img.scale._v[0], 1080 / 4000 * 100 > 540 / 2000 * 100 ? 27 : 27)      // 1080/4000 = 540/2000 = 0.27: both fits agree
  const vid = made.layersList.find(l => l.name === '{video}')
  assert.equal(vid.source.name, 'clip.mp4')
  // placeholder 1000 x 1000 at 100%: cover of a 1920x1080 video = 1000/1080, contain would be 1000/1920
  near(vid.scale._v[0], 1000 / 1080 * 100, 1e-6)
  const W2 = world(); makeTemplate(W2, { video: true })
  build(W2, row('y'))                                                           // no video in the row: the layer is hidden
  assert.equal(W2.items.find(i => i.name === 'Template - y').layersList.find(l => l.name === '{video}').enabled, false)
  // contain on a tall box
  const W3 = world(); const t3 = makeTemplate(W3, { contain: true })
  t3.img.scale._v = [100, 100]                                                  // 1000 x 1000 box
  build(W3, row('z'))
  near(W3.items.find(i => i.name === 'Template - z').layersList.find(l => l.name === '{image}').scale._v[0], 25)   // contain: 1000/4000
  const W4 = world(); makeTemplate(W4)
  build(W4, row('z'))
}

// ---- 5. auto shrink: box text shrinks to fit, short text stays
{
  const W = world(); makeTemplate(W)
  const long = 'A very long product title that will not fit the template box at the size the template author used here'
  const r = build(W, row('long', { text: { title: long } })).data
  const t = W.items.find(i => i.name === 'Template - long').layersList.find(l => l.name === '{title}')
  assert.ok(t.doc._v.fontSize < 80 && t.doc._v.fontSize >= 32, `shrunk to ${t.doc._v.fontSize}`)
  assert.equal(r.shrunk.length, 1); assert.equal(r.shrunk[0].from, 80)
  const rect = t.sourceRectAtTime()
  assert.ok(rect.height <= 200 + 1e-6 && rect.width <= 900, 'fits the box')
  const s = build(W, row('short', { text: { title: 'Tee' } })).data
  assert.equal(s.shrunk.length, 0)
  const off = build(W, row('off', { text: { title: long } }), { shrink: false }).data
  assert.equal(W.items.find(i => i.name === 'Template - off').layersList.find(l => l.name === '{title}').doc._v.fontSize, 80)
  // point text uses a 'maxw:' tag on the layer comment
  const W2 = world(); const m = makeTemplate(W2)
  const pt = m.tpl.layersList.find(l => l.name === '{price}'); pt.comment = 'maxw:300'
  const p = build(W2, row('pt', { text: { price: '₹12,34,567.00 only today' } })).data
  assert.equal(p.shrunk.length, 1); assert.ok(W2.items.find(i => i.name === 'Template - pt').layersList.find(l => l.name === '{price}').doc._v.fontSize < 120)
}

// ---- 6. fail fast: expression error, missing font (substituted on write and listed by the app), Cinema 4D
{
  const W = world(); makeTemplate(W, { expr: true })
  const n = W.items.length
  const r = build(W, row('e')); assert.equal(r.success, true)
  assert.equal(r.data.failed, true)
  assert.match(r.data.problems[0], /expression error on 'Badge'.*Layer named gone not found/)
  assert.equal(W.items.length, n + 2, 'its own comps are removed again (only the Products folder and the footage import stay)')
  assert.equal(W.items.filter(i => /Template - e/.test(i.name)).length, 0)

  const F = world(); makeTemplate(F, { priceSubstitute: 'ArialMT' })
  const f = build(F, row('f')).data
  assert.equal(f.failed, true); assert.match(f.problems.join(' '), /font 'Poppins-ExtraBold' is missing.*ArialMT/)

  const G = world({ missingFonts: ['Poppins-Bold'] }); makeTemplate(G)
  const g = build(G, row('g')).data
  assert.equal(g.failed, true); assert.match(g.problems.join(' '), /font 'Poppins-Bold' is missing or substituted/)

  const C = world(); const ct = makeTemplate(C); ct.tpl.renderer = 'ADBE Calder'
  const c = build(C, row('c')); assert.equal(c.success, false); assert.match(c.error, /^template: .*Cinema 4D/)
  assert.equal(C.items.filter(i => /Template - c/.test(i.name)).length, 0)
  const s = C.call('aeEcomSlots', { optionsJson: { template: 'Template', check: true } })
  assert.equal(s.success, false); assert.match(s.error, /Cinema 4D/)
  const s2 = C.call('aeEcomSlots', { optionsJson: { template: 'Template' } })
  assert.equal(s2.success, true); assert.equal(s2.data.renderer, 'cinema4d')
  // a nested precomp on Cinema 4D counts
  const N = world(); const nt = makeTemplate(N); nt.badge.renderer = 'ADBE Calder'
  assert.equal(build(N, row('n')).success, false)
}

// ---- 7. row-level failure: file missing -> plain error (no 'template:'), nothing left behind
{
  const W = world(); makeTemplate(W)
  const n = W.items.length
  const r = build(W, row('m', { media: { image: 'C:/img/gone.jpg' } }))
  assert.equal(r.success, false); assert.match(r.error, /file not found: C:\/img\/gone.jpg/); assert.doesNotMatch(r.error, /^template:/)
  assert.equal(W.items.length, n + 1, "only the Products folder is left")
  assert.equal(W.log.filter(x => x.startsWith('begin:')).length, W.log.filter(x => x === 'end').length, 'undo group closed on error')
}

// ---- 7b. a mid-build error removes the half-built comps INSIDE the undo group (a removal after endUndoGroup is its own undo step)
{
  const W = world(); makeTemplate(W)
  const removed = []
  const orig = W.classes.CompItem.prototype.remove
  W.classes.CompItem.prototype.remove = function () { removed.push(W.log.filter(x => x.startsWith('begin:')).length - W.log.filter(x => x === 'end').length); return orig.call(this) }
  const r = build(W, row('m2', { media: { image: 'C:/img/gone.jpg' } }))
  W.classes.CompItem.prototype.remove = orig
  assert.equal(r.success, false)
  assert.ok(removed.length >= 1 && removed.every(open => open === 1), 'comps removed while the undo group is still open: ' + removed)
}

// ---- 8. keyed text uses setValueAtTime, never setValue
{
  const W = world(); makeTemplate(W, { keyedTitle: true })
  const r = build(W, row('k'))
  assert.equal(r.success, true, r.error)
  const t = W.items.find(i => i.name === 'Template - k').layersList.find(l => l.name === '{title}')
  assert.equal(t.doc.timed, 2); assert.equal(t.doc._v.text, 'Blue Cotton Shirt')
}

// ---- 9. Essential Properties on a precomp layer
{
  const W = world(); const { tpl, badge } = makeTemplate(W)
  const { Prop } = W.classes
  badge.layersList.length = 0                                  // the Badge precomp now exposes its text as Essential Properties
  badge.add(new W.classes.TextLayer('headline', { text: 'X' }))
  const pre = tpl.layersList.find(l => l.name === 'Badge')
  pre.overrides = [new Prop('{discount}', 'ADBE Slot1', new W.classes.TextDoc({ text: 'OFF', fontSize: 50 }), { propertyValueType: PropertyValueType.TEXT_DOCUMENT }),
                   new Prop('image', 'ADBE Slot2', null, { propertyValueType: 6419 })]
  const g = new W.classes.Group('Essential Properties', 'ADBE Layer Overrides'); g.children = pre.overrides; pre.children.push(g)
  const s = W.call('aeEcomSlots', { optionsJson: { template: 'Template' } }).data.slots.filter(x => x.kind === 'essential')
  assert.deepEqual(s.map(x => x.slot).sort(), ['discount', 'image'])
  const r = build(W, row('ep', { text: { discount: '40% OFF' } })).data
  const made = W.items.find(i => i.name === 'Template - ep').layersList.find(l => l.name === 'Badge')
  assert.equal(made.overrides[0]._v.text, '40% OFF')
  assert.ok(r.warnings.some(w => /Essential Property \{image\}/.test(w)))
}

// ---- 10. list / adopt / delete: only Nimbus comps in Products
{
  const W = world(); makeTemplate(W)
  build(W, row('a')); build(W, row('b'))
  const { CompItem } = W.classes
  const mine = new CompItem('My own comp'); mine.parentFolder = W.items.find(i => i.name === 'Products')       // in Products but not ours
  const elsewhere = new CompItem('Template - elsewhere'); elsewhere.comment = 'nimbus-ecom:elsewhere'            // marker but outside Products
  const l = W.call('aeEcomList', { optionsJson: { folder: 'Products' } }).data.comps
  assert.deepEqual(l.map(c => c.name).sort(), ['Badge - a', 'Badge - b', 'Template - a', 'Template - b'])
  assert.deepEqual(l.filter(c => c.nested).map(c => c.name).sort(), ['Badge - a', 'Badge - b'])
  // a variant made elsewhere gets filed
  const v = new CompItem('Template - a - reels');
  assert.equal(W.call('aeEcomAdopt', { idsJson: [v.id], handle: 'a', folder: 'Products' }).data.adopted, 1)
  assert.equal(v.parentFolder.name, 'Products'); assert.equal(v.comment, 'nimbus-ecom:a:variant')
  const footage = W.items.filter(i => i instanceof W.classes.FootageItem).length
  const ids = W.call('aeEcomList', { optionsJson: { folder: 'Products' } }).data.comps.map(c => c.id)
  ids.push(mine.id, elsewhere.id)                                                                                 // even if asked, these two stay
  const del = W.call('aeEcomDelete', { optionsJson: { folder: 'Products', ids } })
  assert.equal(del.data.removed, 5)
  assert.ok(W.items.includes(mine) && W.items.includes(elsewhere), 'only marker comps inside Products go')
  assert.equal(W.items.filter(i => i instanceof W.classes.FootageItem).length, footage, 'footage stays')
  assert.ok(!W.items.some(i => i.name === 'Template - a'))
}

// ---- 11. snapshot is the project copy: unsaved project is a clear error
{
  const W = world({ file: null }); makeTemplate(W)
  const r = W.call('aeEcomSnapshot', { label: 'product videos' })
  assert.equal(r.success, false); assert.match(r.error, /save the project once first/)
  const V = world(); makeTemplate(V)
  const ok = V.call('aeEcomSnapshot', { label: 'product videos' })
  assert.equal(ok.success, true, ok.error)
  assert.match(ok.data.path, /D:\/Work\/Nimbus Backups\/Promo_\d{8}-\d{6}\.aep$/)
  assert.ok(V.log.includes('save') && V.copies.length === 1)
}

console.log('ae_ecommerce.cjs ok')
