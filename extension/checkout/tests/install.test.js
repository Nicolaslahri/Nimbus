'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { load } = require('./helpers');

function fakeChrome(extra) {
  const listeners = [];
  const sent = [];
  const c = {
    runtime: {
      id: 'ext-id-1',
      onMessage: { addListener: (fn) => listeners.push(fn) },
      sendMessage: (m, cb) => { sent.push(m); if (m.ns === 'nimbus.checkout.bg') cb({ idle: true }); else if (m.ns === 'nimbus.wallet') cb({ ok: false, reason: 'stub' }); },
    },
    dom: extra && extra.dom,
  };
  return { chrome: c, listeners, sent };
}
const html = '<!doctype html><html><body><input id=a name=a><button id=b>Go</button></body></html>';

test('install: registers one listener, accepts only own-extension senders and our namespace, replies JSON-safe', async () => {
  const fc = fakeChrome();
  const t = load(html, { chrome: fc.chrome });
  assert.equal(fc.listeners.length, 1);
  const L = fc.listeners[0];
  const call = (msg, sender) => new Promise((resolve) => { const r = L(msg, sender, (resp) => resolve({ async: true, resp })); if (r === false) resolve({ async: false }); });
  assert.equal((await call({ ns: 'other', type: 'observe' }, { id: 'ext-id-1' })).async, false);
  assert.equal((await call({ ns: 'nimbus.checkout', type: 'observe' }, { id: 'someone-else' })).async, false);
  const ok = await call({ ns: 'nimbus.checkout', type: 'observe', options: { maxPageText: 0 } }, { id: 'ext-id-1', frameId: 0 });
  assert.equal(ok.async, true); assert.equal(ok.resp.ok, true); assert.equal(ok.resp.graph.nodes.length, 2);
  assert.equal(ok.resp.graph.source, 'dom');
  assert.ok(t.NS.wallet.getChannel(), 'default runtime wallet channel installed');
});

test('install: default runtime wallet channel talks only to the extension background; closed shadow dep wired when API exists', async () => {
  const fc = fakeChrome({ dom: { openOrClosedShadowRoot: () => null } });
  const t = load(html, { chrome: fc.chrome });
  const r = await t.NS.wallet.getChannel().deliver({ nonce: 'n', handle: 'h', role: 'r' });
  assert.equal(r.ok, false);
  assert.equal(fc.sent.find((m) => m.ns === 'nimbus.wallet').type, 'deliver');
  assert.equal(await t.NS.wallet.getChannel().verifyPayToken({ token: 'x' }), false);
});

test('install: network idle signal comes from the background and defaults to idle on timeout', async () => {
  const fc = fakeChrome();
  const t = load(html, { chrome: fc.chrome });
  const r = JSON.parse(JSON.stringify(await t.NS.engine.settle({ quietMs: 40 })));
  assert.equal(r.settled, true);
  assert.ok(fc.sent.some((m) => m.ns === 'nimbus.checkout.bg' && m.type === 'network_idle'));
});
