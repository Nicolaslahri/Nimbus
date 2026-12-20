'use strict'
// Shared, versioned fake After Effects object model (FAKE_MODEL_VERSION below) for ExtendScript host tests.
//
//   const { makeApp } = require('./ae_fake.cjs')
//   const fake = makeApp({ version: 26, comps: [{ name: 'Main', layers: [...] }] })
//   const ctx = vm.createContext(fake.globals); fake.bindRealm(ctx); vm.runInContext(hostSource, ctx)
// (tests/ae_host.cjs does exactly that: load(opts) -> { call, app, undoStack, ... }.)
//
// Written from the ExtendScript docs (ae-scripting.docsforadobe.dev). Each behaviour taken from a doc page carries a
// "doc: <page>" comment; each behaviour that is a best guess carries "GUESS[Gnn]" and is listed in
// tests/fixtures/ae_real/README.md, to be confirmed by tools/editing_smoke.py on the Windows laptop.
// The model is deliberately STRICT: 1-based vs 0-based indexes, stale property references, ease array sizes, undo groups
// and display-name lookups all fail loudly here, because they fail (or silently misbehave) in the real application.
//
// Options (all optional): version (26 or "26.0x31"), platform ('win'|'mac', default 'win'), comps [{name,width,height,fps,
// duration,layers:[{type,name,...}]}], items [{kind:'footage'|'folder'|'solid', ...}], prefs {"Section|Key": n},
// scriptingWrite (default true), effects [{matchName,displayName,category,params:[...]}] (added to the built-in set),
// fonts [{postScriptName,familyName,styleName}], templates [output module template names], strict (default true: setValue
// on a keyed property throws, value types are checked), strictGroups (default true: a mutation outside an undo group
// throws), allowDisplayNames (default false: property('Position') is null, matchNames only), expressionValidator
// (node, text, engine) -> error string or '', expressionEvaluator (node, time) -> value, fileInfo {path: footage info},
// files {path: content or {length}} pre-existing files, menuCommands {name: id}, systemResponses {cmd: output}.

const FAKE_MODEL_VERSION = 2   // 2: no Project.dirty by default, mask attributes, camera zoom by comp width, importFile(COMP) returns the comp

// ============================================================================================ enums
// doc: each enum's page ("KeyframeInterpolationType", "PropertyValueType", ...). Numeric values of the three that Adobe
// documents are the real ones (6612..6614, 6212..6214); every other value is arbitrary on purpose, so code that compares
// against a literal number instead of the enum name fails here. GUESS[G01]: only the names are guaranteed to match AE.
function mkEnum(names, base) { const o = {}; names.forEach((n, i) => { o[n] = base + i }); return o }
const ENUMS = {
  KeyframeInterpolationType: { LINEAR: 6612, BEZIER: 6613, HOLD: 6614 },
  PropertyType: { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 },
  PropertyValueType: mkEnum(['NO_VALUE', 'ThreeD_SPATIAL', 'ThreeD', 'TwoD_SPATIAL', 'TwoD', 'OneD', 'COLOR', 'CUSTOM_VALUE',
    'MARKER', 'LAYER_INDEX', 'MASK_INDEX', 'SHAPE', 'TEXT_DOCUMENT'], 7100),
  ParagraphJustification: mkEnum(['LEFT_JUSTIFY', 'CENTER_JUSTIFY', 'RIGHT_JUSTIFY', 'FULL_JUSTIFY_LASTLINE_LEFT',
    'FULL_JUSTIFY_LASTLINE_RIGHT', 'FULL_JUSTIFY_LASTLINE_CENTER', 'FULL_JUSTIFY_LASTLINE_FULL', 'MULTIPLE_JUSTIFICATIONS'], 7200),
  // doc: BlendingMode ("SILHOUETE_ALPHA" really is spelled that way in Adobe's API)
  BlendingMode: mkEnum(['NORMAL', 'DISSOLVE', 'DANCING_DISSOLVE', 'DARKEN', 'MULTIPLY', 'LINEAR_BURN', 'COLOR_BURN',
    'CLASSIC_COLOR_BURN', 'ADD', 'LIGHTEN', 'SCREEN', 'LINEAR_DODGE', 'COLOR_DODGE', 'CLASSIC_COLOR_DODGE', 'OVERLAY',
    'SOFT_LIGHT', 'HARD_LIGHT', 'LINEAR_LIGHT', 'VIVID_LIGHT', 'PIN_LIGHT', 'HARD_MIX', 'DIFFERENCE', 'CLASSIC_DIFFERENCE',
    'EXCLUSION', 'HUE', 'SATURATION', 'COLOR', 'LUMINOSITY', 'STENCIL_ALPHA', 'STENCIL_LUMA', 'SILHOUETE_ALPHA',
    'SILHOUETTE_LUMA', 'ALPHA_ADD', 'LUMINESCENT_PREMUL'], 7300),
  PurgeTarget: mkEnum(['ALL_CACHES', 'UNDO_CACHES', 'SNAPSHOT_CACHES', 'IMAGE_CACHES'], 7400),
  ImportAsType: mkEnum(['COMP', 'COMP_CROPPED_LAYERS', 'FOOTAGE', 'PROJECT'], 7500),
  TrackMatteType: mkEnum(['NO_TRACK_MATTE', 'ALPHA', 'ALPHA_INVERTED', 'LUMA', 'LUMA_INVERTED'], 7600),
  MaskMode: mkEnum(['NONE', 'ADD', 'SUBTRACT', 'INTERSECT', 'LIGHTEN', 'DARKEN', 'DIFFERENCE'], 7700),
  AutoOrientType: mkEnum(['NO_AUTO_ORIENT', 'ALONG_PATH', 'CAMERA_OR_POINT_OF_INTEREST', 'CHARACTER_TOWARD_CAMERA'], 7800),
  LightType: mkEnum(['PARALLEL', 'SPOT', 'POINT', 'AMBIENT'], 7900),
  RQItemStatus: mkEnum(['WILL_CONTINUE', 'NEEDS_OUTPUT', 'UNQUEUED', 'QUEUED', 'RENDERING', 'USER_STOPPED', 'ERR_STOPPED', 'DONE'], 8000),
  PostRenderAction: mkEnum(['NONE', 'IMPORT', 'IMPORT_AND_REPLACE_USAGE', 'SET_PROXY'], 8100),
  LogType: mkEnum(['ERRORS_ONLY', 'ERRORS_AND_SETTINGS', 'ERRORS_AND_PER_FRAME_INFO'], 8200),
  GetSettingsFormat: mkEnum(['STRING', 'STRING_SETTABLE', 'NUMBER', 'NUMBER_SETTABLE', 'SPEC'], 8300),
  PREFType: mkEnum(['PREF_Type_MACHINE_SPECIFIC', 'PREF_Type_MACHINE_INDEPENDENT', 'PREF_Type_MACHINE_SPECIFIC_TEXT',
    'PREF_Type_MACHINE_SPECIFIC_PAINT', 'PREF_Type_MACHINE_INDEPENDENT_OUTPUT', 'PREF_Type_MACHINE_INDEPENDENT_COMPOSITION'], 8400),
  TimeDisplayType: mkEnum(['TIMECODE', 'FRAMES'], 8500),
}
const PVT = ENUMS.PropertyValueType
const KIT = ENUMS.KeyframeInterpolationType
const VT_NAMES = Object.keys(PVT)

// ============================================================================================ small math + helpers
const isNum = (v) => typeof v === 'number' && isFinite(v)
const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)))
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v))
const norm = (p) => String(p).replace(/\\/g, '/')

// Number of values in a property value, by value type (doc: Property object, "propertyValueType").
const DIMS = { MASK_INDEX: 1, LAYER_INDEX: 1, NO_VALUE: 0, ThreeD_SPATIAL: 3, ThreeD: 3, TwoD_SPATIAL: 2, TwoD: 2, OneD: 1, COLOR: 4 }
// doc: Property.setTemporalEaseAtKey: the ease arrays hold one KeyframeEase per dimension; a spatial property has one.
const EASE_DIMS = { ThreeD_SPATIAL: 1, TwoD_SPATIAL: 1, ThreeD: 3, TwoD: 2, OneD: 1, COLOR: 4 }

// affine [a,b,c,d,e,f]: x' = a x + c y + e ; y' = b x + d y + f
const M_ID = [1, 0, 0, 1, 0, 0]
const mmul = (m, n) => [m[0] * n[0] + m[2] * n[1], m[1] * n[0] + m[3] * n[1], m[0] * n[2] + m[2] * n[3], m[1] * n[2] + m[3] * n[3],
  m[0] * n[4] + m[2] * n[5] + m[4], m[1] * n[4] + m[3] * n[5] + m[5]]
function minv(m) {
  const det = m[0] * m[3] - m[1] * m[2]
  if (Math.abs(det) < 1e-12) return M_ID
  const a = m[3] / det, b = -m[1] / det, c = -m[2] / det, d = m[0] / det
  return [a, b, c, d, -(a * m[4] + c * m[5]), -(b * m[4] + d * m[5])]
}
const mT = (x, y) => [1, 0, 0, 1, x, y]
const mR = (deg) => { const r = deg * Math.PI / 180, c = Math.cos(r), s = Math.sin(r); return [c, s, -s, c, 0, 0] }
const mS = (sx, sy) => [sx, 0, 0, sy, 0, 0]

// Hermite progress for a bezier-eased segment. GUESS[G02]: AE's real bezier maths differ in detail (influence shapes the
// curve); this keeps speeds at the end points right and stays monotonic enough for "value at time" checks.
function hermite(t, m0, m1) {
  const t2 = t * t, t3 = t2 * t
  return (2 * t3 - 3 * t2 + 1) * 0 + (-2 * t3 + 3 * t2) * 1 + (t3 - 2 * t2 + t) * m0 + (t3 - t2) * m1
}

// ============================================================================================ property definitions
// A def is {kind:'prop'|'group', matchName, name, ...}. Match names are from the "Matching names" page of the docs.
// P(matchName, displayName, valueTypeName, extra) / G(matchName, displayName, children, extra)
const P = (matchName, name, vt, o = {}) => Object.assign({ kind: 'prop', matchName, name, vt }, o)
const G = (matchName, name, children, o = {}) => Object.assign({ kind: 'group', matchName, name, children: children || [], indexed: false }, o)
const IG = (matchName, name, children, o = {}) => G(matchName, name, children, Object.assign({ indexed: true }, o))

function transformChildren(is3D) {
  // doc: "Matching names": Transform group. Position can be dimension-separated (ADBE Position_0/_1/_2 appear then).
  // GUESS[G03]: property ORDER and the absence of the 3D-only props on a 2D layer (AE may list them hidden).
  const kids = [
    P('ADBE Anchor Point', 'Anchor Point', is3D ? 'ThreeD_SPATIAL' : 'TwoD_SPATIAL', { def: [0, 0, 0], unit: 'pixels' }),
    P('ADBE Position', 'Position', is3D ? 'ThreeD_SPATIAL' : 'TwoD_SPATIAL', { def: [0, 0, 0], unit: 'pixels', canSeparate: true }),
    P('ADBE Scale', 'Scale', is3D ? 'ThreeD' : 'TwoD', { def: [100, 100, 100], unit: 'percent', min: -10000, max: 10000 }),
  ]
  if (is3D) kids.push(P('ADBE Orientation', 'Orientation', 'ThreeD', { def: [0, 0, 0], unit: 'degrees' }),
    P('ADBE Rotate X', 'X Rotation', 'OneD', { def: 0, unit: 'degrees' }), P('ADBE Rotate Y', 'Y Rotation', 'OneD', { def: 0, unit: 'degrees' }))
  kids.push(P('ADBE Rotate Z', is3D ? 'Z Rotation' : 'Rotation', 'OneD', { def: 0, unit: 'degrees' }),
    P('ADBE Opacity', 'Opacity', 'OneD', { def: 100, min: 0, max: 100, unit: 'percent' }))
  return kids
}

// doc: "Matching names": text, text animators, selectors; shape contents.
const textGroup = () => G('ADBE Text Properties', 'Text', [
  P('ADBE Text Document', 'Source Text', 'TEXT_DOCUMENT'),
  G('ADBE Text Path Options', 'Path Options', [P('ADBE Text Path', 'Path', 'MASK_INDEX', { def: 0 }), P('ADBE Text Reverse Path', 'Reverse Path', 'OneD', { def: 0 }),
    P('ADBE Text Perpendicular To Path', 'Perpendicular To Path', 'OneD', { def: 1 }), P('ADBE Text Force Align Path', 'Force Alignment', 'OneD', { def: 0 }),
    P('ADBE Text First Margin', 'First Margin', 'OneD', { def: 0 }), P('ADBE Text Last Margin', 'Last Margin', 'OneD', { def: 0 })]),
  G('ADBE Text More Options', 'More Options', [P('ADBE Text Anchor Point Option', 'Anchor Point Grouping', 'OneD', { def: 1 }),
    P('ADBE Text Anchor Point Align', 'Grouping Alignment', 'TwoD', { def: [0, 0] }), P('ADBE Text Render Order', 'Fill & Stroke', 'OneD', { def: 1 }),
    P('ADBE Text Character Blend Mode', 'Inter-Character Blending', 'OneD', { def: 1 })]),
  IG('ADBE Text Animators', 'Animators', [], { addable: ['ADBE Text Animator'] }),
], { special: 'text' })

const ANIMATOR_PROPS = {  // doc: "Matching names": Text Animator Properties (addable into the animator's properties group)
  'ADBE Text Position 3D': ['Position', 'ThreeD', [0, 0, 0]], 'ADBE Text Scale 3D': ['Scale', 'ThreeD', [100, 100, 100]],
  'ADBE Text Rotation': ['Rotation', 'OneD', 0], 'ADBE Text Opacity': ['Opacity', 'OneD', 100], 'ADBE Text Anchor Point 3D': ['Anchor Point', 'ThreeD', [0, 0, 0]],
  'ADBE Text Fill Color': ['Fill Color', 'COLOR', [1, 1, 1, 1]], 'ADBE Text Stroke Color': ['Stroke Color', 'COLOR', [1, 1, 1, 1]],
  'ADBE Text Stroke Width': ['Stroke Width', 'OneD', 0], 'ADBE Text Tracking Amount': ['Tracking Amount', 'OneD', 0],
  'ADBE Text Blur': ['Blur', 'TwoD', [0, 0]], 'ADBE Text Skew': ['Skew', 'OneD', 0], 'ADBE Text Line Spacing': ['Line Spacing', 'TwoD', [0, 0]],
}
const selectorDef = () => G('ADBE Text Selector', 'Range Selector 1', [
  P('ADBE Text Percent Start', 'Start', 'OneD', { def: 0, min: -100, max: 100, unit: 'percent' }), P('ADBE Text Percent End', 'End', 'OneD', { def: 100, min: -100, max: 100, unit: 'percent' }),
  P('ADBE Text Percent Offset', 'Offset', 'OneD', { def: 0, unit: 'percent' }),
  G('ADBE Text Range Advanced', 'Advanced', [P('ADBE Text Range Units', 'Units', 'OneD', { def: 1 }), P('ADBE Text Range Type2', 'Based On', 'OneD', { def: 1 }),
    P('ADBE Text Selector Mode', 'Mode', 'OneD', { def: 1 }), P('ADBE Text Selector Max Amount', 'Amount', 'OneD', { def: 100 }),
    P('ADBE Text Range Shape', 'Shape', 'OneD', { def: 1 }), P('ADBE Text Selector Smoothness', 'Smoothness', 'OneD', { def: 100 }),
    P('ADBE Text Levels Max Ease', 'Ease High', 'OneD', { def: 0 }), P('ADBE Text Levels Min Ease', 'Ease Low', 'OneD', { def: 0 }),
    P('ADBE Text Randomize Order', 'Randomize Order', 'OneD', { def: 0 }), P('ADBE Text Random Seed', 'Random Seed', 'OneD', { def: 0 })]),
])
const animatorDef = () => G('ADBE Text Animator', 'Animator 1', [
  IG('ADBE Text Selectors', 'Selectors', [], { addable: ['ADBE Text Selector', 'ADBE Text Expressible Selector', 'ADBE Text Wiggly Selector'] }),
  G('ADBE Text Animator Properties', 'Properties', [], { addableMap: ANIMATOR_PROPS }),
], { createdChildren: (g) => g.children.length })

const SHAPE_ADDABLE = {
  'ADBE Vector Group': () => G('ADBE Vector Group', 'Group 1', [IG('ADBE Vectors Group', 'Contents', [], { addable: 'shapeContents' }),
    G('ADBE Vector Transform Group', 'Transform', [P('ADBE Vector Anchor', 'Anchor Point', 'TwoD_SPATIAL', { def: [0, 0] }), P('ADBE Vector Position', 'Position', 'TwoD_SPATIAL', { def: [0, 0] }),
      P('ADBE Vector Scale', 'Scale', 'TwoD', { def: [100, 100] }), P('ADBE Vector Skew', 'Skew', 'OneD', { def: 0 }), P('ADBE Vector Skew Axis', 'Skew Axis', 'OneD', { def: 0 }),
      P('ADBE Vector Rotation', 'Rotation', 'OneD', { def: 0 }), P('ADBE Vector Group Opacity', 'Opacity', 'OneD', { def: 100, min: 0, max: 100 })])]),
  'ADBE Vector Shape - Rect': () => G('ADBE Vector Shape - Rect', 'Rectangle Path 1', [P('ADBE Vector Shape Direction', 'Shape Direction', 'OneD', { def: 1 }),
    P('ADBE Vector Rect Size', 'Size', 'TwoD', { def: [100, 100] }), P('ADBE Vector Rect Position', 'Position', 'TwoD', { def: [0, 0] }), P('ADBE Vector Rect Roundness', 'Roundness', 'OneD', { def: 0, min: 0 })]),
  'ADBE Vector Shape - Ellipse': () => G('ADBE Vector Shape - Ellipse', 'Ellipse Path 1', [P('ADBE Vector Shape Direction', 'Shape Direction', 'OneD', { def: 1 }),
    P('ADBE Vector Ellipse Size', 'Size', 'TwoD', { def: [100, 100] }), P('ADBE Vector Ellipse Position', 'Position', 'TwoD', { def: [0, 0] })]),
  'ADBE Vector Shape - Group': () => G('ADBE Vector Shape - Group', 'Path 1', [P('ADBE Vector Shape Direction', 'Shape Direction', 'OneD', { def: 1 }), P('ADBE Vector Shape', 'Path', 'SHAPE')]),
  'ADBE Vector Graphic - Fill': () => G('ADBE Vector Graphic - Fill', 'Fill 1', [P('ADBE Vector Fill Rule', 'Fill Rule', 'OneD', { def: 1 }),
    P('ADBE Vector Fill Color', 'Color', 'COLOR', { def: [1, 0, 0, 1] }), P('ADBE Vector Fill Opacity', 'Opacity', 'OneD', { def: 100, min: 0, max: 100 })]),
  'ADBE Vector Graphic - Stroke': () => G('ADBE Vector Graphic - Stroke', 'Stroke 1', [P('ADBE Vector Stroke Color', 'Color', 'COLOR', { def: [1, 1, 1, 1] }),
    P('ADBE Vector Stroke Opacity', 'Opacity', 'OneD', { def: 100, min: 0, max: 100 }), P('ADBE Vector Stroke Width', 'Stroke Width', 'OneD', { def: 2, min: 0 })]),
  'ADBE Vector Filter - Trim': () => G('ADBE Vector Filter - Trim', 'Trim Paths 1', [P('ADBE Vector Trim Start', 'Start', 'OneD', { def: 0, min: 0, max: 100 }),
    P('ADBE Vector Trim End', 'End', 'OneD', { def: 100, min: 0, max: 100 }), P('ADBE Vector Trim Offset', 'Offset', 'OneD', { def: 0 })]),
}
const SHAPE_CONTENT_NAMES = Object.keys(SHAPE_ADDABLE)

const maskDef = () => G('ADBE Mask Atom', 'Mask 1', [P('ADBE Mask Shape', 'Mask Path', 'SHAPE'), P('ADBE Mask Feather', 'Mask Feather', 'TwoD', { def: [0, 0], min: 0 }),
  P('ADBE Mask Opacity', 'Mask Opacity', 'OneD', { def: 100, min: 0, max: 100 }), P('ADBE Mask Offset', 'Mask Expansion', 'OneD', { def: 0 })], { special: 'mask' })

// ============================================================================================ effects (built-in params)
// doc: "Matching names" effects. Param match names are "<effect>-00NN" (verified for the ones written here; the
// ae/effects_table.json extras are NOT verified: every param taken from that file is recorded in world.unverifiedParams;
// GUESS[G40]: those match names are another task's unconfirmed table, the fake merely accepts them).
const fx = (matchName, displayName, category, params) => ({ matchName, displayName, category, version: '1.0', params })
const BUILTIN_EFFECTS = [
  fx('ADBE Gaussian Blur 2', 'Gaussian Blur', 'Blur & Sharpen', [P('ADBE Gaussian Blur 2-0001', 'Blurriness', 'OneD', { def: 0, min: 0, max: 4000 }),
    P('ADBE Gaussian Blur 2-0002', 'Blur Dimensions', 'OneD', { def: 1, min: 1, max: 3 }), P('ADBE Gaussian Blur 2-0003', 'Repeat Edge Pixels', 'OneD', { def: 0, min: 0, max: 1 })]),
  fx('ADBE Tint', 'Tint', 'Color Correction', [P('ADBE Tint-0001', 'Map Black To', 'COLOR', { def: [0, 0, 0, 1] }), P('ADBE Tint-0002', 'Map White To', 'COLOR', { def: [1, 1, 1, 1] }),
    P('ADBE Tint-0003', 'Amount to Tint', 'OneD', { def: 100, min: 0, max: 100 })]),
  fx('ADBE Fill', 'Fill', 'Generate', [P('ADBE Fill-0001', 'Fill Mask', 'MASK_INDEX', { def: 0 }), P('ADBE Fill-0002', 'All Masks', 'OneD', { def: 0 }),
    P('ADBE Fill-0003', 'Color', 'COLOR', { def: [1, 0, 0, 1] }), P('ADBE Fill-0004', 'Invert', 'OneD', { def: 0 }), P('ADBE Fill-0005', 'Horizontal Feather', 'OneD', { def: 0 }),
    P('ADBE Fill-0006', 'Vertical Feather', 'OneD', { def: 0 }), P('ADBE Fill-0007', 'Opacity', 'OneD', { def: 100, min: 0, max: 100 })]),
  fx('ADBE Drop Shadow', 'Drop Shadow', 'Perspective', [P('ADBE Drop Shadow-0001', 'Shadow Color', 'COLOR', { def: [0, 0, 0, 1] }), P('ADBE Drop Shadow-0002', 'Opacity', 'OneD', { def: 50, min: 0, max: 100 }),
    P('ADBE Drop Shadow-0003', 'Direction', 'OneD', { def: 135 }), P('ADBE Drop Shadow-0004', 'Distance', 'OneD', { def: 5 }), P('ADBE Drop Shadow-0005', 'Softness', 'OneD', { def: 0 }),
    P('ADBE Drop Shadow-0006', 'Shadow Only', 'OneD', { def: 0 })]),
  fx('ADBE Glo2', 'Glow', 'Stylize', [P('ADBE Glo2-0001', 'Glow Based On', 'OneD', { def: 1 }), P('ADBE Glo2-0002', 'Glow Threshold', 'OneD', { def: 60 }),
    P('ADBE Glo2-0003', 'Glow Radius', 'OneD', { def: 10 }), P('ADBE Glo2-0004', 'Glow Intensity', 'OneD', { def: 1 })]),
  fx('ADBE Slider Control', 'Slider Control', 'Expression Controls', [P('ADBE Slider Control-0001', 'Slider', 'OneD', { def: 0 })]),
  fx('ADBE Angle Control', 'Angle Control', 'Expression Controls', [P('ADBE Angle Control-0001', 'Angle', 'OneD', { def: 0 })]),
  fx('ADBE Checkbox Control', 'Checkbox Control', 'Expression Controls', [P('ADBE Checkbox Control-0001', 'Checkbox', 'OneD', { def: 0, min: 0, max: 1 })]),
  fx('ADBE Color Control', 'Color Control', 'Expression Controls', [P('ADBE Color Control-0001', 'Color', 'COLOR', { def: [1, 0, 0, 1] })]),
  fx('ADBE Point Control', 'Point Control', 'Expression Controls', [P('ADBE Point Control-0001', 'Point', 'TwoD', { def: [0, 0] })]),
  fx('ADBE Layer Control', 'Layer Control', 'Expression Controls', [P('ADBE Layer Control-0001', 'Layer', 'LAYER_INDEX', { def: 0 })]),
]

function tableEffects(world) {   // extra effects from ae/effects_table.json (unverified params), when the file is there
  const out = []
  try {
    const fs = require('node:fs'), path = require('node:path')
    const t = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'ae', 'effects_table.json'), 'utf8'))
    const vtOf = { slider: 'OneD', checkbox: 'OneD', dropdown: 'OneD', angle: 'OneD', color: 'COLOR', point: 'TwoD', layer: 'LAYER_INDEX' }
    for (const e of Object.values(t.effects || {})) {
      if (!e.matchName || BUILTIN_EFFECTS.some((b) => b.matchName === e.matchName)) continue
      const params = Object.values(e.params || {}).filter((p) => p.matchName).map((p) => {
        const vt = vtOf[p.type] || 'OneD'
        let d = p.default
        if (vt === 'COLOR') d = Array.isArray(d) ? d : [1, 1, 1, 1]
        else if (vt === 'TwoD') d = Array.isArray(d) ? d : [0, 0]
        else d = typeof d === 'boolean' ? (d ? 1 : 0) : (isNum(d) ? d : 0)
        return P(p.matchName, p.name || p.matchName, vt, { def: d, unverified: true })
      })
      out.push(fx(e.matchName, e.label || e.matchName, 'Unverified', params))
    }
  } catch (e) { /* the table is another task's file: optional */ }
  return out
}

// ============================================================================================ the world
function makeApp(opts = {}) {
  const W = {
    opts, version: 0, versionString: '', platform: opts.platform || 'win', strict: opts.strict !== false,
    strictGroups: opts.strictGroups !== false, building: true, realmArrayProto: null, realmError: Error,
    unverifiedParams: new Set(), alerts: [], commands: [], purged: [], tasks: [], systemCalls: [], saved: [],
    renders: [], nextId: 1, effects: [], mutations: 0,
  }
  // doc: Application.version is a string like "26.0x31" (major.minor + 'x' + build). A number option means major[.minor].
  if (typeof opts.version === 'string') { W.versionString = opts.version } else {
    const v = opts.version === undefined ? 26 : Number(opts.version)
    W.versionString = (Number.isInteger(v) ? v + '.0' : String(v)) + 'x31'
  }
  W.version = parseFloat(W.versionString)
  // Feature gates by version. doc: AVLayer.setTrackMatte "AE 23.0"; Application.fonts "AE 24.0"; others GUESS[G04].
  const GATES = Object.assign({ setTrackMatte: 23, fonts: 24, expressionEngine: 16, markerLabel: 14, layerStyles: 13 }, opts.gates || {})
  const gate = (k) => W.version >= GATES[k]

  const A = (arr) => { if (W.realmArrayProto) Object.setPrototypeOf(arr, W.realmArrayProto); return arr }
  const err = (m) => new W.realmError(m)
  const fail = (m) => { throw err(m) }
  const INVALID = 'Object is invalid'    // what AE says for a stale/removed reference (the task brief's wording)

  // ---------------------------------------------------------------- undo groups + dialogs
  // doc: Application.beginUndoGroup / endUndoGroup / beginSuppressDialogs / endSuppressDialogs.
  const U = { depth: 0, open: null, stack: [], suppress: 0, ungrouped: [], log: [] }
  function mut(what) {
    W.mutations++
    if (W.building) return
    W.dirty = true
    if (U.depth > 0) { U.open.ops.push(what); return }
    U.ungrouped.push(what)
    if (W.strictGroups) fail('Nimbus rule: ' + what + ' changed the project outside an undo group (wrap it in _aeGroup)')
  }
  // GUESS[G05]: nested beginUndoGroup calls join the outermost group (the docs are silent); endUndoGroup without an
  // open group throws.
  function beginUndoGroup(label) {
    if (typeof label !== 'string') fail('beginUndoGroup needs a string name')
    if (U.depth === 0) U.open = { label, ops: [] }
    U.depth++
    U.log.push('begin:' + label)
  }
  function endUndoGroup() {
    if (U.depth === 0) fail('endUndoGroup without a matching beginUndoGroup')
    U.depth--
    if (U.depth === 0) { U.stack.push(U.open); U.open = null }
    U.log.push('end')
  }
  function assertBalanced() {
    if (U.depth !== 0) fail('unbalanced undo group: ' + U.depth + ' beginUndoGroup call(s) never ended (' + (U.open && U.open.label) + ')')
    if (U.suppress !== 0) fail('unbalanced dialog suppression: ' + U.suppress + ' beginSuppressDialogs call(s) never ended')
  }

  // ---------------------------------------------------------------- guarded handles
  const handler = {
    get(t, k, r) { if (typeof k === 'string' && k.charCodeAt(0) !== 95 && t._bad && t._bad()) throw err(INVALID); return Reflect.get(t, k, r) },
    set(t, k, v, r) { if (typeof k === 'string' && k.charCodeAt(0) !== 95 && t._bad && t._bad()) throw err(INVALID); return Reflect.set(t, k, v, r) },
  }
  const guard = (o) => new Proxy(o, handler)

  // 1-based collection with numeric indexing (doc: ItemCollection, LayerCollection, RQItemCollection, OMCollection):
  // coll[0] is undefined, coll[1] is the first.
  function collection(target, listFn) {
    return new Proxy(target, {
      get(t, k, r) {
        if (typeof k === 'string' && /^\d+$/.test(k)) return listFn()[Number(k) - 1]
        if (k === 'length') return listFn().length
        return Reflect.get(t, k, r)
      },
      has(t, k) { return (typeof k === 'string' && /^\d+$/.test(k)) ? (Number(k) >= 1 && Number(k) <= listFn().length) : Reflect.has(t, k) },
    })
  }

  // ---------------------------------------------------------------- files (doc: "File object" / "Folder object" in the
  // ExtendScript JavaScript Tools Guide). In-memory; case-insensitive on 'win'.
  const WIN = W.platform === 'win'
  const HOME = WIN ? 'C:/Users/nimbus' : '/Users/nimbus'
  const files = new Map(), folders = new Set(), origName = new Map()   // origName: lower-cased key -> path as written (Windows lookups ignore case, listings keep it)
  const pkey = (p) => (WIN ? p.toLowerCase() : p)
  const FS = {
    resolve(p) {
      p = norm(String(p == null ? '' : p))
      if (p.startsWith('~')) p = HOME + p.slice(1)
      if (WIN && /^\/[a-zA-Z]\//.test(p)) p = p[1].toUpperCase() + ':' + p.slice(2)   // doc: /c/Users/x is the ExtendScript form
      return p.replace(/\/+$/, '') || '/'
    },
    fileAt(p) { return files.get(pkey(p)) },
    isFolder(p) { return folders.has(pkey(p)) },
    parentOf(p) { const i = p.lastIndexOf('/'); return i <= 0 ? '/' : p.slice(0, i) },
    mkdirs(p) { while (p && p.length > 2 && !folders.has(pkey(p))) { folders.add(pkey(p)); origName.set(pkey(p), p); p = FS.parentOf(p) } },
    put(p, content) { origName.set(pkey(p), p); files.set(pkey(p), { content: content === undefined ? '' : content, mtime: new Date(), created: new Date() }); FS.mkdirs(FS.parentOf(p)) },
    canWrite() {   // doc: Edit > Preferences > Scripting & Expressions: "Allow Scripts to Write Files and Access Network"
      return opts.scriptingWrite !== false
    },
  }
  for (const f of Object.keys(opts.files || {})) { const v = opts.files[f]; FS.put(FS.resolve(f), typeof v === 'object' && v ? v : String(v)) }
  const sizeOf = (e) => (typeof e.content === 'object' && e.content && e.content.length !== undefined && typeof e.content !== 'string' ? e.content.length : Buffer.byteLength(String(e.content)))

  class FileC {
    constructor(p) { this._p = FS.resolve(p); this._mode = null; this._pos = 0; this.error = ''; this.encoding = 'UTF-8'; this.lineFeed = WIN ? 'Windows' : 'Unix' }
    get fsName() { return WIN ? this._p.replace(/\//g, '\\') : this._p }                       // doc: native path
    get name() { return encodeURI(this._p.slice(this._p.lastIndexOf('/') + 1)) }               // doc: URI-encoded! displayName is decoded
    get displayName() { return this._p.slice(this._p.lastIndexOf('/') + 1) }
    get fullName() { return this.absoluteURI }
    get absoluteURI() { return encodeURI(WIN ? this._p.replace(/^([A-Za-z]):/, (m, d) => '/' + d.toLowerCase()) : this._p) }
    get path() { return encodeURI(FS.parentOf(this.absoluteURI)) }
    get parent() { return new FolderC(FS.parentOf(this._p)) }
    get exists() { return !!FS.fileAt(this._p) }
    get length() { const e = FS.fileAt(this._p); return e ? sizeOf(e) : 0 }
    get modified() { const e = FS.fileAt(this._p); return e ? e.mtime : null }
    get created() { const e = FS.fileAt(this._p); return e ? e.created : null }
    get readonly() { return false }
    get hidden() { return false }
    get eof() { const e = FS.fileAt(this._p); return !e || this._pos >= String(e.content).length }
    toString() { return this.absoluteURI }
    // doc: File.copy returns false when the source is missing or the target folder does not exist. Writing needs the
    // scripting file/network preference (GUESS[G06]: copy is refused, without an exception, when it is off).
    copy(target) {
      this.error = ''
      const t = typeof target === 'string' ? FS.resolve(target) : target instanceof FolderC ? target._p + '/' + this.displayName : target._p
      const src = FS.fileAt(this._p)
      if (!src || !FS.canWrite()) { this.error = src ? 'scripts may not write files' : 'file not found'; return false }
      if (!FS.isFolder(FS.parentOf(t))) { this.error = 'target folder missing'; return false }
      FS.put(t, src.content)
      return true
    }
    remove() { return files.delete(pkey(this._p)) }
    rename(newName) { const e = FS.fileAt(this._p); if (!e) return false; files.delete(pkey(this._p)); origName.set(pkey(FS.parentOf(this._p) + '/' + decodeURI(newName)), FS.parentOf(this._p) + '/' + decodeURI(newName)); files.set(pkey(FS.parentOf(this._p) + '/' + decodeURI(newName)), e); this._p = FS.parentOf(this._p) + '/' + decodeURI(newName); return true }
    open(mode) {
      mode = String(mode || 'r')
      if (mode === 'r') { if (!this.exists) { this.error = 'file not found'; return false } } else {
        if (!FS.canWrite()) { this.error = 'scripts may not write files'; return false }
        if (!FS.isFolder(FS.parentOf(this._p))) { this.error = 'folder missing'; return false }
        if (mode === 'w' || !this.exists) FS.put(this._p, '')
      }
      this._mode = mode; this._pos = mode === 'a' ? String(FS.fileAt(this._p).content).length : 0
      return true
    }
    read(n) { if (this._mode !== 'r') return ''; const s = String(FS.fileAt(this._p).content); const out = n === undefined ? s.slice(this._pos) : s.slice(this._pos, this._pos + n); this._pos += out.length; return out }
    readln() { const s = String(FS.fileAt(this._p).content); const i = s.indexOf('\n', this._pos); const out = i < 0 ? s.slice(this._pos) : s.slice(this._pos, i); this._pos = i < 0 ? s.length : i + 1; return out }
    write(...parts) { if (!this._mode || this._mode === 'r') { this.error = 'not open for writing'; return false } const e = FS.fileAt(this._p); e.content = String(e.content) + parts.join(''); e.mtime = new Date(); return true }
    writeln(...parts) { return this.write(parts.join('') + '\n') }
    close() { const was = !!this._mode; this._mode = null; return was }
    seek(n) { this._pos = n; return true }
    tell() { return this._pos }
    resolve() { return this }
    getRelativeURI(base) { return this.absoluteURI.replace(new FileC(base || '')._p, '') }
    static decode(s) { return decodeURI(s) }
    static encode(s) { return encodeURI(s) }
    static openDialog() { return null }    // headless: the user "cancels"
    static saveDialog() { return null }
    static isEncodingAvailable() { return true }
  }
  class FolderC {
    constructor(p) { this._p = FS.resolve(p); this.error = '' }
    get fsName() { return WIN ? this._p.replace(/\//g, '\\') : this._p }
    get name() { return encodeURI(this._p.slice(this._p.lastIndexOf('/') + 1)) }
    get displayName() { return this._p.slice(this._p.lastIndexOf('/') + 1) }
    get fullName() { return this.absoluteURI }
    get absoluteURI() { return encodeURI(WIN ? this._p.replace(/^([A-Za-z]):/, (m, d) => '/' + d.toLowerCase()) : this._p) }
    get path() { return encodeURI(FS.parentOf(this.absoluteURI)) }
    get parent() { return this._p === '/' || /^[A-Za-z]:$/.test(this._p) ? null : new FolderC(FS.parentOf(this._p)) }
    get exists() { return FS.isFolder(this._p) }
    // GUESS[G07]: Folder.create() makes missing parent folders too (like mkdir -p).
    create() { if (!FS.canWrite()) return false; FS.mkdirs(this._p); return true }
    remove() { return folders.delete(pkey(this._p)) }
    getFiles(mask) {
      const pre = pkey(this._p) + '/', out = []
      const rx = mask ? new RegExp('^' + String(mask).replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$', 'i') : null
      for (const k of files.keys()) if (k.startsWith(pre) && !k.slice(pre.length).includes('/') && (!rx || rx.test(k.slice(pre.length)))) out.push(new FileC(origName.get(k) || FS.resolve(k)))
      for (const k of folders) if (k.startsWith(pre) && !k.slice(pre.length).includes('/') && (!rx || rx.test(k.slice(pre.length)))) out.push(new FolderC(origName.get(k) || FS.resolve(k)))   // doc: getFiles returns Folder objects too
      return A(out)
    }
    toString() { return this.absoluteURI }
    static get temp() { return new FolderC(HOME + '/AppData/Local/Temp') }
    static get userData() { return new FolderC(HOME + '/AppData/Roaming') }
    static get appData() { return new FolderC('C:/ProgramData') }
    static get commonFiles() { return new FolderC('C:/Program Files/Common Files') }
    static get desktop() { return new FolderC(HOME + '/Desktop') }
    static get myDocuments() { return new FolderC(HOME + '/Documents') }
    static get appPackage() { return new FolderC(opts.appPackage || (WIN ? 'C:/Program Files/Adobe/Adobe After Effects 2026/Support Files' : '/Applications/Adobe After Effects 2026/Adobe After Effects 2026.app/Contents/MacOS')) }
    static get current() { return new FolderC(W.cwd || HOME) }
    static set current(f) { W.cwd = f._p }
    static get startup() { return FolderC.appPackage }
    static get system() { return new FolderC(WIN ? 'C:/Windows' : '/System') }
  }
  FileC.fs = WIN ? 'Windows' : 'Macintosh'
  FolderC.fs = FileC.fs
  FS.mkdirs(HOME + '/AppData/Local/Temp'); FS.mkdirs(HOME + '/Documents'); FS.mkdirs(HOME + '/Desktop')
  if (opts.aerender !== false) FS.put(FolderC.appPackage._p + (WIN ? '/aerender.exe' : '/aerender'), 'bin')
  const asFile = (p) => (p instanceof FileC ? p : new FileC(p))

  // ---------------------------------------------------------------- value objects
  // doc: KeyframeEase object: speed (units/second), influence (0.1 to 100, percent).
  class KeyframeEaseC {
    constructor(speed, influence) {
      if (arguments.length < 2) fail('KeyframeEase needs (speed, influence)')
      this._s = 0; this._i = 16.6667
      this.speed = speed; this.influence = influence
    }
    get speed() { return this._s }
    set speed(v) { if (!isNum(v)) fail('KeyframeEase.speed must be a number'); this._s = v }
    get influence() { return this._i }
    set influence(v) {
      if (!isNum(v)) fail('KeyframeEase.influence must be a number')
      if (v < 0.1 || v > 100) fail('KeyframeEase.influence ' + v + ' is out of range: must be between 0.1 and 100')   // doc: KeyframeEase
      this._i = v
    }
  }
  class ShapeC {   // doc: Shape object
    constructor() { this.vertices = A([]); this.inTangents = A([]); this.outTangents = A([]); this.closed = true }
  }
  class MarkerValueC {   // doc: MarkerValue object
    constructor(comment, chapter, url, frameTarget, cuePointName, params) {
      this.comment = comment === undefined ? '' : String(comment); this.chapter = chapter || ''; this.url = url || ''
      this.frameTarget = frameTarget || ''; this.cuePointName = cuePointName || ''; this.duration = 0; this.label = 0; this.protectedRegion = false
      this._params = Object.assign({}, params || {})
    }
    getParameters() { return Object.assign({}, this._params) }
    setParameters(o) { this._params = Object.assign({}, o) }
  }
  class TextDocumentC {   // doc: TextDocument object (a VALUE: reading TextLayer sourceText gives a copy, set it back whole)
    constructor(text) {
      this.text = text === undefined ? '' : String(text); this.font = 'ArialMT'; this.fontSize = 50; this.fillColor = A([1, 1, 1]); this.strokeColor = A([0, 0, 0])
      this.applyFill = true; this.applyStroke = false; this.strokeWidth = 0; this.strokeOverFill = false; this.justification = ENUMS.ParagraphJustification.LEFT_JUSTIFY
      this.tracking = 0; this.leading = 0; this.autoLeading = true; this.baselineShift = 0; this.boxText = false; this.pointText = true
      this.boxTextSize = A([0, 0]); this.fauxBold = false; this.fauxItalic = false; this.allCaps = false; this.smallCaps = false
      this.superscript = false; this.subscript = false
    }
  }
  class ImportOptionsC {   // doc: ImportOptions object
    constructor(file) { this.file = file; this.importAs = ENUMS.ImportAsType.FOOTAGE; this.sequence = false; this.forceAlphabetical = false }
    canImportAs(type) {
      const ext = String(this.file && this.file.displayName || '').split('.').pop().toLowerCase()
      if (type === ENUMS.ImportAsType.PROJECT) return ext === 'aep' || ext === 'aepx'
      if (type === ENUMS.ImportAsType.COMP || type === ENUMS.ImportAsType.COMP_CROPPED_LAYERS) return ext === 'psd' || ext === 'ai'
      return FOOTAGE_EXT.indexOf(ext) >= 0
    }
  }
  const FOOTAGE_EXT = ['mp4', 'mov', 'avi', 'mxf', 'png', 'jpg', 'jpeg', 'tif', 'tiff', 'psd', 'ai', 'wav', 'mp3', 'aif', 'aiff', 'gif', 'exr', 'dpx', 'svg', 'webm', 'm4a', 'mkv', 'tga', 'bmp']
  const STILL_EXT = ['png', 'jpg', 'jpeg', 'tif', 'tiff', 'psd', 'ai', 'gif', 'svg', 'bmp', 'tga']
  const AUDIO_EXT = ['wav', 'mp3', 'aif', 'aiff', 'm4a']

  // ================================================================ property tree
  // Nodes hold the data; handles (PropertyH / PropertyGroupH) are what scripts see. A handle remembers the epoch of every
  // INDEXED group above it (effects, masks, animators, shape contents). Adding/removing/moving a child of such a group
  // bumps its epoch, so every handle fetched BEFORE becomes invalid and throws 'Object is invalid' when touched
  // (the group's own handle stays valid). The task brief states this rule; it is also the documented advice to
  // "re-fetch properties after addProperty". GUESS[G08]: the exact set of operations that invalidate in real AE.
  const vtDims = (vt) => DIMS[vt]
  function defaultValue(def, vt) {
    if (vt === 'SHAPE') return new ShapeC()
    if (vt === 'TEXT_DOCUMENT') return new TextDocumentC('')
    if (vt === 'NO_VALUE' || vt === 'MARKER' || vt === 'CUSTOM_VALUE') return null
    const d = vtDims(vt)
    if (vt === 'COLOR') return def.def ? clone(def.def).slice(0, 4) : [0, 0, 0, 1]
    if (d === 1) return def.def === undefined ? 0 : def.def
    const base = def.def === undefined ? new Array(d).fill(0) : clone(def.def)
    while (base.length < d) base.push(0)
    return base.slice(0, d)
  }
  class PNode {
    constructor(def, parent, owner) {
      this.def = def; this.kind = def.kind; this.matchName = def.matchName; this.name = def.name
      this.parent = parent; this.owner = owner; this.dead = false; this.selected = false; this.enabled = true; this.epoch = 0
      if (def.kind === 'group') {
        this.children = []; this.indexed = !!def.indexed
        for (const c of def.children || []) this.children.push(new PNode(c, this, owner))
      } else {
        this.vt = def.vt; this.value = defaultValue(def, def.vt); this.keys = []
        this.expr = ''; this.exprOn = false; this.exprErr = ''; this.separated = false
      }
    }
    get depth() { let d = 0; for (let a = this.parent; a; a = a.parent) d++; return d }
    comp() { const o = this.owner; return o instanceof CompItemC ? o : o._comp }
    clone(parent, owner) {
      const n = new PNode(this.def.kind === 'group' ? Object.assign({}, this.def, { children: [] }) : this.def, parent, owner)
      n.name = this.name; n.enabled = this.enabled; n.selected = false
      if (this.kind === 'group') { n.children = this.children.map((c) => c.clone(n, owner)); n.indexed = this.indexed } else {
        n.vt = this.vt; n.value = this.value && typeof this.value === 'object' && !(Array.isArray(this.value)) ? Object.assign(Object.create(Object.getPrototypeOf(this.value)), clone(this.value)) : clone(this.value)
        n.keys = this.keys.map((k) => Object.assign({}, k, { value: k.value && typeof k.value === 'object' && !Array.isArray(k.value) ? Object.assign(Object.create(Object.getPrototypeOf(k.value)), clone(k.value)) : clone(k.value), inEase: clone(k.inEase), outEase: clone(k.outEase), selected: false }))
        n.expr = this.expr; n.exprOn = this.exprOn; n.exprErr = this.exprErr; n.separated = this.separated
      }
      return n
    }
  }
  function killNode(n) { n.dead = true; if (n.children) n.children.forEach(killNode) }
  const findChild = (g, matchName) => g.children.find((c) => c.matchName === matchName)

  function handleFor(n) {
    const stamps = []
    for (let a = n.parent; a; a = a.parent) if (a.indexed) stamps.push([a, a.epoch])
    if (n.kind === 'prop') return guard(new PropertyH(n, stamps))
    if (n.matchName === 'ADBE Transform Group') return guard(new TransformGroupH(n, stamps))
    if (n.matchName === 'ADBE Text Properties') return guard(new TextGroupH(n, stamps))
    if (n.matchName === 'ADBE Mask Atom') return guard(new MaskGroupH(n, stamps))
    return guard(new PropertyGroupH(n, stamps))
  }

  class PropertyBaseH {
    constructor(n, stamps) { this._n = n; this._stamps = stamps }
    _bad() {
      for (let a = this._n; a; a = a.parent) if (a.dead) return true
      return this._stamps.some((s) => s[0].epoch !== s[1])
    }
    get name() { return this._n.name }
    set name(v) {   // doc: PropertyBase.name: "can be set only for children of an indexed group" (effects, masks, ...)
      if (!(this._n.parent && this._n.parent.indexed)) fail('Unable to set name: this property cannot be renamed')
      mut('rename ' + this._n.matchName); this._n.name = String(v)
    }
    get matchName() { return this._n.matchName }
    get propertyDepth() { return this._n.depth }
    get propertyIndex() { return this._n.parent.children.indexOf(this._n) + 1 }
    get parentProperty() { const p = this._n.parent; return p && p.parent ? handleFor(p) : null }
    get isEffect() { return !!this._n.def.isEffect }
    get isMask() { return this._n.def.special === 'mask' }
    get isModified() { return this._n.kind === 'prop' ? (this._n.keys.length > 0 || this._n.exprOn || JSON.stringify(this._n.value) !== JSON.stringify(defaultValue(this._n.def, this._n.vt))) : this._n.children.some((c) => new PropertyBaseH(c, []).isModified) }
    get elided() { return false }
    get active() { return this._n.enabled }
    get canSetEnabled() { return !!(this._n.def.isEffect || this._n.def.special === 'mask' || (this._n.parent && !this._n.parent.parent)) }
    get enabled() { return this._n.enabled }
    set enabled(v) { if (!this.canSetEnabled) fail('Unable to set enabled on this property'); mut('enable ' + this._n.matchName); this._n.enabled = !!v }
    get selected() { return this._n.selected }
    set selected(v) { this._n.selected = !!v }
    get propertyType() { return this._n.kind === 'prop' ? ENUMS.PropertyType.PROPERTY : this._n.indexed ? ENUMS.PropertyType.INDEXED_GROUP : ENUMS.PropertyType.NAMED_GROUP }
    // doc: PropertyBase.propertyGroup(countUp): the group countUp levels above; at propertyDepth levels it is the layer.
    propertyGroup(countUp) {
      const k = countUp === undefined ? 1 : countUp
      if (!Number.isInteger(k) || k < 1 || k > this._n.depth) fail('propertyGroup(' + k + ') is out of range for a property at depth ' + this._n.depth)
      let a = this._n
      for (let i = 0; i < k; i++) a = a.parent
      return a.parent ? handleFor(a) : this._n.owner
    }
    remove() {
      const p = this._n.parent
      if (!p || !p.indexed) fail('Unable to remove: this property is not in an indexed group')
      mut('remove ' + this._n.matchName)
      p.children.splice(p.children.indexOf(this._n), 1); killNode(this._n); p.epoch++
    }
    moveTo(newIndex) {
      const p = this._n.parent
      if (!p || !p.indexed) fail('Unable to move: this property is not in an indexed group')
      if (!Number.isInteger(newIndex) || newIndex < 1 || newIndex > p.children.length) fail('moveTo index ' + newIndex + ' is out of range (1.. ' + p.children.length + ')')
      mut('move ' + this._n.matchName)
      p.children.splice(p.children.indexOf(this._n), 1); p.children.splice(newIndex - 1, 0, this._n); p.epoch++
    }
    duplicate() {
      const p = this._n.parent
      if (!p || !p.indexed) fail('Unable to duplicate: this property is not in an indexed group')
      mut('duplicate ' + this._n.matchName)
      const c = this._n.clone(p, this._n.owner)
      p.children.splice(p.children.indexOf(this._n) + 1, 0, c); p.epoch++
      return handleFor(c)
    }
  }

  const effectByMatch = () => W.effects
  class PropertyGroupH extends PropertyBaseH {
    get numProperties() { return this._n.children.length }
    // doc: PropertyGroup.property(index|name): index is 1-based; a name is a match name or, for children of an indexed
    // group, the child's (user-editable) name. Returns null when absent. Display names of fixed properties ("Position")
    // are NOT accepted unless opts.allowDisplayNames (they break in a localized AE, see "Matching names").
    // GUESS[G09]: an out-of-range index returns null (AE might throw).
    property(key) {
      const kids = this._n.children
      let hit = null
      if (typeof key === 'number') {
        if (!Number.isInteger(key)) fail('property(' + key + '): index must be an integer')
        hit = kids[key - 1] || null
      } else if (typeof key === 'string') {
        hit = kids.find((c) => c.matchName === key) || null
        if (!hit && this._n.indexed) hit = kids.find((c) => c.name === key) || null
        if (!hit && opts.allowDisplayNames) hit = kids.find((c) => c.name === key) || null
      } else fail('property() needs a number or a string')
      if (hit && hit.def.unverified) W.unverifiedParams.add(hit.matchName)
      return hit ? handleFor(hit) : null
    }
    canAddProperty(name) { return !!this._addDef(name) }
    // doc: PropertyGroup.addProperty(name) adds a property or group by match name (or display name) and returns it;
    // throws when it cannot be added there. Adding to an indexed group invalidates earlier child handles.
    addProperty(name) {
      const d = this._addDef(name)
      if (!d) fail('Unable to add "' + name + '" to ' + this._n.matchName + ' (canAddProperty is false)')
      mut('addProperty ' + d.matchName)
      const n = new PNode(d.def, this._n, this._n.owner)
      if (d.name) n.name = d.name
      this._n.children.push(n)                    // GUESS[G10]: new children append at the END of the group (effect stack: applied last)
      if (this._n.indexed) this._n.epoch++
      if (d.def.special === 'mask') { n.name = 'Mask ' + this._n.children.length }
      return handleFor(n)
    }
    _addDef(name) {
      const g = this._n, def = g.def
      name = String(name)
      if (g.matchName === 'ADBE Effect Parade') {
        const e = effectByMatch().find((x) => x.matchName === name || x.displayName === name)
        if (!e) return null
        const same = g.children.filter((c) => c.def.isEffect === e.matchName).length
        return { matchName: e.matchName, def: effectDef(e), name: same ? e.displayName + ' ' + (same + 1) : e.displayName }   // GUESS[G11]: duplicate effects get " 2", " 3"
      }
      if (g.matchName === 'ADBE Mask Parade') return name === 'ADBE Mask Atom' ? { matchName: name, def: maskDef() } : null
      if (g.matchName === 'ADBE Text Animators') return name === 'ADBE Text Animator' ? { matchName: name, def: animatorDef(), name: 'Animator ' + (g.children.length + 1) } : null
      if (def.addable === 'shapeContents' || g.matchName === 'ADBE Root Vectors Group') {
        const f = SHAPE_ADDABLE[name]
        return f ? { matchName: name, def: f() } : null
      }
      if (Array.isArray(def.addable) && def.addable.indexOf(name) >= 0) {
        if (name === 'ADBE Text Selector') return { matchName: name, def: selectorDef(), name: 'Range Selector ' + (g.children.length + 1) }
        return null   // expression / wiggly selectors: not modelled
      }
      if (def.addableMap && def.addableMap[name] && !findChild(g, name)) {
        const m = def.addableMap[name]
        return { matchName: name, def: P(name, m[0], m[1], { def: m[2] }) }
      }
      return null
    }
  }
  function effectDef(e) {
    return G(e.matchName, e.displayName, e.params.map((p) => Object.assign({}, p)), { isEffect: e.matchName, special: 'effect' })
  }
  class TransformGroupH extends PropertyGroupH {   // doc: "Transform" attributes: position, scale, ... on Layer.transform
    _p(m) { return this.property(m) }
    get anchorPoint() { return this._p('ADBE Anchor Point') }
    get position() { return this._p('ADBE Position') }
    get scale() { return this._p('ADBE Scale') }
    get orientation() { return this._p('ADBE Orientation') }
    get rotation() { return this._p('ADBE Rotate Z') }
    get xRotation() { return this._p('ADBE Rotate X') }
    get yRotation() { return this._p('ADBE Rotate Y') }
    get opacity() { return this._p('ADBE Opacity') }
  }
  // doc: MaskPropertyGroup: maskMode (MaskMode), inverted, locked, rotoBezier, maskMotionBlur, maskFeatherFalloff, color are
  // ATTRIBUTES of the mask group, not child properties (the group's children are Path, Feather, Opacity, Expansion).
  class MaskGroupH extends PropertyGroupH {
    _m() { return this._n.mask || (this._n.mask = { maskMode: ENUMS.MaskMode.ADD, inverted: false, locked: false, rotoBezier: false, color: [1, 0.5, 0] }) }
    get maskMode() { return this._m().maskMode }
    set maskMode(v) { if (!Object.values(ENUMS.MaskMode).includes(v)) fail('Unable to set maskMode: use MaskMode.*'); mut('mask.maskMode'); this._m().maskMode = v }
    get inverted() { return this._m().inverted } set inverted(v) { mut('mask.inverted'); this._m().inverted = !!v }
    get locked() { return this._m().locked } set locked(v) { mut('mask.locked'); this._m().locked = !!v }
    get rotoBezier() { return this._m().rotoBezier } set rotoBezier(v) { mut('mask.rotoBezier'); this._m().rotoBezier = !!v }
    get color() { return A(this._m().color.slice()) } set color(v) { if (!Array.isArray(v) || v.length !== 3) fail('mask color needs [r, g, b]'); mut('mask.color'); this._m().color = v.slice() }
  }
  class TextGroupH extends PropertyGroupH {
    get sourceText() { return this._p('ADBE Text Document') }
    _p(m) { return this.property(m) }
  }

  // ---------------------------------------------------------------- Property (leaf) handle
  const keyIndexOk = (n, i, what) => {
    if (!Number.isInteger(i) || i < 1 || i > n.keys.length) fail('Unable to call "' + what + '" because of parameter 1. The key index ' + i + ' is out of range (1 to ' + n.keys.length + ')')
  }
  const canKey = (n) => !['NO_VALUE', 'CUSTOM_VALUE', 'MASK_INDEX', 'LAYER_INDEX'].includes(n.vt) || n.def.canKey
  function checkValue(n, v, what) {
    const vt = n.vt
    if (vt === 'NO_VALUE' || vt === 'CUSTOM_VALUE') fail('Unable to ' + what + ': this property has no settable value')
    if (vt === 'SHAPE') {
      if (!(v instanceof ShapeC)) fail('Unable to ' + what + ': value must be a Shape')
      if (v.inTangents.length !== v.vertices.length || v.outTangents.length !== v.vertices.length) fail('Unable to ' + what + ': Shape vertices and tangents must have the same length')   // GUESS[G12]
      return v
    }
    if (vt === 'TEXT_DOCUMENT') { if (!(v instanceof TextDocumentC)) fail('Unable to ' + what + ': value must be a TextDocument'); return v }
    if (vt === 'MARKER') { if (!(v instanceof MarkerValueC)) fail('Unable to ' + what + ': value must be a MarkerValue'); return v }
    const d = vtDims(vt)
    let out
    if (d === 1) {
      if (!isNum(v)) fail('Unable to ' + what + ': expected a number for a one-dimensional property, got ' + JSON.stringify(v))   // GUESS[G13]: [n] is rejected for 1-D
      out = v
    } else {
      if (!Array.isArray(v) || !v.every(isNum)) fail('Unable to ' + what + ': expected an array of ' + d + ' numbers, got ' + JSON.stringify(v))
      // doc: Property.setValue: position/anchor/scale accept [x,y,z] on a 2D layer (z ignored). GUESS[G14]: also [x,y] on a 3D one.
      const lenient = ['ADBE Position', 'ADBE Anchor Point', 'ADBE Scale'].includes(n.matchName)
      if (v.length !== d && !(lenient && (v.length === 2 || v.length === 3))) fail('Unable to ' + what + ': expected ' + d + ' values, got ' + v.length)
      out = v.slice(0, d); while (out.length < d) out.push(n.matchName === 'ADBE Scale' ? 100 : 0)
    }
    // GUESS[G15]: out-of-range values are clamped silently to minValue/maxValue.
    if (n.def.min !== undefined || n.def.max !== undefined) {
      const lo = n.def.min === undefined ? -Infinity : n.def.min, hi = n.def.max === undefined ? Infinity : n.def.max
      out = Array.isArray(out) ? out.map((x) => clamp(x, lo, hi)) : clamp(out, lo, hi)
    }
    return out
  }
  function copyVal(v) { return v && typeof v === 'object' && !Array.isArray(v) ? Object.assign(Object.create(Object.getPrototypeOf(v)), clone(v)) : clone(v) }
  const outVal = (v) => (Array.isArray(v) ? A(v.slice()) : (v && typeof v === 'object' ? copyVal(v) : v))

  function easeFor(n, kind) { const e = EASE_DIMS[n.vt] || 1; return Array.from({ length: e }, () => ({ speed: 0, influence: 16.6667 })) }
  function newKey(n, time, value) {
    return { time, value: copyVal(value), inType: KIT.LINEAR, outType: KIT.LINEAR, inEase: easeFor(n), outEase: easeFor(n),   // GUESS[G16]: script-created keys start LINEAR
      spatialIn: n.vt.endsWith('SPATIAL') ? new Array(vtDims(n.vt)).fill(0) : null, spatialOut: n.vt.endsWith('SPATIAL') ? new Array(vtDims(n.vt)).fill(0) : null,
      selected: false, roving: false, tcont: false, tauto: false, scont: false, sauto: false }
  }
  function insertKey(n, time, value) {
    let i = n.keys.findIndex((k) => Math.abs(k.time - time) < 1e-9)
    if (i >= 0) { n.keys[i].value = copyVal(value); return i + 1 }
    const k = newKey(n, time, value)
    i = n.keys.findIndex((x) => x.time > time)
    if (i < 0) { n.keys.push(k); return n.keys.length }
    n.keys.splice(i, 0, k); return i + 1
  }
  function lerpV(a, b, t) { return Array.isArray(a) ? a.map((x, i) => x + (b[i] - x) * t) : a + (b - a) * t }
  function valueAt(n, t) {
    if (n.exprOn && opts.expressionEvaluator) return opts.expressionEvaluator(n, t)   // else GUESS[G17]: expressions are not evaluated
    const ks = n.keys
    if (!ks.length) return n.value
    if (t <= ks[0].time) return ks[0].value
    if (t >= ks[ks.length - 1].time) return ks[ks.length - 1].value
    let i = 0
    while (ks[i + 1].time <= t) i++
    const a = ks[i], b = ks[i + 1]
    if (n.vt === 'TEXT_DOCUMENT' || n.vt === 'MARKER' || a.outType === KIT.HOLD) return a.value
    if (n.vt === 'SHAPE') return a.value
    const dt = b.time - a.time, u = (t - a.time) / dt
    let p = u
    if (a.outType === KIT.BEZIER || b.inType === KIT.BEZIER) {
      const slope = (x, y) => (Array.isArray(x) ? Math.hypot(...x.map((q, j) => y[j] - q)) : Math.abs(y - x)) / dt
      const sp = (k, side, fallback) => (k[side + 'Type'] === KIT.BEZIER ? k[side + 'Ease'][0].speed : fallback)
      const dist = Array.isArray(a.value) ? Math.hypot(...a.value.map((q, j) => b.value[j] - q)) : Math.abs(b.value - a.value)
      if (dist > 0) p = hermite(u, sp(a, 'out', slope(a.value, b.value)) * dt / dist, sp(b, 'in', slope(a.value, b.value)) * dt / dist)
    }
    return lerpV(a.value, b.value, p)
  }

  class PropertyH extends PropertyBaseH {
    get propertyValueType() { return PVT[this._n.vt] }
    get isSpatial() { return this._n.vt.endsWith('SPATIAL') }
    get hasMin() { return this._n.def.min !== undefined }
    get hasMax() { return this._n.def.max !== undefined }
    get minValue() { if (!this.hasMin) fail('This property has no minimum'); return this._n.def.min }
    get maxValue() { if (!this.hasMax) fail('This property has no maximum'); return this._n.def.max }
    get unitsText() { return this._n.def.unit || '' }
    get canVaryOverTime() { return canKey(this._n) }
    get isTimeVarying() { return this._n.keys.length > 0 || this._n.exprOn }
    get numKeys() { return this._n.keys.length }
    get value() {
      const n = this._n
      if (n.vt === 'NO_VALUE') fail('Unable to get value: this property has no value')
      if (n.vt === 'MARKER') { const t = n.comp().time; let m = null; for (const k of n.keys) if (k.time <= t) m = k; return m ? copyVal(m.value) : null }
      return outVal(valueAt(n, n.comp().time))
    }
    valueAtTime(time, preExpression) {
      if (!isNum(time)) fail('valueAtTime needs a time in seconds')
      const n = this._n
      if (n.vt === 'NO_VALUE') fail('Unable to get value: this property has no value')
      return outVal(preExpression ? valueAt(Object.assign({}, n, { exprOn: false }), time) : valueAt(n, time))
    }
    setValue(v) {
      const n = this._n
      // doc: Property.setValue: "If the property has keyframes, use setValueAtTime"; with strict (default) it throws here.
      if (W.strict && n.keys.length > 0) fail('Unable to setValue: "' + n.name + '" has ' + n.keys.length + ' keyframe(s); use setValueAtTime')
      if (n.vt === 'MARKER') fail('Unable to setValue on a marker property: use setValueAtTime')
      if (n.separated) fail('Unable to setValue: dimensions are separated, set the X/Y/Z properties')   // GUESS[G18]
      const nv = checkValue(n, v, 'setValue')
      mut('setValue ' + n.matchName)
      if (n.keys.length > 0) { n.keys.forEach((k) => { k.value = copyVal(nv) }); return }   // non-strict: AE would offset all keys
      n.value = copyVal(nv)
    }
    setValueAtTime(time, v) {
      const n = this._n
      if (!isNum(time)) fail('setValueAtTime needs a time in seconds')
      if (!canKey(n)) fail('Unable to setValueAtTime: this property cannot vary over time')
      if (n.separated) fail('Unable to setValueAtTime: dimensions are separated')
      const nv = checkValue(n, v, 'setValueAtTime')
      mut('setValueAtTime ' + n.matchName)
      if (n.vt === 'MARKER') {   // doc: markers are keys; a marker at an existing time is replaced (GUESS[G19])
        const i = insertKey(n, time, nv); n.keys[i - 1].inType = n.keys[i - 1].outType = KIT.HOLD; return
      }
      insertKey(n, time, nv)
      if (n.vt === 'TEXT_DOCUMENT') n.keys.forEach((k) => { k.inType = k.outType = KIT.HOLD })
    }
    setValuesAtTimes(times, values) {
      if (!Array.isArray(times) || !Array.isArray(values) || times.length !== values.length) fail('setValuesAtTimes needs two arrays of the same length')
      for (let i = 0; i < times.length; i++) this.setValueAtTime(times[i], values[i])
    }
    setValueAtKey(i, v) { keyIndexOk(this._n, i, 'setValueAtKey'); const nv = checkValue(this._n, v, 'setValueAtKey'); mut('setValueAtKey'); this._n.keys[i - 1].value = copyVal(nv) }
    addKey(time) {
      const n = this._n
      if (!isNum(time)) fail('addKey needs a time in seconds')
      if (!canKey(n)) fail('Unable to addKey: this property cannot vary over time')
      mut('addKey ' + n.matchName)
      return insertKey(n, time, n.keys.length ? valueAt(n, time) : n.value)
    }
    nearestKeyIndex(time) {
      const ks = this._n.keys
      if (!ks.length) fail('Unable to call "nearestKeyIndex": the property has no keyframes')
      let best = 0
      for (let i = 1; i < ks.length; i++) if (Math.abs(ks[i].time - time) < Math.abs(ks[best].time - time)) best = i
      return best + 1
    }
    keyTime(i) {
      if (typeof i === 'string') { const k = this._n.keys.findIndex((x) => x.value instanceof MarkerValueC && x.value.comment === i); if (k < 0) fail('no marker named ' + i); return this._n.keys[k].time }
      keyIndexOk(this._n, i, 'keyTime'); return this._n.keys[i - 1].time
    }
    keyValue(i) { keyIndexOk(this._n, i, 'keyValue'); return outVal(this._n.keys[i - 1].value) }
    removeKey(i) {
      keyIndexOk(this._n, i, 'removeKey'); mut('removeKey ' + this._n.matchName)
      const n = this._n, k = n.keys.splice(i - 1, 1)[0]
      if (!n.keys.length && n.vt !== 'MARKER') n.value = copyVal(k.value)
    }
    isInterpolationTypeValid(type) { const n = this._n; if (![KIT.LINEAR, KIT.BEZIER, KIT.HOLD].includes(type)) return false; return (n.vt === 'TEXT_DOCUMENT' || n.vt === 'MARKER') ? type === KIT.HOLD : canKey(n) }
    setInterpolationTypeAtKey(i, inType, outType) {
      keyIndexOk(this._n, i, 'setInterpolationTypeAtKey')
      const o = outType === undefined ? inType : outType   // doc: outType defaults to inType
      if (!this.isInterpolationTypeValid(inType) || !this.isInterpolationTypeValid(o)) fail('Unable to setInterpolationTypeAtKey: invalid or unsupported interpolation type (use KeyframeInterpolationType.*)')
      mut('setInterpolationTypeAtKey'); const k = this._n.keys[i - 1]; k.inType = inType; k.outType = o
    }
    keyInInterpolationType(i) { keyIndexOk(this._n, i, 'keyInInterpolationType'); return this._n.keys[i - 1].inType }
    keyOutInterpolationType(i) { keyIndexOk(this._n, i, 'keyOutInterpolationType'); return this._n.keys[i - 1].outType }
    // doc: Property.setTemporalEaseAtKey(i, inEase[, outEase]): arrays of KeyframeEase, ONE per dimension (a spatial
    // property such as Position has one). GUESS[G20]: it also switches the key to BEZIER interpolation; a wrong array
    // length throws (the message text is invented).
    setTemporalEaseAtKey(i, inEase, outEase) {
      const n = this._n
      keyIndexOk(n, i, 'setTemporalEaseAtKey')
      const need = EASE_DIMS[n.vt]
      if (!need) fail('Unable to setTemporalEaseAtKey: this property type has no temporal ease')
      const chk = (arr, what) => {
        if (!Array.isArray(arr)) fail('setTemporalEaseAtKey: ' + what + ' must be an array of KeyframeEase')
        if (arr.length !== need) fail('Unable to setTemporalEaseAtKey: ' + what + ' needs ' + need + ' KeyframeEase object(s) for this property (' + n.vt + '), got ' + arr.length)
        arr.forEach((e) => { if (!(e instanceof KeyframeEaseC)) fail('setTemporalEaseAtKey: ' + what + ' must contain KeyframeEase objects') })
        return arr.map((e) => ({ speed: e.speed, influence: e.influence }))
      }
      const a = chk(inEase, 'inEase'), b = outEase === undefined ? a.map((e) => Object.assign({}, e)) : chk(outEase, 'outEase')
      mut('setTemporalEaseAtKey'); const k = n.keys[i - 1]; k.inEase = a; k.outEase = b; k.inType = k.outType = KIT.BEZIER
    }
    keyInTemporalEase(i) { keyIndexOk(this._n, i, 'keyInTemporalEase'); return A(this._n.keys[i - 1].inEase.map((e) => new KeyframeEaseC(e.speed, e.influence))) }
    keyOutTemporalEase(i) { keyIndexOk(this._n, i, 'keyOutTemporalEase'); return A(this._n.keys[i - 1].outEase.map((e) => new KeyframeEaseC(e.speed, e.influence))) }
    setSpatialTangentsAtKey(i, inT, outT) {
      const n = this._n; keyIndexOk(n, i, 'setSpatialTangentsAtKey')
      if (!this.isSpatial) fail('Unable to setSpatialTangentsAtKey: this property is not spatial')
      const d = vtDims(n.vt)
      for (const t of [inT, outT]) if (t !== undefined && (!Array.isArray(t) || t.length !== d)) fail('setSpatialTangentsAtKey: tangents need ' + d + ' numbers')
      mut('setSpatialTangentsAtKey'); n.keys[i - 1].spatialIn = inT.slice(); n.keys[i - 1].spatialOut = (outT || inT).slice()
    }
    keyInSpatialTangent(i) { keyIndexOk(this._n, i, 'keyInSpatialTangent'); if (!this.isSpatial) fail('Unable to keyInSpatialTangent: this property is not spatial'); return A(this._n.keys[i - 1].spatialIn.slice()) }
    keyOutSpatialTangent(i) { keyIndexOk(this._n, i, 'keyOutSpatialTangent'); if (!this.isSpatial) fail('Unable to keyOutSpatialTangent: this property is not spatial'); return A(this._n.keys[i - 1].spatialOut.slice()) }
    keyTemporalContinuous(i) { keyIndexOk(this._n, i, 'keyTemporalContinuous'); return this._n.keys[i - 1].tcont }
    setTemporalContinuousAtKey(i, b) { keyIndexOk(this._n, i, 'setTemporalContinuousAtKey'); mut('setTemporalContinuousAtKey'); this._n.keys[i - 1].tcont = !!b }
    keyTemporalAutoBezier(i) { keyIndexOk(this._n, i, 'keyTemporalAutoBezier'); return this._n.keys[i - 1].tauto }
    setTemporalAutoBezierAtKey(i, b) { keyIndexOk(this._n, i, 'setTemporalAutoBezierAtKey'); mut('setTemporalAutoBezierAtKey'); this._n.keys[i - 1].tauto = !!b }
    keySpatialContinuous(i) { keyIndexOk(this._n, i, 'keySpatialContinuous'); return this._n.keys[i - 1].scont }
    setSpatialContinuousAtKey(i, b) { keyIndexOk(this._n, i, 'setSpatialContinuousAtKey'); mut('setSpatialContinuousAtKey'); this._n.keys[i - 1].scont = !!b }
    keySpatialAutoBezier(i) { keyIndexOk(this._n, i, 'keySpatialAutoBezier'); return this._n.keys[i - 1].sauto }
    setSpatialAutoBezierAtKey(i, b) { keyIndexOk(this._n, i, 'setSpatialAutoBezierAtKey'); mut('setSpatialAutoBezierAtKey'); this._n.keys[i - 1].sauto = !!b }
    keyRoving(i) { keyIndexOk(this._n, i, 'keyRoving'); return this._n.keys[i - 1].roving }
    setRovingAtKey(i, b) { keyIndexOk(this._n, i, 'setRovingAtKey'); mut('setRovingAtKey'); this._n.keys[i - 1].roving = !!b }
    keySelected(i) { keyIndexOk(this._n, i, 'keySelected'); return this._n.keys[i - 1].selected }
    setSelectedAtKey(i, b) { keyIndexOk(this._n, i, 'setSelectedAtKey'); this._n.keys[i - 1].selected = !!b }
    get selectedKeys() { return A(this._n.keys.map((k, i) => (k.selected ? i + 1 : 0)).filter(Boolean)) }   // doc: array of 1-based key indices

    // ---- expressions. doc: Property.expression / expressionEnabled / expressionError / canSetExpression
    get canSetExpression() { const n = this._n; return !['NO_VALUE', 'CUSTOM_VALUE', 'MARKER', 'MASK_INDEX'].includes(n.vt) && !n.def.noExpression }
    get expression() { return this._n.expr }
    set expression(text) {
      const n = this._n
      if (!this.canSetExpression) fail('Unable to set expression: this property cannot have an expression')
      if (typeof text !== 'string') fail('expression must be a string')
      mut('expression ' + n.matchName)
      n.expr = text
      if (text === '') { n.exprOn = false; n.exprErr = ''; return }
      // GUESS[G21]: AE reports a syntax error when the expression is set (it may only show on evaluation); an error
      // disables the expression (expressionEnabled becomes false) and expressionError holds the message.
      n.exprErr = (opts.expressionValidator || defaultExpressionValidator)(n, text, W.engine) || ''
      n.exprOn = !n.exprErr
    }
    get expressionEnabled() { return this._n.exprOn }
    set expressionEnabled(b) {
      const n = this._n
      if (!this.canSetExpression) fail('Unable to set expressionEnabled')
      mut('expressionEnabled ' + n.matchName)
      if (b && !n.expr) fail('Unable to enable an empty expression')
      n.exprOn = !!b && !n.exprErr
    }
    get expressionError() { return this._n.exprErr }

    // ---- separated dimensions. doc: Property.dimensionsSeparated (Position only) with X/Y/Z follower properties
    get canSetDimensionsSeparated() { return !!this._n.def.canSeparate }
    get dimensionsSeparated() { return this._n.separated }
    set dimensionsSeparated(b) {
      const n = this._n
      if (!n.def.canSeparate) fail('Unable to set dimensionsSeparated: not supported on this property')
      b = !!b
      if (b === n.separated) return
      mut('dimensionsSeparated')
      const group = n.parent, d = vtDims(n.vt)
      if (b) {
        const at = group.children.indexOf(n)
        for (let i = 0; i < d; i++) {
          const f = new PNode(P(n.matchName + '_' + i, ['X Position', 'Y Position', 'Z Position'][i], 'OneD', { def: n.value[i], unit: 'pixels' }), group, n.owner)
          f.def.follower = true; f.leader = n; f.dim = i
          f.keys = n.keys.map((k) => Object.assign(newKey(f, k.time, k.value[i]), { inType: k.inType, outType: k.outType }))
          group.children.splice(at + 1 + i, 0, f)
        }
        n.separated = true; n.keys = []
      } else {
        const fol = group.children.filter((c) => c.leader === n)
        const times = [...new Set([].concat(...fol.map((f) => f.keys.map((k) => k.time))))].sort((x, y) => x - y)
        n.value = fol.map((f) => f.value)
        n.keys = times.map((t) => newKey(n, t, fol.map((f) => valueAt(f, t))))
        group.children = group.children.filter((c) => c.leader !== n); fol.forEach(killNode)
        n.separated = false
      }
    }
    get isSeparationLeader() { return !!this._n.def.canSeparate }
    get isSeparationFollower() { return !!this._n.leader }
    get separationDimension() { if (!this._n.leader) fail('Not a separation follower'); return this._n.dim }
    get separationLeader() { if (!this._n.leader) fail('Not a separation follower'); return handleFor(this._n.leader) }
    getSeparationFollower(dim) {
      const f = this._n.parent.children.find((c) => c.leader === this._n && c.dim === dim)
      if (!f) fail('Unable to getSeparationFollower: dimensions are not separated'); return handleFor(f)
    }
  }
  function defaultExpressionValidator(n, text, engine) {
    // Cheap structural check only: balanced () [] {} and closed quotes. GUESS[G22]: real syntax errors are richer.
    const stack = [], pairs = { ')': '(', ']': '[', '}': '{' }
    let q = null
    for (let i = 0; i < text.length; i++) {
      const c = text[i]
      if (q) { if (c === '\\') i++; else if (c === q) q = null; continue }
      if (c === '"' || c === "'") q = c
      else if ('([{'.includes(c)) stack.push(c)
      else if (pairs[c]) { if (stack.pop() !== pairs[c]) return 'Syntax Error: unexpected "' + c + '"' }
    }
    if (q) return 'Syntax Error: unterminated string'
    if (stack.length) return 'Syntax Error: missing "' + (stack[stack.length - 1] === '(' ? ')' : stack[stack.length - 1] === '[' ? ']' : '}') + '"'
    return ''
  }

  // ================================================================ items, comps, layers
  const projectState = { items: [], root: null, file: null, dirty: false, active: null, engine: 'javascript-1.0' }
  W.engine = projectState.engine
  const allItems = () => projectState.items
  const compsOf = () => projectState.items.filter((i) => i instanceof CompItemC)
  const checkRange = (v, lo, hi, what, fn) => {
    if (!isNum(v) || v < lo || v > hi) fail('Unable to call "' + fn + '" because of parameter ' + what + '. Value ' + v + ' is out of range (' + lo + ' to ' + hi + ')')
    return v
  }

  class ItemC {
    constructor(name) { this._name = String(name); this.id = W.nextId++; this.comment = ''; this.selected = false; this._removed = false; this._parent = null; this.label = 0 }
    _bad() { return this._removed }
    get name() { return this._name }
    set name(v) { mut('item.name'); this._name = String(v) }
    get parentFolder() { return this._parent }
    set parentFolder(f) { if (!(f instanceof FolderItemC)) fail('parentFolder must be a FolderItem'); mut('item.parentFolder'); detach(this); this._parent = f; f._children.push(this) }
    get typeName() { return this instanceof FolderItemC ? 'Folder' : this instanceof CompItemC ? 'Composition' : 'Footage' }
    get usedIn() { return A(compsOf().filter((c) => c._layers.some((l) => l._source === this))) }
    // doc: Item.remove(): removes the item from the project. GUESS[G39]: layers that use it go too; children of a removed
    // layer lose their parent. Never touches files on disk.
    remove() {
      mut('item.remove ' + this._name)
      if (this instanceof FolderItemC) this._children.slice().forEach((c) => c.remove())
      for (const c of compsOf()) for (const l of c._layers.slice()) if (l._source === this) l.remove()
      detach(this); const i = projectState.items.indexOf(this); if (i >= 0) projectState.items.splice(i, 1)
      this._removed = true
      if (projectState.active === this) projectState.active = null
    }
  }
  function detach(item) { if (item._parent) { const i = item._parent._children.indexOf(item); if (i >= 0) item._parent._children.splice(i, 1) } }
  class FolderItemC extends ItemC {
    constructor(name) { super(name); this._children = []; this._coll = null }
    get items() { return this._coll || (this._coll = itemCollection(this, () => this._children)) }
    get numItems() { return this._children.length }
    item(i) { if (!Number.isInteger(i) || i < 1 || i > this._children.length) fail('Unable to call "item" because of parameter 1. Index ' + i + ' is out of range (1 to ' + this._children.length + ')'); return this._children[i - 1] }
  }
  function registerItem(item, folder) {
    item = guard(item); item._parent = folder || projectState.root; item._parent._children.push(item); projectState.items.push(item); return item
  }
  function itemCollection(folder, listFn) {
    const target = {
      addFolder(name) { mut('addFolder'); return registerItem(new FolderItemC(name), folder) },
      addComp(name, w, h, pa, dur, fps) {
        if (arguments.length < 6) fail('Unable to call "addComp": needs (name, width, height, pixelAspect, duration, frameRate)')
        // doc: ItemCollection.addComp ranges: width/height 4-30000, pixelAspect 0.01-100, duration 0.0166667-10800, frameRate 1-99
        checkRange(w, 4, 30000, 2, 'addComp'); checkRange(h, 4, 30000, 3, 'addComp'); checkRange(pa, 0.01, 100, 4, 'addComp')
        checkRange(dur, 0.0166666666666667, 10800, 5, 'addComp'); checkRange(fps, 1, 99, 6, 'addComp')
        mut('addComp')
        return registerItem(new CompItemC(name, Math.round(w), Math.round(h), pa, dur, fps), folder)
      },
    }
    return collection(target, listFn)
  }
  class AVItemC extends ItemC {
    get hasVideo() { return true }
    get hasAudio() { return false }
  }
  class FootageItemC extends AVItemC {
    constructor(name, info) {
      super(name); this._info = info
      this.width = info.width; this.height = info.height; this.pixelAspect = 1; this.duration = info.duration; this.frameRate = info.frameRate
      this.mainSource = info.source
    }
    get file() { return this.mainSource instanceof FileSourceC ? this.mainSource.file : null }
    get footageMissing() { return !!(this.file && !this.file.exists) }
    get hasVideo() { return this._info.hasVideo }
    get hasAudio() { return this._info.hasAudio }
    get frameDuration() { return this.frameRate ? 1 / this.frameRate : 0 }
    get isStill() { return this._info.still }
    replace(file) {   // doc: FootageItem.replace(file)
      const f = asFile(file)
      if (!f.exists) fail('Unable to replace: file not found ' + f.fsName)
      mut('footage.replace'); this.mainSource = new FileSourceC(f); this._name = f.displayName
    }
  }
  class FileSourceC { constructor(f) { this.file = f } }
  class SolidSourceC { constructor(color) { this.color = A(color.slice(0, 3)) } }
  class PlaceholderSourceC {}
  function footageInfoFor(file) {
    const ext = file.displayName.split('.').pop().toLowerCase()
    const given = (opts.fileInfo || {})[file._p] || (opts.fileInfo || {})[file.fsName] || {}
    const still = STILL_EXT.includes(ext), audio = AUDIO_EXT.includes(ext)
    return Object.assign({ width: audio ? 0 : 1920, height: audio ? 0 : 1080, duration: still ? 0 : 10, frameRate: still || audio ? 0 : 25,
      hasVideo: !audio, hasAudio: !still && (audio || ext !== 'gif'), still, source: new FileSourceC(file) }, given, { source: new FileSourceC(file) })
  }
  function makeFootage(file) { return registerItem(new FootageItemC(file.displayName, footageInfoFor(file)), projectState.root) }
  function makeSolidItem(name, color, w, h, pa) {
    const it = new FootageItemC(name, { width: w, height: h, duration: 0, frameRate: 0, hasVideo: true, hasAudio: false, still: true, source: new SolidSourceC(color) })
    it.pixelAspect = pa || 1
    let solids = projectState.root._children.find((c) => c instanceof FolderItemC && c._name === 'Solids')
    if (!solids) solids = registerItem(new FolderItemC('Solids'), projectState.root)
    return registerItem(it, solids)
  }

  class CompItemC extends AVItemC {
    constructor(name, w, h, pa, dur, fps) {
      super(name)
      this._w = w; this._h = h; this.pixelAspect = pa; this._dur = dur; this._fps = fps; this._time = 0; this._wStart = 0; this._wDur = dur
      this._layers = []; this._layerColl = null; this._sel = {}
      this.displayStartTime = 0; this.bgColor = A([0, 0, 0]); this.motionBlur = false; this.shutterAngle = 180; this.shutterPhase = -90
      this.resolutionFactor = A([1, 1]); this.hideShyLayers = false; this.draft3d = false; this.frameBlending = false
      this.preserveNestedFrameRate = false; this.preserveNestedResolution = false; this._renderer = (opts.renderers || ['ADBE Standard 3d', 'ADBE Picasso'])[0]
      this._marker = new PNode(G('', '', [P('ADBE Marker', 'Marker', 'MARKER')]), null, this)
    }
    get width() { return this._w } set width(v) { checkRange(v, 4, 30000, 1, 'width'); mut('comp.width'); this._w = Math.round(v) }
    get height() { return this._h } set height(v) { checkRange(v, 4, 30000, 1, 'height'); mut('comp.height'); this._h = Math.round(v) }
    get duration() { return this._dur } set duration(v) { checkRange(v, 0.0166666666666667, 10800, 1, 'duration'); mut('comp.duration'); this._dur = v; this._wDur = Math.min(this._wDur, v - this._wStart) }
    get frameRate() { return this._fps } set frameRate(v) { checkRange(v, 1, 99, 1, 'frameRate'); mut('comp.frameRate'); this._fps = v }
    get frameDuration() { return 1 / this._fps } set frameDuration(v) { this.frameRate = 1 / v }
    get time() { return this._time }
    // GUESS[G23]: setting time rounds to the nearest frame and clamps into the comp.
    set time(v) { if (!isNum(v)) fail('time must be a number'); this._time = clamp(Math.round(v * this._fps) / this._fps, 0, this._dur) }
    get workAreaStart() { return this._wStart } set workAreaStart(v) { mut('comp.workAreaStart'); this._wStart = clamp(v, 0, this._dur); this._wDur = Math.min(this._wDur, this._dur - this._wStart) }
    get workAreaDuration() { return this._wDur } set workAreaDuration(v) { mut('comp.workAreaDuration'); this._wDur = clamp(v, 1 / this._fps, this._dur - this._wStart) }
    get numLayers() { return this._layers.length }
    get hasVideo() { return true }
    get hasAudio() { return this._layers.some((l) => l.hasAudio) }
    get renderer() { return this._renderer }
    set renderer(v) { if (!(opts.renderers || ['ADBE Standard 3d', 'ADBE Picasso']).includes(v)) fail('Unable to set renderer: "' + v + '" is not in renderers'); mut('comp.renderer'); this._renderer = v }
    get renderers() { return A(opts.renderers ? opts.renderers.slice() : ['ADBE Standard 3d', 'ADBE Picasso']) }
    get layers() { return this._layerColl || (this._layerColl = layerCollection(this)) }
    get selectedLayers() { return A(this._layers.filter((l) => l._selected)) }                 // doc: 0-based JS array
    get selectedProperties() {                                                                // doc: layers + selected properties
      const out = []
      for (const l of this._layers) {
        if (l._selected) out.push(l)
        const walk = (n) => { for (const c of n.children || []) { if (c.selected && !c.dead) out.push(handleFor(c)); walk(c) } }
        walk(l._root)
      }
      return A(out)
    }
    get markerProperty() { return handleFor(this._marker.children[0]) }
    layer(a, rel) {   // doc: CompItem.layer(index) | layer(name) | layer(otherLayer, relativeIndex); throws if not found
      if (typeof a === 'number') {
        if (!Number.isInteger(a) || a < 1 || a > this._layers.length) fail('Unable to call "layer" because of parameter 1. Index ' + a + ' is out of range (1 to ' + this._layers.length + ')')
        return this._layers[a - 1]
      }
      if (typeof a === 'string') { const l = this._layers.find((x) => x.name === a); if (!l) fail('Unable to call "layer" because of parameter 1. No layer named "' + a + '"'); return l }
      if (a instanceof LayerC) { const i = a.index - 1 + rel; if (!isNum(rel) || i < 0 || i >= this._layers.length) fail('Unable to call "layer": relative index out of range'); return this._layers[i] }
      fail('Unable to call "layer": needs an index, a name or a layer')
    }
    openInViewer() { projectState.active = this; return { type: 'viewer', active: true } }
    get comp() { return this }
    duplicate() {
      mut('comp.duplicate')
      const c = registerItem(new CompItemC(this._name, this._w, this._h, this.pixelAspect, this._dur, this._fps), this._parent)   // GUESS[G28]: same name
      c._wStart = this._wStart; c._wDur = this._wDur; c.bgColor = A(this.bgColor.slice())
      for (let i = this._layers.length - 1; i >= 0; i--) cloneLayerInto(c, this._layers[i], 0)
      return c
    }
  }
  CompItemC.prototype.toString = function () { return '[object CompItem]' }

  // ---------------------------------------------------------------- layers
  const SW_DEFAULTS = { enabled: true, solo: false, shy: false, locked: false }
  const AV_DEFAULTS = { audioEnabled: true, adjustmentLayer: false, collapseTransformation: false, effectsActive: true, motionBlur: false, frameBlending: false,
    guideLayer: false, preserveTransparency: false, environmentLayer: false }
  function defSwitch(proto, name, check) {
    Object.defineProperty(proto, name, { configurable: true,
      get() { return this._sw[name] },
      set(v) { if (check) check(v); mut('layer.' + name); this._sw[name] = !!v } })
  }
  class LayerC {
    constructor(comp, kind, name) {
      this._comp = comp; this._kind = kind; this._name = name; this._autoName = true; this._removed = false; this._selected = false
      this._in = 0; this._out = comp.duration; this._start = 0; this._stretch = 100; this._parent = null; this._label = 0; this._comment = ''
      this._sw = Object.assign({}, SW_DEFAULTS); this._root = null; this._source = null; this._3d = false
    }
    _bad() { return this._removed }
    get index() { return this._comp._layers.indexOf(this) + 1 }
    get containingComp() { return this._comp }
    get name() {
      if (this._autoName && this._kind === 'text') { const d = this._textDoc(); const t = d ? d.text.split(/[\r\n]/)[0] : ''; return t === '' ? '<empty text layer>' : t }
      if (this._autoName && this._source) return this._source.name
      return this._name
    }
    // GUESS[G29]: assigning '' resets the name to the source name (AE's "Name Source" toggle).
    set name(v) { mut('layer.name'); v = String(v); if (v === '' && (this._source || this._kind === 'text')) { this._autoName = true } else { this._autoName = false; this._name = v } }
    get isNameFromSource() { return this._autoName && !!this._source }
    get comment() { return this._comment } set comment(v) { mut('layer.comment'); this._comment = String(v) }
    get label() { return this._label } set label(v) { if (!Number.isInteger(v) || v < 0 || v > 16) fail('label must be an integer from 0 to 16'); mut('layer.label'); this._label = v }
    get selected() { return this._selected } set selected(v) { this._selected = !!v }
    get inPoint() { return this._in }
    set inPoint(v) { if (!isNum(v)) fail('inPoint must be a number'); if (v >= this._out) fail('Unable to set inPoint: it must be before outPoint'); mut('layer.inPoint'); this._in = v }
    get outPoint() { return this._out }
    set outPoint(v) { if (!isNum(v)) fail('outPoint must be a number'); if (v <= this._in) fail('Unable to set outPoint: it must be after inPoint'); mut('layer.outPoint'); this._out = v }
    get startTime() { return this._start } set startTime(v) { if (!isNum(v)) fail('startTime must be a number'); mut('layer.startTime'); const d = v - this._start; this._start = v; this._in += d; this._out += d }
    // GUESS[G30]: stretch scales in/out around startTime; AE may pin the in point instead.
    get stretch() { return this._stretch }
    set stretch(v) { if (!isNum(v) || v === 0 || Math.abs(v) > 9900) fail('Unable to set stretch: ' + v); mut('layer.stretch'); const k = v / this._stretch; this._in = this._start + (this._in - this._start) * k; this._out = this._start + (this._out - this._start) * k; this._stretch = v }
    get time() { return this._comp._time - this._start }
    get hasVideo() { return !(this._source instanceof FootageItemC) || this._source.hasVideo }
    get hasAudio() { return this._kind === 'av' && !!this._source && this._source.hasAudio }
    get active() { return this.activeAtTime(this._comp._time) }
    get nullLayer() { return this._kind === 'null' }
    get transform() { return this.property('ADBE Transform Group') }
    get effect() { const f = (k) => this.property('ADBE Effect Parade').property(k); return f }
    get mask() { const f = (k) => this.property('ADBE Mask Parade').property(k); return f }
    get marker() { return this.property('ADBE Marker') }
    get numProperties() { return this._root.children.length }
    property(k) { return handleFor(this._root).property.call(handleFor(this._root), k) }
    activeAtTime(t) { return this._sw.enabled && t >= this._in && t < this._out }
    get parent() { return this._parent }
    // doc: Layer.parent: setting it keeps the layer where it is VISUALLY (offsets are computed so the child's transform
    // values change to counter the parent's); setParentWithJump keeps the values and lets the layer jump.
    set parent(p) {
      this._checkParent(p); mut('layer.parent')
      const before = worldMatrix(this)
      this._parent = p || null
      applyWorld(this, before)
    }
    setParentWithJump(p) { this._checkParent(p); mut('layer.setParentWithJump'); this._parent = p || null }
    _checkParent(p) {
      if (p === null || p === undefined) return
      if (!(p instanceof LayerC)) fail('Unable to set parent: not a layer')
      if (p._comp !== this._comp) fail('Unable to set parent: the parent must be in the same composition')
      for (let a = p; a; a = a._parent) if (a === this) fail('Unable to set parent: a layer cannot be its own ancestor')
    }
    remove() {
      mut('layer.remove')
      for (const l of this._comp._layers) { if (l._parent === this) l._parent = null; if (l._matte === this) { l._matte = null; l._matteType = ENUMS.TrackMatteType.NO_TRACK_MATTE } }
      this._comp._layers.splice(this._comp._layers.indexOf(this), 1); this._removed = true; killNode(this._root)
    }
    duplicate() { mut('layer.duplicate'); return cloneLayerInto(this._comp, this, this.index - 1) }   // GUESS[G27]: copy sits above the original, same name
    copyToComp(comp) { if (!(comp instanceof CompItemC)) fail('copyToComp needs a CompItem'); mut('layer.copyToComp'); cloneLayerInto(comp, this, 0) }
    _move(idx) { mut('layer.move'); const L = this._comp._layers; L.splice(L.indexOf(this), 1); L.splice(idx, 0, this) }
    _other(o, what) { if (!(o instanceof LayerC) || o._comp !== this._comp || o === this) fail('Unable to ' + what + ': needs another layer of the same composition'); return o }
    moveBefore(o) { this._other(o, 'moveBefore'); this._move(Math.max(0, o.index - 1 - (this.index < o.index ? 1 : 0))) }
    moveAfter(o) { this._other(o, 'moveAfter'); this._move(o.index - (this.index < o.index ? 1 : 0)) }
    moveToBeginning() { this._move(0) }
    moveToEnd() { this._move(this._comp._layers.length - 1) }
    applyPreset(file) { const f = asFile(file); if (!f.exists) fail('Unable to applyPreset: file not found'); mut('layer.applyPreset'); (W.presets = W.presets || []).push(f.fsName) }
    _textDoc() { const n = this._root && findChild(this._root, 'ADBE Text Properties'); return n ? valueAt(findChild(n, 'ADBE Text Document'), this._comp._time) : null }
    _initRoot(self) {
      const kids = [P('ADBE Marker', 'Marker', 'MARKER')]
      const zoom = Math.round(this._comp.width * 50 / 36 * 100) / 100   // GUESS[G41]: 50mm preset on a 36mm film size (1920 wide -> 2666.67)
      if (this._kind === 'text') kids.push(textGroup())
      if (this._kind === 'shape') kids.push(IG('ADBE Root Vectors Group', 'Contents', [], { addable: 'shapeContents' }))
      kids.push(IG('ADBE Mask Parade', 'Masks', [], { addable: ['ADBE Mask Atom'] }), IG('ADBE Effect Parade', 'Effects', [], { isEffects: true }))
      if (this._kind === 'camera') kids.push(G('ADBE Transform Group', 'Transform', [P('ADBE Anchor Point', 'Point of Interest', 'ThreeD_SPATIAL', { def: [0, 0, 0] }), P('ADBE Position', 'Position', 'ThreeD_SPATIAL', { def: [0, 0, 0], canSeparate: true }),
        P('ADBE Orientation', 'Orientation', 'ThreeD', { def: [0, 0, 0] }), P('ADBE Rotate X', 'X Rotation', 'OneD', { def: 0 }), P('ADBE Rotate Y', 'Y Rotation', 'OneD', { def: 0 }), P('ADBE Rotate Z', 'Z Rotation', 'OneD', { def: 0 })]),
        G('ADBE Camera Options Group', 'Camera Options', [P('ADBE Camera Zoom', 'Zoom', 'OneD', { def: zoom, min: 0 }), P('ADBE Camera Depth of Field', 'Depth of Field', 'OneD', { def: 0 }),
          P('ADBE Camera Focus Distance', 'Focus Distance', 'OneD', { def: zoom }), P('ADBE Camera Aperture', 'Aperture', 'OneD', { def: 0 }), P('ADBE Camera Blur Level', 'Blur Level', 'OneD', { def: 100 })]))
      else if (this._kind === 'light') kids.push(G('ADBE Transform Group', 'Transform', [P('ADBE Anchor Point', 'Point of Interest', 'ThreeD_SPATIAL', { def: [0, 0, 0] }), P('ADBE Position', 'Position', 'ThreeD_SPATIAL', { def: [0, 0, 0], canSeparate: true }),
        P('ADBE Orientation', 'Orientation', 'ThreeD', { def: [0, 0, 0] }), P('ADBE Rotate X', 'X Rotation', 'OneD', { def: 0 }), P('ADBE Rotate Y', 'Y Rotation', 'OneD', { def: 0 }), P('ADBE Rotate Z', 'Z Rotation', 'OneD', { def: 0 })]),
        G('ADBE Light Options Group', 'Light Options', [P('ADBE Light Intensity', 'Intensity', 'OneD', { def: 100 }), P('ADBE Light Color', 'Color', 'COLOR', { def: [1, 1, 1, 1] })]))
      else kids.push(G('ADBE Transform Group', 'Transform', transformChildren(false)))
      if (this._kind === 'av' && this._source && this._source.hasAudio) kids.push(G('ADBE Audio Group', 'Audio', [P('ADBE Audio Levels', 'Audio Levels', 'TwoD', { def: [0, 0], unit: 'dB', min: -192, max: 24 })]))
      this._root = new PNode(G('', '', kids), null, self)
    }
  }
  for (const k of Object.keys(SW_DEFAULTS)) defSwitch(LayerC.prototype, k)

  class AVLayerC extends LayerC {
    constructor(comp, kind, name) { super(comp, kind, name); Object.assign(this._sw, AV_DEFAULTS); this._blend = ENUMS.BlendingMode.NORMAL; this._matte = null; this._matteType = ENUMS.TrackMatteType.NO_TRACK_MATTE; this._autoOrient = ENUMS.AutoOrientType.NO_AUTO_ORIENT; this._trEnabled = false }
    get source() { return this._source }
    get width() { return this._source ? this._source.width : 0 }
    get height() { return this._source ? this._source.height : 0 }
    get threeDLayer() { return this._3d }
    set threeDLayer(v) { mut('layer.threeDLayer'); setThreeD(this, !!v) }
    get blendingMode() { return this._blend }
    set blendingMode(v) { if (!Object.values(ENUMS.BlendingMode).includes(v)) fail('Unable to set blendingMode: use BlendingMode.*'); mut('layer.blendingMode'); this._blend = v }
    get autoOrient() { return this._autoOrient }
    set autoOrient(v) { if (!Object.values(ENUMS.AutoOrientType).includes(v)) fail('Unable to set autoOrient: use AutoOrientType.*'); mut('layer.autoOrient'); this._autoOrient = v }
    get canSetTimeRemapEnabled() { return this._source instanceof CompItemC || (this._source instanceof FootageItemC && this._source.duration > 0 && !(this._source.mainSource instanceof SolidSourceC)) }
    get timeRemapEnabled() { return !!findChild(this._root, 'ADBE Time Remapping') }
    set timeRemapEnabled(v) {
      if (!this.canSetTimeRemapEnabled) fail('Unable to set timeRemapEnabled: this layer cannot be time-remapped')
      mut('layer.timeRemapEnabled'); v = !!v
      const have = findChild(this._root, 'ADBE Time Remapping')
      if (v && !have) {   // GUESS[G31]: enabling adds the property with keys at the in and out points
        const n = new PNode(P('ADBE Time Remapping', 'Time Remap', 'OneD', { def: 0, unit: 'seconds' }), this._root, this._root.owner)
        this._root.children.splice(1, 0, n)
        insertKey(n, this._in, 0); insertKey(n, this._out, this._source.duration || this._comp.duration)
      } else if (!v && have) { this._root.children.splice(this._root.children.indexOf(have), 1); killNode(have) }
    }
    get trackMatteType() { return this._matteType }
    set trackMatteType(t) { if (!Object.values(ENUMS.TrackMatteType).includes(t)) fail('Unable to set trackMatteType: use TrackMatteType.*'); mut('layer.trackMatteType'); if (!gate('setTrackMatte') || this._matte || t === ENUMS.TrackMatteType.NO_TRACK_MATTE) this._matteType = t }
    get hasTrackMatte() { return this._matteType !== ENUMS.TrackMatteType.NO_TRACK_MATTE }
    get isTrackMatte() { return this._comp._layers.some((l) => l._matte === this) }
    get trackMatteLayer() { return this._matte }
    replaceSource(newSource, fixExpressions) {   // doc: AVLayer.replaceSource(newSource, fixExpressions)
      if (!(newSource instanceof AVItemC)) fail('Unable to replaceSource: needs a footage or comp item')
      if (this._kind === 'text' || this._kind === 'shape') fail('Unable to replaceSource: this layer type has no source')
      if (newSource instanceof CompItemC && wouldLoop(this._comp, newSource)) fail('Unable to replaceSource: would create a loop')
      mut('layer.replaceSource'); this._source = newSource
    }
    // doc: AVLayer.sourceRectAtTime(time, extents) -> {top,left,width,height}. GUESS[G26]: text size is estimated from the
    // character count and font size; real AE measures the glyphs.
    sourceRectAtTime(time, extents) {
      if (this._kind === 'text') {
        const d = this._textDoc(), lines = d.text.split(/\r|\n/), w = Math.max(0, ...lines.map((s) => s.length)) * d.fontSize * 0.55, h = lines.length * d.fontSize * 1.2
        return { top: -d.fontSize, left: 0, width: w, height: h }
      }
      if (this._kind === 'shape') return opts.shapeRect || { top: 0, left: 0, width: 0, height: 0 }
      return { top: 0, left: 0, width: this.width, height: this.height }
    }
  }
  for (const k of Object.keys(AV_DEFAULTS)) defSwitch(AVLayerC.prototype, k, k === 'adjustmentLayer' ? function () { } : undefined)
  // doc: AVLayer.setTrackMatte(matteLayer, type): AE 23.0 and later only.
  if (gate('setTrackMatte')) {
    AVLayerC.prototype.setTrackMatte = function (matteLayer, type) {
      if (!Object.values(ENUMS.TrackMatteType).includes(type)) fail('Unable to setTrackMatte: use TrackMatteType.*')
      if (type === ENUMS.TrackMatteType.NO_TRACK_MATTE) { mut('layer.setTrackMatte'); this._matte = null; this._matteType = type; return }
      if (!(matteLayer instanceof AVLayerC) || matteLayer._comp !== this._comp || matteLayer === this) fail('Unable to setTrackMatte: the matte must be another AVLayer of the same composition')
      mut('layer.setTrackMatte'); this._matte = matteLayer; this._matteType = type; matteLayer._sw.enabled = false    // GUESS[G32]: a matte layer's video switch turns off
    }
    AVLayerC.prototype.removeTrackMatte = function () { mut('layer.removeTrackMatte'); this._matte = null; this._matteType = ENUMS.TrackMatteType.NO_TRACK_MATTE }
  }
  class TextLayerC extends AVLayerC { get text() { return this.property('ADBE Text Properties') } }
  class ShapeLayerC extends AVLayerC {}
  class CameraLayerC extends LayerC {}
  class LightLayerC extends LayerC { get lightType() { return this._lightType } set lightType(v) { mut('light.type'); this._lightType = v } }
  const LAYER_CLASS = { av: AVLayerC, null: AVLayerC, text: TextLayerC, shape: ShapeLayerC, camera: CameraLayerC, light: LightLayerC }

  function wouldLoop(comp, source) {   // doc: a comp cannot contain itself, directly or through nested comps
    if (comp === source) return true
    return source instanceof CompItemC && source._layers.some((l) => l._source instanceof CompItemC && wouldLoop(comp, l._source))
  }
  function uniqueName(comp, base) {
    let n = 1
    while (comp._layers.some((l) => l._name === base + ' ' + n)) n++
    return base + ' ' + n
  }
  function newLayer(comp, kind, name, source, durationArg) {
    const C = LAYER_CLASS[kind]
    const L = guard(new C(comp, kind, name))
    L._source = source || null
    L._initRoot(L)
    if (kind === 'av' || kind === 'null') {
      L._out = comp.duration
      if (source instanceof CompItemC) L._out = source.duration
      else if (source instanceof FootageItemC && source.duration > 0 && !(source.mainSource instanceof SolidSourceC)) L._out = source.duration
    }
    if (durationArg !== undefined) L._out = durationArg
    L._autoName = kind === 'text' || (kind === 'av' && !!source && !(source.mainSource instanceof SolidSourceC)) || kind === 'null' ? (kind !== 'null') : false
    if (kind === 'av' && source && source.mainSource instanceof SolidSourceC) { L._autoName = false; L._name = name }
    // GUESS[G24]: scripted layers start at time 0 (not at the current time) and run to the comp's end / the footage length.
    comp._layers.unshift(L)    // doc: LayerCollection.add*: new layers go on top (index 1)
    const t = L._root.children.find((c) => c.matchName === 'ADBE Transform Group')
    const set = (m, v) => { const n = findChild(t, m); if (n) n.value = v }
    const cx = comp.width / 2, cy = comp.height / 2
    if (kind === 'av' || kind === 'null') { set('ADBE Position', [cx, cy]); set('ADBE Anchor Point', [source.width / 2, source.height / 2]) }
    else if (kind === 'text') set('ADBE Position', [cx, cy])      // GUESS[G25]: text starts at the comp centre, shape layers at [0,0]
    else if (kind === 'camera' || kind === 'light') { set('ADBE Position', [cx, cy, kind === 'camera' ? -Math.round(comp.width * 50 / 36 * 100) / 100 : -400]); set('ADBE Anchor Point', [cx, cy, 0]) }
    return L
  }
  function cloneLayerInto(comp, src, atIndex) {
    const C = LAYER_CLASS[src._kind]
    const L = guard(new C(comp, src._kind, src._name))
    for (const k of ['_autoName', '_in', '_out', '_start', '_stretch', '_label', '_comment', '_source', '_3d', '_blend', '_matteType', '_autoOrient', '_lightType']) L[k] = src[k]
    L._sw = Object.assign({}, src._sw); L._parent = src._parent && src._parent._comp === comp ? src._parent : null
    L._root = src._root.clone(null, L)
    comp._layers.splice(atIndex, 0, L)
    return L
  }

  function layerCollection(comp) {
    const target = {
      add(item, duration) {
        if (!(item instanceof AVItemC)) fail('Unable to call "add" because of parameter 1. It must be a footage or composition item (not a folder)')
        if (item instanceof CompItemC && wouldLoop(comp, item)) fail('Unable to call "add": a composition cannot contain itself')
        if (duration !== undefined && !(isNum(duration) && duration > 0)) fail('Unable to call "add" because of parameter 2. duration must be positive')
        mut('layers.add'); return newLayer(comp, 'av', item.name, item, duration)
      },
      addNull(duration) {
        mut('layers.addNull')
        const src = makeSolidItem('Null ' + (projectState.items.filter((i) => /^Null \d+$/.test(i._name)).length + 1), [1, 1, 1], 100, 100, 1)
        const l = newLayer(comp, 'null', uniqueName(comp, 'Null'), src, duration); l._source = src; return l
      },
      addSolid(color, name, w, h, pa, duration) {
        if (!Array.isArray(color) || color.length < 3 || !color.slice(0, 3).every((c) => isNum(c) && c >= 0 && c <= 1)) fail('Unable to call "addSolid" because of parameter 1. color must be [r, g, b] in 0..1')
        if (typeof name !== 'string') fail('Unable to call "addSolid" because of parameter 2. name must be a string')
        checkRange(w, 1, 30000, 3, 'addSolid'); checkRange(h, 1, 30000, 4, 'addSolid'); checkRange(pa === undefined ? 1 : pa, 0.01, 100, 5, 'addSolid')
        mut('layers.addSolid')
        const src = makeSolidItem(name, color, Math.round(w), Math.round(h), pa)
        return newLayer(comp, 'av', name, src, duration)
      },
      addText(a) {
        let doc
        if (a === undefined) doc = new TextDocumentC('')
        else if (a instanceof TextDocumentC) doc = a
        else if (typeof a === 'string') doc = new TextDocumentC(a)
        else fail('Unable to call "addText" because of parameter 1. Needs a string or a TextDocument')
        mut('layers.addText')
        const l = newLayer(comp, 'text', 'Text', null)
        const n = findChild(findChild(l._root, 'ADBE Text Properties'), 'ADBE Text Document'); n.value = doc
        return l
      },
      addBoxText(size, a) {
        if (!Array.isArray(size) || size.length !== 2) fail('Unable to call "addBoxText" because of parameter 1. Needs [width, height]')
        const l = this.addText(a); const n = findChild(findChild(l._root, 'ADBE Text Properties'), 'ADBE Text Document')
        n.value.boxText = true; n.value.pointText = false; n.value.boxTextSize = A(size.slice()); return l
      },
      addShape() { mut('layers.addShape'); return newLayer(comp, 'shape', uniqueName(comp, 'Shape Layer'), null) },
      addCamera(name, center) { if (typeof name !== 'string' || !Array.isArray(center) || center.length !== 2) fail('Unable to call "addCamera": needs (name, [x, y])'); mut('layers.addCamera'); return newLayer(comp, 'camera', name, null) },
      addLight(name, center) { if (typeof name !== 'string' || !Array.isArray(center) || center.length !== 2) fail('Unable to call "addLight": needs (name, [x, y])'); mut('layers.addLight'); return newLayer(comp, 'light', name, null) },
      byName(name) { return comp._layers.find((l) => l.name === name) || null },   // doc: LayerCollection.byName returns null when absent
      // doc: LayerCollection.precompose(layerIndicies, name, moveAllAttributes): indices are 1-based; with
      // moveAllAttributes=false only ONE layer may be given. GUESS[G33]: the moved layers are re-created, old references die.
      precompose(indices, name, moveAll) {
        if (!Array.isArray(indices) || !indices.length || !indices.every((i) => Number.isInteger(i) && i >= 1 && i <= comp._layers.length)) fail('Unable to call "precompose" because of parameter 1. Needs an array of valid 1-based layer indices')
        if (typeof name !== 'string' || !name) fail('Unable to call "precompose" because of parameter 2. Needs a name')
        if (moveAll === false && indices.length > 1) fail('Unable to call "precompose": moveAllAttributes can only be false for a single layer')
        mut('layers.precompose')
        const idx = [...new Set(indices)].sort((a, b) => a - b), layers = idx.map((i) => comp._layers[i - 1])
        const nc = registerItem(new CompItemC(name, comp._w, comp._h, comp.pixelAspect, comp._dur, comp._fps), comp._parent)
        for (let i = layers.length - 1; i >= 0; i--) cloneLayerInto(nc, layers[i], 0)
        const top = idx[0] - 1
        for (const l of layers) l.remove()
        const pl = newLayer(comp, 'av', nc.name, nc, undefined)
        comp._layers.splice(comp._layers.indexOf(pl), 1); comp._layers.splice(Math.min(top, comp._layers.length), 0, pl)
        return nc
      },
    }
    return collection(target, () => comp._layers)
  }

  // ---------------------------------------------------------------- transforms: parenting maths (2D)
  const tNode = (l, m) => { const t = findChild(l._root, 'ADBE Transform Group'); return t ? findChild(t, m) : null }
  const tVal = (l, m) => { const n = tNode(l, m); return n ? valueAt(n, l._comp._time) : null }
  function localMatrix(l) {
    const a = tVal(l, 'ADBE Anchor Point'), p = tVal(l, 'ADBE Position'), s = tVal(l, 'ADBE Scale'), r = tVal(l, 'ADBE Rotate Z') || 0
    if (!a || !p) return M_ID
    return mmul(mmul(mmul(mT(p[0], p[1]), mR(r)), mS((s ? s[0] : 100) / 100, (s ? s[1] : 100) / 100)), mT(-a[0], -a[1]))
  }
  function worldMatrix(l) { return l._parent ? mmul(worldMatrix(l._parent), localMatrix(l)) : localMatrix(l) }
  // GUESS[G34]: only 2D position/rotation/scale are compensated (3D layers keep z and orientation); keyed transform
  // properties are left alone (AE would offset the keys).
  function applyWorld(l, before) {
    const parentW = l._parent ? worldMatrix(l._parent) : M_ID
    const loc = mmul(minv(parentW), before)
    const a = tVal(l, 'ADBE Anchor Point'); if (!a) return
    const m = mmul(loc, mT(a[0], a[1]))
    const sx = Math.hypot(m[0], m[1]), det = m[0] * m[3] - m[1] * m[2], sy = sx ? det / sx : 1
    let rot = Math.atan2(m[1], m[0]) * 180 / Math.PI
    const old = tVal(l, 'ADBE Rotate Z') || 0
    rot = old + ((rot - old + 540) % 360) - 180
    const setIf = (mn, v) => { const n = tNode(l, mn); if (n && !n.keys.length) n.value = v }
    const pos = tVal(l, 'ADBE Position'); setIf('ADBE Position', pos.length === 3 ? [m[4], m[5], pos[2]] : [m[4], m[5]])
    setIf('ADBE Rotate Z', rot)
    const sc = tVal(l, 'ADBE Scale'); if (sc) setIf('ADBE Scale', sc.length === 3 ? [sx * 100, sy * 100, sc[2]] : [sx * 100, sy * 100])
  }
  function setThreeD(l, on) {
    if (on === l._3d) return
    const t = findChild(l._root, 'ADBE Transform Group'), dims = on ? 3 : 2
    for (const [m, fill] of [['ADBE Anchor Point', 0], ['ADBE Position', 0], ['ADBE Scale', 100]]) {
      const n = findChild(t, m)
      n.vt = m === 'ADBE Scale' ? (on ? 'ThreeD' : 'TwoD') : (on ? 'ThreeD_SPATIAL' : 'TwoD_SPATIAL')
      const fit = (v) => { v = v.slice(0, dims); while (v.length < dims) v.push(fill); return v }
      n.value = fit(n.value); n.keys.forEach((k) => { k.value = fit(k.value) })
    }
    const z = findChild(t, 'ADBE Rotate Z')
    if (on) {
      const at = t.children.indexOf(z)
      t.children.splice(at, 0, new PNode(P('ADBE Orientation', 'Orientation', 'ThreeD', { def: [0, 0, 0] }), t, t.owner), new PNode(P('ADBE Rotate X', 'X Rotation', 'OneD', { def: 0 }), t, t.owner), new PNode(P('ADBE Rotate Y', 'Y Rotation', 'OneD', { def: 0 }), t, t.owner))
      z.name = 'Z Rotation'
    } else {
      for (const m of ['ADBE Orientation', 'ADBE Rotate X', 'ADBE Rotate Y']) { const n = findChild(t, m); t.children.splice(t.children.indexOf(n), 1); killNode(n) }
      z.name = 'Rotation'
    }
    l._3d = on
  }

  // ================================================================ render queue
  // doc: RenderQueue, RQItemCollection, RenderQueueItem, OutputModule. Template lists are options (opts.templates); the
  // defaults below are typical stock names, GUESS[G36]: the stock list differs per AE version.
  const OM_TEMPLATES = () => (opts.templates || ['Lossless', 'Lossless with Alpha', 'Multi-Machine Sequence', 'Photoshop', 'TIFF Sequence with Alpha', 'H.264 - Match Render Settings - 15 Mbps', '_HIDDEN X-Factor 16 Premul'])
  const RS_TEMPLATES = () => (opts.renderSettingsTemplates || ['Best Settings', 'Current Settings', 'DV Settings', 'Draft Settings', 'Multi-Machine Settings'])
  const rq = { items: [], rendering: false, extraOM: [] }
  class OutputModuleC {
    constructor(item) { this._item = item; this.name = 'Output Module ' + (item._oms.length + 1); this._file = null; this._template = 'Lossless'; this.postRenderAction = ENUMS.PostRenderAction.NONE; this.includeSourceXMP = false; this._settings = {}; this._removed = false }
    _bad() { return this._removed || this._item._removed }
    get file() { return this._file }
    set file(f) { if (!(f instanceof FileC)) fail('OutputModule.file must be a File'); mut('outputModule.file'); this._file = f; this._item._refresh() }
    get templates() { return A(OM_TEMPLATES().concat(rq.extraOM)) }   // doc: includes hidden "_HIDDEN ..." names
    applyTemplate(name) {
      if (!this.templates.includes(name)) fail('Unable to apply output module template "' + name + '": no such template')
      mut('outputModule.applyTemplate'); this._template = name; this._settings = Object.assign({}, (opts.templateSettings || {})[name] || {}, this._file ? {} : {})
    }
    saveAsTemplate(name) { if (typeof name !== 'string' || !name) fail('saveAsTemplate needs a name'); mut('outputModule.saveAsTemplate'); rq.extraOM.push(name) }
    getSettings(fmt) { return Object.assign({ 'Output File Info': this._file ? { 'Full Flat Path': this._file.fsName } : {} }, this._settings) }
    setSettings(o) { if (!o || typeof o !== 'object') fail('setSettings needs an object'); mut('outputModule.setSettings'); Object.assign(this._settings, o) }
    remove() { if (this._item._oms.length < 2) fail('Unable to remove the last output module'); mut('outputModule.remove'); this._item._oms.splice(this._item._oms.indexOf(this), 1); this._removed = true }
  }
  class RQItemC {
    constructor(comp) {
      this.comp = comp; this._removed = false; this._render = true; this._oms = []; this._oms.push(guard(new OutputModuleC(this)))
      this.timeSpanStart = comp._wStart; this.timeSpanDuration = comp._wDur; this.skipFrames = 0; this.logType = ENUMS.LogType.ERRORS_ONLY
      this._settings = {}; this._template = 'Best Settings'; this._coll = null
      this._status = ENUMS.RQItemStatus.NEEDS_OUTPUT   // GUESS[G43]: a new item has no output file until one is set (real AE may give it a default path and QUEUED)
    }
    _bad() { return this._removed }
    _refresh() { if (this._status === ENUMS.RQItemStatus.DONE || this._status === ENUMS.RQItemStatus.RENDERING) return; this._status = !this._render ? ENUMS.RQItemStatus.UNQUEUED : this._oms.every((o) => o._file) ? ENUMS.RQItemStatus.QUEUED : ENUMS.RQItemStatus.NEEDS_OUTPUT }
    get status() { return this._status }
    get render() { return this._render } set render(b) { mut('rqItem.render'); this._render = !!b; this._refresh() }
    get numOutputModules() { return this._oms.length }
    outputModule(i) { if (!Number.isInteger(i) || i < 1 || i > this._oms.length) fail('Unable to call "outputModule" because of parameter 1. Index ' + i + ' is out of range (1 to ' + this._oms.length + ')'); return this._oms[i - 1] }
    get outputModules() {
      const self = this
      return this._coll || (this._coll = collection({ add() { mut('outputModules.add'); const o = guard(new OutputModuleC(self)); self._oms.push(o); self._refresh(); return o } }, () => self._oms))
    }
    get templates() { return A(RS_TEMPLATES().concat(rq.extraRS || [])) }
    applyTemplate(name) { if (!this.templates.includes(name)) fail('Unable to apply render settings template "' + name + '"'); mut('rqItem.applyTemplate'); this._template = name }
    saveAsTemplate(name) { mut('rqItem.saveAsTemplate'); (rq.extraRS = rq.extraRS || []).push(name) }
    getSettings() { return Object.assign({ Quality: 'Best', Resolution: 'Full', 'Time Span': 'Length of Comp' }, this._settings) }
    setSettings(o) { mut('rqItem.setSettings'); Object.assign(this._settings, o) }
    remove() { mut('rqItem.remove'); rq.items.splice(rq.items.indexOf(this), 1); this._removed = true }
    get elapsedSeconds() { return 0 }
  }
  const rqItems = collection({
    add(comp) { if (!(comp instanceof CompItemC)) fail('Unable to call "add" because of parameter 1. Needs a CompItem'); mut('renderQueue.add'); const it = guard(new RQItemC(comp)); rq.items.push(it); return it },
  }, () => rq.items)
  const renderQueue = {
    items: rqItems,
    get numItems() { return rq.items.length },
    item(i) { if (!Number.isInteger(i) || i < 1 || i > rq.items.length) fail('Unable to call "item" because of parameter 1. Index out of range'); return rq.items[i - 1] },
    get rendering() { return rq.rendering },
    get canQueueInAME() { return opts.ame !== false },
    queueInAME(start) { if (opts.ame === false) fail('Unable to queue in Adobe Media Encoder: it is not installed'); W.renders.push({ via: 'ame', start: !!start, items: rq.items.length }); },
    render() {   // blocks in real AE until the queue finishes. GUESS[G37]: items go to DONE at once, no output file appears.
      const q = rq.items.filter((i) => i._status === ENUMS.RQItemStatus.QUEUED)
      if (!q.length) fail('Unable to render: no queued items')
      q.forEach((i) => { i._status = ENUMS.RQItemStatus.DONE; W.renders.push({ via: 'aerender-in-app', comp: i.comp.name }) })
    },
    showWindow(b) { W.rqWindow = !!b }, pauseRendering() {}, stopRendering() {},
  }

  // ================================================================ project + application
  projectState.root = guard(new FolderItemC('Root'))
  projectState.root._root = true
  const project = {
    get file() { return projectState.file },
    get numItems() { return projectState.items.length },
    get items() { return projectAll },
    get rootFolder() { return projectState.root },
    item(i) { if (!Number.isInteger(i) || i < 1 || i > projectState.items.length) fail('Unable to call "item" because of parameter 1. Index ' + i + ' is out of range (1 to ' + projectState.items.length + ')'); return projectState.items[i - 1] },
    get activeItem() { return projectState.active },
    get selection() { return A(projectState.items.filter((i) => i.selected)) },
    get renderQueue() { return renderQueue },
    get expressionEngine() { return projectState.engine },
    set expressionEngine(v) { if (!gate('expressionEngine')) return; if (!['javascript-1.0', 'extendscript'].includes(v)) fail('Unable to set expressionEngine: "' + v + '"'); mut('project.expressionEngine'); projectState.engine = v; W.engine = v },
    get bitsPerChannel() { return W.bpc || 8 }, set bitsPerChannel(v) { if (![8, 16, 32].includes(v)) fail('bitsPerChannel must be 8, 16 or 32'); mut('project.bitsPerChannel'); W.bpc = v },
    get linearBlending() { return !!W.linear }, set linearBlending(v) { mut('project.linearBlending'); W.linear = !!v },
    get timeDisplayType() { return W.tdt || ENUMS.TimeDisplayType.TIMECODE }, set timeDisplayType(v) { mut('project.timeDisplayType'); W.tdt = v },
    // doc: Project.save(): without a path and never saved, AE opens a Save dialog; headless that is an error here.
    save(file) {
      if (file !== undefined) { const f = asFile(file); if (!FS.isFolder(FS.parentOf(f._p))) fail('Unable to save: folder does not exist'); projectState.file = f }
      if (!projectState.file) fail('Unable to save: the project has never been saved (this would open the Save dialog)')
      FS.put(projectState.file._p, 'aep'); W.dirty = false; W.saved.push(projectState.file.fsName); return undefined
    },
    importFile(io) {   // doc: Project.importFile(ImportOptions)
      if (!(io instanceof ImportOptionsC)) fail('Unable to call "importFile" because of parameter 1. Needs an ImportOptions object')
      const f = io.file
      if (!(f instanceof FileC) || !f.exists) fail('Unable to import file: ' + (f && f.fsName) + ' does not exist')
      if (!io.canImportAs(io.importAs)) fail('Unable to import file: it cannot be imported as that type')
      mut('project.importFile')
      if (io.importAs === ENUMS.ImportAsType.FOOTAGE) return makeFootage(f)
      const base = f.displayName.replace(/\.[^.]+$/, '')
      if (io.importAs === ENUMS.ImportAsType.PROJECT) return registerItem(new FolderItemC(f.displayName), projectState.root)
      const folder = registerItem(new FolderItemC(base + ' Layers'), projectState.root)
      const imported = registerItem(new CompItemC(base, 1920, 1080, 1, 10, 25), projectState.root)   // doc: importFile returns the first imported item: the comp
      return imported
    },
    removeUnusedFootage() {
      mut('project.removeUnusedFootage'); const un = projectState.items.filter((i) => i instanceof FootageItemC && !i.usedIn.length && !(i.mainSource instanceof SolidSourceC))
      un.forEach((i) => i.remove()); return un.length
    },
    reduceProject(items) { mut('project.reduceProject'); const r = projectState.items.filter((i) => !items.includes(i) && !(i instanceof FolderItemC)); return r.length },
    consolidateFootage() { mut('project.consolidateFootage'); return 0 },
    close(how) { W.closed = how; return true },
    showWindow() {},
  }
  // GUESS[G42]: Adobe's Project page lists no "dirty"/"isDirty" attribute, so by default the fake does not have one
  // (reads give undefined, like the real documented API); opts.projectDirty:true adds it for hosts that probe it.
  if (opts.projectDirty) Object.defineProperty(project, 'dirty', { enumerable: true, get() { return !!W.dirty } })
  const projectAll = itemCollection(projectState.root, () => projectState.items)

  const settings = new Map()
  const prefs = Object.assign({}, opts.prefs || {})
  const SCRIPT_PREF = 'Main Pref Section|Pref_SCRIPTING_FILE_NETWORK_SECURITY'   // GUESS[G35]: real section/key names
  const fontRows = (opts.fonts || [{ postScriptName: 'ArialMT', familyName: 'Arial', styleName: 'Regular' }, { postScriptName: 'Arial-BoldMT', familyName: 'Arial', styleName: 'Bold' },
    { postScriptName: 'Impact', familyName: 'Impact', styleName: 'Regular' }, { postScriptName: 'Roboto-Regular', familyName: 'Roboto', styleName: 'Regular' }])
    .map((f) => Object.assign({ fullName: f.familyName + ' ' + f.styleName, isSubstitute: false, location: 'C:\\Windows\\Fonts' }, f))
  const effectsList = BUILTIN_EFFECTS.concat(opts.tableEffects === false ? [] : tableEffects(W), opts.effects || [])
    .map((e) => Object.assign({}, e, { params: e.params || [] }))
  W.effects = effectsList
  const app = {
    get version() { return W.versionString }, buildName: String(W.version), buildNumber: '31', isoLanguage: opts.language || 'en_US', language: 'ENGLISH', appName: 'Adobe After Effects',
    get project() { return project },
    get effects() { return A(effectsList.map((e) => ({ displayName: e.displayName, matchName: e.matchName, category: e.category, version: e.version }))) },
    get activeViewer() { return null },
    beginUndoGroup, endUndoGroup,
    beginSuppressDialogs() { U.suppress++ },
    endSuppressDialogs(showAlert) { if (U.suppress === 0) fail('endSuppressDialogs without a matching beginSuppressDialogs'); U.suppress-- },
    // doc: Application.executeCommand(id) / findMenuCommandId(name): menu commands are NOT undoable by scripts and the
    // name is the localized menu text; unknown names give 0. Both are recorded for tests.
    findMenuCommandId(name) { const id = Object.assign({ Undo: 16, Save: 2, 'Close Project': 4, 'Purge All Memory': 10200 }, opts.menuCommands || {})[name]; W.commands.push({ find: name, id: id || 0 }); return id || 0 },
    executeCommand(id) { if (!Number.isInteger(id)) fail('executeCommand needs a command id from findMenuCommandId'); W.commands.push({ exec: id }) },
    purge(target) { if (!Object.values(ENUMS.PurgeTarget).includes(target)) fail('Unable to purge: use PurgeTarget.*'); W.purged.push(target) },
    scheduleTask(code, delay, repeat) { W.tasks.push({ code, delay, repeat }); return W.tasks.length },
    cancelTask(id) { W.tasks[id - 1] = null },
    newProject() { projectState.items = []; projectState.root = guard(new FolderItemC('Root')); projectState.file = null; projectState.active = null; return project },
    open(f) { const file = asFile(f); if (!file.exists) fail('Unable to open: file not found'); projectState.file = file; return project },
    settings: { haveSetting: (s, k) => settings.has(s + '|' + k), getSetting(s, k) { if (!settings.has(s + '|' + k)) fail('Unable to get setting'); return settings.get(s + '|' + k) }, saveSetting(s, k, v) { settings.set(s + '|' + k, String(v)) }, deleteSetting(s, k) { settings.delete(s + '|' + k) } },
    preferences: {
      getPrefAsLong(section, key, type) {
        if (typeof section !== 'string' || typeof key !== 'string') fail('getPrefAsLong needs (section, key[, type])')
        if (type !== undefined && !Object.values(ENUMS.PREFType).includes(type)) fail('Unable to getPrefAsLong: invalid PREFType')
        const k = section + '|' + key
        if (k in prefs) return prefs[k]
        if (k === SCRIPT_PREF) return opts.scriptingWrite === false ? 0 : 1
        fail('Unable to get preference "' + key + '" in section "' + section + '"')
      },
      getPrefAsString(s, k) { const v = prefs[s + '|' + k]; if (v === undefined) fail('Unable to get preference'); return String(v) },
      getPrefAsFloat(s, k) { const v = prefs[s + '|' + k]; if (v === undefined) fail('Unable to get preference'); return Number(v) },
      havePref(s, k) { return (s + '|' + k) in prefs || (s + '|' + k) === SCRIPT_PREF },
      savePrefAsLong(v, s, k) { prefs[s + '|' + k] = v }, savePrefAsString(v, s, k) { prefs[s + '|' + k] = v }, savePrefAsFloat(v, s, k) { prefs[s + '|' + k] = v },
      deletePref(s, k) { delete prefs[s + '|' + k] }, saveToDisk() {},
    },
  }
  if (gate('fonts')) {   // doc: Application.fonts (AE 24.0+): allFonts is an array of families, each an array of Font objects. GUESS[G38]
    const fontObjs = fontRows.map((f) => Object.assign({}, f))
    Object.defineProperty(app, 'fonts', { enumerable: true, get() {
      const fam = {}; fontObjs.forEach((f) => { (fam[f.familyName] = fam[f.familyName] || []).push(f) })
      return { allFonts: A(Object.values(fam).map((a) => A(a.slice()))), getFontsByPostScriptName: (ps) => A(fontObjs.filter((f) => f.postScriptName === ps)),
        get missingOrSubstitutedFonts() { return A(fontObjs.filter((f) => f.isSubstitute)) } }
    } })
  }
  const dollar = { os: WIN ? 'Windows 11 (Build 22631) 64 bit' : 'Macintosh OS X 14.5', version: '4.6.44', fileName: 'host.jsx', sleep() {}, writeln(s) { (W.log = W.log || []).push(String(s)) }, write(s) { (W.log = W.log || []).push(String(s)) }, global: {}, build: '44', buildDate: new Date(0), locale: 'en_US', screens: [] }
  const system = { callSystem(cmd) { W.systemCalls.push(cmd); const r = (opts.systemResponses || {})[cmd]; return r === undefined ? '' : r }, osName: WIN ? 'Windows' : 'MacOS', userName: 'nimbus', machineName: 'LAPTOP', callSystemAsync() {} }

  // ================================================================ building the starting state
  const layerKinds = {
    solid: (comp, s) => comp.layers.addSolid(s.color || [0.5, 0.5, 0.5], s.name || 'Solid', s.width || comp.width, s.height || comp.height, 1),
    null: (comp, s) => { const l = comp.layers.addNull(); if (s.name) l.name = s.name; return l },
    text: (comp, s) => { const l = comp.layers.addText(s.text === undefined ? 'Text' : s.text); if (s.name) l.name = s.name; return l },
    shape: (comp, s) => { const l = comp.layers.addShape(); if (s.name) l.name = s.name; return l },
    camera: (comp, s) => comp.layers.addCamera(s.name || 'Camera 1', [comp.width / 2, comp.height / 2]),
    light: (comp, s) => comp.layers.addLight(s.name || 'Light 1', [comp.width / 2, comp.height / 2]),
    footage: (comp, s) => { const it = projectState.items.find((i) => i instanceof FootageItemC && i.name === s.source); if (!it) fail('fake: no footage item named ' + s.source); return comp.layers.add(it) },
    comp: (comp, s) => { const it = projectState.items.find((i) => i instanceof CompItemC && i.name === s.source); if (!it) fail('fake: no comp named ' + s.source); return comp.layers.add(it) },
  }
  function build() {
    const A_ = projectState.root
    for (const it of opts.items || []) {
      if (it.kind === 'folder') registerItem(new FolderItemC(it.name), A_)
      else { const f = asFile(it.path); FS.put(f._p, 'media'); if (it.info) (opts.fileInfo = opts.fileInfo || {})[f._p] = it.info; const fi = makeFootage(f); if (it.name) fi._name = it.name }
    }
    const specs = opts.comps || []
    for (const s of specs) {
      const c = registerItem(new CompItemC(s.name || 'Comp 1', s.width || 1920, s.height || 1080, s.pixelAspect || 1, s.duration || 10, s.fps || s.frameRate || 30), A_)
      for (let i = (s.layers || []).length - 1; i >= 0; i--) {   // listed top-first, so add bottom-first
        const ls = s.layers[i], l = layerKinds[ls.type || 'solid'](c, ls)
        if (ls.in !== undefined) l._in = ls.in
        if (ls.out !== undefined) l._out = ls.out
        if (ls.start !== undefined) l._start = ls.start
        if (ls.selected) l._selected = true
        if (ls.threeD) l.threeDLayer = true
        for (const [mn, v] of Object.entries(ls.props || {})) { const n = tNode(l, mn); if (n) n.value = Array.isArray(v) ? v : v }
      }
      s.layers && s.layers.forEach((ls, i) => { if (ls.parent) { const p = c._layers.find((x) => x.name === ls.parent); if (p) c._layers[i]._parent = p } })
      if (s.time) c._time = s.time
      if (s.selected) s.selected.forEach((n) => { const l = c._layers.find((x) => x.name === n); if (l) l._selected = true })
    }
    const active = opts.activeComp === undefined ? (specs[0] && specs[0].name) : opts.activeComp
    if (active) projectState.active = projectState.items.find((i) => i instanceof CompItemC && i._name === active) || null
    if (opts.file) projectState.file = asFile(opts.file)
    if (projectState.file) FS.put(projectState.file._p, 'aep')
    W.dirty = false
  }

  const globals = Object.assign({}, ENUMS, {
    CloseOptions: mkEnum(['DO_NOT_SAVE_CHANGES', 'PROMPT_TO_SAVE_CHANGES', 'SAVE_CHANGES'], 8600),
    app, $: dollar, system, File: FileC, Folder: FolderC, KeyframeEase: KeyframeEaseC, Shape: ShapeC, MarkerValue: MarkerValueC, TextDocument: TextDocumentC,
    ImportOptions: ImportOptionsC, CompItem: CompItemC, FootageItem: FootageItemC, FolderItem: FolderItemC, Item: ItemC, AVItem: AVItemC, Layer: LayerC, AVLayer: AVLayerC,
    TextLayer: TextLayerC, ShapeLayer: ShapeLayerC, CameraLayer: CameraLayerC, LightLayer: LightLayerC, PropertyBase: PropertyBaseH, PropertyGroup: PropertyGroupH,
    Property: PropertyH, SolidSource: SolidSourceC, FileSource: FileSourceC, PlaceholderSource: PlaceholderSourceC, OutputModule: OutputModuleC, RenderQueueItem: RQItemC,
    alert(m) { W.alerts.push(String(m)) }, confirm() { return true }, prompt(m, d) { return d === undefined ? '' : d },
  })
  if (opts.realm) {
    const vm = require('node:vm')
    W.realmArrayProto = vm.runInContext('Array.prototype', opts.realm); W.realmError = vm.runInContext('Error', opts.realm)
  }
  build()
  W.building = false

  const fake = {
    FAKE_MODEL_VERSION, globals, app, world: W, enums: ENUMS, project, projectState, A,
    get undoStack() { return U.stack }, get undoLog() { return U.log }, get ungroupedMutations() { return U.ungrouped },
    get suppressDepth() { return U.suppress }, get undoDepth() { return U.depth },
    assertBalanced,
    bindRealm(ctx) { const vm = require('node:vm'); W.realmArrayProto = vm.runInContext('Array.prototype', ctx); W.realmError = vm.runInContext('Error', ctx) },
    fs: { put: (p, c) => FS.put(FS.resolve(p), c), exists: (p) => !!FS.fileAt(FS.resolve(p)) || FS.isFolder(FS.resolve(p)), read: (p) => { const e = FS.fileAt(FS.resolve(p)); return e ? e.content : null }, list: () => Array.from(files.keys()) },
    comp: (name) => projectState.items.find((i) => i instanceof CompItemC && i._name === name) || null,
    rq,
  }
  return fake
}

module.exports = { makeApp, FAKE_MODEL_VERSION, ENUMS }
