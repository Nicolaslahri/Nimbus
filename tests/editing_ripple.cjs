// 02_ripple.jsx (nimbusRippleDelete, _nimbusRippleClose, rippleDelete*) against a fake Premiere whose remove(ripple) and
// move() can work, throw, silently do nothing, or behave differently. Every method must end with the same timings.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')

class Time { constructor() { this.seconds = 0 } get ticks() { return String(this.seconds * 254016000000) } }
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const T = (s) => ({ seconds: s })

// opts: remove: works|throws|noop|noshift (throws/noop only for remove(true,..))|dead (never removes)   move: delta|absolute|throws|noop   write: works|throws|ignore
function world(opts = {}) {
    const o = Object.assign({ remove: 'works', move: 'delta', write: 'works', cap: undefined, locked: [] }, opts)
    const log = { remove: 0, move: 0, write: 0 }
    const mk = (kind, spec) => spec.map(([n, s, e]) => ({ name: n, s, e, i: 0, o: e - s }))
    // V1: C1 0-4, C2 4-7, C3 7-12, C4 12-15, C5 15-20 ; A1 mirrors; V1 has transitions on C3 (cut at 7) and C5 (cut at 15)
    const data = {
        video: [{ locked: o.locked.includes('V1'), clips: mk('v', [['C1', 0, 4], ['C2', 4, 7], ['C3', 7, 12], ['C4', 12, 15], ['C5', 15, 20]]),
                  trans: [{ clip: 'C3', s: 6.5, e: 7.5 }, { clip: 'C5', s: 14.5, e: 15.5 }] }],
        audio: [{ locked: o.locked.includes('A1'), clips: mk('a', [['C1', 0, 4], ['C2', 4, 7], ['C3', 7, 12], ['C4', 12, 15], ['C5', 15, 20]]), trans: [] }]
    }
    if (o.extraAudio) data.audio.push({ locked: o.locked.includes('A2'), clips: mk('a', o.extraAudio), trans: [] })
    const shiftClip = (tr, c, d) => {
        c.s += d; c.e += d
        for (const t of tr.trans) if (t.clip === c.name) { t.s += d; t.e += d }
    }
    const wrap = (tr, c) => ({
        get name() { return c.name },
        get start() { return T(c.s) }, set start(t) {
            log.write++
            if (o.write === 'throws') throw new Error('start is read-only on this build')
            if (o.write === 'ignore') return
            const d = t.seconds - c.s; c.s = t.seconds; tr.trans = tr.trans.filter(x => x.clip !== c.name)   // rewrite breaks transitions
            void d
        },
        get end() { return T(c.e) }, set end(t) {
            if (o.write === 'throws') throw new Error('end is read-only on this build')
            if (o.write === 'ignore') return
            c.e = t.seconds
        },
        get inPoint() { return T(c.i) }, get outPoint() { return T(c.o) },
        move(t) {
            log.move++
            if (o.move === 'throws') throw new Error('move is not a function')
            if (o.move === 'noop') return
            const d = o.move === 'delta' ? t.seconds : t.seconds - c.s
            if (o.move === 'absolute' && false) return
            // 'absolute' means the API treats the argument as a position; a delta call lands in the wrong place
            if (o.move === 'absolute') { shiftClip(tr, c, t.seconds - c.s); return }
            shiftClip(tr, c, d)
        },
        remove(ripple, all) {
            log.remove++
            if (o.remove === 'throws' && ripple) throw new Error('remove failed')
            if (o.remove === 'noop' && ripple) return
            if (o.remove === 'dead') return
            const len = c.e - c.s, at = c.e
            tr.clips.splice(tr.clips.indexOf(c), 1)
            tr.trans = tr.trans.filter(x => x.clip !== c.name)
            if (ripple && o.remove !== 'noshift') {
                const rows = all ? [...data.video, ...data.audio] : [tr]
                for (const r of rows) for (const k of r.clips) if (k.s >= at - 1e-6) shiftClip(r, k, -len)
            }
        }
    })
    const track = (tr) => ({
        isLocked: () => tr.locked,
        get clips() { const a = tr.clips.map(c => wrap(tr, c)); return coll(a, 'numItems') },
        get transitions() { const a = tr.trans.map(t => ({ start: T(t.s), end: T(t.e) })); return coll(a, 'numItems') }
    })
    let placed = 0
    const seq = {
        insertClip(item, t, v, a) {
            const n = ++placed, s = t.seconds
            data.video[v].clips.push({ name: 'S' + n, s, e: s + 3, i: 0, o: 3 })
            data.audio[a].clips.push({ name: 'S' + n, s, e: s + 3, i: 0, o: 3 })
            return true
        },
        timebase: String(254016000000 / 30),
        get videoTracks() { return coll(data.video.map(track), 'numTracks') },
        get audioTracks() { return coll(data.audio.map(track), 'numTracks') }
    }
    const item = { type: 1, getMediaPath: () => '/m/a.mp4' }
    const ctx = { app: { project: { activeSequence: seq, rootItem: { children: coll([item], 'numItems') } } }, Time, ProjectItemType: { CLIP: 1, BIN: 2 } }
    vm.runInNewContext(host(), ctx)
    if (o.cap !== undefined) ctx.nimbusCapsSet(JSON.stringify({ ripple_remove: o.cap }))      // the real capability table (00_caps.jsx)
    const starts = (kind) => data[kind][0].clips.map(c => [c.name, +c.s.toFixed(3), +c.e.toFixed(3)])
    return { ctx, seq, data, log, starts, transCount: () => data.video[0].trans.length }
}
const run = (w, plan) => JSON.parse(w.ctx.mcpDispatch('nimbusRippleDelete', JSON.stringify({ planJson: JSON.stringify(plan) })))
const del2 = { items: [{ type: 'video', index: 0, clip: 1, name: 'C2' }, { type: 'audio', index: 0, clip: 1, name: 'C2' }], syncLocked: true }
const WANT = [['C1', 0, 4], ['C3', 4, 9], ['C4', 9, 12], ['C5', 12, 17]]

// ---- every method ends with identical timings
const scenarios = {
    'native remove(ripple) works': [{}, 'remove_ripple'],
    'remove(ripple) throws': [{ remove: 'throws' }, 'move'],
    'remove(ripple) silently does nothing': [{ remove: 'noop' }, 'move'],
    'remove(ripple) removes but shifts nothing': [{ remove: 'noshift' }, 'move'],
    'only absolute-position move works': [{ remove: 'noshift', move: 'absolute' }, 'move'],
    'move throws, rewrite works': [{ remove: 'throws', move: 'throws' }, 'rewrite'],
    'move silently does nothing, rewrite works': [{ remove: 'noshift', move: 'noop' }, 'rewrite']
}
for (const [label, [opts, method]] of Object.entries(scenarios)) {
    const w = world(opts)
    const r = run(w, del2)
    assert.equal(r.success, true, label + ': ' + JSON.stringify(r))
    assert.equal(r.data.method, method, label + ': method ' + r.data.method)
    assert.equal(r.data.verified, true, label)
    assert.deepEqual(w.starts('video'), WANT, label + ' video')
    assert.deepEqual(w.starts('audio'), WANT, label + ' audio')
    assert.equal(r.data.removed, 2, label)
    assert.equal(r.data.shifted, 6, label)
    if (method === 'remove_ripple') {
        assert.equal(r.data.moved, 0); assert.equal(w.log.move, 0); assert.equal(w.log.write, 0)
        assert.equal(w.log.remove, 2)           // first one ripples, the linked partner is removed without a second shift
    }
    if (method !== 'rewrite') {
        // native paths: transitions on the later clips survive (C3 and C5); none were attached to the removed clip
        assert.equal(w.transCount(), 2, label + ' transitions kept'); assert.equal(r.data.transitions.kept, true, label)
        assert.deepEqual(w.data.video[0].trans.map(t => [t.clip, t.s]), [['C3', 3.5], ['C5', 11.5]], label)
        assert.equal(w.log.write, 0, label + ': no start/end rewrite')
    } else {
        assert.equal(r.data.transitions.kept, false); assert.match(r.data.warnings[0], /transition/)   // the known cost of the last rung
    }
}
console.log('  timings identical across', Object.keys(scenarios).length, 'methods')

// ---- native move does one call per later clip and never writes in/out
{
    const w = world({ remove: 'noshift' })
    const r = run(w, del2)
    assert.equal(r.data.moved, 6); assert.equal(w.log.move, 6); assert.equal(r.data.moveForm, 'delta')
    assert.equal(w.data.video[0].clips[1].i, 0); assert.equal(w.data.video[0].clips[1].o, 5)
}
// ---- capability table says rewrite only: move is never tried; says move: remove(ripple) is never tried
{
    const w = world({ cap: 'rewrite' }); const r = run(w, del2)
    assert.equal(r.data.method, 'rewrite'); assert.equal(w.log.move, 0); assert.equal(w.log.remove, 2)
    assert.deepEqual(w.starts('video'), WANT)
    const w2 = world({ cap: 'move' }); const r2 = run(w2, del2)
    assert.equal(r2.data.method, 'move'); assert.equal(w2.log.remove, 2)
    assert.deepEqual(w2.starts('audio'), WANT)
    // remove(false) was used for both (ripple false): nothing shifted by the API itself
    const w3 = world({ cap: 'remove_ripple' }); assert.equal(run(w3, del2).data.method, 'remove_ripple')
}
// ---- video only with its audio left behind would desync: refused, nothing touched
{
    const w = world()
    const r = run(w, { items: [{ type: 'video', index: 0, clip: 2, name: 'C3' }], syncLocked: true })
    assert.equal(r.success, false); assert.match(r.error, /C3 on A1 overlaps/)
    assert.equal(w.log.remove, 0)
}
// ---- refusals leave everything untouched
{
    const w = world({ locked: ['A1'] })
    const r = run(w, { items: [{ type: 'video', index: 0, clip: 1, name: 'C2' }], syncLocked: true })
    assert.equal(r.success, false); assert.match(r.error, /A1 is locked/); assert.match(r.error, /Nothing was changed/)
    assert.equal(w.log.remove + w.log.move + w.log.write, 0)
    // locked track whose clips all come before the cut does not block
    const w2 = world({ extraAudio: [['Music', 0, 3]], locked: ['A2'] })
    assert.equal(run(w2, { items: [{ type: 'video', index: 0, clip: 1, name: 'C2' }, { type: 'audio', index: 0, clip: 1, name: 'C2' }] }).success, true)
    // the item's own track locked
    const w3 = world({ locked: ['V1'] })
    const r3 = run(w3, del2); assert.equal(r3.success, false); assert.match(r3.error, /V1 is locked/)
    // a clip on another track straddles the removed part
    const w4 = world({ extraAudio: [['Music', 3, 9]] })
    const r4 = run(w4, del2); assert.equal(r4.success, false); assert.match(r4.error, /Music on A2 overlaps/)
    assert.equal(w4.log.remove, 0)
    // stale plan: wrong clip name
    const w5 = world(); const r5 = run(w5, { items: [{ type: 'video', index: 0, clip: 1, name: 'Nope' }] })
    assert.equal(r5.success, false); assert.match(r5.error, /not where it was read/)
    assert.equal(run(world(), { items: [] }).success, false)
    assert.equal(JSON.parse(world().ctx.mcpDispatch('nimbusRippleDelete', JSON.stringify({ planJson: '{nope' }))).success, false)
}
// ---- sync lock off: only the named tracks move
{
    const w = world()
    const r = run(w, { items: [{ type: 'video', index: 0, clip: 1, name: 'C2' }], syncLocked: false })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.deepEqual(w.starts('audio')[2], ['C3', 7, 12])
}
// ---- the clips are gone but nothing can move the rest: honest error
{
    const w = world({ remove: 'noshift', move: 'throws', write: 'throws' })
    const r = run(w, del2)
    assert.equal(r.success, false); assert.match(r.error, /could not close the gap/); assert.match(r.error, /undo/)
}
// ---- remove refuses entirely: nothing changed
{
    const w = world({ remove: 'dead' })
    const r = run(w, del2)
    assert.equal(r.success, false); assert.match(r.error, /did not remove C2/)
}
// ---- ranges: close empty stretches (the gaps skill path)
{
    const w = world()
    w.data.video[0].clips.splice(1, 1); w.data.audio[0].clips.splice(1, 1)         // C2 gone: gap 4-7 on both
    const r = run(w, { ranges: [{ start: 4, end: 7, tracks: 'all' }] })
    assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.method, 'move'); assert.equal(r.data.closed, 3)
    assert.deepEqual(w.starts('video'), [['C1', 0, 4], ['C3', 4, 9], ['C4', 9, 12], ['C5', 12, 17]])
    assert.equal(w.transCount(), 2)
    const w2 = world(); w2.data.video[0].clips.splice(1, 1)
    const r2 = run(w2, { ranges: [{ start: 4, end: 7, tracks: ['V1'] }], syncLocked: false })
    assert.equal(r2.success, true); assert.deepEqual(w2.starts('audio')[2], ['C3', 7, 12])
    const r3 = run(world(), { ranges: [{ start: 4, end: 7, tracks: 'all' }] })
    assert.equal(r3.success, false); assert.match(r3.error, /overlaps/)
}
// ---- _nimbusRippleClose and the inherited names
{
    const w = world(); w.data.video[0].clips.splice(1, 1)
    const r = w.ctx._nimbusRippleClose(w.seq, 'video', 0, 4, 7)
    assert.equal(r.ok, true); assert.equal(r.method, 'move'); assert.equal(r.moved, 3)
    assert.deepEqual(w.starts('video'), [['C1', 0, 4], ['C3', 4, 9], ['C4', 9, 12], ['C5', 12, 17]])
    assert.equal(w.ctx._nimbusRippleClose(w.seq, 'video', 3, 0, 1).ok, false)
    const lk = world({ locked: ['V1'] }); assert.match(lk.ctx._nimbusRippleClose(lk.seq, 'video', 0, 4, 7).error, /locked/)
    const w2 = world({ move: 'throws' }); w2.data.video[0].clips.splice(1, 1)
    assert.equal(w2.ctx._nimbusRippleClose(w2.seq, 'video', 0, 4, 7).method, 'rewrite')

    const g = world(); g.data.video[0].clips.splice(1, 1)
    const gr = JSON.parse(g.ctx.mcpDispatch('rippleDeleteGap', JSON.stringify({ trackType: 'video', trackIndex: 0, startTime: 4, endTime: 7 })))
    assert.equal(gr.success, true); assert.equal(gr.data.shiftedClipCount, 3); assert.equal(gr.data.verified, true)
    assert.equal(JSON.parse(g.ctx.mcpDispatch('rippleDeleteGap', JSON.stringify({ trackType: 'video', trackIndex: 0, startTime: 0, endTime: 2 }))).success, false)   // clip in the way

    const a = world(); a.data.video[0].clips.splice(1, 1); a.data.video[0].clips.splice(2, 1)   // gaps 4-7 and 12-15
    const ar = JSON.parse(a.ctx.mcpDispatch('rippleDeleteAllGaps', '{}'))
    assert.equal(ar.success, true, JSON.stringify(ar)); assert.equal(ar.data.gapsClosed, 2)
    assert.deepEqual(a.starts('video'), [['C1', 0, 4], ['C3', 4, 9], ['C5', 9, 14]])
    const e = world(); e.data.audio[0].clips.splice(1, 1)
    const er = JSON.parse(e.ctx.mcpDispatch('rippleDeleteEmptySpaces', '{}'))
    assert.equal(er.success, true); assert.equal(er.data.gapsRemoved, 1)
    assert.deepEqual(e.starts('audio')[1], ['C3', 4, 9])
}
// ---- forced rung (smoke script): one rung, no fallback
{
    const w = world(); const r = run(w, Object.assign({ force: 'move' }, del2))
    assert.equal(r.data.method, 'move'); assert.equal(w.log.move, 6)
    const w2 = world({ remove: 'noshift' }); const r2 = run(w2, Object.assign({ force: 'remove_ripple' }, del2))
    assert.equal(r2.success, false); assert.match(r2.error, /forced rung/)
    const w3 = world({ move: 'throws' }); const r3 = run(w3, Object.assign({ force: 'move' }, del2))
    assert.equal(r3.success, false); assert.match(r3.error, /could not close the gap/)
}
// ---- the real-app smoke helper itself, against the fake
{
    const w = world({ remove: 'works' })
    const r = JSON.parse(w.ctx.mcpDispatch('nimbusRippleSmoke', JSON.stringify({ optionsJson: '{}' })))
    assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.ok, true)
    const rows = r.data.results
    assert.deepEqual(rows.map(x => x.method), ['remove_ripple', 'move', 'rewrite', 'gap:move'])
    for (const x of rows) { assert.equal(x.ok, true, JSON.stringify(x)); assert.equal(x.exact, true); assert.ok(x.ms >= 0) }
    assert.equal(rows[0].lastClipShiftedBy, 3)
    const w2 = world({ remove: 'works' }); w2.ctx.app.project.rootItem.children.length = 0
    assert.equal(JSON.parse(w2.ctx.mcpDispatch('nimbusRippleSmoke', '{}')).data.ok, false)
}
console.log('Passed: ripple (ladder, refusals, ranges, inherited functions)')
// ---- the probed move_semantics capability seeds the move form (no delta guess when the table knows absolute)
{
    const w = world({ remove: 'noshift', move: 'absolute' })
    w.ctx.nimbusCapsSet(JSON.stringify({ move_semantics: 'absolute' }))
    const r = run(w, del2)
    assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.moveForm, 'absolute'); assert.equal(w.log.move, 6)
    assert.deepEqual(w.starts('video'), WANT)
}
console.log('Passed: ripple move_semantics seed')
