// Self-tests for the fake After Effects (tests/ae_fake.cjs): the fake must be STRICT in the ways real AE is, otherwise
// host tests that pass against it prove nothing. Run: node tests/ae_fake_selftest.cjs
const assert = require('node:assert/strict')
const vm = require('node:vm')
const { makeApp, FAKE_MODEL_VERSION } = require('./ae_fake.cjs')
const { load } = require('./ae_host.cjs')

let n = 0
function test(name, fn) {
  try { fn(); n++ } catch (e) { console.log('FAIL: ' + name + '\n  ' + (e.stack || e).toString().split('\n').slice(0, 5).join('\n  ')); process.exitCode = 1 }
}
const throwsMsg = (fn, rx) => assert.throws(fn, (e) => rx.test(String(e.message)))

// a world whose host code is a function (evaluated in the fake's realm) so tests read like ExtendScript
function world(opts = {}) {
  const ctx = vm.createContext({})
  const fake = makeApp(Object.assign({ comps: [{ name: 'Main', layers: [{ type: 'solid', name: 'A' }, { type: 'solid', name: 'B' }, { type: 'solid', name: 'C' }] }] }, opts, { realm: ctx }))
  Object.assign(ctx, fake.globals)
  const run = (code) => vm.runInContext(code, ctx)
  run('var C = function (n) { for (var i = 1; i <= app.project.numItems; i++) { var it = app.project.item(i); if (it.name === n && it instanceof CompItem) return it } return null }')
  const grouped = (code) => run('(function(){ app.beginUndoGroup("t"); try { return (' + code + ') } finally { app.endUndoGroup() } })()')
  return { ctx, fake, run, grouped, comp: () => run('app.project.activeItem') }
}

test('model version is a positive integer', () => assert.ok(Number.isInteger(FAKE_MODEL_VERSION) && FAKE_MODEL_VERSION >= 1))

// ------------------------------------------------------------------------------------------------ indexing
test('layers are 1-based: layer(0) and layers[0] fail, layers[1] is the top', () => {
  const w = world()
  assert.equal(w.run('app.project.activeItem.layers[0]'), undefined)
  assert.equal(w.run('app.project.activeItem.layers[1].name'), 'A')
  assert.equal(w.run('app.project.activeItem.layer(3).name'), 'C')
  throwsMsg(() => w.run('app.project.activeItem.layer(0)'), /out of range/)
  throwsMsg(() => w.run('app.project.activeItem.layer(4)'), /out of range/)
  throwsMsg(() => w.run('app.project.activeItem.layer("nope")'), /No layer named/)
  assert.equal(w.run('app.project.activeItem.layers.byName("nope")'), null)
  assert.equal(w.run('app.project.item(1).name'), 'Main')
  throwsMsg(() => w.run('app.project.item(0)'), /out of range/)
})
test('selectedLayers is a 0-based array in the host realm; selectedProperties includes selected layers', () => {
  const w = world({ comps: [{ name: 'M', layers: [{ type: 'solid', name: 'A', selected: true }, { type: 'solid', name: 'B' }] }] })
  assert.equal(w.run('app.project.activeItem.selectedLayers instanceof Array'), true)
  assert.equal(w.run('app.project.activeItem.selectedLayers[0].name'), 'A')
  assert.equal(w.run('app.project.activeItem.selectedLayers.length'), 1)
  assert.equal(w.run('app.project.activeItem.selectedProperties[0].name'), 'A')
})
test('properties are addressed by matchName and by 1-based index; display names are refused', () => {
  const w = world()
  const L = 'app.project.activeItem.layer(1)'
  assert.equal(w.run(L + '.property("ADBE Transform Group").property("ADBE Position").name'), 'Position')
  assert.equal(w.run(L + '.property("ADBE Transform Group").property(2).matchName'), 'ADBE Position')
  assert.equal(w.run(L + '.property("ADBE Transform Group").property("Position")'), null)       // display name: locale-fragile
  assert.equal(w.run(L + '.property("ADBE Transform Group").property(0)'), null)
  assert.equal(w.run(L + '.property("Transform")'), null)
  const w2 = world({ allowDisplayNames: true })
  assert.equal(w2.run('app.project.activeItem.layer(1).property("ADBE Transform Group").property("Position").matchName'), 'ADBE Position')
  assert.equal(w.run(L + '.property("ADBE Transform Group").property("ADBE Position").propertyIndex'), 2)
  assert.equal(w.run(L + '.property("ADBE Transform Group").property("ADBE Position").propertyDepth'), 2)
  assert.equal(w.run(L + '.property("ADBE Transform Group").property("ADBE Position").propertyGroup(2).name'), 'A')
  assert.equal(w.run(L + '.property("ADBE Transform Group").property("ADBE Position").propertyGroup(1).matchName'), 'ADBE Transform Group')
  throwsMsg(() => w.run(L + '.property("ADBE Transform Group").property("ADBE Position").propertyGroup(3)'), /out of range/)
})

// ------------------------------------------------------------------------------------------------ stale references
test('a property reference taken before addProperty on an indexed group becomes invalid', () => {
  const w = world()
  w.run('var parade = app.project.activeItem.layer(1).property("ADBE Effect Parade")')
  w.grouped('(function(){ globalThis.first = parade.addProperty("ADBE Gaussian Blur 2"); return 1 })()')
  assert.equal(w.run('first.matchName'), 'ADBE Gaussian Blur 2')           // fresh: still fine
  w.grouped('parade.addProperty("ADBE Tint")')
  throwsMsg(() => w.run('first.matchName'), /Object is invalid/)            // stale after the second add
  assert.equal(w.run('parade.numProperties'), 2)                            // the group handle itself survives
  assert.equal(w.run('parade.property(1).matchName'), 'ADBE Gaussian Blur 2')   // re-fetch by propertyIndex works
  assert.equal(w.run('parade.property(2).name'), 'Tint')
})
test('references below a group that is not indexed do not go stale; removed layers and properties are invalid', () => {
  const w = world()
  w.run('var pos = app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Position")')
  w.grouped('app.project.activeItem.layer(1).property("ADBE Effect Parade").addProperty("ADBE Tint")')
  assert.equal(w.run('pos.matchName'), 'ADBE Position')
  w.run('var lyr = app.project.activeItem.layer(2)')
  w.grouped('lyr.remove()')
  throwsMsg(() => w.run('lyr.name'), /Object is invalid/)
  w.run('var fxp = app.project.activeItem.layer(1).property("ADBE Effect Parade").property(1)')
  w.grouped('fxp.remove()')
  throwsMsg(() => w.run('fxp.name'), /Object is invalid/)
  assert.equal(w.run('app.project.activeItem.layer(1).property("ADBE Effect Parade").numProperties'), 0)
})
test('addProperty rejects unknown or misplaced match names; canAddProperty agrees', () => {
  const w = world()
  const parade = 'app.project.activeItem.layer(1).property("ADBE Effect Parade")'
  assert.equal(w.run(parade + '.canAddProperty("ADBE Nope")'), false)
  assert.equal(w.run(parade + '.canAddProperty("ADBE Gaussian Blur 2")'), true)
  throwsMsg(() => w.grouped(parade + '.addProperty("ADBE Nope")'), /Unable to add/)
  throwsMsg(() => w.grouped('app.project.activeItem.layer(1).property("ADBE Transform Group").addProperty("ADBE Tint")'), /Unable to add/)
  assert.equal(w.grouped(parade + '.addProperty("ADBE Gaussian Blur 2").property("ADBE Gaussian Blur 2-0001").name'), 'Blurriness')
})

// ------------------------------------------------------------------------------------------------ keyframes + eases
test('KeyframeEase rejects influence outside 0.1..100', () => {
  const w = world()
  assert.equal(w.run('new KeyframeEase(0, 33).influence'), 33)
  throwsMsg(() => w.run('new KeyframeEase(0, 0)'), /between 0\.1 and 100/)
  throwsMsg(() => w.run('new KeyframeEase(0, 100.5)'), /between 0\.1 and 100/)
  throwsMsg(() => w.run('new KeyframeEase(0)'), /needs/)
  assert.equal(w.run('new KeyframeEase(0, 0.1).influence'), 0.1)
})
test('setTemporalEaseAtKey validates the array length against the value type (spatial = 1)', () => {
  const w = world()
  const pos = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Position")'
  const sc = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Scale")'
  const op = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  w.run('var E = function(n){ var a=[]; for (var i=0;i<n;i++) a.push(new KeyframeEase(0, 50)); return a }')
  w.grouped(pos + '.setValueAtTime(0,[0,0])'); w.grouped(pos + '.setValueAtTime(1,[10,10])')
  w.grouped(sc + '.setValueAtTime(0,[100,100])'); w.grouped(sc + '.setValueAtTime(1,[50,50])')
  w.grouped(op + '.setValueAtTime(0,0)'); w.grouped(op + '.setValueAtTime(1,100)')
  w.grouped(pos + '.setTemporalEaseAtKey(1, E(1), E(1))')                 // spatial: ONE ease
  throwsMsg(() => w.grouped(pos + '.setTemporalEaseAtKey(1, E(2), E(2))'), /needs 1 KeyframeEase/)
  w.grouped(sc + '.setTemporalEaseAtKey(1, E(2), E(2))')                  // 2D scale: two
  throwsMsg(() => w.grouped(sc + '.setTemporalEaseAtKey(1, E(1), E(1))'), /needs 2 KeyframeEase/)
  throwsMsg(() => w.grouped(sc + '.setTemporalEaseAtKey(1, E(2), E(1))'), /outEase needs 2/)
  w.grouped(op + '.setTemporalEaseAtKey(2, E(1))')                        // out defaults to in
  throwsMsg(() => w.grouped(op + '.setTemporalEaseAtKey(3, E(1))'), /out of range/)
  throwsMsg(() => w.grouped(op + '.setTemporalEaseAtKey(0, E(1))'), /out of range/)
  throwsMsg(() => w.grouped(op + '.setTemporalEaseAtKey(1, [1])'), /KeyframeEase objects/)
  assert.equal(w.run(op + '.keyOutTemporalEase(2)[0].influence'), 50)
  assert.equal(w.run(op + '.keyInInterpolationType(2) === KeyframeInterpolationType.BEZIER'), true)
  // a 3D layer's scale needs three
  w.grouped('app.project.activeItem.layer(2).threeDLayer = true')
  const sc3 = 'app.project.activeItem.layer(2).property("ADBE Transform Group").property("ADBE Scale")'
  w.grouped(sc3 + '.setValueAtTime(0,[1,1,1])')
  throwsMsg(() => w.grouped(sc3 + '.setTemporalEaseAtKey(1, E(2))'), /needs 3 KeyframeEase/)
  w.grouped(sc3 + '.setTemporalEaseAtKey(1, E(3))')
})
test('setValue on a keyed property throws (strict), setValueAtTime works; strict:false lets setValue through', () => {
  const w = world()
  const op = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  w.grouped(op + '.setValue(40)')
  assert.equal(w.run(op + '.value'), 40)
  w.grouped(op + '.setValueAtTime(1, 80)')
  throwsMsg(() => w.grouped(op + '.setValue(10)'), /keyframe/)
  assert.equal(w.run(op + '.numKeys'), 1)
  const loose = world({ strict: false })
  const op2 = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  loose.grouped(op2 + '.setValueAtTime(1, 80)'); loose.grouped(op2 + '.setValue(10)')
  assert.equal(loose.run(op2 + '.value'), 10)
})
test('setValue checks the value shape and clamps to min/max', () => {
  const w = world()
  const t = 'app.project.activeItem.layer(1).property("ADBE Transform Group")'
  throwsMsg(() => w.grouped(t + '.property("ADBE Opacity").setValue([50])'), /expected a number/)
  throwsMsg(() => w.grouped(t + '.property("ADBE Position").setValue(5)'), /array/)
  throwsMsg(() => w.grouped(t + '.property("ADBE Position").setValue([1])'), /expected 2 values/)
  throwsMsg(() => w.grouped(t + '.property("ADBE Position").setValue(["a", "b"])'), /array of 2 numbers/)
  w.grouped(t + '.property("ADBE Position").setValue([1, 2, 3])')           // z ignored on a 2D layer
  assert.equal(w.run('JSON.stringify(' + t + '.property("ADBE Position").value)'), '[1,2]')
  w.grouped(t + '.property("ADBE Opacity").setValue(250)')
  assert.equal(w.run(t + '.property("ADBE Opacity").value'), 100)
  assert.equal(w.run(t + '.property("ADBE Opacity").hasMax'), true)
  throwsMsg(() => w.run(t + '.property("ADBE Position").maxValue'), /no maximum/)
})
test('keys: 1-based, sorted, nearestKeyIndex, removeKey, valueAtTime for linear and hold', () => {
  const w = world()
  const op = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  w.grouped(op + '.setValueAtTime(2, 100)'); w.grouped(op + '.setValueAtTime(0, 0)'); w.grouped(op + '.setValueAtTime(1, 50)')
  assert.equal(w.run(op + '.keyTime(1)'), 0); assert.equal(w.run(op + '.keyTime(3)'), 2)
  assert.equal(w.run(op + '.nearestKeyIndex(1.9)'), 3)
  assert.equal(w.run(op + '.valueAtTime(0.5, false)'), 25)
  throwsMsg(() => w.run(op + '.keyTime(0)'), /out of range/)
  throwsMsg(() => w.run(op + '.keyValue(4)'), /out of range/)
  w.grouped(op + '.setInterpolationTypeAtKey(1, KeyframeInterpolationType.HOLD)')
  assert.equal(w.run(op + '.valueAtTime(0.5, false)'), 0)
  assert.equal(w.run(op + '.keyOutInterpolationType(1) === KeyframeInterpolationType.HOLD'), true)
  throwsMsg(() => w.grouped(op + '.setInterpolationTypeAtKey(1, 12345)'), /invalid or unsupported/)
  w.grouped(op + '.removeKey(2)'); assert.equal(w.run(op + '.numKeys'), 2)
  w.grouped(op + '.removeKey(1)'); w.grouped(op + '.removeKey(1)')
  assert.equal(w.run(op + '.numKeys'), 0); assert.equal(w.run(op + '.value'), 100)   // value stays at the last removed key
  assert.equal(w.grouped(op + '.addKey(1)'), 1)
})
test('selectedKeys returns 1-based indices; value follows comp.time', () => {
  const w = world()
  const op = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  w.grouped(op + '.setValueAtTime(0, 0)'); w.grouped(op + '.setValueAtTime(1, 100)'); w.run(op + '.setSelectedAtKey(2, true)')
  assert.equal(w.run('JSON.stringify(' + op + '.selectedKeys)'), '[2]')
  w.run('app.project.activeItem.time = 0.5')
  assert.equal(w.run(op + '.value'), 50)
})
test('dimensions separated: followers appear, leader refuses setValue, merging restores', () => {
  const w = world()
  const t = 'app.project.activeItem.layer(1).property("ADBE Transform Group")'
  w.grouped(t + '.property("ADBE Position").setValue([10, 20])')
  assert.equal(w.run(t + '.property("ADBE Position_0")'), null)
  w.grouped(t + '.property("ADBE Position").dimensionsSeparated = true')
  assert.equal(w.run(t + '.property("ADBE Position_0").value'), 10)
  assert.equal(w.run(t + '.property("ADBE Position_1").isSeparationFollower'), true)
  throwsMsg(() => w.grouped(t + '.property("ADBE Position").setValue([1, 2])'), /separated/)
  w.grouped(t + '.property("ADBE Position_0").setValueAtTime(0, 5)')
  w.grouped(t + '.property("ADBE Position").dimensionsSeparated = false')
  assert.equal(w.run('JSON.stringify(' + t + '.property("ADBE Position").valueAtTime(0, false))'), '[5,20]')
  throwsMsg(() => w.grouped(t + '.property("ADBE Opacity").dimensionsSeparated = true'), /not supported/)
})

// ------------------------------------------------------------------------------------------------ expressions
test('expressions: syntax errors disable the expression, a pluggable validator is honoured, canSetExpression gates', () => {
  const w = world()
  const op = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  w.grouped(op + '.expression = "wiggle(2, 30)"')
  assert.equal(w.run(op + '.expressionEnabled'), true); assert.equal(w.run(op + '.expressionError'), '')
  w.grouped(op + '.expression = "wiggle(2, "')
  assert.equal(w.run(op + '.expressionEnabled'), false); assert.match(w.run(op + '.expressionError'), /Syntax Error/)
  w.grouped(op + '.expression = ""'); assert.equal(w.run(op + '.expressionEnabled'), false)
  throwsMsg(() => w.grouped(op + '.expressionEnabled = true'), /empty expression/)
  throwsMsg(() => w.grouped('app.project.activeItem.layer(1).property("ADBE Marker").expression = "1"'), /cannot have an expression/)
  const v = world({ expressionValidator: (node, text) => (text.includes('bad') ? 'Error: bad' : '') })
  const op2 = 'app.project.activeItem.layer(1).property("ADBE Transform Group").property("ADBE Opacity")'
  v.grouped(op2 + '.expression = "bad()"'); assert.equal(v.run(op2 + '.expressionError'), 'Error: bad')
  assert.equal(w.run(op + '.canSetExpression'), true)
})

// ------------------------------------------------------------------------------------------------ text, shape, markers
test('TextDocument is a value: edits to a copy do nothing until set whole', () => {
  const w = world({ comps: [{ name: 'M', layers: [{ type: 'text', text: 'Hello' }] }] })
  const src = 'app.project.activeItem.layer(1).property("ADBE Text Properties").property("ADBE Text Document")'
  w.run('var d = ' + src + '.value; d.text = "Bye"; d.fontSize = 90')
  assert.equal(w.run(src + '.value.text'), 'Hello')
  w.grouped(src + '.setValue(d)')
  assert.equal(w.run(src + '.value.text'), 'Bye'); assert.equal(w.run(src + '.value.fontSize'), 90)
  assert.equal(w.run('app.project.activeItem.layer(1).name'), 'Bye')                  // text layers follow their text
  throwsMsg(() => w.grouped(src + '.setValue("plain")'), /TextDocument/)
  assert.equal(w.run(src + '.value === ' + src + '.value'), false)
})
test('Shape paths need matching vertex/tangent arrays; masks and shape contents add by match name', () => {
  const w = world()
  const L = 'app.project.activeItem.layer(1)'
  w.grouped(L + '.property("ADBE Mask Parade").addProperty("ADBE Mask Atom")')
  assert.equal(w.run(L + '.property("ADBE Mask Parade").property(1).name'), 'Mask 1')
  assert.equal(w.run(L + '.property("ADBE Mask Parade").property(1).isMask'), true)
  w.run('var sh = new Shape(); sh.vertices = [[0,0],[10,0],[10,10]]; sh.inTangents = [[0,0],[0,0]]; sh.outTangents = [[0,0],[0,0],[0,0]]')
  const mp = L + '.property("ADBE Mask Parade").property(1).property("ADBE Mask Shape")'
  throwsMsg(() => w.grouped(mp + '.setValue(sh)'), /same length/)
  w.run('sh.inTangents = [[0,0],[0,0],[0,0]]'); w.grouped(mp + '.setValue(sh)')
  assert.equal(w.run(mp + '.value.vertices.length'), 3)
  w.grouped('app.project.activeItem.layers.addShape()')
  const root = 'app.project.activeItem.layer(1).property("ADBE Root Vectors Group")'
  w.grouped(root + '.addProperty("ADBE Vector Group")')
  w.grouped(root + '.property(1).property("ADBE Vectors Group").addProperty("ADBE Vector Shape - Rect")')
  assert.equal(w.run(root + '.property(1).property("ADBE Vectors Group").property(1).property("ADBE Vector Rect Size").value[0]'), 100)
})
test('markers: setValueAtTime with a MarkerValue, keyTime by 1-based index, value by time', () => {
  const w = world()
  const mk = 'app.project.activeItem.markerProperty'
  w.grouped(mk + '.setValueAtTime(2, new MarkerValue("Beat"))'); w.grouped(mk + '.setValueAtTime(1, new MarkerValue("Intro"))')
  assert.equal(w.run(mk + '.numKeys'), 2); assert.equal(w.run(mk + '.keyTime(1)'), 1); assert.equal(w.run(mk + '.keyValue(2).comment'), 'Beat')
  assert.equal(w.run(mk + '.keyTime("Beat")'), 2)
  throwsMsg(() => w.grouped(mk + '.setValueAtTime(3, 5)'), /MarkerValue/)
  throwsMsg(() => w.grouped(mk + '.setValue(new MarkerValue("x"))'), /setValueAtTime/)
  w.grouped('app.project.activeItem.layer(1).property("ADBE Marker").setValueAtTime(0.5, new MarkerValue("L"))')
  assert.equal(w.run('app.project.activeItem.layer(1).property("ADBE Marker").numKeys'), 1)
})

// ------------------------------------------------------------------------------------------------ undo + dialogs
test('mutations outside an undo group throw (strictGroups); balanced groups are recorded with their ops', () => {
  const w = world()
  throwsMsg(() => w.run('app.project.activeItem.layer(1).name = "x"'), /outside an undo group/)
  w.run('app.beginUndoGroup("Rename"); app.project.activeItem.layer(1).name = "x"; app.endUndoGroup()')
  assert.equal(w.fake.undoStack.length, 1); assert.equal(w.fake.undoStack[0].label, 'Rename')
  assert.deepEqual(w.fake.undoStack[0].ops, ['layer.name'])
  w.run('app.beginUndoGroup("outer"); app.beginUndoGroup("inner"); app.project.activeItem.layer(1).label = 3; app.endUndoGroup(); app.endUndoGroup()')
  assert.equal(w.fake.undoStack.length, 2)           // nested groups join the outer one
  const loose = world({ strictGroups: false })
  loose.run('app.project.activeItem.layer(1).label = 4')
  assert.deepEqual(loose.fake.ungroupedMutations, ['layer.label'])
})
test('unbalanced undo groups and dialog suppression are detected', () => {
  const w = world()
  w.run('app.beginUndoGroup("never closed")')
  throwsMsg(() => w.fake.assertBalanced(), /unbalanced undo group/)
  w.run('app.endUndoGroup()'); w.fake.assertBalanced()
  throwsMsg(() => w.run('app.endUndoGroup()'), /without a matching/)
  w.run('app.beginSuppressDialogs()')
  throwsMsg(() => w.fake.assertBalanced(), /unbalanced dialog/)
  w.run('app.endSuppressDialogs(false)')
  throwsMsg(() => w.run('app.endSuppressDialogs(false)'), /without a matching/)
  throwsMsg(() => w.run('app.beginUndoGroup(5)'), /string/)
})
test('findMenuCommandId / executeCommand / purge are recorded', () => {
  const w = world({ menuCommands: { 'Save As': 99 } })
  assert.equal(w.run('app.findMenuCommandId("Save As")'), 99); assert.equal(w.run('app.findMenuCommandId("Nope")'), 0)
  w.run('app.executeCommand(99); app.purge(PurgeTarget.ALL_CACHES)')
  assert.deepEqual(w.fake.world.commands, [{ find: 'Save As', id: 99 }, { find: 'Nope', id: 0 }, { exec: 99 }])
  assert.equal(w.fake.world.purged.length, 1)
  throwsMsg(() => w.run('app.executeCommand("Save")'), /command id/)
  throwsMsg(() => w.run('app.purge(5)'), /PurgeTarget/)
})

// ------------------------------------------------------------------------------------------------ parenting
const near = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, a + ' !~ ' + b)
test('parent = keeps the layer visually in place (counter-transforms); setParentWithJump keeps the values', () => {
  const mk = () => {
    const w = world({ comps: [{ name: 'M', width: 1000, height: 1000, layers: [{ type: 'solid', name: 'child', width: 100, height: 100 }, { type: 'null', name: 'parent' }] }] })
    w.grouped('(function(){ var t = app.project.activeItem.layer("parent").property("ADBE Transform Group"); t.property("ADBE Position").setValue([300, 200]); t.property("ADBE Rotate Z").setValue(90); t.property("ADBE Scale").setValue([200, 200]); t.property("ADBE Anchor Point").setValue([0, 0]) })()')
    w.grouped('(function(){ var t = app.project.activeItem.layer("child").property("ADBE Transform Group"); t.property("ADBE Position").setValue([500, 500]); t.property("ADBE Anchor Point").setValue([50, 50]) })()')
    return w
  }
  const tv = (w, m) => w.run('(function(){ var v = app.project.activeItem.layer("child").property("ADBE Transform Group").property("' + m + '").value; return typeof v === "number" ? v : [v[0], v[1]] })()')
  const w = mk()
  const worldPos = (ww) => {   // where the child's anchor lands in the comp: parent maps its layer space (rot 90, scale 2, pos 300,200)
    const p = ww.run('app.project.activeItem.layer("child").property("ADBE Transform Group").property("ADBE Position").value')
    const hasParent = ww.run('app.project.activeItem.layer("child").parent !== null')
    if (!hasParent) return [p[0], p[1]]
    const sx = 2, a = Math.PI / 2
    return [300 + sx * (Math.cos(a) * p[0] - Math.sin(a) * p[1]), 200 + sx * (Math.sin(a) * p[0] + Math.cos(a) * p[1])]
  }
  w.grouped('app.project.activeItem.layer("child").parent = app.project.activeItem.layer("parent")')
  const [x, y] = worldPos(w)
  near(x, 500, 1e-4); near(y, 500, 1e-4)                         // did not move on screen
  near(tv(w, 'ADBE Scale')[0], 50, 1e-4)                         // the child's scale counters the parent's 200%
  near(tv(w, 'ADBE Rotate Z'), -90, 1e-4)                        // and its rotation the parent's 90 degrees
  w.grouped('app.project.activeItem.layer("child").parent = null')
  near(tv(w, 'ADBE Position')[0], 500, 1e-4); near(tv(w, 'ADBE Scale')[0], 100, 1e-4); near(tv(w, 'ADBE Rotate Z') % 360, 0, 1e-4)
  const j = mk()
  j.grouped('app.project.activeItem.layer("child").setParentWithJump(app.project.activeItem.layer("parent"))')
  assert.equal(JSON.stringify(tv(j, 'ADBE Position')), '[500,500]')    // values untouched: the layer jumps
  assert.equal(tv(j, 'ADBE Scale')[0], 100)
  const [jx, jy] = worldPos(j)
  assert.ok(Math.abs(jx - 500) > 50 || Math.abs(jy - 500) > 50)
})
test('parenting rejects cycles, other comps and non-layers', () => {
  const w = world({ comps: [{ name: 'M', layers: [{ type: 'solid', name: 'A' }, { type: 'solid', name: 'B' }] }, { name: 'Other', layers: [{ type: 'solid', name: 'X' }] }] })
  w.grouped('C("M").layer("A").parent = C("M").layer("B")')
  throwsMsg(() => w.grouped('C("M").layer("B").parent = C("M").layer("A")'), /ancestor/)
  throwsMsg(() => w.grouped('C("M").layer("A").parent = C("M").layer("A")'), /ancestor/)
  throwsMsg(() => w.grouped('C("M").layer("A").parent = C("Other").layer("X")'), /same composition/)
  throwsMsg(() => w.grouped('C("M").layer("A").parent = 5'), /not a layer/)
  w.grouped('C("M").layer("B").remove()')
  assert.equal(w.run('C("M").layer("A").parent'), null)    // children of a removed layer lose their parent
})
test('layer order: moveBefore/After/ToBeginning/ToEnd, duplicate, index', () => {
  const w = world()
  const names = () => w.run('(function(){ var o = []; var c = app.project.activeItem; for (var i = 1; i <= c.numLayers; i++) o.push(c.layer(i).name); return o.join(",") })()')
  assert.equal(names(), 'A,B,C')
  w.grouped('app.project.activeItem.layer("C").moveBefore(app.project.activeItem.layer("A"))'); assert.equal(names(), 'C,A,B')
  w.grouped('app.project.activeItem.layer("C").moveAfter(app.project.activeItem.layer("B"))'); assert.equal(names(), 'A,B,C')
  w.grouped('app.project.activeItem.layer("A").moveToEnd()'); assert.equal(names(), 'B,C,A')
  w.grouped('app.project.activeItem.layer("A").moveToBeginning()'); assert.equal(names(), 'A,B,C')
  w.grouped('app.project.activeItem.layer("B").duplicate()'); assert.equal(names(), 'A,B,B,C')
  assert.equal(w.run('app.project.activeItem.layer(2).index'), 2)
  throwsMsg(() => w.grouped('app.project.activeItem.layer(1).moveBefore(app.project.activeItem.layer(1))'), /another layer/)
})
test('new layers go on top; add* validate arguments; precompose kills the old references', () => {
  const w = world()
  w.grouped('app.project.activeItem.layers.addNull()'); assert.equal(w.run('app.project.activeItem.layer(1).name'), 'Null 1')
  assert.equal(w.run('app.project.activeItem.layer(1).nullLayer'), true)
  throwsMsg(() => w.grouped('app.project.activeItem.layers.addSolid([2,0,0], "x", 10, 10, 1)'), /color/)
  throwsMsg(() => w.grouped('app.project.activeItem.layers.addSolid([1,0,0], "x", 0, 10, 1)'), /out of range/)
  throwsMsg(() => w.grouped('app.project.activeItem.layers.addText(5)'), /string or a TextDocument/)
  throwsMsg(() => w.grouped('app.project.activeItem.layers.add(app.project.rootFolder)'), /footage or composition/)
  throwsMsg(() => w.grouped('app.project.activeItem.layers.add(app.project.activeItem)'), /contain itself/)
  w.run('var old = app.project.activeItem.layer(2)')
  w.grouped('app.project.activeItem.layers.precompose([2, 3], "Pre", true)')
  throwsMsg(() => w.run('old.name'), /Object is invalid/)
  assert.equal(w.run('app.project.activeItem.numLayers'), 3)
  assert.equal(w.run('app.project.activeItem.layer(2).source.name'), 'Pre')
  assert.equal(w.run('C("Pre").numLayers'), 2)                       // GUESS-marked behaviour: layers move into Pre
  throwsMsg(() => w.grouped('app.project.activeItem.layers.precompose([1, 2], "P2", false)'), /single layer/)
  throwsMsg(() => w.grouped('app.project.activeItem.layers.precompose([9], "P2", true)'), /valid 1-based/)
})
test('addComp checks the documented ranges; comp setters validate', () => {
  const w = world()
  throwsMsg(() => w.grouped('app.project.items.addComp("x", 3, 100, 1, 5, 25)'), /out of range/)
  throwsMsg(() => w.grouped('app.project.items.addComp("x", 100, 100, 1, 5, 100)'), /out of range/)
  throwsMsg(() => w.grouped('app.project.items.addComp("x", 100, 100, 1, 5)'), /needs/)
  const c = w.grouped('app.project.items.addComp("New", 640, 360, 1, 5, 25).name')
  assert.equal(c, 'New')
  throwsMsg(() => w.grouped('app.project.activeItem.frameRate = 0'), /out of range/)
  w.grouped('app.project.activeItem.workAreaStart = 99'); assert.equal(w.run('app.project.activeItem.workAreaStart'), 10)
})
test('version gates: setTrackMatte exists only from 23; fonts only from 24', () => {
  const old = world({ version: 22 })
  assert.equal(old.run('typeof AVLayer.prototype.setTrackMatte'), 'undefined')
  assert.equal(old.run('typeof app.fonts'), 'undefined')
  assert.equal(old.run('app.version'), '22.0x31')
  const mid = world({ version: 23 })
  assert.equal(mid.run('typeof AVLayer.prototype.setTrackMatte'), 'function'); assert.equal(mid.run('typeof app.fonts'), 'undefined')
  const now = world({ version: '26.1x12' })
  assert.equal(now.run('typeof app.fonts'), 'object'); assert.equal(now.run('parseFloat(app.version)'), 26.1)
  now.grouped('app.project.activeItem.layer(2).setTrackMatte(app.project.activeItem.layer(1), TrackMatteType.ALPHA)')
  assert.equal(now.run('app.project.activeItem.layer(2).trackMatteType === TrackMatteType.ALPHA'), true)
  assert.equal(now.run('app.project.activeItem.layer(1).isTrackMatte'), true)
  assert.equal(now.run('app.project.activeItem.layer(1).enabled'), false)
  throwsMsg(() => now.grouped('app.project.activeItem.layer(2).setTrackMatte(app.project.activeItem.layer(2), TrackMatteType.ALPHA)'), /another AVLayer/)
  assert.equal(now.run('app.fonts.getFontsByPostScriptName("ArialMT").length'), 1)
})
test('time remap, 3D toggle, adjustment layer, label and name behave', () => {
  const w = world({ items: [{ kind: 'footage', path: 'D:/m/clip.mp4' }], comps: [{ name: 'M', layers: [{ type: 'footage', source: 'clip.mp4' }, { type: 'solid', name: 'S' }] }] })
  assert.equal(w.run('app.project.activeItem.layer(1).name'), 'clip.mp4')
  assert.equal(w.run('app.project.activeItem.layer(1).canSetTimeRemapEnabled'), true)
  assert.equal(w.run('app.project.activeItem.layer(2).canSetTimeRemapEnabled'), false)
  w.grouped('app.project.activeItem.layer(1).timeRemapEnabled = true')
  assert.equal(w.run('app.project.activeItem.layer(1).property("ADBE Time Remapping").numKeys'), 2)
  throwsMsg(() => w.grouped('app.project.activeItem.layer(2).timeRemapEnabled = true'), /cannot be time-remapped/)
  w.grouped('app.project.activeItem.layer(2).threeDLayer = true')
  const t = 'app.project.activeItem.layer(2).property("ADBE Transform Group")'
  assert.equal(w.run('JSON.stringify(' + t + '.property("ADBE Position").value)'), '[960,540,0]')
  assert.ok(w.run(t + '.property("ADBE Orientation") !== null'))
  w.grouped('app.project.activeItem.layer(2).threeDLayer = false')
  assert.equal(w.run(t + '.property("ADBE Orientation")'), null)
  throwsMsg(() => w.grouped('app.project.activeItem.layer(2).label = 17'), /0 to 16/)
  w.grouped('app.project.activeItem.layer(2).name = "Renamed"'); assert.equal(w.run('app.project.activeItem.layer(2).name'), 'Renamed')
  throwsMsg(() => w.grouped('app.project.activeItem.layer(2).blendingMode = 99999'), /BlendingMode/)
  w.grouped('app.project.activeItem.layer(2).blendingMode = BlendingMode.MULTIPLY')
})

// ------------------------------------------------------------------------------------------------ files, import, render queue
test('File: name is URI-encoded, fsName is native (Windows), copy needs the target folder and the scripting preference', () => {
  const w = world({ files: { 'D:/Work/My Project.aep': 'x' } })
  assert.equal(w.run('new File("D:/Work/My Project.aep").name'), 'My%20Project.aep')
  assert.equal(w.run('new File("D:/Work/My Project.aep").displayName'), 'My Project.aep')
  assert.equal(w.run('new File("D:/Work/My Project.aep").fsName'), 'D:\\Work\\My Project.aep')
  assert.equal(w.run('new File("/d/Work/a.txt").fsName'), 'D:\\Work\\a.txt')
  assert.equal(w.run('new File("D:/Work/My Project.aep").exists'), true)
  assert.equal(w.run('new File("d:/work/my project.aep").exists'), true)                     // case-insensitive on Windows
  assert.equal(w.run('new File("D:/Work/My Project.aep").copy("D:/Nope/b.aep")'), false)
  assert.equal(w.run('new Folder("D:/Work/Backups").create()'), true)
  assert.equal(w.run('new File("D:/Work/My Project.aep").copy("D:/Work/Backups/b.aep")'), true)
  assert.equal(w.run('new File("D:/Work/Backups/b.aep").exists'), true)
  assert.equal(w.run('new File("D:/Work/Backups/b.aep").parent.fsName'), 'D:\\Work\\Backups')
  const f = world({ files: { 'D:/a.txt': 'x' }, scriptingWrite: false })
  assert.equal(f.run('new File("D:/a.txt").copy("D:/b.txt")'), false)
  assert.equal(f.run('var q = new File("D:/c.txt"); q.open("w")'), false)
  assert.equal(f.run('app.preferences.getPrefAsLong("Main Pref Section", "Pref_SCRIPTING_FILE_NETWORK_SECURITY")'), 0)
  throwsMsg(() => f.run('app.preferences.getPrefAsLong("Main Pref Section v2", "Pref_SCRIPTING_FILE_NETWORK_SECURITY")'), /Unable to get preference/)
  const g = world()
  assert.equal(g.run('var q = new File("C:/Users/nimbus/Documents/t.txt"); q.open("w") && q.write("hi") && q.close()'), true)
  assert.equal(g.run('var r = new File("C:/Users/nimbus/Documents/t.txt"); r.open("r"); r.read()'), 'hi')
  assert.equal(g.run('File.openDialog()'), null)
})
test('project.save needs a path once; importFile needs ImportOptions and an existing file', () => {
  const w = world({ projectDirty: true, files: { 'D:/m/a.mp4': 'x', 'D:/m/readme.txt': 'x' } })
  assert.equal(world({}).run('app.project.dirty'), undefined)   // not in Adobe's Project docs: absent unless opts.projectDirty
  throwsMsg(() => w.run('app.project.save()'), /never been saved/)
  w.fake.fs.put('D:/Work/.keep', '')
  w.run('app.project.save(new File("D:/Work/p.aep"))'); assert.equal(w.run('app.project.file.fsName'), 'D:\\Work\\p.aep'); assert.equal(w.run('app.project.dirty'), false)
  throwsMsg(() => w.run('app.project.save(new File("D:/NoFolder/p.aep"))'), /folder does not exist/)
  throwsMsg(() => w.grouped('app.project.importFile(new File("D:/m/a.mp4"))'), /ImportOptions/)
  throwsMsg(() => w.grouped('app.project.importFile(new ImportOptions(new File("D:/m/missing.mp4")))'), /does not exist/)
  throwsMsg(() => w.grouped('app.project.importFile(new ImportOptions(new File("D:/m/readme.txt")))'), /cannot be imported/)
  assert.equal(w.grouped('app.project.importFile(new ImportOptions(new File("D:/m/a.mp4"))).name'), 'a.mp4')
  assert.equal(w.run('app.project.dirty'), true)
  assert.equal(w.run('new ImportOptions(new File("D:/m/a.mp4")).canImportAs(ImportAsType.PROJECT)'), false)
  assert.equal(w.run('app.project.item(app.project.numItems).hasVideo'), true)
})
test('render queue: templates, applyTemplate, output file queues the item, canQueueInAME, render', () => {
  const w = world({ templates: ['Lossless', 'Nimbus H264'] })
  const rq = 'app.project.renderQueue'
  w.grouped('app.project.renderQueue.items.add(app.project.activeItem)')
  assert.equal(w.run(rq + '.numItems'), 1)
  assert.equal(w.run(rq + '.item(1).status === RQItemStatus.NEEDS_OUTPUT'), true)
  assert.equal(w.run('JSON.stringify(' + rq + '.item(1).outputModule(1).templates)'), '["Lossless","Nimbus H264"]')
  w.grouped(rq + '.item(1).outputModule(1).applyTemplate("Nimbus H264")')
  throwsMsg(() => w.grouped(rq + '.item(1).outputModule(1).applyTemplate("Nope")'), /no such template/)
  throwsMsg(() => w.grouped(rq + '.item(1).outputModule(1).file = "D:/x.mov"'), /must be a File/)
  w.grouped(rq + '.item(1).outputModule(1).file = new File("D:/out/x.mov")')
  assert.equal(w.run(rq + '.item(1).status === RQItemStatus.QUEUED'), true)
  assert.equal(w.run(rq + '.canQueueInAME'), true)
  throwsMsg(() => w.run(rq + '.item(2)'), /out of range/); assert.equal(w.run(rq + '.items[1].comp.name'), 'Main')
  w.run(rq + '.render()'); assert.equal(w.run(rq + '.item(1).status === RQItemStatus.DONE'), true)
  assert.equal(world({ ame: false }).run('app.project.renderQueue.canQueueInAME'), false)
  throwsMsg(() => world({ ame: false }).run('app.project.renderQueue.queueInAME(true)'), /Media Encoder/)
  throwsMsg(() => w.run(rq + '.render()'), /no queued items/)
})
test('effects list and enums are present; enum numbers are not guessable', () => {
  const w = world()
  assert.ok(w.run('app.effects.length') >= 10)
  assert.equal(w.run('app.effects[0].matchName'), 'ADBE Gaussian Blur 2')
  assert.equal(w.run('KeyframeInterpolationType.LINEAR'), 6612)
  assert.equal(w.run('PropertyType.PROPERTY'), 6212)
  assert.notEqual(w.run('PropertyValueType.OneD'), 0)
  assert.equal(w.run('new Shape().closed'), true)
})
// ------------------------------------------------------------------------------------------------ review additions
test('mask mode/inverted are attributes of the mask group (MaskMode enum), not child properties', () => {
  const w = world()
  w.grouped('app.project.activeItem.layer(1).property("ADBE Mask Parade").addProperty("ADBE Mask Atom")')
  const M = 'app.project.activeItem.layer(1).property("ADBE Mask Parade").property(1)'
  assert.equal(w.run(M + '.maskMode === MaskMode.ADD'), true)
  w.grouped(M + '.maskMode = MaskMode.SUBTRACT'); w.grouped(M + '.inverted = true')
  assert.equal(w.run(M + '.maskMode === MaskMode.SUBTRACT'), true); assert.equal(w.run(M + '.inverted'), true)
  throwsMsg(() => w.grouped(M + '.maskMode = 3'), /MaskMode/)
  assert.equal(w.run(M + '.property("ADBE Mask Mode")'), null)
  assert.equal(w.run(M + '.numProperties'), 4)
})
test('importFile as COMP returns the CompItem; a project has no .dirty unless asked', () => {
  const w = world({ files: { 'D:/m/art.psd': 'x' } })
  const io = 'var io = new ImportOptions(new File("D:/m/art.psd")); io.importAs = ImportAsType.COMP; '
  assert.equal(w.grouped('(function(){ ' + io + 'return app.project.importFile(io) instanceof CompItem })()'), true)
  assert.equal(w.run('"dirty" in app.project'), false)
})
test('camera zoom follows the comp width (50mm preset), position z is minus the zoom', () => {
  const w = world()
  w.grouped('app.project.activeItem.layers.addCamera("Cam", [960, 540])')
  const zoom = w.run('app.project.activeItem.layer(1).property("ADBE Camera Options Group").property("ADBE Camera Zoom").value')
  assert.ok(Math.abs(zoom - 2666.67) < 0.01, 'zoom ' + zoom)
  assert.ok(Math.abs(w.run('app.project.activeItem.layer(1).transform.position.value[2]') + zoom) < 0.01)
})
test('Folder.getFiles keeps the case of names on Windows and lists sub-folders as Folder objects', () => {
  const w = world({ files: { 'D:/Media/Clip A.MP4': 'x', 'D:/Media/Sub/x.mov': 'x' } })
  assert.equal(w.run('new Folder("D:/Media").getFiles().length'), 2)
  assert.equal(w.run('new Folder("D:/Media").getFiles("*.mp4")[0].displayName'), 'Clip A.MP4')
  assert.equal(w.run('new Folder("D:/Media").getFiles("Sub")[0] instanceof Folder'), true)
})

test('the real host bundle runs against the fake: envelopes, undo balance, 1-call-1-group', () => {
  const h = load({ comps: [{ name: 'M', layers: [{ type: 'solid', name: 'A' }] }], file: 'D:/Work/Promo.aep' })
  assert.equal(h.expectOk('aePing').version, 26)
  assert.equal(h.expectOk('aeSnapshot', {}).layers[0].name, 'A')
  assert.match(h.expectErr('nope', {}), /Unsupported/)
  assert.equal(h.expectOk('aeSetupProbe').caps.undoGroup, true)
  const b = h.batch([['aePing'], ['aePing']])
  assert.equal(b.data.results.length, 2)
  assert.ok(h.run('typeof aeDispatch') === 'function')
})

console.log(n + ' passed')
