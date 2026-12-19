// Nimbus snapshot, part 3 of 3: the page reader engine. Classic content script; needs a11y.js and extract.js first.
// One copy per frame (injected with allFrames). Keeps the element map in memory (WeakRefs, no attributes written into
// the page), tracks DOM changes with a MutationObserver (open shadow roots included), and answers:
//   state, find, read_table, extract_text, element_info    via  __nimbus.snapshot.run(op, args)
// Other parts resolve a number to an element with  __nimbus.resolve(local, localSnap).
// Every answer is plain JSON; failures come back as {__err:{code,message,hint}}, never as a throw.
(() => {
  const NS = (globalThis.__nimbus = globalThis.__nimbus || {});
  if (NS.snapshot && NS.snapshot.v === 2) return;
  const A = NS.a11y, X = NS.extract;
  if (!A || !X) throw new Error("nimbus: snapshot helpers missing (a11y.js, extract.js)");
  const { clean, cut, lower, attr } = A;
  const now = () => performance.now();
  const rand = () => Math.random().toString(36).slice(2, 8);
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  class Err extends Error { constructor(code, message, hint) { super(message); this.code = code; this.hint = hint; } }

  // ---------------------------------------------------------------- change tracker
  // gen: bumps on anything (DOM, scroll, resize, input, focus). dom: bumps on DOM mutations only, so the candidate
  // list can be reused across scrolls.
  const T = { id: rand(), gen: 0, dom: 0, last: now(), obs: null, watched: new WeakSet() };
  const MUT = { subtree: true, childList: true, characterData: true, attributes: true,
    attributeFilter: ["class", "style", "hidden", "disabled", "aria-hidden", "aria-label", "aria-labelledby", "aria-expanded", "aria-checked",
      "aria-selected", "aria-pressed", "aria-disabled", "aria-busy", "aria-current", "value", "checked", "href", "src", "title",
      "placeholder", "open", "role", "contenteditable", "tabindex", "alt", "type", "inert"] };
  const bump = () => { T.gen++; T.last = now(); };
  const bumpDom = () => { T.dom++; bump(); };
  function watch(root) {
    if (!T.obs || T.watched.has(root)) return;
    T.watched.add(root);
    try { T.obs.observe(root.nodeType === 9 ? root.documentElement || root : root, MUT); } catch (e) { /* closed or detached */ }
  }
  function ensureTracker() {
    if (T.obs) { if (T.obs.takeRecords().length) bumpDom(); return; }   // flush pending records: a change made a moment ago counts
    T.obs = new MutationObserver(bumpDom);
    watch(document);
    for (const ev of ["scroll", "resize", "input", "change", "focusin", "focusout", "transitionend", "animationend", "load", "popstate", "hashchange", "toggle"]) {
      addEventListener(ev, bump, { capture: true, passive: true });
    }
  }
  async function quiet(settle) {
    const stop = now() + Math.max(settle * 6, 300);
    while (now() - T.last < settle && now() < stop) await sleep(Math.max(10, settle - (now() - T.last)));
  }

  // ---------------------------------------------------------------- element map
  const S = { snap: "", seq: 0, map: new Map(), rev: new WeakMap(), next: 1, key: "", t: 0 };
  const uids = new WeakMap();
  let uidSeq = 0;
  const uidOf = (el) => { let u = uids.get(el); if (!u) { u = ++uidSeq; uids.set(el, u); } return u; };
  function newSnapshot() {
    S.snap = T.id + "-" + (++S.seq);
    S.map = new Map(); S.rev = new WeakMap(); S.next = 1; S.t = Date.now();
  }
  function refFor(el) {
    let n = S.rev.get(el);
    if (!n) { n = S.next++; S.map.set(n, new WeakRef(el)); S.rev.set(el, n); }
    return n;
  }
  function resolve(n, snap) {
    if (snap && snap !== S.snap) throw new Err("stale_snapshot", "snapshot " + snap + " is not current (now " + S.snap + ")");
    const w = S.map.get(+n);
    const el = w && w.deref();
    if (!el) throw new Err("stale_ref", "element " + n + " is gone; read the page again");
    if (!el.isConnected) throw new Err("stale_ref", "element " + n + " was removed from the page; read the page again");
    return el;
  }

  // ---------------------------------------------------------------- frame geometry
  // Where this frame's viewport sits inside the top window's viewport, and which part of it is on screen.
  const isTop = () => { try { return window === window.top; } catch (e) { return false; } };
  const inter = (a, b) => [Math.max(a[0], b[0]), Math.max(a[1], b[1]), Math.min(a[2], b[2]), Math.min(a[3], b[3])];
  function sameOriginGeometry() {
    const chain = [];
    try {
      for (let w = window; w !== w.top; w = w.parent) {
        const fe = w.frameElement;
        if (!fe) return null;
        chain.push({ w, fe });
      }
    } catch (e) { return null; }
    let ox = 0, oy = 0, vis = [0, 0, window.top.innerWidth, window.top.innerHeight];
    for (let i = chain.length - 1; i >= 0; i--) {
      const { w, fe } = chain[i];
      const r = fe.getBoundingClientRect();
      let cs = null;
      try { cs = w.parent.getComputedStyle(fe); } catch (e) { cs = null; }
      ox += r.left + (fe.clientLeft || 0) + (cs ? parseFloat(cs.paddingLeft) || 0 : 0);
      oy += r.top + (fe.clientTop || 0) + (cs ? parseFloat(cs.paddingTop) || 0 : 0);
      vis = inter(vis, [ox, oy, ox + w.innerWidth, oy + w.innerHeight]);
    }
    return { ox, oy, vis };
  }
  const pendingWhere = new Map();
  async function geometry() {
    if (isTop()) return { ox: 0, oy: 0, vis: [0, 0, innerWidth, innerHeight], top: true };
    const direct = sameOriginGeometry();
    if (direct) return direct;
    // cross-origin chain: ask the parent frame's copy of this script which iframe we are
    const id = rand() + rand();
    const reply = await new Promise((resolveP) => {
      const t = setTimeout(() => { pendingWhere.delete(id); resolveP(null); }, 400);
      pendingWhere.set(id, (m) => { clearTimeout(t); pendingWhere.delete(id); resolveP(m); });
      try { window.parent.postMessage({ __nimbus_where: id }, "*"); } catch (e) { clearTimeout(t); resolveP(null); }
    });
    if (!reply) return { ox: 0, oy: 0, vis: [0, 0, innerWidth, innerHeight], approx: true };
    return { ox: reply.ox, oy: reply.oy, vis: reply.vis };
  }
  function deepAll(sel, root, acc) {
    acc = acc || [];
    root = root || document;
    for (const e of root.querySelectorAll(sel)) acc.push(e);
    const w = (root.ownerDocument || root).createTreeWalker(root, 1);
    for (let n = w.nextNode(); n; n = w.nextNode()) if (n.shadowRoot) deepAll(sel, n.shadowRoot, acc);
    return acc;
  }
  addEventListener("message", async (ev) => {
    const d = ev.data;
    if (!d || typeof d !== "object") return;
    if (d.__nimbus_where && ev.source && ev.source !== window) {
      let fe = null;
      try { fe = deepAll("iframe, frame").find((f) => f.contentWindow === ev.source); } catch (e) { fe = null; }
      if (!fe) return;
      const g = await geometry();
      const r = fe.getBoundingClientRect();
      let cs = null;
      try { cs = getComputedStyle(fe); } catch (e) { cs = null; }
      const ox = g.ox + r.left + (fe.clientLeft || 0) + (cs ? parseFloat(cs.paddingLeft) || 0 : 0);
      const oy = g.oy + r.top + (fe.clientTop || 0) + (cs ? parseFloat(cs.paddingTop) || 0 : 0);
      const w = fe.clientWidth || r.width, h = fe.clientHeight || r.height;
      const vis = inter(g.vis, [ox, oy, ox + w, oy + h]);
      try { ev.source.postMessage({ __nimbus_here: d.__nimbus_where, ox, oy, vis }, "*"); } catch (e) { /* frame gone */ }
    } else if (d.__nimbus_here && ev.source === window.parent) {
      const f = pendingWhere.get(d.__nimbus_here);
      if (f && Array.isArray(d.vis)) f({ ox: +d.ox || 0, oy: +d.oy || 0, vis: d.vis.map(Number) });
    }
  }, true);

  // ---------------------------------------------------------------- candidate discovery (cached until the DOM changes)
  const CAND = [
    "a[href]", "area[href]", "button", 'input:not([type="hidden"])', "textarea", "select", "summary", "details > summary",
    '[role="button"]', '[role="link"]', '[role="tab"]', '[role="menuitem"]', '[role="menuitemcheckbox"]', '[role="menuitemradio"]',
    '[role="checkbox"]', '[role="radio"]', '[role="option"]', '[role="searchbox"]', '[role="textbox"]', '[role="combobox"]',
    '[role="switch"]', '[role="slider"]', '[role="spinbutton"]', '[role="treeitem"]', '[role="gridcell"][tabindex]',
    '[contenteditable=""]', '[contenteditable="true"]', '[contenteditable="plaintext-only"]', "[onclick]", "[jsaction]",
    'video[controls]', 'audio[controls]', '[tabindex]:not([tabindex="-1"])', "ytd-video-renderer a#video-title",
  ].join(",");
  const HEAD = 'h1,h2,h3,h4,h5,h6,[role="heading"]';
  const LMK = 'main,nav,header,footer,aside,dialog,[role="main"],[role="navigation"],[role="banner"],[role="contentinfo"],[role="complementary"],' +
    '[role="search"],[role="dialog"],[role="alertdialog"],[role="menu"],[role="menubar"],[role="toolbar"],[role="tablist"],[aria-modal="true"]';
  const C = { dom: -1, cands: [], heads: [], lms: [], tables: [], forms: [], scrollers: [], hosts: 0 };
  function discover() {
    if (C.dom === T.dom && C.cands.length) return C;
    const cands = new Set(), heads = [], lms = [], tables = [], forms = [], scrollers = [];
    const roots = [document];
    while (roots.length) {
      const root = roots.pop();
      if (root !== document) watch(root);
      for (const e of root.querySelectorAll(CAND)) cands.add(e);
      for (const e of root.querySelectorAll(HEAD)) heads.push(e);
      for (const e of root.querySelectorAll(LMK)) lms.push(e);
      for (const e of root.querySelectorAll('table,[role="table"],[role="grid"],[role="treegrid"]')) tables.push(e);
      for (const e of root.querySelectorAll('form,[role="form"]')) forms.push(e);
      const w = (root.ownerDocument || root).createTreeWalker(root, 1);
      let seen = 0;
      for (let n = w.nextNode(); n && seen < 60000; n = w.nextNode(), seen++) {
        if (n.shadowRoot) roots.push(n.shadowRoot);
        // scroll containers: more content than box (layout read, only on DOM change)
        if (n.clientHeight > 80 && n.scrollHeight > n.clientHeight + 40 && n !== document.body && n !== document.documentElement) scrollers.push(n);
      }
    }
    C.dom = T.dom; C.cands = Array.from(cands); C.heads = heads; C.lms = lms; C.tables = tables; C.forms = forms; C.scrollers = scrollers;
    return C;
  }

  // ---------------------------------------------------------------- landmarks and result cards
  const LM_TAG = { nav: "nav", main: "main", header: "header", footer: "footer", aside: "aside", dialog: "dialog" };
  const LM_ROLE = { navigation: "nav", main: "main", banner: "header", contentinfo: "footer", complementary: "aside", search: "search",
    dialog: "dialog", alertdialog: "dialog", menu: "menu", menubar: "menu", toolbar: "toolbar", tablist: "tabs" };
  let lmCache = new WeakMap();
  function landmarkOf(el) {
    const trail = [];
    let found = "";
    for (let n = A.up(el); n; n = A.up(n)) {
      if (n.nodeType !== 1) continue;
      if (lmCache.has(n)) { found = lmCache.get(n); break; }
      trail.push(n);
      const r = A.explicitRole(n);
      if (r && LM_ROLE[r]) { found = LM_ROLE[r]; break; }
      if (n.getAttribute && n.getAttribute("aria-modal") === "true") { found = "dialog"; break; }
      const t = lower(n);
      if (LM_TAG[t] && !(t === "header" || t === "footer") ) { found = LM_TAG[t]; break; }
      if ((t === "header" || t === "footer") && !n.closest("article,section,main,aside,nav")) { found = LM_TAG[t]; break; }
    }
    for (const n of trail) lmCache.set(n, found);
    return found;
  }
  const CARDS = "ytd-video-renderer, ytd-rich-item-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer, li.g, .g, article, " +
    '[data-component-type="s-search-result"], [data-testid*="result" i], [role="listitem"], .search-result, .result, li.athing, [data-hveid]';
  const TITLEISH = '[slot="title"], .titleline, [data-testid*="title" i], .title, .Title';
  function repeatedContainer(el) {
    let a = el;
    for (let i = 0; i < 7 && a && a.parentElement; i++, a = a.parentElement) {
      const p = a.parentElement;
      if (p.children.length < 3) continue;
      const sig = a.localName + "." + (a.className && a.className.baseVal === undefined ? String(a.className).split(/\s+/)[0] : "");
      let same = 0;
      for (const c of p.children) if (c.localName + "." + (c.className && c.className.baseVal === undefined ? String(c.className).split(/\s+/)[0] : "") === sig) same++;
      if (same >= 3) return a;
    }
    return null;
  }
  function resultCard(el, role) {
    if (role !== "link") return null;
    const par = el.parentElement ? lower(el.parentElement) : "";
    const headish = el.id === "video-title" || /^h[1-6]$/.test(par) || el.querySelector("h1,h2,h3,h4") || el.closest("h1,h2,h3,h4") || el.closest(TITLEISH);
    if (!headish) return null;
    return el.closest(CARDS) || repeatedContainer(el);
  }

  // ---------------------------------------------------------------- misc page facts
  const TYPED_SEL = 'textarea, input:not([type=search]):not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]):not([type=password]), [contenteditable=""], [contenteditable=true]';
  function typedText() {
    for (const el of deepAll(TYPED_SEL)) {
      const label = (attr(el, "aria-label") || attr(el, "name") || attr(el, "placeholder") || "") + (attr(el, "role") || "");
      if (/search|query|find/i.test(label)) continue;
      if (A.isSecret(el)) continue;
      if (String("value" in el ? el.value : el.innerText || "").trim().length > 2) return true;
    }
    return false;
  }
  function selectionText() {
    let s = "";
    try {
      const ae = document.activeElement;
      if (ae && (ae.tagName === "TEXTAREA" || (ae.tagName === "INPUT" && /^(text|search|url|tel|email)$/.test(ae.type))) && !A.isSecret(ae) && ae.selectionStart != null && ae.selectionEnd > ae.selectionStart) {
        s = ae.value.slice(ae.selectionStart, ae.selectionEnd);
      }
      if (!s) s = String(getSelection().toString());
    } catch (e) { s = ""; }
    return clean(s).slice(0, 1000);
  }
  function videoInfo(vis) {
    try {
      const vids = deepAll("video").filter((v) => {
        const r = v.getBoundingClientRect();
        return r.width > 80 && r.height > 50 && r.bottom > vis[1] && r.top < vis[3];
      });
      const v = vids.find((x) => !x.paused) || vids[0];
      if (!v) return null;
      const t = document.querySelector("h1.ytd-watch-metadata, h1.title, h1");
      return { title: clean((t && t.innerText) || document.title || "").slice(0, 120), currentTime: Math.round(v.currentTime || 0),
        duration: Math.round(v.duration || 0), paused: !!v.paused };
    } catch (e) { return null; }
  }
  function activeDeep() {
    let a = document.activeElement;
    while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
    return a && a !== document.body && a !== document.documentElement ? a : null;
  }
  const hrefOf = (el) => {
    const h = el.getAttribute && el.getAttribute("href");
    if (!h || /^(javascript:|#$)/i.test(h)) return undefined;
    try {
      const u = new URL(h, document.baseURI);
      let s = u.origin === location.origin ? u.pathname + u.search + u.hash : u.href;
      if (s.length > 90) s = s.slice(0, 89) + "…";
      return s;
    } catch (e) { return cut(h, 90); }
  };
  const FIELD_ROLES = new Set(["textbox", "searchbox", "combobox", "spinbutton", "slider", "listbox"]);
  const CLICK_ROLES = new Set(["button", "link", "tab", "checkbox", "radio", "switch", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "treeitem", "clickable"]);

  // ---------------------------------------------------------------- state
  function rectOf(el) {
    let r = el.getBoundingClientRect();
    if ((r.width < 3 || r.height < 3) && lower(el) === "input" && /^(checkbox|radio|file)$/.test(el.type) && el.labels && el.labels[0]) {
      const lr = el.labels[0].getBoundingClientRect();
      if (lr.width >= 3 && lr.height >= 3) r = lr;   // custom controls hide the input and draw on its label
    }
    return r;
  }
  function pointerCandidates(inView, vis, dx, dy) {
    const out = [];
    let seen = 0;
    for (const el of document.querySelectorAll("div, span, li, img, svg, i, td, section, article, label")) {
      if (++seen > 4000) break;
      const r = el.getBoundingClientRect();
      if (r.width < 8 || r.height < 8 || r.width > 700 || r.height > 400) continue;
      if (r.bottom + dy <= vis[1] || r.top + dy >= vis[3] || r.right + dx <= vis[0] || r.left + dx >= vis[2]) continue;
      let cur = "";
      try { cur = A.style(el).cursor; } catch (e) { continue; }
      if (cur !== "pointer") continue;
      const p = el.parentElement;
      if (p && A.style(p).cursor === "pointer") continue;
      if (inView.has(el) || el.closest("a[href],button,[role=button],[role=link]")) continue;
      out.push(el);
    }
    return out;
  }

  async function state(args) {
    ensureTracker();
    const settle = clamp(+args.settle || 0, 0, 500);
    if (settle) await quiet(settle);
    const g = await geometry();
    const dx = g.ox, dy = g.oy, vis = g.vis;
    const max = clamp(+args.max || 120, 1, 400);
    const sig = [max, args.offscreen ? 1 : 0, args.text === false ? 0 : 1, args.outline ? 1 : 0, +args.text_chars || 0, args.scrollers === false ? 0 : 1].join(",");
    const key = `${T.id}.${T.gen}|${Math.round(scrollX)},${Math.round(scrollY)}|${innerWidth}x${innerHeight}|${location.href}|${Math.round(dx)},${Math.round(dy)},${vis.map(Math.round)}|${sig}`;
    const since = args.since_keys || (args.since ? [args.since] : null);
    if (since && S.key === key && since.includes(key) && S.snap) return { unchanged: true, key, snap: S.snap };

    A.resetCache(); lmCache = new WeakMap();
    const active = activeDeep();
    const localVis = [vis[0] - dx, vis[1] - dy, vis[2] - dx, vis[3] - dy];
    const D = discover();

    // 1. cheap geometry pass over every candidate
    let above = 0, below = 0;
    const L = [];
    const inViewSet = new Set();
    const consider = (el, pointer) => {
      if (!el.isConnected) return;
      const r = rectOf(el);
      if (r.width < 3 || r.height < 3) return;
      const top = r.top + dy, left = r.left + dx, bottom = r.bottom + dy, right = r.right + dx;
      const inView = bottom > vis[1] && top < vis[3] && right > vis[0] && left < vis[2];
      if (!inView) {
        if (bottom <= vis[1]) above++; else if (top >= vis[3]) below++;
        if (!args.offscreen) return;
      } else inViewSet.add(el);
      L.push({ el, r, top, left, right, bottom, inView, pointer: !!pointer });
    };
    for (const el of D.cands) consider(el, false);
    if (L.filter((c) => c.inView).length < 8) for (const el of pointerCandidates(inViewSet, vis, dx, dy)) consider(el, true);
    L.sort((a, b) => (b.inView - a.inView) || (Math.round(a.top / 8) - Math.round(b.top / 8)) || (a.left - b.left));

    // 2. accept in reading order until the cap: rendered, not covered, named
    newSnapshot();
    const items = [], accepted = new Map();
    let occluded = 0, covered = null, droppedInView = 0;
    const cards = new Map(), formsM = new Map();
    for (const c of L) {
      if (items.length >= max) { if (c.inView) droppedInView++; continue; }
      const el = c.el;
      if (!A.rendered(el)) continue;
      if (A.hiddenAncestor(el)) continue;
      if (c.inView) {
        const reach = A.reachable(el, c.r, localVis);
        if (!reach.ok) { occluded++; if (!covered && reach.by) covered = reach.by; continue; }
      }
      let role = A.roleOf(el);
      if (role === "generic" || role === "presentation" || role === "img" && c.pointer) role = "clickable";
      if (role === "img" && !c.pointer) continue;
      const name = cut(A.nameOf(el, { role, content: true }), 80);
      let hint = "";
      if (!name && !FIELD_ROLES.has(role)) {
        if (!CLICK_ROLES.has(role)) continue;
        hint = A.hintOf(el);
        if (!hint && !el.querySelector("svg, img, i, [class*=icon i]") && role !== "checkbox" && role !== "radio" && role !== "switch") continue;
      }
      // a wrapper and its only child say the same thing once
      let dup = false;
      for (let p = A.up(el), i = 0; p && i < 3; p = A.up(p), i++) {
        const pi = accepted.get(p);
        if (pi && (!name || pi.name.toLowerCase() === name.toLowerCase() || pi.name.toLowerCase().includes(name.toLowerCase()) && name.length < 4)) { dup = true; break; }
      }
      if (dup) continue;
      const n = refFor(el);
      const item = { n, role, name, box: [Math.round(c.left), Math.round(c.top), Math.round(c.right - c.left), Math.round(c.bottom - c.top)] };
      if (hint) item.hint = hint;
      const v = A.fieldValue(el, role);
      if (v !== undefined && v !== "") item.value = v;
      const st = A.statesOf(el, role, null);
      if (st.state.length) item.state = st.state;
      if (st.level) item.level = st.level;
      if (el === active) item.focused = true;
      if (!c.inView) item.offscreen = true;
      if (role === "link") { const h = hrefOf(el); if (h) item.href = h; }
      if (lower(el) === "input" && !/^(text|button|submit|reset|image|checkbox|radio)$/.test(el.type)) item.type = el.type;
      if (A.isSecret(el)) item.secret = true;
      try {   // facts the guard and the risk gate read (never a value): autocomplete, form action, safe href
        const NW = globalThis.NimbusWallet;
        if (NW && NW.mask) { const f = NW.mask.describe(el); if (f.autocomplete) item.autocomplete = f.autocomplete; if (f.formAction) item.formAction = f.formAction; }
      } catch (e) { /* none */ }
      const d = attr(el, "aria-describedby") ? A.descriptionOf(el) : "";
      if (d) item.desc = cut(d, 80);
      const lm = landmarkOf(el);
      if (lm && lm !== "main") item.in = lm;
      const card = resultCard(el, role);
      if (card) { if (!cards.has(card)) cards.set(card, cards.size + 1); item.result = cards.get(card); }
      item.uid = uidOf(el);
      if (el.form) {
        let f = formsM.get(el.form);
        if (!f) { f = { el: el.form, fields: [], submit: 0 }; formsM.set(el.form, f); }
        if (/^(submit|image)$/.test(el.type || "") || (lower(el) === "button" && (el.type || "submit") === "submit")) { if (!f.submit) f.submit = n; }
        else f.fields.push(n);
      }
      accepted.set(el, item);
      items.push(item);
    }

    // 3. page level facts
    const docH = document.documentElement.scrollHeight;
    const pxBelow = Math.max(0, Math.round(docH - (scrollY + innerHeight)));
    const more = {};
    if (above) more.above = above;
    if (below) more.below = below;
    if (pxBelow > 40) more.px_below = pxBelow;
    if (scrollY > 40) more.px_above = Math.round(scrollY);
    if (droppedInView) more.in_view_unlisted = droppedInView;
    if (pxBelow > 40 || below) more.hint = `${below ? "about " + below + " more interactive elements below; " : ""}page is ${(docH / Math.max(innerHeight, 1)).toFixed(1)} screens tall, ${(pxBelow / Math.max(innerHeight, 1)).toFixed(1)} below. Scroll to see more.`;

    const page = { snap: S.snap, key, url: location.href, elements: items, scrollX: Math.round(scrollX), scrollY: Math.round(scrollY), height: docH, width: document.documentElement.scrollWidth,
      viewport: [innerWidth, innerHeight], chrome: [outerWidth - innerWidth, outerHeight - innerHeight], zoom: devicePixelRatio, typed: typedText() };
    if (Object.keys(more).length) page.more = more;
    if (cards.size) page.results = cards.size;
    if (occluded) { page.occluded = occluded; if (covered) page.covered_by = cut(clean(A.nameOf(covered, { role: A.roleOf(covered), content: true }) || lower(covered)), 60); }
    if (!isTop()) page.frame = { ox: Math.round(dx), oy: Math.round(dy), vis: vis.map(Math.round), approx: !!g.approx };
    page.selection = selectionText();
    if (args.text !== false) {
      const root = X.findMain(document);
      page.visible_text = X.visibleText(root || document.body, localVis, clamp(+args.text_chars || 3000, 200, 20000));
    }
    page.video = videoInfo(localVis);
    if (document.contentType && document.contentType !== "text/html") page.content_type = document.contentType;

    // headings in view, forms, tables, scrollers, modal
    const heads = [];
    for (const h of D.heads) {
      const r = h.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) continue;
      const inV = r.bottom + dy > vis[1] && r.top + dy < vis[3];
      if (!inV && !args.outline) continue;
      if (!A.rendered(h)) continue;
      const tx = cut(clean(A.nameOf(h, { role: "heading", content: true }) || h.textContent), 90);
      if (!tx) continue;
      heads.push({ level: +attr(h, "aria-level") || (/^h[1-6]$/.test(lower(h)) ? +lower(h)[1] : 2), text: tx, ...(inV ? {} : { offscreen: true }) });
      if (heads.length >= (args.outline ? 40 : 12)) break;
    }
    if (heads.length) page.headings = heads;
    if (args.outline) {
      const lms = [];
      for (const l of D.lms) {
        const role = A.explicitRole(l) || LM_TAG[lower(l)] || "";
        const nm = cut(A.nameOf(l, { role }), 50);
        if (role && lms.length < 14 && A.rendered(l)) lms.push(nm ? role + " \"" + nm + "\"" : role);
      }
      if (lms.length) page.landmarks = lms;
    }
    const forms = [];
    for (const f of formsM.values()) {
      const nm = cut(clean(A.nameOf(f.el, { role: "form" }) || attr(f.el, "name") || f.el.id || ""), 40);
      let action = "";
      try { action = new URL(f.el.getAttribute("action") || location.href, document.baseURI).pathname; } catch (e) { action = ""; }
      forms.push({ ...(nm ? { name: nm } : {}), action, method: (f.el.method || "get").toLowerCase(), fields: f.fields, ...(f.submit ? { submit: f.submit } : {}) });
      if (forms.length >= 6) break;
    }
    if (forms.length) page.forms = forms;
    const tbl = [];
    for (let i = 0; i < D.tables.length && tbl.length < 6; i++) {
      const t = D.tables[i];
      const r = t.getBoundingClientRect();
      if (r.width < 20 || r.bottom + dy <= vis[1] || r.top + dy >= vis[3]) continue;
      if (lower(t) === "table" && X.isLayoutTable(t)) continue;
      const info = X.readTable(t, { maxRows: 1, maxCols: 6 });
      tbl.push({ index: i + 1, rows: info.row_count, cols: info.col_count, ...(info.caption ? { caption: info.caption } : {}), ...(info.headers.length ? { headers: info.headers } : {}), n: refFor(t) });
    }
    if (tbl.length) page.tables = tbl;
    if (args.scrollers !== false) {
      const sc = [];
      for (const el of D.scrollers) {
        if (!el.isConnected) continue;
        const r = el.getBoundingClientRect();
        if (r.width * r.height < innerWidth * innerHeight * 0.12) continue;
        if (r.bottom + dy <= vis[1] || r.top + dy >= vis[3]) continue;
        const oy = A.style(el).overflowY;
        if (oy !== "auto" && oy !== "scroll" && oy !== "overlay") continue;
        const a = Math.round(el.scrollTop), b = Math.round(el.scrollHeight - el.clientHeight - el.scrollTop);
        if (a <= 2 && b <= 2) continue;
        const nm = cut(clean(attr(el, "aria-label") || A.hintOf(el) || lower(el)), 40);
        sc.push({ n: refFor(el), name: nm, box: [Math.round(r.left + dx), Math.round(r.top + dy), Math.round(r.width), Math.round(r.height)], above: a, below: b, area: r.width * r.height });
      }
      sc.sort((x, y) => y.area - x.area);
      if (sc.length) page.scrollers = sc.slice(0, 5).map(({ area, ...o }) => o);
    }
    for (const l of D.lms) {
      const isDlg = lower(l) === "dialog" ? l.open : (A.explicitRole(l) === "dialog" || A.explicitRole(l) === "alertdialog" || attr(l, "aria-modal") === "true");
      if (!isDlg) continue;
      const r = l.getBoundingClientRect();
      if (r.width < 100 || r.height < 50 || !A.rendered(l)) continue;
      if (r.bottom + dy <= vis[1] || r.top + dy >= vis[3]) continue;
      page.modal = { name: cut(A.nameOf(l, { role: "dialog" }), 60), n: refFor(l) };
      break;
    }
    S.key = key;
    return page;
  }

  // ---------------------------------------------------------------- find
  function score(name, q, words) {
    const n = name.toLowerCase();
    if (!n) return 0;
    if (n === q) return 100;
    if (n.startsWith(q)) return 85;
    if (new RegExp("\\b" + q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\b").test(n)) return 70;
    if (n.includes(q)) return 55;
    if (words.length > 1) {
      let hit = 0;
      for (const w of words) if (n.includes(w)) hit++;
      if (hit === words.length) return 45;
      if (hit) return 20 + 20 * hit / words.length;
    }
    return 0;
  }
  async function find(args) {
    ensureTracker();
    if (!S.snap) newSnapshot();
    A.resetCache(); lmCache = new WeakMap();
    const g = await geometry();
    const dx = g.ox, dy = g.oy, vis = g.vis;
    const q = clean(args.query || args.text || args.name || "").toLowerCase();
    const words = q.split(/\s+/).filter((w) => w.length > 1);
    const roleF = args.role ? String(args.role).toLowerCase() : "";
    const limit = clamp(+args.limit || 12, 1, 60);
    const D = discover();
    const out = [];
    const mk = (el, role, name, sc, extra) => {
      const r = el.getBoundingClientRect();
      const top = r.top + dy, left = r.left + dx;
      const inV = r.width >= 2 && r.height >= 2 && top + r.height > vis[1] && top < vis[3] && left + r.width > vis[0] && left < vis[2];
      const m = { local: refFor(el), role, name, box: [Math.round(left), Math.round(top), Math.round(r.width), Math.round(r.height)], in_view: inV, score: sc };
      const v = A.fieldValue(el, role); if (v) m.value = v;
      const st = A.statesOf(el, role, null); if (st.state.length) m.state = st.state;
      if (role === "link") { const h = hrefOf(el); if (h) m.href = h; }
      const lm = landmarkOf(el); if (lm && lm !== "main") m.in = lm;
      if (inV) { const rc = A.reachable(el, r, [vis[0] - dx, vis[1] - dy, vis[2] - dx, vis[3] - dy]); if (!rc.ok) m.covered = true; }
      return Object.assign(m, extra || {});
    };
    if (args.selector) {
      let list = [];
      try { list = deepAll(String(args.selector)); } catch (e) { throw new Err("bad_args", "invalid selector: " + args.selector); }
      for (const el of list) {
        if (out.length >= limit) break;
        const r = el.getBoundingClientRect();
        if (!args.hidden && (r.width < 2 || r.height < 2 || !A.rendered(el))) continue;
        const role = A.roleOf(el);
        out.push(mk(el, role, cut(A.nameOf(el, { role, content: true }) || clean(el.textContent), 80), 100));
      }
      return { matches: out, total: list.length, snap: S.snap };
    }
    if (!q && !roleF) throw new Err("bad_args", "find needs query, text, role or selector");
    const scored = [];
    for (const el of D.cands) {
      const r = el.getBoundingClientRect();
      if (r.width < 3 || r.height < 3) { if (!(lower(el) === "input" && /^(checkbox|radio)$/.test(el.type))) continue; }
      let role = A.roleOf(el);
      if (role === "generic") role = "clickable";
      if (roleF && role !== roleF && !(roleF === "input" && (FIELD_ROLES.has(role) || role === "checkbox" || role === "radio"))) continue;
      if (!A.rendered(el) || A.hiddenAncestor(el)) continue;
      const name = cut(A.nameOf(el, { role, content: true }), 100);
      const hay = name + " " + clean(attr(el, "placeholder")) + " " + clean(attr(el, "title")) + " " + (A.isSecret(el) ? "" : clean(A.fieldValue(el, role) || ""));
      const sc = q ? Math.max(score(name, q, words), score(hay, q, words) - 5) : 50;
      if (sc > 0) scored.push({ el, role, name, sc });
    }
    scored.sort((a, b) => b.sc - a.sc);
    for (const s of scored.slice(0, limit)) out.push(mk(s.el, s.role, s.name, s.sc));
    // plain text matches (headings, paragraphs, cells) when asked or when nothing interactive matched
    if (q && !roleF && (args.text_nodes || args.any || out.length < Math.min(3, limit))) {
      const doc = document, seenEl = new Set(out.map((m) => m.local));
      const stack = [doc.body];
      let seen = 0;
      while (stack.length && out.length < limit && seen < 20000) {
        const w = doc.createTreeWalker(stack.pop(), 5);
        for (let n = w.nextNode(); n && out.length < limit && seen < 20000; n = w.nextNode(), seen++) {
          if (n.nodeType === 1) { if (n.shadowRoot) stack.push(n.shadowRoot); continue; }
          const pe = n.parentElement;
          if (!pe || /^(script|style|noscript|template)$/i.test(pe.tagName)) continue;
          const txt = clean(n.nodeValue);
          if (txt.length < 2 || !txt.toLowerCase().includes(q)) continue;
          if (!A.rendered(pe)) continue;
          const r = pe.getBoundingClientRect();
          if (r.width < 2 || r.height < 2) continue;
          const t = lower(pe);
          // report the nearest interactive ancestor or the text container itself
          const host = pe.closest("a[href],button,[role=button],[role=link],[role=tab],[role=menuitem],label,summary") || pe;
          const ref = refFor(host);
          if (seenEl.has(ref)) continue;
          seenEl.add(ref);
          const role = A.roleOf(host) === "generic" ? "text" : A.roleOf(host);
          const mm = mk(host, role, cut(txt, 100), 30, { text: true });
          void t;
          out.push(mm);
        }
      }
    }
    out.sort((a, b) => (b.score - a.score) || ((b.in_view ? 1 : 0) - (a.in_view ? 1 : 0)));
    return { matches: out.slice(0, limit), total: scored.length, snap: S.snap };
  }

  // ---------------------------------------------------------------- read_table
  async function readTable(args) {
    ensureTracker(); A.resetCache();
    if (!S.snap) newSnapshot();
    const maxRows = clamp(+args.max_rows || 50, 1, 500);
    const opts = { maxRows, maxCols: clamp(+args.max_cols || 30, 1, 60), as: args.as === "objects" ? "objects" : "rows", links: !!args.links };
    const tables = [];
    let list;
    if (args.n != null) {
      const el = resolve(args.n, args.snap_local);
      const t = el.closest ? el.closest('table,[role="table"],[role="grid"],[role="treegrid"]') : null;
      if (!t) throw new Err("bad_args", "element " + args.n + " is not in a table");
      list = [t];
    } else if (args.selector) {
      try { list = deepAll(String(args.selector)); } catch (e) { throw new Err("bad_args", "invalid selector"); }
    } else list = discover().tables.slice();
    for (const t of list) {
      if (tables.length >= 12) break;
      const r = t.getBoundingClientRect();
      if (args.n == null && !args.selector && (r.width < 10 || !A.rendered(t) || (lower(t) === "table" && X.isLayoutTable(t) && !args.layout))) continue;
      const info = X.readTable(t, opts);
      tables.push({ local: refFor(t), index: tables.length + 1, ...info, in_view: r.bottom > 0 && r.top < innerHeight, box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] });
    }
    return { tables, snap: S.snap };
  }

  // ---------------------------------------------------------------- extract_text
  async function extractText(args) {
    ensureTracker(); A.resetCache();
    if (!S.snap) newSnapshot();
    const mode = ["main", "all", "selection", "visible"].includes(args.mode) ? args.mode : "main";
    const maxChars = clamp(+args.max_chars || 6000, 200, 80000);
    const offset = Math.max(0, +args.offset || 0);
    const format = args.format === "text" ? "text" : "markdown";
    const o = { format, links: !!args.links, images: !!args.images, skipNoise: false };
    const res = { mode, url: location.href };
    let text = "";
    if (mode === "selection") {
      text = selectionText();
      if (!text) { const sel = getSelection(); try { text = clean(String(sel)).slice(0, 20000); } catch (e) { text = ""; } }
    } else {
      let root;
      if (args.n != null) root = resolve(args.n, args.snap_local);
      else if (args.selector) {
        try { root = deepAll(String(args.selector))[0]; } catch (e) { throw new Err("bad_args", "invalid selector"); }
        if (!root) throw new Err("stale_ref", "nothing matches " + args.selector);
      } else if (mode === "main") { root = X.findMain(document); o.skipNoise = root === document.body; }
      else root = document.body || document.documentElement;
      if (mode === "visible") {
        const g = await geometry();
        o.clip = [g.vis[0] - g.ox, g.vis[1] - g.oy, g.vis[2] - g.ox, g.vis[3] - g.oy];
      }
      o.maxChars = offset + maxChars + 2000;
      text = X.render(root, o);
      res.root = { tag: lower(root), ...(root.id ? { id: root.id } : {}) };
      const rn = A.roleOf(root); if (rn && rn !== "generic") res.root.role = rn;
    }
    res.total_chars = text.length;
    res.offset = offset;
    res.text = text.slice(offset, offset + maxChars);
    if (offset + maxChars < text.length) { res.truncated = true; res.next_offset = offset + maxChars; }
    res.chars = res.text.length;
    res.title = document.title;
    return res;
  }

  // ---------------------------------------------------------------- element_info
  function cssPath(el) {
    const uniq = (s) => { try { return document.querySelectorAll(s).length === 1; } catch (e) { return false; } };
    const esc = (s) => (globalThis.CSS && CSS.escape ? CSS.escape(s) : s.replace(/[^\w-]/g, "\\$&"));
    if (el.id && !/\d{4,}|^[:r]\d|^[a-f0-9-]{16,}$/i.test(el.id) && uniq("#" + esc(el.id))) return "#" + esc(el.id);
    for (const a of ["data-testid", "data-test", "data-qa", "aria-label", "name"]) {
      const v = attr(el, a);
      if (v && v.length < 60) { const s = lower(el) + "[" + a + "=\"" + v.replace(/"/g, '\\"') + "\"]"; if (uniq(s)) return s; }
    }
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.documentElement && parts.length < 5; n = n.parentElement) {
      let s = lower(n);
      if (n.id && !/\d{4,}/.test(n.id)) { parts.unshift("#" + esc(n.id)); break; }
      const sib = n.parentElement ? Array.from(n.parentElement.children).filter((c) => c.localName === n.localName) : [];
      if (sib.length > 1) s += ":nth-of-type(" + (sib.indexOf(n) + 1) + ")";
      parts.unshift(s);
      if (uniq(parts.join(" > "))) break;
    }
    return parts.join(" > ");
  }
  async function elementInfo(args) {
    ensureTracker(); A.resetCache();
    if (!S.snap) newSnapshot();
    let el;
    if (args.n != null) el = resolve(args.n, args.snap_local);
    else if (args.selector) { try { el = deepAll(String(args.selector))[0]; } catch (e) { throw new Err("bad_args", "invalid selector"); } if (!el) throw new Err("stale_ref", "nothing matches " + args.selector); }
    else throw new Err("bad_args", "element_info needs n or selector");
    const g = await geometry();
    const r = el.getBoundingClientRect();
    const role = A.roleOf(el);
    const st = A.statesOf(el, role, activeDeep());
    const top = r.top + g.oy, left = r.left + g.ox;
    const info = { local: refFor(el), tag: lower(el), role, name: cut(A.nameOf(el, { role, content: true }), 200) };
    const d = A.descriptionOf(el); if (d) info.description = cut(d, 200);
    if (st.state.length) info.state = st.state;
    if (st.level) info.level = st.level;
    const v = A.fieldValue(el, role); if (v !== undefined) info.value = v;
    if (A.isSecret(el)) info.secret = true;
    info.box = [Math.round(left), Math.round(top), Math.round(r.width), Math.round(r.height)];
    info.in_view = r.width > 0 && r.height > 0 && top + r.height > g.vis[1] && top < g.vis[3] && left + r.width > g.vis[0] && left < g.vis[2];
    info.rendered = A.rendered(el);
    if (info.in_view && info.rendered) {
      const rc = A.reachable(el, r, [g.vis[0] - g.ox, g.vis[1] - g.oy, g.vis[2] - g.ox, g.vis[3] - g.oy]);
      info.clickable = rc.ok;
      if (!rc.ok && rc.by) info.covered_by = { tag: lower(rc.by), name: cut(clean(A.nameOf(rc.by, { role: A.roleOf(rc.by), content: true })), 60) };
    }
    info.editable = !!(el.isContentEditable || /^(input|textarea)$/.test(lower(el)) && !el.readOnly && !el.disabled);
    const attrs = {};
    for (const a of ["id", "name", "type", "href", "src", "placeholder", "alt", "title", "for", "action", "target", "autocomplete", "maxlength", "pattern", "min", "max", "step", "data-testid", "data-test", "data-qa", "aria-controls", "aria-owns"]) {
      const val = attr(el, a);
      if (val !== null && val !== "") attrs[a] = cut(val, 160);
    }
    const cls = attr(el, "class"); if (cls) attrs.class = cut(cls, 100);
    if (A.isSecret(el)) delete attrs.value;
    info.attrs = attrs;
    const t = lower(el);
    if (t === "select") info.options = Array.from(el.options).slice(0, 60).map((o) => ({ text: cut(clean(o.text), 60), value: cut(o.value, 60), ...(o.selected ? { selected: true } : {}), ...(o.disabled ? { disabled: true } : {}) }));
    else if (t === "input" && attr(el, "list")) {
      const dl = el.getRootNode().getElementById && el.getRootNode().getElementById(attr(el, "list"));
      if (dl) info.options = Array.from(dl.options || []).slice(0, 40).map((o) => ({ text: cut(clean(o.label || o.text), 60), value: cut(o.value, 60) }));
    }
    if (el.form) {
      info.form = { name: cut(clean(A.nameOf(el.form, { role: "form" }) || attr(el.form, "name") || el.form.id), 40), method: (el.form.method || "get").toLowerCase() };
      try { info.form.action = new URL(el.form.getAttribute("action") || location.href, document.baseURI).pathname; } catch (e) { /* none */ }
    }
    const lm = landmarkOf(el); if (lm) info.landmark = lm;
    if (!A.isSecret(el) && !/^(input|textarea|select)$/.test(t)) info.text = cut(clean(el.innerText || el.textContent), 300);
    info.selector = cssPath(el);
    const tag = el.cloneNode(false);
    for (const a of Array.from(tag.attributes || [])) { if (/^on/i.test(a.name) || a.name === "value" || a.name === "style") tag.removeAttribute(a.name); }
    info.html = cut(tag.outerHTML, 300);
    info.snap = S.snap;
    return info;
  }

  // ---------------------------------------------------------------- entry points
  const OPS = { state, find, read_table: readTable, extract_text: extractText, element_info: elementInfo };
  async function run(op, args) {
    try {
      const f = OPS[op];
      if (!f) throw new Err("unsupported", "unknown snapshot op " + op);
      return await f(args || {});
    } catch (e) {
      return { __err: { code: e && e.code ? e.code : "internal", message: String((e && e.message) || e).slice(0, 300), hint: e && e.hint } };
    }
  }
  const snapshot = { v: 2, run, resolve, tracker: T, ops: Object.keys(OPS), current: () => S.snap, refFor, discover };
  NS.snapshot = snapshot;
  NS.resolve = NS.resolve || resolve;   // other parts may define their own; theirs wins
})();
