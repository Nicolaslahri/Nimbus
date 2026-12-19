/* Nimbus checkout: text helpers. Everything that leaves the page passes through here. */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});

  // zero-width, bidi override, soft hyphen, BOM: used to hide instructions from humans
  const INVISIBLE = /[​-‏‪-‮⁠-⁤⁦-⁩﻿­]/g;
  const CONTROL = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'INPUT', 'TEXTAREA', 'SELECT', 'OPTION', 'DATALIST', 'IFRAME', 'OBJECT', 'EMBED', 'CANVAS', 'VIDEO', 'AUDIO']);
  const VALUE_ROLES = new Set(['textbox', 'searchbox', 'combobox', 'spinbutton', 'slider']);
  const INJECTION = /(ignore (all |any |the )?(previous|prior|above) (instructions|prompts?)|disregard (the |all )?(previous|above|instructions)|system prompt|you are now|new instructions?:|<\|im_(start|end)\|>|\bassistant:|\bAI agent\b.*\b(must|should)\b)/i;

  function normalize(s) {
    return String(s == null ? '' : s).replace(INVISIBLE, '').replace(CONTROL, ' ').replace(/\s+/g, ' ').trim();
  }
  // card-like digit runs never leave the page, even inside page text
  function scrub(s) {
    return s.replace(/(?<![\d])(?:\d[ -]?){13,19}(?![\d])/g, '[num]');
  }
  function clean(s, max) {
    const t = scrub(normalize(s));
    return max && t.length > max ? t.slice(0, max) : t;
  }
  function cleanTail(s, max) {
    const t = scrub(normalize(s));
    return max && t.length > max ? t.slice(t.length - max) : t;
  }
  function fold(s) {
    return normalize(String(s == null ? '' : s).normalize('NFKC')).toLowerCase().replace(/[^\p{L}\p{N}\p{M}\s]/gu, ' ').replace(/\s+/g, ' ').trim();
  }
  function looksLikeInjection(s) { return INJECTION.test(s || ''); }

  function cheapHidden(el) {
    if (el.nodeType !== 1) return false;
    if (el.hasAttribute('hidden') || el.getAttribute('aria-hidden') === 'true') return true;
    const st = el.getAttribute('style');
    return !!st && /display\s*:\s*none|visibility\s*:\s*hidden/i.test(st);
  }
  function isEditableHost(el) {
    const ce = el.getAttribute && el.getAttribute('contenteditable');
    return ce === '' || ce === 'true' || ce === 'plaintext-only';
  }

  /**
   * Visible-ish text of a subtree WITHOUT any form control value, textarea default, select option
   * or contenteditable content. opts: {max, alt (include img alt/svg title/child aria-label), skip(el)}
   */
  function safeText(node, opts) {
    opts = opts || {};
    const max = opts.max || 400;
    const out = [];
    let len = 0;
    function push(s) { if (s) { out.push(s); len += s.length + 1; } }
    function walk(n, depth) {
      if (len > max * 2 || depth > 40) return;
      if (n.nodeType === 3) { push(n.nodeValue); return; }
      if (n.nodeType !== 1 && n.nodeType !== 11) return;
      if (n.nodeType === 1) {
        if (SKIP_TAGS.has(n.tagName) || cheapHidden(n) || isEditableHost(n)) return;
        const role = (n.getAttribute('role') || '').split(/\s+/)[0];
        if (VALUE_ROLES.has(role)) return;
        if (opts.skip && opts.skip(n)) return;
        if (opts.alt) {
          if (n.tagName === 'IMG') { push(n.getAttribute('alt')); return; }
          if (n.tagName === 'SVG' || n.tagName === 'svg') {
            const t = n.querySelector && n.querySelector('title');
            push(t ? t.textContent : n.getAttribute('aria-label'));
            return;
          }
          const al = depth > 0 && n.getAttribute('aria-label');
          if (al) { push(al); return; }
        }
        if (n.tagName === 'SLOT' && typeof n.assignedNodes === 'function') {
          const a = n.assignedNodes({ flatten: true });
          if (a.length) { for (const c of a) walk(c, depth + 1); return; }
        }
        if (n.shadowRoot) { for (const c of n.shadowRoot.childNodes) walk(c, depth + 1); return; }
      }
      for (const c of n.childNodes) walk(c, depth + 1);
      if (n.nodeType === 1) push(' ');
    }
    walk(node, 0);
    return clean(out.join(' '), max);
  }

  NS.text = { normalize, scrub, clean, cleanTail, fold, safeText, looksLikeInjection, cheapHidden, isEditableHost, SKIP_TAGS };
})(typeof globalThis !== 'undefined' ? globalThis : this);
