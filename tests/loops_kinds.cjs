// Node test for click / watch / skip_ads kinds with a tiny fake DOM.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function make(doc) {
  const w = {
    document: Object.assign({ documentElement: {}, body: { innerText: '' }, scrollingElement: { scrollHeight: 100 }, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [] }, doc),
    innerHeight: 100, devicePixelRatio: 1, events: [],
    performance: { now: () => Date.now() }, requestAnimationFrame: () => 1,
    setTimeout, clearTimeout, setInterval, clearInterval, AbortController, Math, Object, Array, Set, Promise, Date, console, isFinite, parseFloat, String, Number, JSON,
    addEventListener() {}, getComputedStyle: () => ({ overflowY: 'visible' }),
    MutationObserver: class { observe() {} disconnect() {} },
  };
  w.window = w;
  vm.createContext(w);
  for (const f of ['engine.js', 'kinds.js']) vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'extension', 'loops', f), 'utf8'), w);
  w.__nimbus._sink = (e) => w.events.push(e);
  return w;
}
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {
  // click: finds "next" by text, clicks it every period, ends when it is gone
  let clicks = 0, present = true;
  const btn = { disabled: false, offsetParent: {}, getClientRects: () => [1], getAttribute: () => '', innerText: 'Next slide', click() { clicks++; } };
  let w = make({ querySelectorAll: () => (present ? [btn] : []) });
  w.__nimbus.start('c', 'click', { text: 'next', every_s: 0.5 }, 0);   // period floor 500 ms
  await sleep(1500);
  assert.ok(clicks >= 2, 'clicked ' + clicks);
  w.__nimbus.set('c', { paused: true });
  const n = clicks; await sleep(700); assert.strictEqual(clicks, n, 'paused');
  w.__nimbus.set('c', { paused: false });
  present = false;
  await sleep(2600);
  const ended = w.events.find(e => e.type === 'ended');
  assert.ok(ended && /left to click/.test(ended.why), JSON.stringify(w.events.slice(-2)));
  assert.deepStrictEqual(w.__nimbus.list(), []);

  // watch: finds text once it shows up
  const body = { innerText: 'Build running...' };
  w = make({ body });
  w.__nimbus.start('w', 'watch', { text: 'build finished' }, 0);
  await sleep(100); assert.strictEqual(w.__nimbus.list().length, 1);
  body.innerText = 'Build finished successfully';
  await sleep(2300);
  assert.ok(w.events.some(e => e.type === 'match'), 'match event');
  assert.ok(w.events.some(e => e.type === 'ended' && e.why === 'found it'));

  // watch: price change
  const b2 = { innerText: 'Now $120.00 only' };
  w = make({ body: b2 });
  w.__nimbus.start('p', 'watch', { change: 'price' }, 0);
  await sleep(100); b2.innerText = 'Now $99.00 only'; await sleep(2300);
  assert.ok(w.events.some(e => e.type === 'match'), 'price change seen');

  // skip_ads: clicks the skip button
  let skipped = 0;
  const skip = { offsetParent: {}, getClientRects: () => [1], click() { skipped++; } };
  w = make({ querySelector: (s) => (/skip/.test(s) ? skip : null) });
  w.__nimbus.start('a', 'skip_ads', {}, 0);
  await sleep(1200);
  assert.ok(skipped >= 1, 'skipped ' + skipped);
  w.__nimbus.stop('all', 'x');
  console.log('loops_kinds ok');
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
