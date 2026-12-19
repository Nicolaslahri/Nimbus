// Node test for the in-page loop engine: fake window/document, manual requestAnimationFrame.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function makeWindow(opts = {}) {
  const frames = [];
  const handlers = {};
  const doc = {
    documentElement: {}, body: { innerText: opts.text || 'hello world' }, visibilityState: 'visible',
    scrollingElement: { scrollHeight: opts.height || 5000 },
    addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
  };
  const w = {
    innerHeight: 1000, scrollY: 0, devicePixelRatio: opts.dpr || 1, document: doc, events: [], scrolls: [],
    performance: { now: () => w._t }, _t: 0,
    requestAnimationFrame: (fn) => { frames.push(fn); return frames.length; },
    setTimeout, clearTimeout, setInterval, clearInterval, AbortController, Math, Object, Array, Set, Promise, Date, console, isFinite, parseFloat, String, Number, JSON,
    addEventListener: (t, fn) => { (handlers[t] = handlers[t] || []).push(fn); },
    getComputedStyle: () => ({ overflowY: 'visible' }),
    MutationObserver: class { observe() {} disconnect() {} },
    scrollBy(x, dy) { w.scrollY = Math.min(Math.max(w.scrollY + dy, 0), doc.scrollingElement.scrollHeight - w.innerHeight); w.scrolls.push(dy); },
  };
  w.window = w; w.globalThis = w;
  w.__nimbus = undefined;
  vm.createContext(w);
  for (const f of ['engine.js', 'kinds.js']) vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'extension', 'loops', f), 'utf8'), w, { filename: f });
  w.__nimbus._sink = (e) => w.events.push(e);
  w.frame = (ms = 16.7) => { w._t += ms; const fs_ = frames.splice(0); fs_.forEach(f => f(w._t)); return fs_.length; };
  w.fire = (type, ev) => (handlers[type] || []).forEach(h => h(Object.assign({ type, isTrusted: true }, ev)));
  w.pending = () => frames.length;
  return w;
}

// 1. slow scroll is a stream of small steps, one scheduler, drift-free total
{
  const w = makeWindow();
  const N = w.__nimbus;
  assert.ok(N.start('L1', 'scroll', { speed: 0.5 }, 0));
  let steps = 0;
  for (let i = 0; i < 600; i++) { w.frame(16.667); steps++; }   // 10 s of frames
  const total = w.scrolls.reduce((a, b) => a + b, 0);
  assert.ok(Math.abs(total - 60 * 10) <= 1.5, 'total scrolled ' + total);   // 0.5 x 120 px/s x 10 s
  assert.ok(Math.max(...w.scrolls) <= 1, 'steps are 1 device pixel at most');
  assert.ok(w.scrolls.length > 500, 'many small steps: ' + w.scrolls.length);
  assert.strictEqual(w.pending(), 1, 'exactly one rAF outstanding');
  N.start('L2', 'scroll', { speed: 1 }, 0);
  w.frame(); assert.strictEqual(w.pending(), 1, 'still one rAF for two loops');
  N.stop('all', 'test');
  w.frame(); assert.strictEqual(w.pending(), 0, 'no rAF when nothing runs');
}

// 2. set() takes effect on the next frame; direction; pause
{
  const w = makeWindow();
  const N = w.__nimbus;
  N.start('a', 'scroll', { speed: 1 }, 0);
  for (let i = 0; i < 60; i++) w.frame(16.667);
  const y1 = w.scrollY;
  N.set('a', { speed: 2 });
  for (let i = 0; i < 60; i++) w.frame(16.667);
  assert.ok(Math.abs((w.scrollY - y1) - 240) <= 2, 'doubled speed: ' + (w.scrollY - y1));
  N.set('a', { dir: -1 });
  const y2 = w.scrollY;
  for (let i = 0; i < 30; i++) w.frame(16.667);
  assert.ok(w.scrollY < y2, 'reversed');
  N.set('a', { paused: true });
  const y3 = w.scrollY;
  for (let i = 0; i < 30; i++) w.frame(16.667);
  assert.strictEqual(w.scrollY, y3, 'paused');
  N.set('a', { paused: false });
  w.frame(); w.frame();
  assert.notStrictEqual(w.scrollY, y3, 'resumed');
  assert.strictEqual(N.list()[0].paused, false);
  N.stop('a', 'x');
}

// 3. a stalled frame does not jump
{
  const w = makeWindow();
  w.__nimbus.start('a', 'scroll', { speed: 4 }, 0);
  w.frame(16); w.frame(30000);
  assert.ok(w.scrollY < 4 * 120 * 0.2, 'no jump after a 30 s stall: ' + w.scrollY);
}

// 4. page end ends the loop and reports it
{
  const w = makeWindow({ height: 1100 });
  w.__nimbus.start('a', 'scroll', { speed: 4 }, 0);
  for (let i = 0; i < 400; i++) w.frame(16.667);
  const ended = w.events.find(e => e.type === 'ended');
  assert.ok(ended, 'ended event');
  assert.strictEqual(ended.why, 'page end');
  assert.deepStrictEqual(w.__nimbus.list(), []);
}

// 5. user takeover (trusted wheel) stops interactive loops; untrusted does not; skip_ads is not interactive
{
  const w = makeWindow();
  const N = w.__nimbus;
  N.start('s', 'scroll', {}, 0);
  N.start('k', 'skip_ads', {}, 0);
  w.fire('wheel', { isTrusted: false });
  assert.strictEqual(N.list().length, 2);
  w.fire('keydown', { key: 'Shift' });
  assert.strictEqual(N.list().length, 2);
  w.fire('wheel');
  assert.deepStrictEqual(N.list().map(l => l.id), ['k']);
  assert.ok(w.events.some(e => e.id === 's' && e.type === 'takeover'));
  N.stop('all', 'x');
}

// 6. unknown kind and max time
{
  const w = makeWindow();
  assert.strictEqual(w.__nimbus.start('z', 'nope', {}, 0), false);
  assert.ok(w.events.some(e => e.type === 'error'));
  w.__nimbus.start('t', 'scroll', {}, 30);
}
setTimeout(() => {
  // injected twice keeps the first instance
  const w = makeWindow();
  const first = w.__nimbus;
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'extension', 'loops', 'engine.js'), 'utf8'), w);
  assert.strictEqual(w.__nimbus, first);
  console.log('loops_engine ok');
}, 80);
