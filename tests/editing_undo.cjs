// nimbusUndoRun (host/nimbus/undo.jsx) against a fake Premiere with an undo stack.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const clip = (name, s, e) => ({ name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), isSelected: () => false,
    getSpeed: () => 1, disabled: false, projectItem: { nodeId: 'n-' + name, getMediaPath: () => 'D:/' + name } })
const track = clips => ({ name: 'V1', isLocked: () => false, isMuted: () => false, isTargeted: () => true, clips: coll(clips, 'numItems') })

// undo stack of clip lists: index = current state
const states = [[clip('A', 0, 5)], [clip('A', 0, 5), clip('B', 5, 9)], [clip('A', 0, 5), clip('B', 5, 9), clip('C', 9, 12)]]
let at = 2, failUndoAt = -1
const seq = { name: 'Edit', sequenceID: 'S1', timebase: String(T / 25), end: String(9 * T),
    getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
    getPlayerPosition: () => t(0), getInPointAsTime: () => t(0), getOutPointAsTime: () => t(9),
    get videoTracks() { return coll([track(states[at].slice())], 'numTracks') },
    audioTracks: coll([], 'numTracks') }
const qe = { project: {
    undo() { if (at - 1 === failUndoAt || at === 0) throw new Error('nothing to undo'); at-- },
    redo() { if (at >= states.length - 1) throw new Error('nothing to redo'); at++ } } }
const ctx = { app: { project: { activeSequence: seq, documentPath: 'D:/p/x.prproj' }, enableQE() {} }, qe, $: { sleep() {} } }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
const clips = d => d.tracks.video[0].clips.length

let r = call('nimbusUndoRun', { direction: 'undo', count: 2 })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.done, 2)
assert.equal(clips(r.data.before), 3)
assert.equal(clips(r.data.after), 1)
assert.equal(r.data.project, 'D:/p/x.prproj')

// measured state per step: every step changed the sequence; dirty flag is null when this build has no app.project.dirty
assert.equal(r.data.steps.length, 2)
assert.deepEqual(r.data.steps.map(x => x.changed), [true, true])
assert.equal(r.data.changedSteps, 2)
assert.equal(r.data.dirtyBefore, null)
assert.equal(r.data.dirtyAfter, null)

r = call('nimbusUndoRun', { direction: 'redo', count: 1 })
assert.equal(r.data.done, 1)
assert.equal(clips(r.data.after), 2)

// asks for more than exists: reports the real count and why it stopped
r = call('nimbusUndoRun', { direction: 'undo', count: 5 })
assert.equal(r.success, true)
assert.equal(r.data.done, 1)
assert.equal(r.data.stoppedBecause.length > 0, true)
assert.equal(clips(r.data.after), 1)

// guards: bad count, wrong project, wrong sequence, no sequence
assert.equal(call('nimbusUndoRun', { direction: 'undo', count: 0 }).success, false)
assert.equal(call('nimbusUndoRun', { direction: 'undo', count: 500 }).success, false)
at = 2
r = call('nimbusUndoRun', { direction: 'undo', count: 1, expectProject: 'D:/other.prproj' })
assert.equal(r.success, false)
assert.match(r.error, /different project/)
assert.equal(at, 2, 'nothing may be undone when the guard refuses')
r = call('nimbusUndoRun', { direction: 'undo', count: 1, expectSeq: 'S2' })
assert.equal(r.success, false)
assert.match(r.error, /different sequence/)
assert.equal(at, 2)
r = call('nimbusUndoRun', { direction: 'undo', count: 1, expectProject: 'D:/p/x.prproj', expectSeq: 'S1' })
assert.equal(r.data.done, 1)
// a step that changes nothing is reported as unchanged, and the dirty flag is passed through when present
at = 1
ctx.app.project.dirty = true
const keep = states[0]
states[0] = states[1]          // undoing from state 1 to 0 now lands on an identical sequence
r = call('nimbusUndoRun', { direction: 'undo', count: 1 })
assert.equal(r.data.done, 1)
assert.equal(r.data.steps[0].changed, false)
assert.equal(r.data.changedSteps, 0)
assert.equal(r.data.steps[0].dirty, true)
assert.equal(r.data.dirtyAfter, true)
states[0] = keep
// a step that only adds/removes a marker leaves every clip alone but is still a change
const mk = (name, s) => ({ name, start: t(s) })
let markers = [mk('m1', 1)]
seq.markers = { getFirstMarker: () => markers[0] || null, getNextMarker: m => markers[markers.indexOf(m) + 1] || null }
at = 1
const savedUndo = qe.project.undo
qe.project.undo = () => { markers = []; }
r = call('nimbusUndoRun', { direction: 'undo', count: 1 })
assert.equal(r.data.steps[0].changed, true, 'marker removal must register as a change')
qe.project.undo = savedUndo
// Windows paths: backslash and case differences are the same project
ctx.app.project.path = 'C:\\Users\\Me\\Edit.prproj'
r = call('nimbusUndoRun', { direction: 'undo', count: 1, expectProject: 'c:/users/me/edit.prproj' })
assert.equal(r.success, true, JSON.stringify(r))
ctx.app.project.activeSequence = null
assert.equal(call('nimbusUndoRun', { direction: 'undo', count: 1 }).success, false)
console.log('Passed: editing undo (steps, redo, partial, guards)')
