// Export skill host functions (host/nimbus/export.jsx) against a fake Premiere, File and Folder.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000

// A tiny file system: path -> {size} for files, path -> null for folders.
const fsys = { 'C:/PP/MediaIO/systempresets': null, 'C:/PP/MediaIO/systempresets/H264': null, 'C:/Users/me/Presets': null }
fsys['C:/PP/MediaIO/systempresets/H264/YouTube%201080p%20Full%20HD.epr'] = { size: 10 }
fsys['C:/PP/MediaIO/systempresets/H264/Match Source - High bitrate.epr'] = { size: 10 }
fsys['C:/Users/me/Presets/youtube_1080.epr'] = { size: 10 }
const norm = p => String(p).replace(/\\/g, '/').replace(/\/[^/]+\/\.\./g, '')
class Folder {
    constructor(p) { this.path = norm(p) }
    get exists() { return this.path in fsys && fsys[this.path] === null }
    get name() { return this.path.split('/').pop() }
    get fsName() { return this.path }
    create() { fsys[this.path] = null; return true }
    getFiles(filter) {
        const kids = Object.keys(fsys).filter(k => k.startsWith(this.path + '/') && !k.slice(this.path.length + 1).includes('/'))
        const objs = kids.map(k => fsys[k] === null ? new Folder(k) : new File(k))
        if (typeof filter === 'function') return objs.filter(filter)
        return objs.filter(o => o instanceof File && o.name.endsWith('.epr'))
    }
}
class File {
    constructor(p) { this.path = norm(p) }
    get exists() { return this.path in fsys && fsys[this.path] !== null }
    get length() { return this.exists ? fsys[this.path].size : 0 }
    get name() { const n = this.path.split('/').pop(); return n.includes('%') ? n : n }
    get fsName() { return this.path }
    get parent() { return new Folder(this.path.split('/').slice(0, -1).join('/')) }
}
class Time { constructor() { this.seconds = 0 } get ticks() { return String(Math.round(this.seconds * T)) } }

const clip = (name, offline) => ({ name, start: { seconds: 0 }, end: { seconds: 5 }, inPoint: { seconds: 0 }, outPoint: { seconds: 5 },
    projectItem: { nodeId: 'n-' + name, isOffline: () => offline, getMediaPath: () => 'D:/' + name + '.mov' } })
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const tracks = lists => coll(lists.map(c => ({ clips: coll(c, 'numItems') })), 'numTracks')
let head = { seconds: 7, ticks: String(7 * T) }
let directCalls = [], ameCalls = [], frameCalls = []
let directMode = 'ok'
const seq = {
    name: 'Edit', sequenceID: 'S1',
    videoTracks: tracks([[clip('A', false), clip('B', true)]]), audioTracks: tracks([[clip('A', false), clip('B', true)]]),
    getPlayerPosition: () => head, setPlayerPosition: t => { head = { seconds: Number(t) / T, ticks: String(t) } },
    exportAsMediaDirect(out, preset, area) {
        directCalls.push([out, preset, area])
        if (directMode === 'throw') throw new Error('codec missing')
        if (directMode === 'ok') fsys[norm(out)] = { size: 5000 }
        return 'ok'
    },
    exportFramePNG(pos, out) { frameCalls.push(['png', pos.seconds, out]); fsys[norm(out)] = { size: 900 } },
    exportFrameJPEG: undefined
}
const encoder = {
    launchEncoder: () => 0,
    encodeSequence(s, out, preset, area, rm) { ameCalls.push([out, preset, area, rm]); return ' JOB-7 ' },
    startBatch: () => 0
}
const ctx = { app: { project: { activeSequence: seq }, encoder, version: '25.1', path: { fsName: 'C:/PP' } }, File, Folder, Time, $: { os: 'Windows 11' },
    Folder_userData: null, decodeURIComponent }
ctx.Folder.userData = { fsName: 'C:/Users/me/AppData' }
ctx.Folder.myDocuments = { fsName: 'C:/Users/me/Documents' }
vm.runInNewContext(host(), ctx)
const call = (fn, args) => JSON.parse(ctx.mcpDispatch(fn, JSON.stringify(args || {})))

// ---- prepare: presets from system and user folders, offline media listed once, capabilities
let r = call('nimbusExportPrepare', { extraDirsJson: JSON.stringify(['C:/Users/me/Presets']), wantPresets: true })
assert.equal(r.success, true, JSON.stringify(r))
const names = r.data.presets.map(p => p.name)
assert.ok(names.includes('YouTube 1080p Full HD'), names.join('|'))
assert.ok(names.includes('Match Source - High bitrate'))
assert.ok(names.includes('youtube_1080'))
assert.equal(r.data.presets.filter(p => p.name === 'youtube_1080')[0].path, 'C:/Users/me/Presets/youtube_1080.epr')
assert.equal(r.data.presets[0].dir.length > 0, true)
assert.equal(r.data.direct, true)
assert.equal(r.data.ame, true)
assert.equal(r.data.sequence.name, 'Edit')
assert.equal(r.data.offline.length, 1)            // clip B is on video and audio but listed once
assert.equal(r.data.offline[0].name, 'B')
assert.equal(r.data.offline[0].path, 'D:/B.mov')
r = call('nimbusExportPrepare', { wantPresets: false })
assert.equal(r.data.presets.length, 0)

// ---- direct export: verified by the file on disk
const preset = 'C:/PP/MediaIO/systempresets/H264/Match Source - High bitrate.epr'
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', outputPath: 'C:/Out/new/a.mp4', presetPath: preset, range: 'inout' }) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(r.data.bytes, 5000)
assert.deepEqual(directCalls[0], ['C:/Out/new/a.mp4', preset, 1])
assert.equal(fsys['C:/Out/new'], null)            // output folder was created

directMode = 'nofile'
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', outputPath: 'C:/Out/new/b.mp4', presetPath: preset, range: 'all' }) })
assert.equal(r.success, false)
assert.match(r.error, /without writing/)
directMode = 'throw'
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', outputPath: 'C:/Out/new/c.mp4', presetPath: preset }) })
assert.equal(r.success, false)
assert.match(r.error, /codec missing/)
directMode = 'ok'
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', outputPath: 'C:/Out/new/d.mp4', presetPath: 'C:/nope.epr' }) })
assert.match(r.error, /preset not found/)
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', presetPath: preset }) })
assert.match(r.error, /outputPath is required/)

// ---- Media Encoder queue
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'ame', outputPath: 'C:/Out/new/e.mp4', presetPath: preset, range: 'all', removeOnDone: true }) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.jobID, 'JOB-7')
assert.equal(r.data.status, 'queued_in_ame')
assert.deepEqual(ameCalls[0], ['C:/Out/new/e.mp4', preset, 0, 1])
encoder.encodeSequence = () => ''
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'ame', outputPath: 'C:/Out/new/f.mp4', presetPath: preset }) })
assert.match(r.error, /did not accept/)
encoder.encodeSequence = () => 'J'
encoder.startBatch = () => 3
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'ame', outputPath: 'C:/Out/new/g.mp4', presetPath: preset }) })
assert.match(r.error, /did not start/)

// ---- frame grab: playhead restored, jpg without a JPEG exporter is honestly named png
r = call('nimbusExportFrame', { specJson: JSON.stringify({ outputPath: 'C:/Out/Frames/f1.png', format: 'png', seconds: null }) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.verified, true)
assert.equal(frameCalls[0][1], 7)
assert.equal(r.data.playheadRestored, false)
r = call('nimbusExportFrame', { specJson: JSON.stringify({ outputPath: 'C:/Out/Frames/f2.png', format: 'png', seconds: 12 }) })
assert.equal(frameCalls[1][1], 12)
assert.equal(head.seconds, 7)                      // back where it was
assert.equal(r.data.playheadRestored, true)
r = call('nimbusExportFrame', { specJson: JSON.stringify({ outputPath: 'C:/Out/Frames/f3.jpg', format: 'jpg' }) })
assert.equal(r.success, true)                      // no JPEG exporter: saved as png and named png
assert.equal(r.data.format, 'png')
assert.equal(r.data.outputPath, 'C:/Out/Frames/f3.png')
seq.exportFramePNG = undefined
r = call('nimbusExportFrame', { specJson: JSON.stringify({ outputPath: 'C:/Out/Frames/f5.png', format: 'png' }) })
assert.equal(r.success, false)                     // nothing can export a frame and no QE: honest failure
assert.match(r.error, /Frame export failed/)
seq.exportFrameJPEG = (pos, out) => { fsys[norm(out)] = { size: 400 } }
r = call('nimbusExportFrame', { specJson: JSON.stringify({ outputPath: 'C:/Out/Frames/f4.jpg', format: 'jpg' }) })
assert.equal(r.success, true)
assert.equal(r.data.format, 'jpg')

// ---- no sequence
ctx.app.project.activeSequence = null
assert.equal(call('nimbusExportPrepare', {}).success, false)
assert.equal(call('nimbusExportRun', { specJson: '{}' }).success, false)
assert.equal(call('nimbusExportFrame', { specJson: '{}' }).success, false)
console.log('Passed: export host functions (presets, offline media, direct, AME, frame)')
