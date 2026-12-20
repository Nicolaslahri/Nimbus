// host/nimbus/text.jsx against an inline After Effects object model (own fake: TextDocument value semantics, animator tree
// whose references go stale after addProperty, keyed-property rules, app.fonts). Run: node tests/ae_text.cjs
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const STUB = 'function aeSnapshot(optionsJson) { var c = app.project.activeItem; return _aeOk({ comp: { width: c.width, height: c.height, time: c.time }, layers: [] }); }'
const HOST = fs.readFileSync(path.join(dir, '00_core.jsx'), 'utf8') + '\n' + fs.readFileSync(path.join(dir, 'text.jsx'), 'utf8') + '\n' + STUB
const J = v => JSON.parse(JSON.stringify(v))                                  // host values come from another realm
const near = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`)

// ---------------------------------------------------------------- the fake object model

const MATCH_DEFAULTS = {
  'ADBE Text Opacity': 100, 'ADBE Text Position 3D': [0, 0, 0], 'ADBE Text Scale 3D': [100, 100, 100], 'ADBE Text Rotation': 0,
  'ADBE Text Tracking Amount': 0, 'ADBE Text Blur': [0, 0], 'ADBE Text Fill Color': [1, 1, 1, 1],
}
const SELECTOR_PROPS = [['ADBE Text Percent Start', 0], ['ADBE Text Percent End', 100], ['ADBE Text Percent Offset', 0],
  ['ADBE Text Index Start', 0], ['ADBE Text Index End', 0], ['ADBE Text Index Offset', 0]]
const ADVANCED = [['ADBE Text Range Units', 1], ['ADBE Text Range Type2', 1], ['ADBE Text Range Shape', 1], ['ADBE Text Selector Smoothness', 100],
  ['ADBE Text Levels Max Ease', 0], ['ADBE Text Levels Min Ease', 0], ['ADBE Text Randomize Order', 0], ['ADBE Text Random Seed', 0]]
const ALLOWED = {
  'ADBE Text Animators': ['ADBE Text Animator'],
  'ADBE Text Animator Properties': Object.keys(MATCH_DEFAULTS),
  'ADBE Text Selectors': ['ADBE Text Selector'],
  'ADBE Root Vectors Group': ['ADBE Vector Group'],
  'ADBE Vectors Group': ['ADBE Vector Shape - Rect', 'ADBE Vector Graphic - Fill'],
}

class KeyframeEase { constructor(speed, influence) { this.speed = speed; this.influence = influence } }
const KeyframeInterpolationType = { LINEAR: 6612, BEZIER: 6613, HOLD: 6614 }
const ParagraphJustification = { LEFT_JUSTIFY: 7413, CENTER_JUSTIFY: 7415, RIGHT_JUSTIFY: 7414, FULL_JUSTIFY_LASTLINE_LEFT: 7416 }

function makeWorld(opts = {}) {
  const log = { ease: [], setValue: [], setValueAtTime: [], begin: 0, end: 0, staleHits: 0, addProperty: [] }
  const installed = new Set(opts.fonts || ['ArialMT', 'Arial-BoldMT', 'MyriadPro-Regular'])
  const version = opts.version || '26.0x31'

  class TextDocument {
    constructor(o) { Object.assign(this, { text: '', font: 'MyriadPro-Regular', fontSize: 40, applyFill: true, _fill: [1, 1, 1], applyStroke: false, _stroke: [0, 0, 0],
      strokeWidth: 0, tracking: 0, leading: 0, justification: ParagraphJustification.LEFT_JUSTIFY, allCaps: false, fauxBold: false, fauxItalic: false, boxText: false }, o) }
    get fillColor() { if (!this.applyFill) throw new Error('applyFill is false'); return this._fill }
    set fillColor(v) { if (!this.applyFill) throw new Error('applyFill is false'); this._fill = [v[0], v[1], v[2]] }
    get strokeColor() { if (!this.applyStroke) throw new Error('applyStroke is false'); return this._stroke }
    set strokeColor(v) { if (!this.applyStroke) throw new Error('applyStroke is false'); this._stroke = [v[0], v[1], v[2]] }
    clone() { return Object.assign(new TextDocument({}), this, { _fill: [...this._fill], _stroke: [...this._stroke] }) }
  }

  // ---- property tree. A handle is a Proxy that dies when its parent group gets another addProperty (AE does that).
  class Node {
    constructor(matchName, name, parent) { this.matchName = matchName; this.name = name || matchName; this._parent = parent || null; this._kids = []; this._gen = 0 }
    get parentProperty() { return this._parent }
    get numProperties() { return this._kids.length }
    get propertyIndex() { return this._parent ? this._parent._kids.indexOf(this) + 1 : 0 }
    get numKeys() { return 0 }
    property(x) {
      const n = typeof x === 'number' ? this._kids[x - 1] : this._kids.find(k => k.matchName === x || k.name === x)
      return n ? handle(n) : null
    }
    canAddProperty(m) { return (ALLOWED[this.matchName] || []).includes(m) }
    addProperty(m) {
      log.addProperty.push(m)
      if (!this.canAddProperty(m)) throw new Error(`cannot add ${m} to ${this.matchName}`)
      const n = makeChild(m, this)
      if (opts.insertTop && this.matchName === 'ADBE Vectors Group') this._kids.unshift(n); else this._kids.push(n)   // AE may insert new shape items on top
      this._gen++                                             // every earlier handle onto a child of this group is now invalid
      return handle(n)
    }
    remove() { this._parent._kids.splice(this._parent._kids.indexOf(this), 1); this._parent._gen++ }
  }
  class Prop extends Node {
    constructor(matchName, value, parent) { super(matchName, matchName, parent); this._value = value; this._keys = []; this.expression = ''; this.expressionError = '' }
    get numKeys() { return this._keys.length }
    get value() {
      const e = this.expression, m1 = /\[x1 - x0, ([\d.]+)\]$/.exec(e), m2 = /\[x1 - x0 \+ (\d+), y1 - y0 \+ (\d+)\]$/.exec(e)   // a stand-in for the expression engine
      if (m1) return [100, Number(m1[1])]
      if (m2) return [100 + Number(m2[1]), 40 + Number(m2[2])]
      return this.numKeys ? this.valueAtTime(0) : (this._value instanceof TextDocument ? this._value.clone() : Array.isArray(this._value) ? [...this._value] : this._value) }
    setValue(v) {
      if (this.numKeys) throw new Error('setValue on a keyed property; use setValueAtTime')
      log.setValue.push([this.matchName, v])
      this._value = v instanceof TextDocument ? v.clone().__subst() : Array.isArray(v) ? [...v] : v
    }
    setValueAtTime(t, v) {
      log.setValueAtTime.push([this.matchName, t, v])
      const i = this._keys.findIndex(k => Math.abs(k.t - t) < 1e-9)
      const key = { t, v: v instanceof TextDocument ? v.clone().__subst() : Array.isArray(v) ? [...v] : v, interp: ['linear', 'linear'], ease: null }
      if (i >= 0) this._keys[i] = key; else { this._keys.push(key); this._keys.sort((a, b) => a.t - b.t) }
    }
    valueAtTime(t) {
      const ks = this._keys
      if (!ks.length) return this.value
      let k = ks[0]; for (const x of ks) if (x.t <= t) k = x
      return k.v instanceof TextDocument ? k.v.clone() : k.v
    }
    nearestKeyIndex(t) { let b = 1, d = Infinity; this._keys.forEach((k, i) => { if (Math.abs(k.t - t) < d) { d = Math.abs(k.t - t); b = i + 1 } }); return b }
    setInterpolationTypeAtKey(i, a, b) { this._keys[i - 1].interp = [a, b] }
    // Documented: a spatial property (layer Position / Anchor Point) takes ONE KeyframeEase, others one per dimension, colours none.
    get isSpatial() { return this.matchName === 'ADBE Position' || this.matchName === 'ADBE Anchor Point' }
    setTemporalEaseAtKey(i, a, b) {
      const want = this.isSpatial ? 1 : Array.isArray(this._value) ? this._value.length : 1
      log.ease.push([this.matchName, a.length])
      if (a.length !== want) throw new Error(`ease needs ${want} entries`)
      this._keys[i - 1].ease = [a, b]
    }
  }
  TextDocument.prototype.__subst = function () { if (!installed.has(this.font)) this.font = 'MyriadPro-Regular'; return this }

  function makeChild(m, parent) {
    if (m === 'ADBE Text Animator') {
      const an = new Node(m, 'Animator 1', parent)
      an._kids.push(new Node('ADBE Text Selectors', 'Selectors', an), new Node('ADBE Text Animator Properties', 'Properties', an))
      if (opts.preseededSelector) an._kids[0]._kids.push(makeChild('ADBE Text Selector', an._kids[0]))
      return an
    }
    if (m === 'ADBE Text Selector') {
      const s = new Node(m, 'Range Selector 1', parent)
      for (const [mm, v] of SELECTOR_PROPS) s._kids.push(new Prop(mm, v, s))
      const adv = new Node('ADBE Text Range Advanced', 'Advanced', s)
      for (const [mm, v] of ADVANCED) adv._kids.push(new Prop(mm, v, adv))
      s._kids.push(adv)
      return s
    }
    if (m === 'ADBE Vector Group') {
      const g = new Node(m, 'Group 1', parent); g._kids.push(new Node('ADBE Vectors Group', 'Contents', g))
      const gt = new Node('ADBE Vector Transform Group', 'Transform', g)
      gt._kids.push(new Prop('ADBE Vector Anchor', [0, 0], gt), new Prop('ADBE Vector Position', [0, 0], gt), new Prop('ADBE Vector Scale', [100, 100], gt))
      g._kids.push(gt); return g
    }
    if (m === 'ADBE Vector Shape - Rect') {
      const r = new Node(m, 'Rectangle Path 1', parent)
      r._kids.push(new Prop('ADBE Vector Rect Size', [100, 100], r), new Prop('ADBE Vector Rect Position', [0, 0], r), new Prop('ADBE Vector Rect Roundness', 0, r)); return r
    }
    if (m === 'ADBE Vector Graphic - Fill') { const f = new Node(m, 'Fill 1', parent); f._kids.push(new Prop('ADBE Vector Fill Color', [1, 0, 0, 1], f)); return f }
    return new Prop(m, JSON.parse(JSON.stringify(MATCH_DEFAULTS[m] ?? 0)), parent)
  }

  function handle(node) {
    const born = node._parent ? node._parent._gen : 0
    return new Proxy(node, {
      get(t, k) {
        if (t._parent && t._parent._gen !== born) { log.staleHits++; throw new Error('Object is invalid') }
        const v = Reflect.get(t, k, t)
        return typeof v === 'function' ? v.bind(t) : v
      },
      set(t, k, v) {
        if (t._parent && t._parent._gen !== born) { log.staleHits++; throw new Error('Object is invalid') }
        t[k] = v; return true
      },
    })
  }

  // ---- layers and comps
  class AVLayer {}
  class TextLayer extends AVLayer {}
  class ShapeLayer extends AVLayer {}
  function baseLayer(Cls, comp, name) {
    const l = new Cls()
    l._comp = comp; l.name = name; l._start = 0; l._in = comp.time; l._out = comp.duration
    l.root = new Node('root', 'root', null)
    const tr = new Node('ADBE Transform Group', 'Transform', l.root)
    for (const [m, v] of [['ADBE Anchor Point', [0, 0, 0]], ['ADBE Position', [comp.width / 2, comp.height / 2, 0]], ['ADBE Scale', [100, 100, 100]], ['ADBE Opacity', 100]]) tr._kids.push(new Prop(m, v, tr))
    l.root._kids.push(tr)
    return l
  }
  function finishLayer(l) {
    Object.defineProperty(l, 'index', { get: () => l._comp._layers.indexOf(l) + 1 })
    Object.defineProperty(l, 'startTime', { get: () => l._start, set: v => { l._in += v - l._start; l._out += v - l._start; l._start = v } })
    Object.defineProperty(l, 'inPoint', { get: () => l._in, set: v => { l._in = v } })
    Object.defineProperty(l, 'outPoint', { get: () => l._out, set: v => { l._out = v } })
    l.property = x => l.root.property(x)
    l.moveAfter = o => { const a = l._comp._layers; a.splice(a.indexOf(l), 1); a.splice(a.indexOf(o) + 1, 0, l) }
    l.moveBefore = o => { const a = l._comp._layers; a.splice(a.indexOf(l), 1); a.splice(a.indexOf(o), 0, l) }
    return l
  }
  function textLayer(comp, text, boxSize) {
    const l = baseLayer(TextLayer, comp, text)
    const tp = new Node('ADBE Text Properties', 'Text', l.root)
    const doc = new TextDocument({ text, boxText: !!boxSize })
    tp._kids.push(new Prop('ADBE Text Document', doc, tp), new Node('ADBE Text Animators', 'Animators', tp))
    l.root._kids.push(tp)
    l.sourceRectAtTime = () => {
      const d = tp._kids[0]._keys.length ? tp._kids[0]._keys[0].v : tp._kids[0]._value
      const w = boxSize ? boxSize[0] : d.text.length * d.fontSize * 0.55, h = boxSize ? boxSize[1] : d.fontSize * 1.2
      const j = d.justification
      const left = j === ParagraphJustification.CENTER_JUSTIFY ? -w / 2 : j === ParagraphJustification.RIGHT_JUSTIFY ? -w : 0
      return { left, top: -d.fontSize * 0.9, width: w, height: h }
    }
    return finishLayer(l)
  }
  function makeComp(o = {}) {
    const comp = Object.assign({ width: 1080, height: 1920, duration: 20, time: 1, frameRate: 30, _layers: [], selectedLayers: [] }, o)
    Object.setPrototypeOf(comp, CompItem.prototype)
    const ins = l => { comp._layers.unshift(l); return l }
    comp.layers = {
      addText: t => ins(textLayer(comp, t)),
      addBoxText: (size, t) => { if (!Array.isArray(size)) throw new Error('size'); return ins(textLayer(comp, t, size)) },
      addShape: () => {
        const l = baseLayer(ShapeLayer, comp, 'Shape Layer 1')
        l.root._kids.push(new Node('ADBE Root Vectors Group', 'Contents', l.root))
        return ins(finishLayer(l))
      },
    }
    Object.defineProperty(comp, 'numLayers', { get: () => comp._layers.length })
    comp.layer = i => comp._layers[i - 1]
    return comp
  }
  class CompItem {}
  const app = {
    version, project: { activeItem: null, file: null, items: { addComp: (n, w, h, pa, d, f) => { const c = makeComp({ width: w, height: h, duration: d, time: 0 }); c.remove = () => {}; return c } } }, fonts: opts.noFonts ? undefined : {
      getFontsByPostScriptName: n => installed.has(n) ? [{ postScriptName: n }] : [],
      missingOrSubstitutedFonts: (opts.missing || []).map(n => ({ postScriptName: n })),
    },
    beginUndoGroup: () => { log.begin++ }, endUndoGroup: () => { log.end++ }, beginSuppressDialogs: () => {}, endSuppressDialogs: () => {},
  }
  if (opts.usedFonts) app.project.usedFonts = opts.usedFonts
  const ctx = { app, CompItem, TextLayer, ShapeLayer, AVLayer, KeyframeEase, KeyframeInterpolationType, ParagraphJustification, $: { os: 'Windows' } }
  vm.runInNewContext(HOST, ctx)
  const comp = makeComp(opts.comp)
  app.project.activeItem = comp
  const call = (fn, spec) => J(JSON.parse(ctx.aeDispatch(fn, JSON.stringify(spec === undefined ? {} : spec))))
  return { app, comp, ctx, log, call, installed, textLayer, makeComp }
}
const ok = r => { assert.equal(r.success, true, JSON.stringify(r)); return r.data }

// ---------------------------------------------------------------- tests

const tests = []
const test = (name, fn) => tests.push([name, fn])

test('add text: one whole TextDocument write, style read back, one undo group', () => {
  const w = makeWorld()
  const d = ok(w.call('aeTextAdd', { text: 'Hello', name: 'T', fontSize: 80, fill: [1, 0.83, 0], justify: 'center', allCaps: true,
    stroke: [0, 0, 0], strokeWidth: 4, tracking: 25, leading: 90, font: 'Arial-BoldMT', start: 2, duration: 5, place: { pos: [540, 960] } }))
  assert.equal(d.verified, true)
  assert.equal(d.font, 'Arial-BoldMT')
  assert.equal(d.fontSubstituted, false)
  assert.equal(d.text, 'Hello')
  assert.deepEqual(J(d.fill), [1, 0.83, 0])
  const l = w.comp.layer(1)
  assert.equal(l.name, 'T')
  near(l.inPoint, 2); near(l.outPoint, 7)
  assert.deepEqual(J(l.property('ADBE Transform Group').property('ADBE Position').value), [540, 960, 0])
  const doc = l.property('ADBE Text Properties').property('ADBE Text Document').value
  assert.equal(doc.fontSize, 80); assert.equal(doc.allCaps, true); assert.equal(doc.tracking, 25); assert.equal(doc.strokeWidth, 4)
  assert.equal(doc.justification, w.ctx.ParagraphJustification.CENTER_JUSTIFY)
  assert.equal(w.log.setValue.filter(x => x[0] === 'ADBE Text Document').length, 1, 'a TextDocument is written once, whole')
  assert.equal(w.log.begin, 1); assert.equal(w.log.end, 1)
})

test('add text: the rupee sign survives JSON, box text uses addBoxText', () => {
  const w = makeWorld()
  const d = ok(w.call('aeTextAdd', JSON.stringify({ text: '₹499', name: 'P', box: [800, 300] })))
  assert.equal(d.text, '₹499')
  assert.equal(d.text.charCodeAt(0), 0x20b9)
  assert.equal(w.comp.layer(1).property('ADBE Text Properties').property('ADBE Text Document').value.boxText, true)
})

test('add text: a missing font falls back, then warns when nothing is installed', () => {
  const w = makeWorld()
  let d = ok(w.call('aeTextAdd', { text: 'x', font: 'GhostSans-Bold', fallbackFonts: ['ArialMT'] }))
  assert.equal(d.font, 'ArialMT'); assert.ok(d.warnings.some(x => /GhostSans-Bold is not installed; using ArialMT/.test(x)), d.warnings.join('|'))
  d = ok(w.call('aeTextAdd', { text: 'y', font: 'GhostSans-Bold', fallbackFonts: ['AlsoGhost'] }))
  assert.equal(d.font, 'MyriadPro-Regular'); assert.ok(d.warnings.some(x => /keeping the default font/.test(x)))
})

test('add text: without app.fonts the substitution is noticed by reading the font back', () => {
  const w = makeWorld({ noFonts: true })
  const d = ok(w.call('aeTextAdd', { text: 'x', font: 'GhostSans-Bold' }))
  assert.equal(d.fontSubstituted, true)
  assert.ok(d.warnings.some(x => /font substituted/.test(x)))
  const w2 = makeWorld({ version: '23.6x1' })              // before app.fonts: same path
  assert.equal(ok(w2.call('aeTextAdd', { text: 'x', font: 'ArialMT' })).fontSubstituted, false)
})

test('bold on a font family with no bold file: faux bold only on the fallback', () => {
  const w = makeWorld({ fonts: ['ArialMT'] })
  ok(w.call('aeTextAdd', { text: 'x', font: 'Arial-BoldMT', fallbackFonts: ['ArialMT'], fauxBoldOnFallback: true }))
  assert.equal(w.comp.layer(1).property('ADBE Text Properties').property('ADBE Text Document').value.fauxBold, true)
  const w2 = makeWorld()
  ok(w2.call('aeTextAdd', { text: 'x', font: 'Arial-BoldMT', fallbackFonts: ['ArialMT'], fauxBoldOnFallback: true }))
  assert.equal(w2.comp.layer(1).property('ADBE Text Properties').property('ADBE Text Document').value.fauxBold, false)
})

test('safe zone: snap to bottom centre, clamp pulls an overflowing layer back inside', () => {
  const w = makeWorld()
  const safe = { top: 192, bottom: 422, left: 54, right: 130 }       // shorts, 1080x1920
  const d = ok(w.call('aeTextAdd', { text: 'HELLO', fontSize: 100, justify: 'center', place: { snap: { h: 'center', v: 'bottom', margin: 20 }, safe } }))
  const r = d.placed.rect
  assert.ok(r.bottom <= 1920 - 422 + 1e-6 && r.left >= 54 && r.right <= 1080 - 130, JSON.stringify(r))
  near(r.bottom, 1920 - 422 - 20)
  // a layer too far right gets shifted in
  const d2 = ok(w.call('aeTextAdd', { text: 'WIDE TEXT', fontSize: 100, justify: 'left', place: { pos: [900, 1000], safe } }))
  assert.equal(d2.placed.clamped, true)
  assert.ok(d2.placed.rect.right <= 1080 - 130 + 1e-6)
})

test('relative placement: price then compare price to its right, bottoms aligned', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { name: 'P', text: '499', fontSize: 100, justify: 'left', place: { pos: [100, 800] } }))
  const d = ok(w.call('aeTextAdd', { name: 'W', text: '699', fontSize: 50, justify: 'left', place: { rel: { to: 'P', side: 'right', gap: 30, align: 'bottom' } } }))
  const p = w.comp.layer(2)
  const pr = p.sourceRectAtTime(); near(d.placed.rect.left, 100 + pr.left + pr.width + 30)
  near(d.placed.rect.bottom, 800 - 90 + pr.height)
})

test('aeTextSet: size factor, colour, new text; keyed source text goes through setValueAtTime', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'One', name: 'T', fontSize: 80 }))
  let d = ok(w.call('aeTextSet', { layers: 'selected', sizeFactor: 1.25, fill: [1, 0, 0], text: 'Two' }))
  assert.equal(d.verified, true)
  assert.equal(d.layers[0].info.fontSize, 100); assert.equal(d.layers[0].info.text, 'Two'); assert.deepEqual(J(d.layers[0].info.fill), [1, 0, 0])
  // key the source text, then change it: a plain setValue would throw
  const prop = w.comp.layer(1).property('ADBE Text Properties').property('ADBE Text Document')
  prop.setValueAtTime(0, prop.value)
  w.log.setValue.length = 0
  d = ok(w.call('aeTextSet', { layers: [1], text: 'Three', time: 0 }))
  assert.equal(d.layers[0].info.text, 'Three')
  assert.equal(w.log.setValue.filter(x => x[0] === 'ADBE Text Document').length, 0)
  assert.ok(w.log.setValueAtTime.some(x => x[0] === 'ADBE Text Document' && x[2].text === 'Three'))
})

test('aeTextSet: no text layer is a plain error', () => {
  const w = makeWorld()
  const r = w.call('aeTextSet', { layers: 'selected', text: 'x' })
  assert.equal(r.success, false); assert.match(r.error, /no text layer/)
})

test('aeTextRead: text, font, colour and the animator tree', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'Read me', name: 'R', fontSize: 60, fill: [0, 1, 0], font: 'ArialMT' }))
  ok(w.call('aeTextAnimate', { layer: 'R', animators: [{ props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: { start: 10 } }] }))
  const d = ok(w.call('aeTextRead', { layers: 'selected' }))
  const row = d.layers[0]
  assert.equal(row.text, 'Read me'); assert.equal(row.font, 'ArialMT'); assert.deepEqual(J(row.fill), [0, 1, 0])
  assert.equal(row.animators[0].match, 'ADBE Text Animator')
  assert.equal(row.animators[0].props[0].match, 'ADBE Text Opacity')
})

test('animators: tree of matchNames, stale references are never used', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'Hello world', name: 'A' }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ name: 'Fade up', props: [
    { match: 'ADBE Text Opacity', value: 0 }, { match: 'ADBE Text Position 3D', value: [0, 40, 0] }, { match: 'ADBE Text Scale 3D', value: [50, 50, 100] },
    { match: 'ADBE Text Rotation', value: 20 }, { match: 'ADBE Text Tracking Amount', value: 10 }, { match: 'ADBE Text Blur', value: [8, 8] },
    { match: 'ADBE Text Fill Color', value: [1, 0.8, 0, 1] }], selector: { units: 'percent', basedOn: 'words', shape: 'ramp_up', smoothness: 40, easeHigh: 50, easeLow: -30, randomize: true, seed: 7, start: 0, end: 100 } }] }))
  assert.equal(w.log.staleHits, 0, 'host touched a stale reference')
  assert.equal(d.verified, true, JSON.stringify(d.warnings))
  const an = d.animators[0]
  assert.equal(an.name, 'Fade up')
  assert.deepEqual(an.props.map(p => p.match), ['ADBE Text Opacity', 'ADBE Text Position 3D', 'ADBE Text Scale 3D', 'ADBE Text Rotation', 'ADBE Text Tracking Amount', 'ADBE Text Blur', 'ADBE Text Fill Color'])
  assert.deepEqual(J(an.props[1].value), [0, 40, 0]); assert.deepEqual(J(an.props[6].value), [1, 0.8, 0, 1])
  const sel = an.selectors[0]
  assert.equal(sel.match, 'ADBE Text Selector')
  const adv = Object.fromEntries(sel.advanced.map(a => [a.match, a.value]))
  assert.deepEqual(adv, { 'ADBE Text Range Units': 1, 'ADBE Text Range Type2': 3, 'ADBE Text Range Shape': 2, 'ADBE Text Selector Smoothness': 40,
    'ADBE Text Levels Max Ease': 50, 'ADBE Text Levels Min Ease': -30, 'ADBE Text Randomize Order': 1, 'ADBE Text Random Seed': 7 })
})

test('the fake really invalidates references (so the test above means something)', () => {
  const w = makeWorld()
  const l = w.comp.layers.addText('x')
  const group = l.property('ADBE Text Properties').property('ADBE Text Animators')
  const first = group.addProperty('ADBE Text Animator')
  group.addProperty('ADBE Text Animator')
  assert.throws(() => first.property('ADBE Text Selectors'), /invalid/)
  assert.equal(group.property(1).property('ADBE Text Selectors').matchName, 'ADBE Text Selectors')
})

test('two animators on one layer: first one keeps its props', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'Two', name: 'A' }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', animators: [
    { name: 'a', props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: { start: 0 } },
    { name: 'b', props: [{ match: 'ADBE Text Scale 3D', value: [120, 120, 100] }, { match: 'ADBE Text Rotation', value: 5 }], selector: { start: 0 } }] }))
  assert.equal(d.animators.length, 2); assert.equal(d.animators[0].props.length, 1); assert.equal(d.animators[1].props.length, 2)
  assert.equal(w.log.staleHits, 0)
})

test('selector key timing: percent start keys at the given times, hold and easy interpolation', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'abcdef', name: 'A' }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ props: [{ match: 'ADBE Text Opacity', value: 0 }],
    selector: { units: 'percent', basedOn: 'chars', end: 100, startKeys: [{ t: 1, v: 0, interp: 'linear' }, { t: 1.3, v: 100, interp: 'linear' }] } },
  { props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: { units: 'percent', end: 100, startKeys: [{ t: 2, v: 0, interp: 'easy' }, { t: 3, v: 100, interp: 'easy' }] } },
  { props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: { units: 'index', basedOn: 'words', endKeys: [{ t: 4, v: 0, interp: 'hold' }, { t: 5, v: 3, interp: 'hold' }] } }] }))
  assert.equal(w.log.staleHits, 0)
  const tree = w.comp.layer(1).property('ADBE Text Properties').property('ADBE Text Animators')
  const keysOf = (a, m) => { const s = tree.property(a).property('ADBE Text Selectors').property(1); const p = s.property(m); return p._keys }
  let ks = keysOf(1, 'ADBE Text Percent Start')
  assert.deepEqual(ks.map(k => [k.t, k.v]), [[1, 0], [1.3, 100]])
  assert.equal(ks[0].interp[0], 6612)                                     // linear
  ks = keysOf(2, 'ADBE Text Percent Start')
  assert.equal(ks[0].interp[0], 6613); assert.equal(ks[0].ease[0].length, 1); near(ks[0].ease[0][0].influence, 33.33)
  ks = keysOf(3, 'ADBE Text Index End')                                    // index units use the Index parameters
  assert.deepEqual(ks.map(k => [k.t, k.v]), [[4, 0], [5, 3]]); assert.equal(ks[1].interp[0], 6614)
  assert.equal(tree.property(3).property('ADBE Text Selectors').property(1).property('ADBE Text Range Advanced').property('ADBE Text Range Units').value, 2)
})

test('keyed animator property (tracking in): values keyed over the duration, never setValue on a keyed property', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'Track', name: 'A' }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ props: [{ match: 'ADBE Text Tracking Amount', keys: [{ t: 0, v: 60, interp: 'easy' }, { t: 1, v: 0, interp: 'easy' }] },
    { match: 'ADBE Text Blur', keys: [{ t: 0, v: [30, 30], interp: 'easy' }, { t: 1, v: [0, 0], interp: 'easy' }] }], selector: { start: 0, end: 100 } }] }))
  assert.equal(d.verified, true, JSON.stringify(d.warnings))
  assert.equal(d.animators[0].props[0].numKeys, 2); assert.equal(d.animators[0].props[1].numKeys, 2)
  assert.deepEqual(d.warnings, [])
})

test('a matchName this AE refuses becomes a warning, the rest still lands', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'x', name: 'A' }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ props: [{ match: 'ADBE Text Nonsense', value: 1 }, { match: 'ADBE Text Opacity', value: 0 }], selector: {} }] }))
  assert.ok(d.warnings.some(x => /cannot add ADBE Text Nonsense/.test(x)))
  assert.equal(d.animators[0].props.length, 1)
})

test('a new animator that already holds Range Selector 1 does not get a second selector', () => {
  const w = makeWorld({ preseededSelector: true })
  ok(w.call('aeTextAdd', { text: 'x', name: 'A' }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: { start: 5 } }] }))
  assert.equal(d.animators[0].selectors.length, 1)
  const w2 = makeWorld()
  ok(w2.call('aeTextAdd', { text: 'x', name: 'A' }))
  assert.equal(ok(w2.call('aeTextAnimate', { layer: 'A', animators: [{ props: [], selector: {} }] })).animators[0].selectors.length, 1)
})

test('clear removes old animators first; animating a non-text layer is an error', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'x', name: 'A' }))
  ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ props: [], selector: {} }, { props: [], selector: {} }] }))
  const d = ok(w.call('aeTextAnimate', { layer: 'A', clear: true, animators: [{ props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: {} }] }))
  assert.equal(d.animators.length, 1); assert.equal(d.verified, true)
  ok(w.call('aeTextBox', { target: 'A', name: 'Box' }))
  const r = w.call('aeTextAnimate', { layer: 'Box', animators: [] })
  assert.equal(r.success, false); assert.match(r.error, /not a text layer/)
})

test('aeTextTree reads without changing anything', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'x', name: 'A' }))
  ok(w.call('aeTextAnimate', { layer: 'A', animators: [{ props: [{ match: 'ADBE Text Opacity', value: 0 }], selector: { start: 0, end: 100 } }] }))
  const before = w.log.begin
  const t = ok(w.call('aeTextTree', { layer: 'A' }))
  assert.equal(t.layers[0].animators[0].props[0].match, 'ADBE Text Opacity')
  assert.equal(w.log.begin, before)
})

test('aeTextBox: rectangle follows the text through sourceRectAtTime, padding in the expressions, sits under its target', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'Name', name: 'N' }))
  ok(w.call('aeTextAdd', { text: 'Role', name: 'R' }))
  const d = ok(w.call('aeTextBox', { targets: ['N', 'R'], name: 'LT Box', padding: [28, 14, 40, 10], fill: [0.1, 0.1, 0.1], opacity: 80, roundness: 6 }))
  assert.equal(d.verified, true)
  const box = w.comp._layers.find(l => l.name === 'LT Box')
  const rect = box.property('ADBE Root Vectors Group').property(1).property('ADBE Vectors Group').property(1)
  const size = rect.property('ADBE Vector Rect Size').expression, pos = rect.property('ADBE Vector Rect Position').expression
  assert.match(size, /sourceRectAtTime\(time, false\)/); assert.match(size, /\["N","R"\]/); assert.match(size, /x1 - x0 \+ 68, y1 - y0 \+ 24/)
  assert.match(pos, /\(x0 \+ x1\) \/ 2 \+ 6, \(y0 \+ y1\) \/ 2 \+ -2/)
  assert.equal(rect.property('ADBE Vector Rect Roundness').value, 6)
  assert.equal(box.property('ADBE Transform Group').property('ADBE Opacity').value, 80)
  assert.ok(box.index > w.comp._layers.find(l => l.name === 'N').index, 'box is below the first target')
  assert.equal(w.log.staleHits, 0)
})

test('aeTextBox strike: a thin line through the middle of the compare price, above it', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: '699', name: 'W' }))
  const d = ok(w.call('aeTextBox', { targets: ['W'], kind: 'strike', name: 'S', thickness: 6, yFrac: 0.5, fill: [1, 0, 0] }))
  const strike = w.comp._layers.find(l => l.name === 'S')
  const rect = strike.property('ADBE Root Vectors Group').property(1).property('ADBE Vectors Group').property(1)
  assert.match(rect.property('ADBE Vector Rect Size').expression, /\[x1 - x0, 6\]/)
  assert.match(rect.property('ADBE Vector Rect Position').expression, /y0 \+ \(y1 - y0\) \* 0\.5/)
  assert.ok(strike.index < w.comp._layers.find(l => l.name === 'W').index, 'strike is above the text')
  assert.equal(d.kind, 'strike')
})

test('aeTextBox: a layer name with quotes cannot break out of the expression', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'q', name: 'say "hi"' }))
  ok(w.call('aeTextBox', { targets: ['say "hi"'], name: 'B' }))
  const box = w.comp._layers.find(l => l.name === 'B')
  const e = box.property('ADBE Root Vectors Group').property(1).property('ADBE Vectors Group').property(1).property('ADBE Vector Rect Size').expression
  assert.ok(e.includes('["say \\"hi\\""]'), e)
})

test('aeTextInOut: fade/slide/pop keys at the right times', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'a', name: 'S', start: 2, duration: 4, place: { pos: [500, 900] } }))
  ok(w.call('aeTextAdd', { text: 'b', name: 'P', start: 2, duration: 4 }))
  const d = ok(w.call('aeTextInOut', { layers: ['S'], inKind: 'slide_right', outKind: 'fade', inDur: 0.5, outDur: 0.25, distance: 80 }))
  assert.equal(d.verified, true, JSON.stringify(d.warnings))
  const s = w.comp._layers.find(l => l.name === 'S').property('ADBE Transform Group')
  assert.deepEqual(s.property('ADBE Opacity')._keys.map(k => [k.t, k.v]), [[2, 0], [2.5, 100], [5.75, 100], [6, 0]])
  assert.deepEqual(s.property('ADBE Position')._keys.map(k => [k.t, J(k.v)]), [[2, [420, 900, 0]], [2.5, [500, 900, 0]]])
  ok(w.call('aeTextInOut', { layers: ['P'], inKind: 'pop', outKind: 'none', inDur: 0.5 }))
  const sc = w.comp._layers.find(l => l.name === 'P').property('ADBE Transform Group').property('ADBE Scale')._keys
  assert.deepEqual(sc.map(k => J(k.v)), [[0, 0, 100], [112, 112, 100], [100, 100, 100]])
  near(sc[1].t, 2.3)
})

test('slide on a spatial layer Position uses ONE ease, Scale-like animator properties one per dimension', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'a', name: 'S', start: 1, duration: 3 }))
  const d = ok(w.call('aeTextInOut', { layers: ['S'], inKind: 'slide_up', outKind: 'none' }))
  assert.deepEqual(d.warnings, [], 'a 3-entry ease on Position must not be what the host tries first')
  assert.ok(w.log.ease.some(e => e[0] === 'ADBE Position' && e[1] === 1))
  ok(w.call('aeTextAdd', { text: 'b', name: 'B' }))
  const r = ok(w.call('aeTextAnimate', { layer: 'B', animators: [{ props: [{ match: 'ADBE Text Position 3D', keys: [{ t: 0, v: [0, 40, 0], interp: 'easy' }, { t: 1, v: [0, 0, 0], interp: 'easy' }] }], selector: {} }] }))
  assert.deepEqual(r.warnings, [])
  assert.ok(w.log.ease.some(e => e[0] === 'ADBE Text Position 3D' && e[1] === 3))
})

test('fade keeps the opacity the layer was given (a box is 88 %), in and out', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'x', name: 'T', start: 2, duration: 4 }))
  ok(w.call('aeTextBox', { targets: ['T'], name: 'Box', opacity: 88 }))
  ok(w.call('aeTextInOut', { layers: ['Box'], inKind: 'fade', outKind: 'fade', inDur: 0.5, outDur: 0.25 }))
  const keys = w.comp._layers.find(l => l.name === 'Box').property('ADBE Transform Group').property('ADBE Opacity')._keys
  assert.deepEqual(keys.map(k => [k.t, k.v]), [[2, 0], [2.5, 88], [5.75, 88], [6, 0]])
})

test('box pop scales the rectangle group about its centre, not the layer about the comp origin', () => {
  const w = makeWorld({ insertTop: true })
  ok(w.call('aeTextAdd', { text: 'Buy', name: 'T', start: 1, duration: 3 }))
  const b = ok(w.call('aeTextBox', { targets: ['T'], name: 'Box', fill: [1, 0, 0] }))
  assert.deepEqual(b.warnings, [])
  const box = w.comp._layers.find(l => l.name === 'Box')
  const grp = box.property('ADBE Root Vectors Group').property('ADBE Vector Group')
  const rect = grp.property('ADBE Vectors Group').property('ADBE Vector Shape - Rect')
  assert.match(rect.property('ADBE Vector Rect Size').expression, /x1 - x0/)          // matchName lookup survives items inserted on top
  assert.equal(grp.property('ADBE Vectors Group').property('ADBE Vector Graphic - Fill').property('ADBE Vector Fill Color').value[0], 1)
  const gt = grp.property('ADBE Vector Transform Group')
  assert.match(gt.property('ADBE Vector Anchor').expression, /sourceRectAtTime/)
  assert.equal(gt.property('ADBE Vector Anchor').expression, gt.property('ADBE Vector Position').expression)
  const r = ok(w.call('aeTextInOut', { layers: ['Box'], inKind: 'pop', outKind: 'none', inDur: 0.5 }))
  assert.deepEqual(r.warnings, [])
  assert.deepEqual(gt.property('ADBE Vector Scale')._keys.map(k => J(k.v)), [[0, 0], [112, 112], [100, 100]])
  assert.equal(box.property('ADBE Transform Group').property('ADBE Scale')._keys.length, 0, 'the layer scale (anchor at the comp origin) is not keyed')
})

test('text pop grows from the middle of the text: anchor moved, position compensates, nothing shifts', () => {
  const w = makeWorld()
  ok(w.call('aeTextAdd', { text: 'POP', name: 'P', fontSize: 100, justify: 'left', place: { pos: [300, 700] } }))
  const t = w.comp._layers.find(l => l.name === 'P'), tr = t.property('ADBE Transform Group')
  const before = t.sourceRectAtTime(0)
  ok(w.call('aeTextInOut', { layers: ['P'], inKind: 'pop', outKind: 'none' }))
  const a = J(tr.property('ADBE Anchor Point').value), p = J(tr.property('ADBE Position').value)
  near(a[0], before.left + before.width / 2); near(a[1], before.top + before.height / 2)
  near(p[0], 300 + a[0]); near(p[1], 700 + a[1])
})

test('a start earlier than the comp time still gets its in and out points', () => {
  const w = makeWorld({ comp: { time: 15 } })
  const d = ok(w.call('aeTextAdd', { text: 'x', name: 'E', start: 0.5, duration: 1 }))
  near(d.start, 0.5); near(d.end, 1.5)
})

test('fonts: explicit list, project list, version gate', () => {
  let w = makeWorld({ missing: ['GhostSans-Bold'] })
  let d = ok(w.call('aeTextFonts', { fonts: ['ArialMT', 'GhostSans-Bold'] }))
  assert.deepEqual(J(d.missing), ['GhostSans-Bold']); assert.equal(d.method, 'getFontsByPostScriptName')
  d = ok(w.call('aeTextFonts', {}))
  assert.deepEqual(J(d.missing), ['GhostSans-Bold']); assert.equal(d.method, 'missingOrSubstitutedFonts')
  w = makeWorld({ usedFonts: [{ fontObject: { postScriptName: 'Brand-Bold' }, isSubstitute: true }, { fontObject: { postScriptName: 'ArialMT' }, isSubstitute: false }] })
  d = ok(w.call('aeTextFonts', {}))
  assert.deepEqual(J(d.missing), ['Brand-Bold'])
  w = makeWorld({ version: '23.2x1', noFonts: true })
  ok(w.call('aeTextAdd', { text: 'x', name: 'A', font: 'ArialMT' }))
  d = ok(w.call('aeTextFonts', {}))
  assert.equal(d.method, 'activeComp'); assert.equal(d.used[0].exists, null)
})

test('probe: matchNames present, capability keys registered', () => {
  const w = makeWorld()
  const d = ok(w.call('aeTextProbe', {}))
  assert.equal(d.animator, true)
  for (const m of Object.keys(MATCH_DEFAULTS)) assert.equal(d.animatorProps[m], true, m)
  for (const m of ['ADBE Text Percent Start', 'ADBE Text Index End', 'ADBE Text Range Type2', 'ADBE Text Selector Smoothness']) assert.equal(d.selectorProps[m], true, m)
  assert.equal(d.fontsApi, true)
  assert.equal(w.ctx._aeCap('textAnimators'), true)
  assert.equal(w.ctx._aeCap('textFontsApi'), true)
  assert.equal(w.comp.numLayers, 0, 'the scratch comp is not the active comp and leaves no layers behind')
})

test('batch: add + box + in/out is one undo group', () => {
  const w = makeWorld()
  const steps = [{ fn: 'aeTextAdd', args: { text: 'Rahul', name: 'N' } }, { fn: 'aeTextAdd', args: { text: 'Founder', name: 'R' } },
    { fn: 'aeTextBox', args: { targets: ['N', 'R'], name: 'B' } }, { fn: 'aeTextInOut', args: { layers: ['N', 'R', 'B'], inKind: 'fade' } }]
  const r = ok(J(JSON.parse(w.ctx.aeBatch(JSON.stringify(steps), true, 'Nimbus lower third'))))
  assert.equal(r.results.every(x => x.ok), true, JSON.stringify(r))
  assert.equal(w.log.begin, 1); assert.equal(w.log.end, 1)
  assert.equal(w.comp.numLayers, 3)
})

test('a throw inside the group still closes the undo group', () => {
  const w = makeWorld()
  const r = w.call('aeTextAdd', { text: 'x', name: 'T', place: { rel: { to: 'no such layer' } } })
  assert.equal(r.success, false); assert.match(r.error, /no layer named "no such layer"/)
  assert.equal(w.log.begin, 1); assert.equal(w.log.end, 1)
})

// `node tests/ae_text.cjs --steps '{"comp":{...}}' < steps.json`: run Python-built aeBatch steps through the fake (tests/test_ae_text.py)
if (process.argv[2] === '--steps') {
  const o = JSON.parse(process.argv[3] || '{}')
  const w = makeWorld(o)
  const input = fs.readFileSync(0, 'utf8')
  const r = ok(J(JSON.parse(w.ctx.aeBatch(input, true, 'Nimbus test'))))
  const layers = w.comp._layers.map(l => ({ index: l.index, name: l.name, type: l.constructor.name, inPoint: l.inPoint, outPoint: l.outPoint,
    text: l.constructor.name === 'TextLayer' ? w.comp.layer(l.index).property('ADBE Text Properties').property('ADBE Text Document').value.text : null,
    tree: l.constructor.name === 'TextLayer' ? J(JSON.parse(w.ctx.aeTextTree(JSON.stringify({ layer: l.index }))).data.layers[0].animators) : null }))
  console.log(JSON.stringify({ result: r, layers, begin: w.log.begin, end: w.log.end, staleHits: w.log.staleHits }))
  process.exit(0)
}

// `--serve`: one fake After Effects, JSON lines in ({fn, args}), JSON lines out (the data, or {"__error": text}); the smoke checks run against it
if (process.argv[2] === '--serve') {
  const w = makeWorld(JSON.parse(process.argv[3] || '{}'))
  const rl = require('node:readline').createInterface({ input: process.stdin })
  rl.on('line', line => {
    const { fn, args } = JSON.parse(line)
    const r = w.call(fn, args)
    console.log(JSON.stringify(r.success ? r.data : { __error: r.error }))
  })
  return
}

let failed = 0
for (const [name, fn] of tests) {
  try { fn(); console.log('ok   ' + name) } catch (e) { failed++; console.log('FAIL ' + name + '\n  ' + (e.stack || e).toString().split('\n').slice(0, 4).join('\n  ')) }
}
console.log(`${tests.length - failed}/${tests.length} passed`)
process.exit(failed ? 1 : 0)
