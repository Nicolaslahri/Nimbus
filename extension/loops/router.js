// The service worker's side of loops: routes loop_* ops to the right tab, injects engine.js + kinds.js, forwards the
// page's events to the daemon, and runs 'refresh' itself (a reload would kill an in-page timer).
// importScripts("loops/router.js") from background.js. Exposes NimbusLoops.handle(req, tell, ctx) -> Promise|undefined.
(function (root) {
  const table = {};    // id -> {id, kind, params, tab, maxMs, timer, started, stats}
  let tell = () => {};

  async function pickTab(tabId) {
    if (tabId) return await chrome.tabs.get(tabId);
    const [t] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    if (!t) throw new Error('no active tab');
    return t;
  }
  async function inject(tabId) {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['loops/engine.js', 'loops/kinds.js'] });
  }
  async function pageCall(tabId, fn, args) {
    const [r] = await chrome.scripting.executeScript({ target: { tabId }, func: fn, args });
    return r && r.result;
  }
  const pageStart = (id, kind, params, maxMs) => window.__nimbus.start(id, kind, params, maxMs);
  const pageSet = (id, patch) => window.__nimbus.set(id, patch);
  const pageStop = (id, why) => window.__nimbus.stop(id, why);
  const pageList = () => (window.__nimbus ? window.__nimbus.list() : []);

  function ended(id, why) {
    const L = table[id];
    if (!L) return;
    clearTimeout(L.timer); clearTimeout(L.limit);
    delete table[id];
    tell({ loop: { id, type: 'ended', why } });
  }

  // refresh: reload every N seconds; after each load, optionally look for the thing the user waits for
  function refreshLoop(L) {
    const every = () => Math.max(5000, 1000 * (L.params.every_s || 60) / (L.params.speed || 1));
    const step = async () => {
      if (!table[L.id]) return;
      if (!L.paused) {
        try {
          await chrome.tabs.reload(L.tab);
          await new Promise((res) => { const on = (id, i) => { if (id === L.tab && i.status === 'complete') { chrome.tabs.onUpdated.removeListener(on); res(); } }; chrome.tabs.onUpdated.addListener(on); setTimeout(res, 15000); });
          L.stats.reloads = (L.stats.reloads || 0) + 1;
          tell({ loop: { id: L.id, type: 'tick', stats: { reloads: L.stats.reloads, ticks: L.stats.reloads } } });
          const u = L.params.until;
          if (u) {
            const hit = await pageCall(L.tab, (u) => {
              const body = (document.body && document.body.innerText) || '';
              if (u.text) return body.toLowerCase().includes(String(u.text).toLowerCase());
              if (u.selector) return !!document.querySelector(u.selector);
              if (u.change === 'price') { const m = body.match(/[$€£₹]\s?[\d,]+(?:\.\d+)?/); const v = m ? m[0] : null; const k = '__nimbusPrice'; const old = sessionStorage.getItem(k); if (v) sessionStorage.setItem(k, v); return old !== null && v !== null && old !== v; }
              return false;
            }, [u]);
            if (hit) { tell({ loop: { id: L.id, type: 'match', why: 'Found it after ' + L.stats.reloads + ' refreshes' } }); return ended(L.id, 'found it'); }
          }
        } catch (e) { return ended(L.id, 'the tab is gone'); }
      }
      L.timer = setTimeout(step, every());
    };
    L.timer = setTimeout(step, every());
  }

  async function start(req) {
    const tab = await pickTab(req.tab);
    const L = { id: req.id, kind: req.kind, params: req.params || {}, tab: tab.id, started: Date.now(), stats: {}, paused: false };
    table[L.id] = L;
    if (req.maxMs > 0) L.limit = setTimeout(() => { if (L.kind !== 'refresh') return; ended(L.id, 'time limit'); }, req.maxMs);
    if (req.kind === 'refresh') { refreshLoop(L); return { tab: tab.id }; }
    await inject(tab.id);
    const ok = await pageCall(tab.id, pageStart, [L.id, L.kind, L.params, req.maxMs || 0]);
    if (ok === false) { delete table[L.id]; throw new Error('the page could not start ' + req.kind); }
    return { tab: tab.id };
  }

  async function handle(req, tellFn) {
    if (tellFn) tell = tellFn;
    switch (req.op) {
      case 'loop_start': return await start(req);
      case 'loop_set': {
        const L = table[req.id];
        if (!L) throw new Error('no such loop ' + req.id);
        if (L.kind === 'refresh') { if ('paused' in req.patch) L.paused = !!req.patch.paused; Object.assign(L.params, req.patch); return {}; }
        await pageCall(L.tab, pageSet, [req.id, req.patch || {}]);
        return {};
      }
      case 'loop_stop': {
        const ids = req.id === 'all' ? Object.keys(table) : [req.id];
        for (const id of ids) {
          const L = table[id];
          if (!L) continue;
          clearTimeout(L.timer); clearTimeout(L.limit);
          delete table[id];
          if (L.kind !== 'refresh') { try { await pageCall(L.tab, pageStop, [id, req.why || 'stopped']); } catch (e) { /* tab gone */ } }
        }
        return {};
      }
      case 'loop_list': {
        const loops = Object.values(table).map(L => ({ id: L.id, kind: L.kind, tab: L.tab, paused: L.paused }));
        return { loops };
      }
    }
    return undefined;
  }

  // the page's events -> the daemon
  chrome.runtime.onMessage.addListener((msg, sender) => {
    if (!msg || !msg.nimbusLoop) return;
    const e = msg.nimbusLoop;
    if (e.type === 'ended' || e.type === 'takeover' || e.type === 'error') delete table[e.id];
    tell({ loop: e });
  });
  // a closed tab or a navigation away kills in-page loops; refresh survives its own reloads
  chrome.tabs.onRemoved.addListener((tabId) => {
    for (const L of Object.values(table)) if (L.tab === tabId) ended(L.id, 'the tab closed');
  });
  chrome.tabs.onUpdated.addListener((tabId, info) => {
    if (info.status !== 'loading' || !info.url) return;
    for (const L of Object.values(table)) if (L.tab === tabId && L.kind !== 'refresh') ended(L.id, 'the page changed');
  });

  root.NimbusLoops = { handle, table, _tellSetter: (f) => { tell = f; } };
})(self);
