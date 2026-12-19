// Node test for the page kinds (skip_ads, refresh, click_every, watch_page, load_more) with a fake DOM and a fake clock.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function makeClock() {
  const c = { t: 1000, id: 0, timers: new Map() };
  c.setTimeout = (fn, ms) => { const id = ++c.id; c.timers.set(id, { at: c.t + (ms || 0), fn, every: 0 }); return id; };
  c.setInterval = (fn, ms) => { const id = ++c.id; c.timers.set(id, { at: c.t + ms, fn, every: ms }); return id; };
  c.clear = (id) => { c.timers.delete(id); };
  c.advance = (ms) => {
    const end = c.t + ms;
    for (;;) {
      let best = null, bid = 0;
      for (const [id, tm] of c.timers) if (tm.at <= end && (!best || tm.at < best.at)) { best = tm; bid = id; }
      if (!best) break;
      c.t = Math.max(c.t, best.at);
      if (best.every) best.at += best.every; else c.timers.delete(bid);
      best.fn();
    }
    c.t = end;
  };
  return c;
}
class FakeMO {
  constructor(cb) { this.cb = cb; this.on = false; FakeMO.all.push(this); }
  observe() { this.on = true; } disconnect() { this.on = false; }
}
FakeMO.all = [];
FakeMO.fire = () => FakeMO.all.filter(m => m.on).forEach(m => m.cb([]));
const el = (o) => Object.assign({ offsetParent: {}, getClientRects: () => [1], getAttribute: () => null, innerText: '', clicks: 0, click() { this.clicks++; } }, o);

function make(doc, extra) {
  const clock = makeClock();
  const store = new Map();
  const listeners = {};
  const w = Object.assign({
    document: Object.assign({ hidden: false, documentElement: {}, body: { innerText: '' }, scrollingElement: { scrollHeight: 100 }, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [] }, doc),
    innerHeight: 100, devicePixelRatio: 1, events: [],
    performance: { now: () => clock.t }, requestAnimationFrame: () => 1,
    setTimeout: clock.setTimeout, clearTimeout: clock.clear, setInterval: clock.setInterval, clearInterval: clock.clear,
    Date: { now: () => clock.t },
    AbortController, Math, Object, Array, Set, Map, Promise, console, isFinite, parseFloat, parseInt, String, Number, JSON, RegExp, Error,
    addEventListener(t, f) { (listeners[t] = listeners[t] || []).push(f); }, removeEventListener(t, f) { listeners[t] = (listeners[t] || []).filter(x => x !== f); },
    getComputedStyle: () => ({ overflowY: 'visible' }),
    MutationObserver: FakeMO,
    sessionStorage: { get length() { return store.size; }, key: (i) => Array.from(store.keys())[i], getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    location: { reloads: 0, reload() { this.reloads++; } },
  }, extra);
  w.window = w;
  w.__listeners = listeners; w.__store = store; w.__clock = clock;
  vm.createContext(w);
  const dir = path.join(__dirname, '..', 'extension', 'loops');
  vm.runInContext(fs.readFileSync(path.join(dir, 'engine.js'), 'utf8'), w);
  w.__nimbus._sink = (e) => w.events.push(e);
  vm.runInContext(fs.readFileSync(path.join(dir, 'kinds.js'), 'utf8'), w);   // self-installs
  return w;
}
const types = (w) => w.events.map(e => e.type);
const last = (w, t) => w.events.filter(e => e.type === t).pop();

// installKinds is a plain exported function and self-contained (no free variables besides globals)
const mod = require('../extension/loops/kinds.js');
assert.strictEqual(typeof mod.installKinds, 'function');
{
  const src = mod.installKinds.toString();
  const w0 = { document: {}, setTimeout, clearTimeout, setInterval, clearInterval, Date, Math, Object, Array, Set, Map, String, Number, JSON, RegExp, Error, isFinite, parseFloat, parseInt, console };
  w0.window = w0; vm.createContext(w0);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'extension', 'loops', 'engine.js'), 'utf8'), w0);
  w0.__nimbus.kinds = w0.__nimbus.kinds || {};
  vm.runInContext('(' + src + ')()', w0);   // as chrome.scripting.executeScript({func}) would serialize it
  for (const k of ['skip_ads', 'refresh', 'click_every', 'watch_page', 'load_more', 'scroll']) assert.ok(w0.__nimbus.kinds[k], 'kind ' + k);
}

// ---- skip_ads: clicks the skip button the instant the observer fires, counts skips, mute restore
{
  const skip = el({ cls: 'ytp-skip-ad-button' });
  let showing = false, ad = false;
  const player = { classList: { contains: (c) => c === 'ad-showing' && ad } };
  const video = { muted: false };
  const w = make({ querySelector: (s) => (/skip/.test(s) ? (showing ? skip : null) : /movie_player|html5-video-player/.test(s) ? player : /video/.test(s) ? video : null) });
  w.__nimbus.start('a', 'skip_ads', { mute: true }, 0);
  assert.strictEqual(skip.clicks, 0);
  showing = true; FakeMO.fire();                         // instant via MutationObserver, no waiting on the poll
  assert.strictEqual(skip.clicks, 1);
  FakeMO.fire(); assert.strictEqual(skip.clicks, 1, 'no double click within 250 ms');
  w.__clock.advance(1000); assert.ok(skip.clicks >= 2, 'poll safety net clicks too');
  assert.ok(last(w, 'tick').stats.skipped >= 2);
  showing = false; ad = true; w.__clock.advance(1000);
  assert.strictEqual(video.muted, true, 'muted during ad');
  ad = false; w.__clock.advance(1000);
  assert.strictEqual(video.muted, false, 'restored after ad');
  ad = true; w.__clock.advance(1000); assert.strictEqual(video.muted, true);
  w.__nimbus.stop('a', 'x');
  assert.strictEqual(video.muted, false, 'restored on stop');
  const n = skip.clicks; showing = true; w.__clock.advance(3000); FakeMO.fire(); assert.strictEqual(skip.clicks, n, 'dead after stop');
  assert.ok(FakeMO.all.every(m => !m.on), 'observer disconnected');
}

// ---- refresh: re-arm token, reloads, condition met with matching text, max tries
{
  const body = { innerText: 'Price: $120.00 in stock soon' };
  let w = make({ body });
  w.__nimbus.start('r', 'refresh', { every_s: 30, until: { text: 'in stock' }, max_tries: 3 }, 60000);
  assert.strictEqual(last(w, 'match').why.startsWith('condition met: '), true, 'page already matches at start');
  assert.ok(/in stock/.test(last(w, 'match').why));
  assert.ok(types(w).includes('ended'));
  assert.strictEqual(w.__store.size, 0, 'token cleared once ended');

  const b2 = { innerText: 'Sold out' };
  w = make({ body: b2 });
  w.__nimbus.start('r2', 'refresh', { every_s: 30, until: { regex: 'in\\s+stock \\d+ left' }, max_tries: 3 }, 600000);
  assert.strictEqual(w.__store.size, 1, 're-arm token written');
  w.__clock.advance(29000); assert.strictEqual(w.location.reloads, 0);
  w.__clock.advance(2000); assert.strictEqual(w.location.reloads, 1, 'reload after 30 s');
  const tok = JSON.parse(w.__store.get('__nimbus_rearm_r2'));
  assert.strictEqual(tok.tries, 1); assert.strictEqual(tok.params.until.regex, 'in\\s+stock \\d+ left');
  assert.ok(tok.deadline === 0 || tok.deadline > 0);

  // the page reloads: a fresh context sees the token and re-arms the same loop id, tries carried over
  const w2 = make({ body: { innerText: 'Sold out' } });
  const carry = [...w.__store.entries()];
  assert.strictEqual(Object.keys(w2.__nimbus.loops).length, 0);
  const w3 = make({ body: { innerText: 'Sold out' } }, {});
  carry.forEach(([k, v]) => w3.__store.set(k, v));
  vm.runInContext('__nimbus.kinds.__kindsVersion = 0', w3);
  vm.runInContext('installKinds = ' + mod.installKinds.toString() + '; installKinds()', w3);
  assert.deepStrictEqual(w3.__nimbus.list().map(l => l.id), ['r2'], 're-armed after reload');
  assert.strictEqual(w3.__nimbus.loops.r2.params._tries, 1);
  w3.__clock.advance(31000); assert.strictEqual(w3.location.reloads, 1);
  assert.strictEqual(JSON.parse(w3.__store.get('__nimbus_rearm_r2')).tries, 2);
  // on the next load the text appears: match event carries the text
  const w4 = make({ body: { innerText: 'Hurry! in stock 3 left today' } });
  w3.__store.forEach((v, k) => w4.__store.set(k, v));
  vm.runInContext('__nimbus.kinds.__kindsVersion = 0; installKinds = ' + mod.installKinds.toString() + '; installKinds()', w4);
  const m = last(w4, 'match');
  assert.ok(m && /condition met: .*in stock 3 left/.test(m.why), JSON.stringify(w4.events));
  assert.strictEqual(m.stats.reloads, 2);
  assert.strictEqual(w4.__store.size, 0);

  // expired deadline: not re-armed
  const w5 = make({});
  w5.__store.set('__nimbus_rearm_old', JSON.stringify({ id: 'old', params: { every_s: 30 }, tries: 1, deadline: 500 }));
  vm.runInContext('__nimbus.kinds.__kindsVersion = 0; installKinds = ' + mod.installKinds.toString() + '; installKinds()', w5);
  assert.deepStrictEqual(w5.__nimbus.list(), []);

  // max tries
  const w6 = make({ body: { innerText: 'nope' } });
  w6.__nimbus.start('m', 'refresh', { every_s: 5, until: { text: 'yes' }, max_tries: 1 }, 0);
  w6.__clock.advance(5100); assert.strictEqual(w6.location.reloads, 1);
  const w7 = make({ body: { innerText: 'nope' } });
  w6.__store.forEach((v, k) => w7.__store.set(k, v));
  vm.runInContext('__nimbus.kinds.__kindsVersion = 0; installKinds = ' + mod.installKinds.toString() + '; installKinds()', w7);
  assert.ok(last(w7, 'ended') && /gave up after 1/.test(last(w7, 'ended').why), JSON.stringify(w7.events));

  // stop clears the token; pause does not reload
  const w8 = make({ body: { innerText: 'x' } });
  w8.__nimbus.start('s', 'refresh', { every_s: 5 }, 0);
  w8.__nimbus.set('s', { paused: true }); w8.__clock.advance(12000); assert.strictEqual(w8.location.reloads, 0, 'paused: no reload');
  w8.__nimbus.set('s', { paused: false }); w8.__clock.advance(2000); assert.strictEqual(w8.location.reloads, 1);
  w8.__nimbus.stop('s', 'x'); assert.strictEqual(w8.__store.size, 0);
}

// ---- click_every: count, element gone, last slide disabled, ordinal, hidden, pause, abort, trusted input
{
  const btn = el({ innerText: 'Next' });
  let items = [btn];
  let w = make({ querySelectorAll: () => items });
  w.__nimbus.start('c', 'click_every', { text: 'next', everyMs: 1000, count: 3 }, 0);
  w.__clock.advance(100); assert.strictEqual(btn.clicks, 1);
  w.__clock.advance(2100); assert.strictEqual(btn.clicks, 3);
  assert.ok(/clicked 3 times/.test(last(w, 'ended').why)); assert.deepStrictEqual(w.__nimbus.list(), []);

  const b = el({ innerText: 'Next' }); items = [b];
  w = make({ querySelectorAll: () => items });
  w.__nimbus.start('g', 'click_every', { text: 'next', everyMs: 1000 }, 0);
  w.__clock.advance(2100); assert.ok(b.clicks >= 2);
  items = []; w.__clock.advance(3000);
  assert.ok(/no next left to click/.test(last(w, 'ended').why), JSON.stringify(last(w, 'ended')));
  assert.deepStrictEqual(w.__nimbus.list(), []);

  // last slide: disabled / aria-disabled / hidden
  for (const mut of [{ disabled: true }, { getAttribute: (a) => (a === 'aria-disabled' ? 'true' : null) }, { hidden: true }]) {
    const e2 = el(Object.assign({ innerText: 'Next' }, mut)); items = [e2];
    w = make({ querySelectorAll: () => items });
    w.__nimbus.start('l', 'click_every', { text: 'next', everyMs: 1000 }, 0); w.__clock.advance(100);
    assert.strictEqual(e2.clicks, 0); assert.ok(/last slide/.test(last(w, 'ended').why), JSON.stringify(mut));
  }

  // selector + ordinal
  const s1 = el({}), s2 = el({}), s3 = el({}); items = [];
  w = make({ querySelector: () => null, querySelectorAll: (s) => (s === '.dot' ? [s1, s2, s3] : []) });
  w.__nimbus.start('o', 'click_every', { selector: '.dot', ordinal: 2, everyMs: 1000, count: 2 }, 0);
  w.__clock.advance(1500); assert.deepStrictEqual([s1.clicks, s2.clicks, s3.clicks], [0, 2, 0]);

  // hidden tab: timers keep running but no clicks; resumes when visible
  const hb = el({ innerText: 'Next' }); items = [hb];
  w = make({ querySelectorAll: () => items });
  w.document.hidden = true;
  w.__nimbus.start('h', 'click_every', { text: 'next', everyMs: 1000 }, 0);
  w.__clock.advance(5000); assert.strictEqual(hb.clicks, 0, 'no clicks while hidden');
  w.document.hidden = false; w.__clock.advance(1200); assert.ok(hb.clicks >= 1);

  // pause / resume / abort
  const pb = el({ innerText: 'Next' }); items = [pb];
  w = make({ querySelectorAll: () => items });
  w.__nimbus.start('p', 'click_every', { text: 'next', everyMs: 1000 }, 0);
  w.__clock.advance(1100); w.__nimbus.set('p', { paused: true });
  const n = pb.clicks; w.__clock.advance(5000); assert.strictEqual(pb.clicks, n, 'paused');
  w.__nimbus.set('p', { paused: false }); w.__clock.advance(100); assert.ok(pb.clicks > n, 'resumed');
  w.__nimbus.stop('p', 'abort');
  const m = pb.clicks; w.__clock.advance(5000); assert.strictEqual(pb.clicks, m, 'aborted: no more clicks');
  assert.strictEqual(w.__clock.timers.size, 0, 'no timers left');

  // stopOnInput: untrusted (our own) events ignored, trusted ones stop it
  const ib = el({ innerText: 'Next' }); items = [ib];
  w = make({ querySelectorAll: () => items });
  w.__nimbus.start('i', 'click_every', { text: 'next', everyMs: 1000, stopOnInput: true }, 0);
  w.__listeners.wheel.forEach(f => f({ type: 'wheel', isTrusted: false })); assert.strictEqual(w.__nimbus.list().length, 1);
  w.__listeners.keydown.forEach(f => f({ type: 'keydown', key: 'Shift', isTrusted: true })); assert.strictEqual(w.__nimbus.list().length, 1);
  w.__listeners.wheel.forEach(f => f({ type: 'wheel', isTrusted: true }));
  assert.deepStrictEqual(w.__nimbus.list(), []); assert.ok(types(w).includes('takeover'));
  assert.strictEqual((w.__listeners.wheel || []).length, 1, 'ours removed (engine keeps its own)');
  // without stopOnInput nothing is attached
  w = make({ querySelectorAll: () => items }); w.__nimbus.start('n', 'click_every', { text: 'next', everyMs: 1000 }, 0);
  assert.strictEqual((w.__listeners.wheel || []).length, 1, 'nothing attached');
}

// ---- watch_page: appearance, change with new text, repeat, gone, debounce, abort
{
  let body = { innerText: 'Build running...' };
  let w = make({ body });
  w.__nimbus.start('w', 'watch_page', { text: 'build finished' }, 0);
  assert.strictEqual(w.__nimbus.list().length, 1);
  body.innerText = 'Build finished successfully';
  FakeMO.fire(); assert.strictEqual(w.events.filter(e => e.type === 'match').length, 0, 'debounced');
  w.__clock.advance(400);
  const m = last(w, 'match');
  assert.ok(m && /changed: .*Build finished successfully/.test(m.why), JSON.stringify(m));
  assert.strictEqual(last(w, 'ended').why, 'changed'); assert.deepStrictEqual(w.__nimbus.list(), []);

  // change mode with selector: reports the new text, ignores the unchanged
  const node = el({ innerText: 'Status: queued' });
  let there = true;
  w = make({ querySelector: (s) => (s === '#st' && there ? node : null) });
  w.__nimbus.start('s', 'watch_page', { selector: '#st', change: true }, 0);
  w.__clock.advance(5000); assert.strictEqual(w.events.filter(e => e.type === 'match').length, 0, 'unchanged: quiet');
  node.innerText = 'Status: done'; w.__clock.advance(2100);   // poll fallback, no MutationObserver event
  assert.ok(/changed: Status: done/.test(last(w, 'match').why));
  assert.strictEqual(last(w, 'match').stats.text, 'Status: done');

  // repeat: fires on every change, keeps running
  node.innerText = 'v1'; there = true;
  w = make({ querySelector: (s) => (s === '#st' ? node : null) });
  w.__nimbus.start('r', 'watch_page', { selector: '#st', change: true, repeat: true }, 0);
  node.innerText = 'v2'; w.__clock.advance(2100);
  node.innerText = 'v3'; w.__clock.advance(2100);
  assert.deepStrictEqual(w.events.filter(e => e.type === 'match').map(e => e.stats.text), ['v2', 'v3']);
  assert.strictEqual(w.__nimbus.list().length, 1, 'still running');
  w.__nimbus.stop('r', 'x'); assert.strictEqual(w.__clock.timers.size, 0);

  // regex appearance + price change + gone
  body = { innerText: 'order 123 pending' };
  w = make({ body });
  w.__nimbus.start('x', 'watch_page', { regex: 'order \\d+ shipped' }, 0);
  body.innerText = 'order 123 shipped'; w.__clock.advance(2100);
  assert.ok(/changed: order 123 shipped/.test(last(w, 'match').why));
  body = { innerText: 'Now $120.00' };
  w = make({ body });
  w.__nimbus.start('p', 'watch_page', { change: 'price' }, 0);
  body.innerText = 'Now $99.00'; w.__clock.advance(2100);
  assert.ok(/changed: \$99\.00/.test(last(w, 'match').why));
  body = { innerText: 'Loading spinner' };
  w = make({ body });
  w.__nimbus.start('g', 'watch_page', { text: 'spinner', gone: true }, 0);
  w.__clock.advance(2100); assert.strictEqual(w.events.filter(e => e.type === 'match').length, 0);
  body.innerText = 'Ready'; w.__clock.advance(2100); assert.ok(last(w, 'match'));

  // bad regex ends with an error message, does not throw
  w = make({ body: { innerText: 'x' } });
  w.__nimbus.start('b', 'watch_page', { regex: '(' }, 0);
  assert.ok(/error: bad regex/.test(last(w, 'ended').why)); assert.deepStrictEqual(w.__nimbus.list(), []);
}

// ---- load_more: clicks until gone, no growth for 3 tries, max clicks, abort
{
  let btn = el({ innerText: 'Show more' }), h = 100;
  let w = make({ querySelectorAll: () => (btn ? [btn] : []), scrollingElement: { get scrollHeight() { return h; } } });
  w.__nimbus.start('m', 'load_more', { everyMs: 1000 }, 0);
  w.__clock.advance(100); assert.strictEqual(btn.clicks, 1);
  h = 200; w.__clock.advance(1000); assert.strictEqual(btn.clicks, 2);
  const keep = btn; btn = null; h = 300; w.__clock.advance(3000);
  assert.ok(/everything is loaded/.test(last(w, 'ended').why), JSON.stringify(last(w, 'ended'))); assert.strictEqual(keep.clicks, 2);

  // height never changes: stops after 3 unchanged tries
  btn = el({ innerText: 'Load more' }); h = 100;
  w = make({ querySelectorAll: () => [btn], scrollingElement: { get scrollHeight() { return h; } } });
  w.__nimbus.start('s', 'load_more', { everyMs: 1000 }, 0);
  w.__clock.advance(10000);
  assert.ok(/nothing new is loading/.test(last(w, 'ended').why), JSON.stringify(last(w, 'ended')));
  assert.ok(btn.clicks >= 3 && btn.clicks <= 4, 'clicks ' + btn.clicks);

  // maxClicks while the page keeps growing
  btn = el({ innerText: 'Show more' }); h = 100;
  w = make({ querySelectorAll: () => [btn], scrollingElement: { get scrollHeight() { return (h += 50); } } });
  w.__nimbus.start('x', 'load_more', { everyMs: 500, maxClicks: 4 }, 0);
  w.__clock.advance(10000);
  assert.strictEqual(btn.clicks, 4); assert.ok(/clicked 4 times/.test(last(w, 'ended').why));

  // abort: no more clicks, no timers
  btn = el({ innerText: 'Show more' });
  w = make({ querySelectorAll: () => [btn], scrollingElement: { get scrollHeight() { return (h += 50); } } });
  w.__nimbus.start('a', 'load_more', { everyMs: 500 }, 0);
  w.__clock.advance(1200); const c = btn.clicks; w.__nimbus.stop('a', 'x');
  w.__clock.advance(5000); assert.strictEqual(btn.clicks, c); assert.strictEqual(w.__clock.timers.size, 0);
}

// ---- live adjust: a faster click_every does not wait out the old period; refresh keeps its time limit across a reload
{
  const btn = el({ innerText: 'Next' });
  const w = make({ querySelectorAll: () => [btn], body: { innerText: 'x' } });
  w.__nimbus.start('f', 'click_every', { text: 'next', everyMs: 10000 }, 0);
  w.__clock.advance(100); assert.strictEqual(btn.clicks, 1);
  w.__nimbus.set('f', { everyMs: 1000 });
  w.__clock.advance(1100); assert.strictEqual(btn.clicks, 2, 'new period applies at once');
  w.__nimbus.set('f', { everyMs: 20000 });
  w.__clock.advance(5000); assert.strictEqual(btn.clicks, 2, 'slower stretches the wait');
  w.__nimbus.stop('f', 'x'); assert.strictEqual(w.__clock.timers.size, 0);

  const r = make({ body: { innerText: 'x' } });
  r.__nimbus.start('r', 'refresh', { every_s: 100 }, 600000);
  const tok = JSON.parse(Array.from(r.__store.values())[0]);
  assert.ok(tok.deadline > 0, 'deadline stored for the re-arm after a reload');
  r.__nimbus.set('r', { every_s: 10 });
  r.__clock.advance(10100); assert.strictEqual(r.location.reloads, 1, 'faster refresh fires on the new schedule');

  // the in-page scroll comes from engine.js and kinds.js must not replace it
  const s = make({});
  assert.ok(s.__nimbus.kinds.scroll.set.toString().includes('pending'), 'engine scroll kept');
}

// ---- engine time limit stops a kind and clears its token
{
  const w = make({ body: { innerText: 'x' } });
  w.__nimbus.start('t', 'refresh', { every_s: 60 }, 10000);
  w.__clock.advance(10100);
  assert.deepStrictEqual(w.__nimbus.list(), []); assert.strictEqual(w.__store.size, 0);
}
console.log('loops_kinds ok');
