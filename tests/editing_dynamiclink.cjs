// host/nimbus/dynamiclink.jsx against a fake Premiere project tree (nested bins, decoys, names with quotes/newlines).
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
class Time { constructor() { this.seconds = 0 } get ticks() { return String(this.seconds * 254016000000) } }
const ProjectItemType = { CLIP: 1, BIN: 2, ROOT: 3, FILE: 4 }
let nid = 0
const item = (name, mediaPath) => ({ name, type: ProjectItemType.CLIP, nodeId: 'n' + (++nid), refreshed: 0,
    getMediaPath() { if (mediaPath === null) throw new Error('no path'); return mediaPath }, refreshMedia() { this.refreshed++ },
    isOffline() { return false } })
const bin = (name, kids) => ({ name, type: ProjectItemType.BIN, children: coll(kids, 'numItems'), createBin(n) { const b = bin(n, []); kids.push(b); return b } })

function build(opts = {}) {
    const deepAep = item('Deep "Comp"\nline', 'C:\\Edit\\deep\\title.AEP')
    const nested = bin('AE', [deepAep, item('decoy bak', 'C:\\Edit\\title.aep.bak'), item('decoy aeps', 'C:\\Edit\\x.aeps')])
    const top = item('Top Comp', '/media/top.aepx')
    const root = bin('Root', [item('clip', '/media/a.mp4'), bin('Footage', [nested, item('Bin Title', null)]), top, item('slashed', '/media/.aep')])
    root.type = ProjectItemType.ROOT
    const clips = [
        { name: 'A', start: { seconds: 0 }, end: { seconds: 20 }, inPoint: { seconds: 1 }, outPoint: { seconds: 21 }, projectItem: item('A', '/m/a.mp4'), isSelected: () => false },
        { name: "B'\"q\n", start: { seconds: 20 }, end: { seconds: 30 }, inPoint: { seconds: 0 }, outPoint: { seconds: 10 }, projectItem: item('B', 'D:\\m\\b.mp4'), isSelected: () => !!opts.selectB },
        { name: 'Nested', start: { seconds: 30 }, end: { seconds: 40 }, inPoint: { seconds: 0 }, outPoint: { seconds: 10 }, projectItem: item('N', null), isSelected: () => !!opts.selectB },
    ]
    const vt = (cs, locked) => ({ isLocked: () => !!locked, clips: coll(cs, 'numItems') })
    const tracks = [vt(clips), vt([]), vt([])]
    const placed = []
    const seq = {
        name: 'Seq 1', timebase: String(254016000000 / 25), getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080 }),
        videoTracks: coll(tracks, 'numTracks'), audioTracks: coll([], 'numTracks'),
        getPlayerPosition: () => ({ seconds: opts.playhead === undefined ? 25 : opts.playhead }),
        overwriteClip(it, t, v) { placed.push({ it, t: t.seconds, v }); tracks[v].clips.push({ name: it.name, start: { seconds: t.seconds }, end: { seconds: t.seconds + 4 }, projectItem: it }) },
    }
    const imports = []
    const project = {
        path: 'C:\\Edit\\p.prproj', rootItem: root, activeSequence: seq,
        importFiles(paths, a, b, c) { imports.push(paths); const f = item(paths[0].split(/[\\/]/).pop(), paths[0]); f.getOutPoint = () => ({ seconds: 4 }); f.getInPoint = () => ({ seconds: 0 }); b.children.push(f) ; return true },
    }
    if (!opts.noImportComps) project.importAEComps = function (p, names, b) { project._ae = { p, names, b }; for (const n of names) b.children.push(item(n, p)); return true }
    if (!opts.noImportAll) project.importAllAEComps = function (p, b) { project._all = { p, b }; b.children.push(item('C1', p), item('C2', p)); return true }
    const files = new Set(opts.files || ['C:\\Edit\\pro.aep', '/m/t.aep', '/m/r.mov'])
    function File(p) { this.fsName = p; this.exists = files.has(p) }
    const qe = { project: { getActiveSequence: () => ({ addTracks(n) { for (let i = 0; i < n; i++) tracks.push(vt([])) } }) } }
    const ctx = { app: { project, enableQE() {} }, Time, ProjectItemType, File, qe }
    vm.runInNewContext(host(), ctx)
    return { ctx, project, root, deepAep, top, tracks, placed, imports, seq }
}
const call = (ctx, fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args)))

// sendToAfterEffects never fakes success and builds no BridgeTalk
{
    const { ctx } = build()
    ctx.BridgeTalk = function () { throw new Error('BridgeTalk must not be used') }
    const r = call(ctx, 'sendToAfterEffects', { projectItemIndex: 0 })
    assert.equal(r.success, false); assert.match(r.error, /nimbusAeHandoff/)
}

// status walks every bin, matches the extension exactly, and survives odd names
{
    const { ctx } = build()
    const r = call(ctx, 'getDynamicLinkStatus', {})
    assert.equal(r.success, true, JSON.stringify(r))
    const names = r.data.linkedItems.map(i => i.name).sort()
    assert.deepEqual(names, ['Deep "Comp"\nline', 'Top Comp'].sort())
    assert.equal(r.data.dynamicLinkCount, 2)
    assert.equal(r.data.status, 'active')
    assert.ok(r.data.scanned >= 7)
    assert.equal(typeof r.data.scanMs, 'number')
    const deep = r.data.linkedItems.find(i => i.name.startsWith('Deep'))
    assert.equal(deep.bin, 'Footage/AE')
}

// refresh all: nested items refreshed, decoys never touched
{
    const { ctx, deepAep, top, root } = build()
    const r = call(ctx, 'refreshAllDynamicLinks', {})
    assert.equal(r.success, true); assert.equal(r.data.refreshedCount, 2); assert.equal(r.data.linked, 2)
    assert.equal(deepAep.refreshed, 1); assert.equal(top.refreshed, 1)
    assert.equal(root.children[0].refreshed, 0)
}
// refresh one by the index status reports; refuses a non-AE item
{
    const { ctx, deepAep } = build()
    const st = call(ctx, 'getDynamicLinkStatus', {})
    const idx = st.data.linkedItems.find(i => i.name.startsWith('Deep')).index
    assert.equal(call(ctx, 'refreshAEComp', { projectItemIndex: idx }).success, true)
    assert.equal(deepAep.refreshed, 1)
    const bad = call(ctx, 'refreshAEComp', { projectItemIndex: 0 })
    assert.equal(bad.success, false); assert.match(bad.error, /not an After Effects link/)
    assert.equal(call(ctx, 'refreshAEComp', { projectItemIndex: 999 }).success, false)
}
// no links at all
{
    const { ctx, root } = build()
    root.children.length = 0
    const r = call(ctx, 'getDynamicLinkStatus', {})
    assert.equal(r.data.status, 'no_dynamic_links')
}

// importAEComp: comp name honoured (as data), bin created, read back
{
    const { ctx, project, root } = build()
    const name = 'Lower "Third"\n\'x\''
    const r = call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep', compName: name, targetBin: 'AE Comps' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(JSON.stringify(project._ae.names), JSON.stringify([name]))
    assert.equal(project._ae.b.name, 'AE Comps')
    assert.equal(r.data.verified, true); assert.equal(JSON.stringify(r.data.newItems), JSON.stringify([name]))
}
// importAEComp errors: missing compName, wrong ext, missing file, API absent
{
    const { ctx } = build()
    assert.match(call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep', compName: '' }).error, /compName is required/)
    assert.match(call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep.bak', compName: 'x' }).error, /\.aep or \.aepx/)
    assert.match(call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\none.aep', compName: 'x' }).error, /missing/)
    const b = build({ noImportComps: true })
    const r = call(b.ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep', compName: 'x' })
    assert.equal(r.success, false); assert.match(r.error, /no importAEComps/)
}
// importAEComp returns false: error, not a fake success
{
    const { ctx, project } = build()
    project.importAEComps = () => false
    const r = call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep', compName: 'Nope' })
    assert.equal(r.success, false); assert.match(r.error, /did not import/)
}
// importAllAEComps: all (native call) and a named list
{
    const { ctx, project } = build()
    const r = call(ctx, 'importAllAEComps', { aepPath: 'C:\\Edit\\pro.aep', targetBin: '' })
    assert.equal(r.success, true); assert.equal(r.data.imported, 2); assert.equal(project._all.b.name, 'Root')
    const r2 = call(ctx, 'importAllAEComps', { aepPath: 'C:\\Edit\\pro.aep', compNamesJson: JSON.stringify(['a"b', 'c']) })
    assert.equal(JSON.stringify(project._ae.names), JSON.stringify(['a"b', 'c']))
    const none = build({ noImportAll: true })
    assert.match(call(none.ctx, 'importAllAEComps', { aepPath: 'C:\\Edit\\pro.aep' }).error, /no importAllAEComps/)
}

// capability probe reports typeof strings
{
    const { ctx } = build()
    const r = call(ctx, 'nimbusDlCaps', {})
    assert.equal(r.data.importAEComps, 'function'); assert.equal(r.data.importAllAEComps, 'function'); assert.equal(r.data.refreshMedia, 'function')
    const b = build({ noImportComps: true, noImportAll: true })
    const r2 = call(b.ctx, 'nimbusDlCaps', {})
    assert.equal(r2.data.importAEComps, 'absent')
}

// nimbusAeHandoff: selected, playhead fallback, explicit, skipped media, errors
{
    const { ctx } = build({ selectB: true })
    const r = call(ctx, 'nimbusAeHandoff', { selectionJson: JSON.stringify({ scope: 'auto' }) })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.source, 'selected')
    assert.equal(r.data.clips.length, 1); assert.deepEqual(r.data.skipped, ['Nested'])
    const c = r.data.clips[0]
    assert.equal(c.name, "B'\"q\n"); assert.equal(c.mediaPath, 'D:\\m\\b.mp4')
    assert.equal(c.start, 20); assert.equal(c.end, 30); assert.equal(c.inPoint, 0); assert.equal(c.outPoint, 10)
    assert.equal(c.track, 0); assert.equal(c.trackType, 'video')
    assert.deepEqual(r.data.sequence, { name: 'Seq 1', fps: 25, width: 1920, height: 1080 })
    assert.equal(r.data.premiereProject, 'C:\\Edit\\p.prproj')
}
{
    const { ctx } = build()   // nothing selected, playhead at 25 over clip B
    const r = call(ctx, 'nimbusAeHandoff', { selectionJson: '{}' })
    assert.equal(r.data.source, 'playhead'); assert.equal(r.data.clips[0].start, 20)
    assert.match(call(ctx, 'nimbusAeHandoff', { selectionJson: JSON.stringify({ scope: 'selected' }) }).error, /Select a clip/)
    assert.equal(call(ctx, 'nimbusAeHandoff', { selectionJson: JSON.stringify({ scope: 'all' }) }).data.clips.length, 2)
    assert.equal(call(ctx, 'nimbusAeHandoff', { selectionJson: JSON.stringify({ clips: [{ track: 0, index: 0 }] }) }).data.clips[0].name, 'A')
    assert.match(call(ctx, 'nimbusAeHandoff', { selectionJson: JSON.stringify({ clips: [{ track: 9, index: 0 }] }) }).error, /out of range/)
    assert.match(call(ctx, 'nimbusAeHandoff', { selectionJson: 'nope' }).error, /Invalid selection/)
}

// nimbusAePlace: first free track above, locked skipped, new track added, read back, imported once
{
    const { ctx, tracks, placed, imports } = build()
    tracks[1].isLocked = () => true
    const r = call(ctx, 'nimbusAePlace', { path: '/m/r.mov', bin: 'After Effects Renders', placeAt: 25, track: -1, seconds: 4, label: 'Lower Third' })
    assert.equal(r.success, true, JSON.stringify(r))
    assert.equal(r.data.trackIndex, 2)        // V1 busy at 25, V2 locked, V3 free
    assert.equal(r.data.verified, true); assert.equal(r.data.imported, true)
    assert.equal(r.data.name, 'Lower Third')
    assert.equal(placed[0].v, 2); assert.equal(imports.length, 1)
    // same file again: not imported twice; V3 now busy at 25 so a new V4 is added
    const r2 = call(ctx, 'nimbusAePlace', { path: '/m/r.mov', bin: 'After Effects Renders', placeAt: 25, track: -1, seconds: 4, label: 'x' })
    assert.equal(r2.success, true, JSON.stringify(r2)); assert.equal(r2.data.imported, false)
    assert.equal(r2.data.trackIndex, 3); assert.equal(r2.data.addedTracks, 1); assert.equal(imports.length, 1)
}
{
    const { ctx } = build()
    const r = call(ctx, 'nimbusAePlace', { path: '/m/r.mov', placeAt: 5, track: 0, seconds: 0, label: '' })
    assert.equal(r.data.trackIndex, 1)        // above the given source track
    assert.equal(call(ctx, 'nimbusAePlace', { path: '/m/none.mov', placeAt: 5, track: -1, seconds: 1 }).success, false)
    assert.equal(call(ctx, 'nimbusAePlace', { path: '/m/r.mov', placeAt: -1, track: -1, seconds: 1 }).success, false)
}
// auto track goes above the HIGHEST clip under placeAt, not into a free gap below it
{
    const { ctx, tracks } = build()
    tracks[2].clips.push({ name: 'hi', start: { seconds: 24 }, end: { seconds: 30 }, projectItem: item('hi', '/m/h.mp4') })
    const r = call(ctx, 'nimbusAePlace', { path: '/m/r.mov', placeAt: 25, track: -1, seconds: 4, label: '' })
    assert.equal(r.data.trackIndex, 3, JSON.stringify(r.data))   // V1 and V3 busy, V2 free but under V3
}
// undoSteps counts the bin it created, and a bin that already exists adds nothing
{
    const { ctx } = build()
    const a = call(ctx, 'nimbusAePlace', { path: '/m/r.mov', placeAt: 5, track: 0, seconds: 1, label: '' })
    assert.equal(a.data.undoSteps, 3)   // bin + import + overwrite
    const b = call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep', compName: 'X', targetBin: 'New Bin' })
    assert.equal(b.data.undoSteps, 2)
    const c = call(ctx, 'importAEComp', { aepPath: 'C:\\Edit\\pro.aep', compName: 'Y', targetBin: 'New Bin' })
    assert.equal(c.data.undoSteps, 1)
}
console.log('editing_dynamiclink ok')
