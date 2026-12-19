// Loop kinds that run in the page. Each: {interactive?, start(ctx, params) -> handle, set(h, patch, params), pause(h), resume(h), stop(h, why)}
(function (root) {
  const N = root.__nimbus;
  if (!N) throw new Error('engine.js must load first');
  const SPEED_WORDS = { crawl: 0.25, slow: 0.5, slowly: 0.5, gentle: 0.5, normal: 1, medium: 1, fast: 2, quick: 2, quickly: 2, rapid: 4 };
  const sp = (v) => { const n = typeof v === 'number' ? v : (SPEED_WORDS[String(v || '').toLowerCase()] || parseFloat(v)); return Math.min(Math.max(isFinite(n) ? n : 1, 0.25), 4); };
  const BASE_PX_PER_S = 120;   // speed 1.0: a screenful in ~7 s, a comfortable read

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
  N.kinds.scroll = {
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

  // ---- skip_ads (YouTube and look-alikes): click Skip, mute and speed through unskippable ads, close overlays
  N.kinds.skip_ads = {
    start(ctx) {
      const doc = root.document;
      const h = { skipped: 0, saved: null, paused: false };
      const SKIP = '.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern, .ytp-ad-skip-button-container button, button[class*="skip-button"]';
      const check = () => {
        if (h.paused) return;
        const b = doc.querySelector(SKIP);
        const player = doc.querySelector('.html5-video-player');
        const video = doc.querySelector('video.html5-main-video, video');
        const ad = player && player.classList.contains('ad-showing');
        if (b && (b.offsetParent !== null || b.getClientRects().length)) { b.click(); h.skipped++; ctx.report('tick', '', { skipped: h.skipped }); }
        else if (ad && video) {
          if (!h.saved) h.saved = { rate: video.playbackRate, muted: video.muted };
          video.muted = true; video.playbackRate = 16;                           // unskippable: race through it, silently
          if (isFinite(video.duration) && video.duration > 0) video.currentTime = video.duration - 0.05;
        } else if (h.saved && video) { video.playbackRate = h.saved.rate; video.muted = h.saved.muted; h.saved = null; h.skipped++; ctx.report('tick', '', { skipped: h.skipped }); }
        const x = doc.querySelector('.ytp-ad-overlay-close-button, .ytp-ad-overlay-close-container');
        if (x) x.click();
      };
      h.check = check;
      h.mo = new root.MutationObserver(check);
      h.mo.observe(doc.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
      h.timer = root.setInterval(check, 500);
      check();
      return h;
    },
    pause(h) { h.paused = true; }, resume(h) { h.paused = false; h.check(); },
    stop(h) {
      h.mo && h.mo.disconnect(); root.clearInterval(h.timer);
      const v = root.document.querySelector('video');
      if (h.saved && v) { v.playbackRate = h.saved.rate; v.muted = h.saved.muted; }
    },
  };

  // ---- click: click a button/link by text or selector every N seconds ("keep clicking next every 10 seconds")
  function findClickable(doc, p) {
    if (p.selector) return doc.querySelector(p.selector);
    const want = String(p.text || 'next').toLowerCase();
    for (const e of doc.querySelectorAll('button, a, [role=button], input[type=button], input[type=submit], [aria-label]')) {
      const t = ((e.getAttribute('aria-label') || '') + ' ' + (e.innerText || e.value || '')).toLowerCase().trim();
      if (t && (t === want || t.includes(want)) && !e.disabled && (e.offsetParent !== null || e.getClientRects().length)) return e;
    }
    return null;
  }
  N.kinds.click = {
    interactive: true,
    start(ctx, params) {
      const h = { ctx, params, clicks: 0, misses: 0, timer: 0, paused: false, dead: false };
      const period = () => Math.max(500, 1000 * (h.params.every_s || 10) / sp(h.params.speed || 1));
      const run = () => {
        if (h.dead) return;
        if (!h.paused) {
          const e = findClickable(root.document, h.params);
          if (e) { h.misses = 0; e.click(); h.clicks++; ctx.report('tick', '', { clicks: h.clicks }); }
          else if (++h.misses >= 3) { ctx.report('ended', 'no ' + (h.params.text || 'button') + ' left to click', { clicks: h.clicks }); N.stop(ctx.id, 'nothing left'); return; }
        }
        h.timer = root.setTimeout(run, period());
      };
      h.timer = root.setTimeout(run, 400);
      return h;
    },
    pause(h) { h.paused = true; }, resume(h) { h.paused = false; },
    stop(h) { h.dead = true; root.clearTimeout(h.timer); },
  };

  // ---- watch: tell me when some text appears (or a selector shows up / goes away, or a number changes)
  N.kinds.watch = {
    start(ctx, params) {
      const doc = root.document;
      const h = { params, paused: false, base: null, dead: false };
      const test = () => {
        const p = h.params, body = (doc.body && doc.body.innerText) || '';
        if (p.selector) { const there = !!doc.querySelector(p.selector); return p.gone ? !there : there; }
        if (p.change === 'price') { const m = body.match(/[$€£₹]\s?[\d,]+(?:\.\d+)?/); const v = m ? m[0] : null; if (h.base === null) { h.base = v; return false; } return v !== h.base; }
        if (p.text) {
          const words = String(p.text).toLowerCase().replace(/^the\s+/, '').split(/\s+/).filter(w => w.length > 2);
          const hay = body.toLowerCase();
          return hay.includes(String(p.text).toLowerCase()) || (words.length > 0 && words.every(w => hay.includes(w)));
        }
        return false;
      };
      const fire = () => {
        if (h.dead || h.paused) return;
        if (test()) { ctx.report('match', 'Found: ' + (h.params.text || h.params.selector || h.params.change), {}); ctx.report('ended', 'found it', {}); N.stop(ctx.id, 'found it'); }
      };
      let deb = 0;
      h.mo = new root.MutationObserver(() => { root.clearTimeout(deb); deb = root.setTimeout(fire, 500); });
      h.mo.observe(doc.documentElement, { childList: true, subtree: true, characterData: true });
      h.timer = root.setInterval(fire, 2000);
      fire();
      return h;
    },
    pause(h) { h.paused = true; }, resume(h) { h.paused = false; },
    stop(h) { h.dead = true; h.mo && h.mo.disconnect(); root.clearInterval(h.timer); },
  };

  if (typeof module !== 'undefined') module.exports = N.kinds;
})(typeof window !== 'undefined' ? window : globalThis);
