// nimbusSelectionApply / nimbusSelectionState (host/nimbus/selection.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
// a clip that really remembers its selection; linkedTo is selected along with it (linked selection)
const clip = (name, s, e, label = -1) => {
    const c = { name, start: t(s), end: t(e), sel: false, link: null, failSelect: false,
        isSelected: () => c.sel,
        setSelected(v) { if (c.failSelect) throw new Error('nope'); c.sel = !!v; if (c.link && v) c.link.sel = true },
        projectItem: { getColorLabel: () => label } }
    return c
}
const track = (name, clips, locked = false) => ({ name, isLocked: () => locked, clips: coll(clips, 'numItems') })
const v1 = [clip('A', 0, 5, 13), clip('B', 5, 9, 6), clip('C', 9, 12, 13)]
const v2 = [clip('T', 2, 6)]
const a1 = [clip('A', 0, 5, 13), clip('B', 5, 9, 6)]
v1[0].link = a1[0]
const seq = { name: 'Edit', getPlayerPosition: () => t(3),
    videoTracks: coll([track('V1', v1), track('V2', v2)], 'numTracks'),
    audioTracks: coll([track('A1', a1)], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq } } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const apply = spec => call('nimbusSelectionApply', { specJson: JSON.stringify(spec) })
const names = d => d.selected.map(r => r.kind[0] + (r.track + 1) + ':' + r.name).join(',')

// replace selection with one clip: read back
let r = apply({ clear: true, clips: [{ kind: 'video', track: 0, index: 1 }] })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(names(r.data), 'v1:B')

// replacing clears the old selection
r = apply({ clear: true, clips: [{ kind: 'video', track: 1, index: 0 }] })
assert.equal(names(r.data), 'v2:T')

// add keeps the old one
r = apply({ clear: false, clips: [{ kind: 'audio', track: 0, index: 1 }] })
assert.equal(names(r.data), 'v2:T,a1:B')
assert.equal(r.data.count, 2)

// linked selection: the extra linked clip shows in the read-back but matched stays 1
r = apply({ clear: true, clips: [{ kind: 'video', track: 0, index: 0 }] })
assert.equal(r.data.matched, 1)
assert.equal(r.data.count, 2)
assert.equal(r.data.verified, true)

// label match runs in Premiere (green = 13)
r = apply({ clear: true, label: { indices: [13], kind: '', track: -1 } })
assert.equal(r.data.requested, 3)
assert.equal(names(r.data), 'v1:A,v1:C,a1:A')   // a1:A counted once even though linked
r = apply({ clear: true, label: { indices: [13], kind: 'video', track: 0 } })
assert.equal(r.data.requested, 2)
r = apply({ clear: true, label: { indices: [6], kind: 'audio', track: -1 } })
assert.equal(names(r.data), 'a1:B')

// locked tracks are skipped for label matching
seq.videoTracks[0].isLocked = () => true
r = apply({ clear: true, label: { indices: [13], kind: '', track: -1 } })
assert.equal(r.data.requested, 1)
seq.videoTracks[0].isLocked = () => false

// a clip that refuses to be selected is reported, not hidden
v1[1].failSelect = true
r = apply({ clear: true, clips: [{ kind: 'video', track: 0, index: 1 }, { kind: 'video', track: 0, index: 2 }] })
assert.equal(r.data.verified, false)
assert.deepEqual(r.data.failed, ['video:0:1'])
assert.equal(r.data.matched, 1)
v1[1].failSelect = false

// labels not exposed by this Premiere
const old = v1[0].projectItem
for (const c of [].concat(v1, v2, a1)) c.projectItem = {}
r = apply({ clear: true, label: { indices: [13], kind: '', track: -1 } })
assert.equal(r.data.labelsSupported, false)
for (const c of [].concat(v1, v2, a1)) c.projectItem = { getColorLabel: () => 13 }

// out-of-range index fails cleanly into failed[]
r = apply({ clear: true, clips: [{ kind: 'video', track: 9, index: 0 }] })
assert.equal(r.data.verified, false)

// clear only
r = apply({ clear: true, clips: [] })
assert.equal(r.data.count, 0)
assert.equal(r.data.verified, true)

// state
apply({ clear: true, clips: [{ kind: 'video', track: 0, index: 2 }] })
const st = call('nimbusSelectionState')
assert.equal(st.data.count, 1)
assert.equal(st.data.selected[0].label, 13)
assert.equal(st.data.selected[0].end, 12)

// a label search with no match keeps the current selection
apply({ clear: true, clips: [{ kind: 'video', track: 1, index: 0 }] })
r = apply({ clear: true, label: { indices: [3], kind: '', track: -1 } })
assert.equal(r.data.requested, 0)
assert.equal(names(r.data), 'v2:T')

// bad input and no sequence
assert.equal(call('nimbusSelectionApply', { specJson: '{oops' }).success, false)
ctx.app.project.activeSequence = null
assert.equal(call('nimbusSelectionState').success, false)
console.log('Passed: editing selection (apply, read-back, labels, linked, failures)')
