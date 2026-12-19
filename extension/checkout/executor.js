/* Nimbus checkout: executor. Acts on elements chosen by nid/target, never on document.activeElement.
 * Results never contain field values. */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});
  const T = NS.text, D = NS.dom, A = NS.a11y;

  const AMT = String.raw`(\s*(₹|rs\.?|inr|\$|€|£)?\s*[\d,.]+(\s*(/-|only))?)?`;
  const PAY_LIKE = new RegExp(String.raw`^\s*((₹|rs\.?|inr|\$|€|£)\s*[\d,.]+\s*(का|के लिए)?\s*)?(pay(\s*(now|securely|and place order|&\s*place order|order))?` + AMT + String.raw`(\s*now)?|place(\s*your)?\s*order|order\s*now|confirm\s*(and|&)\s*pay|confirm\s*(order|booking|payment|purchase)|complete(\s*your)?\s*(purchase|order|payment|booking)|buy\s*now|book\s*(now|ride|ticket|tickets)|subscribe|start\s*(your\s*)?(free\s*)?(trial|membership)|send\s*(upi\s*)?(request|collect)|add\s*money|proceed\s*to\s*pay(ment)?|make\s*payment|submit\s*(order|payment)|authori[sz]e\s*payment|donate|renew\s*now|पे\s*करें|(अभी\s*)?भुगतान\s*करें|(अभी\s*)?ऑर्डर\s*(करें|दें|प्लेस\s*करें)|ऑर्डर\s*कन्फर्म\s*करें|अभी\s*खरीदें|बुक\s*करें)` + AMT + String.raw`\s*[!.→>›»]*\s*$`, 'i');
  const PAY_ATTR = /(^|[^a-z])(pay|paynow|place[-_ ]?order|placeorder|buy[-_ ]?now|submit[-_ ]?order|confirm[-_ ]?order|complete[-_ ]?order|checkout[-_ ]?(submit|btn|button|cta))([^a-z]|$)/i;
  const SECRET_NAME = /(cvv|cvc|csc|card[-_ ]?(no|num)|pin\b|passw|otp|one[-_ ]?time|secret|token)/i;
  const NON_TEXT_INPUT = new Set(['checkbox', 'radio', 'file', 'button', 'submit', 'reset', 'image', 'hidden', 'color', 'range']);
  const SELECTED_TOKEN = /(^|[\s_-])(selected|active|checked|chosen|is-active|is-selected|current|picked|on)($|[\s_-])/i;

  class ExecError extends Error { constructor(code, message, extra) { super(message || code); this.code = code; this.extra = extra || null; } }
  const fail = (code, message, extra) => { throw new ExecError(code, message, extra); };

  function luhn(d) { let s = 0, alt = false; for (let i = d.length - 1; i >= 0; i--) { let n = d.charCodeAt(i) - 48; if (alt) { n *= 2; if (n > 9) n -= 9; } s += n; alt = !alt; } return s % 10 === 0; }
  function looksLikeCard(t) { const d = String(t).replace(/[\s-]/g, ''); return /^\d{13,19}$/.test(d) && luhn(d); }
  const alnum = (s) => String(s).toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');

  function createExecutor(win, deps, observer) {
    deps = deps || {};
    const doc = win.document;
    const usedNonces = new Set();
    const settleFn = (o) => NS.settle.waitForSettle(win, deps, o);
    const sleep = (ms) => new Promise((r) => win.setTimeout(r, ms));

    const ownOrigin = () => D.ownFrameOrigin(win);
    function ancestors() { try { return Array.from(win.location.ancestorOrigins || []); } catch (e) { return []; } }
    const isTop = () => D.isTopFrame(win, deps, observer.state.frameId);
    function topOrigin() { if (isTop()) return ownOrigin(); const a = ancestors(); return a.length ? a[a.length - 1] : null; }
    function vctx() { return { layout: D.layoutAvailable(doc), cache: new Map(), uniq: new Map() }; }

    function framePathNow() { return D.framePathOf(win); }

    function elOf(action) {
      if (!action || typeof action.nid !== 'string') fail('bad_request', 'nid required');
      const fp = action.nid.split('|')[0];
      if (fp !== (framePathNow() || 't')) fail('wrong_frame', 'nid belongs to another frame', { nid_frame: fp });
      const el = observer.resolve(action.nid);
      if (!el) fail('stale_nid', 'element no longer present');
      return el;
    }

    function describeEl(el) {
      const a = A.describe(el);
      return { tag: el.tagName.toLowerCase(), role: a.role, name: T.clean(a.name, 60), input_type: el.tagName === 'INPUT' ? (el.getAttribute('type') || 'text').toLowerCase() : null };
    }

    function checkOrigin(action) {
      const o = ownOrigin();
      if (o === 'null') fail('opaque_origin', 'frame has an opaque origin');
      if (action && action.expect_origin && action.expect_origin !== o) fail('origin_mismatch', 'frame origin differs from the expected origin', { frame_origin: o });
      return o;
    }

    function isSecretField(el) {
      if (A.isPassword(el)) return true;
      const ac = A.parseAutocomplete(el.getAttribute('autocomplete'));
      if (ac.field && (/^cc-(number|csc|exp|exp-month|exp-year)$/.test(ac.field) || ac.field === 'one-time-code' || /password/.test(ac.field))) return true;
      if (SECRET_NAME.test((el.getAttribute('name') || '') + ' ' + (el.getAttribute('id') || ''))) return true;
      if (el.getAttribute('inputmode') === 'numeric' && el.getAttribute('maxlength') === '1') return true; // OTP / PIN boxes
      return false;
    }

    function textTarget(el, { allowReadonly } = {}) {
      const tag = el.tagName;
      const type = tag === 'INPUT' ? (el.getAttribute('type') || 'text').toLowerCase() : null;
      const editable = T.isEditableHost(el);
      const role = (el.getAttribute('role') || '').toLowerCase();
      if (!(tag === 'INPUT' || tag === 'TEXTAREA' || editable)) fail('not_a_field', 'target is not a text field', describeEl(el));
      if (type && NON_TEXT_INPUT.has(type)) fail('not_text_field', 'input type ' + type + ' cannot receive text', describeEl(el));
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') fail('disabled', 'field is disabled');
      if (!allowReadonly && (el.hasAttribute('readonly') || el.getAttribute('aria-readonly') === 'true')) fail('readonly', 'refusing to type into a readonly field');
      const vis = D.visibility(el, vctx());
      if (!vis.visible) fail('not_visible', 'field is not visible (' + vis.reason + ')');
      void role;
      return { tag, type, editable };
    }

    /** Write via the native setter so React/Vue-controlled inputs see a real change. Returns nothing about the value. */
    function writeValue(el, v, o) {
      o = o || {};
      const w = D.winOf(el);
      try { if (o.focus !== false) el.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
        const proto = el.tagName === 'INPUT' ? w.HTMLInputElement.prototype : w.HTMLTextAreaElement.prototype;
        const desc = Object.getOwnPropertyDescriptor(proto, 'value');
        if (desc && desc.set) desc.set.call(el, v); else el.value = v;
      } else if (el.tagName === 'SELECT') {
        const desc = Object.getOwnPropertyDescriptor(w.HTMLSelectElement.prototype, 'value');
        if (desc && desc.set) desc.set.call(el, v); else el.value = v;
      } else {
        let done = false;
        try { if (typeof doc.execCommand === 'function') { el.focus(); doc.execCommand('selectAll', false); done = doc.execCommand('insertText', false, v); } } catch (e) { done = false; }
        if (!done) el.textContent = v;
      }
      const Ev = w.InputEvent || w.Event;
      try { el.dispatchEvent(new Ev('input', { bubbles: true, composed: true, inputType: v === '' ? 'deleteContentBackward' : 'insertText', data: v === '' ? null : v })); } catch (e) { el.dispatchEvent(new w.Event('input', { bubbles: true, composed: true })); }
      el.dispatchEvent(new w.Event('change', { bubbles: true }));
      if (o.blur !== false) { try { el.blur(); } catch (e) { /* ignore */ } }
    }

    function readBackMatches(el, v) {
      let cur = '';
      try { cur = el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' ? el.value : el.textContent; } catch (e) { cur = ''; }
      if (cur === v) return 'exact';
      if (alnum(cur) === alnum(v) && cur !== '') return 'reformatted';
      return false;
    }

    // ---------------- click ---------------------------------------------------------------------------
    function fire(el, type, init) {
      const w = D.winOf(el);
      const Ctor = type.startsWith('pointer') ? (w.PointerEvent || w.MouseEvent) : w.MouseEvent;
      try { el.dispatchEvent(new Ctor(type, init)); } catch (e) { /* ignore */ }
    }
    function obscuredBy(el) {
      if (!D.layoutAvailable(doc)) return null;
      const r = D.rectOf(el);
      if (!r.w || !r.h) return null;
      const root = D.rootOf(el);
      const x = r.x + r.w / 2, y = r.y + r.h / 2;
      let top = null;
      try { top = (root.elementFromPoint ? root : doc).elementFromPoint(x, y); } catch (e) { top = null; }
      if (!top) return null;
      let c = top, i = 0;
      while (c && i++ < 60) { if (c === el) return null; c = D.parentComposed(c); }
      c = el; i = 0;
      while (c && i++ < 60) { if (c === top) return null; c = D.parentComposed(c); }
      if (el.labels && Array.from(el.labels).some((l) => l.contains(top))) return null;
      return top;
    }
    async function activate(el, action) {
      if (!el.isConnected) fail('stale_nid', 'element detached');
      if (el.disabled || el.getAttribute('aria-disabled') === 'true' || (el.matches && el.matches(':disabled'))) fail('disabled', 'control is disabled', describeEl(el));
      const vis = D.visibility(el, vctx());
      if (!vis.visible) fail('not_visible', 'control is not visible (' + vis.reason + ')', describeEl(el));
      if (vis.blocked) fail('pointer_events_none', 'control ignores pointer events', describeEl(el));
      try { el.scrollIntoView({ block: 'center', inline: 'nearest' }); } catch (e) { /* ignore */ }
      const cover = obscuredBy(el);
      if (cover && !(action && action.force)) fail('obscured', 'another element covers the control', describeEl(cover));
      const r = D.rectOf(el);
      const init = { bubbles: true, cancelable: true, composed: true, view: D.winOf(el), clientX: r.x + r.w / 2, clientY: r.y + r.h / 2, button: 0, buttons: 1 };
      fire(el, 'pointerover', init); fire(el, 'pointerdown', init); fire(el, 'mousedown', init);
      try { el.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
      const up = Object.assign({}, init, { buttons: 0 });
      fire(el, 'pointerup', up); fire(el, 'mouseup', up);
      if (el.isConnected) el.click();
    }

    async function payGate(el, action, label) {
      const attrs = [el.id, el.getAttribute('name'), el.getAttribute('class'), el.getAttribute('data-testid'), el.getAttribute('data-test'), el.getAttribute('data-qa')].filter(Boolean).join(' ');
      const unlabelled = !(label || '').trim() || /^\s*(submit|continue|next|confirm|done|ok)\s*$/i.test(label || '');
      const payLike = (PAY_LIKE.test(label || '') || (unlabelled && PAY_ATTR.test(attrs))) && !el.hasAttribute('aria-pressed') && !el.hasAttribute('aria-checked');
      if (action.final_pay === true || payLike) {
        if (!(action.final_pay === true)) {
          if (!action.allow_pay_like) fail('unflagged_pay_click', 'control looks like a payment/dispatch action but was not flagged final_pay', describeEl(el));
          return { pay_like_override: true };
        }
        const ch = NS.wallet.getChannel();
        if (!ch || typeof ch.verifyPayToken !== 'function') fail('pay_token_required', 'no wallet channel to verify the pay token');
        if (typeof action.pay_token !== 'string' || action.pay_token.length < 8) fail('pay_token_required', 'final pay click needs a pay token');
        let ok = false;
        try { ok = await ch.verifyPayToken({ token: action.pay_token, origin: topOrigin(), frame_origin: ownOrigin(), cart_hash: action.cart_hash || null, total: action.total == null ? null : action.total }); } catch (e) { ok = false; }
        if (!ok) fail('pay_token_invalid', 'pay token rejected');
        return { pay_verified: true };
      }
      return {};
    }

    async function opClick(action) {
      checkOrigin(action);
      let el;
      if (action.nid) el = elOf(action);
      else if (action.target) {
        const found = await findClickable(Object.assign({}, action.target, { limit: 6 }));
        const top = found.matches;
        if (!top.length) fail('not_found', 'no clickable matches', { query: action.target.name || null });
        if (found.ambiguous && !action.target.first) fail('ambiguous', 'more than one equally good match', { candidates: top.slice(0, 6).map(brief) });
        el = observer.resolve(top[0].nid);
        if (!el) fail('stale_nid', 'match vanished');
      } else fail('bad_request', 'nid or target required');
      const origin = checkOrigin(action);
      const label = A.accessibleName(el).name;
      const gate = await payGate(el, action, label);
      if (checkOrigin(action) !== origin) fail('origin_changed', 'frame origin changed before click');
      await activate(el, action);
      const out = Object.assign({ ok: true, clicked: describeEl(el) }, gate);
      if (action.settle) out.settle = await settleFn(action.settle === true ? {} : action.settle);
      return out;
    }

    // ---------------- find clickable ----------------------------------------------------------------------
    const brief = (m) => ({ nid: m.nid, role: m.role, name: m.name, score: m.score, disabled: m.disabled, visible: m.visible, kind: m.kind });

    function scoreName(q, name, mode) {
      const a = T.fold(q), b = T.fold(name);
      if (!a || !b) return 0;
      if (mode === 'regex') { try { return new RegExp(q, 'iu').test(name) ? 70 : 0; } catch (e) { return 0; } }
      if (a === b) return 100;
      if (mode === 'exact') return 0;
      if (b.startsWith(a + ' ') || b.startsWith(a)) return 80;
      if ((' ' + b + ' ').includes(' ' + a + ' ')) return 60;
      if (b.includes(a)) return 40;
      if (a.includes(b) && b.length >= 3) return 20;
      return 0;
    }

    async function findClickable(q) {
      q = q || {};
      const graph = observer.observe({ maxPageText: 0 });
      let container = null;
      if (q.container_nid) { container = observer.resolve(q.container_nid); if (!container) fail('stale_nid', 'container vanished'); }
      const mode = q.match || 'best';
      const kinds = q.kinds || ['button', 'choice'];
      const out = [];
      graph.nodes.forEach((n, order) => {
        if (!kinds.includes(n.kind)) return;
        if (q.role && n.role !== q.role && !(q.role === 'button' && n.generic_clickable)) return;
        if (q.visible_only !== false && !n.visible) return;
        if (q.enabled_only !== false && n.disabled) return;
        const names = [n.label, n.text, n.aria, n.title].filter(Boolean);
        let score = 0;
        for (const nm of names) score = Math.max(score, scoreName(q.name || '', nm, mode));
        if (!score && q.name && mode === 'best') {
          const hint = [n.testid, n.ident, n.name].filter(Boolean).join(' ').replace(/[_-]+/g, ' ');
          if (hint && scoreName(q.name, hint, 'best') >= 60) score = 20;
        }
        if (q.name && !score) return;
        if (!q.name) score = 1;
        out.push({ nid: n.nid, role: n.role, kind: n.kind, name: names[0] || '', score, disabled: n.disabled, visible: n.visible, order, href: n.href, form_action: n.form_action });
      });
      let scoped = out.slice();
      if (container) {
        const within = (anc, nid) => { let c = observer.resolve(nid), i = 0; while (c && i++ < 200) { if (c === anc) return true; c = D.parentComposed(c); } return false; };
        // a container nid may be a heading or any nearby node: climb until the container holds at least one candidate
        let anc = container, hit = out.filter((m) => within(anc, m.nid));
        let guard = 0;
        while (!hit.length && anc && guard++ < 12 && q.container_mode !== 'self') {
          anc = D.parentComposed(anc);
          if (!anc || anc.tagName === 'BODY' || anc.tagName === 'HTML') { anc = null; break; }
          hit = out.filter((m) => within(anc, m.nid));
        }
        scoped = hit;
      }
      out.length = 0; out.push(...scoped);
      out.sort((a, b) => b.score - a.score || a.order - b.order);
      const lim = q.limit || 20;
      const ambiguous = out.length > 1 && out[0].score === out[1].score;
      return { matches: out.slice(0, lim), ambiguous, total: out.length };
    }

    // ---------------- fills --------------------------------------------------------------------------------
    async function opFillIntent(action) {
      const origin = checkOrigin(action);
      const el = elOf(action);
      if (typeof action.text !== 'string') fail('bad_request', 'text required');
      if (action.text.length > 500) fail('too_long', 'intent text too long');
      if (el.tagName === 'SELECT') return opChoose(Object.assign({}, action, { label: action.text }));
      const tt = textTarget(el);
      if (isSecretField(el)) fail('secret_field', 'intent text may not be written into secret fields; use the wallet or the user', describeEl(el));
      if (looksLikeCard(action.text)) fail('looks_like_card', 'card-like numbers never travel through intent fills');
      const ml = el.getAttribute('maxlength');
      if (ml && /^\d+$/.test(ml) && action.text.length > parseInt(ml, 10)) fail('exceeds_maxlength', 'text longer than maxlength');
      writeValue(el, action.text, { blur: action.blur !== false });
      if (checkOrigin(action) !== origin || !el.isConnected) fail('post_check_failed', 'frame or element changed during fill');
      const m = readBackMatches(el, action.text);
      void tt;
      return { ok: true, filled: describeEl(el), verified: !!m, verified_mode: m || 'mismatch', has_value: true };
    }

    function originPolicy(action, el) {
      const fo = ownOrigin();
      if (fo === 'null') fail('opaque_origin', 'frame has an opaque origin');
      const allowed = Array.isArray(action.allowed_origins) ? action.allowed_origins.filter((x) => typeof x === 'string') : [];
      if (!allowed.length) fail('origin_not_bound', 'allowed_origins required for wallet fills');
      const top = topOrigin();
      const anc = ancestors();
      const topFrame = isTop();
      const frameOk = allowed.includes(fo);
      const pspOk = !frameOk && /^pay\./i.test(action.role || '') && NS.wallet.isPspOrigin(fo);
      if (!frameOk && !pspOk) fail('origin_not_allowed', 'frame origin is not bound to this item', { frame_origin: fo });
      if (!topFrame) {
        if (!top) fail('top_origin_unknown', 'cannot determine the top-level origin of this frame');
        if (!allowed.includes(top)) fail('top_origin_not_allowed', 'top-level page is not bound to this item', { top_origin: top });
        if (frameOk && !anc.every((a) => allowed.includes(a) || NS.wallet.isPspOrigin(a))) fail('ancestor_not_allowed', 'a parent frame is not bound to this item');
      }
      if (/^pay\.card\.(number|expiry|exp|name)/i.test(action.role || '') && !frameOk && !pspOk) fail('card_field_outside_psp', 'card fields only in bound or allowlisted payment frames');
      void el;
      return { frame_origin: fo, top_origin: top, ancestors: anc };
    }

    async function opFillWallet(action) {
      for (const k of ['value', 'text', 'secret', 'password', 'otp', 'card']) if (k in action) fail('value_in_request', 'wallet fills never carry a value over this channel');
      if (typeof action.nonce !== 'string' || action.nonce.length < 8) fail('bad_request', 'nonce required');
      if (typeof action.role !== 'string' || !action.role) fail('bad_request', 'role required');
      if (typeof action.handle !== 'string' || !action.handle) fail('bad_request', 'handle required');
      if (usedNonces.has(action.nonce)) fail('nonce_reused', 'fill nonce already used');
      if (NS.wallet.USER_ONLY_ROLE.test(action.role)) fail('user_only_role', 'this value is entered by the user or the wallet secure input, not by the content script', { role: action.role });
      const el = elOf(action);
      const ctxo = originPolicy(action, el);
      textTarget(el);
      const ch = NS.wallet.getChannel();
      if (!ch || typeof ch.deliver !== 'function') fail('wallet_unavailable', 'no wallet channel registered');
      usedNonces.add(action.nonce);
      const before = ownOrigin();
      let reply = null;
      try {
        reply = await ch.deliver({ nonce: action.nonce, handle: action.handle, role: action.role, nid: action.nid, frame_origin: ctxo.frame_origin, top_origin: ctxo.top_origin, ancestor_origins: ctxo.ancestors });
      } catch (e) { reply = null; }
      if (!reply || reply.ok !== true || typeof reply.value !== 'string') { reply = null; fail('wallet_refused', 'wallet did not deliver a value'); }
      let value = reply.value; reply = null;
      try {
        // re-check everything after the (async) wallet round trip, before the value touches the page
        if (ownOrigin() !== before) fail('origin_changed', 'frame origin changed while waiting for the wallet');
        originPolicy(action, el);
        const el2 = observer.resolve(action.nid);
        if (!el2 || el2 !== el || !el.isConnected) fail('stale_nid', 'field changed while waiting for the wallet');
        textTarget(el);
        const ml = el.getAttribute('maxlength');
        if (ml && /^\d+$/.test(ml) && value.length > parseInt(ml, 10)) fail('exceeds_maxlength', 'value longer than maxlength');
        writeValue(el, value, { blur: action.blur !== false });
        let post = true;
        try {
          if (ownOrigin() !== before) post = false;
          originPolicy(action, el);
          if (observer.resolve(action.nid) !== el || !el.isConnected) post = false;
        } catch (e) { post = false; }
        if (!post) { try { writeValue(el, '', { blur: false }); } catch (e) { /* ignore */ } fail('post_check_failed', 'frame or element changed during fill; field cleared'); }
        const m = readBackMatches(el, value);
        return { ok: true, filled: describeEl(el), role: action.role, handle: action.handle, nonce: action.nonce, verified: !!m, verified_mode: m || 'mismatch', has_value: true };
      } finally { value = null; }
    }

    async function opClear(action) {
      checkOrigin(action);
      const el = elOf(action);
      textTarget(el);
      writeValue(el, '');
      return { ok: true, cleared: describeEl(el), has_value: false };
    }

    // ---------------- choose -----------------------------------------------------------------------------------
    function selState(el) {
      const tag = el.tagName;
      let checked = null;
      if (tag === 'INPUT') checked = !!el.checked;
      else if (el.getAttribute('aria-checked')) checked = el.getAttribute('aria-checked') === 'true';
      const pressed = el.getAttribute('aria-pressed') ? el.getAttribute('aria-pressed') === 'true' : null;
      const selected = el.getAttribute('aria-selected') ? el.getAttribute('aria-selected') === 'true' : (tag === 'OPTION' ? !!el.selected : null);
      const cur = el.getAttribute('aria-current');
      const ds = (el.getAttribute('data-state') || '').toLowerCase();
      const dsOn = ['on', 'checked', 'active', 'selected', 'open'].includes(ds) ? true : (ds ? false : null);
      const cls = el.getAttribute('class') || '';
      return { checked, pressed, selected, current: cur && cur !== 'false' ? true : null, ds: dsOn, cls, clsOn: SELECTED_TOKEN.test(cls) };
    }
    function isOn(s) {
      if (s.checked !== null) return s.checked;
      if (s.pressed !== null) return s.pressed;
      if (s.selected !== null) return s.selected;
      if (s.current) return true;
      if (s.ds !== null) return s.ds;
      return s.clsOn;
    }
    const hasExplicit = (s) => s.checked !== null || s.pressed !== null || s.selected !== null || s.ds !== null || !!s.current;

    function pickByLabel(items, want, mode) {
      const q = T.fold(want);
      if (!q) return { hit: null, matches: [] };
      const tiers = [
        (l) => l === q,
        (l) => l.startsWith(q + ' ') || (' ' + l).endsWith(' ' + q),
        (l) => (' ' + l + ' ').includes(' ' + q + ' '),
        (l) => l.includes(q),
      ];
      const upto = mode === 'exact' ? 1 : tiers.length;
      for (let i = 0; i < upto; i++) {
        const m = items.filter((it) => tiers[i](T.fold(it.label)));
        if (m.length === 1) return { hit: m[0], matches: m };
        if (m.length > 1) return { hit: null, matches: m, ambiguous: true };
      }
      return { hit: null, matches: [] };
    }

    async function clickChoice(el, desired, action) {
      let target = el;
      const tag = el.tagName;
      const vis = D.visibility(el, vctx());
      if (tag === 'INPUT' && (!vis.visible || vis.zero_size) && el.labels && el.labels.length) {
        const lab = Array.from(el.labels).find((l) => D.visibility(l, vctx()).visible);
        if (lab) target = lab;
      }
      const before = selState(el);
      const wasOn = isOn(before);
      const isRadioLike = (tag === 'INPUT' && el.type === 'radio') || A.roleOf(el) === 'radio' || A.roleOf(el) === 'option' || A.roleOf(el) === 'tab';
      if (wasOn === desired && (desired === true ? true : !isRadioLike)) return { already: true, verified: true, mode: 'already' };
      const parentCls = el.parentElement ? el.parentElement.getAttribute('class') || '' : '';
      const sibs = el.parentElement ? Array.from(el.parentElement.children).map((c) => c.getAttribute('class') || '') : [];
      await activate(target, action);
      await settleFn({ quietMs: 60, maxMs: 800, tickMs: 20 });
      let cur = el.isConnected ? el : null;
      if (!cur && action.nid) cur = observer.resolve(action.nid);
      if (!cur) return { already: false, verified: false, mode: 'element_replaced' };
      const after = selState(cur);
      if (isOn(after) === desired && (hasExplicit(after) || after.cls !== before.cls)) return { verified: true, mode: hasExplicit(after) ? 'state' : 'class' };
      if (!hasExplicit(after)) {
        const sibsNow = cur.parentElement ? Array.from(cur.parentElement.children).map((c) => c.getAttribute('class') || '') : [];
        if (sibsNow.join('|') !== sibs.join('|') || (cur.parentElement && (cur.parentElement.getAttribute('class') || '') !== parentCls)) return { verified: true, mode: 'class_delta' };
      }
      return { verified: false, mode: 'unverified' };
    }

    function visiblePopups(trigger) {
      const out = [];
      const ids = [trigger.getAttribute('aria-controls'), trigger.getAttribute('aria-owns')].filter(Boolean).join(' ').split(/\s+/).filter(Boolean);
      for (const id of ids) { const p = A.byId(trigger, id); if (p) out.push(p); }
      if (!out.length) {
        for (const el of observer.elements()) {
          const r = (el.getAttribute('role') || '').toLowerCase();
          if ((r === 'listbox' || r === 'menu' || r === 'tree' || r === 'grid') && D.visibility(el, vctx()).visible) out.push(el);
        }
      }
      const items = [];
      const seen = new Set();
      for (const p of out) {
        const cand = Array.from(p.querySelectorAll('[role=option],[role=menuitem],[role=menuitemradio],[role=treeitem],option'));
        if (!cand.length) cand.push(...Array.from(p.querySelectorAll('li,[data-value],[data-option]')));
        if (!cand.length && p.tagName !== 'UL') cand.push(...Array.from(p.children));
        for (const c of cand) {
          if (seen.has(c) || !D.visibility(c, vctx()).visible) continue;
          seen.add(c);
          items.push({ el: c, label: T.safeText(c, { max: 100, alt: true }) });
        }
      }
      return items;
    }

    async function chooseFromPopup(trigger, label, action) {
      // datalist
      if (trigger.tagName === 'INPUT' && trigger.list) {
        const opts = Array.from(trigger.list.options).map((o) => ({ o, label: T.clean(o.label || o.value, 80), value: o.value }));
        const hit = pickByLabel(opts.map((x) => ({ label: x.label, x })), label, action.match).hit;
        if (!hit) fail('option_not_found', 'no datalist option matches', { available: opts.slice(0, 20).map((x) => x.label) });
        textTarget(trigger);
        writeValue(trigger, hit.x.value);
        return { verified: readBackMatches(trigger, hit.x.value) !== false, mode: 'datalist', picked: hit.label };
      }
      if (action.query) {
        textTarget(trigger);
        if (isSecretField(trigger)) fail('secret_field', 'refusing to type into a secret field');
        writeValue(trigger, String(action.query).slice(0, 200), { blur: false });
        await settleFn({ quietMs: 200, maxMs: 4000 });
      } else if (trigger.getAttribute('aria-expanded') !== 'true') {
        await activate(trigger, action);
        await settleFn({ quietMs: 150, maxMs: 3000 });
      }
      let items = visiblePopups(trigger);
      if (!items.length && trigger.getAttribute('aria-expanded') !== 'true') {
        await activate(trigger, action); await settleFn({ quietMs: 150, maxMs: 3000 }); items = visiblePopups(trigger);
      }
      const pick = pickByLabel(items, label, action.match);
      if (pick.ambiguous) fail('ambiguous', 'several options match', { candidates: pick.matches.slice(0, 8).map((m) => m.label) });
      if (!pick.hit) fail('option_not_found', 'no option matches', { available: items.slice(0, 20).map((m) => m.label) });
      const opt = pick.hit.el;
      const preSel = selState(opt);
      await activate(opt, action);
      await settleFn({ quietMs: 150, maxMs: 3000 });
      const want = T.fold(pick.hit.label);
      let verified = false, mode = 'none';
      const trigNow = trigger.isConnected ? trigger : (action.nid ? observer.resolve(action.nid) : null);
      if (trigNow) {
        let shown = '';
        try { shown = trigNow.tagName === 'INPUT' || trigNow.tagName === 'TEXTAREA' ? trigNow.value : T.safeText(trigNow, { max: 200 }) + ' ' + (trigNow.textContent || ''); } catch (e) { shown = ''; }
        const sf = T.fold(shown);
        if (sf && (sf.includes(want) || (want && want.includes(sf) && sf.length >= 2))) { verified = true; mode = 'trigger_text'; }
        else if (T.fold(trigNow.getAttribute('aria-label') || '').includes(want)) { verified = true; mode = 'aria_label'; }
      }
      if (!verified && opt.isConnected) { const s2 = selState(opt); if (isOn(s2) && !isOn(preSel)) { verified = true; mode = 'option_state'; } }
      if (!verified && trigNow && trigNow.getAttribute('aria-expanded') === 'false' && action.accept_collapsed) { verified = true; mode = 'collapsed'; }
      return { verified, mode, picked: pick.hit.label };
    }

    async function opChoose(action) {
      const origin = checkOrigin(action);
      let el = null;
      let label = action.label != null ? String(action.label) : null;
      if (action.group && !action.nid) {
        const grp = observer.getGroup(action.group) || (observer.observe({ maxPageText: 0 }), observer.getGroup(action.group));
        if (!grp) fail('group_not_found', 'unknown group');
        if (label == null) fail('bad_request', 'label required with group');
        const items = grp.nids.map((nid) => { const e = observer.resolve(nid); return e ? { el: e, nid, label: A.accessibleName(e).name || (e.labels && e.labels[0] ? T.safeText(e.labels[0], { max: 80 }) : '') || A.resolveLabel(e).label } : null; }).filter(Boolean);
        const pick = pickByLabel(items, label, action.match);
        if (pick.ambiguous) fail('ambiguous', 'several choices match', { candidates: pick.matches.map((m) => m.label).slice(0, 8) });
        if (!pick.hit) fail('option_not_found', 'no choice matches', { available: items.map((m) => m.label).slice(0, 20) });
        el = pick.hit.el; action = Object.assign({}, action, { nid: pick.hit.nid });
      } else el = elOf(action);
      const tag = el.tagName;
      const role = A.roleOf(el);

      if (tag === 'SELECT') {
        if (label == null && action.value == null) fail('bad_request', 'label or value required');
        if (el.disabled) fail('disabled', 'select is disabled');
        const vis = D.visibility(el, vctx());
        if (!vis.visible) fail('not_visible', 'select not visible (' + vis.reason + ')');
        const opts = Array.from(el.options).map((o, i) => ({ i, o, label: T.clean(o.label || o.textContent, 100), value: o.value }));
        let hit = null;
        if (action.value != null) hit = opts.find((x) => x.value === String(action.value)) || null;
        if (!hit && label != null) {
          const p = pickByLabel(opts.filter((x) => !x.o.disabled), label, action.match);
          if (p.ambiguous) fail('ambiguous', 'several options match', { candidates: p.matches.slice(0, 8).map((m) => m.label) });
          hit = p.hit;
          if (!hit) { const alt = opts.find((x) => T.fold(x.value) === T.fold(label)); if (alt) hit = alt; }
        }
        if (!hit) fail('option_not_found', 'no option matches', { available: opts.slice(0, 30).map((x) => x.label) });
        if (hit.o.disabled) fail('option_disabled', 'option is disabled');
        const w = D.winOf(el);
        try { el.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
        const d = Object.getOwnPropertyDescriptor(w.HTMLSelectElement.prototype, 'selectedIndex');
        if (d && d.set) d.set.call(el, hit.i); else el.selectedIndex = hit.i;
        el.dispatchEvent(new w.Event('input', { bubbles: true, composed: true }));
        el.dispatchEvent(new w.Event('change', { bubbles: true }));
        const ok = el.selectedIndex === hit.i;
        if (checkOrigin(action) !== origin) fail('post_check_failed', 'frame origin changed');
        if (!ok) fail('selection_not_verified', 'select did not keep the option');
        return { ok: true, verified: true, mode: 'select', picked: hit.label, chosen: describeEl(el) };
      }

      const isComboLike = ['combobox', 'listbox', 'searchbox'].includes(role) || el.getAttribute('aria-haspopup') && el.getAttribute('aria-haspopup') !== 'false' || (tag === 'INPUT' && el.list);
      const choiceLike = role === 'radio' || role === 'checkbox' || role === 'switch' || role === 'option' || role === 'tab' || role === 'menuitemradio' || role === 'menuitemcheckbox' || el.hasAttribute('aria-pressed') || el.hasAttribute('aria-selected') || el.hasAttribute('aria-checked') || (tag === 'INPUT' && (el.type === 'radio' || el.type === 'checkbox'));
      if (isComboLike && !choiceLike) {
        if (label == null) fail('bad_request', 'label required for combobox');
        const r = await chooseFromPopup(el, label, action);
        if (checkOrigin(action) !== origin) fail('post_check_failed', 'frame origin changed');
        if (!r.verified) fail('selection_not_verified', 'selection could not be verified', { picked: r.picked });
        return { ok: true, verified: true, mode: r.mode, picked: r.picked, chosen: describeEl(el) };
      }
      const desired = action.checked === false ? false : true;
      const r = await clickChoice(el, desired, action);
      if (checkOrigin(action) !== origin) fail('post_check_failed', 'frame origin changed');
      if (!r.verified) fail('selection_not_verified', 'selected state did not change', { mode: r.mode });
      return { ok: true, verified: true, mode: r.mode, already: !!r.already, chosen: describeEl(el) };
    }

    // ---------------- misc ops -------------------------------------------------------------------------------------
    async function opScroll(action) {
      const el = elOf(action);
      if (typeof el.scrollIntoView === 'function') { try { el.scrollIntoView({ block: action.block || 'center', inline: 'nearest' }); } catch (e) { fail('scroll_failed', 'scrollIntoView failed'); } }
      const r = D.rectOf(el);
      return { ok: true, rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.w), h: Math.round(r.h) } };
    }
    async function opPress(action) {
      checkOrigin(action);
      const el = elOf(action);
      const key = String(action.key || '');
      if (!/^(Enter|Escape|Tab|ArrowDown|ArrowUp|ArrowLeft|ArrowRight|Space| )$/.test(key)) fail('bad_request', 'unsupported key');
      const w = D.winOf(el);
      const init = { key, code: key === ' ' ? 'Space' : key, bubbles: true, cancelable: true, composed: true };
      el.dispatchEvent(new w.KeyboardEvent('keydown', init));
      if (key === 'Enter') el.dispatchEvent(new w.KeyboardEvent('keypress', init));
      el.dispatchEvent(new w.KeyboardEvent('keyup', init));
      return { ok: true, pressed: key };
    }
    async function opDescribe(action) {
      const el = elOf(action);
      const tag = el.tagName, vl = tag === 'INPUT' || tag === 'TEXTAREA' ? (el.value || '').length : 0;
      const vis = D.visibility(el, vctx());
      const s = selState(el);
      return { ok: true, state: { visible: vis.visible, hidden_reason: vis.reason, disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true', readonly: el.hasAttribute('readonly'), checked: isOn(s), has_value: vl > 0, value_len: Math.min(vl, 512), invalid: el.getAttribute('aria-invalid') === 'true' || (el.validity ? !el.validity.valid : false), expanded: el.getAttribute('aria-expanded') }, el: describeEl(el) };
    }

    const OPS = {
      click: opClick, fill_intent: opFillIntent, fill_wallet: opFillWallet, clear: opClear, choose: opChoose,
      scroll_into_view: opScroll, press: opPress, describe: opDescribe,
      wait: async (a) => ({ ok: true, settle: await settleFn(a && a.settle ? a.settle : a) }),
      find_clickable: async (a) => Object.assign({ ok: true }, await findClickable(a.query || a)),
    };

    async function perform(action) {
      const base = { frame_origin: ownOrigin(), frame_path: framePathNow() };
      try {
        if (!action || typeof action.op !== 'string' || !OPS[action.op]) fail('unknown_op', 'unknown op');
        const r = await OPS[action.op](action);
        return Object.assign({ op: action.op }, base, r);
      } catch (e) {
        if (e instanceof ExecError) return Object.assign({ ok: false, op: action && action.op }, base, { error: { code: e.code, message: e.message, detail: e.extra } });
        return Object.assign({ ok: false, op: action && action.op }, base, { error: { code: 'internal', message: 'executor error' } });
      }
    }

    return { perform, findClickable, settle: settleFn, ExecError };
  }

  NS.createExecutor = createExecutor;
  NS.execConsts = { PAY_LIKE, looksLikeCard };
})(typeof globalThis !== 'undefined' ? globalThis : this);
