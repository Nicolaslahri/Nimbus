import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createIndicator } from '../../src/safety/indicator-control.js';

const RAW = readFileSync(new URL('../../src/content/indicator.js', import.meta.url), 'utf8');
// jsdom never produces trusted events, so the isTrusted guard is routed through a test flag. The guard must exist.
assert.equal(RAW.split('!e.isTrusted').length - 1, 2, 'indicator.js must check isTrusted on Stop and on the Allow or Not now handler');
const SRC = RAW.replaceAll('!e.isTrusted', '!(e.isTrusted || globalThis.__trustClicks)');
let JSDOM;
try { ({ JSDOM } = createRequire(import.meta.url)('jsdom')); } catch { /* jsdom not installed */ }
const skip = JSDOM ? false : 'jsdom not installed';

function page() {
  const dom = new JSDOM('<!doctype html><body><p>page</p></body>', { runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  const roots = [];
  const orig = w.Element.prototype.attachShadow;
  w.Element.prototype.attachShadow = function (init) { const r = orig.call(this, { ...init, mode: 'open' }); roots.push(r); return r; };
  const sent = [];
  w.chrome = { runtime: { sendMessage: (m) => { sent.push(m); return Promise.resolve(); } } };
  w.eval(SRC);
  return { w, roots, sent, ind: w.__nimbus.indicator };
}
const click = (w, el) => { w.__trustClicks = true; el.click(); w.__trustClicks = false; };

test('show attaches one host with a closed-style shadow banner and the right words', { skip }, () => {
  const { w, roots, ind } = page();
  ind.show({ badge: 'Clicking' });
  const hosts = w.document.querySelectorAll('nimbus-hands-indicator');
  assert.equal(hosts.length, 1);
  const txt = roots[0].textContent;
  assert.match(txt, /Nimbus is controlling this tab/);
  assert.equal(roots[0].querySelector('.badge').textContent, 'Clicking');
  assert.equal(roots[0].querySelector('.stop').textContent, 'Stop');
  ind.show({ badge: 'Typing' });
  assert.equal(w.document.querySelectorAll('nimbus-hands-indicator').length, 1);
  assert.equal(roots.length, 1);
});

test('loading the script twice does not double up', { skip }, () => {
  const { w } = page();
  const first = w.__nimbus.indicator;
  w.eval(SRC);
  assert.equal(w.__nimbus.indicator, first);
});

test('Stop click sends nimbus.stop and hides', { skip }, () => {
  const { w, roots, sent, ind } = page();
  ind.show({ badge: 'Clicking' });
  click(w, roots[0].querySelector('.stop'));
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{ type: 'nimbus.stop' }]);
  assert.equal(ind.active, false);
});

test('a synthetic click from page script does nothing', { skip }, () => {
  const { w, roots, sent, ind } = page();
  ind.show({ badge: 'x' });
  roots[0].querySelector('.stop').click(); // untrusted, like a page script would send
  assert.equal(sent.length, 0);
  assert.equal(ind.active, true);
});

test('ask shows the question as text (not markup) and Allow sends the decision', { skip }, () => {
  const { w, roots, sent, ind } = page();
  ind.ask({ id: 'c_1', text: '<img src=x onerror=alert(1)> Buy now' });
  const card = roots[0].querySelector('.card');
  assert.ok(card.classList.contains('open'));
  assert.equal(card.querySelector('img'), null);
  assert.match(card.textContent, /Buy now/);
  click(w, roots[0].querySelector('.allow'));
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{ type: 'nimbus.confirm', id: 'c_1', approve: true }]);
  assert.ok(!card.classList.contains('open'));
});

test('Not now declines and hides', { skip }, () => {
  const { w, roots, sent, ind } = page();
  ind.ask({ id: 'c_2', text: 'Download a file' });
  click(w, roots[0].querySelector('.deny'));
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{ type: 'nimbus.confirm', id: 'c_2', approve: false }]);
  assert.equal(ind.active, false);
});

test('the banner puts itself back if the page removes it', { skip }, async () => {
  const { w, ind } = page();
  ind.show({ badge: 'x' });
  w.document.querySelector('nimbus-hands-indicator').remove();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(w.document.querySelectorAll('nimbus-hands-indicator').length, 1);
});

test('hide removes the host after the fade', { skip }, async () => {
  const { w, ind } = page();
  ind.show({});
  ind.hide();
  await new Promise((r) => setTimeout(r, 400));
  assert.equal(w.document.querySelectorAll('nimbus-hands-indicator').length, 0);
});

test('background controller injects once when missing, ignores restricted pages', async () => {
  const log = [];
  let present = false;
  const scripting = {
    async executeScript(o) {
      log.push(o.files ? 'inject' : 'call');
      if (o.files) { present = true; return []; }
      return [{ result: present ? 'ok' : 'missing' }];
    },
  };
  const c = createIndicator({ scripting });
  assert.equal(await c.show(5, { badge: 'x' }), true);
  assert.deepEqual(log, ['call', 'inject', 'call']);
  log.length = 0;
  await c.show(5, {});
  assert.deepEqual(log, ['call']);
  assert.deepEqual(c.tabs, [5]);
  await c.hideAll();
  assert.deepEqual(c.tabs, []);
  const bad = createIndicator({ scripting: { async executeScript() { throw new Error('Cannot access chrome:// url'); } } });
  assert.equal(await bad.show(1, {}), false);
});

test('hide on a tab with no banner does not inject one', async () => {
  const log = [];
  const c = createIndicator({ scripting: { async executeScript(o) { log.push(o.files ? 'inject' : 'call'); return [{ result: 'missing' }]; } } });
  await c.hide(3);
  assert.deepEqual(log, ['call']);
});
