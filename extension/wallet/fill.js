// Fill broker, page side. Injected into a frame (isolated world) by the service worker.
//
//   prepare(role)  picks ONE field by its own attributes and reports the frame's real origin. No value yet.
//   commit(role, value, expect)  re-checks everything, writes with the native setter, reports only ok/reason.
//
// Rules: never document.activeElement by default; never hidden, tiny, clipped, off-screen, transparent or covered
// fields; never when the form posts off-origin; never read the value back; one pending fill at a time.
(function (root, factory) {
  // Injected again before every op: keep the instance that already holds this frame's state (pending fill, control ids).
  const ns = (root.NimbusWallet = root.NimbusWallet || {});
  const api = ns.fill || factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  ns.fill = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const NW = () => root.NimbusWallet || {};
  const attr = (el, n) => Element.prototype.getAttribute.call(el, n);
  const lc = (s) => String(s || "").toLowerCase();
  const PENDING_MS = 30000;

  // ---------------------------------------------------------------- classification
  const SKIP_TYPES = new Set(["hidden", "submit", "button", "checkbox", "radio", "file", "image", "reset", "range", "color", "date", "datetime-local", "time", "month", "week"]);
  const AC_ROLE = {
    "username": "username", "email": "username", "current-password": "password", "one-time-code": "totp",
    "cc-number": "cc-number", "cc-exp": "cc-exp", "cc-csc": "cc-csc", "cc-name": "cc-name",
    "street-address": "address-line1", "address-line1": "address-line1", "address-line2": "address-line2",
    "address-level2": "address-city", "address-level1": "address-state", "postal-code": "address-postal",
    "tel": "phone", "tel-national": "phone",
  };
  // tokens that describe the field's section or purpose but not its kind
  const AC_IGNORE = /^(section-.*|shipping|billing|home|work|mobile|fax|pager|on|off)$/;
  const NEVER = /search|coupon|promo|voucher|gift|referral|captcha|comment|message|note/;

  function acKind(el) {
    const toks = lc(attr(el, "autocomplete")).split(/\s+/).filter((t) => t && !AC_IGNORE.test(t));
    return toks.length ? toks[toks.length - 1] : "";
  }
  function hintOf(el) {
    return lc([attr(el, "name"), el.id, attr(el, "placeholder"), attr(el, "aria-label"), attr(el, "data-testid")].filter(Boolean).join(" ")).replace(/[\[\]]/g, " ");
  }
  // -> {role, explicit} or null
  function classify(el) {
    if (!el || el.nodeType !== 1) return null;
    const tag = el.tagName.toLowerCase();
    if (tag !== "input" && tag !== "textarea" && tag !== "select") return null;
    const type = tag === "input" ? lc(attr(el, "type") || "text") : tag;
    if (SKIP_TYPES.has(type)) return null;
    const kind = acKind(el);
    if (kind === "new-password") return null;                       // sign-up forms are never filled
    if (AC_ROLE[kind]) {
      if (tag === "select" && !/^address-level|postal/.test(kind) && kind !== "cc-exp") return null;
      return { role: AC_ROLE[kind], explicit: true };
    }
    if (tag === "select") {
      const h = hintOf(el);
      if (/(?<![a-z0-9])state(?![a-z0-9])|province/.test(h)) return { role: "address-state", explicit: false };
      return null;
    }
    if (type === "password") return { role: "password", explicit: false };
    const h = hintOf(el);
    if (NEVER.test(h)) return null;
    const mk = (role) => ({ role, explicit: false });
    if (/name[\s_.-]*on[\s_.-]*card|card[\s_.-]*holder|cardholder/.test(h)) return mk("cc-name");
    if (/cvv|cvc|(?<![a-z0-9])csc(?![a-z0-9])|security[\s_.-]*code/.test(h)) return mk("cc-csc");
    if (/card[\s_.-]*(number|no\b|num\b)|cardnumber|(?<![a-z0-9])ccnum|cc[\s_.-]?number/.test(h)) return mk("cc-number");
    if (/(?<![a-z0-9])exp(iry|iration)?(?![a-z0-9])|valid[\s_.-]*(thru|till|through)|mm[\s_.-]*\/?[\s_.-]*yy/.test(h) && !/experience/.test(h)) return mk("cc-exp");
    if (/(?<![a-z0-9])upi(?![a-z0-9])|(?<![a-z0-9])vpa(?![a-z0-9])|virtual[\s_.-]*payment/.test(h)) return mk("upi-id");
    if (/(?<![a-z0-9])otp(?![a-z0-9])|one[\s_.-]*time|verification[\s_.-]*code|(?<![a-z0-9])2fa(?![a-z0-9])|totp|authenticator/.test(h)) return mk("totp");
    if (/pin[\s_.-]*code|postal|(?<![a-z0-9])zip(?![a-z0-9])/.test(h)) return mk("address-postal");
    if (/address[\s_.-]*(line)?[\s_.-]*(2|two)\b|landmark|locality/.test(h)) return mk("address-line2");
    if (/address[\s_.-]*(line)?[\s_.-]*(1|one)?\b|(?<![a-z0-9])addr(?![a-z0-9])|street|flat[\s_.-]*(no|number)?|house/.test(h)) return mk("address-line1");
    if (/(?<![a-z0-9])city(?![a-z0-9])|(?<![a-z0-9])town(?![a-z0-9])/.test(h)) return mk("address-city");
    if (/(?<![a-z0-9])state(?![a-z0-9])|province/.test(h)) return mk("address-state");
    if (type === "tel" || /mobile|phone|contact[\s_.-]*number/.test(h)) return mk("phone");
    if (type === "email" || /user[\s_.-]*(name|id)?|(?<![a-z0-9])login(?![a-z0-9])|e[\s_.-]?mail/.test(h)) return mk("username");
    return null;
  }

  // ---------------------------------------------------------------- visibility
  const parentOf = (n) => n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
  const inSummary = (el, details) => { for (let n = el; n && n !== details; n = n.parentElement) { if (n.tagName === "SUMMARY" && n.parentElement === details) return true; } return false; };
  // null when the field is really there and usable, else a reason code
  function hiddenReason(el) {
    if (!el.isConnected) return "detached";
    if (attr(el, "type") === "hidden") return "type_hidden";
    if (el.disabled || el.readOnly) return "disabled";
    let opacity = 1;
    for (let n = el; n; n = parentOf(n)) {
      if (n.hasAttribute && (n.hasAttribute("hidden") || n.hasAttribute("inert"))) return "hidden_attr";
      if (n.getAttribute && lc(attr(n, "aria-hidden")) === "true") return "aria_hidden";
      const cs = getComputedStyle(n);
      if (cs.display === "none") return "display_none";
      if (cs.visibility === "hidden" || cs.visibility === "collapse") return "visibility_hidden";
      if (cs.contentVisibility === "hidden") return "content_hidden";
      opacity *= parseFloat(cs.opacity);
      const fo = /opacity\(\s*([\d.]+)(%?)\s*\)/.exec(cs.filter || "");        // filter:opacity(0) hides it as well as opacity:0
      if (fo) opacity *= parseFloat(fo[1]) / (fo[2] ? 100 : 1);
      if (/brightness\(\s*0*\.?0*\s*\)/.test(cs.filter || "")) return "transparent";
      if (opacity < 0.1) return "transparent";
      if (n.tagName === "DETAILS" && !n.open && !inSummary(el, n)) return "details_closed";
      if (n === el && /rect\(\s*0(px)?[ ,]+0(px)?[ ,]+0(px)?[ ,]+0(px)?\s*\)|inset\(\s*(50|100)%/.test(cs.clip + " " + cs.clipPath)) return "clipped";
    }
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return "tiny";
    const de = document.documentElement, sx = root.scrollX || 0, sy = root.scrollY || 0;
    if (r.right + sx <= 0 || r.bottom + sy <= 0 || r.left + sx >= Math.max(de.scrollWidth, root.innerWidth) || r.top + sy >= Math.max(de.scrollHeight, root.innerHeight)) return "offscreen";
    for (let p = parentOf(el); p && p !== document.documentElement; p = parentOf(p)) {   // an overflow ancestor can crop it away
      const cs = getComputedStyle(p);
      if (cs.overflow !== "visible" || cs.overflowX !== "visible" || cs.overflowY !== "visible") {
        const b = p.getBoundingClientRect();
        const w = Math.min(r.right, b.right) - Math.max(r.left, b.left), h = Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top);
        if (w < r.width * 0.5 || h < r.height * 0.5) return "clipped";
      }
    }
    return null;
  }

  // Is something else drawn on top of the field's centre?
  function obscured(el) {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > root.innerWidth || y > root.innerHeight) return false;
    const rootNode = el.getRootNode && el.getRootNode();
    const hit = (rootNode && rootNode.elementFromPoint ? rootNode : document).elementFromPoint(x, y);
    if (!hit || hit === el || el.contains(hit)) return false;
    const labels = el.labels ? Array.from(el.labels) : [];
    return !labels.some((l) => l === hit || l.contains(hit));
  }

  // ---------------------------------------------------------------- form destination
  const FORM_GETTERS = {
    input: Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "form").get,
    select: Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "form").get,
    textarea: Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "form").get,
  };
  const formOf = (el) => { try { return FORM_GETTERS[el.tagName.toLowerCase()].call(el); } catch (e) { return null; } };
  function destinationOk(rawAction, here) {
    if (rawAction === null || rawAction === undefined || String(rawAction).trim() === "") return true;   // posts to the page itself
    const s = String(rawAction).trim();
    if (/^javascript:/i.test(s)) return true;                                                           // no network by itself
    let u;
    try { u = new URL(s, document.baseURI); } catch (e) { return false; }
    return (u.protocol === "https:" || u.protocol === "http:") && u.origin === here;
  }
  // null when the form posts only to this origin (or there is no form), else a reason code
  function formReason(el) {
    const form = formOf(el);
    if (!form) return null;
    const here = location.origin;
    if (!destinationOk(attr(form, "action"), here)) return "form_action_off_origin";
    for (const b of form.querySelectorAll("[formaction]")) { if (!destinationOk(attr(b, "formaction"), here)) return "formaction_off_origin"; }
    const base = document.querySelector("base[href]");
    if (base && new URL(attr(base, "href"), location.href).origin !== here) return "base_off_origin";
    return null;
  }

  // ---------------------------------------------------------------- candidates
  function allFields(rootNode, out, depth) {
    out = out || [];
    for (const el of rootNode.querySelectorAll("input, textarea, select")) out.push(el);
    if (depth > 4) return out;
    const walker = document.createTreeWalker(rootNode, NodeFilter.SHOW_ELEMENT);
    for (let n = walker.nextNode(), i = 0; n && i < 20000; n = walker.nextNode(), i++) { if (n.shadowRoot) allFields(n.shadowRoot, out, (depth || 0) + 1); }
    return out;
  }

  function scan(role) {
    const eligible = [], rejected = [];
    for (const el of allFields(document, [], 0)) {
      const c = classify(el);
      if (!c || (role && c.role !== role)) continue;
      const why = hiddenReason(el) || formReason(el);
      (why ? rejected : eligible).push(why ? { el, role: c.role, why } : { el, role: c.role, explicit: c.explicit });
    }
    return { eligible, rejected };
  }

  function pick(role, opts) {
    let { eligible, rejected } = scan(role);
    for (const c of eligible.slice()) {                                    // covered fields are only found out after layout
      try { c.el.scrollIntoView({ block: "center", inline: "center" }); } catch (e) { /* no layout */ }
      if (obscured(c.el)) { rejected.push({ el: c.el, role, why: "obscured" }); eligible.splice(eligible.indexOf(c), 1); }
    }
    if (eligible.some((c) => c.explicit)) eligible = eligible.filter((c) => c.explicit);
    if (eligible.length > 1 && role === "username") {                         // the one right before a visible password field
      const pw = scan("password").eligible.map((c) => formOf(c.el)).filter(Boolean);
      const near = eligible.filter((c) => pw.includes(formOf(c.el)));
      if (near.length === 1) eligible = near;
    }
    if (eligible.length > 1 && opts && opts.allowActiveElement) {
      const a = eligible.filter((c) => c.el === document.activeElement);
      if (a.length === 1) eligible = a;
    }
    if (eligible.length === 1) return { el: eligible[0].el, rejected: rejected.length };
    if (eligible.length > 1) return { error: "ambiguous", candidates: eligible.length, rejected: rejected.length };
    return { error: rejected.length ? "blocked:" + rejected[0].why : "no_field", candidates: 0, rejected: rejected.length };
  }

  // ---------------------------------------------------------------- state, banner
  const state = { pending: null, timer: null, until: 0 };
  function fillActive() { return Date.now() < state.until || !!state.pending; }

  function banner(text, ms, el) {
    try {
      const host = document.createElement("div");
      host.style.cssText = "all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none;";
      const sr = host.attachShadow({ mode: "closed" });
      const bar = document.createElement("div");
      bar.textContent = text;
      bar.style.cssText = "position:fixed;top:0;left:0;right:0;padding:6px 12px;font:600 13px system-ui,sans-serif;color:#fff;background:#1b1b1f;border-bottom:2px solid #7c5cff;text-align:center;";
      sr.appendChild(bar);
      if (el) {   // veil: the field is covered while it is written
        const r = el.getBoundingClientRect(), v = document.createElement("div");
        v.textContent = "••••••";
        v.style.cssText = `position:fixed;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px;background:#1b1b1f;color:#fff;font:14px monospace;display:flex;align-items:center;padding-left:8px;box-sizing:border-box;border-radius:3px;`;
        sr.appendChild(v);
      }
      document.documentElement.appendChild(host);
      setTimeout(() => host.remove(), ms || 1500);
    } catch (e) { /* the banner is a courtesy; the fill rules do not depend on it */ }
  }

  // ---------------------------------------------------------------- the two steps
  function localOriginRefusal() {
    const o = root.location.origin;
    if (!o || o === "null" || root.origin !== o) return "opaque_origin";   // window.origin is "null" in a sandboxed frame even though location says otherwise
    if (root.location.protocol !== "https:") return "not_https";
    const origin = NW().origin;
    return (origin && origin.strictRefusal(o)) || null;
  }

  function cancel() { state.pending = null; clearTimeout(state.timer); state.until = 0; }

  function prepare(role, opts) {
    cancel();
    const bad = localOriginRefusal();
    if (bad) return { ok: false, reason: bad, origin: location.origin };
    const p = pick(role, opts);
    if (p.error) return { ok: false, reason: p.error, origin: location.origin, candidates: p.candidates, rejected: p.rejected };
    state.pending = { el: p.el, role, origin: location.origin, href: location.href, at: Date.now() };
    state.timer = setTimeout(cancel, PENDING_MS);
    let ancestors = [];
    try { ancestors = Array.from(location.ancestorOrigins || []); } catch (e) { /* not available */ }
    const mask = NW().mask;
    return { ok: true, role, origin: location.origin, frame_url: location.href, is_top: root.top === root, ancestor_origins: ancestors,
             field: mask ? mask.describe(p.el) : {} };
  }

  function probe(role) {
    const bad = localOriginRefusal();
    const s = scan(role);
    return { origin: location.origin, is_top: root.top === root, refused: bad, candidates: s.eligible.length, rejected: s.rejected.length };
  }

  const PROTO = { input: HTMLInputElement.prototype, textarea: HTMLTextAreaElement.prototype, select: HTMLSelectElement.prototype };
  function write(el, value) {
    const tag = el.tagName.toLowerCase();
    const set = Object.getOwnPropertyDescriptor(PROTO[tag], "value").set;      // the browser's setter, not anything the page put on the element
    if (tag === "select") {
      const want = lc(value).trim();
      const opt = Array.from(el.options).find((o) => lc(o.value).trim() === want || lc(o.text).trim() === want);
      if (!opt) return false;
      set.call(el, opt.value);
    } else {
      set.call(el, value);
    }
    el.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, inputType: "insertReplacementText" }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  // expect: {origin, frame_url} as authorised by the wallet service for this very frame.
  function commit(role, value, expect) {
    const p = state.pending;
    cancel();
    state.until = Date.now() + 1600;
    const out = (ok, reason) => { value = null; return ok ? { ok: true, role, origin: location.origin } : { ok: false, reason }; };
    if (!p || p.role !== role) return out(false, "nothing_prepared");
    if (typeof value !== "string" || !value || value.length > 512) return out(false, "bad_value");
    if (!expect || expect.origin !== p.origin || location.origin !== p.origin) return out(false, "origin_changed");
    const el = p.el;
    const c = classify(el);
    if (!c || c.role !== role) return out(false, "field_changed");
    const why = hiddenReason(el) || formReason(el) || localOriginRefusal() || (obscured(el) && "obscured");
    if (why) return out(false, why);
    const m = NW().mask;
    banner("Nimbus is filling a saved " + role.replace(/-/g, " ") + ". Do not type.", 1500, el);
    if (m) m.markFilled(el);                                                  // tag first: it is masked even if the write fails halfway
    let wrote = false;
    try { wrote = write(el, value); } catch (e) { return out(false, "write_failed"); }
    if (!wrote) return out(false, "no_matching_option");
    if (location.origin !== p.origin || !el.isConnected) return out(false, "post_check_failed");   // never reads the field back
    return out(true);
  }

  return { classify, hiddenReason, formReason, obscured, scan, prepare, probe, commit, cancel, fillActive, banner };
});
