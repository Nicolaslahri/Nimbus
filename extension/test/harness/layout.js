// Layout stubs for jsdom, which has no layout engine.
//
// Rules (deterministic, simple enough to reason about in a test):
//  * An element with data-rect="x,y,w,h" gets exactly that border box (page coordinates, before scroll).
//  * Any other rendered element gets a synthetic box: x = 8, w = 200, h = 24 and y = 30 * (its index among
//    rendered elements in document order). So document order == top-to-bottom order unless a fixture says otherwise.
//  * "Rendered" = not display:none / visibility:hidden / [hidden] / <template>/<script>/<style>/<head> content, on itself or any
//    ancestor (visibility:hidden is inherited, so only checked up the chain too). Not rendered => 0x0 rect at 0,0.
//  * Elements inside an iframe lay out relative to that iframe's own window (viewport 640x480 by default).
//  * z-order for elementFromPoint: computed z-index (or data-z) first, then document order (later wins).
//  * pointer-events:none elements are skipped by elementFromPoint.
//  * data-opacity="0" or computed opacity 0 does NOT hide (matches browsers: opacity:0 is still hit-testable).
// Tests can override any element: win.__layout.setRect(el, x, y, w, h).

const SKIP_TAGS = new Set(["HEAD", "SCRIPT", "STYLE", "TEMPLATE", "META", "LINK", "TITLE", "NOSCRIPT", "BASE"]);

export function installLayout(win, { width = 1280, height = 800, pageHeight } = {}) {
  if (win.__layout) return win.__layout;
  const doc = win.document;
  const overrides = new WeakMap();
  const state = { width, height, scrollX: 0, scrollY: 0, pageHeight, scrolls: [], cache: null, version: 0 };

  const cs = (el) => { try { return win.getComputedStyle(el); } catch { return { display: "", visibility: "", zIndex: "", pointerEvents: "" }; } };

  function rendered(el) {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null) {
      if (SKIP_TAGS.has(n.tagName) || n.hidden || n.closest?.("template")) return false;
      const st = cs(n);
      if (st.display === "none") return false;
      if (n === el && (st.visibility === "hidden" || st.visibility === "collapse")) return false;
    }
    // visibility is inherited: look for nearest ancestor that sets it explicitly
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      const v = cs(n).visibility; if (v === "hidden" || v === "collapse") return false; if (v === "visible" && n.style && n.style.visibility === "visible") break;
    }
    return true;
  }

  // index of every rendered element, document order, shadow trees included right after their host
  function walk(root, out) {
    for (const el of root.children || []) {
      out.push(el);
      if (el.shadowRoot) walk(el.shadowRoot, out);
      const closed = win.__closedRoots && win.__closedRoots.get(el);
      if (closed) walk(closed, out);
      if (el.tagName === "SLOT") { /* slotted nodes are walked in light DOM */ }
      walk(el, out);
    }
  }
  function all() {
    if (mo.takeRecords().length) invalidate();
    if (state.cache && state.cache.version === state.version) return state.cache;
    const list = []; walk(doc, list);
    const rect = new Map(); const order = new Map(); let i = 0;
    list.forEach((el, k) => order.set(el, k));
    for (const el of list) {
      const ov = overrides.get(el);
      const attr = el.getAttribute && el.getAttribute("data-rect");
      if (!rendered(el)) { rect.set(el, null); continue; }
      let r;
      if (ov) r = ov;
      else if (attr) { const [x, y, w = 200, h = 24] = attr.split(",").map(Number); r = { x, y, w, h }; }
      else { r = { x: 8, y: 30 * i, w: 200, h: 24 }; }
      if (!ov && !attr && el !== doc.documentElement && el !== doc.body) i++;
      rect.set(el, r);
    }
    state.cache = { version: state.version, list, rect, order };
    let maxY = state.height; for (const r of rect.values()) if (r) maxY = Math.max(maxY, r.y + r.h);
    for (const el of [doc.documentElement, doc.body]) if (el && rect.has(el) && rect.get(el)) rect.set(el, { x: 0, y: 0, w: state.width, h: state.pageHeight || maxY });
    return state.cache;
  }
  const invalidate = () => { state.version++; state.cache = null; };

  function box(el) {
    const r = all().rect.get(el);
    if (!r) return { x: 0, y: 0, left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 };
    const x = r.x - state.scrollX, y = r.y - state.scrollY;
    return { x, y, left: x, top: y, width: r.w, height: r.h, right: x + r.w, bottom: y + r.h, toJSON() { return { x, y, width: r.w, height: r.h }; } };
  }

  const E = win.Element.prototype;
  const def = (proto, name, desc) => Object.defineProperty(proto, name, { configurable: true, ...desc });
  E.getBoundingClientRect = function () { return box(this); };
  E.getClientRects = function () { const b = box(this); return b.width || b.height ? [b] : []; };
  def(win.HTMLElement.prototype, "offsetWidth", { get() { return box(this).width; } });
  def(win.HTMLElement.prototype, "offsetHeight", { get() { return box(this).height; } });
  def(win.HTMLElement.prototype, "offsetLeft", { get() { return box(this).left + state.scrollX; } });
  def(win.HTMLElement.prototype, "offsetTop", { get() { return box(this).top + state.scrollY; } });
  def(win.HTMLElement.prototype, "offsetParent", { get() { return all().rect.get(this) ? doc.body : null; } });
  def(E, "clientWidth", { get() { return this === doc.documentElement ? state.width : box(this).width; } });
  def(E, "clientHeight", { get() { return this === doc.documentElement ? state.height : box(this).height; } });
  def(E, "scrollHeight", { get() { return this === doc.documentElement ? pageH() : box(this).height; } });
  def(E, "scrollWidth", { get() { return this === doc.documentElement ? state.width : box(this).width; } });
  E.checkVisibility = function (opts = {}) {
    if (!all().rect.get(this)) return false;
    if (opts.checkOpacity || opts.opacityProperty) for (let n = this; n && n.nodeType === 1; n = n.parentElement) if (parseFloat(cs(n).opacity || "1") === 0) return false;
    if (opts.checkVisibilityCSS || opts.visibilityProperty) { if (cs(this).visibility === "hidden") return false; }
    return true;
  };
  E.scrollIntoView = function (arg) {
    const r = all().rect.get(this); if (!r) return;
    state.scrolls.push({ el: this, arg });
    const mid = r.y + r.h / 2 - state.height / 2;
    win.scrollTo(0, Math.max(0, Math.min(mid, pageH() - state.height)));
  };
  E.scrollIntoViewIfNeeded = function () { const b = box(this); if (b.top < 0 || b.bottom > state.height) this.scrollIntoView(); };

  function pageH() { if (state.pageHeight) return state.pageHeight; let m = state.height; for (const r of all().rect.values()) if (r) m = Math.max(m, r.y + r.h); return m; }

  // viewport + scrolling
  const defw = (name, get) => Object.defineProperty(win, name, { configurable: true, get });
  defw("innerWidth", () => state.width); defw("innerHeight", () => state.height);
  defw("scrollX", () => state.scrollX); defw("scrollY", () => state.scrollY);
  defw("pageXOffset", () => state.scrollX); defw("pageYOffset", () => state.scrollY);
  win.devicePixelRatio = 1;
  const doScroll = (x, y) => {
    const max = Math.max(0, pageH() - state.height);
    state.scrollX = Math.max(0, x || 0); state.scrollY = Math.max(0, Math.min(max, y || 0));
    win.dispatchEvent(new win.Event("scroll"));
  };
  win.scrollTo = win.scroll = (a, b) => (typeof a === "object" ? doScroll(a.left ?? state.scrollX, a.top ?? state.scrollY) : doScroll(a, b));
  win.scrollBy = (a, b) => (typeof a === "object" ? doScroll(state.scrollX + (a.left || 0), state.scrollY + (a.top || 0)) : doScroll(state.scrollX + a, state.scrollY + b));
  def(E, "scrollTop", { get() { return this === doc.documentElement || this === doc.body ? state.scrollY : 0; }, set(v) { if (this === doc.documentElement || this === doc.body) doScroll(state.scrollX, v); } });
  win.visualViewport = { width: state.width, height: state.height, scale: 1, offsetLeft: 0, offsetTop: 0, pageLeft: 0, pageTop: 0, addEventListener() {}, removeEventListener() {} };

  // hit testing
  function hits(x, y, rootScope) {
    const c = all(); const out = [];
    for (const el of c.list) {
      const r = c.rect.get(el); if (!r) continue;
      const bx = r.x - state.scrollX, by = r.y - state.scrollY;
      if (x < bx || x >= bx + r.w || y < by || y >= by + r.h) continue;
      if (cs(el).pointerEvents === "none") continue;
      if (el === doc.documentElement || el === doc.body) { out.push({ el, z: -1e9, o: c.order.get(el) }); continue; }
      const zs = el.getAttribute("data-z") ?? cs(el).zIndex; const z = zs === "" || zs === "auto" || zs == null ? 0 : Number(zs) || 0;
      out.push({ el, z, o: c.order.get(el) });
    }
    out.sort((a, b) => b.z - a.z || b.o - a.o);
    return out.map((h) => h.el);
  }
  const retarget = (el) => { let n = el; while (n && n.getRootNode && n.getRootNode() !== doc && n.getRootNode().host) n = n.getRootNode().host; return n; };
  doc.elementsFromPoint = (x, y) => { const seen = new Set(); const out = []; for (const el of hits(x, y)) { const t = retarget(el); if (!seen.has(t)) { seen.add(t); out.push(t); } } return out; };
  doc.elementFromPoint = (x, y) => (x < 0 || y < 0 || x >= state.width || y >= state.height ? null : doc.elementsFromPoint(x, y)[0] || null);
  const SR = win.ShadowRoot && win.ShadowRoot.prototype;
  if (SR) { SR.elementsFromPoint = function (x, y) { return hits(x, y).filter((e) => e.getRootNode() === this); }; SR.elementFromPoint = function (x, y) { return this.elementsFromPoint(x, y)[0] || null; }; }

  // media stubs (jsdom throws "not implemented" on play/pause)
  const M = win.HTMLMediaElement && win.HTMLMediaElement.prototype;
  if (M) {
    const ms = new WeakMap(); const get = (m) => { if (!ms.has(m)) ms.set(m, { paused: true, t: 0, vol: 1, muted: false, rate: 1, dur: Number(m.getAttribute("data-duration") || 100) }); return ms.get(m); };
    def(M, "paused", { get() { return get(this).paused; } });
    def(M, "currentTime", { get() { return get(this).t; }, set(v) { get(this).t = Number(v); this.dispatchEvent(new win.Event("seeked")); } });
    def(M, "duration", { get() { return get(this).dur; } });
    def(M, "volume", { get() { return get(this).vol; }, set(v) { get(this).vol = Number(v); } });
    def(M, "muted", { get() { return get(this).muted; }, set(v) { get(this).muted = !!v; } });
    def(M, "playbackRate", { get() { return get(this).rate; }, set(v) { get(this).rate = Number(v); } });
    def(M, "ended", { get() { return get(this).t >= get(this).dur; } });
    M.play = function () { get(this).paused = false; this.dispatchEvent(new win.Event("play")); return Promise.resolve(); };
    M.pause = function () { get(this).paused = true; this.dispatchEvent(new win.Event("pause")); };
  }

  // Invalidate cached layout on any DOM / attribute mutation
  var mo = new win.MutationObserver(invalidate);
  mo.observe(doc, { subtree: true, childList: true, attributes: true, characterData: false });
  const api = {
    state,
    invalidate,
    setRect(el, x, y, w, h) { overrides.set(el, { x, y, w, h }); invalidate(); },
    clearRect(el) { overrides.delete(el); invalidate(); },
    rectOf(el) { const r = all().rect.get(el); return r ? { ...r } : null; },
    setViewport(w, h) { state.width = w; state.height = h; win.visualViewport.width = w; win.visualViewport.height = h; invalidate(); },
    isRendered: (el) => !!all().rect.get(el),
  };
  Object.defineProperty(win, "__layout", { value: api, configurable: true });
  return api;
}
