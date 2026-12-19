import test from 'node:test';
import assert from 'node:assert/strict';
import { createConfirmations, requestKey } from '../../src/safety/confirm.js';

const base = (key) => ({ key, op: 'click', tabId: 1, reason: 'r', summary: 's' });

test('first check creates a pending entry, same request reuses it', () => {
  const c = createConfirmations();
  const a = c.check(base('k'));
  assert.equal(a.pass, false); assert.ok(a.created);
  const b = c.check(base('k'));
  assert.equal(b.entry.id, a.entry.id); assert.ok(!b.created);
  assert.equal(c.list().length, 1);
});

test('retry with the token passes once', () => {
  const c = createConfirmations();
  const { entry } = c.check(base('k'));
  assert.equal(c.check({ ...base('k'), token: entry.id }).pass, true);
  assert.equal(c.check({ ...base('k'), token: entry.id }).pass, false); // consumed
});

test('token for a different request does not pass', () => {
  const c = createConfirmations();
  const { entry } = c.check(base('k1'));
  const r = c.check({ ...base('k2'), token: entry.id });
  assert.equal(r.pass, false);
  assert.notEqual(r.entry.id, entry.id);
});

test('user approval in the browser lets the plain retry through, once', () => {
  const c = createConfirmations();
  const { entry } = c.check(base('k'));
  assert.equal(c.decide(entry.id, true), true);
  assert.equal(c.check(base('k')).pass, true);
  assert.equal(c.check(base('k')).pass, false);
});

test('user decline blocks the retry and the token', () => {
  const c = createConfirmations();
  const { entry } = c.check(base('k'));
  c.decide(entry.id, false);
  assert.equal(c.check({ ...base('k'), token: entry.id }).declined, true);
});

test('only the banner of the same tab can answer', () => {
  const c = createConfirmations();
  const { entry } = c.check(base('k'));
  assert.equal(c.decide(entry.id, true, 99), false);
  assert.equal(c.decide(entry.id, true, 1), true);
});

test('entries expire', () => {
  let t = 1000;
  const c = createConfirmations({ ttlMs: 60_000, now: () => t });
  const { entry } = c.check(base('k'));
  t += 60_001;
  assert.equal(c.check({ ...base('k'), token: entry.id }).pass, false);
  assert.equal(c.decide(entry.id, true), false);
});

test('request key ignores transport fields and key order, not real arguments', () => {
  assert.equal(requestKey('click', 1, { n: 3, snap: 'a', confirm: 'c_1', timeout: 5 }), requestKey('click', 1, { timeout: 9, n: 3 }));
  assert.notEqual(requestKey('click', 1, { n: 3 }), requestKey('click', 1, { n: 4 }));
  assert.notEqual(requestKey('click', 1, { n: 3 }), requestKey('click', 2, { n: 3 }));
  assert.notEqual(requestKey('type', 1, { text: 'a' }), requestKey('type', 1, { text: 'b' }));
});

test('clear drops everything', () => {
  const c = createConfirmations();
  c.check(base('k'));
  c.clear();
  assert.equal(c.size, 0);
});
