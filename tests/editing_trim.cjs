// nimbusTrimApply / nimbusTrimHandles (host/nimbus/trim.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 30
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const tm = s => ({ seconds: s, ticks: String(Math.round(s * T)) })

// A clip whose four times are plain numbers behind getters/setters, like a TrackItem. hooks can refuse or clamp writes.
function makeClip(name, start, end, inPoint, media = 60, hooks = {}) {
    const v = { start, end, inPoint, outPoint: inPoint + (end - start) }
    const c = { name, writes: [], projectItem: { nodeId: 'n-' + name, getMediaPath: () => '/m/' + name, getMediaDuration: () => tm(media) },
        getSpeed: () => 1 }
    for (const f of ['start', 'end', 'inPoint', 'outPoint']) {
        Object.defineProperty(c, f, {
            get: () => tm(v[f]),
            set: t => {
                if (hooks.refuse && hooks.refuse(f, t.seconds, c)) throw new Error('refused ' + f)
                c.writes.push(f)
                v[f] = hooks.clamp ? hooks.clamp(f, t.seconds) : t.seconds
            }
        })
    }
    return c
}
function setup(hooksB = {}, lockedV1 = false) {
    const A = makeClip('A', 0, 5, 10), B = makeClip('B', 5, 9, 10, 60, hooksB), C = makeClip('C', 9, 12, 10, 14)
    const seq = { timebase: String(T / FPS), videoTracks: coll([{ clips: coll([A, B, C], 'numItems'), isLocked: () => lockedV1 }], 'numTracks'),
        audioTracks: coll([], 'numTracks') }
    const ctx = { app: { project: { activeSequence: seq } }, Time: function () { this.seconds = 0; this.ticks = '0' } }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
    return { A, B, C, call }
}
const secs = c => ({ s: c.start.seconds, e: c.end.seconds, i: c.inPoint.seconds, o: c.outPoint.seconds })
const row = (c, to, fresh = true) => ({ kind: 'video', track: 0, index: ['A', 'B', 'C'].indexOf(c.name), name: c.name, fresh,
    was: { start: c.start.seconds, end: c.end.seconds, inPoint: c.inPoint.seconds, outPoint: c.outPoint.seconds }, to })
const plan = (...changes) => ({ planJson: JSON.stringify({ fps: FPS, changes }) })
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, a + ' vs ' + b)

// 1. ripple tail trim of A by 10 frames: B and C move up. Only changed fields are written.
{
    const { A, B, C, call } = setup()
    const d = 10 / FPS
    const r = call('nimbusTrimApply', plan(
        row(A, { start: 0, end: 5 - d, inPoint: 10, outPoint: 15 - d }),
        row(B, { start: 5 - d, end: 9 - d, inPoint: 10, outPoint: 14 }),
        row(C, { start: 9 - d, end: 12 - d, inPoint: 10, outPoint: 13 })))
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true)
    assert.equal(r.data.applied, 3)
    near(secs(A).e, 5 - d); near(secs(A).o, 15 - d); near(secs(B).s, 5 - d); near(secs(C).e, 12 - d)
    assert.equal(A.writes.join(), 'outPoint,end')       // untouched fields are not written
    assert.equal(r.data.writes, 2 + 2 + 2)
}

// 2. a stale read is refused before anything is written
{
    const { A, B, call } = setup()
    const bad = row(A, { start: 0, end: 4, inPoint: 10, outPoint: 14 })
    bad.was.end = 4.5
    const r = call('nimbusTrimApply', plan(bad))
    assert.equal(r.success, false)
    assert.match(r.error, /changed since the timeline was read/)
    assert.equal(A.writes.length, 0)
}

// 3. not enough source: refused with the frame count, nothing written
{
    const { C, call } = setup()                          // C's media is 14 s, out point 13 s: 30 frames left
    const r = call('nimbusTrimApply', plan(row(C, { start: 9, end: 13.5, inPoint: 10, outPoint: 14.5 })))
    assert.equal(r.success, false)
    assert.match(r.error, /C has only 30 frames of source left after its end/)
    assert.equal(C.writes.length, 0)
    const ok = call('nimbusTrimApply', plan(row(C, { start: 9, end: 13, inPoint: 10, outPoint: 14 })))
    assert.equal(ok.success, true, JSON.stringify(ok))
    const head = call('nimbusTrimApply', plan(row(C, { start: 8, end: 13, inPoint: -1, outPoint: 14 }, true)))
    assert.match(head.error, /source left|changed since/)
}

// 4. Premiere refuses a write half way: everything is put back
{
    const { A, B, call } = setup({ refuse: (f, s) => f === 'start' && s < 4.5 })
    const r = call('nimbusTrimApply', plan(
        row(A, { start: 0, end: 4, inPoint: 10, outPoint: 14 }),
        row(B, { start: 4, end: 9, inPoint: 10, outPoint: 15 })))
    assert.equal(r.success, false)
    assert.match(r.error, /refused the trim/)
    assert.match(r.error, /everything was put back/)
    near(secs(A).e, 5); near(secs(A).o, 15); near(secs(B).s, 5)
}

// 5. Premiere clamps a value (read-back differs): whole plan undone
{
    const { A, B, call } = setup({ clamp: (f, s) => f === 'start' ? 5 : s })
    const r = call('nimbusTrimApply', plan(
        row(A, { start: 0, end: 4, inPoint: 10, outPoint: 14 }),
        row(B, { start: 4, end: 9, inPoint: 10, outPoint: 15 })))
    assert.equal(r.success, false)
    assert.match(r.error, /did not apply the trim on B/)
    assert.match(r.error, /everything was put back/)
    near(secs(A).e, 5); near(secs(B).s, 5); near(secs(B).i, 10)
}

// 6. locked track, missing clip, empty plan
{
    const { A, call } = setup({}, true)
    assert.match(call('nimbusTrimApply', plan(row(A, { start: 0, end: 4, inPoint: 10, outPoint: 14 }))).error, /locked/)
    const t = setup()
    const gone = row(t.A, { start: 0, end: 4, inPoint: 10, outPoint: 14 }); gone.index = 9
    assert.match(t.call('nimbusTrimApply', plan(gone)).error, /no longer on the track/)
    assert.match(t.call('nimbusTrimApply', plan()).error, /Nothing to change/)
}

// 7. handles: frames of source before the start and after the end
{
    const { call } = setup()
    const r = call('nimbusTrimHandles', { refsJson: JSON.stringify([{ kind: 'video', track: 0, index: 0 }, { kind: 'video', track: 0, index: 2 }, { kind: 'video', track: 3, index: 0 }]) })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.handles[0].head, 300)
    assert.equal(r.data.handles[0].tail, (60 - 15) * FPS)
    assert.equal(r.data.handles[1].tail, 30)
    assert.equal(r.data.handles[2].error, 'clip not found')
}
console.log('Passed: trim (apply with check, verify and rollback; handles)')
