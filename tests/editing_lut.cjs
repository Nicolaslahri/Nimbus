// _nimbusLutSet / lumetriApplyLUT / lumetriRemoveLUT (host/nimbus/lut.jsx) against a fake Lumetri component that behaves
// like the documented one: each slot is a hidden path property plus a dropdown that only takes a menu index.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })

// kind 'menu': integers only (a string write is silently ignored, which is what Premiere does); 'path': strings only.
function prop(name, kind, value, opts = {}) {
    return { displayName: name, kind, value, writes: [], stubborn: !!opts.stubborn, throws: !!opts.throws, strMenu: !!opts.strMenu,
        getValue() { return this.value },
        setValue(v) {
            this.writes.push(v)
            if (this.throws) throw new Error('locked')
            if (this.stubborn) return
            if (kind === 'menu' && typeof v !== 'number') return
            if (kind === 'path' && typeof v !== 'string') return
            this.value = v
        } }
}
function lumetri(o = {}) {
    const ps = [
        prop('Basic Correction', 'hdr', 0), prop('', 'toggle', 0), prop('', 'path', o.inPath ?? '', { stubborn: o.pathStubborn, throws: o.pathThrows }),
        prop('', 'filler', 0), prop('Input LUT', 'menu', o.inMenu ?? 0, { stubborn: o.menuStubborn }),
        prop('Temperature', 'num', 0), prop('Tint', 'num', 0),
        prop('Creative', 'hdr', 0), prop('', 'toggle', 0), prop('', 'path', o.noLookPath ? undefined : (o.lookPath ?? '')), prop('', 'filler', 0),
        prop('Look', 'menu', o.lookMenu ?? 0),
        prop('Temperature', 'num', 99)]
    if (o.badLayout) ps[2].value = 5
    return { displayName: 'Lumetri Color', matchName: 'AE.ADBE Lumetri', properties: coll(ps, 'numItems'), ps }
}
function clip(name, s, e, comps) { return { name, start: t(s), end: t(e), components: coll(comps, 'numItems'), comps } }
function world(osName) {
    const a = clip('A', 0, 5, [{ displayName: 'Motion' }, lumetri()])
    const b = clip('B', 5, 9, [{ displayName: 'Motion' }])
    const c = clip('C', 9, 12, [{ displayName: 'Motion' }, lumetri({ pathStubborn: true, menuStubborn: true })])
    const d = clip('D', 12, 14, [{ displayName: 'Motion' }, lumetri({ pathThrows: true })])
    const e = clip('E', 14, 16, [{ displayName: 'Motion' }, lumetri({ badLayout: true })])
    const clips = [a, b, c, d, e]
    const qeAdds = []
    const qe = { project: { getActiveSequence: () => ({ getVideoTrackAt: () => ({ numItems: clips.length,
            getItemAt: i => ({ start: { secs: clips[i].start.seconds }, addVideoEffect: () => { qeAdds.push(clips[i].name); clips[i].comps.push(lumetri()) } }) }) }),
        getVideoEffectByName: n => n === 'Lumetri Color' ? { name: n } : null } }
    const seq = { name: 'S', videoTracks: coll([{ clips: coll(clips, 'numItems'), name: 'V1' }], 'numTracks'), audioTracks: coll([], 'numTracks') }
    const missing = []
    const ctx = { app: { project: { activeSequence: seq }, enableQE() {} }, qe, Time: function () { this.seconds = 0 },
        File: function (p) { this.exists = !/missing/.test(p); missing.push(p) }, $: { os: osName || 'Linux' } }
    vm.runInNewContext(host(), ctx)
    return { ctx, clips, a, b, c, d, e, qeAdds, files: missing }
}
const run = (w, code) => vm.runInContext(code, vm.createContext(w.ctx))
const lutSet = (w, i, slot, p) => { w.ctx.__c = w.clips[i]; w.ctx.__s = slot; w.ctx.__p = p; return run(w, '_nimbusLutSet(__c, __s, __p)') }
const call = (w, fn, args) => JSON.parse(w.ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// ---- the OLD way (path string straight into the dropdown) does nothing on this Lumetri; the new recipe works
{
    const w = world()
    const lum = w.a.comps[1]
    lum.ps[4].setValue('/luts/Warm.cube', true)                       // what premiere.jsx lumetriApplyLUT used to do
    assert.equal(lum.ps[4].value, 0, 'dropdown ignores a path string')
    assert.equal(lum.ps[2].value, '')
    const r = lutSet(w, 0, 'input', '/luts/Warm.cube')
    assert.equal(r.ok, true, JSON.stringify(r))
    assert.equal(r.verified, true)
    assert.equal(r.slot, 'input')
    assert.equal(r.shows, 'Warm.cube')
    assert.equal(r.lookup, 'name+relative')
    assert.equal(lum.ps[4].value, 1)
    assert.equal(lum.ps[2].value, '/luts/Warm.cube/')                  // trailing separator, per colormatch recipe
    assert.equal(lum.ps[1].value, 1)                                   // Basic Correction toggle enabled
    // order: path first, then dropdown
    assert.equal(lum.ps[2].writes.length, 1)
    assert.deepEqual(lum.ps[4].writes, ['/luts/Warm.cube', 1])         // the old-way write above, then the index
}
// ---- the old inherited function body, run against this fake, fails to select anything (proves the fake models the bug)
{
    const w = world()
    const lum = w.a.comps[1]
    const old = lum.properties
    for (let i = 0; i < old.numItems; i++) if (old[i].displayName === 'Input LUT') old[i].setValue('/luts/Warm.cube', true)
    assert.equal(lum.ps[4].value, 0)
}
// ---- look slot is separate and does not touch the input slot
{
    const w = world()
    let r = lutSet(w, 0, 'input', '/luts/A.cube')
    r = lutSet(w, 0, 'look', '/luts/Sky Look.cube')
    assert.equal(r.verified, true, JSON.stringify(r))
    assert.equal(r.slot, 'look')
    assert.equal(r.shows, 'Sky Look.cube')
    const lum = w.a.comps[1]
    assert.equal(lum.ps[11].value, 1)
    assert.equal(lum.ps[9].value, '/luts/Sky Look.cube/')
    assert.equal(lum.ps[2].value, '/luts/A.cube/')
    assert.equal(lum.ps[12].value, 99)                                  // Secondary Temperature untouched
    assert.equal(lum.ps[5].value, 0)
}
// ---- .look and .3dl are accepted, other extensions and missing files are refused before anything is written
{
    const w = world()
    assert.equal(lutSet(w, 0, 'look', '/luts/x.look').verified, true)
    assert.equal(lutSet(w, 0, 'input', '/luts/x.3dl').verified, true)
    for (const [p, re] of [['/luts/x.png', /not a LUT file/], ['/luts/x', /not a LUT file/], ['/luts/missing.cube', /not found/], ['', /required/]]) {
        const w2 = world()
        const r = lutSet(w2, 0, 'input', p)
        assert.equal(r.ok, false, p)
        assert.equal(r.verified, false)
        assert.match(r.error, re)
        assert.equal(w2.a.comps[1].ps[2].writes.length, 0, 'nothing written for ' + p)
    }
}
// ---- Windows: backslashes, trailing separator, spaces and non-ASCII
{
    const w = world('Windows 11')
    const p = 'C:/Users/Zoë Ñandú/My LUTs/Café Look 日本.cube'
    const r = lutSet(w, 0, 'input', p)
    assert.equal(r.verified, true, JSON.stringify(r))
    assert.equal(w.a.comps[1].ps[2].value, 'C:\\Users\\Zoë Ñandú\\My LUTs\\Café Look 日本.cube\\')
    assert.equal(r.shows, 'Café Look 日本.cube')
    assert.ok(w.files.includes('C:\\Users\\Zoë Ñandú\\My LUTs\\Café Look 日本.cube'))
    const r2 = lutSet(w, 0, 'input', 'C:\\Users\\Zoë Ñandú\\My LUTs\\Café Look 日本.cube\\')   // trailing separator in is fine
    assert.equal(r2.verified, true)
}
// ---- a Lumetri that takes the write but shows something else is "unverified", not success
{
    const w = world()
    const r = lutSet(w, 2, 'input', '/luts/x.cube')                    // clip C ignores every write
    assert.equal(r.ok, true)
    assert.equal(r.verified, false)
    assert.match(r.error, /^unverified/)
    assert.equal(r.shows, '')
}
// ---- a write that throws is a failure with the reason
{
    const w = world()
    const r = lutSet(w, 3, 'input', '/luts/x.cube')
    assert.equal(r.ok, false)
    assert.equal(r.verified, false)
    assert.match(r.error, /Could not set the LUT path: .*locked/)
}
// ---- an unexpected layout refuses to write blindly
{
    const w = world()
    const r = lutSet(w, 4, 'input', '/luts/x.cube')
    assert.equal(r.ok, false)
    assert.match(r.error, /path property is not where/)
    assert.equal(w.e.comps[1].ps[4].writes.length, 0)
}
// ---- a clip with no Lumetri gets one through QE first
{
    const w = world()
    const r = lutSet(w, 1, 'input', '/luts/x.cube')
    assert.equal(r.verified, true, JSON.stringify(r))
    assert.equal(r.added, true)
    assert.deepEqual(w.qeAdds, ['B'])
}
// ---- offset lookup (dropdown reports text instead of a number) is the last resort and is recorded
{
    const w = world()
    w.a.comps[1].ps[4].value = ''                                      // a build that reports the menu as text
    w.a.comps[1].ps[4].setValue = function (v) { this.value = v }
    const r = lutSet(w, 0, 'input', '/luts/x.cube')
    assert.equal(r.lookup, 'offset')
    assert.equal(r.verified, true, JSON.stringify(r))
}
// ---- lumetriApplyLUT (same name and params as premiere.jsx) rides on it
{
    const w = world()
    let r = call(w, 'lumetriApplyLUT', { trackIndex: 0, clipIndex: 0, lutPath: '/luts/Moody.cube' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.verified, true)
    assert.equal(r.data.shows, 'Moody.cube')
    assert.equal(r.data.trackIndex, 0)
    assert.equal(r.data.lutPath, '/luts/Moody.cube')
    assert.equal(w.a.comps[1].ps[4].value, 1)
    r = call(w, 'lumetriApplyLUT', { trackIndex: 0, clipIndex: 0, lutPath: '/luts/missing.cube' })
    assert.equal(r.success, false)
    assert.match(r.error, /not found/)
    r = call(w, 'lumetriApplyLUT', { trackIndex: 0, clipIndex: 2, lutPath: '/luts/x.cube' })   // silently ignored by Premiere
    assert.equal(r.success, false)
    assert.match(r.error, /unverified/)
    r = call(w, 'lumetriApplyLUT', { trackIndex: 3, clipIndex: 0, lutPath: '/luts/x.cube' })
    assert.equal(r.success, false)
    r = call(w, 'lumetriRemoveLUT', { trackIndex: 0, clipIndex: 0 })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(w.a.comps[1].ps[4].value, 0)
    assert.equal(w.a.comps[1].ps[2].value, '')
}
// ---- probe says which lookup hit
{
    const w = world()
    const r = call(w, 'nimbusLutProbe', { trackIndex: 0, clipIndex: 0 })
    assert.equal(r.success, true)
    assert.equal(r.data.slots.input.lookup, 'name+relative')
    assert.equal(r.data.slots.look.ok, true)
    assert.equal(call(w, 'nimbusLutProbe', { trackIndex: 0, clipIndex: 1 }).data.hasLumetri, false)
}
{
    const w = world()
    lutSet(w, 0, 'look', '/luts/L.cube')
    lutSet(w, 0, 'input', '/luts/I.cube')
    const r = call(w, 'nimbusLutClearSlot', { trackIndex: 0, clipIndex: 0, slot: 'look' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(w.a.comps[1].ps[11].value, 0)
    assert.equal(w.a.comps[1].ps[4].value, 1)                          // the input slot stays
}
// ---- Look with no readable path property (research: Look may be a dropdown only): refuse, never write a guessed control
{
    const w = world()
    w.a.comps[1] = lumetri({ noLookPath: true })
    const r = lutSet(w, 0, 'look', '/luts/L.cube')
    assert.equal(r.ok, false, JSON.stringify(r))
    assert.match(r.error, /no readable path property/)
    for (const p of w.a.comps[1].ps) assert.equal(p.writes.length, 0, 'wrote to ' + p.displayName)
    assert.equal(lutSet(w, 0, 'input', '/luts/I.cube').verified, true)   // the input slot is unaffected
}
// ---- dropdown write that throws puts the previous path back
{
    const w = world()
    const lum = w.a.comps[1]
    lum.ps[2].value = '/old/Prev.cube/'
    lum.ps[4].setValue = function () { throw new Error('nope') }
    const r = lutSet(w, 0, 'input', '/luts/x.cube')
    assert.equal(r.ok, false)
    assert.match(r.error, /Could not select the custom Input LUT/)
    assert.equal(lum.ps[2].value, '/old/Prev.cube/')
}
console.log('lut.jsx ok')
