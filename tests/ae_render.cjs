// aeRenderPrepare / aeQueueInAME (host/nimbus/render.jsx) against a fake render queue, loaded with the real 00_core.jsx.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const deq = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b))

const dir = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')
const read = f => fs.readFileSync(path.join(dir, f), 'utf8')
const host = read('00_core.jsx') + '\n' + read('render.jsx')

class CompItem { constructor(o) { Object.assign(this, o) } }
class FootageItem { constructor(o) { Object.assign(this, o) } }
const RQItemStatus = { QUEUED: 3013, UNQUEUED: 3012 }

const OM = ['Lossless', 'Lossless with Alpha', 'Nimbus ProRes 422', '_HIDDEN X-Factor 8 Premul', 'High Quality with Alpha']
const RS = ['Best Settings', 'Draft Settings', '_HIDDEN Test']

function makeApp(o = {}) {
  const log = { added: [], removed: 0, saves: 0, ame: [], applied: [], groups: [] }
  const comps = o.comps || [
    new CompItem({ id: 4, name: 'Main', width: 1920, height: 1080, frameRate: 25, duration: 10, workAreaStart: 1, workAreaDuration: 4 }),
    new CompItem({ id: 9, name: 'Lower Third', width: 1280, height: 720, frameRate: 29.97, duration: 5, workAreaStart: 0, workAreaDuration: 5 })]
  const items = [new FootageItem({ id: 1, name: 'clip' }), ...comps]
  const queue = []
  const rq = {
    canQueueInAME: o.canAME !== false,
    get numItems() { return queue.length },
    item: i => queue[i - 1],
    items: { add(comp) {
      if (o.addFails) throw new Error('add failed')
      const it = { comp, status: RQItemStatus.QUEUED, templates: RS, remove() { log.removed++; queue.splice(queue.indexOf(it), 1) },
        outputModule: () => ({ templates: o.om || OM, applyTemplate(n) { if (o.noApply) throw new Error('nope'); log.applied.push(n) } }) }
      queue.push(it); log.added.push(comp.name); return it
    } },
    queueInAME(now) { log.ame.push({ now, n: queue.length }) }
  }
  const file = o.untitled ? null : { fsName: 'C:\\Users\\N\\Promo Reel.aep', name: 'Promo Reel.aep' }
  const app = { version: '26.0x31', project: { file, numItems: items.length, item: i => items[i - 1], save() { log.saves++ },
    activeItem: o.active === undefined ? comps[0] : o.active, selection: o.selection || [], renderQueue: rq },
    beginUndoGroup(l) { log.groups.push(l) }, endUndoGroup() {}, beginSuppressDialogs() {}, endSuppressDialogs() {} }
  return { app, log, comps, queue }
}

function load(o) {
  const m = makeApp(o)
  const ctx = { app: m.app, CompItem, FootageItem, RQItemStatus, $: { os: 'Windows' }, Folder: { appPackage: { fsName: 'C:\\AE\\Support Files', parent: { fsName: 'C:\\AE' } } },
    File: function (p) { this.exists = true; this.fsName = p } }
  vm.runInNewContext(host, ctx)
  const call = (fn, args) => JSON.parse(ctx.aeDispatch(fn, JSON.stringify(args || {})))
  return { ...m, ctx, call }
}

// 1. prepare: active comp, saves, reads templates through a temporary queue item, removes it, one undo group
let t = load()
let r = t.call('aeRenderPrepare', { comp: 'active' })
assert.equal(r.success, true, r.error)
assert.equal(r.data.aep, 'C:\\Users\\N\\Promo Reel.aep')
assert.equal(r.data.project, 'Promo Reel')
assert.equal(r.data.comp.name, 'Main')
deq(r.data.comp.workStart, 1); deq(r.data.comp.workEnd, 5)
assert.equal(r.data.comp.frames, 250)
deq(r.data.templates, ['Lossless', 'Lossless with Alpha', 'Nimbus ProRes 422', 'High Quality with Alpha'])
deq(r.data.renderSettings, ['Best Settings', 'Draft Settings'])
assert.equal(r.data.canQueueInAME, true)
assert.equal(r.data.aerender, 'C:\\AE\\Support Files/aerender.exe')
assert.equal(t.log.saves, 1)
assert.equal(t.log.added.length, 1); assert.equal(t.log.removed, 1); assert.equal(t.queue.length, 0)
deq(t.log.groups, ['Nimbus render prepare'])

// 2. by name (case-insensitive), by id, all, selected, a list; unknown name is a plain error
r = t.call('aeRenderPrepare', { comp: 'lower third' }); assert.equal(r.data.comp.id, 9)
r = t.call('aeRenderPrepare', { comp: 4 }); assert.equal(r.data.comp.name, 'Main')
r = t.call('aeRenderPrepare', { comp: 'all' }); assert.equal(r.data.comps.length, 2)
r = t.call('aeRenderPrepare', { comp: ['Lower Third', 4] }); deq(r.data.comps.map(c => c.name), ['Lower Third', 'Main'])
assert.equal(r.data.comps[0].fps, 29.97)
r = t.call('aeRenderPrepare', { comp: 'Nope' }); assert.equal(r.success, false); assert.match(r.error, /no composition called Nope/)
r = t.call('aeRenderPrepare', { comp: 'selected' }); assert.equal(r.success, false); assert.match(r.error, /Project panel/)
t = load(); t.app.project.selection = [t.comps[1]]
r = t.call('aeRenderPrepare', { comp: 'selected' }); deq(r.data.comps.map(c => c.name), ['Lower Third'])

// 3. untitled project: clear error, nothing saved, no queue item left behind
t = load({ untitled: true })
r = t.call('aeRenderPrepare', {}); assert.equal(r.success, false); assert.match(r.error, /save the project first/)
assert.equal(t.log.added.length, 0)

// 4. no comp open
t = load({ active: null })
r = t.call('aeRenderPrepare', {}); assert.equal(r.success, false); assert.match(r.error, /open a composition/)

// 5. the temporary item is removed even when reading templates throws
t = load({ om: null })
t.app.project.renderQueue.items.add = c => { const it = { remove() { t.log.removed++ }, templates: RS, outputModule() { throw new Error('boom') } }; return it }
r = t.call('aeRenderPrepare', {}); assert.equal(r.success, false); assert.equal(t.log.removed, 1)

// 6. Media Encoder: adds the item, applies the template, queueInAME(true) in one group; reports items already queued
t = load()
t.app.project.renderQueue.items.add(t.comps[1]); t.log.added.length = 0
r = t.call('aeQueueInAME', { comp: 'Main', template: 'Nimbus H264' })
assert.equal(r.success, true, r.error)
assert.equal(r.data.queued, 1); assert.equal(r.data.alreadyQueued, 1)
deq(t.log.ame, [{ now: true, n: 2 }]); deq(t.log.applied, ['Nimbus H264'])
assert.match(r.data.message, /already in the render queue/)
deq(t.log.groups, ['Nimbus queue in Media Encoder'])
t = load({ noApply: true })
r = t.call('aeQueueInAME', { comp: 'all', template: 'X' }); assert.equal(r.data.queued, 2); assert.match(r.data.message, /not applied/)

// 7. no Media Encoder
t = load({ canAME: false })
r = t.call('aeQueueInAME', { comp: 'Main' }); assert.equal(r.success, false); assert.match(r.error, /Media Encoder is not available/)
deq(t.log.ame, [])

// 8. the host never starts a render itself
const code = read('render.jsx').split('\n').filter(l => !/^\s*\/\//.test(l)).join('\n')
assert.ok(!/\.render\s*\(/.test(code), 'render.jsx must not call renderQueue.render()')

console.log('Passed: ae render host')
