// host/nimbus/speed.jsx (nimbusSpeedApply, nimbusSpeedRead, nimbusSpeedFreeze) against a fake Premiere + QE object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const FPS = 25
const FR = 1 / FPS
const tm = s => ({ seconds: s, ticks: String(Math.round(s * T)) })
const near = (a, b, e = 1e-6) => Math.abs(a - b) <= e

// ---- the fake project: clips with live start/end/in/out, linking, QE setSpeed and razor, insertClip
function build() {
    const m = { seq: null, calls: [], id: 0 }
    const mkTrack = () => ({ clips: Object.defineProperty([], 'numItems', { get() { return this.length } }), isLocked: () => false, isMuted: () => false, isTargeted: () => true, name: 'T' })
    const vt = [mkTrack(), mkTrack()], at = [mkTrack(), mkTrack()]
    const all = () => [].concat(vt, at)
    const mkClip = (track, o) => {
        const c = { _s: o.start, _e: o.end, _i: o.inP ?? 0, _o: o.outP ?? (o.inP ?? 0) + o.end - o.start, speed: o.speed || 1, rev: false,
            nodeId: o.id || ('n' + (++m.id)), name: o.name, projectItem: o.pi || { name: o.name, getMediaPath: () => '/m/' + o.name + '.mov' },
            components: o.components || { numItems: 0 }, disabled: false, links: [], ownerTrack: track }
        Object.defineProperties(c, {
            start: { get: () => tm(c._s), set: t => { c._s = t.seconds } },
            end: { get: () => tm(c._e), set: t => { c._e = t.seconds } },
            inPoint: { get: () => tm(c._i), set: t => { c._i = t.seconds } },
            outPoint: { get: () => tm(c._o), set: t => { c._o = t.seconds } },
        })
        c.getSpeed = () => c.speed
        c.mediaType = vt.includes(track) ? 'Video' : 'Audio'
        c.isSelected = () => true   // Premiere 27.0.1 answered true for clips that were not selected: only getSelection() is believed
        c.move = t => { c._s += t.seconds; c._e += t.seconds }   // delta move, as Premiere's trackItem.move
        c.isSpeedReversed = () => c.rev
        c.getLinkedItems = () => { const l = c.links.slice(); l.numItems = l.length; return l }
        c.remove = (ripple) => {
            const d = c._e - c._s, i = track.clips.indexOf(c)
            track.clips.splice(i, 1)
            if (ripple) all().forEach(t => t.clips.forEach(x => { if (x._s >= c._e - 1e-6) { x._s -= d; x._e -= d } }))
        }
        track.clips.push(c)
        return c
    }
    const link = (a, b) => { a.links.push(a, b); b.links.push(a, b) }
    const qeTrack = track => ({
        get numItems() { return track.clips.length + 1 },
        getItemAt: i => i === 0 ? { type: 'Empty' } : qeItem(track, track.clips[i - 1]),
        razor: tc => {
            // QE razor takes a tick string (like premiere.jsx's razor calls), or a timecode
            let t
            if (tc.indexOf(':') < 0) t = Number(tc) / 254016000000
            else { const [h, mi, s, f] = tc.split(':').map(Number); t = h * 3600 + mi * 60 + s + f / FPS }
            const c = track.clips.find(x => x._s < t - 1e-6 && x._e > t + 1e-6)
            if (!c) return
            const n = mkClip(track, { start: t, end: c._e, inP: c._i + (t - c._s) * c.speed, outP: c._o, speed: c.speed, name: c.name, pi: c.projectItem })
            c._e = t; c._o = c._i + (t - c._s) * c.speed
            track.clips.sort((a, b) => a._s - b._s)
        },
    })
    const qeItem = (track, c) => ({ type: 'Clip', start: c.start, setSpeed(ratio, ticks, rev, pitch, ripple) {
        m.calls.push({ ratio, ticks, rev, pitch, ripple, name: c.name })
        if (c.nostick) return true
        if (c.stuck) { c.speed = ratio; c.rev = !!rev; return true }   // Premiere 27: the speed changes, the clip keeps its old length
        const span = c._o - c._i, oldEnd = c._e
        c.speed = ratio; c.rev = !!rev
        c._e = c._s + span / ratio
        // QE sometimes drags the source range to the media end: the skill must put it back
        if (c.drift) { c._o = c._o + 3; c._e = c._s + (c._o - c._i) / ratio }
        if (ripple) track.clips.forEach(x => { if (x !== c && x._s >= oldEnd - 1e-6) { x._s += c._e - oldEnd; x._e += c._e - oldEnd } })
        return true
    } })
    const seq = { name: 'Seq', sequenceID: 'S1', timebase: String(Math.round(T / FPS)), videoTracks: Object.defineProperty(vt, 'numTracks', { get: () => vt.length }),
        audioTracks: Object.defineProperty(at, 'numTracks', { get: () => at.length }),
        get end() { return String(Math.round(Math.max(0, ...all().flatMap(t => t.clips.map(c => c._e))) * T)) },
        insertClip(pi, time, v, a) {
            const d = (pi.outMark ?? pi.dur) - (pi.inMark ?? 0), t = time.seconds
            all().forEach(tr => tr.clips.forEach(x => { if (x._s >= t - 1e-6) { x._s += d; x._e += d } }))
            const vc = mkClip(vt[v], { start: t, end: t + d, inP: pi.inMark ?? 0, outP: pi.outMark ?? pi.dur, name: pi.name, pi })
            const ac = mkClip(at[a], { start: t, end: t + d, inP: pi.inMark ?? 0, outP: pi.outMark ?? pi.dur, name: pi.name, pi })
            link(vc, ac)
            vt[v].clips.sort((x, y) => x._s - y._s); at[a].clips.sort((x, y) => x._s - y._s)
            return true
        } }
    const qseq = { guid: 'S1', getVideoTrackAt: i => qeTrack(vt[i]), getAudioTrackAt: i => qeTrack(at[i]) }
    Object.assign(m, { seq, qseq, vt, at, mkClip, link, all })
    return m
}

function run(m) {
    const ctx = { app: { project: { activeSequence: m.seq }, enableQE() {} }, qe: { project: { getActiveSequence: () => m.qseq } }, Time: function () { this.seconds = 0 } }
    vm.runInNewContext(host(), ctx)
    return (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
}
const spec = c => ({ nodeId: c.nodeId, trackType: c.ownerTrack === undefined ? 'video' : null, name: c.name })
function two(m) { // V1: A 0-10, B 10-20 ; A1: A 0-10, B 10-20 ; each pair linked
    const a = m.mkClip(m.vt[0], { start: 0, end: 10, name: 'A' }), b = m.mkClip(m.vt[0], { start: 10, end: 20, name: 'B' })
    const aa = m.mkClip(m.at[0], { start: 0, end: 10, name: 'A' }), ab = m.mkClip(m.at[0], { start: 10, end: 20, name: 'B' })
    m.link(a, aa); m.link(b, ab)
    return { a, b, aa, ab }
}
const items = (...cs) => JSON.stringify(cs.map(c => ({ nodeId: c.nodeId, trackType: m_kind(c), trackIndex: 0, clipIndex: 0, name: c.name })))
const m_kind = c => c.isAudio ? 'audio' : 'video'
const apply = (call, its, mode, speed, o = {}) => call('nimbusSpeedApply', { itemsJson: its, mode, speed, reverse: o.reverse || 'keep', pitch: o.pitch ?? true, ripple: o.ripple ?? true, linked: o.linked ?? true, force: false })

// ---- 1. speed up 2x: picture and linked audio both halve, later clips ripple on both tracks, pitch flag passed
{
    const m = build(); const { a, b, ab } = two(m); const call = run(m)
    const r = apply(call, items(a), 'multiply', 2)
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.equal(r.data.results.length, 2)                       // picture + linked audio, once each
    assert.ok(r.data.results.every(x => x.verified))
    assert.ok(near(a._e - a._s, 5)); assert.ok(near(b._s, 5)); assert.ok(near(ab._s, 5))
    assert.equal(a.speed, 2)
    assert.equal(m.calls.length, 2); assert.equal(m.calls[0].pitch, true); assert.equal(m.calls[0].ripple, true)
    assert.equal(m.calls[0].ticks, String(5 * T))                // the target length is passed in ticks
    assert.equal(r.data.results[0].rippled, true)
    assert.ok(r.data.mutations >= 2)
    // asking again for the same absolute speed is a no-op
    const again = apply(call, items(a), 'set', 2)
    assert.equal(again.data.results[0].note, 'already at that speed'); assert.equal(m.calls.length, 2)
}

// ---- 2. slow to 50% without ripple and without pitch: clip grows, next clip is not moved; linked=false leaves the audio
{
    const m = build(); const { a, b, aa } = two(m); const call = run(m)
    const r = apply(call, items(a), 'set', 0.5, { ripple: false, pitch: false, linked: false })
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.equal(r.data.results.length, 1)
    assert.ok(near(a._e - a._s, 20)); assert.ok(near(b._s, 10)); assert.ok(near(aa._e, 10))
    assert.equal(m.calls[0].pitch, false); assert.equal(m.calls[0].ripple, false)
}

// ---- 3. QE drags the source range: trims are restored and the length is exact
{
    const m = build(); const { a } = two(m); a.drift = true; const call = run(m)
    const r = apply(call, items(a), 'set', 2, { linked: false })
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.ok(near(a._o, 10)); assert.ok(near(a._e - a._s, 5))
}

// ---- 4. nothing changed: the call lied, so the result must say it could not verify (never claim success)
{
    const m = build(); const { a } = two(m); a.nostick = true; const call = run(m)
    const r = apply(call, items(a), 'set', 2, { linked: false })
    assert.equal(r.data.ok, false)
    assert.match(r.data.results[0].error, /could not verify/)
}

// ---- 5. limits and ramps are refused before anything is touched
{
    const m = build(); const { a, b } = two(m)
    b.components = { numItems: 1, 0: { displayName: 'Time Remapping', matchName: 'AE.ADBE Time Remapping', properties: { numItems: 1, 0: { displayName: 'Speed', isTimeVarying: () => true } } } }
    const call = run(m)
    let r = apply(call, items(a), 'set', 200, { linked: false })
    assert.equal(r.data.ok, false); assert.match(r.data.results[0].error, /outside Premiere/)
    r = apply(call, items(b), 'set', 2, { linked: false })
    assert.match(r.data.results[0].error, /speed ramp/)
    assert.equal(m.calls.length, 0)
    const info = call('nimbusSpeedRead', { itemsJson: items(a, b) })
    assert.equal(info.data.clips[1].ramped, true); assert.equal(info.data.clips[0].ramped, false)
}

// ---- 6. reverse toggles and keeps the length; fit gives the speed that makes the length
{
    const m = build(); const { a, b } = two(m); const call = run(m)
    let r = apply(call, items(a), 'keep', 1, { reverse: 'toggle' })
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.equal(a.rev, true); assert.ok(near(a._e - a._s, 10)); assert.equal(m.calls[0].rev, true)
    r = apply(call, items(a), 'keep', 1, { reverse: 'toggle' })
    assert.equal(a.rev, false)
    r = apply(call, items(b), 'fit', 4, { linked: false })
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.equal(b.speed, 2.5); assert.ok(near(b._e - b._s, 4))
    assert.equal(call('nimbusSpeedRead', { itemsJson: items(b) }).data.clips[0].speed, 2.5)
}

// ---- 7. freeze frame: split, insert a held frame, later clips move, hold audio silenced, source marks restored
{
    const m = build(); const { a, b, aa, ab } = two(m); const call = run(m)
    const pi = a.projectItem; pi.dur = 30; pi.inMark = 1; pi.outMark = 28
    pi.getInPoint = () => tm(pi.inMark); pi.getOutPoint = () => tm(pi.outMark)
    pi.setInPoint = t => { pi.inMark = t.seconds }; pi.setOutPoint = t => { pi.outMark = t.seconds }
    aa.projectItem = pi; b.projectItem = pi
    const r = call('nimbusSpeedFreeze', { nodeId: a.nodeId, trackIndex: 0, clipIndex: 0, at: 4, seconds: 2 })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.ok(near(r.data.addedSeconds, 2, 0.05))
    const v = m.vt[0].clips.map(c => [c.name, +c._s.toFixed(2), +c._e.toFixed(2)])
    assert.deepEqual(v.map(x => x[1]), [0, 4, 6, 12])            // A | hold | A rest | B
    assert.ok(near(m.vt[0].clips[1]._e - m.vt[0].clips[1]._s, 2, 0.05))
    assert.equal(m.at[0].clips.find(c => near(c._s, 4)).disabled, true)   // the hold is silent
    assert.equal(pi.inMark, 1); assert.equal(pi.outMark, 28)     // the user's marks are back
    // the frame held is the one at the playhead: source 0 + 4 s, snapped to the frame grid
    assert.ok(near(r.data.sourceSeconds, 4, FR))
}

// ---- 8. a long freeze is built from several stretched frames; playhead on the first frame needs no split
{
    const m = build(); const { a } = two(m); const call = run(m)
    const pi = a.projectItem; pi.dur = 30
    pi.getInPoint = () => tm(pi.inMark ?? 0); pi.getOutPoint = () => tm(pi.outMark ?? 30)
    pi.setInPoint = t => { pi.inMark = t.seconds }; pi.setOutPoint = t => { pi.outMark = t.seconds }
    const r = call('nimbusSpeedFreeze', { nodeId: a.nodeId, trackIndex: 0, clipIndex: 0, at: 0, seconds: 10 })
    assert.equal(r.data.verified, true, JSON.stringify(r.data))
    assert.equal(r.data.segments, 3)
    assert.equal(m.vt[0].clips.length, 5)                      // 3 holds + A + B
    assert.ok(near(m.vt[0].clips.slice(-1)[0]._s, 20, 0.2))   // B moved right by the hold
    const bad = call('nimbusSpeedFreeze', { nodeId: a.nodeId, trackIndex: 0, clipIndex: 0, at: 50, seconds: 2 })
    assert.equal(bad.success, false); assert.match(bad.error, /not inside/)
}

// ---- 9. Premiere 27: setSpeed changes the speed but leaves the clip at its old length. The host makes the room (later clips move right),
// sets the end, and reads the result back through a fresh lookup; the trailing clips of the picture AND the audio follow.
{
    const m = build(); const { a, b, aa, ab } = two(m); a.stuck = true; aa.stuck = true; const call = run(m)
    const r = apply(call, items(a), 'set', 0.5)
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.ok(near(a._e - a._s, 20), 'picture grew to 20 s, got ' + (a._e - a._s))
    assert.ok(near(b._s, 20) && near(b._e, 30), 'later picture clip moved right, not overwritten: ' + b._s)
    assert.ok(near(ab._s, 20), 'later audio clip moved right')
    assert.ok(near(b._e - b._s, 10), 'the later clip kept its length (nothing truncated)')
    assert.equal(b.speed, 1)
    assert.ok(r.data.results.every(x => x.verified && x.after.duration > 19.9), JSON.stringify(r.data.results))
}

// ---- 10. a linked-items list that also names a clip somewhere else must not change that clip (one selected clip, one clip changed)
{
    const m = build(); const { a, b, aa, ab } = two(m); const call = run(m)
    a.links = [a, aa, b, ab]            // a build that reports every neighbour as linked
    const r = apply(call, items(a), 'set', 0.5)
    assert.equal(r.data.ok, true, JSON.stringify(r.data))
    assert.equal(r.data.results.length, 2, 'picture + its own audio only: ' + JSON.stringify(r.data.results.map(x => x.name + x.trackType)))
    assert.equal(b.speed, 1); assert.equal(ab.speed, 1)
    assert.ok(near(b._e - b._s, 10) && near(ab._e - ab._s, 10))
    assert.ok(near(a._e - a._s, 20))
}

// ---- 11. the timeline read believes getSelection(), not isSelected() (which said true for everything)
{
    const m = build(); const { a, b, aa, ab } = two(m)
    m.seq.getSelection = () => [a, aa]
    const call = run(m)
    const tl = call('nimbusTimeline', {}).data
    assert.equal(tl.selectionFrom, 'getSelection')
    const sel = ['video', 'audio'].flatMap(k => tl.tracks[k].flatMap(t => t.clips.filter(c => c.selected).map(c => k + ':' + c.name)))
    assert.deepEqual(sel, ['video:A', 'audio:A'])
    // a build without getSelection falls back to the clip flags
    delete m.seq.getSelection
    const tl2 = run(m)('nimbusTimeline', {}).data
    assert.equal(tl2.selectionFrom, 'isSelected')
    assert.equal(tl2.tracks.video[0].clips.filter(c => c.selected).length, 2)
}
console.log('editing_speed.cjs ok')
