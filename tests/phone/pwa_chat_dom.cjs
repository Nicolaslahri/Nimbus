// Runs chat_harness.html in headless Chrome at phone size and checks the DOM self-test.
// Skips (exit 0, says so) when no Chrome/Chromium is installed. Uses file:// only, no network.
const { spawnSync } = require('node:child_process')
const path = require('node:path'), fs = require('node:fs'), os = require('node:os')
const bin = ['google-chrome-stable', 'google-chrome', 'chromium', 'chromium-browser'].find(b => spawnSync('which', [b]).status === 0)
if (!bin) { console.log('skip: no Chrome/Chromium found'); process.exit(0) }
const page = 'file://' + path.resolve(__dirname, 'chat_harness.html')
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'np-chrome-'))
const base = ['--headless=new', '--no-sandbox', '--disable-gpu', '--disable-extensions', '--user-data-dir=' + profile, '--window-size=390,844', '--force-device-scale-factor=2']
function run(extra) { return spawnSync(bin, base.concat(extra), { encoding: 'utf8', timeout: 60000 }) }
const r = run(['--virtual-time-budget=8000', '--dump-dom', page + '?selftest=1'])
fs.rmSync(profile, { recursive: true, force: true })
const m = /<pre id="result"[^>]*>([\s\S]*?)<\/pre>/.exec(r.stdout || '')
if (!m) { console.error('no result from page', (r.stderr || '').slice(-500)); process.exit(1) }
const res = JSON.parse(m[1].replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'))
let bad = 0
for (const c of res) { console.log(c.pass ? 'ok' : 'FAIL', c.name, c.pass ? '' : c.info || ''); if (!c.pass) bad++ }
console.log(res.length + ' dom checks, ' + bad + ' failed')
process.exit(bad ? 1 : 0)
