/* Nimbus checkout: content-script entry. Load order (see README): text, dom, a11y, observer, settle, wallet_hook, executor, content.
 * Runs in the ISOLATED world, document_idle, all_frames. Never register it with world: "MAIN". */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});
  const VERSION = '1.0.0';
  const MSG_NS = 'nimbus.checkout';

  function createEngine(win, deps) {
    deps = deps || {};
    const observer = NS.createObserver(win, deps);
    const executor = NS.createExecutor(win, deps, observer);
    const D = NS.dom;

    async function handle(msg) {
      if (!msg || msg.ns !== MSG_NS || typeof msg.type !== 'string') return { ok: false, error: { code: 'bad_request', message: 'unrecognised message' } };
      const base = { frame_origin: D.ownFrameOrigin(win), frame_path: D.framePathOf(win), is_top: win.top === win };
      try {
        switch (msg.type) {
          case 'ping': return Object.assign({ ok: true, version: VERSION, url_path: win.location.pathname }, base);
          case 'observe': return Object.assign({ ok: true, graph: observer.observe(msg.options || {}) }, base);
          case 'settle': return Object.assign({ ok: true }, base, { settle: await executor.settle(msg.options || {}) });
          case 'perform': return await executor.perform(msg.action);
          case 'find_clickable': return await executor.perform({ op: 'find_clickable', query: msg.query || {} });
          case 'set_frame_id': observer.setFrameId(msg.frame_id == null ? null : msg.frame_id); return Object.assign({ ok: true }, base);
          default: return Object.assign({ ok: false, error: { code: 'unknown_type', message: 'unknown message type' } }, base);
        }
      } catch (e) {
        return Object.assign({ ok: false, error: { code: 'internal', message: 'content script error' } }, base);
      }
    }
    return { handle, observer, executor, observe: (o) => observer.observe(o), perform: (a) => executor.perform(a), settle: (o) => executor.settle(o) };
  }

  function install(win) {
    const chromeApi = g.chrome;
    const deps = {};
    if (chromeApi && chromeApi.dom && typeof chromeApi.dom.openOrClosedShadowRoot === 'function') deps.openOrClosedShadowRoot = (el) => chromeApi.dom.openOrClosedShadowRoot(el);
    if (chromeApi && chromeApi.runtime && typeof chromeApi.runtime.sendMessage === 'function') {
      deps.networkIdle = () => new Promise((resolve) => {
        let done = false;
        const t = win.setTimeout(() => { if (!done) { done = true; resolve(true); } }, 300);
        try { chromeApi.runtime.sendMessage({ ns: 'nimbus.checkout.bg', type: 'network_idle' }, (r) => { if (done) return; done = true; win.clearTimeout(t); resolve(!r || r.idle !== false); }); } catch (e) { if (!done) { done = true; resolve(true); } }
      });
      if (!NS.wallet.getChannel()) NS.wallet.setChannel(NS.wallet.createRuntimeChannel(chromeApi));
    }
    const engine = createEngine(win, deps);
    if (chromeApi && chromeApi.runtime && chromeApi.runtime.onMessage && typeof chromeApi.runtime.onMessage.addListener === 'function') {
      chromeApi.runtime.onMessage.addListener((msg, sender, sendResponse) => {
        if (!msg || msg.ns !== MSG_NS) return false;
        if (sender && sender.id && chromeApi.runtime.id && sender.id !== chromeApi.runtime.id) return false; // only our own extension
        engine.handle(msg).then((r) => { try { sendResponse(JSON.parse(JSON.stringify(r))); } catch (e) { sendResponse({ ok: false, error: { code: 'serialize', message: 'response not serializable' } }); } });
        return true; // async response
      });
    }
    return engine;
  }

  NS.createEngine = createEngine;
  NS.version = VERSION;
  NS.MSG_NS = MSG_NS;
  if (!NS.noAutoStart && !NS.engine && typeof g.document !== 'undefined' && g.document) NS.engine = install(g);
})(typeof globalThis !== 'undefined' ? globalThis : this);
