// shell/BgFormat.js: the words on the background-work pills and tiles.
const vm = require('node:vm')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const src = fs.readFileSync(path.join(__dirname, '..', 'shell', 'BgFormat.js'), 'utf8').replace(/^\.pragma library.*$/m, '')
const F = {}
vm.runInNewContext(src + '\nthis.F = { every, nextTime, stamp, ago, pillValue, stateWord, lastLine, secs }', F)
const f = F.F
const NOW = new Date(2026, 11, 19, 21, 0, 0).getTime() / 1000

assert.equal(f.every(300), 'every 5 min')
assert.equal(f.every(30), 'every 30 s')
assert.equal(f.every(7200), 'every 2 h')
assert.equal(f.every(5400), 'every 90 min')
assert.equal(f.nextTime(new Date(2026, 11, 19, 22, 0).getTime(), NOW), '10:00 PM')
assert.equal(f.nextTime(new Date(2026, 11, 19, 0, 5).getTime(), NOW), '12:05 AM')
assert.match(f.nextTime(new Date(2026, 11, 21, 9, 30).getTime(), NOW), /^Mon 9:30 AM$/)
assert.equal(f.stamp(new Date(2026, 11, 19, 22, 1).getTime()), '22:01')
assert.equal(f.ago((NOW - 190) * 1000, NOW), '3 min ago')
assert.equal(f.ago((NOW - 5) * 1000, NOW), 'just now')

const at = h => new Date(2026, 11, 19, h, 0).getTime()
assert.equal(f.pillValue({ kind: 'job', state: 'running', percent: 62 }, NOW), '62%')
assert.equal(f.pillValue({ kind: 'job', state: 'waiting' }, NOW), 'Waiting')
assert.equal(f.pillValue({ kind: 'loop', state: 'waiting', every_s: 300 }, NOW), 'every 5 min')
assert.equal(f.pillValue({ kind: 'loop', state: 'running' }, NOW), 'Running')
assert.equal(f.pillValue({ kind: 'schedule', state: 'waiting', next_at: at(22) }, NOW), 'Next  ·  10:00 PM')
assert.equal(f.pillValue({ kind: 'schedule', state: 'failed', last: { ok: false, at: new Date(2026, 11, 19, 22, 1).getTime() } }, NOW), 'Failed  ·  22:01')
assert.equal(f.pillValue({ kind: 'loop', state: 'paused', every_s: 60 }, NOW), 'Paused')

assert.equal(f.lastLine({ kind: 'loop', state: 'waiting', last: { ok: true, at: (NOW - 190) * 1000 } }, NOW), 'last  ·  ok 3 min ago')
assert.equal(f.lastLine({ kind: 'schedule', state: 'failed', last: { ok: false, at: 1, reason: 'Spotify is not open.' } }, NOW), 'Spotify is not open.')
assert.equal(f.lastLine({ kind: 'schedule', state: 'failed' }, NOW), 'It did not finish.')
assert.equal(f.secs(1.8e12), 1.8e9)
assert.equal(f.secs(1.8e9), 1.8e9)
console.log('bg_format ok')
