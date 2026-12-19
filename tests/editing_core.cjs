// nimbusTimeline and nimbusBatch (host/nimbus/00_core.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const clip = (name, s, e, sel = false) => ({ name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), isSelected: () => sel,
    getSpeed: () => 1, disabled: false, projectItem: { nodeId: 'n-' + name, getMediaPath: () => 'D:/' + name + '.mov' } })
const track = (name, clips, locked = false) => ({ name, isLocked: () => locked, isMuted: () => false, isTargeted: () => true, clips: coll(clips, 'numItems') })
let head = 2.5
const seq = { name: 'Edit', sequenceID: 'S1', timebase: String(T / 25), end: String(9 * T),
    getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
    getPlayerPosition: () => t(head), setPlayerPosition: x => { head = Number(x) / T },
    getInPointAsTime: () => t(1), getOutPointAsTime: () => t(8),
    videoTracks: coll([track('V1', [clip('A', 0, 5, true), clip('B', 5, 9)]), track('V2', [], true)], 'numTracks'),
    audioTracks: coll([track('A1', [clip('A', 0, 5)])], 'numTracks') }
const ctx = { app: { project: { activeSequence: seq } } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

const tl = call('nimbusTimeline')
assert.equal(tl.success, true, JSON.stringify(tl))
assert.equal(tl.data.fps, 25)
assert.equal(tl.data.width, 1920)
assert.equal(tl.data.seconds, 9)
assert.equal(tl.data.playhead, 2.5)
assert.equal(tl.data.tracks.video[0].clips[1].name, 'B')
assert.equal(tl.data.tracks.video[0].clips[0].selected, true)
assert.equal(tl.data.tracks.video[1].locked, true)
assert.equal(tl.data.tracks.audio[0].clips[0].mediaPath, 'D:/A.mov')

const b = call('nimbusBatch', { stepsJson: JSON.stringify([{ fn: 'nimbusTimeline' }, { fn: 'notAThing' }, { fn: 'nimbusTimeline' }]), stopOnError: true })
assert.equal(b.success, true)
assert.equal(b.data.results.length, 2)
assert.equal(b.data.results[0].ok, true)
assert.equal(b.data.results[1].ok, false)
const b2 = call('nimbusBatch', { stepsJson: JSON.stringify([{ fn: 'notAThing' }, { fn: 'nimbusTimeline' }]), stopOnError: false })
assert.equal(b2.data.results.length, 2)
ctx.app.project.activeSequence = null
assert.equal(call('nimbusTimeline').success, false)
console.log('Passed: editing core (timeline snapshot, batch)')
