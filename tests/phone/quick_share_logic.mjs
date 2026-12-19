// Phone quick actions and share: the pure logic of quick.js, share.js and share-sw.js (no DOM, no network).
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)
const Q = await import('../../phone/web/quick.js')
const S = await import('../../phone/web/share.js')
const SW = require('../../phone/web/share-sw.js')
let n = 0
const test = (name, fn) => Promise.resolve(fn()).then(() => { n++; console.log('ok', name) })
const file = (name, type, size) => ({ name, type, size })

await test('quick: move, add, edit, remove keep ids and bounds', () => {
  const l = Q.DEFAULTS
  assert.deepEqual(Q.moveItem(l, 0, -1).map(a => a.id), l.map(a => a.id), 'cannot move the first one earlier')
  assert.deepEqual(Q.moveItem(l, l.length - 1, 1).map(a => a.id), l.map(a => a.id))
  assert.equal(Q.moveItem(l, 1, -1)[0].id, 'timer')
  assert.equal(l[0].id, 'weather', 'input untouched')
  const added = Q.applyDraft(l, { id: '', label: ' Lamp ', prompt: ' lights off ', icon: 'bolt', hue: Q.HUES[0] })
  assert.equal(added.length, 7)
  assert.equal(added[6].label, 'Lamp')
  assert.equal(added[6].id, undefined, 'the PC makes the id')
  const edited = Q.applyDraft(l, { id: 'timer', label: 'Tea', prompt: 'Set a 4 minute timer', icon: 'timer', hue: Q.HUES[1] })
  assert.equal(edited[1].label, 'Tea'); assert.equal(edited.length, 6)
  assert.equal(Q.removeItem(l, 'timer').length, 5)
  const full = Array.from({ length: Q.MAX_ACTIONS }, (_, i) => ({ id: 'a' + i }))
  assert.equal(Q.applyDraft(full, { id: '', label: 'x', prompt: 'y', icon: 'bolt', hue: Q.HUES[0] }).length, Q.MAX_ACTIONS)
})

await test('quick: draft validation messages', () => {
  assert.match(Q.validateDraft({ label: ' ', prompt: 'x' }), /name/i)
  assert.match(Q.validateDraft({ label: 'x', prompt: '' }), /say what/i)
  assert.match(Q.validateDraft({ label: 'x'.repeat(25), prompt: 'y' }), /24/)
  assert.match(Q.validateDraft({ label: 'x', prompt: 'y'.repeat(501) }), /500/)
  assert.equal(Q.validateDraft({ label: 'ok', prompt: 'fine' }), '')
})

await test('quick: defaults, hues and icons match the PC side', () => {
  assert.equal(Q.DEFAULTS.length, 6)
  assert.equal(Q.HUES.length, 6)
  for (const a of Q.DEFAULTS) { assert.ok(Q.ICON_NAMES.includes(a.icon)); assert.ok(Q.HUES.includes(a.hue)) }
  // every icon the picker offers is either drawn here or already in the shell
  const shell = ['bolt', 'bell', 'link', 'mic', 'download', 'info', 'add', 'check', 'close', 'back', 'trash', 'share', 'chevron', 'refresh']
  for (const n of Q.ICON_NAMES) assert.ok(n in Q.EXTRA_ICONS || shell.includes(n), n)
  for (const d of Object.values(Q.EXTRA_ICONS)) assert.match(d, /^M[^"]+$/)
})

await test('quick: installIcons never overwrites the shell icons', () => {
  const ICONS = { bolt: 'SHELL' }
  Q.installIcons({ ui: { ICONS } })
  assert.equal(ICONS.bolt, 'SHELL'); assert.ok(ICONS.weather)
})

await test('quick: signed requests refuse to run unpaired and report an unreachable PC as status 0', async () => {
  assert.equal((await Q.apiRequest({ identity: null }, 'GET', '/api/quick')).status, 0)
  assert.match(Q.errorText({ status: 0 }), /not reachable/)
  assert.equal(Q.errorText({ status: 409, data: { error: 'Nimbus is busy.' } }), 'Nimbus is busy.')
})

await test('share: only http(s) links, found inside text too', () => {
  for (const bad of ['javascript:alert(1)', 'data:text/html,hi', 'file:///etc/passwd', 'ftp://x.y/z', '//evil.com', 'http://']) assert.equal(S.normalizeUrl(bad), '', bad)
  assert.equal(S.findUrl('', 'Look at this https://example.com/a?b=1#frag nice'), 'https://example.com/a?b=1')
  assert.deepEqual(S.splitPasted('https://example.com/x'), { url: 'https://example.com/x', text: '' })
  const mixed = S.splitPasted('see https://example.com/x for details')
  assert.equal(mixed.url, 'https://example.com/x'); assert.match(mixed.text, /details/)
  assert.deepEqual(S.splitPasted('   '), { url: '', text: '' })
  assert.equal(S.cleanText('a‮b\u0000c', 10), 'abc')
})

await test('share: suggestions follow what was shared', () => {
  assert.deepEqual(S.suggestFor(['link']), ['summarize', 'open', 'remind', 'note'])
  assert.deepEqual(S.suggestFor(['image']), ['describe', 'read', 'save', 'note'])
  assert.equal(S.suggestFor(['link', 'image']).length, 4)
  assert.deepEqual(S.suggestFor(['link', 'image']).slice(0, 2), ['summarize', 'open'], 'first kind leads')
  assert.ok(S.suggestFor([]).length > 0)
  assert.deepEqual(S.kindsOf({ url: 'u', text: 't', files: [file('a.jpg', 'image/jpeg', 1), file('b.pdf', 'application/pdf', 1)] }), ['link', 'text', 'image', 'pdf'])
  for (const ids of Object.values(S.SUGGEST)) for (const id of ids) assert.ok(S.ACTIONS[id], id)
})

await test('share: file checks match the PC caps', () => {
  assert.equal(S.checkFile(file('a.jpg', 'image/jpeg', 100), []), '')
  assert.equal(S.checkFile(file('a.jpg', '', 100), []), '', 'Android often gives no type; the extension decides')
  assert.equal(S.checkFile(file('a.mp4', 'video/mp4', 100), []), 'type')
  assert.equal(S.checkFile(file('a.bin', 'application/octet-stream', 100), []), 'type')
  assert.equal(S.checkFile(file('a.jpg', 'image/jpeg', 0), []), 'empty')
  assert.equal(S.checkFile(file('a.pdf', 'application/pdf', S.LIMITS.file + 1), []), 'size')
  const six = Array.from({ length: 6 }, () => file('x.png', 'image/png', 10))
  assert.equal(S.checkFile(file('a.png', 'image/png', 10), six), 'count')
  const heavy = [file('a.pdf', 'application/pdf', S.LIMITS.file), file('b.pdf', 'application/pdf', S.LIMITS.file)]
  assert.equal(S.checkFile(file('c.pdf', 'application/pdf', 1024), heavy), 'size', 'total cap')
  assert.match(S.rejectedNote([{ name: 'a', reason: 'type' }]), /1 file was left out.*Pictures, PDFs/)
  assert.equal(S.rejectedNote([]), '')
})

await test('share: expiry and display helpers', () => {
  assert.equal(S.isExpired({ created: 1000 }, 1000 + S.TTL_MS - 1), false)
  assert.equal(S.isExpired({ created: 1000 }, 1000 + S.TTL_MS + 1), true)
  assert.equal(S.isExpired(undefined), true)
  assert.equal(S.hostOf('https://www.example.com/a/b?x=1'), 'example.com')
  assert.equal(S.pathOf('https://example.com/'), '')
  assert.equal(S.humanSize(500), '1 KB'); assert.equal(S.humanSize(3 * 1048576), '3.0 MB')
})

await test('share: the upload is one multipart form whose bytes are what gets signed', async () => {
  const rec = { title: 'T', text: 'hello', url: 'https://example.com/', files: [{ blob: new Blob([new Uint8Array([1, 2, 3])], { type: 'image/png' }), name: 'p.png', size: 3 }] }
  const { blob, contentType } = await S.formToBlob(S.buildForm(rec, { action: 'summarize' }))
  assert.match(contentType, /^multipart\/form-data; boundary=/)
  const text = Buffer.from(await blob.arrayBuffer()).toString('latin1')
  for (const part of ['name="title"', 'name="text"', 'name="url"', 'name="action"', 'name="files"; filename="p.png"']) assert.ok(text.includes(part), part)
  assert.ok(!text.includes('name="prompt"'))
  const p = await S.formToBlob(S.buildForm({ text: 'x', files: [] }, { prompt: 'do it' }))
  assert.ok(Buffer.from(await p.blob.arrayBuffer()).toString().includes('name="prompt"'))
})

await test('share-sw: keeps text, link and good files; says why others were left out', () => {
  const big = file('big.pdf', 'application/pdf', SW.LIMITS.file + 1)
  const plan = SW.planStash([
    ['title', ' Pasta '], ['text', 'Look‮ at this'], ['url', 'https://example.com/p'],
    ['media', file('a.jpg', 'image/jpeg', 10)], ['media', file('clip.mp4', 'video/mp4', 10)], ['media', big],
    ['media', file('note.txt', '', 5)], ['media', file('empty.png', 'image/png', 0)],
  ])
  assert.equal(plan.title, 'Pasta'); assert.equal(plan.text, 'Look at this'); assert.equal(plan.url, 'https://example.com/p')
  assert.deepEqual(plan.files.map(f => f.name), ['a.jpg', 'note.txt'])
  assert.deepEqual(plan.rejected.map(r => [r.name, r.reason]), [['clip.mp4', 'type'], ['big.pdf', 'size']])
  assert.equal(SW.empty(plan), false)
  assert.equal(SW.empty(SW.planStash([['title', 'only a title']])), true)
})

await test('share-sw: caps on count and total size', () => {
  const many = Array.from({ length: 8 }, (_, i) => ['f', file('f' + i + '.png', 'image/png', 10)])
  const plan = SW.planStash(many)
  assert.equal(plan.files.length, SW.LIMITS.files); assert.equal(plan.rejected.length, 2)
  assert.equal(plan.rejected[0].reason, 'count')
  const tot = SW.planStash([1, 2, 3].map(i => ['f', file(i + '.pdf', 'application/pdf', 10 * 1024 * 1024)]))
  assert.equal(tot.files.length, 2); assert.equal(tot.rejected[0].reason, 'size')
})

await test('share-sw and share.js agree on limits and the stash name', () => {
  assert.deepEqual(SW.LIMITS, S.LIMITS)
  assert.equal(SW.TTL_MS, S.TTL_MS)
})

console.log(n + ' passed')
