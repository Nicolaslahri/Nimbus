/* Nimbus checkout: accessibility-style pass (role, accessible name, states) + label resolution + autocomplete tokens. */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});
  const T = NS.text;
  const D = NS.dom;

  const NAME_FROM_CONTENT = new Set(['button', 'link', 'option', 'tab', 'menuitem', 'menuitemradio', 'menuitemcheckbox', 'radio', 'checkbox', 'switch', 'heading', 'cell', 'columnheader', 'rowheader', 'gridcell', 'treeitem', 'tooltip', 'listitem']);
  const KNOWN_ROLES = new Set(['button', 'link', 'textbox', 'searchbox', 'combobox', 'listbox', 'option', 'radio', 'checkbox', 'switch', 'tab', 'menuitem', 'menuitemradio', 'menuitemcheckbox', 'spinbutton', 'slider', 'radiogroup', 'tablist', 'group', 'dialog', 'alertdialog', 'alert', 'status', 'heading', 'img', 'menu', 'grid', 'row', 'cell', 'toolbar', 'form', 'search']);

  function roleOf(el) {
    const raw = (el.getAttribute('role') || '').toLowerCase().split(/\s+/).filter(Boolean);
    for (const r of raw) if (KNOWN_ROLES.has(r)) return r;
    const tag = el.tagName.toLowerCase();
    switch (tag) {
      case 'a': return el.hasAttribute('href') ? 'link' : 'generic';
      case 'button': case 'summary': return 'button';
      case 'select': return (el.multiple || (el.size || 0) > 1) ? 'listbox' : 'combobox';
      case 'textarea': return 'textbox';
      case 'option': return 'option';
      case 'img': return 'img';
      case 'dialog': return 'dialog';
      case 'form': return 'form';
      case 'fieldset': return 'group';
      case 'tr': return 'row';
      case 'td': return 'cell';
      case 'th': return 'columnheader';
      case 'h1': case 'h2': case 'h3': case 'h4': case 'h5': case 'h6': return 'heading';
      case 'input': {
        const t = (el.getAttribute('type') || 'text').toLowerCase();
        if (['button', 'submit', 'reset', 'image'].includes(t)) return 'button';
        if (t === 'checkbox') return 'checkbox';
        if (t === 'radio') return 'radio';
        if (t === 'range') return 'slider';
        if (t === 'number') return 'spinbutton';
        if (t === 'search') return el.hasAttribute('list') ? 'combobox' : 'searchbox';
        if (t === 'hidden' || t === 'file' || t === 'color') return 'generic';
        return el.hasAttribute('list') ? 'combobox' : 'textbox';
      }
      default:
        if (T.isEditableHost(el)) return 'textbox';
        return 'generic';
    }
  }

  function byId(el, id) {
    const r = D.rootOf(el);
    let t = null;
    if (r && r.getElementById) t = r.getElementById(id);
    if (!t) t = el.ownerDocument.getElementById(id);
    return t;
  }

  const MASKED_STYLE = /disc|circle|square|\bsecurity\b/i;
  function isPassword(el) {
    if (el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'password') return true;
    const cs = D.style(el);
    const ts = cs && (cs.webkitTextSecurity || cs.textSecurity || (cs.getPropertyValue && (cs.getPropertyValue('-webkit-text-security') || cs.getPropertyValue('text-security'))));
    if (ts && MASKED_STYLE.test(ts)) return true;
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    return /(^|\s)(current|new)-password(\s|$)/.test(ac);
  }

  function contentName(el, depth) {
    return T.safeText(el, { max: 160, alt: true });
  }

  function refText(el, ids, depth) {
    const parts = [];
    for (const id of ids.split(/\s+/).filter(Boolean).slice(0, 8)) {
      const t = byId(el, id);
      if (!t) continue;
      const al = t.getAttribute('aria-label');
      parts.push(al ? T.clean(al, 160) : T.safeText(t, { max: 160, alt: true }));
    }
    return T.clean(parts.join(' '), 200);
  }

  function labelElementsFor(el) {
    let list = [];
    try { if (el.labels) list = Array.from(el.labels); } catch (e) { list = []; }
    if (!list.length && el.id) {
      const r = D.rootOf(el);
      try { list = Array.from(r.querySelectorAll('label[for="' + D.attrEsc(el.id) + '"]')); } catch (e) { list = []; }
    }
    if (!list.length) {
      const w = el.closest && el.closest('label');
      if (w && !w.hasAttribute('for')) list = [w];
    }
    return list;
  }

  /** Accessible name, simplified accname 1.1. Never reads a form control's value. */
  function accessibleName(el, force) {
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = refText(el, lb); if (t) return { name: t, source: 'aria-labelledby' }; }
    const al = el.getAttribute('aria-label');
    if (al && T.normalize(al)) return { name: T.clean(al, 160), source: 'aria-label' };
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && ['button', 'submit', 'reset'].includes(type)) {
      const v = el.getAttribute('value');
      const d = type === 'submit' ? 'Submit' : type === 'reset' ? 'Reset' : '';
      return { name: T.clean(v || d, 160), source: 'value-attr' };
    }
    if (tag === 'input' && type === 'image') return { name: T.clean(el.getAttribute('alt') || el.getAttribute('value') || '', 160), source: 'alt' };
    if (tag === 'img') return { name: T.clean(el.getAttribute('alt') || '', 160), source: 'alt' };
    if (['input', 'select', 'textarea', 'meter', 'progress', 'output'].includes(tag) || (tag === 'button' && labelElementsFor(el).length)) {
      const ls = labelElementsFor(el);
      if (ls.length) {
        const t = T.clean(ls.map((l) => T.safeText(l, { max: 160, alt: true })).join(' '), 200);
        if (t) return { name: t, source: 'label' };
      }
    }
    if (tag === 'fieldset') { const lg = el.querySelector(':scope > legend'); if (lg) return { name: T.safeText(lg, { max: 160 }), source: 'legend' }; }
    const role = roleOf(el);
    if (force || NAME_FROM_CONTENT.has(role) || tag === 'label' || tag === 'summary' || tag === 'a' || tag === 'button' || tag === 'legend') {
      const t = contentName(el);
      if (t) return { name: t, source: 'content' };
    }
    const ti = el.getAttribute('title');
    if (ti && T.normalize(ti)) return { name: T.clean(ti, 160), source: 'title' };
    const ph = el.getAttribute('placeholder');
    if (ph && T.normalize(ph)) return { name: T.clean(ph, 160), source: 'placeholder' };
    if (tag === 'svg') { const t = el.querySelector('title'); if (t) return { name: T.clean(t.textContent, 160), source: 'svg-title' }; }
    return { name: '', source: 'none' };
  }

  function boolAttr(el, name) {
    const v = el.getAttribute(name);
    if (v === 'true') return true;
    if (v === 'false') return false;
    if (v === 'mixed') return 'mixed';
    return null;
  }

  function states(el) {
    const tag = el.tagName;
    const type = (el.getAttribute('type') || '').toLowerCase();
    let checked = boolAttr(el, 'aria-checked');
    if (tag === 'INPUT' && (type === 'checkbox' || type === 'radio')) checked = !!el.checked;
    const pressed = boolAttr(el, 'aria-pressed');
    const selected = boolAttr(el, 'aria-selected');
    const current = el.getAttribute('aria-current');
    return {
      checked, pressed, selected,
      current: current && current !== 'false' ? current : null,
      expanded: boolAttr(el, 'aria-expanded'),
      haspopup: el.getAttribute('aria-haspopup') || null,
      controls: el.getAttribute('aria-controls') || null,
      required: el.hasAttribute('required') || el.getAttribute('aria-required') === 'true',
      invalid: el.getAttribute('aria-invalid') === 'true',
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      readonly: el.hasAttribute('readonly') || el.getAttribute('aria-readonly') === 'true',
      busy: el.getAttribute('aria-busy') === 'true',
    };
  }

  /** a11y record for one element. */
  function describe(el, force) {
    const nm = accessibleName(el, force);
    const st = states(el);
    return {
      role: roleOf(el), name: nm.name, name_source: nm.source,
      is_password: isPassword(el),
      pressed: st.pressed, checked: st.checked, selected: st.selected, current: st.current,
      expanded: st.expanded, haspopup: st.haspopup, controls: st.controls,
      required: st.required, invalid: st.invalid,
      hidden: el.getAttribute('aria-hidden') === 'true',
    };
  }

  // ----- labels ---------------------------------------------------------------
  const CONTROL_SEL = 'input,select,textarea,button,[contenteditable],[role=textbox],[role=combobox]';
  const hasControl = (n) => n.nodeType === 1 && (n.matches(CONTROL_SEL) || !!n.querySelector(CONTROL_SEL));

  function labelForText(el) {
    const ls = labelElementsFor(el);
    if (!ls.length) return { forText: '', wrapText: '' };
    let forT = '', wrapT = '';
    for (const l of ls) {
      const t = T.safeText(l, { max: 160 });
      if (!t) continue;
      if (l.contains(el)) wrapT = wrapT || t; else forT = forT || t;
    }
    return { forText: forT, wrapText: wrapT };
  }

  function precedingText(el) {
    let cur = el;
    for (let level = 0; level < 3 && cur; level++) {
      let sib = cur.previousSibling, steps = 0;
      while (sib && steps++ < 4) {
        if (sib.nodeType === 3) {
          const t = T.cleanTail(sib.nodeValue, 100);
          if (t) return t;
        } else if (sib.nodeType === 1) {
          if (sib.tagName === 'LABEL' && sib.htmlFor && sib.htmlFor !== el.id) return '';
          if (!hasControl(sib) && !T.cheapHidden(sib)) {
            const t = T.cleanTail(T.safeText(sib, { max: 160 }), 100);
            if (t) return t;
          } else if (hasControl(sib)) return '';
        }
        sib = sib.previousSibling;
      }
      const p = cur.parentElement;
      if (!p || p.tagName === 'FORM' || p.tagName === 'BODY') break;
      // only climb if the parent wraps just this control (plus whitespace/decoration)
      if (p.querySelectorAll(CONTROL_SEL).length > 1) break;
      cur = p;
    }
    return '';
  }

  function siblingBlockText(el) {
    let cur = el;
    for (let level = 0; level < 3 && cur; level++) {
      const prev = cur.previousElementSibling;
      if (prev && !hasControl(prev) && !T.cheapHidden(prev)) {
        const t = T.safeText(prev, { max: 120 });
        if (t && t.length <= 100) return t;
      }
      const p = cur.parentElement;
      if (!p || p.tagName === 'FORM' || p.tagName === 'BODY') break;
      if (p.querySelectorAll(CONTROL_SEL).length > 1) break;
      cur = p;
    }
    return '';
  }

  function describedText(el) {
    const ids = el.getAttribute('aria-describedby');
    return ids ? refText(el, ids) : '';
  }

  function resolveLabel(el, ctx) {
    const all = {};
    const lt = labelForText(el);
    if (lt.forText) all.for = lt.forText;
    if (lt.wrapText) all.wrap = lt.wrapText;
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = refText(el, lb); if (t) all.labelledby = t; }
    const al = el.getAttribute('aria-label');
    if (al && T.normalize(al)) all.aria_label = T.clean(al, 160);
    if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
      const ti = el.getAttribute('title');
      if (ti && T.normalize(ti)) all.frame_title = T.clean(ti, 160);
    } else {
      const pt = precedingText(el); if (pt) all.preceding = pt;
      const sb = siblingBlockText(el); if (sb) all.sibling = sb;
    }
    const ph = el.getAttribute('placeholder');
    if (ph && T.normalize(ph)) all.placeholder = T.clean(ph, 160);
    const ti = el.getAttribute('title');
    if (ti && T.normalize(ti)) all.title = T.clean(ti, 160);
    const order = ['for', 'wrap', 'labelledby', 'aria_label', 'frame_title', 'preceding', 'sibling', 'placeholder', 'title'];
    let label = '', source = 'none';
    for (const k of order) if (all[k]) { label = all[k]; source = k; break; }
    return { label: T.clean(label, 160), source, all };
  }

  // ----- autocomplete (WHATWG HTML 4.10.18.7) ---------------------------------------
  const AC_FIELDS = new Set(['name', 'honorific-prefix', 'given-name', 'additional-name', 'family-name', 'honorific-suffix', 'nickname', 'username', 'new-password', 'current-password', 'one-time-code', 'organization-title', 'organization', 'street-address', 'address-line1', 'address-line2', 'address-line3', 'address-level4', 'address-level3', 'address-level2', 'address-level1', 'country', 'country-name', 'postal-code', 'cc-name', 'cc-given-name', 'cc-additional-name', 'cc-family-name', 'cc-number', 'cc-exp', 'cc-exp-month', 'cc-exp-year', 'cc-csc', 'cc-type', 'transaction-currency', 'transaction-amount', 'language', 'bday', 'bday-day', 'bday-month', 'bday-year', 'sex', 'url', 'photo', 'tel', 'tel-country-code', 'tel-national', 'tel-area-code', 'tel-local', 'tel-local-prefix', 'tel-local-suffix', 'tel-extension', 'email', 'impp']);
  const AC_CONTACT_FIELDS = new Set(['tel', 'tel-country-code', 'tel-national', 'tel-area-code', 'tel-local', 'tel-local-prefix', 'tel-local-suffix', 'tel-extension', 'email', 'impp']);
  const AC_CONTACT = new Set(['home', 'work', 'mobile', 'fax', 'pager']);

  function parseAutocomplete(raw) {
    const tokens = String(raw || '').toLowerCase().split(/\s+/).filter(Boolean);
    const out = { tokens, section: null, address_kind: null, contact_kind: null, field: null, webauthn: false, off: false, on: false, valid: false };
    if (!tokens.length) return out;
    if (tokens.length === 1 && tokens[0] === 'off') { out.off = true; out.valid = true; return out; }
    if (tokens.length === 1 && tokens[0] === 'on') { out.on = true; out.valid = true; return out; }
    let i = 0;
    let ok = true;
    if (tokens[i] && tokens[i].startsWith('section-')) { out.section = tokens[i]; i++; }
    if (tokens[i] === 'shipping' || tokens[i] === 'billing') { out.address_kind = tokens[i]; i++; }
    if (AC_CONTACT.has(tokens[i]) && AC_CONTACT_FIELDS.has(tokens[i + 1])) { out.contact_kind = tokens[i]; i++; }
    if (AC_FIELDS.has(tokens[i])) { out.field = tokens[i]; i++; } else ok = false;
    if (tokens[i] === 'webauthn') { out.webauthn = true; i++; }
    if (i !== tokens.length) ok = false;
    out.valid = ok && !!out.field;
    if (!out.field) {
      // lenient recovery: first known field token anywhere (sites often misorder)
      for (const t of tokens) if (AC_FIELDS.has(t)) { out.field = t; break; }
      out.webauthn = out.webauthn || tokens.includes('webauthn');
    }
    return out;
  }

  NS.a11y = { roleOf, accessibleName, describe, states, isPassword, resolveLabel, describedText, parseAutocomplete, labelElementsFor, byId, refText };
})(typeof globalThis !== 'undefined' ? globalThis : this);
