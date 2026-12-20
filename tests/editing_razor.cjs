// host/nimbus/01_razor.jsx: _nimbusRazorTimecode, the _nimbusRazorAt ladder, razorClip / razorAllTracks.
// Fake QE tracks accept ONLY the timecode form, ONLY the tick form, or neither (then clone_trim), at 23.976, 25 and 29.97 DF.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const TB = { 23.976: 10594584000, 25: 10160640000, 29.97: 8475667200, 59.94: 4237833600, 30: 8467200000, 50: 5080320000 }

function makeClip(track, name, s, e, inp = 0) {
    const st = { s, e, i: inp, o: inp + (e - s) }
    const t = x => ({ seconds: x, ticks: String(Math.round(x * T)) })
    const pi = track.pi
    const clip = { name, _st: st, isSelected: () => false, getSpeed: () => 1, projectItem: pi,
        remove: () => { const k = track.clips.indexOf(clip); if (k >= 0) track.clips.splice(k, 1) } }
    for (const [prop, key] of [['start', 's'], ['end', 'e'], ['inPoint', 'i'], ['outPoint', 'o']])
        Object.defineProperty(clip, prop, { get: () => t(st[key]), set: v => { st[key] = Number(v.seconds) } })
    return clip
}
function makeTrack(name, spec, opts = {}) {
    const track = { name, locked: !!opts.locked, isLocked() { return this.locked }, clips: [] }
    track.pi = { nodeId: 'pi-' + name, _in: 0, _out: 100, getInPoint() { return { seconds: this._in, ticks: String(this._in * T) } },
        getOutPoint() { return { seconds: this._out, ticks: String(this._out * T) } },
        setInPoint(t) { this._in = Number(t.seconds) }, setOutPoint(t) { this._out = Number(t.seconds) } }
    Object.defineProperty(track.clips, 'numItems', { get() { return track.clips.length } })
    for (const [n, s, e] of spec) track.clips.push(makeClip(track, n, s, e))
    track.overwriteClip = (pi, time) => {
        if (opts.noOverwrite) throw new Error('overwrite broken')
        const at = Number(time.seconds), len = pi._out - pi._in
        track.clips.push(makeClip(track, 'clone', at, at + len, pi._in))
        track.clips.sort((a, b) => a._st.s - b._st.s)
    }
    return track
}
const coll = tracks => Object.defineProperty(tracks, 'numTracks', { get() { return tracks.length } })

// Independent inverse of the timecode: string -> seconds
function tcToSeconds(tc, fps, tb) {
    const df = tc.includes(';'), [H, M, S, F] = tc.split(/[;:]/).map(Number)
    const nominal = Math.round(fps), drop = nominal >= 60 ? 4 : 2
    let frames = nominal * (3600 * H + 60 * M + S) + F
    if (df) { const mins = 60 * H + M; frames -= drop * (mins - Math.floor(mins / 10)) }
    return frames * tb / T
}

// mode: 'timecode' | 'ticks' | 'none'. calls records every razor invocation.
function world(fps, mode, video, audio = [], opts = {}) {
    const tb = TB[fps], calls = []
    const seq = { name: 'Edit', timebase: String(tb), videoTracks: coll(video), audioTracks: coll(audio),
        getSettings: () => ({ videoDisplayFormat: opts.format }), zeroPoint: opts.zeroPoint || '0' }
    const split = (tr, at) => {
        const clip = tr.clips.find(c => c._st.s < at - 1e-6 && c._st.e > at + 1e-6)
        if (!clip) return
        const right = makeClip(tr, clip.name, at, clip._st.e, clip._st.i + (at - clip._st.s))
        clip._st.e = at; clip._st.o = clip._st.i + (at - clip._st.s)
        tr.clips.splice(tr.clips.indexOf(clip) + 1, 0, right)
    }
    const razor = (tr, label) => (...args) => {
        calls.push({ track: label, args })
        const a = args[0]
        if (mode === 'none') return
        if (mode === 'timecode') {
            if (typeof a === 'string' && /^\d\d[;:]\d\d[;:]\d\d[;:]\d\d$/.test(a) && args[1] === true && args[2] === true) split(tr, tcToSeconds(a, fps, tb))
            else if (opts.throwOnTicks) throw new Error('razor: bad argument')
            return
        }
        if (/^\d+$/.test(String(a)) && args.length === 1) split(tr, Number(a) / T)
        else if (opts.throwOnTimecode) throw new Error('razor: bad argument')
    }
    const qeSeq = { getVideoTrackAt: i => ({ razor: razor(video[i], 'V' + (i + 1)) }), getAudioTrackAt: i => ({ razor: razor(audio[i], 'A' + (i + 1)) }) }
    function Time() { this.seconds = 0; this.ticks = '0' }
    const ctx = { Time, app: { project: { activeSequence: seq }, enableQE() {} }, qe: { project: { getActiveSequence: () => qeSeq } } }
    vm.runInNewContext(host(), ctx)
    if (opts.caps) ctx.nimbusCapsSet(JSON.stringify(opts.caps))   // P01's table (00_caps.jsx) is what _nimbusCap reads
    return { seq, ctx, calls, tb,
        at: (type, i, s) => ctx._nimbusRazorAt(seq, type, i, s),
        tc: s => ctx._nimbusRazorTimecode(seq, s),
        call: (fn, ...a) => JSON.parse(ctx[fn](...a)) }
}
const spans = tr => tr.clips.map(c => [c.name, +c._st.s.toFixed(4), +c._st.e.toFixed(4)])
const frame = (fps, n) => n * TB[fps] / T

// 1. timecode strings: drop-frame ';' vs non-drop ':' per rate
{
    const mk = (fps, fmt) => world(fps, 'timecode', [makeTrack('V1', [['A', 0, 9999]])], [], { format: fmt })
    assert.equal(mk(25).tc(10), '00:00:10:00')
    assert.equal(mk(25).tc(3723.52), '01:02:03:13')
    assert.equal(mk(30).tc(frame(30, 31)), '00:00:01:01')
    assert.equal(mk(23.976).tc(frame(23.976, 1440)), '00:01:00:00')
    assert.equal(mk(23.976).tc(frame(23.976, 1441)), '00:01:00:01')
    assert.equal(mk(50).tc(frame(50, 125)), '00:00:02:25')
    assert.equal(mk(29.97).tc(frame(29.97, 1799)), '00;00;59;29')
    assert.equal(mk(29.97).tc(frame(29.97, 1800)), '00;01;00;02')
    assert.equal(mk(29.97).tc(frame(29.97, 17981)), '00;09;59;29')
    assert.equal(mk(29.97).tc(frame(29.97, 17982)), '00;10;00;00')
    assert.equal(mk(59.94).tc(frame(59.94, 3600)), '00;01;00;04')
    assert.equal(mk(59.94).tc(frame(59.94, 35964)), '00;10;00;00')
    assert.equal(mk(60.0 === 60 ? 59.94 : 0).tc(0), '00;00;00;00')
    // display format decides (Adobe TIMEDISPLAY_*): 101 = 29.97 non-drop, 100 = drop; unreadable -> drop (Premiere's default)
    assert.equal(mk(29.97, 101).tc(frame(29.97, 1800)), '00:01:00:00')
    assert.equal(mk(29.97, 100).tc(frame(29.97, 1800)), '00;01;00;02')
    assert.equal(mk(29.97, undefined).tc(frame(29.97, 1800)), '00;01;00;02')
    assert.equal(mk(59.94, 106).tc(frame(59.94, 3600)), '00;01;00;04')
    assert.equal(mk(59.94, 107).tc(frame(59.94, 3600)), '00:01:00:00')
    // frame snapping: 1.01 s at 25 fps is frame 25
    assert.equal(mk(25).tc(1.01), '00:00:01:00')
    // a sequence that starts at 01:00:00:00 shows that offset on its ruler
    const z = world(25, 'timecode', [makeTrack('V1', [['A', 0, 9999]])], [], { zeroPoint: String(3600 * T) })
    assert.equal(z.tc(2), '01:00:02:00')
}

// 2. the ladder at 23.976, 25 and 29.97 DF: each form alone, found by trying in order
for (const fps of [23.976, 25, 29.97]) {
    const cutAt = fps === 29.97 ? 61.0 : 7.0
    for (const mode of ['timecode', 'ticks']) {
        const v1 = makeTrack('V1', [['A', 0, 120]])
        const w = world(fps, mode, [v1])
        const r = w.at('video', 0, cutAt)
        assert.equal(r.ok, true, `${fps} ${mode}: ${JSON.stringify(r)}`)
        assert.equal(r.form, mode, `${fps} ${mode}`)
        assert.equal(v1.clips.length, 2)
        const edge = Math.round(cutAt * 254016000000 / TB[fps]) * TB[fps] / T
        assert.ok(Math.abs(v1.clips[1]._st.s - edge) < 0.5 / fps, `${fps} ${mode} edge ${v1.clips[1]._st.s} vs ${edge}`)
        assert.ok(Math.abs(v1.clips[0]._st.e - edge) < 0.5 / fps)
        // default order is timecode first: ticks-only worlds saw a timecode call first
        if (mode === 'ticks') { assert.equal(w.calls.length, 3);   // timecode with ';'/':' variants, then ticks
             assert.equal(typeof w.calls[0].args[0], 'string'); assert.equal(w.calls[0].args.length, 3) }
        else assert.equal(w.calls.length, 1)
    }
    // neither QE form works: clone_trim saves it
    const v1 = makeTrack('V1', [['A', 0, 120]])
    const w = world(fps, 'none', [v1])
    const r = w.at('video', 0, cutAt)
    assert.equal(r.ok, true, JSON.stringify(r)); assert.equal(r.form, 'clone_trim')
    assert.equal(v1.clips.length, 2)
    assert.ok(Math.abs(v1.clips[0]._st.e - v1.clips[1]._st.s) < 1e-6)
    assert.equal(v1.pi._in, 0); assert.equal(v1.pi._out, 100, 'project item marks are put back')
}

// 3. the 29.97 DF cut really lands on the drop-frame time (a non-drop string would land 2 frames per minute late)
{
    const v1 = makeTrack('V1', [['A', 0, 1200]])
    const w = world(29.97, 'timecode', [v1], [], { format: 100 })
    const r = w.at('video', 0, frame(29.97, 17982))      // 10:00:00 DF
    assert.equal(r.ok, true, JSON.stringify(r))
    assert.equal(w.calls[0].args[0], '00;10;00;00')
    assert.equal(v1.clips.length, 2)
}

// 4. memory: the winner is tried first next time; capabilities order is honoured; clone_trim dropped when start writes are bad
{
    const v1 = makeTrack('V1', [['A', 0, 120]])
    const w = world(25, 'ticks', [v1])
    assert.equal(w.at('video', 0, 5).form, 'ticks'); assert.equal(w.calls.length, 3)
    w.calls.length = 0
    assert.equal(w.at('video', 0, 9).form, 'ticks'); assert.equal(w.calls.length, 1, 'session winner first')
    assert.equal(w.ctx._nimbusRazorOrder()[0], 'ticks')

    const w2 = world(25, 'ticks', [makeTrack('V1', [['A', 0, 120]])], [], { caps: { razor_form: 'ticks' } })
    assert.deepEqual(Array.from(w2.ctx._nimbusRazorOrder()), ['ticks', 'timecode', 'clone_trim'])
    const w3 = world(25, 'ticks', [makeTrack('V1', [['A', 0, 120]])], [], { caps: { razor_form: ['clone_trim', 'ticks'] } })
    assert.deepEqual(Array.from(w3.ctx._nimbusRazorOrder()), ['clone_trim', 'ticks', 'timecode'])
    const w4 = world(25, 'none', [makeTrack('V1', [['A', 0, 120]])], [], { caps: { clip_start_write: false } })
    assert.deepEqual(Array.from(w4.ctx._nimbusRazorOrder()), ['timecode', 'ticks'])
    const r4 = w4.at('video', 0, 5)
    assert.equal(r4.ok, false); assert.match(r4.error, /no razor form worked/)
    assert.equal(w4.ctx._nimbusRazorOrder().length, 2)
}

// 5. a rung that throws is skipped; a rung that splits at the wrong place is not accepted
{
    const v1 = makeTrack('V1', [['A', 0, 120]])
    const w = world(25, 'ticks', [v1], [], { throwOnTimecode: false })
    // timecode rung throws inside QE: make getVideoTrackAt itself fail the first time
    let n = 0
    const real = w.ctx.qe.project.getActiveSequence
    w.ctx.qe.project.getActiveSequence = () => { if (n++ === 0) throw new Error('QE not ready'); return real() }
    const r = w.at('video', 0, 4)
    assert.equal(r.ok, true, JSON.stringify(r)); assert.equal(r.form, 'ticks')
    assert.match(r.tried[0].error, /threw: QE not ready/)

    // wrong place: a razor that cuts one second late never verifies, and clone_trim then fails on a track that cannot overwrite
    const v2 = makeTrack('V1', [['A', 0, 120]], { noOverwrite: true })
    const w2 = world(25, 'none', [v2])
    const real2 = w2.ctx.qe.project.getActiveSequence()
    w2.ctx.qe.project.getActiveSequence = () => ({ getVideoTrackAt: () => ({ razor: (tc) => {
        const at = tcToSeconds(String(tc), 25, TB[25]) + 1
        const clip = v2.clips[0]; const right = makeClip(v2, 'A', at, 120, at); clip._st.e = at; v2.clips.push(right) } }) })
    const r2 = w2.at('video', 0, 4)
    assert.equal(r2.ok, false)
    assert.match(r2.error, /timecode split not verified|split not verified/)
}

// 6. edge cases: already an edit, no clip, locked, missing track
{
    const v1 = makeTrack('V1', [['A', 0, 5], ['B', 5, 9]]), lk = makeTrack('V2', [['L', 0, 9]], { locked: true })
    const w = world(25, 'timecode', [v1, lk])
    let r = w.at('video', 0, 5)
    assert.equal(r.ok, true); assert.equal(r.already, true); assert.equal(w.calls.length, 0)
    r = w.at('video', 0, 20); assert.equal(r.ok, false); assert.match(r.error, /no clip/)
    r = w.at('video', 1, 3); assert.equal(r.ok, false); assert.match(r.error, /locked/)
    r = w.at('audio', 4, 3); assert.equal(r.ok, false); assert.match(r.error, /does not exist/)
}

// 7. razorClip keeps its name, parameters and result shape; razorAllTracks cuts every unlocked track with one result
{
    const v1 = makeTrack('V1', [['A', 0, 10]]), v2 = makeTrack('V2', [['T', 2, 6]]), a1 = makeTrack('A1', [['A', 0, 10]]),
        a2 = makeTrack('A2', [['M', 8, 12]]), a3 = makeTrack('A3', [['X', 0, 10]], { locked: true })
    const w = world(29.97, 'timecode', [v1, v2], [a1, a2, a3])
    const one = w.call('razorClip', 'video', 0, 3)
    assert.equal(one.success, true, JSON.stringify(one))
    assert.equal(one.data.action, 'razor'); assert.equal(one.data.verified, true); assert.equal(one.data.form, 'timecode')
    assert.equal(one.data.leftClipIndex, 0); assert.equal(one.data.rightClipIndex, 1)
    assert.equal(v1.clips.length, 2)
    const bad = w.call('razorClip', 'video', 0, 50)
    assert.equal(bad.success, false); assert.match(bad.error, /No clip found/)
    assert.equal(w.call('razorClip', 'sideways', 0, 1).success, false)

    const all = w.call('razorAllTracks', 4)
    assert.equal(all.success, true, JSON.stringify(all))
    assert.equal(all.data.action, 'razorAll'); assert.equal(all.data.form, 'timecode')
    assert.equal(all.data.tracksRazored, 3)           // V1 (second half), V2, A1; A2 has no clip at 4, A3 locked
    const by = Object.fromEntries(all.data.tracks.map(t => [t.label, t]))
    assert.equal(by.V1.ok, true); assert.equal(by.V2.ok, true); assert.equal(by.A1.ok, true)
    assert.equal(by.A2.skipped, 'no clip'); assert.equal(by.A3.skipped, 'locked')
    assert.equal(a3.clips.length, 1)
    assert.equal(v2.clips.length, 2)
    // a world where nothing works says so instead of claiming success
    const dead = world(25, 'none', [makeTrack('V1', [['A', 0, 10]], { noOverwrite: true })])
    const f = dead.call('razorAllTracks', 3)
    assert.equal(f.success, false); assert.match(f.error, /razorAllTracks failed on V1/)
}

// 8. the smoke helper: places a clip on an empty V1, cuts at fractions, honours `force`, clears the force afterwards
{
    const v1 = makeTrack('V1', [])
    const w = world(25, 'ticks', [v1])
    const item = { type: 1, getMediaPath: () => '/m/clip.mp4', _in: 0, _out: 20, getInPoint() { return { seconds: 0 } }, getOutPoint() { return { seconds: 20 } },
        setInPoint() {}, setOutPoint() {} }
    w.ctx.app.project.rootItem = { children: Object.defineProperty([item], 'numItems', { get() { return 1 } }) }
    v1.overwriteClip = (pi, t) => { v1.clips.push(makeClip(v1, 'placed', Number(t.seconds), Number(t.seconds) + 20)) }
    const r = w.call('nimbusRazorSmoke', JSON.stringify({ fractions: [0.25, 0.5] }))
    assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.placed, true)
    assert.equal(r.data.results.length, 2); assert.ok(r.data.results.every(x => x.ok && x.form === 'ticks' && typeof x.ms === 'number'))
    assert.equal(r.data.clips, 3); assert.equal(r.data.drop, false)
    const forced = w.call('nimbusRazorSmoke', JSON.stringify({ fractions: [0.9], force: 'timecode' }))
    assert.equal(forced.data.results[0].ok, false, 'a forced rung that does not work is reported, not hidden')
    assert.equal(forced.data.results[0].tried.length, 1)
    const after = w.call('nimbusRazorSmoke', JSON.stringify({ fractions: [0.9] }))
    assert.equal(after.data.results[0].ok, true, 'force is cleared')
    const empty = world(25, 'ticks', [makeTrack('V1', [])]).call('nimbusRazorSmoke', '{}')
    assert.equal(empty.data.ok, false)
}

// 9. variants and failure shapes added in review
{
    // separator override from the capability table, and the other separator as a retry when the first is ignored
    const v1 = makeTrack('V1', [['A', 0, 120]])
    const w = world(25, 'timecode', [v1])
    const real = w.ctx.qe.project.getActiveSequence()
    const origGet = real.getVideoTrackAt
    // a build that only accepts ';' even for non-drop: ':' is ignored
    real.getVideoTrackAt = i => { const t = origGet(i); const rz = t.razor; return { razor: (tc, a, b) => { if (!tc.includes(';')) return; rz(tc, a, b) } } }
    const r = w.at('video', 0, 10)
    assert.equal(r.ok, true, JSON.stringify(r)); assert.equal(r.form, 'timecode')
    assert.equal(w.calls.length, 1); assert.equal(w.calls[0].args[0], '00;00;10;00')   // ':' was ignored, ';' retry cut
    // a build that cuts and then throws still counts, once the read-back verifies it
    const v2 = makeTrack('V1', [['A', 0, 120]])
    const w2 = world(25, 'timecode', [v2])
    const real2 = w2.ctx.qe.project.getActiveSequence(), g2 = real2.getVideoTrackAt
    real2.getVideoTrackAt = i => { const t = g2(i); return { razor: (...a) => { t.razor(...a); throw new Error('post-cut error') } } }
    const r2 = w2.at('video', 0, 10)
    assert.equal(r2.ok, true, JSON.stringify(r2)); assert.equal(v2.clips.length, 2); assert.equal(w2.calls.length, 1)
    assert.equal(r2.undoSteps, 1)
    // clone_trim refuses a retimed clip instead of making a wrong-length second half
    const v3 = makeTrack('V1', [['A', 0, 120]])
    v3.clips[0].getSpeed = () => 2
    const w3 = world(25, 'none', [v3])
    const r3 = w3.at('video', 0, 10)
    assert.equal(r3.ok, false); assert.match(r3.error, /normal speed/); assert.equal(v3.clips.length, 1)
    // clone_trim reports its larger undo cost
    const w4 = world(25, 'none', [makeTrack('V1', [['A', 0, 120]])])
    assert.equal(w4.at('video', 0, 10).undoSteps, 5)
    // ProjectItem marks that only take a ticks string are handled
    const v5 = makeTrack('V1', [['A', 0, 120]])
    v5.pi.setInPoint = function (t) { if (typeof t !== 'string') throw new Error('ticks only'); this._in = Number(t) / T }
    v5.pi.setOutPoint = function (t) { if (typeof t !== 'string') throw new Error('ticks only'); this._out = Number(t) / T }
    const w5 = world(25, 'none', [v5])
    const r5 = w5.at('video', 0, 10)
    assert.equal(r5.ok, true, JSON.stringify(r5)); assert.equal(v5.pi._in, 0); assert.equal(v5.pi._out, 100)
    // a wrong-place cut is counted as stray
    const v6 = makeTrack('V1', [['A', 0, 120]], { noOverwrite: true })
    const w6 = world(25, 'none', [v6])
    w6.ctx.qe.project.getActiveSequence = () => ({ getVideoTrackAt: () => ({ razor: (tc) => {
        const at = tcToSeconds(String(tc), 25, TB[25]) + 1; const clip = v6.clips[0]; const right = makeClip(v6, 'A', at, 120, at); clip._st.e = at; v6.clips.push(right) } }) })
    const r6 = w6.at('video', 0, 4)
    assert.equal(r6.ok, false); assert.ok(r6.strayCuts >= 1, JSON.stringify(r6))
}

console.log('Passed: editing razor (timecode DF/NDF, ladder at 23.976/25/29.97, memory, clone_trim, razorClip, razorAllTracks)')
