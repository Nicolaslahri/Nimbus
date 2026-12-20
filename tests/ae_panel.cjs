// The CEP panel (src/panel.js) run in a vm with a fake document, fake CSInterface and the real ws library:
// bind address and port, bearer token, browser-origin refusal, evalCommand -> aeDispatch, error mapping.
// Real CEP/After Effects behavior (evalScript timing, panel visibility) is covered by tools/smoke_checks/ae_setup.py.
const vm = require('node:vm')
const fs = require('node:fs')
const os = require('node:os')
const net = require('node:net')
const path = require('node:path')
const assert = require('node:assert/strict')
const { createRequire } = require('node:module')

const PANEL = path.join(__dirname, '..', 'integrations', 'aftereffects', 'panel')
const SRC = fs.readFileSync(path.join(PANEL, 'src', 'panel.js'), 'utf8')
const nodeRequire = createRequire(path.join(PANEL, 'src', 'panel.js'))
const WebSocket = nodeRequire('ws')
const TOKEN = 'a1'.repeat(32)

const freePort = () => new Promise((res) => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)) }) })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'ae-panel-'))

function el() {
  const e = { style: {}, children: [], classList: { toggle() {}, add() {}, remove() {} }, textContent: '', className: '', title: '', innerHTML: '',
    checked: false, scrollTop: 0, scrollHeight: 0, firstChild: null, addEventListener() {}, setAttribute() {},
    appendChild(c) { e.children.push(c) }, removeChild() { e.children.shift() } }
  return e
}

// Boot the panel. opts: env, scripts responder, fakeWs (capture constructor options instead of listening)
function boot(opts = {}) {
  const scripts = []
  const handlers = {}
  const captured = []
  class CSInterface {
    getSystemPath() { return PANEL }
    getCurrentApiVersion() { return { major: 11 } }
    getHostEnvironment() { return { appName: 'AEFT' } }
    openURLInDefaultBrowser() {}
    evalScript(script, cb) {
      scripts.push(script)
      const out = (opts.respond || (() => '{"success":true}'))(script)
      setImmediate(() => cb(out))
    }
  }
  const req = (name) => {
    if (name === 'ws' && opts.fakeWs) return { Server: class { constructor(o) { captured.push(o); this.clients = new Set() } on() {} close() {} } }
    return nodeRequire(name)
  }
  const proc = { env: Object.assign({}, opts.env), platform: process.platform, on() {} }
  const sandbox = {
    require: req, process: proc, Buffer, setTimeout, clearTimeout, setInterval, clearInterval, console,
    CSInterface, SystemPath: { EXTENSION: 'ext' },
    document: { readyState: 'complete', getElementById: () => el(), createElement: () => el(), createTextNode: (t) => ({ t }), documentElement: el(), addEventListener() {} },
    window: { addEventListener(ev, fn) { handlers[ev] = fn } },
    localStorage: { getItem: () => null, setItem() {} },
  }
  vm.runInContext(SRC, vm.createContext(sandbox))
  return { scripts, captured, close: () => handlers.unload && handlers.unload() }
}

function env(extra = {}) {
  const dir = tmp()
  const tokenFile = path.join(dir, 'token')
  fs.writeFileSync(tokenFile, TOKEN + '\n')
  return Object.assign({ NIMBUS_AE_TOKEN_FILE: tokenFile, NIMBUS_AE_CONFIG: path.join(dir, 'aftereffects.json') }, extra)
}

function open(port, headers) {
  return new Promise((resolve) => {
    const ws = new WebSocket(`ws://127.0.0.1:${port}`, { headers })
    ws.once('open', () => resolve({ ws }))
    ws.once('unexpected-response', (_req, res) => { resolve({ status: res.statusCode }); res.resume() })
    ws.once('error', () => resolve({ status: 0 }))
  })
}
const ask = (ws, msg) => new Promise((resolve) => { ws.once('message', (d) => resolve(JSON.parse(d.toString()))); ws.send(JSON.stringify(msg)) })

let n = 0
const tests = []
const test = (name, fn) => tests.push([name, fn])

test('defaults: 127.0.0.1:9812', async () => {
  const b = boot({ env: env(), fakeWs: true })
  assert.equal(b.captured[0].port, 9812)
  assert.equal(b.captured[0].host, '127.0.0.1')
  assert.equal(typeof b.captured[0].verifyClient, 'function')
  b.close()
})

test('config file sets port and bind; environment wins', async () => {
  const e = env()
  fs.writeFileSync(e.NIMBUS_AE_CONFIG, JSON.stringify({ port: 9900, bind: '192.168.0.50' }))
  let b = boot({ env: e, fakeWs: true })
  assert.equal(b.captured[0].port, 9900); assert.equal(b.captured[0].host, '192.168.0.50'); b.close()
  b = boot({ env: Object.assign({}, e, { NIMBUS_AE_PORT: '9911', NIMBUS_AE_BIND: '127.0.0.1' }), fakeWs: true })
  assert.equal(b.captured[0].port, 9911); assert.equal(b.captured[0].host, '127.0.0.1'); b.close()
  fs.writeFileSync(e.NIMBUS_AE_CONFIG, '{broken')                       // a broken file falls back to the defaults
  b = boot({ env: e, fakeWs: true })
  assert.equal(b.captured[0].port, 9812); b.close()
  fs.writeFileSync(e.NIMBUS_AE_CONFIG, JSON.stringify({ port: 99999 }))  // an impossible port too
  b = boot({ env: e, fakeWs: true })
  assert.equal(b.captured[0].port, 9812); b.close()
})

test('token: refused without it, with a wrong one, and for browser origins', async () => {
  const port = await freePort()
  const b = boot({ env: env({ NIMBUS_AE_PORT: String(port) }) })
  await sleep(100)
  assert.equal((await open(port, {})).status, 401)
  assert.equal((await open(port, { Authorization: 'Bearer ' + 'b2'.repeat(32) })).status, 401)
  assert.equal((await open(port, { Authorization: 'Bearer ' + TOKEN, Origin: 'http://evil.example' })).status, 403)
  const ok = await open(port, { Authorization: 'Bearer ' + TOKEN })
  assert.ok(ok.ws); ok.ws.close()
  b.close()
})

test('token file is created when missing, and a short one is refused', async () => {
  const e = env(); const f = e.NIMBUS_AE_TOKEN_FILE
  fs.rmSync(f)
  const port = await freePort()
  let b = boot({ env: Object.assign(e, { NIMBUS_AE_PORT: String(port) }) })
  await sleep(100)
  const made = fs.readFileSync(f, 'utf8').trim()
  assert.match(made, /^[0-9a-f]{64}$/)
  assert.ok((await open(port, { Authorization: 'Bearer ' + made })).ws.close() === undefined)
  b.close()
  fs.writeFileSync(f, 'short\n')
  const p2 = await freePort()
  b = boot({ env: Object.assign({}, e, { NIMBUS_AE_PORT: String(p2) }) })
  await sleep(100)
  assert.equal((await open(p2, { Authorization: 'Bearer short' })).status, 0)   // nothing listens: "Auth failed"
  b.close()
})

test('commands: ping, evalCommand -> aeDispatch, errors', async () => {
  const port = await freePort()
  const b = boot({
    env: env({ NIMBUS_AE_PORT: String(port) }),
    respond: (s) => {
      if (s === 'ping()') return '{"success":true,"data":{"ae_running":true}}'
      if (s.includes('aeDispatch("aeSetupProbe"')) return '{"success":true,"data":{"version":26}}'
      if (s.includes('aeDispatch("aeFails"')) return '{"success":false,"error":"nothing selected"}'
      if (s.includes('aeDispatch("aeCrash"')) return 'EvalScript error.'
      if (s.includes('aeDispatch("aeText"')) return 'plain text'
      return '{"success":true}'
    },
  })
  await sleep(100)
  // startup loaded core.jsx, then the bundled host and checks for aeDispatch
  assert.match(b.scripts[0], /host\/core\.jsx/); assert.match(b.scripts[0], /required functions: ping/)
  assert.match(b.scripts[1], /host\/aftereffects\.jsx/); assert.match(b.scripts[1], /aeDispatch/)
  const { ws } = await open(port, { Authorization: 'Bearer ' + TOKEN })
  assert.deepEqual(await ask(ws, { action: 'ping', params: {}, requestId: 'r1' }), { requestId: 'r1', success: true, result: { ae_running: true } })
  const probe = await ask(ws, { action: 'evalCommand', params: { function_name: 'aeSetupProbe', args_json: '{}' }, requestId: 'r2' })
  assert.deepEqual(probe, { requestId: 'r2', success: true, result: { version: 26 } })
  const dispatch = b.scripts[b.scripts.length - 1]
  assert.match(dispatch, /aeDispatch\("aeSetupProbe","\{\}"\)/)
  assert.ok(dispatch.indexOf('aftereffects.jsx') > 0)                      // loads the host file when aeDispatch is missing
  const failed = await ask(ws, { action: 'evalCommand', params: { function_name: 'aeFails', args_json: '{}' }, requestId: 'r3' })
  assert.deepEqual(failed, { requestId: 'r3', success: false, error: 'nothing selected' })
  const crash = await ask(ws, { action: 'evalCommand', params: { function_name: 'aeCrash' }, requestId: 'r4' })
  assert.equal(crash.success, false); assert.match(crash.error, /ExtendScript evaluation error/)
  const text = await ask(ws, { action: 'evalCommand', params: { function_name: 'aeText' }, requestId: 'r5' })
  assert.deepEqual(text, { requestId: 'r5', success: true, result: 'plain text' })
  ws.close(); b.close()
})

test('no Premiere command table; bad messages are refused', async () => {
  const port = await freePort()
  const b = boot({ env: env({ NIMBUS_AE_PORT: String(port) }) })
  await sleep(100)
  const { ws } = await open(port, { Authorization: 'Bearer ' + TOKEN })
  const before = b.scripts.length
  for (const action of ['getProjectState', 'createSequence', 'importMedia', 'exportSequence'])
    assert.match((await ask(ws, { action, params: {}, requestId: 'x' + action })).error, /Unknown action/)
  assert.equal(b.scripts.length, before)                                   // nothing reached ExtendScript
  assert.match((await ask(ws, { action: 'bad action!', params: {}, requestId: 'y' })).error, /Invalid 'action'/)
  assert.match((await ask(ws, { action: 'ping', params: [], requestId: 'y' })).error, /Invalid 'params'/)
  assert.match((await ask(ws, { action: 'ping', params: {} })).error, /Invalid 'requestId'/)
  // a function name that is not an identifier never becomes script text
  const inj = await ask(ws, { action: 'evalCommand', params: { function_name: 'x);evil(', args_json: '{}' }, requestId: 'z' })
  assert.equal(inj.success, false); assert.match(inj.error, /Failed to build script/)
  assert.equal(b.scripts.length, before)
  ws.close(); b.close()
})

tests.push(['dispatch script escapes line separators', () => {
  const loader = require('../integrations/aftereffects/panel/src/host-loader.js')
  const script = loader.buildDispatchScript('C:\\x\\a.jsx', 'aeText', JSON.stringify({ t: 'a\u2028b\u2029c' }))
  assert.ok(!/[\u2028\u2029]/.test(script), 'U+2028/9 must not appear raw in an ExtendScript string literal')
}])

;(async () => {
  for (const [name, fn] of tests) { await fn(); n++; console.log('ok', name) }
  console.log(`${n} passed`)
  process.exit(0)
})().catch((e) => { console.error(e); process.exit(1) })
