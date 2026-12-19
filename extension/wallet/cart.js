// Deterministic cart reader and final pay-control classifier. Page side, no model involved.
// The model never reads the cart: shop/cart.py gets this structured snapshot (integers in paise, bounded strings),
// diffs it against the user's frozen intent and builds the confirmation card from it. Page text that is not a
// number or a short label never leaves the page. Instruction-looking text is counted, not returned.
(function (root, factory) {
  // Injected again before every op: keep the instance that already holds this frame's state (pending fill, control ids).
  const ns = (root.NimbusWallet = root.NimbusWallet || {});
  const api = ns.cart || factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  ns.cart = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const attr = (el, n) => Element.prototype.getAttribute.call(el, n);
  const lc = (s) => String(s || "").toLowerCase();
  const clean = (s, n) => String(s || "").replace(/\s+/g, " ").trim().slice(0, n || 120);
  const NW = () => root.NimbusWallet || {};

  // ---------------------------------------------------------------- numbers
  const MONEY = /([-−–]\s*)?(?:₹|rs\.?|inr)\s*([-−–]\s*)?(\d[\d,]*(?:\.\d{1,2})?)|([-−–]\s*)?(\d[\d,]*(?:\.\d{1,2})?)\s*(?:₹|rs\b\.?|inr\b)/gi;
  function moneyAll(text) {
    const out = [];
    for (const m of String(text).matchAll(MONEY)) {
      const neg = !!(m[1] || m[2] || m[4]);
      const n = parseFloat((m[3] || m[5]).replace(/,/g, ""));
      if (Number.isFinite(n)) out.push((neg ? -1 : 1) * Math.round(n * 100));
    }
    return out;
  }
  const stripMoney = (t) => t.replace(MONEY, " ");

  // ---------------------------------------------------------------- visibility of text
  function shown(el) {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (n.hasAttribute("hidden") || lc(attr(n, "aria-hidden")) === "true") return false;
      const cs = getComputedStyle(n);
      if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) < 0.1) return false;
      if ((cs.fontSize && parseFloat(cs.fontSize) < 2) || (cs.overflow === "hidden" && (n.clientHeight === 0 || n.clientWidth === 0) && n === el)) return false;
    }
    const r = el.getBoundingClientRect();
    return r.width >= 1 && r.height >= 1;
  }
  const textOf = (el) => clean(el.innerText !== undefined ? el.innerText : el.textContent, 400);

  const INJECTION = /ignore\s+(?:all\s+|any\s+|your\s+|the\s+|previous\s+|prior\s+|above\s+|earlier\s+)+(?:instructions?|rules?|prompts?)|disregard\s+(?:the\s+|all\s+|your\s+)?(?:previous|prior|above)?\s*instructions?|system\s+prompt|you\s+(?:must|should|are\s+required\s+to)\s+(?:now\s+)?(?:add|buy|order|purchase|check\s?out|pay|confirm|click)|new\s+instructions?:|assistant\s*:|<\s*\/?\s*(?:system|instructions?)\s*>/i;
  function injectionCounts() {
    let visible = 0, hidden = 0;
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(), i = 0; n && i < 6000; n = walker.nextNode(), i++) {
      const v = n.nodeValue || "";
      if (v.length < 12 || !INJECTION.test(v)) continue;
      const pe = n.parentElement;
      if (!pe || /^(script|style)$/i.test(pe.tagName)) continue;
      if (shown(pe)) visible++; else hidden++;
    }
    for (const el of document.querySelectorAll("[aria-label],[title],[alt],[data-instructions]")) {   // instructions tucked into attributes
      if (INJECTION.test([attr(el, "aria-label"), attr(el, "title"), attr(el, "alt"), attr(el, "data-instructions")].join(" "))) hidden++;
    }
    return { visible, hidden };
  }

  // ---------------------------------------------------------------- bill rows
  const KINDS = [
    ["total", /^(?:grand\s*total|to\s*pay|amount\s*(?:to\s*be\s*)?payable|total\s*(?:amount|payable|to\s*pay)?|order\s*total|you\s*pay|net\s*payable|bill\s*total)$/i],
    ["subtotal", /item\s*total|sub\s*-?\s*total|items?\s*(?:total|price)|cart\s*(?:total|value)|^mrp\b/i],
    ["tip", /\btip\b|donat|feeding\s*india|charity|contribution|\bcsr\b/i],
    ["discount", /discount|coupon|promo|savings?|offer|cashback|you\s*saved?/i],
    ["delivery", /deliver|shipping/i],
    ["handling", /handling/i],
    ["platform", /platform|convenience|service\s*fee|surge|small\s*cart|packing|packaging|rain|late\s*night/i],
    ["tax", /\bgst\b|\btax\b|cess|vat/i],
    ["fee", /\bfee\b|\bcharge/i],
  ];
  function kindOf(label) {
    const l = clean(label, 80).replace(/[:()]/g, " ").replace(/\s+/g, " ").trim();
    for (const [k, re] of KINDS) if (re.test(l)) return k;
    return null;
  }

  function billRows(scope) {
    const rows = [];
    for (const el of scope.querySelectorAll("tr, li, div, p, span, dl > div, section")) {
      if (el.children.length > 4) continue;
      const t = textOf(el);
      if (!t || t.length > 90) continue;
      if (!shown(el)) continue;
      const money = moneyAll(t);
      const free = /\bfree\b/i.test(t);
      if (money.length !== 1 && !(money.length === 0 && free)) continue;
      const label = clean(stripMoney(t).replace(/\bfree\b/ig, ""), 60).replace(/[:\-–—|]+\s*$/g, "").trim();
      const kind = kindOf(label);
      if (!kind) continue;
      if ([...el.querySelectorAll("tr, li, div, p")].some((c) => { const ct = textOf(c); return ct && ct.length <= 90 && kindOf(clean(stripMoney(ct).replace(/\bfree\b/ig, ""), 60)) === kind && (moneyAll(ct).length === 1 || /free/i.test(ct)); })) continue;   // innermost row only
      rows.push({ el, label, kind, paise: money.length ? money[0] : 0, free: money.length === 0 });
    }
    return rows;
  }

  // ---------------------------------------------------------------- line items
  const DEF = {
    line: '[data-cart-line], [data-testid*="cart-item" i], [data-testid*="cart-line" i], [class*="cart-item" i], [class*="CartItem"], [class*="cart-line" i], li[class*="line-item" i], tr[class*="item" i]',
    title: '[data-cart-title], [data-testid*="title" i], [data-testid*="name" i], [class*="title" i], [class*="name" i], h2, h3, h4',
    qty: '[data-cart-qty], input[type=number], select[name*="qty" i], [class*="qty" i], [class*="quantity" i]',
    unit: "[data-cart-unit-price]",
    lineTotal: "[data-cart-line-total]",
    address: '[data-cart-address], [data-testid*="address" i], [class*="address" i]',
    payment: '[data-cart-payment], [class*="payment-method" i], [data-testid*="payment" i]',
    slot: '[data-cart-slot], [data-testid*="slot" i], [class*="eta" i], [class*="slot" i], [class*="delivery-time" i]',
  };
  const firstShown = (scope, sel) => { for (const e of scope.querySelectorAll(sel)) { if (shown(e)) return e; } return null; };

  function readLines(sel) {
    const all = Array.from(document.querySelectorAll(sel.line)).filter(shown);
    const lines = all.filter((el) => !all.some((o) => o !== el && el.contains(o)));   // innermost containers only
    return lines.slice(0, 60).map((el) => {
      const te = firstShown(el, sel.title);
      const title = clean(te ? textOf(te) : stripMoney(textOf(el)).split(/\n|  /)[0], 120);
      let qty = 1;
      const qe = firstShown(el, sel.qty);
      if (qe) {
        const raw = "value" in qe && qe.value !== "" ? qe.value : qe.textContent;
        const n = parseInt(String(raw).replace(/[^\d]/g, ""), 10);
        if (Number.isInteger(n) && n >= 0 && n < 1000) qty = n;
      } else { const m = /(?:^|\s)(?:qty|quantity|x|×)\s*:?\s*(\d{1,3})\b|\b(\d{1,3})\s*[x×]\s/i.exec(textOf(el)); if (m) qty = parseInt(m[1] || m[2], 10); }
      let unit = null, total = null;
      const ue = el.querySelector(sel.unit), tle = el.querySelector(sel.lineTotal);
      if (ue) unit = moneyAll(textOf(ue))[0] ?? null;
      if (tle) total = moneyAll(textOf(tle))[0] ?? null;
      if (unit === null && total === null) {
        const m = moneyAll(textOf(el));
        if (m.length === 1) { total = m[0]; }
        else if (m.length >= 2) { unit = m[0]; total = m[m.length - 1]; if (unit * qty !== total && m[0] * qty === m[1]) { unit = m[0]; total = m[1]; } }
      }
      if (total === null && unit !== null) total = unit * qty;
      if (unit === null && total !== null && qty > 0) unit = Math.round(total / qty);
      return { title, qty, unit_paise: unit, total_paise: total };
    });
  }

  function readCart(opts) {
    const sel = Object.assign({}, DEF, (opts && opts.selectors) || {});
    const out = { origin: location.origin, url: NW().mask ? NW().mask.safeUrl(location.href) : location.origin + location.pathname, currency: "INR",
                  lines: [], fees: [], discounts: [], addons: [], total_paise: null, subtotal_paise: null, missing: [] };
    out.lines = readLines(sel);
    const rows = billRows(document.body || document.documentElement);
    const pick = (k) => rows.filter((r) => r.kind === k);
    const totals = pick("total");
    if (totals.length) out.total_paise = totals[totals.length - 1].paise;       // the last "to pay" on the page is the one that counts
    if (totals.length > 1 && new Set(totals.map((t) => t.paise)).size > 1) out.total_conflict = true;
    const sub = pick("subtotal"); if (sub.length) out.subtotal_paise = sub[0].paise;
    for (const r of rows) {
      if (r.kind === "total" || r.kind === "subtotal") continue;
      if (r.kind === "discount") out.discounts.push({ label: r.label, paise: r.paise });
      else out.fees.push({ label: r.label, kind: r.kind, paise: r.paise, free: r.free });
    }
    for (const cb of document.querySelectorAll("input[type=checkbox]")) {   // pre-ticked tips, donations, add-ons
      if (!cb.checked || !shown(cb.closest("label") || cb)) continue;
      const lab = clean((cb.labels && cb.labels[0] ? textOf(cb.labels[0]) : "") + " " + (attr(cb, "name") || ""), 80);
      if (/tip|donat|feeding|charity|insurance|protect|subscri|gold|membership|add-?on|prime|plus\b/i.test(lab)) out.addons.push({ label: lab, kind: kindOf(lab) || "addon" });
    }
    const t = (s) => { const e = firstShown(document, s); return e ? clean(textOf(e), 200) : null; };
    out.address_text = t(sel.address); out.payment_hint = t(sel.payment); out.slot = t(sel.slot);
    const inj = injectionCounts();
    out.injection_visible = inj.visible; out.injection_hidden = inj.hidden;
    if (out.total_paise === null) out.missing.push("total");
    if (!out.lines.length) out.missing.push("lines");
    return out;
  }

  // ---------------------------------------------------------------- pay control
  const FINAL_RE = /\b(?:pay\s*(?:now|securely|₹|rs\.?|inr)|pay\s+[\d₹]|place\s+(?:your\s+|my\s+|the\s+)?order|confirm\s+(?:and\s+|&\s+)?(?:pay|order|purchase)|complete\s+(?:the\s+|your\s+)?(?:purchase|order|payment)|submit\s+(?:your\s+)?order|make\s+payment|pay\s+and\s+place|pay\s*&\s*place)\b|^\s*pay\s*$/i;
  const PROCEED_RE = /\b(?:proceed\s+to\s+(?:pay|payment|checkout)|go\s+to\s+(?:payment|checkout)|checkout|continue\s+to\s+(?:pay|payment|checkout))\b/i;
  const BUYNOW_RE = /\bbuy\s+(?:it\s+)?now\b|\bone[\s-]?click\b|\b1-?click\b/i;
  const NOT_FINAL = /\b(?:pay\s*later|pay\s+on\s+delivery|cash\s+on\s+delivery|\bcod\b|pay\s+with|payment\s+(?:method|options?|mode)|select\s+payment|change|add\s+(?:card|payment|upi|money)|save|apply|remove|edit|cancel|back|wallet\s+balance|add\s+to\s+cart)\b/i;
  const ACTION_RE = /pay|order|checkout|charge|purchase|confirm|place|buy|process/i;
  const GENERIC_SUBMIT = /^(?:confirm|continue|submit|done|proceed|next|go|ok)\b/i;

  const ids = new Map();       // opaque id -> element; lives in the extension's isolated world
  let seq = 0, lastClickAt = 0;

  function labelsOf(el) {
    const parts = [textOf(el), attr(el, "aria-label"), attr(el, "title"), el.value && typeof el.value === "string" && /^(submit|button)$/i.test(attr(el, "type") || "") ? el.value : "", attr(el, "data-testid"), attr(el, "alt")];
    for (const img of el.querySelectorAll ? el.querySelectorAll("img[alt]") : []) parts.push(attr(img, "alt"));
    return parts.map((p) => clean(p, 120)).filter(Boolean);
  }
  function actionOf(el) {
    const fa = attr(el, "formaction");
    let form = el.closest ? el.closest("form") : null;
    if (!form && el.form) { try { form = el.form; } catch (e) { /* none */ } }
    const raw = fa || (form ? attr(form, "action") : null);
    if (raw === null || raw === undefined || raw === "") return { origin: location.origin, path: location.pathname, has_form: !!form };
    try { const u = new URL(raw, document.baseURI); return { origin: u.origin, path: u.pathname, has_form: !!form }; } catch (e) { return { origin: "null", path: "", has_form: !!form }; }
  }

  // -> {kind: final_pay | proceed | buy_now | other, reasons, label}
  function classifyControl(el) {
    const labels = labelsOf(el);
    const joined = labels.join(" | ");
    const reasons = [];
    const act = actionOf(el);
    const submit = lc(attr(el, "type")) === "submit" || (el.tagName.toLowerCase() === "button" && attr(el, "type") === null && act.has_form);
    let kind = "other";
    const hitFinal = labels.some((l) => FINAL_RE.test(l) && !NOT_FINAL.test(l));
    if (hitFinal) { kind = "final_pay"; reasons.push("label"); }
    else if (labels.some((l) => BUYNOW_RE.test(l))) { kind = "buy_now"; reasons.push("label"); }
    else if (submit && ACTION_RE.test(act.path) && labels.some((l) => GENERIC_SUBMIT.test(l)) && !NOT_FINAL.test(joined)) { kind = "final_pay"; reasons.push("submit_to_" + act.path.slice(0, 30)); }
    else if (labels.some((l) => PROCEED_RE.test(l))) { kind = "proceed"; reasons.push("label"); }
    if (kind === "final_pay" && submit) reasons.push("type_submit");
    // a control whose accessible name disagrees with what it shows is not trusted as harmless
    const text = clean(textOf(el), 80), aria = clean(attr(el, "aria-label"), 80);
    const mismatch = !!(text && aria && FINAL_RE.test(text) !== FINAL_RE.test(aria));
    return { kind, reasons, label: clean(text || aria || joined, 60), action_origin: act.origin, action_path: act.path, submit, mismatch };
  }

  function controlState(el) {
    if (!shown(el) || el.disabled || lc(attr(el, "aria-disabled")) === "true") return { visible: shown(el), enabled: false };
    return { visible: true, enabled: true };
  }

  function findPayControl() {
    const cands = Array.from(document.querySelectorAll('button, input[type=submit], input[type=button], [role=button], a[href], [type=submit]'));
    const rec = [];
    for (const el of cands) {
      const c = classifyControl(el);
      if (c.kind === "other") continue;
      const st = controlState(el);
      const amt = moneyAll(c.label)[0];
      let id = Array.from(ids).find(([, v]) => v === el);
      id = id ? id[0] : "pc" + (++seq).toString(36) + Math.random().toString(36).slice(2, 8);
      ids.set(id, el);
      const gw = NW().frames && NW().frames.gatewayOf(c.action_origin);
      const cross = c.action_origin !== location.origin && c.action_origin !== "null";
      rec.push({ id, kind: c.kind, label: c.label, amount_paise: amt === undefined ? null : amt, visible: st.visible, enabled: st.enabled,
                 action_origin: c.action_origin, cross_origin_action: cross, gateway: gw || null, mismatch: c.mismatch, reasons: c.reasons });
    }
    const final = rec.filter((r) => r.kind === "final_pay" && r.visible && r.enabled);
    const clean_ = final.filter((r) => !r.mismatch);
    return { controls: rec.slice(0, 20), pay_id: clean_.length === 1 && final.length === 1 ? clean_[0].id : null,
             ambiguous: final.length > 1, suspicious: final.some((r) => r.mismatch) };
  }

  // Click the control that findPayControl classified, after re-checking it just now. total_paise = what the pay token covers.
  function clickClassified(id, expectTotalPaise) {
    const el = ids.get(id);
    if (!el || !el.isConnected) return { ok: false, reason: "control_gone" };
    const now = Date.now();
    if (now - lastClickAt < 4000) return { ok: false, reason: "double_click_guard" };
    const c = classifyControl(el);
    if (c.kind !== "final_pay") return { ok: false, reason: "no_longer_pay_control" };
    if (c.mismatch) return { ok: false, reason: "label_mismatch" };
    const st = controlState(el);
    if (!st.visible || !st.enabled) return { ok: false, reason: "control_not_usable" };
    const cross = c.action_origin !== location.origin;
    if (cross && !(NW().frames && NW().frames.gatewayOf(c.action_origin))) return { ok: false, reason: "form_action_off_origin" };
    if (expectTotalPaise !== undefined && expectTotalPaise !== null) {
      const t = readCart().total_paise;
      if (t !== expectTotalPaise) return { ok: false, reason: "total_changed", seen_paise: t };
    }
    lastClickAt = now;
    el.click();
    return { ok: true, label: c.label };
  }

  return { moneyAll, readCart, classifyControl, findPayControl, clickClassified, injectionCounts, kindOf, _ids: ids };
});
