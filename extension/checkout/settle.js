/* Nimbus checkout: wait for the page to settle (mutation quiet + resource quiet + optional network idle signal). */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});
  const D = NS.dom;

  function resourceCount(win) {
    try { return win.performance.getEntriesByType('resource').length; } catch (e) { return 0; }
  }
  function busy(doc) {
    if (doc.readyState && doc.readyState !== 'complete') return true;
    const b = doc.querySelector('[aria-busy="true"]');
    return !!b;
  }

  /**
   * opts: { quietMs=250, maxMs=6000, tickMs=40 }; deps.networkIdle?: () => boolean|Promise<boolean>
   * (the background supplies a webRequest-based signal; without it resource-timing quiet is used)
   */
  function waitForSettle(win, deps, opts) {
    opts = opts || {};
    deps = deps || {};
    const quiet = opts.quietMs == null ? 250 : opts.quietMs;
    const max = opts.maxMs == null ? 6000 : opts.maxMs;
    const tick = opts.tickMs || 40;
    const doc = win.document;
    const clock = deps.now || (() => Date.now());
    return new Promise((resolve) => {
      const start = clock();
      let last = start, mutations = 0, rc = resourceCount(win), done = false;
      const mo = new win.MutationObserver(() => { mutations++; last = clock(); });
      const opt = { childList: true, subtree: true, attributes: true, characterData: true };
      try { mo.observe(doc, opt); } catch (e) { /* ignore */ }
      try { for (const el of D.collectElements(doc, deps).elements) { const sh = D.shadowOf(el, deps); if (sh) mo.observe(sh.root, opt); } } catch (e) { /* ignore */ }
      const finish = (reason) => {
        if (done) return; done = true; mo.disconnect();
        resolve({ settled: reason === 'quiet', reason, waited_ms: clock() - start, mutations, timed_out: reason === 'timeout' });
      };
      const loop = async () => {
        if (done) return;
        const t = clock();
        const n = resourceCount(win);
        if (n !== rc) { rc = n; last = t; }
        if (busy(doc)) last = t;
        let idle = true;
        if (deps.networkIdle) { try { idle = !!(await deps.networkIdle()); } catch (e) { idle = true; } }
        if (!idle) last = clock();
        if (clock() - last >= quiet) return finish('quiet');
        if (clock() - start >= max) return finish('timeout');
        win.setTimeout(loop, tick);
      };
      win.setTimeout(loop, tick);
    });
  }

  NS.settle = { waitForSettle };
})(typeof globalThis !== 'undefined' ? globalThis : this);
