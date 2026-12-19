// Nimbus loop kinds that run inside the page. installKinds() is SELF-CONTAINED (it references nothing outside its own
// body) so the extension can inject it with chrome.scripting.executeScript({func: installKinds}) after engine.js, or
// load this file as a content script (it installs itself when window.__nimbus exists).
//   Kinds: scroll, skip_ads, refresh, click_every (alias click), watch_page (alias watch), load_more.
//   Every kind: {start(ctx, params) -> handle, set, pause, resume, stop}. ctx = {id, signal, report(type, why, stats)}.
//   Reports: 'tick' (progress), 'match' (condition met / changed), 'ended' (finished by itself), 'takeover'.
function installKinds() {
  const root = typeof window !== 'undefined' ? window : globalThis;
  const N = root.__nimbus;
  if (!N) throw new Error('engine.js must load first');
  if (N.kinds.__kindsVersion >= 2) return N.kinds;
  N.kinds.__kindsVersion = 2;
  const SPEED_WORDS = { crawl: 0.25, slow: 0.5, slowly: 0.5, gentle: 0.5, normal: 1, medium: 1, fast: 2, quick: 2, quickly: 2, rapid: 4 };
  const sp = (v) => { const n = typeof v === 'number' ? v : (SPEED_WORDS[String(v || '').toLowerCase()] || parseFloat(v)); return Math.min(Math.max(isFinite(n) ? n : 1, 0.25), 4); };
  const BASE_PX_PER_S = 120;   // scroll speed 1.0: a screenful in ~7 s, a comfortable read
  const TOKEN = '__nimbus_rearm_';

  // ---- scroll: small steps every frame (never a jump), accumulated in device pixels so 0.25x is still smooth
  function findScroller(doc, win) {
    const de = doc.scrollingElement || doc.documentElement;
    if (de && de.scrollHeight - win.innerHeight > 20) return { el: de, win: true };
    let best = null, area = 0;
    for (const e of doc.querySelectorAll('*')) {
      if (e.scrollHeight - e.clientHeight < 40) continue;
      const oy = win.getComputedStyle(e).overflowY;
      if (oy !== 'auto' && oy !== 'scroll') continue;
      const a = e.clientWidth * e.clientHeight;
      if (a > area) { area = a; best = e; }
    }
    return best ? { el: best, win: false } : { el: de, win: true };
  }
  // engine.js owns the real scroll kind (eased, device-pixel steps, instant behavior). This is only a fallback for an
  // engine without it; it must never replace the good one.
  if (!N.kinds.scroll) N.kinds.scroll = {
    interactive: true,
    start(ctx, params) {
      const win = root, doc = root.document;
      const h = { ctx, params, acc: 0, atEnd: 0, lastH: 0, ticks: 0, off: null, sc: findScroller(doc, win), wpmPx: 0 };
      const pos = () => h.sc.win ? (win.scrollY || 0) : h.sc.el.scrollTop;
      const max = () => h.sc.win ? (h.sc.el.scrollHeight - win.innerHeight) : (h.sc.el.scrollHeight - h.sc.el.clientHeight);
      const by = (d) => h.sc.win ? win.scrollBy(0, d) : (h.sc.el.scrollTop += d);
      h.pos = pos; h.max = max;
      if (params.wpm) {   // read-along: pixels per word of this page, so the text arrives at reading speed
        const words = Math.max(1, ((doc.body && doc.body.innerText) || '').split(/\s+/).length);
        h.wpmPx = (h.sc.el.scrollHeight / words) * (params.wpm / 60);
      }
      const frameFn = function (dt) {
        if (h.dead) return false;
        if (h.paused) return true;
        const dir = (h.params.dir || 1) >= 0 ? 1 : -1;
        const v = (h.wpmPx ? h.wpmPx * sp(h.params.speed) : BASE_PX_PER_S * sp(h.params.speed)) * dir;   // px per second
        const unit = 1 / Math.max(1, win.devicePixelRatio || 1);
        h.acc += v * dt;
        const whole = Math.trunc(h.acc / unit) * unit;
        if (whole) { h.acc -= whole; by(whole); }
        h.ticks++;
        // the end: stuck at the edge for 1.5 s while the page does not grow (infinite feeds keep growing)
        const atEdge = dir > 0 ? pos() >= max() - 2 : pos() <= 0;
        const grew = h.sc.el.scrollHeight !== h.lastH; h.lastH = h.sc.el.scrollHeight;
        if (atEdge && !grew) h.atEnd += dt; else h.atEnd = 0;
        if (h.atEnd > 1.5) { ctx.report('ended', dir > 0 ? 'page end' : 'top of page', { ticks: h.ticks }); N.stop(ctx.id, 'page end'); return false; }
        if (h.ticks % 30 === 0) ctx.report('tick', '', { ticks: h.ticks, pct: Math.round(100 * pos() / Math.max(1, max())) });
        return true;
      };
      frameFn._loop = ctx.id;
      h.off = N.frame(frameFn);
      return h;
    },
    set(h, patch) { h.params = Object.assign(h.params, patch); },   // takes effect on the next frame (<17 ms)
    pause(h) { h.paused = true; }, resume(h) { h.paused = false; },
    stop(h) { h.dead = true; h.off && h.off(); },
  };

  // ---------------------------------------------------------------- shared helpers
  const doc = () => root.document;
  const isVisible = (e) => !!e && !(e.hidden === true) && e.getAttribute && e.getAttribute('aria-hidden') !== 'true' && (e.offsetParent !== null || (e.getClientRects && e.getClientRects().length > 0));
  const isDisabled = (e) => !!e && (e.disabled === true || e.hidden === true || (e.getAttribute && (e.getAttribute('aria-disabled') === 'true' || e.getAttribute('aria-hidden') === 'true')));
  const pageHidden = () => !!(doc() && doc().hidden === true);
  const textOf = (e) => String((e && (e.innerText || e.textContent || e.value)) || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const bodyText = () => String((doc().body && doc().body.innerText) || '');
  const snippet = (body, idx, len) => body.slice(Math.max(0, idx - 20), idx + len + 60).replace(/\s+/g, ' ').trim();
  const PRICE = /[$€£₹]\s?[\d,]+(?:\.\d+)?/;

  // a kind instance: tracked timers + cleanups so stop() and the abort signal tear down everything exactly once
  function base(ctx, params) {
    const h = { ctx, params: Object.assign({}, params), paused: false, dead: false, timers: new Set(), cleanups: [] };
    h.after = (ms, fn) => { const t = root.setTimeout(() => { h.timers.delete(t); if (!h.dead && !(ctx.signal && ctx.signal.aborted)) fn(); }, ms); h.timers.add(t); return t; };
    h.every = (ms, fn) => { const t = root.setInterval(() => { if (!h.dead && !(ctx.signal && ctx.signal.aborted)) fn(); }, ms); h.cleanups.push(() => root.clearInterval(t)); return t; };
    h.teardown = () => {
      if (h.dead) return;
      h.dead = true;
      h.timers.forEach((t) => root.clearTimeout(t)); h.timers.clear();
      h.cleanups.splice(0).forEach((f) => { try { f(); } catch (e) { /* already gone */ } });
    };
    h.end = (why, stats) => { if (h.dead) return; ctx.report('ended', why, stats || {}); h.teardown(); N.stop(ctx.id, why); };
    if (ctx.signal && ctx.signal.addEventListener) ctx.signal.addEventListener('abort', h.teardown);
    if (h.params.stopOnInput && root.addEventListener) {   // only real (trusted) user input counts; our own .click()/scrollBy are untrusted
      const onInput = (e) => {
        if (e && e.isTrusted === false) return;
        if (e && e.type === 'keydown' && (e.key === 'Shift' || e.key === 'Control' || e.key === 'Alt' || e.key === 'Meta')) return;
        if (h.dead) return;
        ctx.report('takeover', (e && e.type) || 'input', {});
        h.teardown(); N.stop(ctx.id, 'you took over');
      };
      ['wheel', 'touchstart', 'keydown', 'mousedown'].forEach((t) => {
        root.addEventListener(t, onInput, { capture: true, passive: true });
        h.cleanups.push(() => root.removeEventListener && root.removeEventListener(t, onInput, { capture: true }));
      });
    }
    return h;
  }
  const pauseResume = { pause(h) { h.paused = true; }, resume(h) { h.paused = false; if (h.wake) h.wake(); } };
  const setParams = (h, patch) => { Object.assign(h.params, patch); if (h.onSet) h.onSet(patch); };

  // Condition {selector | text | regex | change:'price', gone?} -> {hit, text}. 'text' is the page text that matched.
  function evalCond(c, h) {
    const D = doc();
    if (c.selector) {
      const el = D.querySelector(c.selector), there = !!el;
      return c.gone ? { hit: !there, text: '' } : { hit: there, text: there ? textOf(el) : '' };
    }
    const body = bodyText();
    if (c.regex) {
      let re; try { re = new RegExp(c.regex, 'i'); } catch (e) { throw new Error('bad regex ' + c.regex); }
      const m = body.match(re);
      return { hit: c.gone ? !m : !!m, text: m ? snippet(body, m.index, m[0].length) : '' };
    }
    if (c.change === 'price') {
      const m = body.match(PRICE), v = m ? m[0] : null;
      if (h.priceBase === undefined) { h.priceBase = v; return { hit: false, text: v || '' }; }
      return { hit: v !== null && v !== h.priceBase, text: v || '' };
    }
    if (c.text) {
      const hay = body.toLowerCase(), want = String(c.text).toLowerCase(), idx = hay.indexOf(want);
      return { hit: c.gone ? idx < 0 : idx >= 0, text: idx >= 0 ? snippet(body, idx, want.length) : '' };
    }
    return { hit: false, text: '' };
  }
  const hasCond = (c) => !!(c && (c.selector || c.text || c.regex || c.change));

  // ---------------------------------------------------------------- skip_ads
  // params: {mute?: bool (mute during an unskippable ad, restore after), pollMs?: 1000}
  const SKIP_SEL = '.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern';
  N.kinds.skip_ads = {
    start(ctx, params) {
      const D = doc();
      const h = base(ctx, params);
      h.skipped = 0; h.saved = null; h.obsRoot = null; h.lastClick = 0;
      const playerRoot = () => D.querySelector('#movie_player, .html5-video-player') || D.documentElement;
      const restore = () => {
        const v = D.querySelector('video');
        if (h.saved && v) { v.muted = h.saved.muted; }
        h.saved = null;
      };
      const check = () => {
        if (h.paused || h.dead) return;
        const b = D.querySelector(SKIP_SEL);
        if (b && isVisible(b)) {
          const t = root.Date.now();
          if (t - h.lastClick > 250) { h.lastClick = t; b.click(); h.skipped++; ctx.report('tick', '', { skipped: h.skipped, ticks: h.skipped }); }
        }
        if (h.params.mute) {
          const player = D.querySelector('#movie_player, .html5-video-player'), v = D.querySelector('video');
          const ad = !!(player && player.classList && player.classList.contains('ad-showing'));
          if (ad && v && !h.saved) { h.saved = { muted: v.muted }; v.muted = true; }
          else if (!ad && h.saved) restore();
        }
      };
      h.wake = check;
      // the player mutates every frame (progress bar): run check() at most every 100 ms, with a trailing run
      let lastCheck = 0, trailing = false;
      const kick = () => {
        const t = root.Date.now();
        if (t - lastCheck >= 100) { lastCheck = t; check(); }
        else if (!trailing) { trailing = true; h.after(100 - (t - lastCheck), () => { trailing = false; lastCheck = root.Date.now(); check(); }); }
      };
      const observe = () => {   // the player is replaced on SPA navigation: re-attach when the root changes
        const r = playerRoot();
        if (r === h.obsRoot) return;
        h.mo && h.mo.disconnect();
        h.obsRoot = r;
        h.mo = new root.MutationObserver(kick);
        h.mo.observe(r, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style', 'hidden'] });
      };
      h.cleanups.push(() => { h.mo && h.mo.disconnect(); restore(); });
      observe();
      h.every(Math.max(250, h.params.pollMs || 1000), () => { observe(); check(); });   // 1 Hz safety poll
      check();
      return h;
    },
    set: setParams, pause: pauseResume.pause, resume: pauseResume.resume,
    stop(h) { h && h.teardown(); },
  };

  // ---------------------------------------------------------------- refresh
  // params: {every_s|everyMs, until:{selector|text|regex|change}, max_tries|maxTries, speed}
  // A reload kills this page's timers, so before reloading we leave a token in sessionStorage; installKinds() on the
  // next page load finds it and re-arms the loop (same id), so one logical loop survives any number of reloads.
  const store = () => { try { return root.sessionStorage || null; } catch (e) { return null; } };
  N.kinds.refresh = {
    start(ctx, params) {
      const h = base(ctx, params);
      h.tries = Number(h.params._tries) || 0;
      const key = TOKEN + ctx.id;
      const period = () => Math.max(5000, h.params.everyMs || 1000 * (h.params.every_s || 60) / sp(h.params.speed || 1));
      const maxTries = () => h.params.max_tries || h.params.maxTries || 0;
      const save = (nextAt) => {
        const s = store(); if (!s) return;
        const p = Object.assign({}, h.params); delete p._tries; delete p._resumed;
        try { s.setItem(key, JSON.stringify({ id: ctx.id, params: p, tries: h.tries, nextAt, deadline: h.deadline || 0, base: h.priceBase === undefined ? null : h.priceBase })); } catch (e) { /* quota */ }
      };
      h.cleanups.push(() => { const s = store(); if (s) try { s.removeItem(key); } catch (e) {} });
      h.deadline = h.params._deadline || (ctx.maxMs ? root.Date.now() + ctx.maxMs : 0);   // survives reloads: the time limit must too
      if (h.params._base !== undefined && h.params._base !== null) h.priceBase = h.params._base;
      const until = () => h.params.until;
      let armedAt = 0, armT = 0;
      const arm = (wait) => {
        if (h.dead) return;
        if (wait === undefined) { wait = period(); armedAt = root.Date.now(); }
        if (armT) { root.clearTimeout(armT); h.timers.delete(armT); }
        save(root.Date.now() + wait);
        armT = h.after(wait, fire);
      };
      const fire = () => {
        if (h.paused) { h.wake = null; return h.after(1000, fire); }   // paused: check again, no reload
        if (maxTries() && h.tries >= maxTries()) return h.end('gave up after ' + h.tries + ' refreshes', { reloads: h.tries, ticks: h.tries });
        h.tries++;
        ctx.report('tick', '', { reloads: h.tries, ticks: h.tries });
        save(root.Date.now());
        root.location.reload();   // the page dies here; the re-arm token carries on
      };
      const check = () => {
        if (!hasCond(until())) return false;
        let r;
        try { r = evalCond(until(), h); } catch (e) { h.end('error: ' + e.message); return true; }
        if (r.hit) {
          ctx.report('match', 'condition met' + (r.text ? ': ' + r.text : ''), { reloads: h.tries, text: r.text });
          h.end('condition met', { reloads: h.tries });
          return true;
        }
        return false;
      };
      h.onSet = (patch) => {   // faster/slower must not wait out the old period
        if (!armT || h.paused || !('speed' in patch || 'every_s' in patch || 'everyMs' in patch)) return;
        arm(Math.max(0, period() - (root.Date.now() - armedAt)));
      };
      if (check()) return h;
      if (maxTries() && h.tries >= maxTries()) { h.end('gave up after ' + h.tries + ' refreshes', { reloads: h.tries, ticks: h.tries }); return h; }
      arm();
      return h;
    },
    set: setParams, pause: pauseResume.pause, resume: pauseResume.resume,
    stop(h) { h && h.teardown(); },
  };
  // re-arm loops that were mid-flight when the page reloaded
  (function rearm() {
    const s = store();
    if (!s) return;
    const keys = [];
    for (let i = 0; i < s.length; i++) { const k = s.key(i); if (k && k.indexOf(TOKEN) === 0) keys.push(k); }
    for (const k of keys) {
      let t; try { t = JSON.parse(s.getItem(k)); } catch (e) { t = null; }
      s.removeItem(k);
      if (!t || !t.id || N.loops[t.id]) continue;
      const left = t.deadline ? t.deadline - root.Date.now() : 0;
      if (t.deadline && left <= 0) continue;   // its time limit passed while we were reloading
      const p = Object.assign({}, t.params, { _tries: t.tries, _deadline: t.deadline || 0, _base: t.base, _resumed: true });
      N.start(t.id, 'refresh', p, t.deadline ? left : 0);
    }
  })();

  // ---------------------------------------------------------------- click_every (alias: click)
  // params: {selector|text, ordinal (1-based among the matches), everyMs|every_s, count, runHidden, stopOnInput}
  function findTarget(p) {
    const D = doc();
    if (p.selector) {
      const all = Array.from(D.querySelectorAll(p.selector));
      const n = p.ordinal === 'last' ? all.length : (parseInt(p.ordinal, 10) || 1);
      return all[n < 0 ? all.length + n : n - 1] || null;
    }
    const want = String(p.text || (p.ordinal ? '' : 'next')).toLowerCase();
    const all = Array.from(D.querySelectorAll('button, a, [role=button], input[type=button], input[type=submit], [aria-label]'))
      .filter((e) => { const t = (((e.getAttribute && e.getAttribute('aria-label')) || '') + ' ' + (e.innerText || e.value || '')).toLowerCase().trim(); return t && (!want || t === want || t.includes(want)); });
    const n = parseInt(p.ordinal, 10) || 1;
    return all[n < 0 ? all.length + n : n - 1] || null;
  }
  N.kinds.click_every = {
    start(ctx, params) {
      const h = base(ctx, params);
      h.clicks = 0; h.misses = 0;
      const period = () => Math.max(250, (h.params.everyMs || 1000 * (h.params.every_s || 10)) / sp(h.params.speed || 1));
      const label = () => h.params.text || h.params.selector || 'button';
      let nextT = 0, nextAt = 0;
      const later = (ms) => { if (nextT) { root.clearTimeout(nextT); h.timers.delete(nextT); } nextAt = root.Date.now() + ms; nextT = h.after(ms, step); return nextT; };
      h.onSet = (patch) => {   // faster/slower must not wait out the old period
        if (!nextT || h.paused || h.dead || !('speed' in patch || 'every_s' in patch || 'everyMs' in patch)) return;
        const p = period(), was = nextAt - root.Date.now();
        if (p < was) later(Math.max(0, p));
        else later(Math.max(0, was + (p - (h.lastPeriod || p))));
      };
      const step = () => {
        nextT = 0;
        if (h.dead) return;
        if (h.paused) { h.wake = () => { h.wake = null; step(); }; return; }   // resume() re-runs
        if (pageHidden() && !h.params.runHidden) return later(period());   // hidden tab: timers only, no clicks
        const e = findTarget(h.params);
        if (!e) {
          if (++h.misses >= 2) return h.end('no ' + label() + ' left to click', { clicks: h.clicks });
        } else if (isDisabled(e) || !isVisible(e)) {
          return h.end('last slide: ' + label() + ' is disabled', { clicks: h.clicks });
        } else {
          h.misses = 0; e.click(); h.clicks++;
          ctx.report('tick', '', { clicks: h.clicks, ticks: h.clicks });
          if (h.params.count && h.clicks >= h.params.count) return h.end('clicked ' + h.clicks + ' times', { clicks: h.clicks });
        }
        h.lastPeriod = period();
        later(h.misses ? Math.min(h.lastPeriod, 500) : h.lastPeriod);   // a miss is re-checked soon (slide transitions)
      };
      later(h.params.immediate === false ? period() : 0);
      return h;
    },
    set: setParams, pause: pauseResume.pause, resume: pauseResume.resume,
    stop(h) { h && h.teardown(); },
  };
  N.kinds.click = N.kinds.click_every;

  // ---------------------------------------------------------------- watch_page (alias: watch)
  // params: {selector|text|regex, change:true|'price', gone, repeat, debounceMs, pollMs}
  //   default: fires when it appears (text found / selector present / regex matches).
  //   change:true: fires when the watched value differs from what it was at start (new text reported).
  N.kinds.watch_page = {
    start(ctx, params) {
      const h = base(ctx, params);
      h.fires = 0; h.armed = true;
      const D = doc();
      const cond = () => h.params;
      const value = () => {   // the watched value: string, or null if absent
        const c = cond();
        if (c.change === 'price') { const m = bodyText().match(PRICE); return m ? m[0] : null; }
        const r = evalCond(Object.assign({}, c, { gone: false }), h);
        return r.hit ? (r.text || '(present)') : null;
      };
      const changeMode = () => !!cond().change;
      let baseVal = null;
      try { baseVal = changeMode() ? value() : null; } catch (e) { h.end('error: ' + e.message); return h; }
      const fire = (txt) => {
        h.fires++;
        ctx.report('match', 'changed: ' + (txt === null ? '(gone)' : txt), { text: txt, changes: h.fires, ticks: h.fires });
        if (!h.params.repeat) h.end('changed', { changes: h.fires });
      };
      const test = () => {
        if (h.dead || h.paused) return;
        let v; try { v = value(); } catch (e) { return h.end('error: ' + e.message); }
        if (changeMode()) {
          if (v !== baseVal) { baseVal = v; fire(v); }
        } else if (cond().gone) {
          if (v === null && h.armed) { h.armed = false; fire(''); } else if (v !== null) h.armed = true;
        } else if (v !== null && h.armed) { h.armed = false; fire(v); }
        else if (v === null) h.armed = true;   // repeat: must vanish before it can fire again
      };
      h.wake = test;
      let deb = 0;
      const debounceMs = () => Math.max(0, h.params.debounceMs === undefined ? 300 : h.params.debounceMs);
      const kick = () => { root.clearTimeout(deb); deb = root.setTimeout(test, debounceMs()); };
      h.cleanups.push(() => root.clearTimeout(deb));
      if (root.MutationObserver) {
        h.mo = new root.MutationObserver(kick);
        h.mo.observe(D.documentElement, { childList: true, subtree: true, characterData: true, attributes: true });
        h.cleanups.push(() => h.mo.disconnect());
      }
      h.every(Math.max(500, h.params.pollMs || (h.mo ? 2000 : 1000)), test);
      if (!changeMode()) test();
      return h;
    },
    set: setParams, pause: pauseResume.pause, resume: pauseResume.resume,
    stop(h) { h && h.teardown(); },
  };
  N.kinds.watch = N.kinds.watch_page;

  // ---------------------------------------------------------------- load_more
  // params: {selector|text ('show more' etc), everyMs (1200), maxClicks (50), runHidden}
  N.kinds.load_more = {
    start(ctx, params) {
      const h = base(ctx, params);
      h.clicks = 0; h.misses = 0; h.same = 0; h.lastH = null;
      const height = () => { const se = doc().scrollingElement || doc().documentElement || {}; return se.scrollHeight || 0; };
      const period = () => Math.max(100, (h.params.everyMs || 1200) / sp(h.params.speed || 1));
      const find = () => {
        if (h.params.selector) return doc().querySelector(h.params.selector);
        const words = h.params.text ? [String(h.params.text).toLowerCase()] : ['show more', 'load more', 'see more', 'view more', 'more'];
        for (const w of words) {
          for (const e of doc().querySelectorAll('button, a, [role=button], input[type=button]')) {
            const t = ((e.innerText || e.value || '') + ' ' + ((e.getAttribute && e.getAttribute('aria-label')) || '')).toLowerCase().trim();
            if (t && (w === 'more' ? t === 'more' : t.includes(w)) && !e.disabled && isVisible(e)) return e;
          }
        }
        return null;
      };
      const step = () => {
        if (h.dead) return;
        if (h.paused) { h.wake = () => { h.wake = null; step(); }; return; }
        if (pageHidden() && !h.params.runHidden) return h.after(period(), step);
        const now = height();
        if (h.lastH !== null) {   // did the previous click grow the page?
          if (now === h.lastH) h.same++; else h.same = 0;
          if (h.same >= 3) return h.end('nothing new is loading', { clicks: h.clicks });
        }
        const maxC = h.params.maxClicks || 50;
        if (h.clicks >= maxC) return h.end('clicked ' + h.clicks + ' times', { clicks: h.clicks });
        const e = find();
        if (!e || isDisabled(e)) {
          if (++h.misses >= 2) return h.end('everything is loaded', { clicks: h.clicks });
          return h.after(Math.min(period(), 500), step);
        }
        h.misses = 0; h.lastH = now; e.click(); h.clicks++;
        ctx.report('tick', '', { clicks: h.clicks, ticks: h.clicks });
        h.after(period(), step);
      };
      h.after(0, step);
      return h;
    },
    set: setParams, pause: pauseResume.pause, resume: pauseResume.resume,
    stop(h) { h && h.teardown(); },
  };

  return N.kinds;
}
if (typeof module !== 'undefined') module.exports = { installKinds };
(function (root) { if (root.__nimbus && root.__nimbus.kinds && !root.__nimbusNoAutoKinds) installKinds(); })(typeof window !== 'undefined' ? window : globalThis);
