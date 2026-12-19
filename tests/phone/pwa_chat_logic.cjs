// Phone PWA chat logic: feed (idempotent replay), outbox (10 min expiry), link, status words.
const assert = require('node:assert/strict')
const { createFeed, createOutbox, createLink, OUTBOX_TTL_MS } = require('../../phone/web/feed.js')
const { describe, isBusy } = require('../../phone/web/status.js')
let n = 0
const test = (name, fn) => { fn(); n++; console.log('ok', name) }

test('step/say/result build one turn', () => {
  const f = createFeed({ now: () => 1000 })
  f.apply({ t: 'task_start', seq: 1, task: 'a', text: 'do it' })
  f.apply({ t: 'step', seq: 2, task: 'a', n: 1, title: 'one', status: 'running' })
  f.apply({ t: 'step', seq: 3, task: 'a', n: 2, title: 'two', status: 'running' })
  const t = f.turns[0]
  assert.equal(t.items[0].status, 'done', 'earlier running step finished when next starts')
  assert.equal(f.currentStep().title, 'two')
  f.apply({ t: 'say', seq: 4, text: 'hi' })
  f.apply({ t: 'result', seq: 5, text: 'ok' })
  assert.equal(t.status, 'done')
  assert.deepEqual(t.items.map(i => i.kind), ['step', 'step', 'say', 'result'])
  assert.ok(t.items.filter(i => i.kind === 'step').every(i => i.status === 'done'))
  assert.equal(f.status, 'idle', 'result without busy state leaves status alone')
})

test('replay is idempotent by seq, including out-of-order late frames', () => {
  const f = createFeed()
  const frames = [1, 2, 3, 4].map(seq => ({ t: 'say', seq, text: 's' + seq }))
  frames.forEach(x => f.apply(x))
  frames.forEach(x => assert.equal(f.apply(x).applied, false))
  assert.equal(f.turns[0].items.length, 4)
  assert.equal(f.lastSeq, 4)
  f.apply({ t: 'say', seq: 8, text: 's8' })
  assert.equal(f.apply({ t: 'say', seq: 6, text: 's6' }).applied, true, 'unseen gap frame still applies')
  assert.equal(f.apply({ t: 'say', seq: 6, text: 's6' }).applied, false)
  assert.equal(f.lastSeq, 8)
})

test('step update by n changes in place', () => {
  const f = createFeed()
  f.apply({ t: 'step', seq: 1, n: 1, title: 'a', status: 'running' })
  f.apply({ t: 'step', seq: 2, n: 1, status: 'failed' })
  assert.equal(f.turns[0].items.length, 1)
  assert.equal(f.turns[0].items[0].status, 'failed')
  assert.equal(f.turns[0].items[0].title, 'a')
})

test('events route to their task id, else newest open task', () => {
  const f = createFeed()
  f.apply({ t: 'task_start', task: 'a', text: 'A' }); f.apply({ t: 'task_start', task: 'b', text: 'B' })
  f.apply({ t: 'say', task: 'a', text: 'for a' }); f.apply({ t: 'say', text: 'for b' })
  assert.equal(f.turns.find(t => t.id === 'a').items[0].text, 'for a')
  assert.equal(f.turns.find(t => t.id === 'b').items[0].text, 'for b')
})

test('error closes turn as failed and status error; result closes busy status', () => {
  const f = createFeed()
  f.apply({ t: 'task_start', task: 'a', text: 'A' }); f.apply({ t: 'step', n: 1, title: 'x', status: 'running' }); f.apply({ t: 'state', state: 'acting' })
  f.apply({ t: 'error', text: 'boom' })
  assert.equal(f.turns[0].status, 'failed'); assert.equal(f.status, 'error'); assert.equal(f.turns[0].items[0].status, 'failed')
  f.apply({ t: 'task_start', task: 'b', text: 'B' }); f.apply({ t: 'state', state: 'thinking' }); f.apply({ t: 'result', text: 'r' })
  assert.equal(f.status, 'done')
})

test('hello with new epoch clears; same epoch keeps', () => {
  const f = createFeed()
  f.apply({ t: 'hello', epoch: 'x' }); f.apply({ t: 'say', seq: 5, text: 'a' })
  f.apply({ t: 'hello', epoch: 'x' }); assert.equal(f.turns.length, 1)
  f.apply({ t: 'hello', epoch: 'y' }); assert.equal(f.turns.length, 0); assert.equal(f.lastSeq, 0)
  assert.equal(f.apply({ t: 'say', seq: 5, text: 'a' }).applied, true)
})

test('bad frames and unknown types are ignored; text is capped', () => {
  const f = createFeed()
  assert.equal(f.apply(null).applied, false); assert.equal(f.apply({}).applied, false); assert.equal(f.apply({ t: 'wat', seq: 1 }).applied, false)
  assert.equal(f.apply({ t: 'state', state: 'bogus' }).applied, false)
  f.apply({ t: 'say', text: 'x'.repeat(10000) }); assert.equal(f.turns[0].items[0].text.length, 4000)
  f.apply({ t: 'step', n: 1, title: 'x', status: 'weird' }); assert.equal(f.turns[0].items[1].status, 'running')
})

test('startTurn is idempotent so task_start and task_ack can both fire', () => {
  const f = createFeed()
  f.startTurn('c1', 'text'); f.apply({ t: 'task_start', task: 'c1', text: 'text' })
  assert.equal(f.turns.length, 1)
})

test('subscribers notified; a throwing one does not break others', () => {
  const f = createFeed(); let c = 0
  f.subscribe(() => { throw new Error('x') }); f.subscribe(() => c++)
  f.apply({ t: 'say', text: 'a' }); assert.equal(c, 1)
})

test('turn list is capped', () => {
  const f = createFeed({ maxTurns: 3 })
  for (let i = 0; i < 6; i++) f.apply({ t: 'task_start', task: 't' + i, text: '' + i })
  assert.deepEqual(f.turns.map(t => t.id), ['t3', 't4', 't5'])
})

test('outbox: queue, flush in order, ack, expiry at 10 minutes', () => {
  let t = 0; const o = createOutbox({ now: () => t })
  const a = o.add('one'), b = o.add('two')
  const sent = []; assert.equal(o.flush(x => (sent.push(x), true)), 2)
  assert.deepEqual(sent.map(x => x.text), ['one', 'two']); assert.equal(sent[0].cid, a.cid)
  assert.equal(o.get(a.cid).state, 'sent')
  assert.ok(o.ack(a.cid)); assert.equal(o.items.length, 1)
  t = OUTBOX_TTL_MS - 1; assert.equal(o.sweep().length, 0)
  t = OUTBOX_TTL_MS; assert.equal(o.sweep().length, 1); assert.equal(o.get(b.cid).state, 'expired')
  assert.equal(o.flush(() => true), 0, 'expired never sent')
  assert.ok(o.resend(b.cid)); assert.equal(o.flush(() => true), 1)
})

test('outbox: flush stops at first refused send and keeps the rest queued', () => {
  const o = createOutbox({ now: () => 0 }); o.add('a'); o.add('b')
  let k = 0; assert.equal(o.flush(() => k++ === 0), 1)
  assert.deepEqual(o.items.map(i => i.state), ['sent', 'queued'])
  o.markQueued(); assert.deepEqual(o.items.map(i => i.state), ['queued', 'queued'])
})

test('outbox persists across reloads; sent comes back queued; old items expire on sweep', () => {
  const mem = {}; const storage = { getItem: k => mem[k] || null, setItem: (k, v) => { mem[k] = v } }
  let t = 1000; const o = createOutbox({ now: () => t, storage }); o.add('keep'); o.flush(() => true)
  t += OUTBOX_TTL_MS + 5
  const o2 = createOutbox({ now: () => t, storage })
  assert.equal(o2.items[0].state, 'queued'); assert.equal(o2.sweep().length, 1)
  assert.equal(createOutbox({ storage: { getItem: () => '{not json', setItem() {} } }).items.length, 0)
})

test('link: waiting, then unreachable after 15 s, online when open', () => {
  let t = 0; const l = createLink({ now: () => t })
  assert.equal(l.state, 'waiting'); t = 14999; assert.equal(l.state, 'waiting'); t = 15000; assert.equal(l.state, 'unreachable')
  l.retry(); assert.equal(l.state, 'waiting')
  l.opened(); assert.equal(l.state, 'online')
  t = 100000; l.closed(); assert.equal(l.state, 'waiting'); t += 15000; assert.equal(l.state, 'unreachable')
})

test('status words match the bar', () => {
  assert.equal(describe('listening').label, 'Listening…'); assert.equal(describe('thinking').label, 'Thinking…')
  assert.equal(describe('acting', { step: 'Open file' }).sub, 'Open file'); assert.equal(describe('acting').label, 'Working…')
  assert.equal(describe('done').label, 'Done'); assert.equal(describe('error').tone, 'danger')
  assert.equal(describe('idle').anim, 'breathe'); assert.equal(describe('acting').tone, 'violet'); assert.equal(describe('listening').tone, 'cyan')
  assert.equal(describe('acting', { conn: 'waiting' }).label, 'Waiting for PC…')
  assert.equal(describe('acting', { conn: 'unreachable' }).label, 'PC not reachable')
  assert.ok(isBusy('thinking') && isBusy('acting') && !isBusy('idle'))
  for (const s of ['idle', 'listening', 'thinking', 'acting', 'done', 'error']) assert.ok(!/!|\p{Extended_Pictographic}/u.test(describe(s).label + describe(s).sub), 'no emoji or exclamation')
})
console.log(n + ' logic tests passed')
