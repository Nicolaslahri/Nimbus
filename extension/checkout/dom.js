/* Nimbus checkout: DOM walking, visibility, stable node ids, nid resolution. */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});

  function winOf(el) { return (el.ownerDocument && el.ownerDocument.defaultView) || g; }
  function isShadowRoot(n) { return !!n && n.nodeType === 11 && !!n.host; }
  function rootOf(el) { return el.getRootNode ? el.getRootNode() : el.ownerDocument; }
  function hostOf(el) { const r = rootOf(el); return isShadowRoot(r) ? r.host : null; }
  function parentComposed(el) { return el.parentElement || hostOf(el); }
  function inShadow(el) { return isShadowRoot(rootOf(el)); }
  function style(el) { try { return winOf(el).getComputedStyle(el); } catch (e) { return null; } }
  function px(v) { const n = parseFloat(v); return isNaN(n) ? null : n; }

  function shadowOf(el, deps) {
    if (el.shadowRoot) return { root: el.shadowRoot, closed: false };
    if (deps && deps.openOrClosedShadowRoot) {
      let r = null;
      try { r = deps.openOrClosedShadowRoot(el); } catch (e) { r = null; }
      if (r) return { root: r, closed: true };
    }
    return null;
  }

  /** All elements in document order, descending into open shadow roots (and closed ones when the extension API is provided). */
  function collectElements(doc, deps) {
    const out = [];
    const stats = { shadow_roots: 0, closed_shadow_roots: 0 };
    (function walk(root, depth) {
      if (depth > 12) return;
      const els = root.querySelectorAll('*');
      for (let i = 0; i < els.length; i++) {
        const el = els[i];
        out.push(el);
        const sh = shadowOf(el, deps);
        if (sh) {
          stats.shadow_roots++;
          if (sh.closed) stats.closed_shadow_roots++;
          walk(sh.root, depth + 1);
        }
      }
    })(doc, 0);
    return { elements: out, stats };
  }

  function rectOf(el) {
    try { const r = el.getBoundingClientRect(); return { x: r.x != null ? r.x : r.left, y: r.y != null ? r.y : r.top, w: r.width, h: r.height, right: r.right, bottom: r.bottom }; }
    catch (e) { return { x: 0, y: 0, w: 0, h: 0, right: 0, bottom: 0 }; }
  }
  function layoutAvailable(doc) {
    const d = rectOf(doc.documentElement), b = doc.body ? rectOf(doc.body) : { w: 0 };
    return d.w > 0 || b.w > 0 || (doc.documentElement.clientWidth || 0) > 0;
  }

  /**
   * Visibility. ctx = { layout:boolean, cache:Map } shared across one observation.
   * Returns { visible, reason, hidden, offscreen, zero_size, opacity0, blocked }
   */
  function ancestorState(el, ctx) {
    if (!el) return { hidden: null, opacity0: false, clipped: false };
    const c = ctx.cache.get(el);
    if (c) return c;
    const p = ancestorState(parentComposed(el), ctx);
    const s = { hidden: p.hidden, opacity0: p.opacity0, clipped: p.clipped };
    const cs = style(el);
    if (cs) {
      if (!s.hidden) {
        if (cs.display === 'none') s.hidden = 'display_none';
        else if (el.hasAttribute && el.hasAttribute('hidden') && cs.display === '') s.hidden = 'hidden_attr';
        else if (cs.visibility === 'hidden' || cs.visibility === 'collapse') s.hidden = 'visibility_hidden';
      }
      if (px(cs.opacity) === 0) s.opacity0 = true;
      if (cs.overflow && cs.overflow !== 'visible' && el.tagName !== 'BODY' && el.tagName !== 'HTML') {
        const zeroStyle = px(cs.height) === 0 || px(cs.width) === 0 || px(cs.maxHeight) === 0 || px(cs.maxWidth) === 0;
        let zeroRect = false;
        if (ctx.layout && cs.display !== 'inline' && cs.display !== 'contents') { const r = rectOf(el); zeroRect = r.w === 0 || r.h === 0; }
        if (zeroStyle || zeroRect) s.clipped = true;
      }
    }
    ctx.cache.set(el, s);
    return s;
  }

  function visibility(el, ctx) {
    const a = ancestorState(el, ctx);
    const res = { visible: true, reason: null, hidden: a.hidden, offscreen: false, zero_size: false, opacity0: a.opacity0, blocked: false };
    if (a.hidden) { res.visible = false; res.reason = a.hidden; return res; }
    if (a.opacity0) { res.visible = false; res.reason = 'opacity_0'; return res; }
    if (a.clipped) { res.visible = false; res.zero_size = true; res.reason = 'clipped_by_zero_size_ancestor'; return res; }
    const cs = style(el);
    if (cs) {
      if (cs.pointerEvents === 'none') res.blocked = true;
      const w = px(cs.width), h = px(cs.height);
      const pos = cs.position;
      if (((w === 0 || h === 0) && cs.display !== 'inline' && cs.display !== 'contents')) { res.zero_size = true; }
      if (cs.clip && /rect\(\s*0(px)?[ ,]+0(px)?[ ,]+0(px)?[ ,]+0(px)?\s*\)/.test(cs.clip) && (pos === 'absolute' || pos === 'fixed')) res.zero_size = true;
      if (cs.clipPath && /inset\(\s*(50|100)%/.test(cs.clipPath)) res.zero_size = true;
      if ((pos === 'absolute' || pos === 'fixed')) {
        const l = px(cs.left), t = px(cs.top);
        if ((l !== null && l <= -1000) || (t !== null && t <= -1000)) res.offscreen = true;
      }
      const ti = px(cs.textIndent);
      if (ti !== null && ti <= -1000 && el.tagName !== 'INPUT') res.offscreen = true;
    }
    if (ctx.layout) {
      const r = rectOf(el);
      const win = winOf(el);
      if (r.w === 0 || r.h === 0) res.zero_size = true;
      const sx = win.scrollX || win.pageXOffset || 0, sy = win.scrollY || win.pageYOffset || 0;
      if (r.right + sx <= 0 || r.bottom + sy <= 0) res.offscreen = true;
    }
    if (res.zero_size) { res.visible = false; res.reason = 'zero_size'; }
    else if (res.offscreen) { res.visible = false; res.reason = 'offscreen'; }
    return res;
  }

  // ----- stable node ids ----------------------------------------------------
  const enc = encodeURIComponent;
  const attrEsc = (v) => String(v).replace(/(["\\])/g, '\\$1');

  function uniqueIn(root, selector, ctx) {
    const key = selector;
    let m = ctx.uniq.get(root);
    if (!m) { m = new Map(); ctx.uniq.set(root, m); }
    if (m.has(key)) return m.get(key);
    let n = 0;
    try { n = root.querySelectorAll(selector).length; } catch (e) { n = 2; }
    m.set(key, n === 1);
    return n === 1;
  }

  /** Path inside one tree root. Steps joined by "/": "#id" | "tag[name=x]" anchors or "tag:nth". Anchors start with "@". */
  function localPath(el, root, ctx) {
    const steps = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const id = cur.getAttribute('id');
      if (id && uniqueIn(root, '[id="' + attrEsc(id) + '"]', ctx)) { steps.unshift('@id=' + enc(id)); return steps.join('/'); }
      const name = cur.getAttribute('name');
      if (name && uniqueIn(root, cur.tagName.toLowerCase() + '[name="' + attrEsc(name) + '"]', ctx)) {
        steps.unshift('@name=' + cur.tagName.toLowerCase() + '=' + enc(name)); return steps.join('/');
      }
      const parent = cur.parentElement;
      let nth = 1;
      const sibs = parent ? parent.children : (root.children || []);
      for (let i = 0; i < sibs.length; i++) { if (sibs[i] === cur) break; if (sibs[i].tagName === cur.tagName) nth++; }
      steps.unshift(cur.tagName.toLowerCase() + ':' + nth);
      cur = parent;
    }
    return steps.join('/');
  }

  function framePathOf(win) {
    const parts = [];
    let w = win;
    try {
      let guard = 0;
      while (w && w.parent && w.parent !== w && guard++ < 20) {
        const p = w.parent;
        let idx = -1;
        for (let i = 0; i < p.frames.length; i++) { if (p.frames[i] === w) { idx = i; break; } }
        parts.unshift(idx);
        w = p;
      }
    } catch (e) { /* cross-origin access blocked: fall through with what we have */ }
    return parts.join('.');
  }

  function buildNid(framePath, el, ctx) {
    const hops = [];
    let cur = el;
    let guard = 0;
    while (cur && guard++ < 14) {
      const root = rootOf(cur);
      hops.unshift(localPath(cur, root, ctx));
      if (isShadowRoot(root)) cur = root.host; else break;
    }
    return (framePath || 't') + '|' + hops.join(' >>> ');
  }

  function resolveLocal(root, path) {
    if (!path) return null;
    const steps = path.split('/');
    let cur = null;
    let i = 0;
    const first = steps[0];
    if (first.startsWith('@id=')) {
      const id = decodeURIComponent(first.slice(4));
      cur = root.querySelector('[id="' + attrEsc(id) + '"]'); i = 1;
    } else if (first.startsWith('@name=')) {
      const m = first.slice(6).split('=');
      cur = root.querySelector(m[0] + '[name="' + attrEsc(decodeURIComponent(m.slice(1).join('='))) + '"]'); i = 1;
    } else {
      const [tag, nthS] = first.split(':');
      const nth = parseInt(nthS, 10);
      if (root.nodeType === 9) { cur = root.documentElement; if (!cur || cur.tagName.toLowerCase() !== tag) return null; }
      else {
        let count = 0; cur = null;
        for (const c of root.children) { if (c.tagName.toLowerCase() === tag && ++count === nth) { cur = c; break; } }
      }
      i = 1;
    }
    for (; i < steps.length && cur; i++) {
      if (steps[i].startsWith('@')) return null;
      const [tag, nthS] = steps[i].split(':');
      const nth = parseInt(nthS, 10);
      let count = 0, found = null;
      for (const c of cur.children) { if (c.tagName.toLowerCase() === tag && ++count === nth) { found = c; break; } }
      cur = found;
    }
    return cur;
  }

  /** Resolve a nid minted by this frame. Returns null for other frames or stale ids. */
  function resolveNid(nid, doc, framePath, deps) {
    if (typeof nid !== 'string') return null;
    const bar = nid.indexOf('|');
    if (bar < 0) return null;
    const fp = nid.slice(0, bar);
    if (fp !== (framePath || 't')) return null;
    const hops = nid.slice(bar + 1).split(' >>> ');
    let root = doc, el = null;
    for (let i = 0; i < hops.length; i++) {
      el = resolveLocal(root, hops[i]);
      if (!el) return null;
      if (i < hops.length - 1) {
        const sh = shadowOf(el, deps);
        if (!sh) return null;
        root = sh.root;
      }
    }
    return el;
  }

  function ownFrameOrigin(win) {
    try { const o = win.location.origin; return o && o !== 'null' ? o : 'null'; } catch (e) { return 'null'; }
  }

  /** Top frame test. The background can pass frameId 0 / deps.isTop since a content script cannot always tell. */
  function isTopFrame(win, deps, frameId) {
    if (deps && typeof deps.isTop === 'function') return !!deps.isTop();
    if (frameId === 0) return true;
    try { return win.top === win; } catch (e) { return false; }
  }

  NS.dom = { isTopFrame, winOf, isShadowRoot, rootOf, hostOf, parentComposed, inShadow, style, shadowOf, collectElements, rectOf, layoutAvailable, visibility, buildNid, resolveNid, framePathOf, ownFrameOrigin, px, attrEsc };
})(typeof globalThis !== 'undefined' ? globalThis : this);
