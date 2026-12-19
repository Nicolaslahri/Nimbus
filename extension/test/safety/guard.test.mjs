import test from 'node:test';
import assert from 'node:assert/strict';
import { createSafety, register, makeError } from '../../src/safety/index.js';
import { createStore } from '../../src/safety/store.js';

class NimbusError extends Error {
  constructor(code, message, extra = {}) { super(message); this.name = 'NimbusError'; this.code = code; Object.assign(this, extra); }
}

function setup({ url = 'https://shop.example.com/p/1', element = null, settings } = {}) {
  const data = {};
  const area = { async get(k) { return k in data ? { [k]: data[k] } : {}; }, async set(o) { Object.assign(data, o); } };
  const emitted = [];
  const hooks = [];
  const calls = [];
  const chrome = {
    runtime: { id: 'ext' },
    tabs: { async get(id) { return { id, url }; }, async query() { return [{ id: 1, url }]; } },
    scripting: {
      async executeScript({ func, args }) {
        calls.push(args?.[0]);
        // describeElement probe returns the element; indicator calls return 'ok'
        if (args && args.length === 2) return [{ result: 'ok' }];
        return [{ result: element }];
      },
    },
  };
  const api = { errors: { NimbusError }, emit: (n, d) => emitted.push([n, d]), registerHook: (k, f) => hooks.push([k, f]), runHooks: async (k, d) => { hooks.filter(([n]) => n === k).forEach(([, f]) => f(d)); } };
  const store = createStore(area);
  const safety = createSafety(api, { chrome, store });
  return { safety, store, api, emitted, calls, chrome, hooks };
}
const ctxOf = (op, args = {}, extra = {}) => ({ op, args, tabId: 1, meta: {}, ...extra });
const code = async (p) => { try { await p; return 'ok'; } catch (e) { return e.code; } };

test('allowed op passes and shows the banner', async () => {
  const { safety, calls } = setup({ element: { name: 'Next' } });
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 2 }))), 'ok');
  assert.ok(calls.length >= 1);
});

test('read-only site vetoes with site_readonly and a hint', async () => {
  const { safety } = setup({ url: 'https://netbanking.hdfcbank.com/' });
  await assert.rejects(safety.beforeOp(ctxOf('click', { n: 2 })), (e) => e.code === 'site_readonly' && /read and scroll/.test(e.hint));
  assert.equal(await code(safety.beforeOp(ctxOf('state'))), 'ok');
});

test('blocked page is blocked_by_policy', async () => {
  const { safety } = setup({ url: 'chrome://settings' });
  assert.equal(await code(safety.beforeOp(ctxOf('state'))), 'blocked_by_policy');
});

test('purchase: needs_confirm, then the token lets the retry through once', async () => {
  const { safety, emitted } = setup({ element: { name: 'Buy now' } });
  let err;
  try { await safety.beforeOp(ctxOf('click', { n: 5 })); } catch (e) { err = e; }
  assert.equal(err.code, 'needs_confirm');
  assert.match(err.confirm_id, /^c_[0-9a-f]{12}$/);
  assert.ok(err.expires_ms > 0);
  assert.equal(emitted[0][0], 'confirm');
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 5, confirm: err.confirm_id }))), 'ok');
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 5, confirm: err.confirm_id }))), 'needs_confirm');
});

test('the token does not cover a different click', async () => {
  const { safety } = setup({ element: { name: 'Buy now' } });
  let err; try { await safety.beforeOp(ctxOf('click', { n: 5 })); } catch (e) { err = e; }
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 6, confirm: err.confirm_id }))), 'needs_confirm');
});

test('approve in the banner, then plain retry works', async () => {
  const { safety } = setup({ element: { name: 'Buy now' } });
  let err; try { await safety.beforeOp(ctxOf('click', { n: 5 })); } catch (e) { err = e; }
  const wrongTab = await safety.onMessage({ type: 'nimbus.confirm', id: err.confirm_id, approve: true }, { id: 'ext', tab: { id: 77 } });
  assert.equal(wrongTab.ok, false);
  const r = await safety.onMessage({ type: 'nimbus.confirm', id: err.confirm_id, approve: true }, { id: 'ext', tab: { id: 1 } });
  assert.equal(r.ok, true);
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 5 }))), 'ok');
});

test('declining makes the retry blocked_by_policy', async () => {
  const { safety } = setup({ element: { name: 'Buy now' } });
  let err; try { await safety.beforeOp(ctxOf('click', { n: 5 })); } catch (e) { err = e; }
  await safety.onMessage({ type: 'nimbus.confirm', id: err.confirm_id, approve: false }, { id: 'ext', tab: { id: 1 } });
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 5 }))), 'blocked_by_policy');
});

test('password field typing is denied before any confirmation', async () => {
  const { safety } = setup({ element: { type: 'password', name: 'Password' } });
  assert.equal(await code(safety.beforeOp(ctxOf('type', { n: 1, text: 'x', confirm: 'c_deadbeef0000' }))), 'blocked_by_policy');
});

test('Stop latches actions, still allows reads, and tells the daemon and other parts', async () => {
  const { safety, emitted, hooks } = setup();
  let stopped = 0;
  hooks.push(['onStop', () => { stopped++; }]);
  const r = await safety.onMessage({ type: 'nimbus.stop' }, { id: 'ext', tab: { id: 1 } });
  assert.equal(r.ok, true);
  assert.equal(stopped, 1);
  assert.ok(emitted.some(([n]) => n === 'stop'));
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 1 }))), 'stopped');
  assert.equal(await code(safety.beforeOp(ctxOf('state'))), 'ok');
  safety.resume();
  assert.equal(await code(safety.beforeOp(ctxOf('click', { n: 1 }))), 'ok');
});

test('Stop clears pending confirmations', async () => {
  const { safety } = setup({ element: { name: 'Buy now' } });
  try { await safety.beforeOp(ctxOf('click', { n: 5 })); } catch { /* expected */ }
  assert.equal(safety.confirmations.list().length, 1);
  await safety.applyStop();
  assert.equal(safety.confirmations.list().length, 0);
});

test('messages from other senders and privileged commands from pages are ignored', async () => {
  const { safety } = setup();
  assert.equal(await safety.onMessage({ type: 'nimbus.stop' }, { id: 'other' }), undefined);
  assert.equal(await safety.onMessage({ type: 'nimbus.safety.setSite', host: 'a.com', level: 'block' }, { id: 'ext', tab: { id: 1 } }), undefined);
  assert.deepEqual(await safety.onMessage({ type: 'nimbus.safety.setSite', host: 'a.com', level: 'block' }, { id: 'ext' }), { ok: true });
  assert.equal((await safety.store.resolve('https://a.com/')).level, 'block');
  const got = await safety.onMessage({ type: 'nimbus.safety.get' }, { id: 'ext' });
  assert.equal(got.settings.sites['a.com'], 'block');
});

test('update patch only takes known keys', async () => {
  const { safety } = setup();
  await safety.onMessage({ type: 'nimbus.safety.update', patch: { mode: 'strict', evil: 1, enabled: false } }, { id: 'ext' });
  const s = await safety.store.get();
  assert.equal(s.mode, 'strict'); assert.equal(s.enabled, false); assert.equal(s.evil, undefined);
});

test('afterOp fences page text and notes read-only sites', async () => {
  const { safety } = setup({ url: 'https://www.paypal.com/' });
  const ctx = ctxOf('state');
  await safety.beforeOp(ctx);
  const out = await safety.afterOp(ctx, { ok: true, snap: 's1', lines: ['[1] button "Pay"'], title: 'PayPal' });
  assert.ok(out.title.includes('<<<UNTRUSTED_PAGE nonce='));
  assert.equal(out.snap, 's1');
  assert.equal(out.policy.level, 'readonly');
});

test('safety ops are never vetoed or fenced', async () => {
  const { safety } = setup({ url: 'chrome://settings' });
  assert.equal(await code(safety.beforeOp(ctxOf('safety_status'))), 'ok');
  assert.deepEqual(await safety.afterOp(ctxOf('safety_status'), { note: 'x' }), { note: 'x' });
});

test('makeError copes with a missing or differently shaped NimbusError', () => {
  const a = makeError({}, 'needs_confirm', 'm', { confirm_id: 'c' });
  assert.equal(a.code, 'needs_confirm'); assert.equal(a.confirm_id, 'c'); assert.equal(a.retryable, true);
  const weird = makeError({ errors: { NimbusError: class { constructor() { throw new Error('nope'); } } } }, 'stopped', 'm');
  assert.equal(weird.code, 'stopped');
});

test('register wires the three hooks and two ops', () => {
  const hooks = {}, ops = {};
  register({ registerHook: (k, f) => { hooks[k] = f; }, registerOp: (n, f, m) => { ops[n] = [f, m]; }, errors: { NimbusError } });
  assert.deepEqual(Object.keys(hooks).sort(), ['afterOp', 'beforeOp', 'onStop']);
  assert.deepEqual(Object.keys(ops).sort(), ['safety_resume', 'safety_status']);
  assert.equal(ops.safety_status[1].kind, 'read');
});
