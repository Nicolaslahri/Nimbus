// markers.jsx (nimbusMarkersList/Add/Edit) against a fake Premiere marker collection.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(Math.round(s * T)) })

// A marker object like Premiere's: start/end are Time-like, colour via colorIndex or setColorByIndex, kind via setTypeAs*.
function makeSeq({ colorProp = true, typeMethods = true } = {}) {
    const list = []
    const seq = { name: 'Edit', sequenceID: 'S1', timebase: String(T / 25), markers: null }
    const wrap = m => m
    seq.markers = {
        getFirstMarker: () => list[0] || null,
        getNextMarker: m => list[list.indexOf(m) + 1] || null,
        createMarker: sec => {
            const m = { _start: sec, _end: sec, name: '', comments: '', _color: 0, _type: 'Comment' }
            Object.defineProperty(m, 'start', { get: () => t(m._start), enumerable: true })
            Object.defineProperty(m, 'end', { get: () => t(m._end), set: v => { m._end = Number(v.seconds) }, enumerable: true })
            Object.defineProperty(m, 'type', { get: () => m._type, enumerable: true })
            if (colorProp) Object.defineProperty(m, 'colorIndex', { get: () => m._color, set: v => { m._color = v }, enumerable: true })
            else m.setColorByIndex = v => { m._color = v }; if (!colorProp) m.getColorByIndex = () => m._color
            if (typeMethods) {
                m.setTypeAsChapter = () => { m._type = 'Chapter' }
                m.setTypeAsComment = () => { m._type = 'Comment' }
                m.setTypeAsWebLink = () => { m._type = 'WebLink' }
            }
            list.push(wrap(m)); list.sort((a, b) => a._start - b._start)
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

{
    const { call, list } = load()
    const add = call('nimbusMarkersAdd', { markers: [
        { time: 10, name: 'Fix audio', comment: 'pop at 10s', color: 1, kind: 'comment' },
        { time: 2.4, name: 'Intro', color: 6, kind: 'chapter' },
        { time: 30, duration: 5, name: 'Range', color: 4, kind: 'comment' }] })
    assert.equal(add.success, true, JSON.stringify(add))
    assert.equal(add.data.verified, true, JSON.stringify(add.data))
    assert.equal(add.data.created, 3)
    assert.equal(add.data.after, 3)
    assert.equal(add.data.results[1].type, 'chapter')
    assert.equal(add.data.results[2].duration, 5)

    const ls = call('nimbusMarkersList')
    assert.equal(ls.success, true, JSON.stringify(ls))
    assert.deepEqual(ls.data.markers.map(m => m.name), ['Intro', 'Fix audio', 'Range'])   // in time order
    assert.equal(ls.data.markers[0].type, 'chapter')
    assert.equal(ls.data.markers[1].color, 1)
    assert.equal(ls.data.fps, 25)

    // rename + recolour + kind, checked by start time
    const ed = call('nimbusMarkersEdit', { targets: [{ index: 1, start: 10 }], set: { name: 'Fixed', color: 3, kind: 'chapter' } })
    assert.equal(ed.data.verified, true, JSON.stringify(ed.data))
    assert.equal(list[1].name, 'Fixed'); assert.equal(list[1]._color, 3); assert.equal(list[1]._type, 'Chapter')

    // stale target is refused and nothing changes
    const stale = call('nimbusMarkersEdit', { targets: [{ index: 1, start: 99 }], set: { name: 'nope' } })
    assert.equal(stale.data.verified, false)
    assert.match(stale.data.results[0].error, /moved/)
    assert.equal(list[1].name, 'Fixed')
    const gone = call('nimbusMarkersEdit', { targets: [{ index: 9, start: 1 }], remove: true })
    assert.equal(gone.data.verified, false)
    assert.equal(list.length, 3)

    // delete two
    const del = call('nimbusMarkersEdit', { targets: [{ index: 0, start: 2.4 }, { index: 2, start: 30 }], remove: true })
    assert.equal(del.data.verified, true, JSON.stringify(del.data))
    assert.equal(del.data.removed, 2)
    assert.deepEqual(list.map(m => m.name), ['Fixed'])
}

{   // validation: bad colour / time are reported per marker, good ones still land, verified is false
    const { call, list } = load()
    const r = call('nimbusMarkersAdd', { markers: [{ time: 1, color: 9 }, { time: -1 }, { time: 5, name: 'ok' }] })
    assert.equal(r.data.verified, false)
    assert.equal(r.data.results[0].ok, false)
    assert.equal(r.data.results[1].ok, false)
    assert.equal(r.data.results[2].ok, true)
    assert.equal(list.length, 1)
    assert.equal(call('nimbusMarkersAdd', { markers: [] }).success, false)
}

{   // older Premiere: no colorIndex property (method instead) and no type setters -> kindOk false, marker still added
    const { call, list } = load({ colorProp: false, typeMethods: false })
    const r = call('nimbusMarkersAdd', { markers: [{ time: 4, name: 'Ch', color: 2, kind: 'chapter' }] })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.results[0].kindOk, false)
    assert.equal(r.data.results[0].colorOk, true)
    assert.equal(list[0]._color, 2)
    assert.equal(r.data.verified, true)
}

{   // no sequence
    const { call, ctx } = load()
    ctx.app.project.activeSequence = null
    assert.equal(call('nimbusMarkersList').success, false)
    assert.equal(call('nimbusMarkersAdd', { markers: [{ time: 1 }] }).success, false)
    assert.equal(call('nimbusMarkersEdit', { targets: [{ index: 0, start: 0 }], remove: true }).success, false)
}
console.log('Passed: markers (list, add, edit, delete, old-Premiere fallbacks)')
