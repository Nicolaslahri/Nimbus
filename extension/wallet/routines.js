// SPDX-License-Identifier: MIT
// Extension-side DOM routine engine for Nimbus merchant adapters.
//
// Same spec and same semantics as shop/merchants/engine.py (the Python reference used by the tests).
// It reads and clicks; there is deliberately no op that writes into a field. Results are bounded structured data:
// capped lists, sanitised and truncated strings. Raw page text is never returned.
//
// Load as a content script in every frame the extension may run routines in (top frame and payment iframes), then
//   NimbusRoutines.run(spec)  ->  plain JSON object
// The fill broker decides where secrets go; this file never sees one.
(function (root) {
  "use strict";
  const MAX_LIST = 60, MAX_TEXT = 160, MAX_TEXT_CAP = 400, MAX_REFS = 400;
  const STRIP = /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]/g;
  const NEVER = new Set(["head", "script", "style", "template", "noscript", "title", "meta", "link"]);
  const BLOCKISH = new Set(["br", "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "ul", "ol", "button", "label"]);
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
    if (parseFloat(cs.opacity) <= 0.01) return true;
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
      if (found.length > 1) return { status: "ambiguous", count: Math.min(found.length, 99) };
      const n = found[0];
      const label = clean(textOf(n), 80);
      const [fp, action] = fingerprint(n, label);
      return { status: "found", ref: refOf(n), label, fingerprint: fp, disabled: disabled(n), form_action: clean(action, 200), tag: n.tagName.toLowerCase() };
    }
    return { status: "none" };
  }
  function denied(n, spec) {
    if (spec.deny_label) {
      const rx = re(spec.deny_label);
      for (const l of [textOf(n), n.getAttribute("aria-label") || "", n.getAttribute("title") || "", n.getAttribute("value") || ""]) if (l && rx.test(l)) return true;
    }
    if (spec.deny_action) {
      const act = fingerprint(n, "")[1];
      if (act) { let p = ""; try { p = new URL(act).pathname; } catch (e) {} if (re(spec.deny_action).test(p)) return true; }
    }
    return false;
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
  function elementsOp(doc, spec) {
    const payRe = re(spec.pay_re), advRe = re(spec.advance_re), advDeny = re(spec.advance_deny);
    const rows = [];
    for (const n of doc.querySelectorAll("a[href], button, input, select, textarea, [role=button], [role=link]")) {
      if (!visible(n)) continue;
      const tag = n.tagName.toLowerCase();
      const t = (n.getAttribute("type") || "").toLowerCase();
      if (tag === "input" && (t === "hidden" || t === "image")) continue;
      const ac = n.getAttribute("autocomplete") || "", name = (n.getAttribute("name") || "") + " " + (n.getAttribute("id") || "");
      const sensitive = (tag === "input" || tag === "textarea") && (t === "password" || SENS_AC.test(ac) || SENS_NAME.test(name));
      let kind, label;
      if (tag === "input" || tag === "textarea" || tag === "select") {
        kind = (t === "checkbox" || t === "radio") ? "choice" : ((t === "submit" || t === "button" || t === "reset") ? "button" : (tag === "select" ? "select" : "input"));
        label = kind === "button" ? n.getAttribute("value") : (n.getAttribute("aria-label") || n.getAttribute("placeholder") || n.getAttribute("name") || "");
        if (sensitive) label = "[sensitive field]";
      } else {
        kind = (tag === "a" || n.getAttribute("role") === "link") ? "link" : "button";
        label = textOf(n);
      }
      label = clean(label, 80);
      let cls = null;
      if (kind === "button" || kind === "link") {
        if (payRe.test(label)) cls = "pay";
        else if (advRe.test(label) && !advDeny.test(label)) cls = "advance";
      }
      const row = { ref: refOf(n), tag, kind, label, class: cls, sensitive,
        search_box: kind === "input" && !sensitive && (t === "search" || SEARCHY.test(name + " " + (n.getAttribute("placeholder") || "") + " " + (n.getAttribute("aria-label") || ""))),
        disabled: disabled(n) };
      if (tag === "a") {
        let o = ""; try { const u = new URL(n.getAttribute("href") || "", doc.location.href); if (u.protocol === "http:" || u.protocol === "https:") o = u.origin.toLowerCase(); } catch (e) {}
        row.href_origin = o;
      }
      rows.push(row);
      if (rows.length >= Math.min(spec.max === undefined ? 80 : spec.max, 120)) break;
    }
    const heads = [];
    for (const h of doc.querySelectorAll("h1, h2, h3")) { if (visible(h)) heads.push(clean(textOf(h), 80)); if (heads.length >= 6) break; }
    return { elements: rows, headings: heads };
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
    if (op === "find_control") return Object.assign(base, { ok: true }, findControl(doc, spec));
    if (op === "click" || op === "reveal") {
      const [nodes, err] = resolve(doc, spec);
      if (err) return Object.assign(base, { ok: false, reason: err });
      if (nodes.length !== 1) return Object.assign(base, { ok: false, reason: nodes.length ? "ambiguous" : "none", count: Math.min(nodes.length, 99) });
      const n = nodes[0];
      if (op === "click") {
        if (denied(n, spec)) return Object.assign(base, { ok: false, reason: "pay_control_denied" });
        if (disabled(n)) return Object.assign(base, { ok: false, reason: "disabled" });
        n.scrollIntoView({ block: "center" });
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
  const api = { run, clean, fnv1a, _locate: locate };
  root.NimbusRoutines = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
