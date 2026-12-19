// Nimbus page actions: wait_for (DOM side). URL, title and load conditions live in the service worker (ops/act.js)
// because they must survive a navigation, which destroys this script. Needs util.js.
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const { fail, until, deepQueryAll, isVisible, lc, now } = A;

  // page-world fetch/XHR counter (content/actions/net-main.js) reports here
  const net = (A.net = A.net || { inflight: 0, last: -1, hooked: false });
  if (!net.listening) {
    net.listening = true;
    document.addEventListener("__nimbus_net", (e) => {
      try { const d = JSON.parse(e.detail); net.inflight = d.inflight | 0; net.last = Number(d.last) || net.last; net.hooked = true; } catch (err) { /* ignore */ }
    }, true);
  }
  function lastNetActivity() {
    let last = net.last;
    try {
      const es = performance.getEntriesByType("resource");
      for (let i = es.length - 1; i >= 0 && i > es.length - 40; i--) last = Math.max(last, es[i].responseEnd || 0);
    } catch (e) { /* none */ }
    return last;
  }

  function pageText() {
    const b = document.body;
    return b ? String(b.innerText != null ? b.innerText : b.textContent || "") : "";
  }
  function deepText() {
    let t = pageText();
    let n = 0;
    for (const el of document.querySelectorAll("*")) {
      if (++n > 3000) break;
      if (el.shadowRoot) t += "\n" + (el.shadowRoot.textContent || "");
      else if (el.tagName === "IFRAME") { try { const b = el.contentDocument && el.contentDocument.body; t += "\n" + (b ? (b.innerText != null ? b.innerText : b.textContent) : ""); } catch (e) { /* cross-origin */ } }
    }
    return t;
  }

  A.wait_for = async function wait_for(a) {
    const timeout = Math.max(50, Math.min(Number(a.timeout != null ? a.timeout : 10000) || 10000, 120000));
    const t0 = now();
    const gen = A.state.abortGen;
    const conds = [];
    const state = a.state || "visible";
    if (!/^(visible|hidden|attached|detached)$/.test(state)) fail("bad_args", "unknown state " + state, "Use visible, hidden, attached or detached.");
    if (a.selector) conds.push(["selector", () => {
      const els = deepQueryAll(a.selector, { limit: 500 });
      const f = a.text ? els.filter((e) => A.matchText(e, a.text, a.exact)) : els;
      if (a.count != null) return f.filter(isVisible).length >= Number(a.count);
      if (state === "attached") return f.length > 0;
      if (state === "detached") return f.length === 0;
      const vis = f.filter(isVisible);
      return state === "visible" ? vis.length > 0 : vis.length === 0;
    }]);
    else if (a.text) conds.push(["text", () => { const w = lc(a.text); return lc(pageText()).includes(w) || lc(deepText()).includes(w); }]);
    if (a.role || a.name) conds.push(["element", () => { const r = A.findAll({ role: a.role, name: a.name, exact: a.exact }); return !!(r && r.length); }]);
    if (a.text_gone) conds.push(["text_gone", () => !lc(deepText()).includes(lc(a.text_gone))]);
    if (a.ready || a.load) conds.push(["load", () => document.readyState === "complete"]);
    let lastMut = now(), obs = null;
    if (a.dom_settle) {
      const ms = a.dom_settle === true ? 300 : Math.max(30, Number(a.dom_settle));
      obs = new MutationObserver(() => { lastMut = now(); });
      obs.observe(document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true });
      conds.push(["dom_settle", () => now() - lastMut >= ms]);
    }
    if (a.network_idle) {
      const ms = a.network_idle === true ? 500 : Math.max(50, Number(a.network_idle));
      const startedAt = now();
      conds.push(["network_idle", () => document.readyState === "complete" && net.inflight <= 0 && now() - Math.max(lastNetActivity(), startedAt - ms + 100) >= ms]);
    }
    if (!conds.length) fail("bad_args", "wait_for needs a condition", "Pass selector, text, text_gone, dom_settle, network_idle or url.");
    const unmet = () => conds.filter(([, f]) => { try { return !f(); } catch (e) { if (e instanceof A.ActErr) throw e; return true; } }).map(([n]) => n);
    const anyMode = !!a.any;
    const check = () => {
      const u = unmet();
      if (anyMode ? u.length < conds.length : u.length === 0) return { met: conds.map(([n]) => n).filter((n) => !u.includes(n)) };
      return null;
    };
    try {
      const r = await until(check, timeout, 100);
      if (r && r.__err) throw r.__err;
      if (A.aborted(gen)) fail("stopped", "the wait was stopped", "The user pressed Stop.");
      if (!r) fail("timeout", "timed out after " + Math.round(now() - t0) + " ms waiting for " + unmet().join(", "), "The page may be slow or the condition wrong. Read the page to see what is there.", { unmet: unmet() });
      return { waited_ms: Math.round(now() - t0), met: r.met };
    } finally { if (obs) obs.disconnect(); }
  };
})();
