// nimbusProbe / _nimbusCap / nimbusCapsSet / _nimbusCapTimecode (host/nimbus/00_caps.jsx) against fake Premieres built from
// tests/fixtures/premiere_caps/*.json. The fakes follow the documented DOM and QE shapes; the "response" kept in each fixture is
// what nimbusProbe returned when the fixture was recorded (node tests/editing_capabilities.cjs --write refreshes them).
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const DIR = path.join(__dirname, 'fixtures', 'premiere_caps')

const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length }, configurable: true })

function buildFake(fx) {
    const b = fx.behaviour
    const tb = Math.round(T * fx.fps[1] / fx.fps[0])
    const fps = T / tb
    const nominal = Math.round(fps)
    const log = []
    function TimeCtor() { this._s = 0 }
    Object.defineProperty(TimeCtor.prototype, 'seconds', { get() { return this._s }, set(v) { this._s = Number(v) } })
    Object.defineProperty(TimeCtor.prototype, 'ticks', { get() { return String(Math.round(this._s * T)) }, set(v) { this._s = Number(v) / T } })
    const mkTime = s => { const t = new TimeCtor(); t.seconds = s; return t }

    function makeProp(name, init) {
        let value = init, varying = false, keys = [], interp = {}
        const k = t => Math.round(t.seconds * 1000)
        return {
            displayName: name,
            getValue: () => value,
            setValue(v) { if (b.set_value === 'ok') value = v; else if (b.set_value === 'throw') throw new Error('setValue failed') },
            isTimeVarying: () => varying,
            setTimeVarying(on) { varying = !!on; if (!on) { /* keys stay until removed */ } },
            addKey(t) { if (b.key_base === 'clip' && t.seconds >= 1000) return 0; /* media-time keys on an hour in-point are dropped */ if (b.time_varying_first === false && varying && !keys.length && !this._added) { /* keys added after the switch are dropped */ return 0 } keys.push(k(t)); return 0 },
            getKeys: () => (b.time_varying_first === false && varying && !keys.length) ? [] : keys.map(x => mkTime(x / 1000)),
            setInterpolationTypeAtKey(t, code) { if (b.interp_broken) return 0; interp[k(t)] = (b.interp[String(code)] ? code : 1) },
            getInterpolationTypeAtKey: t => (b.interp_nan ? NaN : b.interp_broken ? 0 : interp[k(t)])  // interp_nan: Premiere 27.0.1 answers NaN  // a getter that answers 0 after a silent failed set
        }
    }

    function makeClip(track, item, startS, durS) {
        let start = startS, end = startS + durS, speed = 1
        const scale = makeProp('Scale', 100)
        const comps = [{ displayName: 'Motion', properties: coll([makeProp('Position', [0.5, 0.5]), scale], 'numItems') }]
        const clip = {
            name: 'clip', _dur: durS,
            get start() { return mkTime(start) },
            set start(t) { if (b.start_write === 'throw') throw new Error('read only'); if (b.start_write === 'ok') { const d = end - start; start = t.seconds; end = start + d } },
            get end() { return mkTime(end) },
            inPoint: mkTime(fx.inPoint || 0), outPoint: mkTime(durS),
            components: coll(comps, 'numItems'),
            getSpeed: () => speed,
            remove(ripple, shift) {
                const arr = track._clips, i = arr.indexOf(clip), d = end - start
                if (i < 0) throw new Error('gone')
                arr.splice(i, 1)
                if (ripple && b.ripple_remove === 'ok') for (const c of arr) if (c._start() >= end - 1e-6) c._shift(-d)
            },
            move(t) { if (!b.move) throw new Error('no move'); const d = end - start; const to = b.move === 'delta' ? start + t.seconds : t.seconds; start = to; end = to + d },
            _start: () => start, _end: () => end, _shift(d) { start += d; end += d },
            _set(s, e) { start = s; end = e }, _setSpeed(x) { speed = x; end = start + durS / x }
        }
        return clip
    }

    const item = { type: 1, name: 'A001.mp4', getMediaPath: () => 'D:/A001.mp4', duration: 10 }
    const root = { children: coll(fx.media ? [item] : [], 'numItems') }
    const sequences = []
    let active = null, nextId = 1, qeOn = false

    function makeSeq(name, withClip) {
        const track = { _clips: [], get clips() { return coll(this._clips, 'numItems') },
            overwriteClip(it, t) { const c = makeClip(track, it, t.seconds, it.duration); track._clips.push(c); track._clips.sort((a, b2) => a._start() - b2._start()) } }
        const seq = { name, sequenceID: 'S' + (nextId++), timebase: String(tb), _track: track,
            getSettings: () => ({ videoFrameWidth: 1920, videoFrameHeight: 1080, videoDisplayFormat: fx.dropFormat }),
            videoTracks: coll([track], 'numTracks'), audioTracks: coll([], 'numTracks') }
        if (b.import_mgt) seq.importMGT = () => true
        if (b.caption_track) seq.createCaptionTrack = () => true
        if (withClip) track.overwriteClip(withClip, mkTime(0))
        return seq
    }
    const userSeq = makeSeq('Edit', fx.media ? item : null)
    sequences.push(userSeq); active = userSeq

    const qeClipFor = (track, i) => ({
        setSpeed(x) { if (!b.speed) throw new Error('setSpeed unavailable'); track._clips[i]._setSpeed(x) },
        addVideoEffect(fxo) { if (!fxo) throw new Error('no effect'); const clip = track._clips[i]; clip.components._lumetri = true;
            clip.components.push({ displayName: 'Lumetri Color', properties: coll([{ displayName: 'Input LUT' }], 'numItems') }) }
    })
    function qeTrack(track) {
        return {
            razor(arg, a, bb) {
                let secs = null
                const m = /^(\d\d)([;:])(\d\d)\2(\d\d)\2(\d\d)$/.exec(String(arg))
                if (m) {
                    if (arguments.length < 3 || !b.razor_timecode.includes(m[2])) { if (b.razor_timecode_throw) throw new Error('bad timecode'); return }
                    secs = ((+m[1] * 3600 + +m[3] * 60 + +m[4]) * nominal + +m[5]) / fps
                } else if (/^\d+$/.test(String(arg))) {
                    if (!b.razor_ticks) throw new Error('razor ticks refused')
                    secs = Number(arg) / T
                } else throw new Error('bad razor arg')
                for (const c of track._clips) {
                    if (secs > c._start() + 1e-6 && secs < c._end() - 1e-6) {
                        const right = makeClip(track, item, secs, c._end() - secs)
                        c._set(c._start(), secs); track._clips.push(right); track._clips.sort((x, y) => x._start() - y._start()); return
                    }
                }
            },
            getItemAt: i => track._clips[i] ? qeClipFor(track, i) : null
        }
    }
    const qe = { project: {
        getActiveSequence: () => ({ name: active.name, getVideoTrackAt: () => qeTrack(active._track) }),
        getVideoEffectByName: n => (n === 'Lumetri Color' ? { name: n } : null),
        newColorMatte: b.matte ? (() => { root.children.push({ type: 1, name: 'Color Matte', nodeId: 'MATTE1', duration: 10 }) }) : undefined } }

    const app = {
        version: fx.app.version, build: fx.app.build,
        enableQE() { if (!b.qe) throw new Error('QE unavailable'); qeOn = true; return 0 },
        get project() { return proj },
        encoder: b.encoder ? { startBatch: () => true, encodeSequence: () => 'job' } : {}
    }
    const proj = {
        rootItem: root,
        get activeSequence() { return active },
        sequences: Object.defineProperty(sequences, 'numSequences', { get() { return sequences.length } }),
        createNewSequenceFromClips(name, items) { const s = makeSeq(name, items[0]); s.projectItem = { name, nodeId: 'SEQ' + s.sequenceID }; sequences.push(s); return s },
        deleteAsset(pi) { const i = sequences.findIndex(x => x.projectItem === pi); if (i >= 0) { const s = sequences[i]; sequences.splice(i, 1); if (active === s) active = sequences[0] || null; return } const j = root.children.indexOf(pi); if (j >= 0) root.children.splice(j, 1) },
        openSequence(id) { const s = sequences.find(x => x.sequenceID === id); if (!s) return false; active = s; return true },
        deleteSequence(s) { if (b.delete_seq === 'asset_only') return false; const i = sequences.indexOf(s); if (i < 0) return false; sequences.splice(i, 1); if (active === s) active = sequences[0] || null; return true }
    }
    const ctx = { app, Time: TimeCtor, ProjectItemType: { CLIP: 1, BIN: 2, ROOT: 3 }, $: { sleep() {} } }
    Object.defineProperty(ctx, 'qe', { get() { return qeOn ? qe : undefined }, configurable: true })
    return { ctx, sequences, userSeq, root, get active() { return active }, log }
}

function load(fx) {
    const fake = buildFake(fx)
    vm.runInNewContext(host(), fake.ctx)
    fake.call = (fn, args) => JSON.parse(fake.ctx.mcpDispatch(fn, JSON.stringify(args || {})))
    return fake
}

const strip = o => JSON.parse(JSON.stringify(o, (k, v) => (k === 'ms' || k === 'totalMs') ? 0 : v))

function probe(fx, opts) {
    const fake = load(fx)
    const r = fake.call('nimbusProbe', { optionsJson: JSON.stringify(opts || {}) })
    return { fake, r }
}

const files = fs.readdirSync(DIR).filter(f => f.endsWith('.json')).sort()
const write = process.argv.includes('--write')
assert.ok(files.length >= 4, 'fixtures missing')

for (const f of files) {
    const fx = JSON.parse(fs.readFileSync(path.join(DIR, f), 'utf8'))
    const { fake, r } = probe(fx)
    assert.equal(r.success, true, f + ': ' + JSON.stringify(r))
    const d = r.data
    // one row per probe, ids unique, every row says whether its call form is documented
    const ids = d.rows.map(x => x.id)
    assert.equal(new Set(ids).size, ids.length, f + ' duplicate ids')
    for (const row of d.rows) {
        assert.ok(['documented', 'unverified'].includes(row.doc), f + ' ' + row.id + ' doc')
        assert.ok(row.ok === true || row.ok === false || row.ok === null, f + ' ' + row.id + ' ok')
        assert.equal(typeof row.ms, 'number')
        if (row.ok === false || row.ok === null) assert.ok(row.error, f + ' ' + row.id + ' needs a reason')
    }
    // expectations written by hand in the fixture
    const rowOf = id => d.rows.find(x => x.id === id)
    for (const [k, v] of Object.entries(fx.expect.caps)) assert.equal(JSON.stringify(d.caps[k]), JSON.stringify(v), `${f}: caps.${k} = ${JSON.stringify(d.caps[k])}`)
    for (const id of fx.expect.failed) assert.equal(rowOf(id).ok, false, `${f}: ${id} should fail: ${JSON.stringify(rowOf(id))}`)
    for (const id of fx.expect.untested) assert.equal(rowOf(id).ok, null, `${f}: ${id} should be untested: ${JSON.stringify(rowOf(id))}`)
    for (const row of d.rows) if (!fx.expect.failed.includes(row.id) && !fx.expect.untested.includes(row.id)) assert.equal(row.ok, true, `${f}: ${row.id} should work: ${JSON.stringify(row)}`)
    // the scratch sequence is gone and the user's sequence is active again
    assert.equal(fake.sequences.length, 1, f + ' scratch sequence left behind')
    assert.equal(fake.active, fake.userSeq, f + ' active sequence not restored')
    assert.equal(d.scratch.restored, true)
    assert.equal(fake.root.children.length, fx.media ? 1 : 0, f + ' the probe left something in the project root')
    assert.equal(d.scratch.rootUnchanged, true, f + ' root changed')
    assert.ok(!d.scratch.leftover, f + ' left behind: ' + d.scratch.leftover)
    if (fx.media) { assert.equal(d.scratch.created, true); assert.equal(d.scratch.deleted, true) }
    // the host cached the table for _nimbusCap
    for (const [k, v] of Object.entries(d.caps)) assert.equal(vm.runInContext(`JSON.stringify(_nimbusCap(${JSON.stringify(k)}))`, vm.createContext(fake.ctx)), JSON.stringify(v), f + ' _nimbusCap ' + k)
    // rungs line up with the caps
    assert.deepEqual(Object.keys(d.rungs.razor_form), ['timecode', 'ticks', 'clone_trim'])
    assert.equal(d.rungs.razor_form.clone_trim, null)
    if (write) { fx.response = strip(d); fs.writeFileSync(path.join(DIR, f), JSON.stringify(fx, null, 2) + '\n') }
    else assert.deepEqual(strip(d), fx.response, f + ': recorded response differs (run with --write after checking)')
}

// known table: nothing is touched
{
    const fx = JSON.parse(fs.readFileSync(path.join(DIR, 'pr25_6_all_ok.json'), 'utf8'))
    const fake = load(fx)
    let r = fake.call('nimbusProbe', { optionsJson: JSON.stringify({ known: ['25.6.0|61'] }) })
    assert.equal(r.data.skipped, true)
    assert.equal(r.data.key, '25.6.0|61')
    assert.equal(fake.sequences.length, 1)
    r = fake.call('nimbusProbe', { optionsJson: JSON.stringify({ known: ['25.6.0|61'], force: true }) })
    assert.equal(r.data.skipped, false)
    // unknown cap is null; nimbusCapsSet replaces the table
    const fresh = load(fx)
    assert.equal(vm.runInContext('_nimbusCap("razor_form")', vm.createContext(fresh.ctx)), null)
    r = fresh.call('nimbusCapsSet', { capsJson: JSON.stringify({ razor_form: 'ticks', qe: true }) })
    assert.equal(r.success, true)
    assert.equal(vm.runInContext('_nimbusCap("razor_form")', vm.createContext(fresh.ctx)), 'ticks')
    assert.equal(fresh.call('nimbusCapsSet', { capsJson: '[1' }).success, false)
    assert.equal(fresh.call('nimbusProbe', { optionsJson: '{bad' }).success, false)
}

// timecode strings: NDF counts straight frames, 29.97 drop-frame skips frame numbers at minute marks, separator is the caller's
{
    const mk = (fps, df) => load({ app: { version: '1', build: '1' }, fps, dropFormat: df, media: false, behaviour: { interp: {} }, expect: {} })
    const tc = (fake, secs, sep) => vm.runInContext(`_nimbusCapTimecode(app.project.activeSequence, ${secs}, ${JSON.stringify(sep)})`, vm.createContext(fake.ctx))
    assert.equal(tc(mk([25, 1], -1), 2, ';'), '00;00;02;00')
    assert.equal(tc(mk([25, 1], -1), 3661.48, ':'), '01:01:01:12')
    assert.equal(tc(mk([24000, 1001], -1), 48 * 1001 / 24000, ';'), '00;00;02;00')   // 48 frames at 23.976 = 2 s on the clock face
    assert.equal(tc(mk([30000, 1001], -1), 61 * 1001 / 30000, ':'), '00:00:02:01')   // NDF: frame 61 is 2 s + 1 frame
    // drop-frame: frame 1800 (1 minute of frames) shows as 00;01;00;02
    assert.equal(tc(mk([30000, 1001], 100), 1800 * 1001 / 30000, ';'), '00;01;00;02')
    assert.equal(tc(mk([30000, 1001], 100), 60 * 1001 / 30000, ';'), '00;00;02;00')
}
console.log('editing_capabilities ok (' + files.length + ' fixtures)')
