// Nimbus page actions: shared helpers. Classic script (no import/export), injected by ops/act.js together with
// pointer.js, keys.js, form.js, wait.js and index.js, in that order. Everything hangs off globalThis.__nimbus.actions.
// Safe to inject twice: members are simply replaced, in-flight state survives.
(function () {
  "use strict";
  const G = globalThis;
  const NS = (G.__nimbus = G.__nimbus || {});
  const A = (NS.actions = NS.actions || {});
  A.version = 2;
  A.state = A.state || { abortGen: 0, inflight: 0 };
  A.guards = A.guards || [];   // extra guards other parts may push: (action, el, desc) => null | {code, message, hint}

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const now = () => (G.performance ? performance.now() : Date.now());

  class ActErr extends Error {
    constructor(code, message, hint, extra) {
      super(message);
      this.code = code; this.hint = hint || ""; this.extra = extra || null;
      this.retryable = code === "blocked_by_overlay" || code === "timeout" || code === "not_visible" || code === "stale_ref";
    }
  }
  const fail = (code, message, hint, extra) => { throw new ActErr(code, message, hint, extra); };

  const KNOWN = /^(restricted_page|no_tab|stale_ref|stale_snapshot|not_visible|blocked_by_overlay|frame_gone|timeout|blocked_by_policy|needs_confirm|site_readonly|stopped|bad_args|unsupported)$/;
  function toError(e) {
    if (!(e instanceof ActErr) && e && KNOWN.test(String(e.code))) e = new ActErr(e.code, e.message, e.hint);   // errors thrown by the snapshot resolver
    if (e instanceof ActErr) {
      const o = { code: e.code, message: e.message, hint: e.hint, retryable: e.retryable };
      if (e.extra) o.detail = e.extra;
      return o;
    }
    return { code: "internal", message: String((e && e.message) || e), hint: "", retryable: false };
  }

  // ---- composed tree helpers (shadow DOM, slots, same-origin iframes)
  function parentComposed(n) {
    if (!n) return null;
    if (n.assignedSlot) return n.assignedSlot;
    if (n.parentElement) return n.parentElement;
    const r = n.getRootNode && n.getRootNode();
    return r && r.host ? r.host : null;
  }
  function inComposed(ancestor, node) {   // is `node` inside `ancestor` once shadow roots are crossed
    for (let n = node; n; n = parentComposed(n)) if (n === ancestor) return true;
    return false;
  }
  function docOf(el) { return (el && el.ownerDocument) || document; }
  function winOf(el) { return docOf(el).defaultView || G; }
  function deepActive(doc) {
    let a = (doc || document).activeElement;
    while (a) {
      if (a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
      else if (a.tagName === "IFRAME") { try { const d = a.contentDocument; if (d && d.activeElement && d.activeElement !== d.body) { a = d.activeElement; continue; } } catch (e) { /* cross-origin */ } break; }
      else break;
    }
    return a;
  }

  // querySelectorAll that also looks inside open shadow roots and same-origin iframes. `limit` stops early.
  function deepQueryAll(selector, opts) {
    const o = opts || {};
    const out = [];
    const seenRoots = new Set();
    const visit = (root) => {
      if (!root || seenRoots.has(root)) return;
      seenRoots.add(root);
      let found;
      try { found = root.querySelectorAll(selector); }
      catch (e) { fail("bad_args", "invalid selector: " + selector, "Use a valid CSS selector."); }
      for (const el of found) out.push(el);
      if (o.limit && out.length >= o.limit) return;
      const all = root.querySelectorAll("*");
      for (const el of all) {
        if (el.shadowRoot) visit(el.shadowRoot);
        else if (o.frames !== false && (el.tagName === "IFRAME" || el.tagName === "FRAME")) {
          try { if (el.contentDocument) visit(el.contentDocument); } catch (e) { /* cross-origin */ }
        }
        if (o.limit && out.length >= o.limit) return;
      }
    };
    visit(o.root || document);
    return out;
  }

  // ---- naming / roles (small on purpose; the snapshot part owns the full accessibility tree)
  const IMPLICIT = { a: "link", button: "button", select: "combobox", textarea: "textbox", summary: "button", option: "option", img: "img" };
  const INPUT_ROLE = { checkbox: "checkbox", radio: "radio", button: "button", submit: "button", reset: "button", image: "button", range: "slider", search: "searchbox", number: "spinbutton" };
  function roleOf(el) {
    const r = el.getAttribute && el.getAttribute("role");
    if (r) return r.split(/\s+/)[0];
    const t = el.tagName.toLowerCase();
    if (t === "input") return INPUT_ROLE[(el.type || "text").toLowerCase()] || "textbox";
    if (t === "a" && !el.hasAttribute("href")) return "generic";
    return IMPLICIT[t] || (el.isContentEditable ? "textbox" : "generic");
  }
  const clean = (s) => String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  function nameOf(el) {
    const g = (a) => el.getAttribute && el.getAttribute(a);
    let n = clean(g("aria-label"));
    if (n) return n;
    const lb = g("aria-labelledby");
    if (lb) {
      const doc = docOf(el);
      n = clean(lb.split(/\s+/).map((id) => { const x = doc.getElementById(id); return x ? x.textContent : ""; }).join(" "));
      if (n) return n;
    }
    if (el.labels && el.labels.length) { n = clean(Array.from(el.labels).map((l) => l.textContent).join(" ")); if (n) return n; }
    const t = el.tagName.toLowerCase();
    if (t === "input" && /^(button|submit|reset)$/i.test(el.type)) { n = clean(el.value); if (n) return n; }
    n = clean(g("alt")) || clean(g("title"));
    if (n && (t === "img" || t === "input" || !clean(el.textContent))) return n;
    n = clean(el.innerText != null ? el.innerText : el.textContent);
    if (n) return n.slice(0, 120);
    return clean(g("placeholder")) || clean(g("title")) || clean(el.value && typeof el.value === "string" ? el.value : "");
  }
  function describe(el) {
    if (!el) return null;
    const d = { tag: el.tagName.toLowerCase(), role: roleOf(el), name: nameOf(el).slice(0, 80) };
    if (el.id) d.id = String(el.id).slice(0, 40);
    return d;
  }

  // ---- visibility
  function rectOf(el) {
    const rs = el.getClientRects ? el.getClientRects() : [];
    for (const r of rs) if (r.width > 0 && r.height > 0) return r;
    return el.getBoundingClientRect();
  }
  function hiddenReason(el) {
    if (!el.isConnected) return "detached";
    const win = winOf(el);
    for (let n = el; n; n = parentComposed(n)) {
      const cs = win.getComputedStyle(n);
      if (cs.display === "none") return "display:none";
      if (n === el && cs.visibility === "hidden") return "visibility:hidden";
      if (n === el && cs.visibility === "collapse") return "visibility:collapse";
      if (n.hasAttribute && n.hasAttribute("inert")) return "inert";
    }
    if (el.checkVisibility) { try { if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return "not rendered"; } catch (e) { /* older */ } }
    const r = rectOf(el);
    if (r.width < 1 || r.height < 1) return "zero size";
    return null;
  }
  const isVisible = (el) => !hiddenReason(el);
  function inViewport(el) {
    const r = rectOf(el), w = winOf(el);
    return r.bottom > 0 && r.right > 0 && r.top < w.innerHeight && r.left < w.innerWidth;
  }

  // ---- waiting
  function aborted(gen) { return A.state.abortGen !== gen; }
  // poll `check` (returns a truthy value when done) on DOM mutations and every `every` ms, until `ms` is up
  function until(check, ms, every) {
    const gen = A.state.abortGen;
    return new Promise((resolve) => {
      let obs = null, tick = null, timer = null, done = false;
      const finish = (v) => { if (done) return; done = true; if (obs) obs.disconnect(); clearInterval(tick); clearTimeout(timer); resolve(v); };
      const run = () => {
        if (aborted(gen)) return finish(null);
        let v = null;
        try { v = check(); } catch (e) { if (e instanceof ActErr) { done = true; if (obs) obs.disconnect(); clearInterval(tick); clearTimeout(timer); return resolve({ __err: e }); } }
        if (v) finish(v);
      };
      run();
      if (done) return;
      if (G.MutationObserver) { obs = new MutationObserver(run); obs.observe(document.documentElement, { subtree: true, childList: true, attributes: true }); }
      tick = setInterval(run, every || 150);
      timer = setTimeout(() => finish(null), Math.max(0, ms));
    });
  }

  // ---- finding the element an action is aimed at
  const CLICKABLE = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],[role=option],[role=switch],[role=combobox],[role=textbox],[role=searchbox],[onclick],[tabindex],[contenteditable=""],[contenteditable=true],label';
  const lc = (s) => String(s || "").toLowerCase();

  function lookupRef(n, snap) {
    const S = NS.snapshot;
    if (S && typeof S.resolve === "function") {
      let r = null;
      try { r = S.resolve(n, snap); }
      catch (e) { if (e && e.code === "stale_snapshot") fail("stale_snapshot", e.message, e.hint || "Read the page again and retry with the new snap."); r = null; }
      if (r && r.error) { const e = r.error; fail(e.code || "stale_ref", e.message || ("element " + n + " is gone"), e.hint || "Read the page again."); }
      if (r && r.nodeType === 1) return r;
      if (r && r.el && r.el.nodeType === 1) return r.el;
    }
    const hits = deepQueryAll('[data-ffn="' + String(n).replace(/"/g, "") + '"]', { limit: 1 });   // protocol v1 marks
    return hits[0] || null;
  }

  function matchText(el, text, exact) {
    const t = lc(clean(text));
    const cand = [lc(nameOf(el)), lc(clean(el.innerText != null ? el.innerText : el.textContent)), lc(clean(el.value))];
    return cand.some((c) => c && (exact ? c === t : c.includes(t)));
  }

  function byRoleName(role, name, text, exact) {
    const all = deepQueryAll(role ? "*" : CLICKABLE);
    const hits = [];
    for (const el of all) {
      if (role && roleOf(el) !== role) continue;
      if (name && !matchText(el, name, exact)) continue;
      if (text && !matchText(el, text, exact)) continue;
      if (!isVisible(el)) continue;
      hits.push(el);
    }
    // prefer the innermost match: an exact name beats a container that merely includes it
    return hits.filter((el) => !hits.some((o) => o !== el && el.contains(o)));
  }

  // spec: {n, snap, selector, nth, text, role, name, hint:{role,name}, exact, visible}
  function findAll(spec) {
    const s = spec;
    if (s.selector) {
      let els = deepQueryAll(s.selector);
      if (s.text) els = els.filter((e) => matchText(e, s.text, s.exact));
      if (s.visible !== false) els = els.filter(isVisible);
      return els;
    }
    if (s.n != null && s.n !== "") {
      let el = null, refErr = null;
      try { el = lookupRef(s.n, s.snap); } catch (e) { refErr = e; }
      if (el && el.isConnected) return [el];
      const h = s.hint || {};
      const fb = (h.role || h.name) ? byRoleName(h.role, h.name, "", true) : [];
      if (fb.length) return fb;
      if (refErr && refErr.code !== "stale_ref") throw refErr;
      return [];
    }
    if (s.role || s.name || s.text) return byRoleName(s.role, s.name, s.text, s.exact);
    return null;   // nothing named
  }

  function specFrom(a, p) {
    p = p || "";
    return {
      n: a[p + "n"], snap: a.snap, selector: a[p + "selector"], nth: a[p + "nth"], text: a[p + "text"], role: a[p + "role"],
      name: a[p + "name"], hint: a[p + "hint"], exact: a.exact, visible: a.visible,
    };
  }

  // Resolve one element. `wait` ms to let a late page fill in (selectors, text), 0 to answer at once.
  async function resolve(spec, wait, what) {
    const attempt = () => {
      const els = findAll(spec);
      if (els === null) return null;
      if (!els.length) return false;
      let i = spec.nth == null ? 1 : Number(spec.nth);
      if (!Number.isFinite(i) || i === 0) i = 1;
      const el = i < 0 ? els[els.length + i] : els[i - 1];
      return el ? { el, count: els.length } : false;
    };
    let r = attempt();
    if (r === null) fail("bad_args", "no target given for " + (what || "action"), "Pass n (from the page state), selector, or role/name/text.");
    if (!r && wait > 0) r = await until(() => attempt() || null, wait, 120);
    if (r && r.__err) throw r.__err;
    if (!r) {
      if (spec.n != null && !spec.selector) fail("stale_ref", "element " + spec.n + " is gone or changed", "Read the page again and use the new number.", { n: spec.n });
      const tried = spec.selector || [spec.role, spec.name, spec.text].filter(Boolean).join(" ");
      const total = spec.selector ? deepQueryAll(spec.selector, { limit: 200 }).length : 0;
      if (total && spec.nth && Math.abs(spec.nth) > total) fail("bad_args", "only " + total + " match(es) for " + tried + ", asked for number " + spec.nth, "Use nth between 1 and " + total + ".");
      if (total && spec.visible !== false) fail("not_visible", total + " match(es) for " + tried + " but none is visible", "Scroll or open the part of the page that holds it.", { matches: total });
      fail("stale_ref", "nothing matches " + tried, "Read the page again, or try a different selector or the visible text.");
    }
    return r;
  }

  // ---- getting an element ready to receive a pointer
  function deepFromPoint(doc, x, y) {
    let e = doc.elementFromPoint(x, y);
    while (e && e.shadowRoot) {
      const inner = e.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === e) break;
      e = inner;
    }
    return e;
  }
  function pointsFor(el) {
    const r = rectOf(el);
    const fx = [0.5, 0.25, 0.75, 0.5, 0.5, 0.15, 0.85], fy = [0.5, 0.5, 0.5, 0.25, 0.75, 0.15, 0.85];
    const w = winOf(el);
    const pts = [];
    for (let i = 0; i < fx.length; i++) {
      const x = Math.round(r.left + r.width * fx[i]), y = Math.round(r.top + r.height * fy[i]);
      if (x >= 0 && y >= 0 && x < w.innerWidth && y < w.innerHeight) pts.push([x, y]);
    }
    return pts;
  }
  function hitOk(el, hit) {
    if (!hit) return false;
    if (hit === el || inComposed(el, hit)) return true;
    if (inComposed(hit, el)) { const t = hit.tagName; return t !== "HTML" && t !== "BODY"; }
    const lab = hit.closest && hit.closest("label");
    return !!(lab && lab.control && (lab.control === el || inComposed(el, lab.control)));
  }
  function blockerHint(hit) {
    const m = hit.closest && hit.closest('[role=dialog],[role=alertdialog],[aria-modal=true],dialog');
    const d = describe(hit);
    const txt = lc(clean(hit.textContent)).slice(0, 200);
    if (m || /cookie|consent|accept all|privacy/.test(txt)) return "A dialog or banner (" + (d.name || d.tag) + ") covers it. Close or accept it first, then retry.";
    return "Something else (" + (d.name || d.tag) + ") sits on top of it. Close it, scroll, or retry with force.";
  }

  // Scroll el into view, make sure it can receive a click, return {point, hit}. throws not_visible / blocked_by_overlay.
  async function ready(el, a, what) {
    if (what === "click" || what === "drag") guard(what, el);   // policy guards (wallet: no pay control by number)
    const why = hiddenReason(el);
    if (why) fail("not_visible", "the target is not visible (" + why + ")", "Scroll to it, open the menu or tab that holds it, or pick another element.", { reason: why });
    const places = ["center", "end", "start", "nearest"];
    let blocker = null;
    for (const block of places) {
      try { el.scrollIntoView({ block, inline: "nearest", behavior: "instant" }); } catch (e) { try { el.scrollIntoView(); } catch (e2) { /* none */ } }
      const pts = pointsFor(el);
      const doc = docOf(el);
      if (!pts.length) continue;
      if (a && a.force) {
        // force skips the covered-by check, but never onto Nimbus's own banner or confirm card
        const free = pts.find((p) => !isOwnUi(deepFromPoint(doc, p[0], p[1])));
        if (!free) fail("blocked_by_overlay", "the only clickable points are under Nimbus's own banner", "Scroll the element away from the top of the window, or ask the user to click it.");
        return { point: free, hit: null };
      }
      for (const p of pts) {
        const hit = deepFromPoint(doc, p[0], p[1]);
        if (hitOk(el, hit)) return { point: p, hit };
        if (!blocker && hit) blocker = hit;
      }
      if (what === "hover") break;
    }
    if (!pointsFor(el).length) fail("not_visible", "the target is outside the visible part of the page", "Scroll it into view first.");
    if (blocker) fail("blocked_by_overlay", "the target is covered by " + (describe(blocker).name || describe(blocker).tag), blockerHint(blocker), { blocker: describe(blocker) });
    fail("not_visible", "the target cannot be reached", "Scroll or pick another element.");
  }

  // ---- policy guards (password and card fields are never typed into)
  const SENSITIVE_AC = /^(current-password|new-password|one-time-code|cc-number|cc-csc|cc-exp|cc-exp-month|cc-exp-year|cc-name|cc-type)$/;
  function sensitiveField(el) {
    if (!el || el.tagName !== "INPUT" && el.tagName !== "TEXTAREA") return null;
    const type = lc(el.type);
    if (type === "password") return "a password field";
    const ac = lc(el.getAttribute("autocomplete") || "").split(/\s+/).pop();
    if (SENSITIVE_AC.test(ac)) return "a " + (ac.startsWith("cc-") ? "payment card" : "credential") + " field";
    return null;
  }
  // Nimbus's own confirmation UI (the controlling banner with Allow / Not now, the fill-form card). Nimbus must never
  // press a button there: a trusted click or key sent by the debugger would count as the user's answer.
  const OWN_UI = /^(?:nimbus-hands-indicator)$/i;
  function isOwnUi(el) {
    if (!el || el.nodeType !== 1) return false;
    return OWN_UI.test(el.localName || "") || el.id === "__nimbus_confirm_host";
  }
  function guard(action, el) {
    if (isOwnUi(el)) fail("blocked_by_policy", "Nimbus does not press its own Allow and Stop buttons", "Only the user answers a confirmation. Ask them to click it.", { guard: "own_ui" });
    const what = (action === "type" || action === "key") ? sensitiveField(el) : null;
    if (what) fail("blocked_by_policy", "Nimbus does not type into " + what, "Ask the user to fill it in themselves.", { guard: "sensitive_field" });
    for (const g of A.guards) {
      let r = null;
      try { r = g(action, el, describe(el)); } catch (e) { r = null; }
      if (r && r.code) fail(r.code, r.message || "blocked", r.hint || "", { guard: "custom" });
    }
  }

  // one frame later, so layout and handlers have run
  const frame = () => new Promise((r) => { let d = false; const f = () => { if (!d) { d = true; r(); } }; if (G.requestAnimationFrame) requestAnimationFrame(() => requestAnimationFrame(f)); setTimeout(f, 60); });

  Object.assign(A, {
    sleep, now, ActErr, fail, toError, parentComposed, inComposed, docOf, winOf, deepActive, deepQueryAll,
    roleOf, nameOf, describe, rectOf, hiddenReason, isVisible, inViewport, until, aborted, CLICKABLE,
    resolve, specFrom, findAll, deepFromPoint, ready, guard, isOwnUi, sensitiveField, frame, clean, lc, matchText,
  });
})();
