// The panel (integrations/premiere/panel/src/panel.js) run in a vm with a fake CEP/node environment:
// which address and port it binds, the warning for a non-loopback bind, and that it refuses to serve without a token.
const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path'), assert = require('node:assert/strict')
const crypto = require('node:crypto')
const ROOT = path.resolve(__dirname, '..', 'integrations', 'premiere', 'panel')
const SRC = fs.readFileSync(path.join(ROOT, 'src', 'panel.js'), 'utf8')
const loader = require(path.join(ROOT, 'src', 'host-loader.js'))
const HOME = '/home/test', TOKEN = 'a'.repeat(64)

function element() {
    const el = { className: '', textContent: '', innerHTML: '', style: {}, children: [], title: '', dataset: {},
        appendChild(c) { this.children.push(c); return c }, addEventListener() {}, removeChild() {}, setAttribute() {},
        classList: { add() {}, remove() {}, toggle() {} }, scrollTop: 0, scrollHeight: 0, firstChild: null }
    return el
}

function boot({ files = {}, env = {} } = {}) {
    const store = Object.assign({}, files), servers = [], logs = [], writes = []
    const fsStub = {
        existsSync: p => p in store || Object.keys(store).some(k => k.startsWith(p + '/')),
        readFileSync: p => { if (!(p in store)) throw new Error('ENOENT ' + p); return store[p] },
        writeFileSync: (p, d) => { store[p] = d; writes.push(p) },
        mkdirSync() {}, chmodSync() {},
    }
    class Server {
        constructor(opts) { this.opts = opts; servers.push(this); this.handlers = {} }
        on(name, fn) { this.handlers[name] = fn }
        close() {}
    }
    const els = {}
    const document = { readyState: 'complete', documentElement: { setAttribute() {} },
        getElementById: id => els[id] || (els[id] = element()), createElement: () => element(),
        createTextNode: text => ({ textContent: text }),
        addEventListener() {} }
    const fakeRequire = name => {
        if (name === 'ws') return { Server }
        if (name === 'fs') return fsStub
        if (name === 'os') return { homedir: () => HOME }
        if (name === 'path') return path.posix
        if (name === 'crypto') return crypto
        if (name.endsWith('host-loader.js')) return loader
        throw new Error('unexpected require ' + name)
    }
    const ctx = {
        require: fakeRequire, document, console, Buffer, setTimeout() { return 1 }, clearTimeout() {}, setInterval() { return 1 },
        clearInterval() {}, Date, JSON, Math, Object, Array, String, Number, parseInt, isNaN, Error, Set, RegExp,
        window: { addEventListener() {} }, localStorage: { getItem() { return null }, setItem() {} },
        SystemPath: { EXTENSION: 'EXT' },
        CSInterface: class {
            getSystemPath() { return '/ext' }
            getCurrentApiVersion() { return { major: 11 } }
            getHostEnvironment() { return { appName: 'PPRO' } }
            evalScript(s, cb) { if (cb) cb('{"success":true}') }
            addEventListener() {}
        },
        process: { env, platform: 'linux', on() {}, versions: {} },
    }
    ctx.window.document = document
    vm.createContext(ctx)
    vm.runInContext(SRC, ctx)
    const logLines = () => (els['log-area'] ? els['log-area'].children : []).map(e => e.children.map(c => c.textContent).join(''))
    return { servers, els, store, writes, logLines }
}

const cfg = file => ({ [HOME + '/.nimbus/premiere.json']: JSON.stringify(file) })
const token = { [HOME + '/.nimbus/premiere-token']: TOKEN + '\n' }
const verify = (server, headers) => new Promise(resolve => server.opts.verifyClient({ origin: headers.origin || '', req: { headers } }, (ok, code) => resolve({ ok, code })))

;(async () => {
    // default: loopback, port 9811, no warning
    let p = boot({ files: token })
    assert.equal(p.servers.length, 1)
    assert.equal(p.servers[0].opts.host, '127.0.0.1')
    assert.equal(p.servers[0].opts.port, 9811)
    assert.equal(p.els['port-display'].textContent, '127.0.0.1:9811')
    assert.ok(!p.logLines().some(l => /WARNING/.test(l)))

    // the config file picks bind and port; the UI shows both; a plain warning line is logged
    p = boot({ files: Object.assign({}, token, cfg({ bind: '100.64.1.2', port: 9900 })) })
    assert.equal(p.servers[0].opts.host, '100.64.1.2')
    assert.equal(p.servers[0].opts.port, 9900)
    assert.equal(p.els['port-display'].textContent, '100.64.1.2:9900')
    assert.ok(p.logLines().some(l => /WARNING: the panel listens on 100\.64\.1\.2:9900, not loopback/.test(l)))

    // 0.0.0.0 only when asked for explicitly; environment beats the file
    p = boot({ files: Object.assign({}, token, cfg({ bind: '100.64.1.2' })), env: { NIMBUS_PREMIERE_BIND: '0.0.0.0', NIMBUS_PREMIERE_PORT: '9955' } })
    assert.equal(p.servers[0].opts.host, '0.0.0.0')
    assert.equal(p.servers[0].opts.port, 9955)

    // loopback alias is not a warning
    p = boot({ files: Object.assign({}, token, cfg({ bind: '127.0.0.2' })) })
    assert.equal(p.servers[0].opts.host, '127.0.0.2')
    assert.ok(!p.logLines().some(l => /WARNING/.test(l)))

    // a hostname is refused (no silent lookup): no server starts
    p = boot({ files: Object.assign({}, token, cfg({ bind: 'laptop.local' })) })
    assert.equal(p.servers.length, 0)
    assert.ok(p.logLines().some(l => /bind must be an IP address/.test(l)))

    // token missing: beyond loopback the panel refuses and writes nothing
    p = boot({ files: cfg({ bind: '0.0.0.0' }) })
    assert.equal(p.servers.length, 0)
    assert.deepEqual(p.writes, [])
    assert.ok(p.logLines().some(l => /no token at .*premiere-token/.test(l)))
    assert.equal(p.els['status-label'].textContent, 'Auth failed')

    // token too short: refused in every mode
    p = boot({ files: { [HOME + '/.nimbus/premiere-token']: 'short\n' } })
    assert.equal(p.servers.length, 0)

    // token missing on loopback: created (as before), file written once
    p = boot({})
    assert.equal(p.servers.length, 1)
    assert.equal(p.writes.length, 1)

    // every connection needs the token, and a browser origin is refused even with it
    p = boot({ files: Object.assign({}, token, cfg({ bind: '0.0.0.0' })) })
    const s = p.servers[0]
    assert.equal((await verify(s, { authorization: 'Bearer ' + TOKEN })).ok, true)
    assert.equal((await verify(s, {})).ok, false)
    assert.equal((await verify(s, { authorization: 'Bearer wrong' })).ok, false)
    assert.equal((await verify(s, { authorization: 'Bearer ' })).ok, false)
    const browser = await verify(s, { authorization: 'Bearer ' + TOKEN, origin: 'https://evil.example' })
    assert.deepEqual(browser, { ok: false, code: 403 })

    // host-loader resolution on its own: port precedence env > ~/.nimbus > extension config.json > default
    const read = files => f => files[f] || {}
    const r = (env, files) => loader.resolvePanelConfig({ env, readJson: read(files), configPath: 'home.json', extensionConfigPath: 'ext.json' })
    assert.equal(r({}, {}).port, 9811)
    assert.equal(r({}, { 'ext.json': { port: 9801 } }).port, 9801)
    assert.equal(r({}, { 'ext.json': { port: 9801 }, 'home.json': { port: 9802 } }).port, 9802)
    assert.equal(r({ BRIDGE_CEP_WS_PORT: '9803' }, { 'home.json': { port: 9802 } }).port, 9803)
    assert.equal(r({ NIMBUS_PREMIERE_PORT: 'abc' }, { 'home.json': { port: 99999 } }).port, 9811)
    assert.equal(r({}, { 'home.json': { bind: '::1' } }).loopback, true)
    assert.equal(r({}, { 'home.json': { bind: 'fd7a:115c::1' } }).loopback, false)
    assert.equal(r({}, { 'home.json': { bind: '300.1.1.1' } }).error.length > 0, true)
    assert.equal(r({}, { 'home.json': { bind: 'localhost' } }).bind, '127.0.0.1')
    console.log('premiere_panel_host: ok')
})().catch(e => { console.error(e); process.exit(1) })
