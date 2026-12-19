// Nimbus loop engine: runs inside the page. One shared requestAnimationFrame scheduler drives every in-page loop;
// kinds (kinds.js) register themselves in window.__nimbus.kinds. The service worker only routes messages.
//   window.__nimbus = {version, loops, kinds, start(id,kind,params,maxMs), set(id,patch), stop(id|'all',why), list(), emit(evt), frame(fn)}
(function (root) {
  if (root.__nimbus && root.__nimbus.version >= 1) return;   // injected twice: keep the first
  const N = { version: 1, loops: {}, kinds: (root.__nimbus && root.__nimbus.kinds) || {}, _frames: new Set(), _raf: 0, _last: 0 };
  const now = () => (root.performance && root.performance.now ? root.performance.now() : Date.now());

  // ---- one rAF for everyone. fn(dt_seconds, tsMs) returns false to unsubscribe.
  N.frame = function (fn) {
    N._frames.add(fn);
    if (!N._raf) N._raf = root.requestAnimationFrame(N._tick);
    return () => N._frames.delete(fn);
  };
  N._tick = function (ts) {
    N._raf = 0;
    const dt = N._last ? Math.min(Math.max((ts - N._last) / 1000, 0), 0.1) : 0.016;  // a stalled tab must not become a jump
    N._last = ts;
    for (const fn of Array.from(N._frames)) {
      let keep = true;
      try { keep = fn(dt, ts) !== false; } catch (e) { keep = false; N._fail(fn, e); }
      if (!keep) N._frames.delete(fn);
    }
    if (N._frames.size) N._raf = root.requestAnimationFrame(N._tick); else N._last = 0;
  };
  N._fail = function (fn, e) { if (fn._loop) N.emit({ id: fn._loop, type: 'error', why: String(e && e.message || e) }), N.stop(fn._loop, 'error'); };

  N.emit = function (evt) {
    try {
      if (root.chrome && root.chrome.runtime && root.chrome.runtime.sendMessage)
        root.chrome.runtime.sendMessage({ nimbusLoop: evt }, () => { void (root.chrome.runtime.lastError); });
    } catch (e) { /* the worker is asleep or gone: the daemon's 20 s ping will notice */ }
    N._sink && N._sink(evt);   // tests
  };

  N.start = function (id, kind, params, maxMs) {
    params = params || {};
    const k = N.kinds[kind];
    if (!k) { N.emit({ id, type: 'error', why: 'unknown kind ' + kind }); return false; }
    if (N.loops[id]) N.stop(id, 'restarted');
    const ac = new (root.AbortController || function () { this.signal = {}; this.abort = () => {}; })();
    const ctx = { id, signal: ac.signal, report: (type, why, stats) => N.emit({ id, type, why: why || '', stats: stats || {} }) };
    const L = { id, kind, params: Object.assign({}, params), ctx, ac, paused: false, started: now(), handle: null, timer: 0 };
    N.loops[id] = L;
    try { L.handle = k.start(ctx, L.params); }
    catch (e) { delete N.loops[id]; N.emit({ id, type: 'error', why: String(e && e.message || e) }); return false; }
    if (maxMs > 0) L.timer = root.setTimeout(() => N.stop(id, 'time limit', true), maxMs);
    return true;
  };

  N.set = function (id, patch) {
    const L = N.loops[id];
    if (!L) return false;
    patch = patch || {};
    if ('paused' in patch) {
      const want = !!patch.paused;
      if (want !== L.paused) {
        L.paused = want;
        const k = N.kinds[L.kind];
        try { (want ? k.pause : k.resume) && (want ? k.pause : k.resume)(L.handle); } catch (e) {}
      }
      delete patch.paused;
    }
    Object.assign(L.params, patch);
    const k = N.kinds[L.kind];
    try { k.set && k.set(L.handle, patch, L.params); } catch (e) {}
    return true;
  };

  N.stop = function (id, why, report) {
    if (id === 'all') { Object.keys(N.loops).forEach(i => N.stop(i, why)); return true; }
    const L = N.loops[id];
    if (!L) return false;
    delete N.loops[id];
    if (L.timer) root.clearTimeout(L.timer);
    try { L.ac.abort(); } catch (e) {}
    try { const k = N.kinds[L.kind]; k.stop && k.stop(L.handle, why); } catch (e) {}
    if (report) N.emit({ id, type: 'ended', why });
    return true;
  };

  N.list = function () {
    return Object.values(N.loops).map(L => ({ id: L.id, kind: L.kind, paused: L.paused, params: L.params, elapsedMs: Math.round(now() - L.started) }));
  };

  // ---- the user takes over: a real wheel/touch/key/click (isTrusted; our own scrollBy fires none of these)
  const takeover = (e) => {
    if (e && e.isTrusted === false) return;
    if (e && e.type === 'keydown' && (e.key === 'Shift' || e.key === 'Control' || e.key === 'Alt' || e.key === 'Meta')) return;
    for (const L of Object.values(N.loops)) {
      const k = N.kinds[L.kind];
      if (!k || !k.interactive || L.paused) continue;
      N.emit({ id: L.id, type: 'takeover', why: e && e.type });
      N.stop(L.id, 'you took over');
    }
  };
  ['wheel', 'touchstart', 'keydown', 'mousedown'].forEach(t => root.addEventListener && root.addEventListener(t, takeover, { capture: true, passive: true }));
  N._takeover = takeover;
  if (root.document && root.document.addEventListener)
    root.document.addEventListener('visibilitychange', () => {
      if (root.document.visibilityState !== 'hidden') return;
      for (const L of Object.values(N.loops)) N.emit({ id: L.id, type: 'hidden', why: 'tab hidden' });
    });

  root.__nimbus = N;
  if (typeof module !== 'undefined') module.exports = N;
})(typeof window !== 'undefined' ? window : globalThis);
