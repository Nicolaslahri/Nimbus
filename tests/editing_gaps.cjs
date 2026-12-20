// nimbusGapsApply (host/nimbus/gaps.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
class Time { constructor() { this.seconds = 0 } get ticks() { return String(this.seconds * 254016000000) } }
const clip = (name, s, e) => ({ name, start: { seconds: s }, end: { seconds: e }, inPoint: { seconds: 0 }, outPoint: { seconds: e - s } })
const track = (clips, locked = false) => ({ isLocked: () => locked, clips: coll(clips, 'numItems') })
function build() {
    const v = [clip('A', 0, 5), clip('B', 7, 10), clip('C', 11, 15)]
    const a = [clip('A', 0, 5), clip('B', 7, 10), clip('C', 11, 15)]
    const seq = { videoTracks: coll([track(v)], 'numTracks'), audioTracks: coll([track(a)], 'numTracks') }
    const ctx = { app: { project: { activeSequence: seq } }, Time }
    vm.runInNewContext(host(), ctx)
    return { ctx, seq, v, a }
}
const call = (ctx, args) => JSON.parse(ctx.mcpDispatch('nimbusGapsApply', JSON.stringify(args)))
const mv = (t, i, name, s, e, ns) => ({ t, k: 0, i, name, s, e, ns })
const plan = () => [mv('video', 1, 'B', 7, 10, 5), mv('video', 2, 'C', 11, 15, 8), mv('audio', 1, 'B', 7, 10, 5), mv('audio', 2, 'C', 11, 15, 8)]

// happy path: all four clips move, in/out untouched, verified
{
    const { ctx, v, a } = build()
    const r = call(ctx, { movesJson: JSON.stringify(plan()), tolerance: 0.04 })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.moved, 4)
    assert.equal(r.data.verified, true)
    assert.equal(v[1].start.seconds, 5); assert.equal(v[1].end.seconds, 8)
    assert.equal(v[2].start.seconds, 8); assert.equal(a[2].end.seconds, 12)
    assert.equal(v[1].inPoint.seconds, 0); assert.equal(v[1].outPoint.seconds, 3)
}
// stale timeline (clip not where Python saw it): nothing is touched
{
    const { ctx, v } = build()
    v[1].start = { seconds: 7.5 }
    const r = call(ctx, { movesJson: JSON.stringify(plan()), tolerance: 0.04 })
    assert.equal(r.success, false); assert.match(r.error, /nothing was changed/)
    assert.equal(v[2].start.seconds, 11)
}
// locked track: refuse before touching anything
{
    const { ctx, seq, a } = build()
    seq.audioTracks[0].isLocked = () => true
    const r = call(ctx, { movesJson: JSON.stringify(plan()), tolerance: 0.04 })
    assert.equal(r.success, false); assert.match(r.error, /locked/)
    assert.equal(a[1].start.seconds, 7)
}
// a write that does not stick on the 3rd clip: every clip is put back
{
    const { ctx, v, a } = build()
    let frozen = false
    const real = a[1]
    Object.defineProperty(real, 'start', { get() { return this._s }, set(t) { if (!frozen) this._s = t } })
    real._s = { seconds: 7 }
    const orig = plan()
    frozen = true   // the audio B clip ignores writes
    const r = call(ctx, { movesJson: JSON.stringify(orig), tolerance: 0.04 })
    assert.equal(r.success, false)
    assert.match(r.error, /put back|Premiere did not move/)
    assert.equal(v[1].start.seconds, 7); assert.equal(v[2].start.seconds, 11)
}
// missing track and bad json
{
    const { ctx } = build()
    assert.equal(call(ctx, { movesJson: JSON.stringify([{ t: 'video', k: 4, i: 0, name: 'x', s: 0, e: 1, ns: 0 }]) }).success, false)
    assert.equal(call(ctx, { movesJson: '{nope' }).success, false)
    assert.equal(call(ctx, { movesJson: '[]' }).data.moved, 0)
}
// the ladder: native trackItem.move first (no start/end writes), rewrite when move is unavailable, honest rollback when neither
{
    const { ctx, v, a } = build()
    let writes = 0, moves = 0
    for (const c of [...v, ...a]) {
        let s = c.start.seconds, e = c.end.seconds
        Object.defineProperty(c, 'start', { get() { return { seconds: s } }, set(t) { writes++; s = t.seconds } })
        Object.defineProperty(c, 'end', { get() { return { seconds: e } }, set(t) { writes++; e = t.seconds } })
        c.move = (t) => { moves++; s += t.seconds; e += t.seconds }
    }
    const r = call(ctx, { movesJson: JSON.stringify(plan()), tolerance: 0.04 })
    assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.method, 'move')
    assert.equal(writes, 0); assert.equal(moves, 4)
    assert.equal(v[2].start.seconds, 8); assert.equal(a[2].end.seconds, 12)
    assert.equal(v[1].inPoint.seconds, 0); assert.equal(v[1].outPoint.seconds, 3)
}
{
    const { ctx, v } = build()
    for (const c of v) c.move = () => { throw new Error('move is not a function') }
    const r = call(ctx, { movesJson: JSON.stringify(plan()), tolerance: 0.04 })
    assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.method, 'rewrite')
    assert.equal(v[1].start.seconds, 5)
}
{
    // move lies (does nothing) and writes are ignored on the 4th clip: everything is put back
    const { ctx, v, a } = build()
    for (const c of [...v, ...a]) c.move = () => {}
    const stuck = a[2]
    let s = stuck.start.seconds, e = stuck.end.seconds
    Object.defineProperty(stuck, 'start', { get() { return { seconds: s } }, set() {} })
    Object.defineProperty(stuck, 'end', { get() { return { seconds: e } }, set() {} })
    const r = call(ctx, { movesJson: JSON.stringify(plan()), tolerance: 0.04 })
    assert.equal(r.success, false); assert.match(r.error, /put back|rewrite left/)
    assert.equal(v[1].start.seconds, 7); assert.equal(v[2].start.seconds, 11); assert.equal(a[1].start.seconds, 7)
}
console.log('Passed: gaps (apply, preflight, lock, rollback, ladder)')
