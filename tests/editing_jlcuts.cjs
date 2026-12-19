// nimbusJlcutsApply / nimbusJlcutsHandles (host/nimbus/jlcuts.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 30
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const tm = s => ({ seconds: s, ticks: String(Math.round(s * T)) })

// A clip whose four times are plain numbers behind getters/setters, like a TrackItem. hooks can refuse or ignore writes.
function makeClip(name, start, end, inPoint, media = 60, hooks = {}) {
    const v = { start, end, inPoint, outPoint: inPoint + (end - start) }
    const c = { name, writes: [], projectItem: { nodeId: 'n-' + name, getMediaPath: () => '/m/' + name, getMediaDuration: () => tm(media) },
        getSpeed: () => 1 }
    for (const f of ['start', 'end', 'inPoint', 'outPoint']) {
        Object.defineProperty(c, f, {
            get: () => tm(v[f]),
            set: t => {
                if (hooks.refuse && hooks.refuse(f, t.seconds)) throw new Error('refused ' + f)
                c.writes.push(f)
                if (!(hooks.ignore && hooks.ignore(f))) v[f] = t.seconds
            }
        })
    }
    return c
}
// One audio track: A 0-5 (source 10..15), B 5-9 (source 10..14), media lengths given per clip.
function setup(hooksB = {}, locked = false, mediaA = 60) {
    const A = makeClip('A', 0, 5, 10, mediaA), B = makeClip('B', 5, 9, 10, 60, hooksB)
    const seq = { timebase: String(T / FPS), videoTracks: coll([], 'numTracks'),
        audioTracks: coll([{ clips: coll([A, B], 'numItems'), isLocked: () => locked }], 'numTracks') }
    const ctx = { app: { project: { activeSequence: seq } }, Time: function () { this.seconds = 0; this.ticks = '0' } }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
    return { A, B, call }
}
const secs = c => ({ s: c.start.seconds, e: c.end.seconds, i: c.inPoint.seconds, o: c.outPoint.seconds })
const row = (c, index, to, fresh = true) => ({ kind: 'audio', track: 0, index, name: c.name, fresh,
    was: { start: c.start.seconds, end: c.end.seconds, inPoint: c.inPoint.seconds, outPoint: c.outPoint.seconds }, to })
const plan = (...changes) => ({ planJson: JSON.stringify({ fps: FPS, changes }) })
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, a + ' vs ' + b)
const d = 10 / FPS

// 1. J-cut: A's tail rolls back, B starts earlier with its in point moved. Only changed fields are written.
{
    const { A, B, call } = setup()
    const r = call('nimbusJlcutsApply', plan(
        row(A, 0, { start: 0, end: 5 - d, inPoint: 10, outPoint: 15 - d }),
        row(B, 1, { start: 5 - d, end: 9, inPoint: 10 - d, outPoint: 14 })))
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true)
    assert.equal(r.data.applied, 2)
    near(secs(A).e, 5 - d); near(secs(B).s, 5 - d); near(secs(B).i, 10 - d); near(secs(B).o, 14)
    assert.equal(A.writes.join(), 'outPoint,end')
    assert.equal(r.data.writes, 4)
}

// 2. L-cut: next clip's head shrinks first, then A runs later.
{
    const { A, B, call } = setup()
    const r = call('nimbusJlcutsApply', plan(
        row(B, 1, { start: 5 + d, end: 9, inPoint: 10 + d, outPoint: 14 }),
        row(A, 0, { start: 0, end: 5 + d, inPoint: 10, outPoint: 15 + d })))
    assert.equal(r.success, true, JSON.stringify(r))
    near(secs(A).e, 5 + d); near(secs(A).o, 15 + d); near(secs(B).s, 5 + d); near(secs(B).i, 10 + d)
}

// 3. stale read refused, nothing written
{
    const { A, B, call } = setup()
    const p = plan(row(A, 0, { start: 0, end: 5 - d, inPoint: 10, outPoint: 15 - d }))
    A.end = { seconds: 5.5, ticks: '0' }; A.writes.length = 0
    const r = call('nimbusJlcutsApply', p)
    assert.equal(r.success, false); assert.match(r.error, /changed since the timeline was read/)
    assert.equal(A.writes.length, 0)
}

// 4. not enough source after the end: refused before writing (the L-cut handle check)
{
    const { A, B, call } = setup({}, false, 15.1)         // A's media is 15.1 s long, out point 15 -> 3 frames left
    const r = call('nimbusJlcutsApply', plan(
        row(B, 1, { start: 5 + d, end: 9, inPoint: 10 + d, outPoint: 14 }),
        row(A, 0, { start: 0, end: 5 + d, inPoint: 10, outPoint: 15 + d })))
    assert.equal(r.success, false); assert.match(r.error, /only \d+ frames of source left after its end/)
    assert.equal(B.writes.length, 0); assert.equal(A.writes.length, 0)
}

// 5. no source before the start
{
    const { A, B, call } = setup()
    const r = call('nimbusJlcutsApply', plan(row(B, 1, { start: 5 - d, end: 9, inPoint: -0.5, outPoint: 13.5 })))
    assert.equal(r.success, false); assert.match(r.error, /no source left before/)
}

// 6. locked track refused
{
    const { A, call } = setup({}, true)
    const r = call('nimbusJlcutsApply', plan(row(A, 0, { start: 0, end: 5 - d, inPoint: 10, outPoint: 15 - d })))
    assert.equal(r.success, false); assert.match(r.error, /locked/)
    assert.equal(A.writes.length, 0)
}

// 7. Premiere throws on the second clip: the first one is put back
{
    const { A, B, call } = setup({ refuse: f => f === 'start' })
    const r = call('nimbusJlcutsApply', plan(
        row(A, 0, { start: 0, end: 5 - d, inPoint: 10, outPoint: 15 - d }),
        row(B, 1, { start: 5 - d, end: 9, inPoint: 10 - d, outPoint: 14 })))
    assert.equal(r.success, false); assert.match(r.error, /put back/)
    near(secs(A).e, 5); near(secs(A).o, 15)
}

// 8. a write that silently does not stick: read-back catches it and everything is put back
{
    const { A, B, call } = setup({ ignore: f => f === 'start' })
    const r = call('nimbusJlcutsApply', plan(
        row(A, 0, { start: 0, end: 5 - d, inPoint: 10, outPoint: 15 - d }),
        row(B, 1, { start: 5 - d, end: 9, inPoint: 10 - d, outPoint: 14 })))
    assert.equal(r.success, false); assert.match(r.error, /did not apply the edit on B/)
    near(secs(A).e, 5); near(secs(B).i, 10)
}

// 9. a clip changed twice (batch cascade) is verified against its LAST wanted state
{
    const { A, B, call } = setup()
    const r = call('nimbusJlcutsApply', plan(
        row(B, 1, { start: 5 - d, end: 9, inPoint: 10 - d, outPoint: 14 }),
        row(B, 1, { start: 5 - d, end: 9 - d, inPoint: 10 - d, outPoint: 14 - d }, false)))
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.applied, 1)
    near(secs(B).e, 9 - d)
}

// 10. handles
{
    const { call } = setup()
    const r = call('nimbusJlcutsHandles', { refsJson: JSON.stringify([{ track: 0, index: 0 }, { track: 0, index: 5 }, { track: 3, index: 0 }]) })
    assert.equal(r.success, true)
    assert.equal(r.data.handles[0].head, 300)            // 10 s in at 30 fps
    assert.equal(r.data.handles[0].tail, 45 * 30)        // 60 - 15 s of media left
    assert.ok(r.data.handles[1].error); assert.ok(r.data.handles[2].error)
}
console.log('editing_jlcuts: all ok')
