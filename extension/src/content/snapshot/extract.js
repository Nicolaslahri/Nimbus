// Nimbus snapshot, part 2 of 3: text extraction (main content, markdown-ish rendering, visible text, tables).
// Classic content script; needs a11y.js first. Hangs off globalThis.__nimbus.extract. Reads the page, never changes it.
(() => {
  const NS = (globalThis.__nimbus = globalThis.__nimbus || {});
  if (NS.extract && NS.extract.v === 2) return;
  const A = NS.a11y;
  if (!A) throw new Error("nimbus: a11y helpers missing");
  const { clean, lower, attr } = A;

  const SKIP = /^(script|style|noscript|template|svg|canvas|iframe|frame|object|embed|head|link|meta|audio|video|datalist|map)$/;
  const NOISE_ROLE = /^(navigation|banner|contentinfo|complementary|search|dialog|alertdialog|menu|menubar|toolbar|tablist)$/;
  const NOISE_SEL = '[id*="cookie" i],[class*="cookie" i],[id*="consent" i],[class*="consent" i],[class*="gdpr" i],[id*="newsletter" i],' +
    '[class*="newsletter" i],[class*="advert" i],[class*="sponsor" i],[aria-label*="cookie" i],.ad,.ads,#ad,[id^="google_ads"]';

  // ---- main content
  function textLen(el) { return clean(el.textContent).length; }
  function linkLen(el) { let n = 0; for (const a of el.querySelectorAll("a")) n += clean(a.textContent).length; return n; }
  function isNoiseEl(el) {
    const t = lower(el);
    if (t === "nav" || t === "aside" || t === "footer" || t === "header" && !el.closest("article,main,[role=main]")) return true;
    const r = A.explicitRole(el);
    if (r && NOISE_ROLE.test(r)) return true;
    try { if (el.matches(NOISE_SEL)) return true; } catch (e) { /* bad selector in old engine */ }
    return false;
  }

  function findMain(doc) {
    const body = doc.body || doc.documentElement;
    const direct = Array.from(doc.querySelectorAll('main, [role="main"]')).filter((m) => textLen(m) > 120);
    if (direct.length) return direct.sort((a, b) => textLen(b) - textLen(a))[0];
    const arts = Array.from(doc.querySelectorAll("article")).filter((m) => textLen(m) > 200);
    if (arts.length === 1) return arts[0];
    if (arts.length > 1) {
      // a feed of articles: the container holding them, not one of them
      const parent = arts[0].parentElement;
      if (parent && arts.every((a) => a.parentElement === parent)) return parent;
      return arts.sort((a, b) => textLen(b) - textLen(a))[0];
    }
    // readability-lite: paragraphs vote for their parent and grandparent
    const score = new Map();
    for (const p of doc.querySelectorAll("p, pre, td, li, blockquote")) {
      const txt = clean(p.textContent);
      if (txt.length < 25) continue;
      const par = p.parentElement;
      if (!par || par === body || isNoiseEl(par)) continue;
      let s = 1 + Math.min(3, Math.floor(txt.length / 100)) + (txt.match(/,/g) || []).length * 0.3;
      if (p.closest("nav,aside,footer,header,form")) s *= 0.2;
      score.set(par, (score.get(par) || 0) + s);
      const gp = par.parentElement;
      if (gp && gp !== body) score.set(gp, (score.get(gp) || 0) + s / 2);
    }
    let best = null, bs = 0;
    for (const [el, s] of score) {
      const tl = textLen(el) || 1;
      const sc = s * (1 - Math.min(0.9, linkLen(el) / tl));
      if (sc > bs) { bs = sc; best = el; }
    }
    return bs > 4 && best ? best : body;
  }

  // ---- rendering to text
  function visibleEl(el) {
    if (el.hidden || attr(el, "aria-hidden") === "true") return false;
    const s = A.style(el);
    return !(s.display === "none" || s.visibility === "hidden" || s.visibility === "collapse");
  }

  /**
   * render(root, opts) -> string. opts: {format:'text'|'markdown', links:bool, images:bool, maxChars, skipNoise:bool,
   * onlyVisibleIn:[l,t,r,b] (viewport clip), budget (node count)}
   */
  function render(root, opts) {
    opts = opts || {};
    const md = opts.format !== "text";
    const out = [];
    let len = 0, nodes = 0;
    const max = opts.maxChars || 20000, budget = opts.budget || 40000;
    const clip = opts.clip || null;
    const push = (s) => { if (s) { out.push(s); len += s.length; } };
    const nl = () => { if (out.length && out[out.length - 1] !== "\n") push("\n"); };
    const blank = () => { nl(); if (out.length > 1 && out[out.length - 2] !== "\n") push("\n"); };
    let stop = false;

    function inClip(el) {
      if (!clip) return true;
      const r = el.getBoundingClientRect();
      if (!r.width && !r.height) return true; // inline wrappers: decide by children
      return r.bottom > clip[1] && r.top < clip[3] && r.right > clip[0] && r.left < clip[2];
    }

    function walk(node, ctx) {
      if (stop || ++nodes > budget) { stop = true; return; }
      if (node.nodeType === 3) {
        if (clip && node.parentElement) {
          const rg = node.ownerDocument.createRange();
          rg.selectNodeContents(node);
          const b = rg.getBoundingClientRect();
          if (b.width || b.height) { if (b.bottom < clip[1] || b.top > clip[3] || b.right < clip[0] || b.left > clip[2]) return; }
        }
        const v = ctx.pre ? node.nodeValue : node.nodeValue.replace(/\s+/g, " ");
        const prev = out[out.length - 1];
        const t = (!prev || prev === "\n" || / $/.test(prev)) && !ctx.pre ? v.replace(/^ /, "") : v;
        push(t.replace(/[​-‏‪-‮⁠-⁤⁦-⁩﻿­]/g, ""));
        return;
      }
      if (node.nodeType !== 1) return;
      const el = node, t = lower(el);
      if (SKIP.test(t)) {
        if (t === "svg") { /* decorative */ }
        return;
      }
      if (!visibleEl(el)) return;
      if (opts.skipNoise && el !== root && isNoiseEl(el)) return;
      if (clip && !inClip(el)) return;
      const role = A.explicitRole(el);

      const kids = (c) => { for (const k of A.childNodesOf(el)) { walk(k, c || ctx); if (stop) return; } };
      if (/^h[1-6]$/.test(t)) {
        blank(); push((md ? "#".repeat(+t[1]) + " " : "")); kids(); blank(); return;
      }
      if (t === "br") { push("\n"); return; }
      if (t === "hr") { blank(); push(md ? "---" : ""); blank(); return; }
      if (t === "pre") { blank(); if (md) push("```\n"); kids({ ...ctx, pre: true }); nl(); if (md) push("```"); blank(); return; }
      if (t === "code" && md && !ctx.pre) { push("`"); kids(); push("`"); return; }
      if (t === "ul" || t === "ol" || t === "menu") {
        nl();
        const c = { ...ctx, list: { type: t, n: 0, depth: (ctx.list ? ctx.list.depth + 1 : 0) } };
        kids(c); nl(); return;
      }
      if (t === "li") {
        nl();
        const l = ctx.list || { type: "ul", n: 0, depth: 0 };
        l.n++;
        push("  ".repeat(l.depth) + (l.type === "ol" ? l.n + ". " : "- "));
        kids(); nl(); return;
      }
      if (t === "blockquote") { blank(); push(md ? "> " : ""); kids(); blank(); return; }
      if (t === "a") {
        const href = el.getAttribute("href");
        const start = out.length;
        kids();
        if (opts.links && href && !/^(javascript:|#)/i.test(href)) {
          let abs = href;
          try { abs = new URL(href, el.ownerDocument.baseURI).href; } catch (e) { /* keep raw */ }
          if (out.length > start) push(" (" + abs.slice(0, 200) + ")");
        }
        return;
      }
      if (t === "img") {
        const alt = clean(attr(el, "alt"));
        if (alt && (opts.images || md)) push("[image: " + alt + "]");
        return;
      }
      if (t === "input" || t === "textarea" || t === "select" || t === "button") {
        if (t === "button") { push("["); kids(); push("]"); return; }
        if (A.isSecret(el)) return;
        const nm = A.nameOf(el, { role: A.roleOf(el) });
        const v = A.fieldValue(el, A.roleOf(el));
        if (el.type === "hidden") return;
        push("[" + (nm || t) + (v ? ": " + v : "") + "]");
        return;
      }
      if (t === "table" || A.explicitRole(el) === "table" || A.explicitRole(el) === "grid") {
        blank();
        const tb = readTable(el, { maxRows: 60 });
        if (tb.headers.length) push(tb.headers.join(" | ") + "\n" + (md ? tb.headers.map(() => "---").join(" | ") + "\n" : ""));
        for (const r of tb.rows) push(r.join(" | ") + "\n");
        if (tb.truncated) push("(" + tb.row_count + " rows, showing " + tb.rows.length + ")\n");
        blank(); return;
      }
      if (el.shadowRoot) { for (const k of el.shadowRoot.childNodes) { walk(k, ctx); if (stop) return; } return; }
      const block = /^(p|div|section|article|main|header|footer|nav|aside|form|fieldset|figure|figcaption|details|summary|dl|dt|dd|address|tr|caption|legend)$/.test(t) ||
        /^(main|navigation|banner|region|article|list|listitem|dialog)$/.test(role);
      if (block) { if (t === "p" || t === "div" || t === "section") nl(); else blank(); }
      else if (t === "td" || t === "th") push(" ");
      kids();
      if (block) { if (t === "p") blank(); else nl(); }
      if (len > max * 1.5) stop = true;
    }

    walk(root, {});
    let s = out.join("").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").replace(/[ \t]{2,}/g, " ").trim();
    return s;
  }

  // ---- visible text of the viewport (what the user sees), in DOM order, capped
  function visibleText(root, vis, limit) {
    limit = limit || 3000;
    const parts = [];
    let len = 0, seen = 0;
    const doc = root.ownerDocument || document;
    const stack = [root];
    const cache = new WeakMap();
    const okEl = (el) => {
      if (cache.has(el)) return cache.get(el);
      let ok = true;
      if (/^(script|style|noscript|template)$/.test(lower(el))) ok = false;
      else {
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1 || r.bottom < vis[1] || r.top > vis[3] || r.right < vis[0] || r.left > vis[2]) ok = false;
        else { const s = A.style(el); ok = !(s.visibility === "hidden" || s.display === "none" || (s.opacity !== "" && parseFloat(s.opacity) === 0)); }
      }
      cache.set(el, ok);
      return ok;
    };
    while (stack.length && len < limit && seen < 6000) {
      const rootN = stack.pop();
      const w = doc.createTreeWalker(rootN, 5 /* SHOW_ELEMENT | SHOW_TEXT */);
      for (let n = w.nextNode(); n && len < limit && seen < 6000; n = w.nextNode(), seen++) {
        if (n.nodeType === 1) { if (n.shadowRoot) stack.push(n.shadowRoot); continue; }
        const txt = clean(n.nodeValue);
        const pe = n.parentElement;
        if (!txt || !pe || !okEl(pe)) continue;
        parts.push(txt); len += txt.length + 1;
      }
    }
    return parts.join(" ").slice(0, limit);
  }

  // ---- tables
  function isLayoutTable(t) {
    const r = A.explicitRole(t);
    if (r === "table" || r === "grid" || r === "treegrid") return false;
    if (attr(t, "role") === "presentation" || attr(t, "role") === "none") return true;
    if (t.querySelector("th, thead, caption")) return false;
    const rows = t.rows ? t.rows.length : 0;
    if (rows < 2) return true;
    const cols = rows ? Math.max(...Array.from(t.rows).map((r2) => r2.cells.length)) : 0;
    return cols < 2;
  }
  function cellText(c, links) {
    let s = clean(A.contentText(c, { visited: new Set(), labelledby: false }, 1));
    if (!s) s = clean(c.textContent);
    if (links) {
      const a = c.querySelector("a[href]");
      if (a) s += " <" + a.href.slice(0, 160) + ">";
    }
    return s.slice(0, 200);
  }
  function ariaRows(root) {
    const rows = Array.from(root.querySelectorAll('[role="row"]'));
    return rows.map((r) => Array.from(r.querySelectorAll('[role="cell"],[role="gridcell"],[role="columnheader"],[role="rowheader"]'))
      .filter((c) => c.closest('[role="row"]') === r));
  }

  /** opts: {maxRows, maxCols, as:'rows'|'objects', links} -> {caption, headers, rows, row_count, col_count, truncated} */
  function readTable(t, opts) {
    opts = opts || {};
    const maxRows = opts.maxRows || 50, maxCols = opts.maxCols || 30;
    let caption = "", headers = [], grid = [], headerRows = 0;
    if (lower(t) === "table") {
      const cap = t.querySelector(":scope > caption");
      caption = cap ? clean(cap.textContent) : A.nameOf(t, { role: "table" });
      const trs = Array.from(t.rows || []);
      const span = []; // rowspan carry: col -> {left, text}
      for (const tr of trs) {
        const row = [];
        let col = 0;
        const put = (txt, n) => { for (let i = 0; i < n; i++) row[col++] = txt; };
        for (const c of tr.cells) {
          while (span[col] && span[col].left > 0) { row[col] = span[col].text; span[col].left--; col++; }
          const txt = cellText(c, opts.links);
          const cs = Math.max(1, Math.min(+c.colSpan || 1, 20)), rs = Math.max(1, Math.min(+c.rowSpan || 1, 50));
          for (let i = 0; i < cs; i++) { if (rs > 1) span[col + i] = { left: rs - 1, text: txt }; }
          put(txt, cs);
        }
        while (span[col] && span[col].left > 0) { row[col] = span[col].text; span[col].left--; col++; }
        grid.push({ cells: row.map((x) => x || ""), allTh: tr.cells.length > 0 && Array.from(tr.cells).every((c) => lower(c) === "th"), inHead: !!(tr.parentElement && lower(tr.parentElement) === "thead") });
      }
      // headers: thead rows, else the first all-th row
      const head = grid.filter((g) => g.inHead);
      if (head.length) { headers = head[head.length - 1].cells; headerRows = head.length; }
      else if (grid.length && grid[0].allTh) { headers = grid[0].cells; headerRows = 1; }
      grid = grid.slice(headerRows).map((g) => g.cells);
    } else {
      caption = A.nameOf(t, { role: "table" });
      const rs = ariaRows(t);
      const parsed = rs.map((cs) => ({ cells: cs.map((c) => cellText(c, opts.links)), head: cs.length > 0 && cs.every((c) => A.explicitRole(c) === "columnheader") }));
      if (parsed.length && parsed[0].head) { headers = parsed[0].cells; parsed.shift(); }
      grid = parsed.map((p) => p.cells);
    }
    const colCount = Math.max(headers.length, ...grid.map((r) => r.length), 0);
    const cut = (r) => r.slice(0, maxCols);
    const rows = grid.slice(0, maxRows).map(cut);
    const res = { caption: caption.slice(0, 120), headers: cut(headers), rows, row_count: grid.length, col_count: colCount, truncated: grid.length > maxRows || colCount > maxCols };
    if (opts.as === "objects" && headers.length) {
      res.rows = rows.map((r) => { const o = {}; headers.slice(0, maxCols).forEach((h, i) => { o[h || "col" + (i + 1)] = r[i] || ""; }); return o; });
    }
    return res;
  }

  function findTables(root) {
    const out = [];
    const walk = (r) => {
      for (const t of r.querySelectorAll('table, [role="table"], [role="grid"], [role="treegrid"]')) out.push(t);
      const w = (r.ownerDocument || r).createTreeWalker(r, 1);
      for (let n = w.nextNode(); n; n = w.nextNode()) if (n.shadowRoot) walk(n.shadowRoot);
    };
    walk(root);
    return out;
  }

  NS.extract = { v: 2, findMain, render, visibleText, readTable, findTables, isLayoutTable, isNoiseEl, textLen };
})();
