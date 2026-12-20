// SPDX-License-Identifier: MIT
// Extension-side DOM routine engine for Nimbus merchant adapters.
//
// Same spec and same semantics as shop/merchants/engine.py (the Python reference used by the tests).
// It reads and clicks; the only op that writes into a field is type_search, which refuses anything but a plain search box. Results are bounded structured data:
// capped lists, sanitised and truncated strings. Raw page text is never returned.
//
// Load as a content script in every frame the extension may run routines in (top frame and payment iframes), then
//   NimbusRoutines.run(spec)  ->  plain JSON object
// The fill broker decides where secrets go; this file never sees one.
(function (root) {
  "use strict";
  // The broker injects this file before every routine. Loading it again must not throw away the element refs of the
  // page read before: that made every click "stale_ref" on a page that had not changed (live 2026-12-21, Blinkit ADD).
  // Keep the first instance for the life of the page.
  if (root.NimbusRoutines && root.NimbusRoutines.__keepRefs === true) return;
  const MAX_LIST = 60, MAX_TEXT = 160, MAX_TEXT_CAP = 400, MAX_REFS = 400;
  const STRIP = /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]/g;
  const NEVER = new Set(["head", "script", "style", "template", "noscript", "title", "meta", "link"]);
  const BLOCKISH = new Set(["br", "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "ul", "ol", "button", "label"]);
  // Defaults that hold whatever the caller's spec says (mirrors FINAL_PAY_RE / ACTION_DENY_RE in shop/merchants/base.py; a test
  // keeps the two equal). A click, a select or a typed line is refused on a control that spends money even if a spec forgot to ask.
  const DENY_LABEL = "(^\\s*pay\\s*$|\\bpay( now| securely)\\b|\\bpay [₹r]|\\bplace( your)? order|\\bbuy now\\b|\\bconfirm (and pay|order|payment)\\b|\\bcomplete (order|purchase|payment)\\b|\\bproceed to pay\\b|\\bmake (a )?payment\\b|\\border now\\b|\\bsubmit order\\b|\\bpay and place\\b|^\\s*pay (with|using|by|via)\\b)";
  const DENY_ACTION = "(place[-_ ]?order|order[-_/]place|/pay(ment)?(/|$)|/buy(/|$)|buy[-_]?now|confirm[-_ ]?order|submit[-_ ]?order|spc/place|static-submit|proceed[-_ ]?to[-_ ]?pay)";
  const DENY_HINT = "(place[-_ ]?order|order[-_/ ]?place|buy[-_ ]?now|confirm[-_ ]?order|submit[-_ ]?order|complete[-_ ]?(order|purchase|checkout)|finali[sz]e[-_ ]?(order|purchase)|spc/place|static-submit|proceed[-_ ]?to[-_ ]?pay|pay[-_ ]?now|pay[-_ ]?securely|checkout[-_ ]?(submit|complete)|place[-_ ]?my[-_ ]?order)";
  const HINT_ATTRS = ["id", "name", "class", "data-testid", "data-test", "data-qa", "data-action", "data-automation-id", "data-e2e", "data-cy", "onclick", "href", "formaction", "alt"];
  const PAYISH_ANCESTOR = "button, a[href], [role=button], input[type=submit], input[type=button], input[type=image]";
  const SUBMITTERS = "button, input[type=submit], input[type=image], input[type=button], [role=button]";
  const REFS = new Map();
  const REV = new WeakMap();

  function clean(s, maxlen) {
    if (s === null || s === undefined) return "";
    return String(s).replace(/\s+/g, " ").replace(STRIP, "").trim().slice(0, maxlen === undefined ? MAX_TEXT : maxlen);
  }
  function fnv1a(s) {
    const bytes = new TextEncoder().encode(s);
    let h = 0x811c9dc5;
    for (const b of bytes) { h ^= b; h = Math.imul(h, 0x01000193) >>> 0; }
    return h.toString(16).padStart(8, "0");
  }
  const px = (v) => { const m = /^(-?[0-9]*\.?[0-9]+)(px|em|rem|vw|vh|%)?$/.exec(String(v).trim()); return m ? parseFloat(m[1]) : null; };

  function hiddenSelf(el) {
    const tag = el.tagName.toLowerCase();
    if (NEVER.has(tag)) return true;
    if (el.hasAttribute("hidden") || (el.getAttribute("aria-hidden") || "").toLowerCase() === "true" || el.hasAttribute("inert")) return true;
    if (tag === "input" && (el.getAttribute("type") || "").toLowerCase() === "hidden") return true;
    if (tag === "dialog" && !el.hasAttribute("open")) return true;
    const cs = (el.ownerDocument.defaultView || window).getComputedStyle(el);
    if (cs.display === "none") return true;
    if (cs.visibility === "hidden" || cs.visibility === "collapse") return true;
    if (parseFloat(cs.opacity) <= 0.001) return true;   // 0.01 is a common clickable overlay (Amazon Add to Cart); only invisible is hidden
    if (px(cs.fontSize) === 0) return true;
    if (cs.display === "contents") return false;
    const r = el.getBoundingClientRect();
    const w = r.width, h = r.height;
    if (w === 0 && h === 0) return true;
    if ((w === 0 || h === 0) && (cs.overflow === "hidden" || cs.overflowX === "hidden")) return true;
    if (r.right <= -900 || r.bottom <= -900) return true;
    const ti = px(cs.textIndent);
    if (ti !== null && ti <= -1000) return true;
    if (cs.clip.replace(/\s/g, "") === "rect(0px,0px,0px,0px)") return true;
    const cp = cs.clipPath.replace(/\s/g, "");
    if (cp.startsWith("inset(50%") || cp.startsWith("inset(100%")) return true;
    if (cs.transform.replace(/\s/g, "") === "matrix(0,0,0,0,0,0)") return true;
    return false;
  }
  function visible(el) {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) if (hiddenSelf(n)) return false;
    return true;
  }
  function visText(el) {
    const out = [];
    (function walk(n) {
      for (const c of n.childNodes) {
        if (c.nodeType === 3) out.push(c.data);
        else if (c.nodeType === 1) {
          if (hiddenSelf(c)) continue;
          const b = BLOCKISH.has(c.tagName.toLowerCase());
          if (b) out.push(" ");
          walk(c);
          if (b) out.push(" ");
        }
      }
    })(el);
    return out.join("").replace(/\s+/g, " ").trim();
  }
  function textOf(el) {
    let t = visText(el);
    if (!t) t = el.getAttribute("value") || el.getAttribute("aria-label") || el.getAttribute("title") || "";
    return t.replace(/\s+/g, " ").trim();
  }
  const re = (p, cs) => new RegExp(p, cs ? "" : "i");

  function locate(rootEl, loc) {
    const out = [];
    for (const n of rootEl.querySelectorAll(loc.css || "*")) {
      if (loc.visible !== false && !visible(n)) continue;
      if (loc.text !== undefined || loc.not_text !== undefined) {
        const t = textOf(n);
        if (loc.text !== undefined && !re(loc.text, loc.cs).test(t)) continue;
        if (loc.not_text !== undefined && re(loc.not_text, loc.cs).test(t)) continue;
      }
      if (loc.attr) {
        let ok = true;
        for (const k of Object.keys(loc.attr)) if (!re(loc.attr[k]).test(n.getAttribute(k) || "")) { ok = false; break; }
        if (!ok) continue;
      }
      out.push(n);
    }
    let res = out;
    if (loc.outermost) res = outermost(res);
    if (loc.innermost) res = innermost(res);
    return res;
  }
  function outermost(nodes) {
    const set = new Set(nodes);
    return nodes.filter((n) => { for (let a = n.parentElement; a; a = a.parentElement) if (set.has(a)) return false; return true; });
  }
  function innermost(nodes) {
    const hasDesc = new Set();
    for (const n of nodes) for (let a = n.parentElement; a; a = a.parentElement) hasDesc.add(a);
    return nodes.filter((n) => !hasDesc.has(n));
  }
  function refOf(n) {
    let r = REV.get(n);
    if (!r) {
      if (REFS.size >= MAX_REFS) return "";
      r = "r" + (REFS.size + 1);
      REFS.set(r, n);
      REV.set(n, r);
    }
    return r;
  }
  function field(item, fs) {
    if (fs.any) {
      for (const sub of fs.any) { const v = field(item, sub); if (v !== null && v !== "" && v !== false) return v; }
      return fs.exists ? false : null;
    }
    const maxlen = Math.min(fs.max === undefined ? MAX_TEXT : fs.max, MAX_TEXT_CAP);
    let targets = [item];
    if (fs.css) {
      const l = { css: fs.css };
      if (fs.text !== undefined) l.text = fs.text;
      if (fs.visible !== undefined) l.visible = fs.visible;
      targets = locate(item, l);
      if (!fs.all) targets = targets.slice(0, 1);
    }
    const vals = [];
    for (const t of targets.slice(0, 5)) {
      const a = fs.attr;
      let raw = (a === undefined || a === null || a === "text") ? textOf(t) : t.getAttribute(a);
      if (raw === null || raw === undefined) continue;
      if (fs.regex) {
        const m = re(fs.regex).exec(raw);
        if (!m) continue;
        raw = (m.length > 1 && m[1] !== undefined) ? m[1] : m[0];
      }
      vals.push(clean(raw, maxlen));
    }
    if (fs.exists) return vals.length > 0;
    if (!vals.length) return null;
    return fs.all ? vals.join(" | ") : vals[0];
  }
  function readList(doc, spec) {
    let items = locate(doc, spec.item);
    if (spec.outermost !== false) items = outermost(items);
    const out = [];
    for (const n of items.slice(0, Math.min(spec.max === undefined ? MAX_LIST : spec.max, MAX_LIST))) {
      const row = { ref: refOf(n) };
      for (const name of Object.keys(spec.fields || {})) row[name] = field(n, spec.fields[name]);
      out.push(row);
    }
    return out;
  }
  const disabled = (n) => n.hasAttribute("disabled") || (n.getAttribute("aria-disabled") || "").toLowerCase() === "true";
  function fingerprint(n, label) {
    const form = n.closest("form");
    let action = n.getAttribute("formaction");
    if (action === null && form) action = form.getAttribute("action");
    let abs = "";
    if (action !== null || form) abs = new URL(action === null ? "" : action, n.ownerDocument.location.href).href;
    return [fnv1a(`${n.tagName.toLowerCase()}|${n.getAttribute("type") || ""}|${n.getAttribute("id") || ""}|${label}|${abs}`), abs];
  }
  function findControl(doc, spec) {
    const deny = spec.deny ? re(spec.deny) : null;
    for (const tier of spec.tiers) {
      let found = locate(doc, tier).filter((n) => !(deny && deny.test(textOf(n))));
      if (!found.length) continue;
      if (found.length > 1) {
        // The same control drawn twice (live 2026-12-21: Amazon's "Pay with credit card" at the top and the bottom of the
        // review page) is one action: identical label and the same form/target. Anything else stays ambiguous.
        const key = (n) => clean(textOf(n), 80) + "|" + (fingerprint(n, "")[1] || "");
        const k0 = key(found[0]);
        if ((fingerprint(found[0], "")[1] || "") !== "" && found.every((n) => key(n) === k0)) found = [found[0]];   // same non-empty target only
        else return { status: "ambiguous", count: Math.min(found.length, 99) };
      }
      const n = found[0];
      const label = clean(textOf(n), 80);
      const [fp, action] = fingerprint(n, label);
      return { status: "found", ref: refOf(n), label, fingerprint: fp, disabled: disabled(n), form_action: clean(action, 200), tag: n.tagName.toLowerCase() };
    }
    return { status: "none" };
  }
  function labelOf(doc, n) { return [textOf(n), n.getAttribute("aria-label") || "", n.getAttribute("title") || "", n.getAttribute("value") || "", labelledBy(doc, n)]; }
  function deniedSelf(n, spec) {
    const doc = n.ownerDocument, rxs = [re(DENY_LABEL)];
    if (spec.deny_label) rxs.push(re(spec.deny_label));
    for (const l of labelOf(doc, n)) if (l && rxs.some((rx) => rx.test(l))) return true;
    // What the site calls this control in code, and where it goes (a link too, with its query): "Continue" that is #placeOrder is pay.
    const hint = re(DENY_HINT), form = n.form || (n.closest ? n.closest("form") : null);
    const bits = HINT_ATTRS.map((a) => n.getAttribute(a) || "");
    if (form) bits.push(form.getAttribute("id") || "", form.getAttribute("name") || "", form.getAttribute("action") || "");
    for (const c of n.querySelectorAll ? n.querySelectorAll("img[alt], svg title") : []) bits.push(c.getAttribute("alt") || c.textContent || "");
    if (bits.some((b) => b && hint.test(b))) return true;
    const act = fingerprint(n, "")[1];
    if (act) {
      let p = ""; try { p = new URL(act).pathname; } catch (e) {}
      if (re(DENY_ACTION).test(p) || (spec.deny_action && re(spec.deny_action).test(p))) return true;
    }
    return false;
  }
  // A control is a pay control if it is one, or sits inside one (a span inside the "Place your order" button is that button).
  function denied(n, spec) {
    if (deniedSelf(n, spec)) return true;
    let a = n.parentElement;
    for (let i = 0; a && i < 6; i++, a = a.parentElement) if (a.matches(PAYISH_ANCESTOR) && deniedSelf(a, spec)) return true;
    return false;
  }
  // Anything in this control's form that spends money: Enter in a field, or a change event, may submit the form.
  function formHasPay(n, spec) {
    const f = n.form || (n.closest ? n.closest("form") : null);
    if (!f) return false;
    for (const b of f.querySelectorAll(SUBMITTERS)) if (visible(b) && deniedSelf(b, spec)) return true;
    return false;
  }
  function submits(n) {
    const tag = n.tagName.toLowerCase(), t = (n.getAttribute("type") || "").toLowerCase();
    return (tag === "button" && t !== "button" && t !== "reset") || (tag === "input" && (t === "submit" || t === "image"));
  }
  function resolve(doc, spec) {
    const t = spec.target;
    if (t.ref !== undefined) {
      const r = REFS.get(t.ref);
      if (!r || !r.isConnected) return [null, "stale_ref"];
      if (!visible(r)) return [null, "not_visible"];
      if (t.sub === undefined) return [[r], null];
      return [locate(r, t.sub), null];
    }
    return [locate(doc, t.loc), null];
  }
  const SENS_AC = /cc-|one-time-code|password|cardnumber/i, SENS_NAME = /card|cvv|cvc|otp|pin\b|pass|upi|vpa|aadhaar|pan\b/i, SEARCHY = /search|query|^q$/i;
  const STRONG = "a[href], button, input, select, textarea, [role=button], [role=link], [onclick], [tabindex]";
  const WEAK = "div, span, p, li, label";
  // A bare "ADD", "+" or "-" is a control whatever tag the site gave it (many shops use a plain div with a click handler).
  const ACTION_LABEL = /^(add( to (cart|bag|basket|trolley))?|\+|\u2212|\u2013|-|buy now|add)$|\badd to (cart|bag|basket|trolley)\b/i;
  const ACT_TEXT = /^(add( to (cart|bag|basket))?|\+|\u2212|\u2013|-|plus|minus)$/i;
  const SECRETISH = /[0-9][0-9 \-]{8,}[0-9]|\b(?:cvv|cvc|otp|pin|password|passwd)\b/i;
  // A product photo address: src, else data-src; https only, bounded. Same as _img_url in engine.py.
  function imgUrl(doc, n) {
    for (const attr of ["src", "data-src"]) {
      const raw = (n.getAttribute(attr) || "").trim();
      if (!raw || raw.length > 400) continue;
      try {
        const u = new URL(raw, doc.location.href);
        if (u.protocol === "https:" && u.host && !u.username && !u.password && u.href.length <= 400 && !/\s/.test(u.href)) return u.href;
      } catch (e) {}
    }
    return "";
  }
  // The product photo of a control: the first visible image inside it, else the one visible image of the nearest card around it
  // (up to two levels up; a container with several images or more than three controls is a list, not a card). Generic: no site selectors.
  function imageOf(doc, n) {
    let node = n;
    for (let depth = 0; depth < 4; depth++) {
      if (!node || node.nodeType !== 1 || node.tagName.toLowerCase() === "body" || node.tagName.toLowerCase() === "html") return "";
      const imgs = Array.from(node.querySelectorAll("img")).filter(visible);
      if (imgs.length) {
        if (depth === 0) { for (const i of imgs) { const u = imgUrl(doc, i); if (u) return u; } return ""; }
        if (imgs.length !== 1 || depth > 2) return "";
        const ctl = Array.from(node.querySelectorAll(STRONG)).filter(visible);
        return ctl.length <= 3 ? imgUrl(doc, imgs[0]) : "";      // a card holds a link and an ADD; a list holds many cards
      }
      node = node.parentElement;
    }
    return "";
  }
  // The text of the elements an aria-labelledby names (a label drawn elsewhere, often marked aria-hidden for screen readers).
  function labelledBy(doc, n) {
    const ids = (n.getAttribute && n.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean).slice(0, 4);
    return clean(ids.map((id) => { const e = doc.getElementById(id); return e ? e.textContent : ""; }).join(" "), 120);
  }
  // The price printed in the same product card as a control (its nearest ancestor that shows exactly one price, up to 8
  // levels): on many shops the price sits beside the title link, not in it (live 2026-12-21, Amazon search results).
  const MONEY = /(?:\u20b9|rs\.?\s|inr\s)\s?[0-9][0-9,]*(?:\.[0-9]{1,2})?/gi;
  function priceOf(n) {
    let a = n;
    for (let i = 0; i < 8 && a && a.parentElement; i++) {
      a = a.parentElement;
      if (a.tagName === "BODY" || a.tagName === "HTML") break;     // a page's whole text (and its inline scripts) is no card
      const t = a.textContent || "";
      if (t.length > 1500) break;
      const m = t.match(MONEY);
      if (m && m.length) return m.length <= 3 ? clean(m[0], 30) : "";   // more than a card's few prices: a whole list, no answer
    }
    return "";
  }
  function elementsOp(doc, spec) {
    const payRe = re(spec.pay_re), advRe = re(spec.advance_re), advDeny = re(spec.advance_deny);
    const rows = [], rowOf = new Map();
    const capFirst = Math.min(spec.max === undefined ? 80 : spec.max, 120);
    for (const n of doc.querySelectorAll(STRONG + ", " + WEAK)) {
      if (rows.length >= capFirst) {   // past the cap only action controls are looked at, and cheaply first
        const quick = clean(n.getAttribute("value") || n.getAttribute("aria-label") || labelledBy(doc, n) || (n.children.length > 4 ? "" : n.textContent), 40);
        if (!ACTION_LABEL.test(quick)) continue;
      }
      const tag = n.tagName.toLowerCase();
      const strong = n.matches(STRONG);
      if (!strong) {
        if (n.children.length || n.textContent.length > 20 || !ACT_TEXT.test(clean(n.textContent, 20))) continue;
      } else if (n.getAttribute("tabindex") === "-1" && !n.matches("a[href], button, input, select, textarea, [role=button], [role=link], [onclick]")) continue;
      if (!visible(n)) continue;
      const t = (n.getAttribute("type") || "").toLowerCase();
      if (tag === "input" && (t === "hidden" || t === "image")) continue;
      const ac = n.getAttribute("autocomplete") || "", name = (n.getAttribute("name") || "") + " " + (n.getAttribute("id") || "");
      const sensitive = (tag === "input" || tag === "textarea") && (t === "password" || SENS_AC.test(ac) || SENS_NAME.test(name)) || (tag === "select" && (SENS_AC.test(ac) || SENS_NAME.test(name)));
      let kind, label;
      if (tag === "input" || tag === "textarea" || tag === "select") {
        kind = (t === "checkbox" || t === "radio") ? "choice" : ((t === "submit" || t === "button" || t === "reset") ? "button" : (tag === "select" ? "select" : "input"));
        label = kind === "button" ? (n.getAttribute("value") || n.getAttribute("aria-label") || labelledBy(doc, n) || n.getAttribute("title") || "")
                                  : (n.getAttribute("aria-label") || labelledBy(doc, n) || n.getAttribute("placeholder") || n.getAttribute("name") || "");
        if (sensitive) label = "[sensitive field]";
      } else {
        kind = (tag === "a" || n.getAttribute("role") === "link") ? "link" : "button";
        label = textOf(n);
      }
      label = clean(label, 120);
      let cls = null;
      if (kind === "button" || kind === "link") {
        if (payRe.test(label)) cls = "pay";
        else if (advRe.test(label) && !advDeny.test(label)) cls = "advance";
      }
      const row = { ref: refOf(n), tag, kind, label, class: cls, sensitive,
        search_box: kind === "input" && !sensitive && (t === "search" || SEARCHY.test(name + " " + (n.getAttribute("placeholder") || "") + " " + (n.getAttribute("aria-label") || ""))),
        disabled: disabled(n), in: "" };
      for (let a = n.parentElement; a; a = a.parentElement) if (rowOf.has(a)) { row.in = rowOf.get(a); break; }
      rowOf.set(n, row.ref);
      if (tag === "a") {
        let o = ""; try { const u = new URL(n.getAttribute("href") || "", doc.location.href); if (u.protocol === "http:" || u.protocol === "https:") o = u.origin.toLowerCase(); } catch (e) {}
        row.href_origin = o;
      }
      if (kind === "link" || kind === "button") { row.image = imageOf(doc, n); row.price = priceOf(n); }
      if (kind === "choice") row.checked = !!n.checked;
      if (kind === "select" && !sensitive) {
        const os = Array.from(n.options).filter((o) => !o.disabled && clean(o.textContent, 40)).slice(0, 15);
        row.options = os.map((o) => clean(o.textContent, 40));
        const sel = n.selectedIndex >= 0 ? n.options[n.selectedIndex] : null;
        row.selected = sel ? clean(sel.textContent, 40) : "";
      }
      // The list is capped, but a page's action controls (add to cart, buy, +/-) always make it: on a big product page
      // the add button sits after hundreds of links (live 2026-12-21, Amazon: never listed, "no_add_control"). Any site.
      const cap = Math.min(spec.max === undefined ? 80 : spec.max, 120);
      if (rows.length < cap || ACTION_LABEL.test(label) || cls) rows.push(row);
      if (rows.length >= cap + 20) break;
    }
    const heads = [];
    for (const h of doc.querySelectorAll("h1, h2, h3")) { if (visible(h)) heads.push(clean(textOf(h), 80)); if (heads.length >= 6) break; }
    return { elements: rows, headings: heads };
  }
  // The visible text of the page as short lines (own text of each element, in document order). Input values are never read.
  function linesOp(doc, spec) {
    const max = Math.min(spec.max === undefined ? 150 : spec.max, 200), out = [];
    let last = "";
    for (const el of (doc.body || doc.documentElement).querySelectorAll("*")) {
      if (NEVER.has(el.tagName.toLowerCase()) || /^(input|textarea|select|option)$/i.test(el.tagName)) continue;
      let own = "";
      for (const c of el.childNodes) if (c.nodeType === 3) own += c.data + " ";
      const t = clean(own, 100);
      if (!t || t === last || !visible(el)) continue;
      out.push(t); last = t;
      if (out.length >= max) break;
    }
    return { lines: out };
  }
  const fold = (x) => clean(x, 120).toLowerCase();
  // Choose one option of a plain <select> by its visible text (or value). Nothing else is typed or changed; a select in a
  // payment form, a sensitive one, or one whose form holds a pay control is refused.
  function selectOp(doc, spec, base) {
    const [nodes, err] = resolve(doc, spec);
    if (err) return Object.assign(base, { ok: false, reason: err });
    if (nodes.length !== 1) return Object.assign(base, { ok: false, reason: nodes.length ? "ambiguous" : "none" });
    const n = nodes[0];
    if (n.tagName.toLowerCase() !== "select") return Object.assign(base, { ok: false, reason: "not_a_select" });
    if (SENS_AC.test(n.getAttribute("autocomplete") || "") || SENS_NAME.test((n.getAttribute("name") || "") + " " + (n.getAttribute("id") || ""))) return Object.assign(base, { ok: false, reason: "sensitive_field" });
    if (disabled(n)) return Object.assign(base, { ok: false, reason: "disabled" });
    if (denied(n, spec) || formHasPay(n, spec)) return Object.assign(base, { ok: false, reason: "pay_control_denied" });
    const want = fold(spec.value);
    if (!want || SECRETISH.test(want)) return Object.assign(base, { ok: false, reason: "bad_text" });
    const opts = Array.from(n.options);
    let hit = opts.filter((o) => fold(o.textContent) === want || fold(o.value) === want);
    if (!hit.length) hit = opts.filter((o) => fold(o.textContent).startsWith(want));
    if (hit.length !== 1) return Object.assign(base, { ok: false, reason: hit.length ? "ambiguous_option" : "no_such_option" });
    if (hit[0].disabled) return Object.assign(base, { ok: false, reason: "option_disabled" });
    n.scrollIntoView({ block: "center" });
    n.selectedIndex = hit[0].index;
    n.dispatchEvent(new Event("input", { bubbles: true }));
    n.dispatchEvent(new Event("change", { bubbles: true }));
    return Object.assign(base, { ok: true, selected: clean(hit[0].textContent, 60) });
  }
  function typeSearch(doc, spec, base) {
    const [nodes, err] = resolve(doc, spec);
    if (err) return Object.assign(base, { ok: false, reason: err });
    if (nodes.length !== 1) return Object.assign(base, { ok: false, reason: nodes.length ? "ambiguous" : "none" });
    const n = nodes[0], tag = n.tagName.toLowerCase(), t = (n.getAttribute("type") || "").toLowerCase();
    const name = (n.getAttribute("name") || "") + " " + (n.getAttribute("id") || "");
    const sensitive = t === "password" || SENS_AC.test(n.getAttribute("autocomplete") || "") || SENS_NAME.test(name);
    const searchy = t === "search" || SEARCHY.test(name + " " + (n.getAttribute("placeholder") || "") + " " + (n.getAttribute("aria-label") || ""));
    if (tag !== "input" || sensitive || !searchy || !(t === "" || t === "text" || t === "search")) return Object.assign(base, { ok: false, reason: "not_a_search_box" });
    const text = clean(spec.text, 80);
    if (!text || SECRETISH.test(text)) return Object.assign(base, { ok: false, reason: "bad_text" });
    if (disabled(n) || n.readOnly) return Object.assign(base, { ok: false, reason: "disabled" });
    if (denied(n, spec) || formHasPay(n, spec)) return Object.assign(base, { ok: false, reason: "pay_control_denied" });
    if (n.form) for (const f of n.form.querySelectorAll("input, textarea")) {   // a search box inside a form that also takes a password or card is not a search box
      const ft = (f.getAttribute("type") || "").toLowerCase();
      if (ft === "password" || SENS_AC.test(f.getAttribute("autocomplete") || "") || SENS_NAME.test((f.getAttribute("name") || "") + " " + (f.getAttribute("id") || ""))) return Object.assign(base, { ok: false, reason: "not_a_search_box" });
    }
    n.scrollIntoView({ block: "center" });
    n.focus({ preventScroll: true });
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(n), "value");
    if (setter && setter.set) setter.set.call(n, text); else n.value = text;
    n.dispatchEvent(new Event("input", { bubbles: true }));
    n.dispatchEvent(new Event("change", { bubbles: true }));
    const key = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    const kd = new KeyboardEvent("keydown", key);
    n.dispatchEvent(kd);
    n.dispatchEvent(new KeyboardEvent("keypress", key));
    n.dispatchEvent(new KeyboardEvent("keyup", key));
    if (!kd.defaultPrevented && n.form && typeof n.form.requestSubmit === "function") n.form.requestSubmit();
    return Object.assign(base, { ok: true, typed: 1 });
  }
  function run(spec, doc) {
    doc = doc || document;
    const loc = doc.location;
    const base = { origin: loc.origin.toLowerCase(), path: clean(loc.pathname, 200), top: (doc.defaultView || window) === (doc.defaultView || window).top };
    const op = spec.op;
    if (op === "info") return Object.assign(base, { ok: true });
    if (op === "read") {
      const anchors = spec.anchors || [];
      for (let i = 0; i < anchors.length; i++) if (!locate(doc, anchors[i]).length) return Object.assign(base, { ok: false, reason: "anchor_missing", anchor: i });
      const absent = spec.absent || [];
      for (let i = 0; i < absent.length; i++) if (locate(doc, absent[i]).length) return Object.assign(base, { ok: false, reason: "unexpected_present", anchor: i });
      const lists = {}, scalars = {};
      for (const k of Object.keys(spec.lists || {})) lists[k] = readList(doc, spec.lists[k]);
      for (const k of Object.keys(spec.scalars || {})) scalars[k] = field(doc.documentElement, spec.scalars[k]);
      return Object.assign(base, { ok: true, lists, scalars });
    }
    if (op === "elements") return Object.assign(base, { ok: true }, elementsOp(doc, spec));
    if (op === "page_lines") return Object.assign(base, { ok: true }, linesOp(doc, spec));
    if (op === "type_search") return typeSearch(doc, spec, base);
    if (op === "select") return selectOp(doc, spec, base);
    if (op === "scroll") {   // lazy lists load as the page moves; nothing is clicked
      const w = doc.defaultView || window, dy = Math.round((w.innerHeight || 600) * 0.8) * (spec.dir === "up" ? -1 : 1);
      w.scrollBy(0, dy);
      return Object.assign(base, { ok: true, scrolled: 1 });
    }
    if (op === "find_control") return Object.assign(base, { ok: true }, findControl(doc, spec));
    if (op === "click" || op === "reveal") {
      const [nodes, err] = resolve(doc, spec);
      if (err) return Object.assign(base, { ok: false, reason: err });
      if (nodes.length !== 1) return Object.assign(base, { ok: false, reason: nodes.length ? "ambiguous" : "none", count: Math.min(nodes.length, 99) });
      const n = nodes[0];
      if (op === "click") {
        if (denied(n, spec) || (submits(n) && formHasPay(n, spec))) return Object.assign(base, { ok: false, reason: "pay_control_denied" });   // a submit button beside a pay button posts the same form
        if (disabled(n)) return Object.assign(base, { ok: false, reason: "disabled" });
        n.scrollIntoView({ block: "center" });
        // A link that opens a new tab on the same site (a shop's product pages, live 2026-12-21 on Amazon) would leave
        // Nimbus reading the old tab: follow it in this tab instead. Other sites' links keep their normal behaviour.
        const a = n.closest ? n.closest("a[href]") : null;
        if (a && (a.getAttribute("target") || "").toLowerCase() === "_blank") {
          let u = null; try { u = new URL(a.getAttribute("href") || "", doc.location.href); } catch (e) {}
          if (u && (u.protocol === "https:" || u.protocol === "http:") && u.origin === doc.location.origin) {
            doc.location.assign(u.href);
            return Object.assign(base, { ok: true, clicked: 1, same_tab: true });
          }
        }
        n.click();
        return Object.assign(base, { ok: true, clicked: 1 });
      }
      n.scrollIntoView({ block: "center" });
      if (typeof n.focus === "function") n.focus({ preventScroll: true });
      return Object.assign(base, { ok: true, clicked: 0 });
    }
    if (op === "press") {
      const res = findControl(doc, { tiers: spec.tiers, deny: spec.deny });
      if (res.status !== "found") return Object.assign(base, { ok: false, reason: "control_" + res.status });
      if (res.ref !== spec.ref || res.fingerprint !== spec.fingerprint) return Object.assign(base, { ok: false, reason: "fingerprint_changed" });
      if (res.disabled) return Object.assign(base, { ok: false, reason: "disabled" });
      const n = REFS.get(res.ref);
      n.scrollIntoView({ block: "center" });
      n.click();
      return Object.assign(base, { ok: true, clicked: 1 });
    }
    return Object.assign(base, { ok: false, reason: "unknown_op" });
  }
  const api = { run, clean, fnv1a, _locate: locate, __keepRefs: true };
  root.NimbusRoutines = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
