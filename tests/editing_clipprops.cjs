// nimbusClipPropsApply / nimbusClipPropsRead (host/nimbus/clipprops.jsx) against a fake Premiere object model.
const vm = require('node:vm')
const assert = require('node:assert/strict')
const host = require('./jsx_host.cjs')
const T = 254016000000
const t = s => ({ seconds: s, ticks: String(s * T) })

// A property remembers its value; `stuck` ones ignore writes (to prove verification catches that).
const prop = (name, value, opts = {}) => ({ displayName: name, value, animated: !!opts.animated, stuck: !!opts.stuck,
    getValue() { return this.value }, isTimeVarying() { return this.animated },
    setTimeVarying(v) { this.animated = v }, setValue(v) { if (!this.stuck) this.value = v } })
const comp = (name, props) => ({ displayName: name, properties: Object.assign([...props], {
    numItems: props.length, getParamForDisplayName(n) { return props.find(p => p.displayName === n) || null } }) })
const components = list => Object.assign(list, { numItems: list.length })
const motion = () => comp('Motion', [prop('Position', [0.3, 0.7]), prop('Scale', 80), prop('Scale Width', 80), prop('Uniform Scale', false),
    prop('Rotation', 10), prop('Anchor Point', [0.4, 0.4]), prop('Anti-flicker Filter', 0.2)])
const opacity = () => comp('Opacity', [prop('Opacity', 100), prop('Blend Mode', 1)])
let colorLabels = {}
const mkClip = (name, s, e, extra = {}) => {
    const item = { nodeId: 'n-' + name, getMediaPath: () => 'D:/' + name + '.mov', setColorLabel(i) { colorLabels[name] = i }, getColorLabel: () => colorLabels[name] ?? 0,
        getProjectMetadata: () => extra.meta ?? '<x:Column.Intrinsic.VideoInfo>3840 x 2160 (1.0)</x:Column.Intrinsic.VideoInfo>' }
    return Object.assign({ name, start: t(s), end: t(e), inPoint: t(0), outPoint: t(e - s), projectItem: item, disabled: false,
        components: components([motion(), opacity()]) }, extra.clip || {})
}
const coll = (items, key) => Object.defineProperty(items, key, { get() { return items.length } })
const track = clips => ({ clips: coll(clips, 'numItems') })
const clipA = mkClip('A', 0, 5), clipB = mkClip('B', 5, 9, { meta: '<x:Column.Intrinsic.VideoInfo>1080 x 1920 (1.0)</x:Column.Intrinsic.VideoInfo>' })
const clipC = mkClip('C', 9, 12, { meta: 'nothing useful' })
const audioA = Object.assign(mkClip('A', 0, 5), { components: components([]) })
// QE fake: adding an effect appends a component to the matching timeline clip
const qeItems = [{ start: { secs: 0 }, type: 'Clip', addVideoEffect(fx) { clipA.components.push(comp(fx.name, fx.props || [])); clipA.components.numItems = clipA.components.length } },
    { start: { secs: 5 }, type: 'Clip', addVideoEffect(fx) { clipB.components.push(comp(fx.name, fx.props || [])); clipB.components.numItems = clipB.components.length } }]
const seq = { videoTracks: coll([track([clipA, clipB, clipC])], 'numTracks'), audioTracks: coll([track([audioA])], 'numTracks') }
const cropProps = () => [prop('Left', 0), prop('Right', 0), prop('Top', 0), prop('Bottom', 0)]
const ctx = { app: { project: { activeSequence: seq }, enableQE() {} },
    qe: { project: { getActiveSequence: () => ({ getVideoTrackAt: () => ({ numItems: 2, getItemAt: i => qeItems[i] }) }),
        getVideoEffectByName: n => ({ name: n, props: n === 'Crop' ? cropProps() : [] }) } } }
vm.runInNewContext(host(), ctx)
const apply = targets => JSON.parse(ctx.mcpDispatch('nimbusClipPropsApply', JSON.stringify({ specJson: JSON.stringify({ targets }) })))
const read = targets => JSON.parse(ctx.mcpDispatch('nimbusClipPropsRead', JSON.stringify({ specJson: JSON.stringify({ targets }) })))
const V = (clip, ops) => ({ kind: 'video', track: 0, clip, ops })
const val = (c, comp_, p) => c.components.find(x => x.displayName === comp_).properties.getParamForDisplayName(p).value
const row = (r, i, op) => r.data.results[i].ops.find(x => x.op === op)

// opacity + blend + rotation, verified
let r = apply([V(0, { opacity: 40, blend: 'Multiply', rotation: 90 })])
assert.equal(r.success, true, JSON.stringify(r))
assert.equal(val(clipA, 'Opacity', 'Opacity'), 40)
assert.equal(val(clipA, 'Opacity', 'Blend Mode'), 3)
assert.equal(row(r, 0, 'blend').name, 'Multiply')
assert.equal(val(clipA, 'Motion', 'Rotation'), 90)
assert.ok(r.data.results[0].ops.every(o => o.ok && o.verified))
assert.equal(r.data.steps, 3)
// opacity clamps
r = apply([V(0, { opacity: 250 })]); assert.equal(val(clipA, 'Opacity', 'Opacity'), 100)
// unknown blend mode
r = apply([V(0, { blend: 'Sparkle' })]); assert.equal(row(r, 0, 'blend').ok, false)
// relative rotation adds to the current value
r = apply([V(1, { rotateBy: 90 })]); assert.equal(val(clipB, 'Motion', 'Rotation'), 100)
r = apply([V(1, { rotateBy: -190 })]); assert.equal(val(clipB, 'Motion', 'Rotation'), -90)
// scale also turns uniform scale on
r = apply([V(0, { scale: 120 })])
assert.equal(val(clipA, 'Motion', 'Scale'), 120); assert.equal(val(clipA, 'Motion', 'Uniform Scale'), true)

// fit: 4K landscape into 1080p -> 50 ; portrait source -> 56.25 ; fill -> 177.78 ; unknown source -> nosource, then given source works
const fit = (mode, extra = {}) => Object.assign({ mode, seqW: 1920, seqH: 1080 }, extra)
clipA.components[0].properties.getParamForDisplayName('Rotation').value = 0
clipB.components[0].properties.getParamForDisplayName('Rotation').value = 0
r = apply([V(0, { fit: fit('fit') }), V(1, { fit: fit('fit') }), V(2, { fit: fit('fit') })])
assert.equal(row(r, 0, 'fit').value, 50)
assert.equal(row(r, 1, 'fit').value, 56.25)
assert.equal(row(r, 2, 'fit').reason, 'nosource')
assert.equal(val(clipB, 'Motion', 'Scale'), 56.25)
r = apply([V(1, { fit: fit('fill') })]); assert.equal(row(r, 0, 'fit').value, 177.78)
r = apply([V(2, { fit: fit('fit', { srcW: 1920, srcH: 1080 }) })]); assert.equal(row(r, 0, 'fit').value, 100)
r = apply([V(0, { fit: fit('stretch', { srcW: 960, srcH: 1080 }) })])
assert.equal(val(clipA, 'Motion', 'Uniform Scale'), false)
assert.equal(row(r, 0, 'fit').value, '200 x 100')
// a 90 degree clip swaps width and height before fitting
clipA.components[0].properties.getParamForDisplayName('Rotation').value = 90
clipA.components[0].properties.getParamForDisplayName('Uniform Scale').value = true
r = apply([V(0, { fit: fit('fit') })]); assert.equal(row(r, 0, 'fit').value, 28.13)

// animated property is refused unless keyframes may go; a stuck one is reported unverified
const op = clipC.components[1].properties.getParamForDisplayName('Opacity')
op.animated = true
r = apply([V(2, { opacity: 10 })]); assert.equal(row(r, 0, 'opacity').reason, 'animated'); assert.equal(op.value, 100)
r = apply([V(2, { probeAnimated: true })]); assert.equal(row(r, 0, 'animated').value, 1)
r = apply([V(2, { opacity: 10, clearKeyframes: true })]); assert.equal(op.value, 10); assert.equal(op.animated, false)
const stuck = clipC.components[0].properties.getParamForDisplayName('Rotation'); stuck.stuck = true
r = apply([V(2, { rotation: 33 })]); assert.equal(row(r, 0, 'rotation').ok, true); assert.equal(row(r, 0, 'rotation').verified, false)
stuck.stuck = false

// crop adds the Crop effect through QE, sets sides, verifies; reset zeroes; reset with none is a no-op
r = apply([V(0, { crop: { left: 10, top: 5 } })])
assert.equal(row(r, 0, 'crop').ok, true, JSON.stringify(r)); assert.equal(row(r, 0, 'crop').verified, true)
assert.equal(val(clipA, 'Crop', 'Left'), 10); assert.equal(val(clipA, "Crop", "Top"), 5); assert.equal(r.data.steps, 3)
r = apply([V(0, { cropReset: true })]); assert.equal(val(clipA, 'Crop', 'Left'), 0)
r = apply([V(1, { cropReset: true })]); assert.equal(row(r, 0, 'crop').already, true)
// crop on a clip QE cannot find
r = apply([V(2, { crop: { left: 1 } })]); assert.equal(row(r, 0, 'crop').ok, false)

// flip adds the effect once, then reports already
r = apply([V(0, { flipH: true })]); assert.equal(row(r, 0, 'flipH').added, true)
assert.ok(clipA.components.some(c => c.displayName === 'Horizontal Flip'))
r = apply([V(0, { flipH: true })]); assert.equal(row(r, 0, 'flipH').already, true); assert.equal(r.data.steps, 0)
r = apply([V(0, { flipV: true })]); assert.equal(row(r, 0, 'flipV').added, true)

// enable / rename / label on video and audio
r = apply([V(0, { enabled: false, name: 'Hero', label: 9 }), { kind: 'audio', track: 0, clip: 0, ops: { enabled: false, label: 9 } }])
assert.equal(clipA.disabled, true); assert.equal(clipA.name, 'Hero'); assert.equal(colorLabels.A, 9)
assert.equal(audioA.disabled, true)
assert.ok(r.data.results.every(x => x.ops.every(o => o.verified)))
r = apply([V(0, { enabled: true })]); assert.equal(clipA.disabled, false)
// video-only ops on an audio clip fail clearly
r = apply([{ kind: 'audio', track: 0, clip: 0, ops: { opacity: 50 } }]); assert.match(row(r, 0, 'opacity').reason, /no video/)
// missing clip
r = apply([V(9, { opacity: 50 })]); assert.equal(r.data.results[0].error, 'clip not found')

// reset motion + opacity
clipB.components[0].properties.getParamForDisplayName('Position').value = [0.9, 0.1]
clipB.components[0].properties.getParamForDisplayName('Rotation').value = 45
r = apply([V(1, { resetMotion: true, resetOpacity: true })])
assert.equal(JSON.stringify(val(clipB, 'Motion', 'Position')), '[0.5,0.5]'); assert.equal(val(clipB, 'Motion', 'Rotation'), 0)
assert.equal(val(clipB, 'Motion', 'Scale'), 100); assert.equal(val(clipB, 'Motion', 'Uniform Scale'), true)
assert.equal(val(clipB, 'Opacity', 'Blend Mode'), 1)
assert.ok(r.data.results[0].ops.every(o => o.ok && o.verified), JSON.stringify(r.data.results[0].ops))

// read-back
r = read([V(0, {}), { kind: 'video', track: 0, clip: 7 }])
assert.equal(r.data.clips[0].blend, 'Multiply'); assert.equal(r.data.clips[0].flipH, true); assert.equal(r.data.clips[0].crop.left, 0)
assert.equal(r.data.clips[0].sourceW, 3840); assert.equal(r.data.clips[1].error, 'clip not found')

// bad input and no sequence
assert.equal(JSON.parse(ctx.mcpDispatch('nimbusClipPropsApply', JSON.stringify({ specJson: '{nope' }))).success, false)
ctx.app.project.activeSequence = null
assert.equal(apply([V(0, { opacity: 1 })]).success, false)
console.log('Passed: clipprops jsx (opacity, blend, rotation, scale/fit, crop, flip, enable, rename, label, reset, read-back)')
