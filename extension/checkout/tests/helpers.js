'use strict';
const { JSDOM, VirtualConsole } = require('jsdom');
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const FILES = ['text', 'dom', 'a11y', 'observer', 'settle', 'wallet_hook', 'executor', 'content'];
const SRC = FILES.map((f) => fs.readFileSync(path.join(ROOT, f + '.js'), 'utf8'));
const CORPUS = process.env.NIMBUS_CORPUS || path.join(__dirname, '..', '..', '..', 'tests', 'fixtures', 'checkout');

const json = (x) => JSON.parse(JSON.stringify(x === undefined ? null : x));

/**
 * Load html into jsdom and inject the content scripts the way the manifest would (same order, same window).
 * opts: url, layout (fake non-zero rects), scripts (run page scripts), closedShadow (record closed roots for the openOrClosed dep),
 *       ancestors (fake location.ancestorOrigins), top (override window.top === window?)
 */
function load(html, opts) {
  opts = opts || {};
  const closed = new WeakMap();
  const dom = new JSDOM(html, {
    url: opts.url || 'https://shop.example/checkout?token=SECRETQ#frag',
    runScripts: opts.scripts ? 'dangerously' : 'outside-only',
    pretendToBeVisual: true,
    virtualConsole: new VirtualConsole(),
    beforeParse(w) {
      w.NimbusCheckout = opts.chrome ? {} : { noAutoStart: true };
      if (opts.chrome) w.chrome = opts.chrome;
      const orig = w.Element.prototype.attachShadow;
      w.Element.prototype.attachShadow = function (init) { const r = orig.call(this, init); if (init && init.mode === 'closed') closed.set(this, r); return r; };
      if (opts.layout) {
        w.Element.prototype.getBoundingClientRect = function () {
          let wd = 120, ht = 24;
          if (this.hasAttribute && this.hasAttribute('data-zero')) { wd = 0; ht = 0; }
          if (this.hasAttribute && this.hasAttribute('data-offscreen')) return { x: -500, y: 10, left: -500, top: 10, width: 100, height: 20, right: -400, bottom: 30 };
          return { x: 10, y: 10, left: 10, top: 10, width: wd, height: ht, right: 10 + wd, bottom: 10 + ht };
        };
      }
      if (opts.ancestors) {
        Object.defineProperty(w.location, 'ancestorOrigins', { get: () => opts.ancestors });
      }
    },
  });
  const w = dom.window;
  for (let i = 0; i < FILES.length; i++) w.eval(SRC[i] + '\n//# sourceURL=' + FILES[i] + '.js');
  const deps = Object.assign({}, opts.deps || {});
  if (opts.nonTop) deps.isTop = () => false;
  if (opts.closedShadow) deps.openOrClosedShadowRoot = (el) => el.shadowRoot || closed.get(el) || null;
  const NS = w.NimbusCheckout;
  const engine = opts.chrome ? NS.engine : NS.createEngine(w, deps);
  return { dom, w, NS, engine, deps, doc: w.document, observe: (o) => json(engine.observe(o)), perform: (a) => engine.perform(a).then(json) };
}

const find = (graph, pred) => graph.nodes.find(pred);
const byIdent = (graph, id) => graph.nodes.find((n) => n.ident === id);

/** wallet channel stub with canary values; records requests and never leaks values elsewhere */
function stubChannel(map, opts) {
  opts = opts || {};
  const calls = [];
  return {
    calls,
    async deliver(req) {
      calls.push(JSON.parse(JSON.stringify(req)));
      if (opts.before) await opts.before(req);
      if (opts.refuse) return { ok: false, reason: 'denied' };
      const v = map[req.role];
      return v == null ? { ok: false, reason: 'no_such_role' } : { ok: true, value: v };
    },
    async verifyPayToken(req) { calls.push({ pay: JSON.parse(JSON.stringify(req)) }); return opts.payOk === true; },
  };
}

module.exports = { load, json, find, byIdent, stubChannel, CORPUS, ROOT };
