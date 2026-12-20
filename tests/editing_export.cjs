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
let directCalls = [], ameCalls = [], frameCalls = [], ameSeqIds = [], startCount = 0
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
    encodeSequence(s, out, preset, area, rm) { ameCalls.push([out, preset, area, rm]); ameSeqIds.push(s.sequenceID); return ' JOB-7 ' },
    startBatch: () => { startCount++; return 0 }
}
const seq2 = Object.assign({}, seq, { name: 'Edit 9x16', sequenceID: 'S2', exportAsMediaDirect(out, preset, area) { directCalls.push([out, preset, area, 'S2']); fsys[norm(out)] = { size: 777 }; return 'ok' } })
const sequences = { numSequences: 2, 0: seq, 1: seq2 }
const ctx = { app: { project: { activeSequence: seq, name: 'Shoot.prproj', sequences }, encoder, version: '25.1', path: { fsName: 'C:/PP' } }, File, Folder, Time, $: { os: 'Windows 11' },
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

// ---- prepare reports the project and sequence names (for file names and unique copy names)
r = call('nimbusExportPrepare', { wantPresets: false })
assert.equal(r.data.project, 'Shoot')
assert.deepEqual(r.data.sequenceNames, ['Edit', 'Edit 9x16'])

// ---- direct export of a sequence that is not the active one
directMode = 'ok'
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', sequenceID: 'S2', outputPath: 'C:/Out/new/s2.mp4', presetPath: preset }) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(directCalls[directCalls.length - 1][3], 'S2')
r = call('nimbusExportRun', { specJson: JSON.stringify({ mode: 'direct', sequenceID: 'NOPE', outputPath: 'C:/Out/new/s3.mp4', presetPath: preset }) })
assert.match(r.error, /Sequence not found/)

// ---- batch: every job queued, startBatch exactly once, each job on its own sequence
encoder.encodeSequence = (s, out, p, area, rm) => { ameCalls.push([out, p, area, rm]); ameSeqIds.push(s.sequenceID); return 'J' + ameCalls.length }
encoder.startBatch = () => { startCount++; return 0 }
const before = ameCalls.length
startCount = 0
r = call('nimbusExportBatch', { specJson: JSON.stringify({ startBatch: true, jobs: [
    { sequenceID: '', outputPath: 'C:/Out/b/a.mp4', presetPath: preset, range: 'all', removeOnDone: true },
    { sequenceID: 'S2', outputPath: 'C:/Out/b/b.mp4', presetPath: preset, range: 'inout' },
    { sequenceID: 'S2', outputPath: 'C:/Out/b/c.wav', presetPath: preset, range: 'all' }] }) })
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(r.data.queued.length, 3)
assert.equal(startCount, 1)                          // ONE startBatch for three queues
assert.equal(r.data.started, true)
assert.deepEqual(ameSeqIds.slice(before), ['S1', 'S2', 'S2'])
assert.equal(ameCalls[before + 1][2], 1)             // in/out range
assert.equal(ameCalls[before][3], 1)                 // removeOnDone
assert.equal(fsys['C:/Out/b'], null)                 // output folder was created

// a job that cannot be queued is reported, the rest go, still one start
startCount = 0
r = call('nimbusExportBatch', { specJson: JSON.stringify({ jobs: [
    { sequenceID: 'NOPE', outputPath: 'C:/Out/b/x.mp4', presetPath: preset },
    { sequenceID: 'S2', outputPath: 'C:/Out/b/y.mp4', presetPath: 'C:/missing.epr' },
    { sequenceID: 'S2', outputPath: 'C:/Out/b/z.mp4', presetPath: preset }] }) })
assert.equal(r.data.queued.length, 1)
assert.equal(r.data.queued[0].index, 2)
assert.equal(r.data.failed.length, 2)
assert.match(r.data.failed[0].error, /sequence not found/)
assert.match(r.data.failed[1].error, /preset not found/)
assert.equal(startCount, 1)
// nothing accepted: no start at all
startCount = 0
r = call('nimbusExportBatch', { specJson: JSON.stringify({ jobs: [{ sequenceID: 'NOPE', outputPath: 'C:/Out/b/q.mp4', presetPath: preset }] }) })
assert.equal(r.data.queued.length, 0)
assert.equal(startCount, 0)
assert.equal(r.data.started, false)
// startBatch refusing is reported honestly
encoder.startBatch = () => 5
r = call('nimbusExportBatch', { specJson: JSON.stringify({ jobs: [{ sequenceID: 'S2', outputPath: 'C:/Out/b/w.mp4', presetPath: preset }] }) })
assert.equal(r.data.started, false)
assert.equal(r.data.startStatus, 5)
encoder.startBatch = () => { startCount++; return 0 }
// no encoder at all
const savedEnc = ctx.app.encoder
ctx.app.encoder = null
assert.match(call('nimbusExportBatch', { specJson: JSON.stringify({ jobs: [{ outputPath: 'x', presetPath: preset }] }) }).error, /not available/)
assert.match(call('nimbusExportBatch', { specJson: '{"jobs":[]}' }).error, /No jobs/)
ctx.app.encoder = savedEnc

// ---- no sequence
ctx.app.project.activeSequence = null
assert.equal(call('nimbusExportPrepare', {}).success, false)
assert.equal(call('nimbusExportRun', { specJson: '{}' }).success, false)
assert.equal(call('nimbusExportFrame', { specJson: '{}' }).success, false)
console.log('Passed: export host functions (presets, offline media, direct, AME, batch, frame)')
