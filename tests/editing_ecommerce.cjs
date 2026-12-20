// host/nimbus/ecommerce.jsx against a fake Premiere object model: MOGRT text components (settable, stubborn, plain),
// placeholder media swap (projectItem assignment honoured or ignored), clone naming, overlay fallback, one startBatch.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length }, configurable: true })

const files = new Set(['/m/red.jpg', '/m/blue.jpg', '/m/red.mp4', '/m/ov-title.mov', '/m/preset.epr', '/m/ph.png', '/m/ph2.png', '/m/ph2.png'])
const sizes = { '/m/red.jpg': '1000 x 1000', '/m/blue.jpg': '2000 x 1000', '/m/red.mp4': '1920 x 1080', '/m/ph.png': '500 x 500', '/m/ph2.png': '500 x 500' }
let imports = 0
const rootChildren = coll([], 'numItems')
const root = { children: rootChildren, createBin(name) { const b = { name, type: 2, children: coll([], 'numItems') }; rootChildren.push(b); return b } }
const items = {}
const mkItem = (p, name) => items[p] || (items[p] = {
    name: name || p.split('/').pop(), getMediaPath: () => p,
    getProjectMetadata: () => sizes[p] ? '<x>Column.Intrinsic.VideoInfo>' + sizes[p] + ' (1.0)<' : '<x/>',
})
let ignoreProjectItemAssign = false

const mkProp = (displayName, kind, value) => {
    const p = { displayName, _v: value, getValue() { return this._v }, setValue(v) { if (kind !== 'stubborn') this._v = v } }
    return p
}
const jsonText = s => JSON.stringify({ textEditValue: s, fontTextRunLength: [s.length], fontSize: 40 })
const mkComponents = (scale = 100, position = [0.5, 0.5]) => coll([
    { displayName: 'Motion', properties: coll([mkProp('Position', 'num', position), mkProp('Scale', 'num', scale), mkProp('Rotation', 'num', 0)], 'numItems') },
    { displayName: 'Opacity', properties: coll([mkProp('Opacity', 'num', 100)], 'numItems') },
], 'numItems')

let seqCounter = 0
const sequences = coll([], 'numSequences')
function mkSeq(name, specs, w = 1080, h = 1920) {
    const id = 'seq-' + (++seqCounter)
    const tracks = []
    const vt = coll([], 'numTracks')
    const seq = {
        name, sequenceID: id, videoTracks: vt, audioTracks: coll([], 'numTracks'), timebase: String(Math.round(T / 30)),
        getSettings: () => ({ videoFrameWidth: String(w), videoFrameHeight: String(h) }),
        clone() { const c = mkSeq(name + ' Copy', specs, w, h); sequences.push(c); return true },
        _specs: specs,
    }
    for (let ti = 0; ti < 6; ti++) {
        const clips = coll([], 'numItems')
        const track = {
            clips, name: 'V' + (ti + 1), isLocked: () => false,
            overwriteClip(item, time) {
                const c = mkClip({ name: item.name, start: time.seconds, end: time.seconds + 5, item }, track)
                clips.push(c); clips.sort((a, b) => a._s - b._s)
            },
        }
        vt.push(track)
    }
    for (const s of specs) vt[s.track].clips.push(mkClip(s, vt[s.track]))
    return seq
}
function mkClip(spec, track) {
    const c = {
        name: spec.name, _s: spec.start, _e: spec.end, _item: spec.item || null, components: mkComponents(spec.scale, spec.position),
        get start() { return t(this._s) }, get end() { return t(this._e) }, set end(v) { this._e = v.seconds },
        get projectItem() { return this._item },
        set projectItem(v) { if (!ignoreProjectItemAssign) this._item = v },
        remove() { const i = track.clips.indexOf(c); track.clips.splice(i, 1) },
        isSelected: () => false,
    }
    if (spec.mgt) {
        const props = spec.mgt.map(m => mkProp(m.name, m.kind, m.kind === 'plain' ? m.value : m.kind === 'num' ? 100 : jsonText(m.value)))
        c.getMGTComponent = () => ({ properties: coll(props, 'numItems') })
    } else c.getMGTComponent = () => { throw new Error('not a MOGRT') }
    return c
}

const mkTemplate = () => mkSeq('Product Template', [
    { name: 'Hero', track: 0, start: 0, end: 6, item: mkItem('/m/ph.png', '{image}'), scale: 80, position: [0.3, 0.5] },
    { name: 'Card', track: 2, start: 0, end: 6, mgt: [{ name: '{title}', kind: 'json', value: 'Product name' }, { name: '{price}', kind: 'json', value: '99' },
        { name: '{compare}', kind: 'json', value: '199' }, { name: 'Opacity', kind: 'num' }] },
    { name: 'Badge', track: 3, start: 0, end: 6, mgt: [{ name: '{discount}', kind: 'stubborn', value: '10% OFF' }] },
    { name: '{cta}', track: 4, start: 1, end: 6, mgt: [{ name: 'Source Text', kind: 'plain', value: 'Buy' }] },
    { name: 'Spot', track: 5, start: 2, end: 6, item: mkItem('/m/ph2.png', '{video}') },
])
sequences.push(mkTemplate())
const encoder = { jobs: 0, batches: 0, launched: 0, launchEncoder() { this.launched++; return 0 }, encodeSequence(seq, out, preset, area, rm) { this.jobs++; return 'job-' + this.jobs }, startBatch() { this.batches++; return 0 } }

const ctx = {
    app: {
        project: { sequences, rootItem: root, activeSequence: sequences[0],
            importFiles(paths, suppress, bin) { imports++; const p = paths[0]; bin.children.push(mkItem(p)); return true } },
        encoder, enableQE() {},
    },
    Time: function () { this.seconds = 0 },
    ProjectItemType: { BIN: 2 },
    File: function (p) { this.fsName = p; this.exists = files.has(p) || p === '/out'; this.parent = { exists: true, create() {} } },
    qe: { project: { getActiveSequence: () => null } },
}
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const row = (handle, o = {}) => ({ handle, texts: { title: 'Red Shoe', price: '₹499', compare: '₹999', discount: '50% OFF', cta: 'Shop Now' },
    media: { image: '/m/red.jpg', video: '/m/red.mp4' }, mediaSize: { image: [1000, 1000] }, ...o })

// ---- slots by name
let r = call('nimbusEcomSlots', { template: 'Product Template' })
assert.equal(r.success, true, JSON.stringify(r))
const by = Object.fromEntries(r.data.slots.map(s => [s.field, s]))
assert.deepEqual(Object.keys(by).sort(), ['compare', 'cta', 'discount', 'image', 'price', 'title', 'video'])
assert.equal(by.title.kind, 'text'); assert.equal(by.title.track, 2)
assert.equal(by.cta.kind, 'text', 'a clip named {cta} with one text field is the cta slot')
assert.equal(by.cta.prop, 'Source Text')
assert.equal(by.image.kind, 'media'); assert.equal(by.video.kind, 'media')
assert.equal(r.data.width, 1080); assert.equal(r.data.height, 1920)
r = call('nimbusEcomSlots', { template: 'nope' })
assert.equal(r.success, false); assert.match(r.error, /No sequence named/)
r = call('nimbusEcomSlots', { template: 'product temp' })
assert.equal(r.success, true, 'a unique partial name resolves')

// ---- build one product: projectItem swap honoured
const opts = { template: 'Product Template', fit: 'fit', swapOrder: ['projectitem', 'remove_overwrite'], textOrder: ['json', 'plain'], bin: 'Nimbus Products' }
const before = sequences.length
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('red-shoe')), optionsJson: JSON.stringify(opts) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(sequences.length, before + 1)
assert.equal(r.data.name, 'Product Template - red-shoe')
const clone = sequences[sequences.length - 1]
assert.equal(clone.name, 'Product Template - red-shoe')
assert.notEqual(clone.sequenceID, sequences[0].sequenceID)
const slot = Object.fromEntries(r.data.slots.map(s => [s.field, s]))
for (const f of ['title', 'price', 'compare', 'cta']) { assert.equal(slot[f].ok, true, f + ' ' + JSON.stringify(slot[f])); assert.equal(slot[f].verified, true) }
assert.equal(slot.title.method, 'json'); assert.equal(slot.cta.method, 'plain')
// template left untouched
const tplTitle = sequences[0].videoTracks[2].clips[0].getMGTComponent().properties[0]
assert.equal(JSON.parse(tplTitle.getValue()).textEditValue, 'Product name')
const cloneTitle = JSON.parse(clone.videoTracks[2].clips[0].getMGTComponent().properties[0].getValue())
assert.equal(cloneTitle.textEditValue, 'Red Shoe'); assert.deepEqual(cloneTitle.fontTextRunLength, [8]); assert.equal(cloneTitle.fontSize, 40)
// stubborn field: reported, not claimed
assert.equal(slot.discount.ok, false); assert.equal(slot.discount.stubborn, true); assert.match(slot.discount.note, /would not take/)
assert.equal(slot.discount.start, 0); assert.equal(slot.discount.end, 6); assert.equal(slot.discount.track, 3)
// media: swapped in place, scale fits the placeholder's box (500px at 80% = 400 box; 1000px image -> 40%), position kept
assert.equal(slot.image.method, 'projectitem'); assert.equal(slot.image.ok, true); assert.equal(slot.image.verified, true)
const img = clone.videoTracks[0].clips[0]
assert.equal(img.projectItem.getMediaPath(), '/m/red.jpg')
assert.ok(Math.abs(img.components[0].properties[1].getValue() - 40) < 0.01, 'scale ' + img.components[0].properties[1].getValue())
assert.deepEqual(img.components[0].properties[0].getValue(), [0.3, 0.5])
// the video placeholder: size read from XMP metadata (1920x1080) into a 500x500 box at 100% -> fit 26%
assert.equal(slot.video.ok, true)
assert.equal(clone.videoTracks[5].clips[0].projectItem.getMediaPath(), '/m/red.mp4')
assert.ok(r.data.undoSteps >= 6)
const importsAfterOne = imports
assert.equal(importsAfterOne, 2)

// same handle again: unique name, same media imported once
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('red-shoe')), optionsJson: JSON.stringify(opts) })
assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.name, 'Product Template - red-shoe (2)')
assert.equal(imports, importsAfterOne)

// ---- projectItem assignment ignored by Premiere: fall back to remove + overwriteClip at the same start/length
ignoreProjectItemAssign = true
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('blue-shoe', { media: { image: '/m/blue.jpg', video: '/m/red.mp4' }, mediaSize: { image: [2000, 1000] } })), optionsJson: JSON.stringify(opts) })
assert.equal(r.success, true, JSON.stringify(r))
const s2 = Object.fromEntries(r.data.slots.map(s => [s.field, s]))
assert.equal(s2.image.method, 'remove_overwrite'); assert.equal(s2.image.ok, true); assert.equal(s2.image.verified, true)
const c2 = sequences[sequences.length - 1].videoTracks[0].clips
assert.equal(c2.length, 1)
assert.equal(c2[0]._s, 0); assert.equal(c2[0]._e, 6, 'length matches the placeholder')
assert.equal(c2[0].projectItem.getMediaPath(), '/m/blue.jpg')
assert.ok(Math.abs(c2[0].components[0].properties[1].getValue() - 20) < 0.01, 'fit 400 box / 2000 wide = 20%')
assert.deepEqual(c2[0].components[0].properties[0].getValue(), [0.3, 0.5], 'placeholder position carried over')
// ladder order given by the caller is honoured: remove_overwrite first never even tries the assignment
ignoreProjectItemAssign = false
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('x1')), optionsJson: JSON.stringify(Object.assign({}, opts, { swapOrder: ['remove_overwrite'] })) })
assert.equal(r.data.slots.filter(s => s.field === 'image')[0].method, 'remove_overwrite')

// fill: bigger scale than fit
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('fill-one', { media: { image: '/m/blue.jpg' } })), optionsJson: JSON.stringify(Object.assign({}, opts, { fit: 'fill' })) })
const fillImg = sequences[sequences.length - 1].videoTracks[0].clips[0]
assert.ok(Math.abs(fillImg.components[0].properties[1].getValue() - 40) < 0.01, 'fill = 400 box / 1000 tall')

// empty text blanks its slot (no compare price); a missing media file is reported on the slot, not thrown
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('no-compare', { texts: { title: 'A', price: '₹5', compare: '', discount: '', cta: 'Go' }, media: { image: '/m/missing.jpg' } })), optionsJson: JSON.stringify(opts) })
assert.equal(r.success, true, JSON.stringify(r))
const s3 = Object.fromEntries(r.data.slots.map(s => [s.field, s]))
assert.equal(s3.compare.ok, true)
assert.equal(JSON.parse(sequences[sequences.length - 1].videoTracks[2].clips[0].getMGTComponent().properties[2].getValue()).textEditValue, '')
assert.equal(s3.image.ok, false); assert.match(s3.image.note, /missing|file/)
assert.match(s3.video.note, /no video/)
// the clone's placeholder is still there after a failed swap
assert.equal(sequences[sequences.length - 1].videoTracks[0].clips.length, 1)

// no template -> a clear error and nothing cloned
const n0 = sequences.length
r = call('nimbusEcomBuild', { rowJson: JSON.stringify(row('z')), optionsJson: JSON.stringify({ template: 'Missing Template' }) })
assert.equal(r.success, false); assert.match(r.error, /not found/); assert.equal(sequences.length, n0)

// ---- overlay fallback replaces the stubborn clip on its track at the same start
const target = sequences[sequences.length - 3]
r = call('nimbusEcomOverlay', { sequenceId: target.sequenceID, path: '/m/ov-title.mov', bin: 'Nimbus Graphics', track: 3, start: 0, seconds: 6, replaceClip: true })
assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.verified, true)
assert.equal(target.videoTracks[3].clips.length, 1)
assert.equal(target.videoTracks[3].clips[0].name, 'ov-title.mov')
assert.equal(target.videoTracks[3].clips[0]._e, 6)
r = call('nimbusEcomOverlay', { sequenceId: 'nope', path: '/m/ov-title.mov', bin: 'G', track: 3, start: 0, seconds: 6, replaceClip: true })
assert.equal(r.success, false)

// ---- export: N queued, ONE startBatch
const built = sequences.slice(1, 5)
r = call('nimbusEcomExport', { jobsJson: JSON.stringify(built.map((s, i) => ({ sequenceId: s.sequenceID, outputPath: '/out/p' + i + '.mp4' })).concat([{ sequenceId: 'ghost', outputPath: '/out/g.mp4' }])), presetPath: '/m/preset.epr', removeOnDone: true })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.queued.length, 4); assert.equal(r.data.failed.length, 1); assert.equal(r.data.started, true)
assert.equal(encoder.jobs, 4); assert.equal(encoder.batches, 1, 'startBatch once for the whole queue')
r = call('nimbusEcomExport', { jobsJson: '[]', presetPath: '/m/none.epr' })
assert.equal(r.success, false)

// ---- probe reports each unverified call
r = call('nimbusEcomProbe', { templateName: 'Product Template' })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.projectItemAssignable, null, 'the probe edits nothing unless asked')
r = call('nimbusEcomProbe', { templateName: 'Product Template', tryAssign: true })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.seqClone, true); assert.equal(r.data.trackOverwrite, true); assert.equal(r.data.getMGTComponent, true)
assert.equal(r.data.metadataXmp, true); assert.equal(r.data.projectItemAssignable, true); assert.equal(r.data.motionScale, true)
assert.equal(r.data.encoder, true); assert.equal(r.data.startBatch, true)
assert.ok(r.data.textFields.indexOf('title:text') >= 0)

console.log('editing_ecommerce.cjs ok')
