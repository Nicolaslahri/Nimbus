// Nimbus loop router: the service worker's side of continuous loops.
//
//   importScripts("loops/router.js");           // from background.js
//   const router = createLoopRouter(chrome, tell);   // tell(frame) sends a JSON frame over the websocket
//   ws.onopen    -> router.sendHello()          // reconciliation: {loops:[...]} of what is really still running
//   loop_* ops   -> router.handleOp(op, msg)    // msg = the full request; returns the reply's data
//   daemon ping  -> router.heartbeat()          // keeps engines alive, re-arms what the page lost
//
// MANIFEST ADDITIONS NEEDED (extension/manifest.json "permissions"): "storage" (chrome.storage.session keeps the
// loop map across worker restarts; the router falls back to memory without it) and "webNavigation" (optional:
// re-arming on navigation; tabs.onUpdated status 'complete' is used when it is missing). "scripting", "tabs" and
// <all_urls> are already there.
//
// Ops (all pinned to a tab id chosen once, at start; never "the active tab" afterwards):
//   loop_start{id,kind,params,maxMs,tab}  loop_set{id,patch}  loop_stop{id|'all',why}  loop_list
// Frames out (id-less): {loop:{id,type,why,stats}} for engine events, tab closed ('ended'), switched away ('hidden'),
// and {loops:[{id,kind,tab,paused,started,params}]} as the hello.
//
// Kinds run in the page (engine.js: window.__nimbus) except 'refresh', which the worker drives (a reload would kill
// an in-page timer). Re-armable kinds (refresh, click, click_every, watch, watch_page) are started again after the
// pinned tab navigates; scroll and friends end with 'the page changed' because their page is gone.
// Injection uses globalThis.ensureEngine / globalThis.installKinds when engine.js/kinds.js provide them, else files.
(function (root) {
  const WORKER_KINDS = new Set(['refresh']);
  const REARM_KINDS = new Set(['refresh', 'click', 'click_every', 'watch', 'watch_page']);
  const ENDING = new Set(['ended', 'takeover', 'error']);
  const KEY = 'nimbusLoops';

  // functions that run inside the page (serialised by executeScript: they must be self-contained)
  function pageStart(id, kind, params, maxMs) { return !!(window.__nimbus && window.__nimbus.start(id, kind, params, maxMs)); }
  function pageSet(id, patch) { return !!(window.__nimbus && window.__nimbus.set(id, patch)); }
  function pageStop(id, why) { return !!(window.__nimbus && window.__nimbus.stop(id, why)); }
  function pageList() { return window.__nimbus ? window.__nimbus.list().map(function (l) { return { id: l.id, kind: l.kind, paused: l.paused }; }) : null; }
  function pageUntil(u) {
    const body = (document.body && document.body.innerText) || '';
    if (u.text) return body.toLowerCase().includes(String(u.text).toLowerCase());
    if (u.selector) return !!document.querySelector(u.selector);
    if (u.change === 'price') {
      const m = body.match(/[$€£₹]\s?[\d,]+(?:\.\d+)?/); const v = m ? m[0] : null; const k = '__nimbusPrice';
      const old = sessionStorage.getItem(k); if (v) sessionStorage.setItem(k, v);
      return old !== null && v !== null && old !== v;
    }
    return false;
  }

  function createLoopRouter(chromeApi, send, opts) {
    opts = opts || {};
    const api = chromeApi || root.chrome;
    const now = opts.now || Date.now;
    const setT = opts.setTimeout || root.setTimeout.bind(root);
    const clearT = opts.clearTimeout || root.clearTimeout.bind(root);
    const tell = (f) => { try { send && send(f); } catch (e) { /* socket closed */ } };
    const map = {};            // id -> {id, tab, kind, params, maxMs, started, paused}
    const timers = {};         // id -> {timer, limit} for worker kinds
    const injected = new Set();// tab ids whose page has engine + kinds
    const awayFlag = {};       // id -> true while the user is on another tab
    const rearming = new Set();// tab ids being re-armed right now
    const store = api.storage && api.storage.session && api.storage.session.get ? api.storage.session : null;

    // ---- persistence
    function persist() {
      if (!store) return;
      try { const r = store.set({ [KEY]: JSON.parse(JSON.stringify(map)) }); if (r && r.catch) r.catch(() => {}); } catch (e) { /* memory only */ }
    }
    const ready = (async () => {
      if (!store) return;
      try {
        const got = await store.get(KEY);
        const saved = (got && got[KEY]) || {};
        for (const id of Object.keys(saved)) {
          if (map[id]) continue;
          try { await api.tabs.get(saved[id].tab); } catch (e) { tell({ loop: { id, type: 'ended', why: 'tab closed' } }); continue; }
          map[id] = saved[id];
          if (WORKER_KINDS.has(map[id].kind)) armWorker(map[id]);
        }
        persist();
      } catch (e) { /* storage unavailable: memory only */ }
    })();

    // ---- page calls
    async function pageCall(tabId, fn, args) {
      const r = await api.scripting.executeScript({ target: { tabId }, func: fn, args: args || [] });
      return r && r[0] && r[0].result;
    }
    async function inject(tabId) {
      if (injected.has(tabId)) return;
      const g = root;
      if (typeof g.ensureEngine === 'function' && typeof g.installKinds === 'function') {
        await api.scripting.executeScript({ target: { tabId }, func: g.ensureEngine });
        await api.scripting.executeScript({ target: { tabId }, func: g.installKinds });
      } else {   // no importScripts globals: inject the files themselves
        await api.scripting.executeScript({ target: { tabId }, files: ['loops/engine.js', 'loops/kinds.js'] });
      }
      injected.add(tabId);
    }
    // a stale 'injected' flag (page reloaded behind our back) costs one retry
    async function pageStartWithRetry(L, remaining) {
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          await inject(L.tab);
          return await pageCall(L.tab, pageStart, [L.id, L.kind, L.params, remaining]);
        } catch (e) {
          if (attempt) throw e;
          injected.delete(L.tab);
        }
      }
    }

    const view = (L) => ({ id: L.id, kind: L.kind, tab: L.tab, paused: !!L.paused, started: L.started, params: L.params });

    function forget(id) {
      const t = timers[id];
      if (t) { clearT(t.timer); clearT(t.limit); delete timers[id]; }
      delete map[id]; delete awayFlag[id];
      persist();
    }
    function ended(id, why, type) {
      if (!map[id]) return;
      forget(id);
      tell({ loop: { id, type: type || 'ended', why } });
    }

    // ---- refresh: the worker reloads the pinned tab every N seconds, optionally until something shows up
    function waitComplete(tabId, ms) {
      return new Promise((res) => {
        let t;
        const on = (id, info) => { if (id === tabId && info.status === 'complete') done(); };
        const done = () => { api.tabs.onUpdated.removeListener(on); clearT(t); res(); };
        t = setT(done, ms);
        api.tabs.onUpdated.addListener(on);
      });
    }
    function armWorker(L) {
      const t = timers[L.id] = timers[L.id] || {};
      clearT(t.timer);
      const every = () => Math.max(L.params.every_ms ? 50 : 5000, L.params.every_ms || (1000 * (L.params.every_s || 60) / (L.params.speed || 1)));
      const step = async () => {
        if (!map[L.id]) return;
        t.busy = true;
        try { await stepBody(); } finally { t.busy = false; }
      };
      const stepBody = async () => {
        if (!L.paused) {
          try {
            await api.tabs.reload(L.tab);
            await waitComplete(L.tab, L.params.load_timeout_ms || 15000);
            if (!map[L.id]) return;
            L.stats = L.stats || {}; L.stats.reloads = (L.stats.reloads || 0) + 1;
            tell({ loop: { id: L.id, type: 'tick', stats: { reloads: L.stats.reloads, ticks: L.stats.reloads } } });
            if (L.params.until && await pageCall(L.tab, pageUntil, [L.params.until])) {
              tell({ loop: { id: L.id, type: 'match', why: 'Found it after ' + L.stats.reloads + ' refreshes' } });
              return ended(L.id, 'found it');
            }
          } catch (e) { return ended(L.id, 'tab closed'); }
        }
        if (map[L.id]) t.timer = setT(step, every());
      };
      t.timer = setT(step, every());
      if (L.maxMs > 0 && !t.limit) t.limit = setT(() => ended(L.id, 'time limit'), Math.max(0, L.maxMs - (now() - L.started)));
    }

    // ---- ops
    async function pickTab(tabId) {
      if (tabId != null) return (await api.tabs.get(tabId)).id;
      const tabs = await api.tabs.query({ active: true, lastFocusedWindow: true });
      if (!tabs || !tabs[0]) throw new Error('no active tab');
      return tabs[0].id;
    }

    async function start(msg) {
      await ready;
      if (!msg.id || !msg.kind) throw new Error('loop_start needs id and kind');
      if (map[msg.id]) await stop(msg.id, 'restarted');
      const tab = await pickTab(msg.tab);                       // pinned from here on
      const L = { id: msg.id, kind: msg.kind, tab, params: Object.assign({}, msg.params), maxMs: msg.maxMs || 0, started: now(), paused: false, stats: {} };
      map[L.id] = L;
      if (WORKER_KINDS.has(L.kind)) armWorker(L);
      else {
        let ok;
        try { ok = await pageStartWithRetry(L, L.maxMs); } catch (e) { delete map[L.id]; throw e; }
        if (!ok) { delete map[L.id]; throw new Error('the page could not start ' + L.kind); }
      }
      persist();
      return { id: L.id, tab, kind: L.kind, state: 'running', loops: Object.values(map).map(view) };
    }

    async function set(msg) {
      await ready;
      const L = map[msg.id];
      if (!L) throw new Error('no such loop ' + msg.id);
      const patch = Object.assign({}, msg.patch);
      if ('paused' in patch) L.paused = !!patch.paused;
      if (!WORKER_KINDS.has(L.kind)) {
        const ok = await pageCall(L.tab, pageSet, [L.id, Object.assign({}, patch)]);   // one executeScript: the whole latency path
        if (!ok) throw new Error('the page lost loop ' + L.id);
      }
      delete patch.paused;
      Object.assign(L.params, patch);
      const wt = timers[L.id];
      if (WORKER_KINDS.has(L.kind) && wt && !wt.busy && !L.paused && ('speed' in patch || 'every_s' in patch || 'every_ms' in patch)) armWorker(L);   // faster/slower now, not after the old wait
      persist();
      return { id: L.id, kind: L.kind, tab: L.tab, state: L.paused ? 'paused' : 'running', params: L.params };
    }

    async function stop(id, why) {
      await ready;
      const ids = id === 'all' ? Object.keys(map) : [id];
      const gone = [];
      for (const i of ids) {
        const L = map[i];
        if (!L) continue;
        forget(i);                 // every loop is forgotten first, so none waits behind a slow tab
        gone.push(L);
      }
      // tell the pages in parallel, each with a deadline: a frozen tab must not delay the others
      await Promise.all(gone.filter((L) => !WORKER_KINDS.has(L.kind)).map((L) => {
        let tm;
        return Promise.race([
          pageCall(L.tab, pageStop, [L.id, why || 'stopped']).catch(() => {}),   // tab gone
          new Promise((res) => { tm = setT(res, 1500); }),
        ]).then(() => clearT(tm));
      }));
      return { stopped: gone.length };
    }

    async function list() { await ready; return { loops: Object.values(map).map(view) }; }

    async function handleOp(op, msg) {
      msg = msg || {};
      switch (op) {
        case 'loop_start': return await start(msg);
        case 'loop_set': return await set(msg);
        case 'loop_stop': return await stop(msg.id, msg.why);
        case 'loop_list': return await list();
      }
      return undefined;
    }

    // ---- hello + heartbeat: find out what the pages really still run
    async function probe(L) {
      try {
        const live = await pageCall(L.tab, pageList, []);
        return Array.isArray(live) && live.some((x) => x.id === L.id);
      } catch (e) { return null; }   // null: the tab itself is gone / not scriptable
    }
    async function reconcile() {
      await ready;
      for (const L of Object.values(map)) {
        if (WORKER_KINDS.has(L.kind)) { if (!timers[L.id]) armWorker(L); continue; }
        const alive = await probe(L);
        if (alive) continue;
        if (alive === null) { ended(L.id, 'tab closed'); continue; }
        injected.delete(L.tab);
        if (REARM_KINDS.has(L.kind) && await rearm(L)) continue;
        ended(L.id, 'the page lost it');
      }
    }
    async function sendHello() {
      await reconcile();
      tell({ loops: Object.values(map).map(view) });
    }
    async function heartbeat() { await reconcile(); return Object.keys(map).length; }

    // ---- re-arm after a navigation
    async function rearm(L) {
      const remaining = L.maxMs > 0 ? Math.max(1, L.maxMs - (now() - L.started)) : 0;
      try {
        const ok = await pageStartWithRetry(L, remaining);
        if (!ok) return false;
        if (L.paused) await pageCall(L.tab, pageSet, [L.id, { paused: true }]);
        return true;
      } catch (e) { return false; }
    }
    function onLoading(tabId) {
      injected.delete(tabId);
      for (const L of Object.values(map)) {
        if (L.tab !== tabId || WORKER_KINDS.has(L.kind) || REARM_KINDS.has(L.kind)) continue;
        ended(L.id, 'the page changed');
      }
    }
    async function onComplete(tabId) {
      if (rearming.has(tabId)) return;
      const mine = Object.values(map).filter((L) => L.tab === tabId && REARM_KINDS.has(L.kind) && !WORKER_KINDS.has(L.kind));
      if (!mine.length) return;
      rearming.add(tabId);
      try {
        injected.delete(tabId);
        for (const L of mine) {
          if (!map[L.id]) continue;
          if (await rearm(L)) tell({ loop: { id: L.id, type: 'rearmed', why: 'page loaded', stats: L.stats || {} } });
          else ended(L.id, 'could not re-arm after navigation');
        }
      } finally { rearming.delete(tabId); }
    }

    // ---- browser events
    if (api.runtime && api.runtime.onMessage) {
      api.runtime.onMessage.addListener((msg, sender) => {
        if (!msg || !msg.nimbusLoop) return;
        const e = msg.nimbusLoop;
        const L = map[e.id];
        if (L && sender && sender.tab && sender.tab.id !== L.tab) return;   // a stale page, not the pinned tab
        if (ENDING.has(e.type)) forget(e.id);
        tell({ loop: { id: e.id, type: e.type, why: e.why, stats: e.stats } });
      });
    }
    if (api.tabs) {
      api.tabs.onRemoved.addListener((tabId) => {
        injected.delete(tabId);
        for (const L of Object.values(map)) if (L.tab === tabId) ended(L.id, 'tab closed');
      });
      api.tabs.onUpdated.addListener((tabId, info) => {
        if (info.status === 'loading') onLoading(tabId);
        else if (info.status === 'complete') onComplete(tabId);
      });
      if (api.tabs.onActivated) api.tabs.onActivated.addListener((a) => {
        for (const L of Object.values(map)) {
          if (!L.params || !L.params.stopOnSwitch) continue;
          if (L.tab !== a.tabId) {
            if (!awayFlag[L.id]) { awayFlag[L.id] = true; tell({ loop: { id: L.id, type: 'hidden', why: 'switched away' } }); }
          } else delete awayFlag[L.id];
        }
      });
    }
    if (api.webNavigation && api.webNavigation.onCompleted) {
      api.webNavigation.onCompleted.addListener((d) => { if (d && d.frameId === 0) onComplete(d.tabId); });
    }

    return { handleOp, sendHello, heartbeat, map, ready, _injected: injected };
  }

  root.createLoopRouter = createLoopRouter;
  // background.js compatibility: NimbusLoops.handle(req, tell) builds the router on first use
  let shared = null;
  if (typeof root.chrome !== 'undefined' && root.chrome && root.chrome.scripting) {
    root.NimbusLoops = {
      handle(req, tellFn) {
        if (!shared) shared = createLoopRouter(root.chrome, tellFn);
        return shared.handleOp(req.op, req);
      },
      router: () => shared,
    };
  }
  if (typeof module !== 'undefined') module.exports = { createLoopRouter };
})(typeof self !== 'undefined' ? self : globalThis);
