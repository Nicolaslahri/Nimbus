// The ExtendScript After Effects runs: integrations/aftereffects/panel/src/host/nimbus/*.jsx in name order (00_core.jsx
// first), joined exactly as aftereffects.host_source() does (each file behind a "// ---- nimbus/<name>" line, "\n" between).
// src/host/core.jsx is NOT part of it (it only loads at panel start).
//
//   const hostSource = require('./ae_host.cjs')            // () => string
//   const { load } = require('./ae_host.cjs')              // load(fakeOptions) -> { call, batch, app, undoStack, ... }
//   const h = load({ version: 26, comps: [{ name: 'Main', layers: [{ type: 'solid', name: 'BG' }] }] })
//   const r = h.call('aeSnapshot', {})                     // -> { success: true, data: {...} } (parsed envelope)
//   h.expectOk('aeSomething', args)                        // -> data, throws with AE's message on failure
// After every call the undo groups and dialog suppression must be balanced (throws otherwise); load({allowUnbalanced:true}) skips that.
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const HOST_DIR = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel', 'src', 'host', 'nimbus')

function hostSource() {
  const parts = []
  const names = fs.existsSync(HOST_DIR) ? fs.readdirSync(HOST_DIR).filter((n) => n.endsWith('.jsx')).sort() : []
  for (const name of names) parts.push('\n// ---- nimbus/' + name + '\n' + fs.readFileSync(path.join(HOST_DIR, name), 'utf8'))
  return parts.join('\n')
}

function load(opts = {}) {
  const { makeApp } = require('./ae_fake.cjs')
  const ctx = vm.createContext({})
  const fake = makeApp(Object.assign({}, opts, { realm: ctx }))
  Object.assign(ctx, fake.globals)
  vm.runInContext(opts.source || hostSource(), ctx, { filename: 'ae-host.jsx' })
  const h = {
    ctx, fake, app: fake.app, world: fake.world,
    get undoStack() { return fake.undoStack },
    raw(fn, args) {
      const out = vm.runInContext('aeDispatch(' + JSON.stringify(fn) + ', ' + JSON.stringify(JSON.stringify(args === undefined ? {} : args)) + ')', ctx)
      if (!opts.allowUnbalanced) fake.assertBalanced()
      return out
    },
    call(fn, args) { return JSON.parse(h.raw(fn, args)) },
    expectOk(fn, args) { const r = h.call(fn, args); if (!r.success) throw new Error(fn + ' failed: ' + r.error); return r.data },
    expectErr(fn, args) { const r = h.call(fn, args); if (r.success) throw new Error(fn + ' should have failed'); return r.error },
    batch(steps, stopOnError = true, label) {
      const out = vm.runInContext('aeBatch(' + JSON.stringify(JSON.stringify(steps.map(([fn, a]) => ({ fn, args: a || {} })))) + ', ' + String(stopOnError) + (label ? ', ' + JSON.stringify(label) : '') + ')', ctx)
      if (!opts.allowUnbalanced) fake.assertBalanced()
      return JSON.parse(out)
    },
    run(code) { return vm.runInContext(code, ctx) },     // evaluate ExtendScript in the host realm (a test probe)
  }
  return h
}

module.exports = hostSource
module.exports.hostSource = hostSource
module.exports.load = load
module.exports.HOST_DIR = HOST_DIR
