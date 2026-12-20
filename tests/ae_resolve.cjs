// host/nimbus/resolve.jsx (aeResolveCheck, aeAliasMark/Find, aeResolveSelect, aeResolveCaps, aeResolveScratch) through the
// real 00_core.jsx dispatcher, against a small fake After Effects object model with real group/leaf/separation behaviour.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const host = ['00_core.jsx', 'resolve.jsx'].map(f => fs.readFileSync(path.join(dir, f), 'utf8')).join('\n')

// PropertyValueType per the scripting guide: ThreeD_SPATIAL 6613, ThreeD 6614, TwoD_SPATIAL 6615, TwoD 6616, OneD 6617
const PropertyType = { PROPERTY: 6212, INDEXED_GROUP: 6213, NAMED_GROUP: 6214 }
class CompItem {}

// groups hold children by matchName (and by position for numeric steps); leaves carry value metadata
class Group {
    constructor(matchName, kids = [], type = PropertyType.NAMED_GROUP) {
        this.matchName = matchName; this.name = matchName; this.propertyType = type
        this._kids = kids; kids.forEach(k => { k.parent = this })
    }
    get numProperties() { return this._kids.length }
    property(step) {
        if (typeof step === 'number') return this._kids[step - 1] || null   // AE: 1-based
        return this._kids.find(k => k.matchName === step && !k.hidden) || null
    }
}
class Leaf {
    constructor(matchName, valueType, extra = {}) {
        Object.assign(this, { matchName, name: matchName, propertyType: PropertyType.PROPERTY, propertyValueType: valueType,
            numKeys: 0, canSetExpression: true }, extra)
    }
}
// Position: when dimensionsSeparated flips, the X/Y leaves appear (hidden before)
function transform(sep = false) {
    const pos = new Leaf('ADBE Position', 6615, { numKeys: 2, _sep: sep })
    Object.defineProperty(pos, 'dimensionsSeparated', { get() { return this._sep }, set(v) { this._sep = v; this.onSep && this.onSep(v) } })
    const px = new Leaf('ADBE Position_0', 6617, { hidden: !sep }), py = new Leaf('ADBE Position_1', 6617, { hidden: !sep })
    pos.onSep = v => { px.hidden = py.hidden = !v }
    return new Group('ADBE Transform Group', [
        new Leaf('ADBE Anchor Point', 6615), pos, px, py, new Leaf('ADBE Scale', 6615),
        new Leaf('ADBE Rotate Z', 6617), new Leaf('ADBE Opacity', 6617)])
}
function makeLayer(index, name, o = {}) {
    const l = { index, name, comment: '', selected: false, label: 1,
        _root: new Group('root', [transform(!!o.sep),
            new Group('ADBE Mask Parade', [new Group('ADBE Mask Atom', [new Leaf('ADBE Mask Feather', 6615)], PropertyType.NAMED_GROUP),
                                           new Group('ADBE Mask Atom', [new Leaf('ADBE Mask Feather', 6615)], PropertyType.NAMED_GROUP)], PropertyType.INDEXED_GROUP),
            new Group('ADBE Audio Group', [new Leaf('ADBE Audio Levels', 6615)])]),
        remove() { l._gone = true }, ...o }
    l.property = step => l._root.property(step)
    // layer.property('ADBE Transform Group') etc work through the root; the root itself is not exposed
    return l
}
function makeApp(names, opts = {}) {
    const layers = names.map((n, i) => makeLayer(i + 1, n, opts[n] || {}))
    const comp = new CompItem()
    Object.defineProperties(comp, {
        numLayers: { get() { return this._layers.length } },
        selectedLayers: { get() { return this._layers.filter(l => l.selected) } } })   // a plain 0-based array, like AE
    Object.assign(comp, { width: 1920, height: 1080, pixelAspect: 1, _layers: layers, layer(i) { return this._layers[i - 1] },
        layers: { addSolid(color, name, w, h, pa, dur) {
            const l = makeLayer(0, name); l.index = comp._layers.push(l); l.remove = () => origRemove(l); return l } } })
    // reindex helper for remove
    const origRemove = l => { comp._layers = comp._layers.filter(x => x !== l); comp._layers.forEach((x, i) => { x.index = i + 1 }) }
    layers.forEach(l => { l.remove = () => origRemove(l) })
    const app = { version: '26.0x31', project: { activeItem: comp }, undo: [], open: 0,
        beginUndoGroup(l) { this.undo.push(l); this.open++ }, endUndoGroup() { this.open-- }, beginSuppressDialogs() {}, endSuppressDialogs() {} }
    return { app, comp, layers }
}
function boot(names, opts) {
    const m = makeApp(names, opts)
    const ctx = { app: m.app, CompItem, PropertyType, JSON: undefined }
    delete ctx.JSON
    vm.runInNewContext(host, ctx)
    const call = (fn, args) => JSON.parse(ctx.aeDispatch(fn, JSON.stringify(args || {})))
    return { ...m, call, ctx }
}
const TG = 'ADBE Transform Group'
const FIVE = [[TG, 'ADBE Position'], [TG, 'ADBE Scale'], [TG, 'ADBE Rotate Z'], [TG, 'ADBE Opacity'], [TG, 'ADBE Anchor Point']]

// 1. the five transform paths resolve; a bad one is reported with a reason, not thrown
{
    const t = boot(['Logo', 'Title'])
    let r = t.call('aeResolveCheck', { layerIndex: 1, pathJson: FIVE })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.ok, true)
    assert.equal(r.data.layer.name, 'Logo')
    assert.equal(r.data.results.length, 5)
    const pos = r.data.results[0]
    assert.equal(pos.exists, true)
    assert.equal(pos.matchName, 'ADBE Position')
    assert.equal(pos.propertyValueType, 6615)
    assert.equal(pos.numKeys, 2)
    assert.equal(pos.canSetExpression, true)
    assert.equal(pos.dimensionsSeparated, false)
    assert.equal(r.data.results[3].numKeys, 0)
    assert.equal(r.data.results[3].dimensionsSeparated, false)   // not a position path

    // one path as a JSON string works too (dispatch turns arrays into JSON for *Json parameters)
    r = t.call('aeResolveCheck', { layerIndex: 2, pathJson: JSON.stringify([TG, 'ADBE Scale']) })
    assert.equal(r.data.results.length, 1)
    assert.equal(r.data.ok, true)

    r = t.call('aeResolveCheck', { layerIndex: 1, pathJson: [[TG, 'ADBE Nope']] })
    assert.equal(r.success, true)
    assert.equal(r.data.ok, false)
    assert.equal(r.data.results[0].exists, false)
    assert.match(r.data.results[0].reason, /no property 'ADBE Nope'/)
}

// 2. 1-based layer guard (comp.layer is 1-based)
{
    const t = boot(['A', 'B', 'C'])
    for (const [i, re] of [[0, /count from 1/], [4, /this comp has 3 layers/], [-1, /count from 1/], [1.5, /whole number/], ['x', /whole number/]]) {
        const r = t.call('aeResolveCheck', { layerIndex: i, pathJson: [TG, 'ADBE Scale'] })
        assert.equal(r.success, false, String(i))
        assert.match(r.error, re, String(i))
    }
    assert.equal(t.call('aeResolveCheck', { layerIndex: 3, pathJson: [TG, 'ADBE Scale'] }).data.layer.name, 'C')
    assert.equal(t.call('aeResolveCheck', { layerIndex: 1, pathJson: [] }).success, false)
}

// 3. separated dimensions: X/Y exist only once position is separated, and the reason says so
{
    const off = boot(['A'])
    let r = off.call('aeResolveCheck', { layerIndex: 1, pathJson: [[TG, 'ADBE Position_0'], [TG, 'ADBE Position_1']] })
    assert.equal(r.data.ok, false)
    assert.match(r.data.results[0].reason, /not separated/)
    assert.equal(r.data.results[0].dimensionsSeparated, false)

    const on = boot(['A'], { A: { sep: true } })
    r = on.call('aeResolveCheck', { layerIndex: 1, pathJson: [[TG, 'ADBE Position_0'], [TG, 'ADBE Position_1'], [TG, 'ADBE Position']] })
    assert.equal(r.data.ok, true, JSON.stringify(r))
    assert.equal(r.data.results[0].dimensionsSeparated, true)
    assert.equal(r.data.results[2].dimensionsSeparated, true)
    assert.equal(r.data.results[1].propertyValueType, 6617)

    // separating through the scratch helper makes them appear
    const t = boot(['A'])
    const made = t.call('aeResolveScratch', { action: 'make', separate: true }).data
    r = t.call('aeResolveCheck', { layerIndex: made.index, pathJson: [[TG, 'ADBE Position_0'], [TG, 'ADBE Position_1']] })
    assert.equal(r.data.ok, true)
}

// 4. numeric steps (masks) and groups
{
    const t = boot(['A'])
    let r = t.call('aeResolveCheck', { layerIndex: 1, pathJson: [['ADBE Mask Parade', 2, 'ADBE Mask Feather'], ['ADBE Mask Parade', 3, 'ADBE Mask Feather'],
        ['ADBE Mask Parade', 0, 'ADBE Mask Feather'], ['ADBE Audio Group', 'ADBE Audio Levels'], [TG, 'ADBE Scale', 'ADBE Deeper'], [TG]] })
    const rows = r.data.results
    assert.equal(rows[0].exists, true)
    assert.equal(rows[1].exists, false); assert.match(rows[1].reason, /group has 2 items, no item 3/)
    assert.equal(rows[2].exists, false); assert.match(rows[2].reason, /must be 1 or more/)
    assert.equal(rows[3].exists, true)
    assert.equal(rows[4].exists, false); assert.match(rows[4].reason, /not a group/)
    assert.equal(rows[5].exists, true); assert.equal(rows[5].isGroup, true); assert.equal(rows[5].numKeys, null)
    assert.equal(rows[5].canSetExpression, false)
}

// 5. aliases in the comment: add, move to another layer, keep the user's own comment, remove, find, undo groups
{
    const t = boot(['Logo', 'Title', 'BG'])
    t.layers[0].comment = 'client approved'
    let r = t.call('aeAliasMark', { layerIndex: 1, alias: 'The Logo ' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true)
    assert.deepEqual([...r.data.aliases], ['the logo'])
    assert.equal(t.layers[0].comment, 'client approved {nimbus:alias=the logo}')
    assert.deepEqual(t.app.undo, ['Name layer'])
    assert.equal(t.app.open, 0)

    t.call('aeAliasMark', { layerIndex: 1, alias: 'hero' })
    assert.equal(t.layers[0].comment, 'client approved {nimbus:alias=the logo|hero}')
    // the same alias on another layer moves it
    r = t.call('aeAliasMark', { layerIndex: 3, alias: 'hero' })
    assert.equal(t.layers[0].comment, 'client approved {nimbus:alias=the logo}')
    assert.equal(t.layers[2].comment, '{nimbus:alias=hero}')
    assert.deepEqual(t.call('aeAliasFind', { alias: 'Hero' }).data, { index: 3, name: 'BG' })
    // survives a rename
    t.layers[2].name = 'Backdrop'
    assert.deepEqual(t.call('aeAliasFind', { alias: 'hero' }).data, { index: 3, name: 'Backdrop' })
    assert.equal(t.call('aeAliasFind', { alias: 'nobody' }).data, null)
    // remove
    r = t.call('aeAliasMark', { layerIndex: 3, alias: 'hero', remove: true })
    assert.equal(r.data.verified, true)
    assert.equal(t.layers[2].comment, '')
    assert.equal(t.call('aeAliasMark', { layerIndex: 0, alias: 'x' }).success, false)
    assert.equal(t.call('aeAliasMark', { layerIndex: 1, alias: ' {}| ' }).success, false)
    assert.equal(t.call('aeAliasMark', { layerIndex: 1, alias: 'x', remove: true }).data.verified, true)
}

// 6. selection: 1-based in, read back through selectedLayers, 0 is refused, replace vs additive
{
    const t = boot(['A', 'B', 'C', 'D'])
    t.layers[3].selected = true
    let r = t.call('aeResolveSelect', { indices: [1, 3] })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.deepEqual([...r.data.selected], [1, 3])
    assert.equal(r.data.verified, true)
    assert.equal(t.layers[3].selected, false)
    r = t.call('aeResolveSelect', { indices: [2], additive: true })
    assert.deepEqual([...r.data.selected], [1, 2, 3])
    assert.equal(r.data.verified, true)
    for (const bad of [[0], [5], [1, 9]]) {
        const before = t.layers.map(l => l.selected).join()
        assert.equal(t.call('aeResolveSelect', { indices: bad }).success, false)
        assert.equal(t.layers.map(l => l.selected).join(), before, 'a rejected selection must change nothing')
    }
    assert.equal(t.call('aeResolveSelect', { indices: [] }).success, false)
    assert.deepEqual(t.app.undo, [], 'selection is not an undoable edit')

    // an app that ignores .selected = true is reported as unverified, not as success
    const lock = boot(['A', 'B'])
    lock.layers.forEach(l => Object.defineProperty(l, 'selected', { get: () => false, set: () => {} }))
    assert.equal(lock.call('aeResolveSelect', { indices: [1] }).data.verified, false)
}

// 7. capability probe
{
    const t = boot(['A'])
    const r = t.call('aeResolveCaps')
    assert.equal(r.success, true)
    for (const k of ['selectedLayers', 'layerComment', 'layerLabel', 'dimensionsSeparated', 'canSetExpression', 'propertyValueType'])
        assert.equal(r.data.caps[k], true, k)
    assert.equal(boot([]).call('aeResolveCaps').data.caps.layerComment, undefined)
}

// 8. scratch helper: make / rename / remove, and it will not touch user layers
{
    const t = boot(['Real work'])
    const made = t.call('aeResolveScratch', { action: 'make' })
    assert.equal(made.success, true, JSON.stringify(made))
    assert.equal(made.data.index, 2)
    assert.equal(t.call('aeResolveScratch', { action: 'rename', layerIndex: 2, newName: 'Nimbus Resolve Scratch renamed' }).data.name, 'Nimbus Resolve Scratch renamed')
    const refuse = t.call('aeResolveScratch', { action: 'remove', layerIndex: 1 })
    assert.equal(refuse.success, false)
    assert.match(refuse.error, /not a Nimbus scratch layer/)
    assert.equal(t.comp.numLayers, 2)
    assert.equal(t.call('aeResolveScratch', { action: 'remove', layerIndex: 2 }).data.removed, true)
    assert.equal(t.comp.numLayers, 1)
    assert.equal(t.app.open, 0)
}

// 8b. extra guards: duplicate indexes, missing groups say why, scratch solid item is cleaned up
{
    const t = boot(['A', 'B'])
    const r = t.call('aeResolveSelect', { indices: [1, 1, 2] })
    assert.equal(r.data.verified, true)
    assert.deepEqual([...r.data.selected], [1, 2])
    const w = t.call('aeResolveCheck', { layerIndex: 1, pathJson: [['ADBE Time Remapping'], ['ADBE Text Properties', 'ADBE Text Document']] }).data.results
    assert.match(w[0].reason, /time remapping is not enabled/)
    assert.match(w[1].reason, /not a text layer/)
    const s = boot(['A'])
    const made = s.call('aeResolveScratch', { action: 'make' }).data
    let removed = 0
    const item = { name: 'Nimbus Resolve Scratch', usedIn: [], remove() { removed++ } }
    s.comp.layer(made.index).source = item
    s.call('aeResolveScratch', { action: 'remove', layerIndex: made.index })
    assert.equal(removed, 1)
}

// 9. no comp open: plain sentence
{
    const t = boot(['A']); t.app.project.activeItem = null
    const r = t.call('aeResolveCheck', { layerIndex: 1, pathJson: [TG, 'ADBE Scale'] })
    assert.equal(r.success, false)
    assert.match(r.error, /open a composition/)
}
console.log('ae_resolve ok')
