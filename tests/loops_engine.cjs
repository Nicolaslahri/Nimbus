// Node test for the in-page loop engine (extension/loops/engine.js): fake window/document, manual rAF, fake clock.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const SRC = fs.readFileSync(path.join(__dirname, '..', 'extension', 'loops', 'engine.js'), 'utf8');

function makeWindow(opts = {}) {
  const frames = [], handlers = {}, docHandlers = {};
  const styleMap = {};
  if (opts.sb) styleMap['scroll-behavior'] = { v: opts.sb, p: '' };
  const style = {
    getPropertyValue: (k) => (styleMap[k] ? styleMap[k].v : ''),
    getPropertyPriority: (k) => (styleMap[k] ? styleMap[k].p : ''),
    setProperty: (k, v, p) => { styleMap[k] = { v, p: p || '' }; },
    removeProperty: (k) => { delete styleMap[k]; },
  };
  const se = { scrollHeight: opts.height || 5000 };
  const doc = {
    documentElement: { style }, body: { innerText: 'one two three' }, hidden: false, visibilityState: 'visible', scrollingElement: se,
    addEventListener: (t, fn) => { (docHandlers[t] = docHandlers[t] || []).push(fn); },
    querySelector: () => null, querySelectorAll: () => [], elementFromPoint: () => opts.inner || null,
  };
  const w = {
    innerHeight: 1000, innerWidth: 800, scrollY: 0, devicePixelRatio: opts.dpr || 1, document: doc, events: [], scrolls: [], styleMap,
    performance: { now: () => w._t }, _t: 0,
    requestAnimationFrame: (fn) => { frames.push(fn); return frames.length; },
    setTimeout, clearTimeout, setInterval, clearInterval, AbortController, Math, Object, Array, Set, Promise, Date, console, isFinite, parseFloat, String, Number, JSON,
    addEventListener: (t, fn) => { (handlers[t] = handlers[t] || []).push(fn); },
    getComputedStyle: (e) => ({ overflowY: (e && e.oy) || 'visible' }),
    scrollBy(o) { const dy = typeof o === 'object' ? o.top : arguments[1]; w.scrollY = Math.min(Math.max(w.scrollY + dy, 0), se.scrollHeight - w.innerHeight); w.scrolls.push(dy); },
  };
  w.window = w; w.globalThis = w;
  vm.createContext(w);
  if (!opts.noload) { vm.runInContext(SRC, w, { filename: 'engine.js' }); w.N = w.__nimbus; w.N._sink = (e) => w.events.push(e); }
  w.frame = (ms = 1000 / 60) => { w._t += ms; const f = frames.splice(0); f.forEach((x) => x(w._t)); return f.length; };
  w.run = (sec) => { const n = Math.round(sec * 60); for (let i = 0; i < n; i++) w.frame(); };
  w.fire = (type, ev) => (handlers[type] || []).forEach((h) => h(Object.assign({ type, isTrusted: true }, ev)));
  w.fireDoc = (type) => (docHandlers[type] || []).forEach((h) => h({ type }));
  w.pending = () => frames.length;
  w.handlers = handlers;
  return w;
}
const ev = (w, t) => w.events.filter((e) => e.type === t);

// 1. smoothness: 40 px/s never moves more than 2 px in a frame, and the distance is exact
{
  const w = makeWindow();
  assert.ok(w.N.start('s', 'scroll', { pxPerSec: 40 }, 0));
  w.run(10);
  const total = w.scrolls.reduce((a, b) => a + b, 0);
  assert.ok(Math.abs(total - 400) <= 1.01, 'distance ' + total);
  assert.ok(Math.max(...w.scrolls) <= 2, 'max step ' + Math.max(...w.scrolls));
  assert.ok(w.scrolls.length >= 380, 'many small steps ' + w.scrolls.length);
  assert.strictEqual(w.pending(), 1, 'one rAF');
  w.N.start('t', 'scroll', { pxPerSec: 10 }, 0);
  w.frame(); assert.strictEqual(w.pending(), 1, 'still one rAF for two loops');
  w.N.stop('all', 'x');
  w.frame(); assert.strictEqual(w.pending(), 0, 'no rAF when idle');
}

// 2. hi-dpi: steps are a single device pixel
{
  const w = makeWindow({ dpr: 2 });
  w.N.start('s', 'scroll', { pxPerSec: 30 }, 0);
  w.run(4);
  assert.ok(Math.max(...w.scrolls) <= 0.5001, 'device pixel step ' + Math.max(...w.scrolls));
  assert.ok(Math.abs(w.scrollY - 120) <= 0.6, 'distance ' + w.scrollY);
}

// 3. speed change eases (about 8/s), not a step; takes effect on the next frame
{
  const w = makeWindow({ height: 100000 });
  w.N.start('s', 'scroll', { pxPerSec: 100 }, 0);
  w.run(1);
  const before = w.scrolls.length;
  w.N.set('s', { pxPerSec: 500 });
  w.frame();
  const first = w.scrolls.slice(before).reduce((a, b) => a + b, 0);
  assert.ok(first >= 2 && first <= 3, 'first frame after change eased: ' + first);   // 100 px/s -> ~ 100+400*(1-e^-0.133)=150 px/s => 2.5 px
  w.run(1.5);
  const y = w.scrollY, n = w.scrolls.length;
  w.run(1);
  assert.ok(Math.abs((w.scrollY - y) - 500) < 6, 'settled at 500 px/s: ' + (w.scrollY - y));
  assert.ok(Math.max(...w.scrolls.slice(before)) < 12, 'no jump while easing');
  // exact area under the ease curve: v*(T - (1-e^-8T)/8) for the change from 100 to 500
  const w2 = makeWindow({ height: 100000 });
  w2.N.start('s', 'scroll', { pxPerSec: 100 }, 0); w2.run(1);
  const a = w2.scrollY; w2.N.set('s', { pxPerSec: 500 }); w2.run(1);
  const expect = 100 * 1 + 400 * (1 - (1 - Math.exp(-8)) / 8);
  assert.ok(Math.abs((w2.scrollY - a) - expect) < 8, `ease area ${w2.scrollY - a} vs ${expect}`);
}

// 4. pause is immediate, resume eases up from rest; reverse passes through zero smoothly
{
  const w = makeWindow({ height: 100000 });
  w.N.start('s', 'scroll', { pxPerSec: 200 }, 0);
  w.run(1);
  w.N.set('s', { paused: true });
  w.frame();
  const y = w.scrollY;
  w.run(1);
  assert.strictEqual(w.scrollY, y, 'paused');
  assert.strictEqual(w.N.list()[0].paused, true);
  w.N.set('s', { paused: false });
  w.frame();
  assert.ok(w.scrollY - y < 2, 'resume eases up');
  w.run(1); assert.ok(w.scrollY - y > 100, 'resumed');
  w.run(1);   // wait out the ease before reversing
  const top = w.scrollY;
  w.N.set('s', { dir: -1 });
  const b = w.scrolls.length;
  w.run(2);
  assert.ok(w.scrollY < top - 100, 'reversed');
  assert.ok(Math.max(...w.scrolls.slice(b).map(Math.abs)) < 6, 'reverse is smooth');
}

// 5. takeover: only trusted wheel/key/pointer/touch; modifiers alone do not
{
  const w = makeWindow();
  w.N.start('s', 'scroll', { pxPerSec: 50 }, 0);
  w.fire('wheel', { isTrusted: false });
  w.fire('keydown', { key: 'Shift' });
  w.fire('keydown', { key: 'Control' });
  assert.strictEqual(w.N.list().length, 1);
  w.fire('pointerdown');
  assert.strictEqual(w.N.list().length, 0);
  assert.ok(ev(w, 'takeover').length === 1 && ev(w, 'takeover')[0].id === 's');
  const y = w.scrollY; w.run(1); assert.strictEqual(w.scrollY, y, 'stopped moving');
  for (const t of ['wheel', 'touchstart', 'keydown']) {
    w.N.start('s', 'scroll', {}, 0); w.fire(t, { key: 'a' });
    assert.strictEqual(w.N.list().length, 0, t);
  }
  // a paused loop is not taken over
  w.N.start('p', 'scroll', {}, 0); w.N.set('p', { paused: true }); w.fire('wheel');
  assert.strictEqual(w.N.list().length, 1);
}

// 6. page end: reports ended once after 1.5 s of no growth; infinite scroll keeps going; until:'stop' never ends
{
  const w = makeWindow({ height: 1300 });
  w.N.start('s', 'scroll', { pxPerSec: 600 }, 0);
  w.run(1.2);
  assert.ok(w.scrollY >= 298, 'reached the bottom ' + w.scrollY);
  assert.strictEqual(ev(w, 'ended').length, 0, 'waits before declaring the end');
  w.run(2);
  const e = ev(w, 'ended');
  assert.strictEqual(e.length, 1);
  assert.strictEqual(e[0].why, 'page end');
  assert.deepStrictEqual(w.N.list(), []);

  const g = makeWindow({ height: 1300 });
  g.N.start('s', 'scroll', { pxPerSec: 600 }, 0);
  for (let i = 0; i < 600; i++) { g.frame(); if (i % 60 === 59) g.__nimbus.loops.s && (g.document.scrollingElement.scrollHeight += 1500); }
  assert.strictEqual(ev(g, 'ended').length, 0, 'growing page is not the end');
  assert.ok(g.scrollY > 3000);
  g.N.stop('all', 'x');

  const u = makeWindow({ height: 1300 });
  u.N.start('s', 'scroll', { pxPerSec: 600, until: 'stop' }, 0);
  u.run(8);
  assert.strictEqual(ev(u, 'ended').length, 0, 'until stop keeps waiting');
  u.document.scrollingElement.scrollHeight += 2000;
  u.run(1); assert.ok(u.scrollY > 350, 'continues when the page grows ' + u.scrollY);
  u.N.stop('all', 'x');

  // scrolling up ends at the top
  const t = makeWindow({ height: 5000 });
  t.scrollY = 100;
  t.N.start('s', 'scroll', { pxPerSec: 300, dir: -1 }, 0);
  t.run(4);
  assert.strictEqual(ev(t, 'ended')[0].why, 'top of page');
}

// 7. maxMs self-stop on the frame clock, and the timer backup is cleared
{
  const w = makeWindow();
  w.N.start('s', 'scroll', { pxPerSec: 50 }, 2000);
  w.run(1.9); assert.strictEqual(w.N.list().length, 1);
  w.run(0.3);
  assert.strictEqual(w.N.list().length, 0);
  assert.strictEqual(ev(w, 'ended')[0].why, 'time limit');
  assert.strictEqual(w.N._wd, 0, 'watchdog timer released');
}

// 8. heartbeat watchdog: 90 s of silence stops everything; list() and heartbeat() count as beats
{
  const w = makeWindow({ height: 1e7 });
  w.N.start('s', 'scroll', { pxPerSec: 10 }, 0);
  for (let i = 0; i < 80; i++) { w.frame(1000); }   // 80 s with the clamp: frame clock still advances
  assert.strictEqual(w.N.list().length, 1, 'alive at 80 s (and list() beat)');
  for (let i = 0; i < 95; i++) w.frame(1000);
  assert.strictEqual(w.N.list().length, 0, 'silent daemon: stopped ' + w.N.list().length);
  assert.strictEqual(ev(w, 'ended').pop().why, 'daemon silent');
  const h = makeWindow({ height: 1e7 });
  h.N.start('s', 'scroll', { pxPerSec: 10 }, 0);
  for (let i = 0; i < 200; i++) { h.frame(1000); if (i % 30 === 0) h.N.heartbeat(); }
  assert.strictEqual(Object.keys(h.N.loops).length, 1, 'heartbeat keeps it alive');
}

// 9. halt cancels within one frame; set patches land on the next frame
{
  const w = makeWindow();
  w.N.start('s', 'scroll', { pxPerSec: 600 }, 0);
  w.run(0.5);
  const y = w.scrollY;
  w.N.set('s', { halt: true });
  w.frame();
  assert.strictEqual(w.scrollY, y, 'no movement after halt');
  assert.strictEqual(w.N.list().length, 0);
  assert.strictEqual(ev(w, 'ended').pop().why, 'halted');
}

// 9b. halt works with no frame at all (hidden tab); a paused scroll holds no rAF; watchers survive a hidden tab
{
  const w = makeWindow();
  w.N.start('s', 'scroll', { pxPerSec: 100 }, 0);
  w.run(0.2);
  w.N.set('s', { halt: true });
  assert.strictEqual(w.N.list().length, 0, 'halt is immediate, without waiting for a frame');
  assert.strictEqual(ev(w, 'ended').pop().why, 'halted');

  const p = makeWindow();
  p.N.start('p', 'scroll', { pxPerSec: 100 }, 0);
  p.run(0.2);
  p.N.set('p', { paused: true });
  p.frame(); p.frame();
  assert.strictEqual(p.pending(), 0, 'a paused scroll costs no frames');
  const y = p.scrollY;
  p.N.set('p', { paused: false });
  assert.strictEqual(p.pending(), 1, 'resume re-subscribes');
  p.run(0.5); assert.ok(p.scrollY > y + 10, 'moves again after resume');
  p.N.set('p', { halt: true });
  assert.strictEqual(p.N.list().length, 0);

  const h = makeWindow();
  h.N.kinds.watcher = { start: () => ({ paused: false }), pause: (x) => { x.paused = true; }, resume: (x) => { x.paused = false; }, stop() {} };
  h.N.start('w', 'watcher', {}, 0);
  h.document.hidden = true; h.document.visibilityState = 'hidden'; h.fireDoc('visibilitychange');
  assert.strictEqual(h.N.loops.w.paused, false, 'non-interactive kinds are not paused by a hidden tab');
}

// 10. hidden tab: reported and auto-paused, resumed on return (but not if the user had paused)
{
  const w = makeWindow({ height: 1e6 });
  w.N.start('s', 'scroll', { pxPerSec: 300 }, 0);
  w.run(0.5);
  w.document.hidden = true; w.document.visibilityState = 'hidden'; w.fireDoc('visibilitychange');
  assert.strictEqual(ev(w, 'hidden').length, 1);
  const y = w.scrollY; w.run(1); assert.strictEqual(w.scrollY, y, 'not moving while hidden');
  w.document.hidden = false; w.document.visibilityState = 'visible'; w.fireDoc('visibilitychange');
  assert.strictEqual(ev(w, 'resumed').length, 1);
  w.run(1); assert.ok(w.scrollY > y + 100, 'moves again');
  w.N.set('s', { paused: true });
  w.document.hidden = true; w.document.visibilityState = 'hidden'; w.fireDoc('visibilitychange');
  w.document.hidden = false; w.document.visibilityState = 'visible'; w.fireDoc('visibilitychange');
  assert.strictEqual(w.N.list()[0].paused, true, 'user pause survives');
}

// 11. pagehide and beforeunload stop everything and say so
{
  const w = makeWindow();
  w.N.start('s', 'scroll', {}, 0);
  w.fire('pagehide');
  assert.strictEqual(w.N.list().length, 0);
  assert.strictEqual(ev(w, 'ended')[0].why, 'page closed');
  w.N.start('s', 'scroll', {}, 0);
  w.fire('beforeunload');
  assert.strictEqual(w.N.list().length, 0);
}

// 12. scroll-behavior is forced to auto while scrolling and restored after (including an existing inline value)
{
  const w = makeWindow({ sb: 'smooth' });
  w.N.start('a', 'scroll', {}, 0); w.N.start('b', 'scroll', {}, 0);
  assert.strictEqual(w.styleMap['scroll-behavior'].v, 'auto');
  assert.strictEqual(w.styleMap['scroll-behavior'].p, 'important');
  w.N.stop('a', 'x');
  assert.strictEqual(w.styleMap['scroll-behavior'].v, 'auto', 'still forced while one loop runs');
  w.N.stop('b', 'x');
  assert.strictEqual(w.styleMap['scroll-behavior'].v, 'smooth', 'restored');
  const n = makeWindow();
  n.N.start('a', 'scroll', {}, 0); n.N.stop('a', 'x');
  assert.ok(!('scroll-behavior' in n.styleMap), 'removed when there was none');
}

// 13. inner scroller when the window does not scroll
{
  const inner = { scrollTop: 0, scrollHeight: 4000, clientHeight: 600, clientWidth: 700, oy: 'auto', parentElement: null,
    scrollBy(o) { this.scrollTop = Math.min(this.scrollTop + o.top, this.scrollHeight - this.clientHeight); } };
  const w = makeWindow({ height: 1000, inner });   // window not scrollable (scrollHeight == innerHeight)
  w.N.start('s', 'scroll', { pxPerSec: 100 }, 0);
  w.run(2);
  assert.ok(Math.abs(inner.scrollTop - 200) < 2, 'inner scrolled ' + inner.scrollTop);
  assert.strictEqual(w.scrollY, 0);
}

// 14. emitHook receives events (no sink needed); idempotent ensureEngine; a throwing hook is harmless
{
  const w = makeWindow();
  const got = [];
  w.N.emitHook = (e) => got.push(e);
  w.N.start('s', 'scroll', { pxPerSec: 20 }, 0);
  w.run(2.5);
  assert.ok(got.some((e) => e.type === 'tick' && e.id === 's' && e.stats.ticks > 0), 'tick via hook');
  w.N.emitHook = () => { throw new Error('boom'); };
  w.run(1.2);
  assert.strictEqual(w.N.list().length, 1, 'still running');
  const first = w.N;
  assert.strictEqual(vm.runInContext('ensureEngine()', w), first, 'second call returns the same engine');
  vm.runInContext(SRC, w);
  assert.strictEqual(w.__nimbus, first, 'second injection keeps the first');
  assert.strictEqual(w.handlers.wheel.length, 1, 'listeners installed once');
  assert.strictEqual(w.N.start('z', 'nope', {}, 0), false);
  // serialisable: the source of ensureEngine alone rebuilds an engine in a fresh window
  const f = makeWindow();
  const w3 = makeWindow({ noload: true });
  const fnSrc = vm.runInContext('ensureEngine.toString()', f);
  vm.runInContext('(' + fnSrc + ')()', w3);
  assert.strictEqual(w3.__nimbus.version, 2);
  assert.ok(w3.__nimbus.kinds.scroll);
}

console.log('loops_engine ok');
