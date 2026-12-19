// navplus (host/nimbus/navplus.jsx) against a fake Premiere: label scan, play/stop with read-back, timeline zoom.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
class Time { constructor() { this.seconds = 0 } get ticks() { return String(this.seconds * T) } }
const clip = (name, s, e, label) => ({ name, start: { seconds: s }, end: { seconds: e },
    projectItem: label === undefined ? undefined : { getColorLabel: () => label } })
const track = clips => ({ clips: coll(clips, 'numItems') })

// A fake world: a playhead that advances while "playing" (the fake $.sleep is the clock).
function build(opts = {}) {
    const st = { head: 4, playing: false, speed: 1, calls: [] }
    const player = {
        play(sp) { st.calls.push('play:' + sp); if (opts.playThrows) throw new Error('nope'); st.playing = sp !== 0; st.speed = sp },
        startPlayback() { st.calls.push('startPlayback'); st.playing = !st.playing; st.speed = 1 },
        stop() { st.calls.push('stop'); if (!opts.stopIgnored) st.playing = false }
    }
    if (opts.pause0Only) player.stop = () => { st.calls.push('stop'); throw new Error('no stop') }
    const qeSeq = { player }
    if (opts.zoomFit) qeSeq.zoomToFit = () => { st.calls.push('zoomToFit') }
    const seq = {
        name: 'Edit', sequenceID: opts.noId ? '' : 'S1', timebase: String(T / 25),
        getPlayerPosition: () => ({ seconds: st.head }), setPlayerPosition: x => { st.head = Number(x) / T },
        getInPointAsTime: () => ({ seconds: 2 }),
        videoTracks: coll([track([clip('A', 0, 5, 9), clip('B', 7, 10, 7), clip('T', 10, 12)])], 'numTracks'),
        audioTracks: coll([track([clip('A', 0, 5, 9)])], 'numTracks')
    }
    const menu = opts.menu || {}
    const ctx = {
        app: {
            project: { activeSequence: opts.noSeq ? null : seq }, enableQE() {},
            findMenuCommandId: opts.noMenuApi ? undefined : (n => menu[n] || 0),
            executeCommand: opts.noMenuApi ? undefined : (id => st.calls.push('cmd:' + id))
        },
        qe: { project: { getActiveSequence: () => (opts.noQE ? null : qeSeq) } },
        $: { sleep: ms => { if (st.playing) st.head = Math.max(0, st.head + st.speed * ms / 1000) } },
        Time
    }
    vm.runInNewContext(host(), ctx)
    return { ctx, st }
}
const call = (ctx, fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// ---- head
{
    const { ctx } = build()
    const r = call(ctx, 'nimbusNavplusHead')
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.playhead, 4); assert.equal(r.data.fps, 25); assert.equal(r.data.sequenceId, 'S1')
    assert.equal(call(build({ noId: true }).ctx, 'nimbusNavplusHead').data.sequenceId, 'Edit')   // falls back to the name
    assert.equal(call(build({ noSeq: true }).ctx, 'nimbusNavplusHead').success, false)
}

// ---- labels
{
    const { ctx } = build()
    const r = call(ctx, 'nimbusNavplusLabels', { label: 9 })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.deepEqual(r.data.clips.map(c => c.kind + ':' + c.name), ['video:A', 'audio:A'])
    assert.deepEqual(r.data.inUse, { 9: 2, 7: 1 })                 // the title with no project item is skipped
    assert.equal(r.data.playhead, 4)
    assert.equal(call(ctx, 'nimbusNavplusLabels', { label: -1 }).data.clips.length, 0)
    assert.equal(call(ctx, 'nimbusNavplusLabels', { label: 7 }).data.clips[0].start, 7)
}

// ---- play
{
    const { ctx, st } = build()
    const r = call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ fromSeconds: 1, speed: 1, inToOut: false }) })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.playing, true); assert.equal(r.data.verified, true)
    assert.equal(r.data.startedAt, 4); assert.equal(r.data.from, 1); assert.ok(r.data.now > 1)
    assert.equal(r.data.sequenceId, 'S1'); assert.equal(r.data.fps, 25)
    assert.ok(st.playing)
}
{
    const { ctx, st } = build()                                      // in to out starts at the in point
    const r = call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1, inToOut: true }) })
    assert.equal(r.data.from, 2)
}
{
    const { ctx } = build()                                          // reverse really goes backwards
    const r = call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: -1 }) })
    assert.equal(r.data.playing, true); assert.ok(r.data.now < r.data.from)
}
{
    const { ctx, st } = build({ playThrows: true })                 // play() fails, the toggle works at normal speed only
    const r = call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1 }) })
    assert.equal(r.data.method, 'player.startPlayback'); assert.equal(r.data.playing, true)
    assert.equal(call(build({ playThrows: true }).ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 2 }) }).success, false)
}
{
    const { ctx, st } = build()                                      // a playhead that does not move is not reported as playing
    ctx.$.sleep = () => {}
    const r = call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1 }) })
    assert.equal(r.data.playing, false); assert.equal(r.data.verified, false); assert.match(r.data.reason, /did not move/)
}
assert.equal(call(build({ noQE: true }).ctx, 'nimbusNavplusPlay', { specJson: '{}' }).success, false)
assert.equal(call(build({ noSeq: true }).ctx, 'nimbusNavplusPlay', { specJson: '{}' }).success, false)
assert.equal(call(build().ctx, 'nimbusNavplusPlay', { specJson: '{nope' }).success, false)

// ---- stop
{
    const { ctx, st } = build()
    call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1 }) })
    const r = call(ctx, 'nimbusNavplusStop')
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.wasPlaying, true); assert.equal(r.data.stopped, true); assert.equal(r.data.method, 'stop')
    assert.equal(st.playing, false)
}
{
    const { ctx, st } = build({ pause0Only: true })                  // stop() missing: falls back to play(0)
    call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1 }) })
    const r = call(ctx, 'nimbusNavplusStop')
    assert.equal(r.data.stopped, true); assert.equal(r.data.method, 'pause0')
}
{
    const { ctx } = build()                                          // not playing: nothing is called
    const r = call(ctx, 'nimbusNavplusStop')
    assert.equal(r.data.wasPlaying, false); assert.equal(r.data.stopped, true)
}
{
    const { ctx, st } = build({ stopIgnored: true })                 // stop ignored, play(0) honoured
    call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1 }) })
    const r = call(ctx, 'nimbusNavplusStop')
    assert.equal(r.data.stopped, true); assert.equal(r.data.method, 'pause0')
}
{
    const { ctx, st } = build()                                      // nothing stops it: reported honestly
    call(ctx, 'nimbusNavplusPlay', { specJson: JSON.stringify({ speed: 1 }) })
    st.calls.length = 0
    ctx.qe.project.getActiveSequence().player.stop = () => {}
    ctx.qe.project.getActiveSequence().player.play = () => {}
    ctx.qe.project.getActiveSequence().player.startPlayback = () => {}
    const r = call(ctx, 'nimbusNavplusStop')
    assert.equal(r.data.stopped, false); assert.equal(r.data.verified, false)
}

// ---- zoom
{
    const { ctx, st } = build({ zoomFit: true })
    const r = call(ctx, 'nimbusNavplusZoom', { mode: 'fit' })
    assert.equal(r.success, true); assert.equal(r.data.method, 'qe.zoomToFit'); assert.equal(r.data.verified, false)
    assert.deepEqual(st.calls, ['zoomToFit'])
}
{
    const { ctx, st } = build({ menu: { 'Zoom to Sequence': 77, 'Zoom In': 12 } })     // no QE method: menu command by name
    assert.equal(call(ctx, 'nimbusNavplusZoom', { mode: 'fit' }).data.method, 'menu:Zoom to Sequence')
    const r = call(ctx, 'nimbusNavplusZoom', { mode: 'in', times: 3 })
    assert.equal(r.data.times, 3)
    assert.deepEqual(st.calls, ['cmd:77', 'cmd:12', 'cmd:12', 'cmd:12'])
    assert.equal(call(ctx, 'nimbusNavplusZoom', { mode: 'in', times: 99 }).data.times, 8)
}
{
    const r = call(build().ctx, 'nimbusNavplusZoom', { mode: 'fit' })        // nothing available: an error that says what to press
    assert.equal(r.success, false); assert.match(r.error, /Press \\ in the timeline/)
    assert.equal(call(build({ noMenuApi: true }).ctx, 'nimbusNavplusZoom', { mode: 'out' }).success, false)
    assert.equal(call(build().ctx, 'nimbusNavplusZoom', { mode: 'sideways' }).success, false)
}
console.log('Passed: navplus jsx (head, labels, play, stop, zoom)')
