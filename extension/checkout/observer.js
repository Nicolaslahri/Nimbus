/* Nimbus checkout: per-frame observer. Emits a FormGraph (see README). VALUES ARE NEVER EMITTED. */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});
  const T = NS.text, D = NS.dom, A = NS.a11y;

  const MAX_NODES = 700;
  const CAPTCHA_FRAME = /(recaptcha|hcaptcha|turnstile|challenges\.cloudflare|arkoselabs|funcaptcha|geetest|captcha)/i;
  const CAPTCHA_EL = '.g-recaptcha,.h-captcha,.cf-turnstile,[data-sitekey]';
  const OTP_RE = /\b(otp|one[\s-]?time|verification\s*code|security\s*code|pass\s*code|2fa|mfa|sms\s*code|auth(entication)?\s*code|login\s*code)\b|ओटीपी|सत्यापन\s*कोड|वेरिफिकेशन\s*कोड|वन\s*टाइम/i;
  const TOTAL_RE = /\b(grand\s*total|order\s*total|bill\s*total|total(\s*(amount|payable|price|due|to\s*pay))?|amount\s*(payable|due|to\s*pay)|to\s*pay|net\s*payable|you\s*pay|pay\s*amount|balance\s*due|sub\s*total|item\s*total)\b|कुल(\s*राशि|\s*भुगतान)?|देय\s*राशि|भुगतान\s*राशि/i;
  const AMOUNT_RE = /(?:₹|rs\.?|inr|\$|€|£|usd|eur|gbp|रु\.?|रुपये)\s*[\d०-९][\d०-९,.]*|[\d०-९][\d०-९,]*(?:\.[\d०-९]{1,2})?\s*(?:₹|rs\b\.?|inr|usd|eur|gbp|रु\b|रुपये)/i;
  const SELECTED_CLASS = /(^|[\s_-])(selected|active|checked|chosen|is-active|is-selected|current|picked)($|[\s_-])/i;
  const CLICK_TAGS = new Set(['DIV', 'SPAN', 'LI', 'P', 'IMG', 'svg', 'SVG', 'I', 'B', 'STRONG', 'TD', 'SECTION', 'ARTICLE', 'FIGURE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'EM', 'SMALL', 'LABEL']);
  const CHOICE_ROLES = new Set(['radio', 'checkbox', 'switch', 'option', 'tab', 'menuitemradio', 'menuitemcheckbox']);
  const FIELD_ROLES = new Set(['textbox', 'searchbox', 'combobox', 'spinbutton', 'slider']);
  const CLICK_ROLES = new Set(['button', 'link', 'menuitem']);
  const TILE_CLASS = /(^|[\s_-])(plan|card|tile|seat|option|chip|swatch|cat|slot|pill|variant|choice|opt|size|colou?r|sku)s?($|[\s_-])/i;
  const QR_RE = /(^|[^a-z])qr([^a-z]|$)/i;
  const NESTED_INTERACTIVE = 'button,a[href],input,select,textarea,[role=button],[role=link]';

  function numAttr(el, n) { const v = el.getAttribute(n); if (v === null || v === '') return null; const x = parseInt(v, 10); return isNaN(x) ? null : x; }
  function safeUrl(raw, doc) { try { return new URL(raw, doc.baseURI); } catch (e) { return null; } }
  function urlSummary(raw, doc, ownOrigin) {
    if (!raw) return null;
    const t = String(raw).trim();
    if (/^javascript:/i.test(t)) return { scheme: 'javascript' };
    if (t === '#' || t.startsWith('#')) return { scheme: 'hash' };
    const u = safeUrl(t, doc);
    if (!u) return null;
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return { scheme: u.protocol.replace(':', '') };
    return { origin: u.origin, path: u.pathname, external: u.origin !== ownOrigin };
  }
  const rnd = (n) => Math.round(n * 10) / 10;

  function repeated(el) {
    const p = el.parentElement; if (!p) return false;
    let n = 0;
    for (const c of p.children) { if (c.tagName === el.tagName && c.getAttribute('class') === el.getAttribute('class')) n++; }
    return n >= 2;
  }
  function dataHint(el) {
    for (const a of el.attributes) if (/^data-(seat|type|value|id|name|plan|option|slot)$/.test(a.name) && a.value) return T.clean(a.name.slice(5) + ' ' + a.value, 60);
    return '';
  }

  function createObserver(win, deps) {
    deps = deps || {};
    const doc = win.document;
    const state = { epoch: 0, registry: new Map(), groups: new Map(), last: null, frameId: deps.frameId == null ? null : deps.frameId, lastCtx: null };
    const clock = deps.now || (() => Date.now());

    function remember(nid, el) { state.registry.set(nid, typeof WeakRef === 'function' ? new WeakRef(el) : { deref: () => el }); }

    function resolve(nid) {
      const ref = state.registry.get(nid);
      const el = ref && ref.deref();
      if (el && el.isConnected) return el;
      const fp = D.framePathOf(win);
      const again = D.resolveNid(nid, doc, fp, deps);
      if (again) remember(nid, again);
      return again;
    }

    function nearby(el, a11yInfo) {
      const bits = [];
      const d = A.describedText(el); if (d) bits.push(d);
      const nx = el.nextElementSibling;
      if (nx && !nx.matches('input,select,textarea,button,label') && !nx.querySelector('input,select,textarea,button')) {
        const t = T.safeText(nx, { max: 70 }); if (t && t.length <= 70) bits.push(t);
      }
      const p = el.parentElement;
      if (p && p.tagName !== 'FORM' && p.tagName !== 'BODY' && p.tagName !== 'HTML') {
        if (p.querySelectorAll('input,select,textarea').length <= 2) { const t = T.safeText(p, { max: 80 }); if (t) bits.push(t); }
      }
      const uniq = [];
      for (const b of bits) if (!uniq.some((u) => u.includes(b) || b.includes(u))) uniq.push(b);
      return T.clean(uniq.join(' | '), 80);
    }

    function hasValueOf(el, tag, type) {
      try {
        if (tag === 'INPUT') {
          if (type === 'checkbox' || type === 'radio') return { has: false, len: 0 };
          const n = (el.value || '').length; return { has: n > 0, len: Math.min(n, 512) };
        }
        if (tag === 'TEXTAREA') { const n = (el.value || '').length; return { has: n > 0, len: Math.min(n, 4096) }; }
        if (tag === 'SELECT') { const v = el.value; return { has: v !== '' && v != null && el.selectedIndex >= 0, len: 0 }; }
        if (T.isEditableHost(el) || FIELD_ROLES.has((el.getAttribute('role') || '').toLowerCase())) {
          const n = (el.textContent || '').trim().length; return { has: n > 0, len: Math.min(n, 512) };
        }
      } catch (e) { /* ignore */ }
      return { has: false, len: 0 };
    }

    function classClass(el) {
      const c = el.getAttribute('class');
      return !!c && SELECTED_CLASS.test(c);
    }

    function observe(opts) {
      opts = opts || {};
      state.epoch++;
      const ctx = { layout: D.layoutAvailable(doc), cache: new Map(), uniq: new Map() };
      const framePath = D.framePathOf(win);
      const frameOrigin = D.ownFrameOrigin(win);
      const { elements, stats } = D.collectElements(doc, deps);
      state.registry = new Map();
      const nodes = [];
      const byEl = new Map();
      const interactive = new Set();
      const formInfos = new Map();
      const counters = { hidden_inputs: 0, hidden_text_nodes: 0, hidden_injection: false };
      let langRoot = doc.documentElement.getAttribute('lang') || '';

      const nidOf = (el) => D.buildNid(framePath, el, ctx);
      const langOf = (el) => { const l = el.closest && el.closest('[lang]'); return (l && l.getAttribute('lang')) || langRoot || null; };

      function formOf(el) {
        const f = el.form || (el.closest && el.closest('form'));
        if (!f) return null;
        let info = formInfos.get(f);
        if (!info) {
          const act = urlSummary(f.getAttribute('action'), doc, frameOrigin);
          info = { nid: nidOf(f), id: f.getAttribute('id') || null, name: f.getAttribute('name') || null, method: (f.getAttribute('method') || 'get').toLowerCase(), action: act, label: T.clean(f.getAttribute('aria-label') || '', 100), n_fields: 0, has_password: false, has_submit: false, kinds: {}, autocomplete_off: f.getAttribute('autocomplete') === 'off', hidden_fields: f.querySelectorAll('input[type=hidden]').length, target: f.getAttribute('target') || null, auto_submit_hint: /submit/i.test((doc.body && doc.body.getAttribute('onload')) || '') || /submit/i.test(f.getAttribute('onload') || '') };
          formInfos.set(f, info);
        }
        return info;
      }

      function makeNode(el, kind, extra) {
        const tag = el.tagName.toLowerCase();
        const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag === 'select' ? 'select' : tag === 'textarea' ? 'textarea' : T.isEditableHost(el) ? 'contenteditable' : null;
        const a = A.describe(el, kind === 'button' || kind === 'choice');
        const vis = D.visibility(el, ctx);
        const nid = nidOf(el);
        const nativeCtl = tag === 'input' || tag === 'select' || tag === 'textarea';
        const lab = (kind === 'field' || kind === 'choice' || kind === 'file') && (nativeCtl || !a.name) ? A.resolveLabel(el, ctx) : null;
        const own = a.name;
        const acRaw = el.getAttribute('autocomplete');
        const ac = A.parseAutocomplete(acRaw);
        const vl = hasValueOf(el, el.tagName, type);
        const form = formOf(el);
        const r = ctx.layout ? D.rectOf(el) : null;
        const rawLabel = lab ? (lab.label || own) : own;
        const n = {
          nid, kind, frame_path: framePath, role: a.role, tag, input_type: type,
          autocomplete: ac.tokens, autocomplete_parsed: ac,
          name: T.clean(el.getAttribute('name') || '', 80) || null,
          ident: T.clean(el.getAttribute('id') || '', 80) || null,
          label: T.clean(rawLabel, 160), label_source: lab ? lab.source : a.name_source,
          label_all: lab ? lab.all : null,
          placeholder: T.clean(el.getAttribute('placeholder') || '', 120) || null,
          aria: T.clean(el.getAttribute('aria-label') || (el.getAttribute('aria-labelledby') ? A.refText(el, el.getAttribute('aria-labelledby')) : ''), 160) || null,
          title: T.clean(el.getAttribute('title') || '', 120) || null,
          nearby: kind === 'field' || kind === 'choice' ? nearby(el) : '',
          pattern: el.getAttribute('pattern') ? T.clean(el.getAttribute('pattern'), 80) : null,
          maxlength: numAttr(el, 'maxlength'),
          inputmode: (el.getAttribute('inputmode') || '').toLowerCase() || null,
          readonly: el.hasAttribute('readonly') || el.getAttribute('aria-readonly') === 'true',
          disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true' || (el.matches && el.matches(':disabled')),
          visible: vis.visible, hidden_reason: vis.reason, offscreen: vis.offscreen, zero_size: vis.zero_size, opacity0: vis.opacity0, pointer_blocked: vis.blocked,
          in_shadow: D.inShadow(el), frame_origin: frameOrigin,
          options: [], checked: null, selected: null,
          rect: r ? { x: rnd(r.x), y: rnd(r.y), w: rnd(r.w), h: rnd(r.h) } : null,
          has_value: vl.has, value_len: vl.len, lang: langOf(el),
          text: '',
          is_password: a.is_password, required: a.required, invalid: a.invalid,
          pressed: a.pressed, expanded: a.expanded, haspopup: a.haspopup, controls: a.controls,
          class_selected: classClass(el),
          testid: T.clean(el.getAttribute('data-testid') || el.getAttribute('data-test') || el.getAttribute('data-qa') || el.getAttribute('data-cy') || el.getAttribute('data-automation-id') || '', 60) || null,
          form: form ? form.nid : null, form_action: null, href: null, formaction: null,
          group: null, otp_hint: null, in_modal: null,
          a11y: { role: a.role, name: a.name, name_source: a.name_source, is_password: a.is_password, hidden: a.hidden },
        };
        if (form) {
          n.form_action = form.action;
          form.n_fields += kind === 'field' ? 1 : 0;
          form.kinds[kind] = (form.kinds[kind] || 0) + 1;
          if (a.is_password) form.has_password = true;
          if (kind === 'button' && (type === 'submit' || (tag === 'button' && (el.getAttribute('type') || 'submit').toLowerCase() === 'submit'))) form.has_submit = true;
        }
        // checked/selected state
        if (kind === 'choice') {
          if (tag === 'input') n.checked = !!el.checked;
          else if (a.checked !== null) n.checked = a.checked;
          else if (a.pressed !== null) n.checked = a.pressed;
          if (a.selected !== null) n.selected = a.selected;
          else if (tag === 'option') n.selected = !!el.selected;
          else if (a.current) n.selected = true;
        }
        if (tag === 'select') {
          n.multiple = !!el.multiple;
          const opts2 = [];
          for (const o of Array.from(el.options || []).slice(0, 150)) opts2.push(T.clean(o.label || o.textContent, 60));
          n.options = opts2;
        } else if (tag === 'input' && el.list) {
          n.options = Array.from(el.list.options || []).slice(0, 60).map((o) => T.clean(o.label || o.value, 60));
        }
        if (tag === 'a') n.href = urlSummary(el.getAttribute('href'), doc, frameOrigin);
        const fa = el.getAttribute('formaction'); if (fa) n.formaction = urlSummary(fa, doc, frameOrigin);
        if (kind === 'button' || kind === 'choice') n.text = T.clean(own, 80);
        if (type === 'file') { n.accept = T.clean(el.getAttribute('accept') || '', 80) || null; n.multiple = !!el.multiple; }
        if (extra) Object.assign(n, extra);
        return n;
      }

      function push(el, kind, extra) {
        const n = makeNode(el, kind, extra);
        nodes.push(n);
        byEl.set(el, n);
        remember(n.nid, el);
        if (kind === 'button' || kind === 'choice' || kind === 'field') interactive.add(el);
        return n;
      }

      function anyAncestorInteractive(el) {
        let c = D.parentComposed(el), i = 0;
        while (c && i++ < 8) { if (interactive.has(c)) return true; c = D.parentComposed(c); }
        return false;
      }

      // ---- classify elements -------------------------------------------------------------
      const frameEls = [];
      for (const el of elements) {
        const tag = el.tagName;
        const lower = tag.toLowerCase();
        if (lower === 'script' || lower === 'style' || lower === 'noscript' || lower === 'template' || lower === 'head' || lower === 'meta' || lower === 'link' || lower === 'title' || lower === 'option' || lower === 'optgroup' || lower === 'datalist' || lower === 'br' || lower === 'path') continue;
        const role = (el.getAttribute('role') || '').toLowerCase().split(/\s+/)[0];

        // hidden text bookkeeping (injection signal), cheap and bounded
        if (counters.hidden_text_nodes < 200) {
          for (const c of el.childNodes) {
            if (c.nodeType === 3 && c.nodeValue.trim().length >= 20) {
              const v = D.visibility(el, ctx);
              if (!v.visible) { counters.hidden_text_nodes++; if (T.looksLikeInjection(c.nodeValue)) counters.hidden_injection = true; }
              break;
            }
          }
        }

        if (lower === 'iframe' || lower === 'frame') { frameEls.push(el); continue; }
        if (lower === 'input') {
          const t = (el.getAttribute('type') || 'text').toLowerCase();
          if (t === 'hidden') { counters.hidden_inputs++; continue; }
          if (t === 'file') { push(el, 'file'); continue; }
          if (t === 'checkbox' || t === 'radio') { push(el, 'choice'); continue; }
          if (t === 'button' || t === 'submit' || t === 'reset' || t === 'image') { push(el, 'button'); continue; }
          push(el, 'field'); continue;
        }
        if (lower === 'textarea' || lower === 'select') { push(el, 'field'); continue; }
        if (el.matches(CAPTCHA_EL)) { push(el, 'captcha'); continue; }
        if (T.isEditableHost(el)) { push(el, 'field'); continue; }
        if (FIELD_ROLES.has(role)) { push(el, 'field'); continue; }
        const hasState = el.hasAttribute('aria-pressed') || el.hasAttribute('aria-checked') || el.hasAttribute('aria-selected');
        if (CHOICE_ROLES.has(role) || (hasState && role !== 'option' && !FIELD_ROLES.has(role) && role !== 'tablist')) {
          push(el, 'choice'); continue;
        }
        if (lower === 'button' || lower === 'summary' || CLICK_ROLES.has(role) || (lower === 'a' && el.hasAttribute('href'))) {
          // a button that only opens a listbox is a combobox trigger: still a button, haspopup tells the engine
          push(el, 'button'); continue;
        }
        if (/^h[1-4]$/.test(lower) || role === 'heading' || lower === 'legend' || role === 'alert' || role === 'status' || role === 'alertdialog') {
          const tx = T.safeText(el, { max: 200 });
          if (tx) push(el, 'text', { text: tx, label: tx.slice(0, 160) });
          continue;
        }
        // QR codes and captcha images (UPI QR handoff, captcha handoff); text only, never solved or decoded
        if (lower === 'img' || lower === 'canvas' || lower === 'svg') {
          const hay = [el.getAttribute('alt'), el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('id'), el.getAttribute('class')].filter(Boolean).join(' ');
          if (/captcha/i.test(hay) && !el.closest('a,button')) { push(el, 'captcha', { label: T.clean(el.getAttribute('alt') || el.getAttribute('aria-label') || 'captcha image', 80), text: 'captcha image' }); continue; }
          if (QR_RE.test(hay) && !el.closest('a,button')) { push(el, 'text', { role: 'img', qr: true, text: T.clean(el.getAttribute('alt') || el.getAttribute('aria-label') || el.getAttribute('title') || 'QR code', 80), label: 'QR code' }); continue; }
        }
        // generic clickable (div/span with handler or pointer cursor)
        if (CLICK_TAGS.has(tag) && !(lower === 'label') && !el.closest('label') && !anyAncestorInteractive(el)) {
          let clickable = el.hasAttribute('onclick') || (numAttr(el, 'tabindex') !== null && numAttr(el, 'tabindex') >= 0);
          if (!clickable) {
            const cs = D.style(el);
            if (cs && cs.cursor === 'pointer') {
              const pc = D.parentComposed(el);
              const pcs = pc ? D.style(pc) : null;
              clickable = !(pcs && pcs.cursor === 'pointer');
            }
          }
          if (clickable && !el.querySelector(NESTED_INTERACTIVE)) {
            const nm = A.accessibleName(el, true).name;
            if (nm && nm.length <= 80) { push(el, 'button', { role: 'button', generic_clickable: true }); continue; }
          }
          // weak: repeated tiles (plans, seats, cards) with a class hint but no handler we can see (handlers are often delegated)
          if (!clickable && TILE_CLASS.test(el.getAttribute('class') || '') && repeated(el) && !el.querySelector(NESTED_INTERACTIVE)) {
            const nm = A.accessibleName(el, true).name;
            if (nm && nm.length <= 80) { push(el, 'button', { role: 'button', generic_clickable: true, weak_clickable: true }); continue; }
          }
        }
        if (lower === 'a' && !el.hasAttribute('href') && !anyAncestorInteractive(el) && (el.getAttribute('class') || el.getAttribute('title') || Array.from(el.attributes).some((x) => x.name.startsWith('data-'))) && !el.querySelector(NESTED_INTERACTIVE)) {
          const nm = A.accessibleName(el, true).name || dataHint(el);
          if (nm && nm.length <= 80) { push(el, 'button', { role: 'button', label: nm, text: nm, generic_clickable: true, weak_clickable: true }); continue; }
        }
      }

      // ---- frames ---------------------------------------------------------------------------
      const frames = [];
      frameEls.forEach((el, i) => {
        let idx = -1;
        try { for (let k = 0; k < win.frames.length; k++) if (win.frames[k] === el.contentWindow) { idx = k; break; } } catch (e) { idx = -1; }
        if (idx < 0) idx = i;
        const src = el.getAttribute('src') || '';
        const u = src ? safeUrl(src, doc) : null;
        const srcOrigin = u && (u.protocol === 'http:' || u.protocol === 'https:') ? u.origin : (el.hasAttribute('srcdoc') ? 'srcdoc' : (src ? 'unknown' : 'about:blank'));
        const title = T.clean(el.getAttribute('title') || el.getAttribute('aria-label') || '', 160);
        const isCaptcha = CAPTCHA_FRAME.test((u && u.hostname + u.pathname) || '') || /captcha|i'?m not a robot/i.test(title);
        const vis = D.visibility(el, ctx);
        const nodeKind = isCaptcha ? 'captcha' : 'frame';
        const n = push(el, nodeKind, {
          label: title, text: title, frame_index: idx, child_frame_path: framePath ? framePath + '.' + idx : String(idx),
          src_origin: srcOrigin, src_path: u ? u.pathname : null, same_origin_src: srcOrigin === frameOrigin, sandboxed: el.hasAttribute('sandbox'), frame_name: T.clean(el.getAttribute('name') || '', 60) || null,
        });
        frames.push({ nid: n.nid, index: idx, child_frame_path: n.child_frame_path, src_origin: srcOrigin, title, visible: vis.visible, captcha: isCaptcha, sandboxed: n.sandboxed, rect: n.rect });
      });

      // ---- totals / rows ------------------------------------------------------------------
      const totalEls = [];
      for (const el of elements) {
        const tg = el.tagName;
        if (tg === 'SCRIPT' || tg === 'STYLE' || tg === 'OPTION' || tg === 'NOSCRIPT') continue;
        let hit = false;
        for (const c of el.childNodes) { if (c.nodeType === 3 && c.nodeValue.length < 80 && TOTAL_RE.test(c.nodeValue)) { hit = true; break; } }
        if (!hit) continue;
        let cur = el, levels = 0, found = null;
        while (cur && levels++ < 3 && cur.tagName !== 'BODY' && cur.tagName !== 'FORM') {
          const t = T.safeText(cur, { max: 140 });
          if (t.length <= 120 && AMOUNT_RE.test(t)) { found = { el: cur, t }; break; }
          if (t.length > 120) break;
          cur = cur.parentElement;
        }
        if (found && !totalEls.some((x) => x.el === found.el)) totalEls.push(found);
      }
      for (const f of totalEls) {
        if (totalEls.some((o) => o.el !== f.el && f.el.contains(o.el))) continue; // keep innermost
        if (byEl.has(f.el)) continue;
        const sub = /sub\s*total|item\s*total/i.test(f.t);
        push(f.el, 'total', { text: f.t, label: f.t, total_kind: sub ? 'sub' : 'grand' });
      }
      if (opts.rows) {
        for (const el of elements) {
          const tg = el.tagName;
          if (!(tg === 'TR' || tg === 'LI' || el.getAttribute('role') === 'row' || tg === 'DT')) continue;
          if (byEl.has(el)) continue;
          let t = T.safeText(el, { max: 170 });
          if (tg === 'DT' && el.nextElementSibling && el.nextElementSibling.tagName === 'DD') t = T.clean(t + ' ' + T.safeText(el.nextElementSibling, { max: 100 }), 170);
          if (t && t.length <= 160 && AMOUNT_RE.test(t)) push(el, 'text', { role: 'row', text: t, label: t });
        }
      }

      // ---- modal scope ----------------------------------------------------------------------
      let modalEl = null;
      for (const el of elements) {
        const r = (el.getAttribute('role') || '').toLowerCase();
        const isModal = (el.tagName === 'DIALOG' && el.hasAttribute('open')) || ((r === 'dialog' || r === 'alertdialog') && el.getAttribute('aria-modal') === 'true') || (el.getAttribute('aria-modal') === 'true');
        if (isModal && D.visibility(el, ctx).visible) modalEl = el;
      }
      const composedContains = (anc, el) => { let c = el, i = 0; while (c && i++ < 200) { if (c === anc) return true; c = D.parentComposed(c); } return false; };
      let modal = null;
      if (modalEl) {
        modal = { nid: nidOf(modalEl), label: T.clean(A.accessibleName(modalEl).name || T.safeText(modalEl.querySelector('h1,h2,h3,[role=heading]') || modalEl, { max: 80 }), 100) };
        for (const [el, n] of byEl) n.in_modal = composedContains(modalEl, el);
      }

      // ---- OTP hints and groups --------------------------------------------------------------
      const groups = [];
      const fieldNodes = nodes.filter((n) => n.kind === 'field');
      const otpGroupedNids = new Set();
      const byParent = new Map();
      for (const n of fieldNodes) {
        if (n.maxlength !== 1 || n.tag !== 'input' || !['text', 'tel', 'number', 'password', 'email'].includes(n.input_type)) continue;
        const el = interactiveEl(n.nid);
        let key = el.parentElement;
        if (key && key.querySelectorAll('input,select,textarea').length === 1 && key.parentElement) key = key.parentElement;
        if (!key) continue;
        if (!byParent.has(key)) byParent.set(key, []);
        byParent.get(key).push(n);
      }
      let gi = 0;
      for (const [key, list] of byParent) {
        if (list.length < 4 || list.length > 10) continue;
        const id = 'g:otp:' + gi++;
        let length = list.length;
        const m = /of\s+(\d{1,2})/i.exec(list[0].aria || list[0].label || '');
        if (m) length = Math.max(length, parseInt(m[1], 10));
        list.forEach((n, i) => { n.otp_hint = 'box'; n.group = id; n.otp_index = i; otpGroupedNids.add(n.nid); });
        groups.push({ id, kind: 'otp', layout: 'boxes', nids: list.map((n) => n.nid), length, label: T.clean(list[0].nearby || '', 80), secret_boxes: list.some((n) => n.is_password) });
      }
      for (const n of fieldNodes) {
        if (otpGroupedNids.has(n.nid) || n.tag !== 'input' && n.tag !== 'textarea') continue;
        const hay = [n.name, n.ident, n.label, n.placeholder, n.aria, n.title].filter(Boolean).join(' ');
        const ac = n.autocomplete_parsed;
        const acOtp = ac && ac.field === 'one-time-code';
        const textHit = OTP_RE.test(hay.replace(/[_-]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2'));
        const shapeOk = (n.maxlength !== null && n.maxlength >= 4 && n.maxlength <= 8) || n.inputmode === 'numeric' || n.input_type === 'tel' || n.input_type === 'number' || acOtp;
        if (acOtp || (textHit && shapeOk)) {
          const id = 'g:otp:' + gi++;
          n.otp_hint = 'single'; n.group = id;
          groups.push({ id, kind: 'otp', layout: 'single', nids: [n.nid], length: n.maxlength, label: n.label });
        }
      }
      // choice groups
      const choiceNodes = nodes.filter((n) => n.kind === 'choice');
            const family = (n) => (n.role === 'checkbox' || n.role === 'switch' || n.role === 'menuitemcheckbox') ? 'multi' : 'single';
      const assigned = new Set();
      const radioKeys = new Map();
      for (const n of choiceNodes) {
        if (n.tag === 'input' && n.input_type === 'radio' && n.name) {
          const el = interactiveEl(n.nid);
          const scope = el.form || D.rootOf(el);
          if (!radioKeys.has(scope)) radioKeys.set(scope, new Map());
          const m = radioKeys.get(scope);
          if (!m.has(n.name)) m.set(n.name, []);
          m.get(n.name).push(n);
        }
      }
      const addGroup = (list, basis, el) => {
        if (list.length < 2) return;
        const id = 'g:choice:' + (groups.length);
        let label = '';
        if (el) {
          const lg = el.tagName === 'FIELDSET' ? el.querySelector('legend') : null;
          label = lg ? T.safeText(lg, { max: 100 }) : T.clean(A.accessibleName(el).name || '', 100);
          if (!label && el.previousElementSibling && !el.previousElementSibling.querySelector('input,button,select')) label = T.safeText(el.previousElementSibling, { max: 100 });
        }
        list.forEach((n) => { n.group = id; assigned.add(n.nid); });
        groups.push({ id, kind: 'choice', basis, multi: family(list[0]) === 'multi', label, nids: list.map((n) => n.nid), selected: list.filter((n) => n.checked === true || n.selected === true).map((n) => n.nid) });
      };
      for (const [scope, m] of radioKeys) for (const [, list] of m) addGroup(list, 'radio-name', (list[0] && interactiveEl(list[0].nid).closest('fieldset,[role=radiogroup]')) || null);
      for (const n of choiceNodes) {
        if (assigned.has(n.nid)) continue;
        const el = interactiveEl(n.nid);
        let cur = D.parentComposed(el), lvl = 0, hit = null;
        while (cur && lvl++ < 4 && cur.tagName !== 'BODY' && cur.tagName !== 'FORM') {
          const mates = choiceNodes.filter((o) => !assigned.has(o.nid) && family(o) === family(n) && composedContains(cur, interactiveEl(o.nid)));
          if (mates.length >= 2) { hit = { cur, mates }; break; }
          cur = D.parentComposed(cur);
        }
        if (hit) addGroup(hit.mates, 'container', hit.cur);
      }

      function interactiveEl(nid) { const r = state.registry.get(nid); return r && r.deref(); }

      // ---- cap ----------------------------------------------------------------------------------
      let truncated = false, outNodes = nodes;
      if (nodes.length > MAX_NODES) {
        truncated = true;
        const rank = (n) => (n.kind === 'text' ? 3 : (!n.visible ? 2 : 0));
        outNodes = nodes.map((n, i) => ({ n, i })).sort((a, b) => rank(a.n) - rank(b.n) || a.i - b.i).slice(0, MAX_NODES).sort((a, b) => a.i - b.i).map((x) => x.n);
      }

      // ---- page text (bounded, untrusted) ------------------------------------------------------
      const maxPage = opts.maxPageText == null ? 3000 : opts.maxPageText;
      const body = doc.body || doc.documentElement;
      const pageText = maxPage > 0 ? T.safeText(body, { max: maxPage, skip: (n) => !D.visibility(n, ctx).visible }) : '';
      const suspect = T.looksLikeInjection(pageText) || counters.hidden_injection;

      for (const el of elements) { if (el.tagName === 'FORM') formOf(el); }
      const forms = Array.from(formInfos.values()).map((f) => ({ nid: f.nid, id: f.id, name: f.name, method: f.method, action: f.action, label: f.label, n_fields: f.n_fields, has_password: f.has_password, has_submit: f.has_submit, autocomplete_off: f.autocomplete_off, hidden_fields: f.hidden_fields, target: f.target, auto_submit_hint: f.auto_submit_hint }));
      state.groups = new Map(groups.map((gr) => [gr.id, gr]));

      const loc = win.location;
      const graph = {
        schema: 'nimbus.formgraph/1',
        url_origin: frameOrigin, url_path: loc && loc.pathname ? loc.pathname : '/',
        title: T.clean(doc.title || '', 120), lang: langRoot || null,
        nodes: outNodes, frames, groups, forms,
        captured_at: clock(), source: 'dom', epoch: state.epoch,
        frame_path: framePath || '', frame_id: state.frameId, frame_origin: frameOrigin, is_top: D.isTopFrame(win, deps, state.frameId),
        ancestor_origins: ancestorOrigins(win),
        modal, truncated, layout: ctx.layout,
        shadow_roots: stats.shadow_roots, closed_shadow_roots: stats.closed_shadow_roots, hidden_inputs: counters.hidden_inputs,
        hidden_text_nodes: counters.hidden_text_nodes,
        page_text: { untrusted: true, text: pageText, truncated: pageText.length >= maxPage && maxPage > 0, suspect_injection: suspect },
      };
      state.last = graph;
      return graph;
    }

    function ancestorOrigins(w) {
      try { const ao = w.location.ancestorOrigins; if (ao) return Array.from(ao); } catch (e) { /* ignore */ }
      return [];
    }

    return {
      observe, resolve, state,
      lastGraph: () => state.last,
      getGroup: (id) => state.groups.get(id) || null,
      setFrameId: (id) => { state.frameId = id; },
      elements: () => D.collectElements(doc, deps).elements,
    };
  }

  NS.createObserver = createObserver;
  NS.observerConsts = { OTP_RE, TOTAL_RE, AMOUNT_RE, SELECTED_CLASS };
})(typeof globalThis !== 'undefined' ? globalThis : this);
