// Nimbus site readers: shared helpers. Classic script, injected by file path (see ops/read.js).
// Everything hangs off globalThis.__nimbus.readers. Readers return plain JSON and THROW ReaderError on failure;
// run() turns a throw into {ok:false,error:{code,message,hint}} because executeScript cannot carry a thrown
// error across the world boundary reliably. ops/read.js rethrows it as a NimbusError.
(() => {
  const ns = (globalThis.__nimbus = globalThis.__nimbus || {});
  if (ns.readers && ns.readers.__v >= 1) return;
  const table = Object.create(null);

  class ReaderError extends Error {
    constructor(code, message, hint, retryable) {
      super(message);
      this.name = "ReaderError";
      this.code = code; this.hint = hint || ""; this.retryable = !!retryable;
    }
  }
  const fail = (code, message, hint, retryable) => { throw new ReaderError(code, message, hint, retryable); };

  const clean = (s) => String(s == null ? "" : s).replace(/[​-‏‪-‮⁠﻿]/g, "").replace(/\s+/g, " ").trim();
  const clip = (s, n) => { s = String(s || ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
  const txt = (el) => (el ? clean(el.innerText !== undefined && el.innerText !== "" ? el.innerText : el.textContent) : "");
  // multi-line text (keeps line breaks, trims each line)
  const lines = (el) => {
    if (!el) return "";
    const raw = el.innerText !== undefined && el.innerText !== "" ? el.innerText : el.textContent || "";
    return String(raw).split(/\r?\n/).map((l) => clean(l)).filter(Boolean).join("\n");
  };

  // Visible by style only: layout-free so it also works in test DOMs. Real pages add the rect test.
  function visible(el) {
    if (!el || el.hidden) return false;
    const w = el.ownerDocument && el.ownerDocument.defaultView;
    if (w) {
      const st = w.getComputedStyle(el);
      if (st.display === "none" || st.visibility === "hidden") return false;
    }
    if (typeof el.getBoundingClientRect === "function") {
      const r = el.getBoundingClientRect();
      // zero-sized only counts as hidden when the page really has layout
      if (r.width === 0 && r.height === 0 && el.ownerDocument.documentElement.clientWidth > 0 && el.getClientRects().length === 0) return false;
    }
    return true;
  }

  // querySelectorAll through open shadow roots; the first selector list that yields anything wins when `firstHit`.
  function deepAll(selector, root, limit) {
    const out = [];
    const cap = limit || 2000;
    const walk = (node) => {
      if (out.length >= cap) return;
      let list;
      try { list = node.querySelectorAll(selector); } catch (e) { return; }
      for (const el of list) { out.push(el); if (out.length >= cap) return; }
      const all = node.querySelectorAll("*");
      for (const el of all) { if (el.shadowRoot) walk(el.shadowRoot); if (out.length >= cap) return; }
    };
    walk(root || document);
    return out;
  }
  // Try selectors in order (resilience against markup changes); return the first element found.
  function pick(selectors, root) {
    const r = root || document;
    for (const s of selectors) { let e = null; try { e = r.querySelector(s); } catch (x) { /* bad selector */ } if (e) return e; }
    return null;
  }
  function pickAll(selectors, root) {
    const r = root || document;
    for (const s of selectors) { let l = []; try { l = Array.from(r.querySelectorAll(s)); } catch (x) { /* skip */ } if (l.length) return l; }
    return [];
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function waitFor(fn, ms, step) {
    const end = Date.now() + (ms || 3000);
    for (;;) {
      const v = fn();
      if (v) return v;
      if (Date.now() > end) return null;
      await sleep(step || 100);
    }
  }
  const fmtTime = (t) => {
    t = Math.max(0, Math.round(Number(t) || 0));
    const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    return (h ? h + ":" + String(m).padStart(2, "0") : String(m)) + ":" + String(s).padStart(2, "0");
  };
  // "1:02:03" / "12:30" / "90" -> seconds
  const parseTime = (s) => {
    s = String(s == null ? "" : s).trim();
    if (!/^\d+(:\d{1,2}){0,2}(\.\d+)?$/.test(s)) return NaN;
    return s.split(":").reduce((a, b) => a * 60 + Number(b), 0);
  };
  const host = () => { try { return location.hostname; } catch (e) { return ""; } };

  function register(name, fn, meta) { table[name] = { fn, meta: meta || {} }; }
  async function run(name, args) {
    try {
      const e = table[name];
      if (!e) fail("unsupported", "no reader named " + name, "Known readers: " + Object.keys(table).join(", "));
      const result = await e.fn(args || {});
      return { ok: true, result };
    } catch (err) {
      if (err && err.name === "ReaderError") return { ok: false, error: { code: err.code, message: err.message, hint: err.hint, retryable: err.retryable } };
      return { ok: false, error: { code: "internal", message: String((err && err.message) || err), hint: "", retryable: false } };
    }
  }

  ns.readers = { __v: 1, ReaderError, fail, clean, clip, txt, lines, visible, deepAll, pick, pickAll, sleep, waitFor, fmtTime, parseTime, host, register, run, names: () => Object.keys(table) };
})();
