// Nimbus loop engine: runs inside the page. One shared requestAnimationFrame scheduler drives every in-page loop.
//
// ensureEngine() is SELF-CONTAINED (no closures over module scope), so the service worker may also inject it with
//   chrome.scripting.executeScript({target, func: ensureEngine})
// and it is idempotent: a second call returns the engine that is already there. Loading this file as a content
// script calls it once. kinds.js adds more kinds to window.__nimbus.kinds; 'scroll' is built in here.
//
//   window.__nimbus = {version, loops, kinds, start(id,kind,params,maxMs), set(id,patch), stop(id|'all',why,report),
//                      list(), emit(evt), frame(fn), heartbeat(), emitHook, _sink}
//
// emitHook(evt): router.js sets it (isolated world: chrome.runtime.sendMessage({nimbusLoop: evt})). With no hook the
// engine falls back to chrome.runtime.sendMessage itself. evt = {id, type, why, stats}; types: tick, ended, takeover,
// hidden, resumed, error. The daemon must call heartbeat() (start/set/list count as one too) at least every 90 s or
// every loop stops itself ("daemon silent"): a dead daemon must not leave a page scrolling forever.
//
// scroll params: {pxPerSec | speed (x120 px/s), dir: +1|-1, paused, until: 'end'|'stop', wpm}. A set() patch is
// read on the next frame; set({halt:true}) stops within one frame.
function ensureEngine() {
  var root = typeof window !== 'undefined' ? window : globalThis;
  if (root.__nimbus && root.__nimbus.version >= 2) return root.__nimbus;

  var BEAT_LIMIT_MS = 90000, EASE_RATE = 8, MAX_DT = 0.1, BASE_PX_PER_S = 120;
  var N = {
    version: 2, loops: {}, kinds: (root.__nimbus && root.__nimbus.kinds) || {},
    emitHook: null, _frames: new Set(), _raf: 0, _last: 0, _wd: 0, _beat: 0, _sink: null, _sb: { n: 0, saved: null },
  };
  function now() { return root.performance && root.performance.now ? root.performance.now() : Date.now(); }
  function unref(t) { if (t && typeof t === 'object' && t.unref) t.unref(); return t; }
  N._beat = now();

  N.heartbeat = function () { N._beat = now(); return true; };

  // ---- one rAF for everyone. fn(dt_seconds, tsMs) returns false to unsubscribe.
  N.frame = function (fn) {
    N._frames.add(fn);
    if (!N._raf) N._raf = root.requestAnimationFrame(N._tick);
    return function () { N._frames.delete(fn); };
  };
  N._tick = function (ts) {
    N._raf = 0;
    var dt = N._last ? Math.min(Math.max((ts - N._last) / 1000, 0), MAX_DT) : 0.016;   // a stalled tab must not become a jump
    N._last = ts;
    var t = now();
    N._watchdog(t);
    var fns = Array.from(N._frames);
    for (var i = 0; i < fns.length; i++) {
      var fn = fns[i];
      if (!N._frames.has(fn)) continue;
      var L = fn._loop && N.loops[fn._loop];
      if (L && L.halt) { N._frames.delete(fn); N.stop(L.id, 'halted', true); continue; }   // before any movement
      if (L && L.maxMs > 0 && t - L.started >= L.maxMs) { N._frames.delete(fn); N.stop(L.id, 'time limit', true); continue; }
      var keep = true;
      try { keep = fn(dt, ts) !== false; } catch (e) { keep = false; N._fail(fn, e); }
      if (!keep) N._frames.delete(fn);
    }
    if (N._frames.size) N._raf = root.requestAnimationFrame(N._tick); else N._last = 0;
  };
  N._fail = function (fn, e) {
    if (fn._loop) { N.emit({ id: fn._loop, type: 'error', why: String((e && e.message) || e) }); N.stop(fn._loop, 'error'); }
  };

  // no daemon heartbeat for 90 s: stop everything (also from a 5 s timer, because rAF sleeps in background tabs)
  N._watchdog = function (t) {
    if (!Object.keys(N.loops).length) return;
    if ((t == null ? now() : t) - N._beat > BEAT_LIMIT_MS) N.stop('all', 'daemon silent', true);
  };
  N._wdOn = function () {
    if (N._wd) return;
    N._wd = unref(root.setInterval(function () { N._watchdog(); }, 5000));
  };
  N._wdOff = function () {
    if (N._wd && !Object.keys(N.loops).length) { root.clearInterval(N._wd); N._wd = 0; }
  };

  N.emit = function (evt) {
    try {
      if (typeof N.emitHook === 'function') N.emitHook(evt);
      else if (root.chrome && root.chrome.runtime && root.chrome.runtime.sendMessage)
        root.chrome.runtime.sendMessage({ nimbusLoop: evt }, function () { void (root.chrome.runtime.lastError); });
    } catch (e) { /* worker asleep or gone: the daemon's ping notices */ }
    if (N._sink) N._sink(evt);   // tests
  };

  N.start = function (id, kind, params, maxMs) {
    params = params || {};
    var k = N.kinds[kind];
    if (!k) { N.emit({ id: id, type: 'error', why: 'unknown kind ' + kind }); return false; }
    if (N.loops[id]) N.stop(id, 'restarted');
    N.heartbeat();
    var ac = typeof root.AbortController === 'function' ? new root.AbortController() : { signal: {}, abort: function () {} };
    var ctx = { id: id, signal: ac.signal, maxMs: maxMs > 0 ? maxMs : 0, report: function (type, why, stats) { N.emit({ id: id, type: type, why: why || '', stats: stats || {} }); } };
    var L = { id: id, kind: kind, params: Object.assign({}, params), ctx: ctx, ac: ac, paused: false, autoPaused: false, halt: false,
              started: now(), maxMs: maxMs > 0 ? maxMs : 0, handle: null, timer: 0 };
    N.loops[id] = L;
    try { L.handle = k.start(ctx, L.params); }
    catch (e) { delete N.loops[id]; N.emit({ id: id, type: 'error', why: String((e && e.message) || e) }); N._wdOff(); return false; }
    if (L.maxMs) L.timer = unref(root.setTimeout(function () { N.stop(id, 'time limit', true); }, L.maxMs));   // backup for the frame check
    N._wdOn();
    return true;
  };

  N.set = function (id, patch) {
    var L = N.loops[id];
    if (!L) return false;
    N.heartbeat();
    patch = Object.assign({}, patch || {});
    if (patch.halt) { L.halt = true; N.stop(id, 'halted', true); return true; }   // now, not at the next frame: a hidden tab has none
    if ('paused' in patch) {
      var want = !!patch.paused;
      L.autoPaused = false;
      if (want !== L.paused) {
        L.paused = want;
        var kp = N.kinds[L.kind];
        try { var f = want ? kp.pause : kp.resume; if (f) f(L.handle); } catch (e) {}
      }
      delete patch.paused;
    }
    Object.assign(L.params, patch);
    var k = N.kinds[L.kind];
    try { if (k.set) k.set(L.handle, patch, L.params); } catch (e) {}
    return true;
  };

  N.stop = function (id, why, report) {
    if (id === 'all') { Object.keys(N.loops).forEach(function (i) { N.stop(i, why, report); }); return true; }
    var L = N.loops[id];
    if (!L) return false;
    delete N.loops[id];
    if (L.timer) root.clearTimeout(L.timer);
    try { L.ac.abort(); } catch (e) {}
    try { var k = N.kinds[L.kind]; if (k.stop) k.stop(L.handle, why); } catch (e) {}
    if (report) N.emit({ id: id, type: 'ended', why: why });
    N._wdOff();
    return true;
  };

  N.list = function () {
    N.heartbeat();   // the daemon's periodic ping lists loops: that is the heartbeat
    return Object.keys(N.loops).map(function (i) {
      var L = N.loops[i];
      return { id: L.id, kind: L.kind, paused: L.paused, params: L.params, elapsedMs: Math.round(now() - L.started) };
    });
  };

  // ---- the user takes over: a real wheel/touch/key/click (isTrusted; our own scrollBy fires none of these)
  var MODIFIERS = { Shift: 1, Control: 1, Alt: 1, Meta: 1, AltGraph: 1, CapsLock: 1 };
  N._takeover = function (e) {
    if (!e || e.isTrusted !== true) return;   // synthetic events never count
    if (e.type === 'keydown' && MODIFIERS[e.key]) return;
    Object.keys(N.loops).forEach(function (i) {
      var L = N.loops[i], k = N.kinds[L.kind];
      if (!k || !k.interactive || L.paused) return;
      N.emit({ id: L.id, type: 'takeover', why: e.type });
      N.stop(L.id, 'you took over');
    });
  };
  N._leave = function () { N.stop('all', 'page closed', true); };
  N._visibility = function () {
    var doc = root.document;
    var hidden = doc && (doc.hidden === true || doc.visibilityState === 'hidden');
    Object.keys(N.loops).forEach(function (i) {
      var L = N.loops[i], k = N.kinds[L.kind];
      if (!k || !k.interactive) return;   // watchers, refreshers and ad skippers must keep working in a background tab
      if (hidden) {
        N.emit({ id: L.id, type: 'hidden', why: 'tab hidden' });
        if (!L.paused) { L.autoPaused = true; L.paused = true; try { if (k.pause) k.pause(L.handle); } catch (e) {} }
      } else if (L.autoPaused) {
        L.autoPaused = false; L.paused = false;
        try { if (k.resume) k.resume(L.handle); } catch (e) {}
        N.emit({ id: L.id, type: 'resumed', why: 'tab visible' });
      }
    });
  };
  if (root.addEventListener) {
    ['wheel', 'touchstart', 'keydown', 'pointerdown', 'mousedown'].forEach(function (t) {
      root.addEventListener(t, N._takeover, { capture: true, passive: true });
    });
    root.addEventListener('pagehide', N._leave);
    root.addEventListener('beforeunload', N._leave);
  }
  if (root.document && root.document.addEventListener) root.document.addEventListener('visibilitychange', N._visibility);

  // ================= scroll =================
  // Small steps every frame, never a jump: fractional accumulator in device pixels, speed eased toward its target.
  function overflowAuto(win, el) {
    var oy = '';
    try { oy = win.getComputedStyle(el).overflowY; } catch (e) {}
    return oy === 'auto' || oy === 'scroll' || oy === 'overlay';
  }
  function findScroller(doc, win) {
    var de = doc.scrollingElement || doc.documentElement;
    if (de && de.scrollHeight - win.innerHeight > 20) return { el: de, win: true };
    var cx = win.innerWidth ? win.innerWidth / 2 : 400, cy = win.innerHeight / 2, best = null, area = 0, i, e, a;
    var cands = [];
    if (doc.elementFromPoint) for (e = doc.elementFromPoint(cx, cy); e && e !== de && e !== doc.body; e = e.parentElement) cands.push(e);
    if (!cands.length && doc.querySelectorAll) {
      var all = doc.querySelectorAll('*');
      for (i = 0; i < all.length && i < 4000; i++) {
        var r = all[i].getBoundingClientRect ? all[i].getBoundingClientRect() : null;
        if (!r || (r.left <= cx && r.right >= cx && r.top <= cy && r.bottom >= cy)) cands.push(all[i]);
      }
    }
    for (i = 0; i < cands.length; i++) {
      e = cands[i];
      if (e.scrollHeight - e.clientHeight < 40 || !overflowAuto(win, e)) continue;
      a = e.clientWidth * e.clientHeight;
      if (a > area) { area = a; best = e; }
    }
    return best ? { el: best, win: false } : { el: de, win: true };
  }
  function pxPerSecOf(p, h) {
    var v;
    if (p.pxPerSec != null && isFinite(+p.pxPerSec)) v = +p.pxPerSec;
    else {
      var s = parseFloat(p.speed);
      s = isFinite(s) ? Math.min(Math.max(s, 0.25), 4) : 1;
      v = (h.wpmPx || BASE_PX_PER_S) * s;
    }
    return Math.min(Math.max(v, 0), 3000);
  }
  function sbAcquire(doc) {
    var de = doc.documentElement, sb = N._sb;
    if (!de || !de.style) return;
    if (sb.n++ === 0) {
      sb.saved = { v: de.style.getPropertyValue('scroll-behavior'), p: de.style.getPropertyPriority('scroll-behavior') };
      de.style.setProperty('scroll-behavior', 'auto', 'important');
    }
  }
  function sbRelease(doc) {
    var de = doc.documentElement, sb = N._sb;
    if (!de || !de.style || sb.n === 0) return;
    if (--sb.n === 0) {
      if (sb.saved && sb.saved.v) de.style.setProperty('scroll-behavior', sb.saved.v, sb.saved.p);
      else de.style.removeProperty('scroll-behavior');
      sb.saved = null;
    }
  }

  N.kinds.scroll = {
    interactive: true,
    start: function (ctx, params) {
      var win = root, doc = root.document;
      var h = { ctx: ctx, params: params, acc: 0, cur: null, paused: false, dead: false, ticks: 0, tickT: 0, sc: findScroller(doc, win),
                lastH: 0, edgeFrames: 0, edgeT: 0, stuckT: 0, lastPos: -1, redetT: 0, wpmPx: 0, pending: {} };
      h.pos = function () { return h.sc.win ? (win.scrollY || win.pageYOffset || 0) : h.sc.el.scrollTop; };
      h.max = function () { return h.sc.win ? h.sc.el.scrollHeight - win.innerHeight : h.sc.el.scrollHeight - h.sc.el.clientHeight; };
      h.by = function (d) {
        if (h.sc.win) win.scrollBy({ top: d, left: 0, behavior: 'instant' });
        else if (h.sc.el.scrollBy) h.sc.el.scrollBy({ top: d, left: 0, behavior: 'instant' });
        else h.sc.el.scrollTop += d;
      };
      if (params.wpm) {   // read-along: pixels per word of this page, so the text arrives at reading speed
        var words = Math.max(1, ((doc.body && doc.body.innerText) || '').split(/\s+/).length);
        h.wpmPx = (h.sc.el.scrollHeight / words) * (params.wpm / 60);
      }
      h.lastH = h.sc.el.scrollHeight;
      sbAcquire(doc);
      h.released = false;

      var frameFn = function (dt) {
        if (h.dead) return false;
        if (h.paused) { h.cur = 0; return true; }   // paused is immediate; resuming eases up from rest
        var p = h.params;
        h.pending = {};
        var dir = (+p.dir || 1) >= 0 ? 1 : -1;
        var tgt = pxPerSecOf(p, h) * dir;
        if (h.cur === null) h.cur = tgt;   // the first frame starts at speed; later changes ease
        else {
          h.cur += (tgt - h.cur) * (1 - Math.exp(-EASE_RATE * dt));
          if (Math.abs(tgt - h.cur) < 0.05) h.cur = tgt;
        }
        var unit = 1 / Math.max(1, win.devicePixelRatio || 1);
        h.acc += h.cur * dt;
        var whole = Math.trunc(h.acc / unit) * unit;
        if (whole) { h.acc -= whole; h.by(whole); }
        h.ticks++;

        var pos = h.pos(), mx = h.max(), sh = h.sc.el.scrollHeight;
        var edgeDir = h.cur < 0 || (h.cur === 0 && dir < 0) ? -1 : 1;
        var atEdge = edgeDir > 0 ? pos >= mx - 2 : pos <= 1;
        var grew = sh !== h.lastH;
        h.lastH = sh;

        if (atEdge && !grew) {
          h.edgeFrames++;
          if (h.edgeFrames >= 5) {
            h.edgeT += dt;
            h.redetT += dt;
            if (h.redetT >= 0.75) { h.redetT = 0; h.redetect(); }   // the real scroller may be an inner div that mounted late
            if (h.edgeT >= 1.5) {
              if ((p.until || 'end') === 'stop') h.edgeT = 1.5;      // keep waiting: the page may grow or the user reverses
              else {
                var why = edgeDir > 0 ? 'page end' : 'top of page';
                ctx.report('ended', why, { ticks: h.ticks });
                N.stop(ctx.id, why);
                return false;
              }
            }
          }
        } else { h.edgeFrames = 0; h.edgeT = 0; h.redetT = 0; }

        // asked to move but nothing moves for 3 s: probably the wrong scroller
        if (!atEdge && Math.abs(h.cur) > 1 && pos === h.lastPos) {
          h.stuckT += dt;
          if (h.stuckT >= 3) { h.stuckT = 0; h.redetect(); }
        } else h.stuckT = 0;
        h.lastPos = pos;

        h.tickT += dt;
        if (h.tickT >= 1) {
          h.tickT = 0;
          ctx.report('tick', '', { ticks: h.ticks, pct: Math.round(100 * pos / Math.max(1, mx)), pxPerSec: Math.round(Math.abs(h.cur)) });
        }
        return true;
      };
      h.redetect = function () {
        var sc = findScroller(doc, win);
        if (sc.el !== h.sc.el) { h.sc = sc; h.lastH = sc.el.scrollHeight; h.lastPos = -1; h.edgeFrames = 0; h.edgeT = 0; h.acc = 0; }
      };
      frameFn._loop = ctx.id;
      h.off = N.frame(frameFn);
      h.frameFn = frameFn;
      return h;
    },
    set: function (h, patch) { Object.assign(h.pending, patch); },   // params are live: read on the next frame
    pause: function (h) { h.paused = true; h.cur = 0; if (h.off) { h.off(); h.off = null; } },   // no frames while paused: zero CPU
    resume: function (h) { h.paused = false; h.cur = 0; h.acc = 0; if (!h.off && !h.dead) h.off = N.frame(h.frameFn); },
    stop: function (h) {
      h.dead = true;
      if (h.off) h.off();
      if (!h.released) { h.released = true; sbRelease(root.document); }
    },
  };

  root.__nimbus = N;
  return N;
}
if (typeof window !== 'undefined') ensureEngine();
if (typeof module !== 'undefined' && module.exports) module.exports = { ensureEngine: ensureEngine };
