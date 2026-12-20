// notes.jsx (nimbusNotesAdd) against a fake Premiere marker collection, plus the loop through markers.jsx
// (nimbusMarkersList / nimbusMarkersEdit) on the same markers: add 20, read tags, mark done, clear done.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })

// colorMode: 'prop' (colorIndex property), 'one' (setColorByIndex(c)), 'two' (setColorByIndex(c, markerIndex) only, no-op with one arg)
// endMode: 'time' (accepts only a Time object) or 'number' (accepts only seconds; a Time object leaves a zero-length marker)
// crlf: comments are handed back with Windows line endings
function makeSeq({ colorMode = 'prop', endMode = 'time', crlf = false, failCreateAt = -1 } = {}) {
    const list = []
    let creates = 0
    const seq = { name: 'Edit', sequenceID: 'S1', timebase: String(T / 25), end: String(T * 600), markers: null }
    seq.markers = {
        getFirstMarker: () => list[0] || null,
        getNextMarker: m => list[list.indexOf(m) + 1] || null,
        createMarker: sec => {
            if (creates++ === failCreateAt) throw new Error('boom')
            const m = { _start: sec, _end: sec, name: '', _color: 0 }
            Object.defineProperty(m, 'start', { get: () => t(m._start), enumerable: true })
            Object.defineProperty(m, 'end', { get: () => t(m._end), set: v => { if (endMode === 'time' && typeof v === 'object') m._end = Number(v.seconds); else if (endMode === 'number' && typeof v === 'number') m._end = v }, enumerable: true })
            let c = ''
            Object.defineProperty(m, 'comments', { get: () => crlf ? c.replace(/\n/g, '\r\n') : c, set: v => { c = String(v) }, enumerable: true })
            Object.defineProperty(m, 'type', { get: () => 'Comment', enumerable: true })
            if (colorMode === 'prop') Object.defineProperty(m, 'colorIndex', { get: () => m._color, set: v => { m._color = v }, enumerable: true })
            else if (colorMode === 'one') { m.setColorByIndex = v => { m._color = v }; m.getColorByIndex = () => m._color }
            else { m.setColorByIndex = (v, i) => { if (i !== undefined && list[i] === m) m._color = v }; m.getColorByIndex = () => m._color }
            list.push(m); list.sort((a, b) => a._start - b._start)
            return m
        },
        deleteMarker: m => { const i = list.indexOf(m); if (i < 0) throw new Error('gone'); list.splice(i, 1) }
    }
    return { seq, list }
}
function load(opts) {
    const s = makeSeq(opts)
    const ctx = { app: { project: { activeSequence: s.seq } }, Time: function () { this.seconds = 0 } }
    vm.runInNewContext(host(), ctx)
    const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))
    return { call, ...s, ctx }
}
const OPEN = '\n[nimbus-note open]'
const rows = n => Array.from({ length: n }, (_, i) => ({ time: 10 + i * 5, name: ('note ' + i).slice(0, 40), comment: 'note ' + i + OPEN, color: i % 8 }))

{   // 20 notes in one call, every colour form x both end forms x unix and windows comment line endings
    const combos = [['prop', 'time', false], ['one', 'time', false], ['two', 'number', true], ['prop', 'number', true], ['two', 'time', false]]
    for (const [colorMode, endMode, crlf] of combos) {
        const { call, list } = load({ colorMode, endMode, crlf })
        const add = call('nimbusNotesAdd', { markersJson: JSON.stringify({ markers: rows(20), skipDuplicates: true }) })
        assert.equal(add.success, true, JSON.stringify(add))
        assert.equal(add.data.created, 20, JSON.stringify(add.data))
        assert.equal(add.data.after, 20)
        assert.deepEqual(add.data.failed, [])
        assert.equal(add.data.verified, true)
        assert.equal(add.data.seqEnd, 600)
        assert.equal(list.length, 20)
        assert.equal(list[3]._color, 3)
        assert.ok(/\[nimbus-note open\]$/.test(list[3].comments))
        // the second add of the same notes is all duplicates even when comments come back with \r\n
        const again = call('nimbusNotesAdd', { markersJson: JSON.stringify({ markers: rows(20), skipDuplicates: true }) })
        assert.equal(again.data.skipped, 20, JSON.stringify(again.data))
    }
}
{   // a bare JSON array works too; range notes get a duration; duplicates are skipped; bad rows are reported
    const { call, list } = load()
    const r = call('nimbusNotesAdd', { markersJson: JSON.stringify([{ time: 42, duration: 8, name: 'cut', comment: 'cut' + OPEN, color: 1 }]) })
    assert.equal(r.data.created, 1, JSON.stringify(r))
    assert.equal(list[0]._end - list[0]._start, 8)
    // a marker whose end will not take either form is reported, not silently zero-length
    const dead = makeSeq({ endMode: 'none' })
    const dctx = { app: { project: { activeSequence: dead.seq } }, Time: function () { this.seconds = 0 } }
    vm.runInNewContext(host(), dctx)
    const dr = JSON.parse(dctx.mcpDispatch('nimbusNotesAdd', JSON.stringify({ markersJson: JSON.stringify([{ time: 5, duration: 3, comment: 'x', color: 1 }]) })))
    assert.equal(dr.data.verified, false)
    assert.match(dr.data.failed[0].error, /duration/)
    const again = call('nimbusNotesAdd', { markersJson: JSON.stringify([{ time: 42, duration: 8, name: 'cut', comment: 'cut' + OPEN, color: 1 }]) })
    assert.equal(again.data.created, 0)
    assert.equal(again.data.skipped, 1)
    assert.equal(again.data.verified, true)
    assert.equal(list.length, 1)
    const bad = call('nimbusNotesAdd', { markersJson: JSON.stringify([{ time: -1, comment: 'x', color: 1 }, { time: 5, comment: 'y', color: 9 }, { time: 6, comment: 'z', color: 1 }]) })
    assert.equal(bad.data.created, 1)
    assert.equal(bad.data.failed.length, 2)
    assert.equal(bad.data.verified, false)
}
{   // Premiere throws on one marker: the others are still added and the failure is named
    const { call, list } = load({ failCreateAt: 1 })
    const r = call('nimbusNotesAdd', { markersJson: JSON.stringify(rows(3)) })
    assert.equal(r.data.created, 2)
    assert.equal(r.data.failed.length, 1)
    assert.match(r.data.failed[0].error, /createMarker failed/)
    assert.equal(r.data.verified, false)
    assert.equal(list.length, 2)
}
{   // no sequence
    const ctx = { app: { project: { activeSequence: null } }, Time: function () { this.seconds = 0 } }
    vm.runInNewContext(host(), ctx)
    const r = JSON.parse(ctx.mcpDispatch('nimbusNotesAdd', JSON.stringify({ markersJson: '[]' })))
    assert.equal(r.success, false)
}
{   // loop state round trip through the markers themselves: list -> tag -> done -> list -> clear done
    const { call, list } = load()
    call('nimbusNotesAdd', { markersJson: JSON.stringify(rows(4)) })
    call('nimbusMarkersAdd', { markers: [{ time: 3, name: 'mine', comment: 'not a client note', color: 4, kind: 'comment' }] })
    let ls = call('nimbusMarkersList').data
    assert.equal(ls.count, 5)
    const tagged = ls.markers.filter(m => /\[nimbus-note open\]/.test(m.comment))
    assert.equal(tagged.length, 4)
    const first = tagged[0]
    const done = call('nimbusMarkersEdit', { targets: [{ index: first.index, start: first.start }], set: { comment: first.comment.replace('open', 'done'), color: 0 } })
    assert.equal(done.data.verified, true, JSON.stringify(done))
    ls = call('nimbusMarkersList').data
    const d = ls.markers.filter(m => /\[nimbus-note done\]/.test(m.comment))
    assert.equal(d.length, 1)
    assert.equal(d[0].color, 0)
    const rm = call('nimbusMarkersEdit', { targets: d.map(m => ({ index: m.index, start: m.start })), remove: true })
    assert.equal(rm.data.removed, 1)
    assert.equal(list.length, 4)
    assert.ok(list.some(m => m.name === 'mine'))
}
console.log('editing_notes.cjs OK')
