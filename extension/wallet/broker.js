// Service-worker side of the wallet: wallet.* and shop.* ops. Keeps no secrets (a fill value exists in a local
// variable between the native host's reply and the write, then is dropped). Everything page-facing is injected
// into the exact frame with chrome.scripting, and every step re-checks the tab's origin against its ticket.
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  (root.NimbusWallet = root.NimbusWallet || {}).broker = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const NW = () => root.NimbusWallet;
  const FILL_FILES = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/fill.js"];
  const CART_FILES = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/cart.js"];
  const HELPER_FILES = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/cart.js"];
  const ROLES = new Set(["username", "password", "totp", "cc-number", "cc-exp", "cc-name", "cc-csc", "address-line1", "address-line2",
    "address-city", "address-state", "address-postal", "phone", "upi-id"]);
  const OPS = new Set(["wallet.status", "wallet.ticket", "wallet.revoke", "wallet.frames", "wallet.probe", "wallet.fill", "wallet.cancel",
    "shop.read_cart", "shop.find_pay_control", "shop.click_classified", "shop.run_routine"]);
  const ROUTINE_FILES = ["wallet/routines.js"];
  // The universal checkout engine names fill roles its own way; the wallet knows fewer. A role with no entry is refused
  // (the user types it), and the card security code is never delivered to a content script.
  const CHECKOUT_ROLES = { username: "username", email: "username", password: "password", totp: "totp", "cc-number": "cc-number",
    "cc-exp": "cc-exp", "cc-name": "cc-name", "address-line1": "address-line1", "address-line2": "address-line2", "address-city": "address-city",
    "address-state": "address-state", "address-postal-code": "address-postal", "address-phone": "phone", "upi-id": "upi-id" };

  // deps: {chrome, native (NativeClient), getKey () -> session key bytes of the authenticated bridge or null, tickets (NavTickets), now}
  function createBroker(deps) {
    const { chrome: ch, native, tickets } = deps;
    const now = deps.now || Date.now;
    const usedTokens = new Set();
    let fillActive = 0, enabledUntil = 0, enabled = false;

    async function walletEnabled() {
      if (now() < enabledUntil) return enabled;
      enabled = await native.available();
      enabledUntil = now() + (enabled ? 60000 : 5000);
      return enabled;
    }
    const refuse = (reason, extra) => ({ ok: false, refused: true, reason, ...(extra || {}) });
    // Screenshots: card-number, security-code and one-time-code boxes (and password boxes, even when a "show" toggle
    // made them text) are drawn as bullets. A USER-origin stylesheet: its !important beats the page's own, the page
    // cannot remove or read it, and nothing in the page's DOM changes (a page learns nothing from it).
    const SHIELD_CSS = [
      'input[autocomplete~="cc-number" i]', 'input[autocomplete~="cc-csc" i]', 'input[autocomplete~="one-time-code" i]',
      'input[type="password" i]', 'input[name*="cvv" i]', 'input[name*="cvc" i]', 'input[name*="csc" i]',
      'input[name*="cardnumber" i]', 'input[name*="card_number" i]', 'input[name*="card-number" i]', 'input[name*="otp" i]',
      'input[id*="cvv" i]', 'input[id*="cvc" i]', 'input[id*="cardnumber" i]', 'input[id*="otp" i]',
    ].join(",") + " { -webkit-text-security: disc !important; }";
    const inject = async (tabId, frameId, files) => {
      const r = await ch.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, files });
      await ch.scripting.insertCSS({ target: { tabId, frameIds: [frameId] }, css: SHIELD_CSS, origin: "USER" });   // fails closed with the inject
      return r;
    };
    async function call(tabId, frameId, func, args) {
      const res = await ch.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, func, args: args || [] });
      return res && res[0] && res[0].result;
    }
    const topOrigin = (tab) => NW().origin.originOf(tab.url || "");

    // The tab must be at an origin the daemon sent the user to, and be https.
    async function gateTab(tabId) {
      if (!Number.isInteger(tabId)) return { err: refuse("bad_tab") };
      let tab;
      try { tab = await ch.tabs.get(tabId); } catch (e) { return { err: refuse("tab_gone") }; }
      const t = tickets.check(tabId, tab.url || "");
      if (!t.ok) return { err: refuse(t.reason) };
      if (!/^https:/.test(tab.url || "")) return { err: refuse("not_https") };
      return { tab };
    }

    async function frameOf(tabId, frameId) {
      const frames = await NW().frames.listFrames(ch, tabId);
      const top = frames.find((f) => f.is_top) || frames.find((f) => f.frameId === 0);
      return { frames, top, frame: frames.find((f) => f.frameId === frameId) };
    }

    // Verify a pay token for exactly this tab, frame and origin and burn it: single use, even if the click is then refused.
    async function redeem(token, tab, frame, origin, totalPaise) {
      const v = await NW().pair.verifyPayToken(token, deps.getKey(), { tab, frame, origin, total_paise: totalPaise, now }, usedTokens);
      if (v.ok) { usedTokens.add(v.payload.jti); if (usedTokens.size > 500) usedTokens.delete(usedTokens.values().next().value); }
      return v;
    }

    // One fill at a time per frame: a second prepare would cancel the first one's pending field.
    const chains = new Map();
    function serial(key, fn) {
      const prev = chains.get(key) || Promise.resolve();
      const p = prev.catch(() => {}).then(fn);
      chains.set(key, p);
      p.finally(() => { if (chains.get(key) === p) chains.delete(key); }).catch(() => {});
      return p;
    }

    const ops = {
      "wallet.status": async () => ({ ok: true, wallet: await walletEnabled(), native: native.state, paired: !!deps.getKey(), fill_active: fillActive > 0, tickets: tickets.list().length }),

      "wallet.ticket": async (req) => ({ ok: true, ...tickets.grant(req.tab, req.origins, (req.ttl_s || 600) * 1000) }),
      "wallet.revoke": async (req) => ({ ok: true, revoked: req.tab === undefined ? (tickets.clear(), true) : tickets.revoke(req.tab) }),

      "wallet.frames": async (req) => {
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const { frames, top } = await frameOf(req.tab, 0);
        return { ok: true, frames: frames.map((f) => ({ frameId: f.frameId, origin: f.origin, is_top: f.is_top, gateway: f.gateway,
          verdict: NW().frames.frameVerdict(f, top, req.role || "cc-number").reason })) };
      },

      "wallet.probe": async (req) => {
        if (!ROLES.has(req.role)) return refuse("bad_role");
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const { frames, top } = await frameOf(req.tab, 0);
        const out = [];
        for (const f of frames) {
          const v = NW().frames.frameVerdict(f, top, req.role);
          if (!v.ok) { out.push({ frameId: f.frameId, origin: f.origin, verdict: v.reason }); continue; }
          await inject(req.tab, f.frameId, FILL_FILES);
          const p = await call(req.tab, f.frameId, (role) => globalThis.NimbusWallet.fill.probe(role), [req.role]);
          out.push({ frameId: f.frameId, origin: f.origin, gateway: f.gateway, verdict: "ok", candidates: p && p.candidates, rejected: p && p.rejected });
        }
        return { ok: true, frames: out };
      },

      "wallet.cancel": async (req) => { try { await call(req.tab, req.frame || 0, () => globalThis.NimbusWallet && globalThis.NimbusWallet.fill && globalThis.NimbusWallet.fill.cancel()); } catch (e) { /* frame gone */ } return { ok: true }; },

      "wallet.fill": (req) => serial(req.tab + ":" + (Number.isInteger(req.frame) ? req.frame : 0), () => ops["wallet.fill.run"](req)),

      "wallet.fill.run": async (req) => {
        if (!ROLES.has(req.role)) return refuse("bad_role");
        if (typeof req.nonce !== "string" || req.nonce.length < 16) return refuse("bad_nonce");
        if (!(await walletEnabled())) return refuse("wallet_disabled");     // no native host, no wallet; there is no other path
        const frameId = Number.isInteger(req.frame) ? req.frame : 0;
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const before = topOrigin(g.tab);
        const { top, frame } = await frameOf(req.tab, frameId);
        const verdict = NW().frames.frameVerdict(frame, top, req.role);
        if (!verdict.ok) return refuse(verdict.reason, { origin: frame && frame.origin });
        await inject(req.tab, frameId, FILL_FILES);
        fillActive++;
        let value = null;
        try {
          const prep = await call(req.tab, frameId, (role) => globalThis.NimbusWallet.fill.prepare(role), [req.role]);
          if (!prep || !prep.ok) return refuse((prep && prep.reason) || "no_field", { origin: prep && prep.origin, candidates: prep && prep.candidates });
          if (prep.origin !== frame.origin) { await call(req.tab, frameId, () => globalThis.NimbusWallet.fill.cancel()); return refuse("frame_origin_changed", { origin: prep.origin }); }
          let rel;
          try {
            rel = await native.releaseFill({ nonce: req.nonce, origin: prep.origin, frame_url: prep.frame_url, role: req.role, tab: req.tab, frame: frameId, top_origin: top.origin });
          } catch (e) {
            await call(req.tab, frameId, () => globalThis.NimbusWallet.fill.cancel()).catch(() => {});
            return refuse(e.reason || e.message || "native_error", { origin: prep.origin });
          }
          value = rel && rel.value; rel = null;
          // still the page the user was sent to, still the same origin, after the round trip to the vault?
          const g2 = await gateTab(req.tab);
          if (g2.err || topOrigin(g2.tab) !== before) { value = null; await call(req.tab, frameId, () => globalThis.NimbusWallet.fill.cancel()).catch(() => {}); return refuse("tab_navigated", { origin: prep.origin }); }
          const w = await call(req.tab, frameId, (role, v, expect) => globalThis.NimbusWallet.fill.commit(role, v, expect), [req.role, value, { origin: prep.origin, frame_url: prep.frame_url }]);
          value = null;
          if (!w || !w.ok) return refuse((w && w.reason) || "write_failed", { origin: prep.origin });
          let moved = false;
          try { const t3 = await ch.tabs.get(req.tab); moved = topOrigin(t3) !== before; } catch (e) { moved = true; }
          return { ok: true, role: req.role, origin: prep.origin, frame: frameId, gateway: frame.gateway || null, cross_origin: !!verdict.cross_origin, navigated_after: moved };
        } finally { value = null; fillActive--; }
      },

      "shop.read_cart": async (req) => {
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const frameId = Number.isInteger(req.frame) ? req.frame : 0;
        await inject(req.tab, frameId, CART_FILES);
        const cart = await call(req.tab, frameId, (sel) => globalThis.NimbusWallet.cart.readCart({ selectors: sel }), [req.selectors || null]);
        if (!cart) return refuse("read_failed");
        const after = await gateTab(req.tab);
        if (after.err || topOrigin(after.tab) !== topOrigin(g.tab)) return refuse("tab_navigated");
        return { ok: true, tab: req.tab, frame: frameId, cart };
      },

      "shop.find_pay_control": async (req) => {
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const frameId = Number.isInteger(req.frame) ? req.frame : 0;
        await inject(req.tab, frameId, CART_FILES);
        const r = await call(req.tab, frameId, () => globalThis.NimbusWallet.cart.findPayControl());
        return r ? { ok: true, tab: req.tab, frame: frameId, origin: topOrigin(g.tab), ...r } : refuse("read_failed");
      },

      // Merchant-adapter routines (shop/merchants/routines.js): reads and ordinary clicks need only a ticket; the "press"
      // op, the one that spends money, also needs a valid pay token.
      "shop.run_routine": async (req) => {
        const frameId = Number.isInteger(req.frame) ? req.frame : 0;
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const spec = req.spec;
        if (!spec || typeof spec !== "object" || Array.isArray(spec) || JSON.stringify(spec).length > 20000) return refuse("bad_spec");
        const { top, frame } = await frameOf(req.tab, frameId);
        const fv = NW().frames.frameVerdict(frame, top, "cc-number");     // payment iframes are fine; opaque or look-alike frames are not
        if (!fv.ok) return refuse(fv.reason, { origin: frame && frame.origin });
        if (spec.op === "press") {
          const v = await redeem(req.pay_token, req.tab, frameId, topOrigin(g.tab), undefined);
          if (!v.ok) return refuse(v.reason);
        }
        await inject(req.tab, frameId, ROUTINE_FILES);
        const out = await call(req.tab, frameId, (sp) => globalThis.NimbusRoutines.run(sp), [spec]);
        const after = await gateTab(req.tab);
        if (after.err || topOrigin(after.tab) !== topOrigin(g.tab)) return refuse("tab_navigated");
        return out && typeof out === "object" ? { ...out, ok: out.ok === true } : refuse("routine_failed");
      },

      "shop.click_classified": async (req) => {
        const frameId = Number.isInteger(req.frame) ? req.frame : 0;
        const g = await gateTab(req.tab); if (g.err) return g.err;
        const origin = topOrigin(g.tab);
        if (typeof req.control_id !== "string") return refuse("bad_control");
        const v = await redeem(req.pay_token, req.tab, frameId, origin, req.total_paise);
        if (!v.ok) return refuse(v.reason);
        await inject(req.tab, frameId, CART_FILES);
        const r = await call(req.tab, frameId, (id, total) => globalThis.NimbusWallet.cart.clickClassified(id, total), [req.control_id, v.payload.total_paise]);
        return r && r.ok ? { ok: true, label: r.label, origin } : refuse((r && r.reason) || "click_failed", { seen_paise: r && r.seen_paise });
      },
    };

    // ---- the universal checkout's content scripts (extension/checkout/) ask for a value or for a pay token check. Who is
    // asking (tab, frame, origin) comes from the browser (the message sender and a fresh frame probe), never from the
    // message. The value goes back only in the reply to that content script; nothing here logs or keeps it.
    async function deliver(req, sender) {
      req = req || {};
      const tabId = sender && sender.tab && sender.tab.id;
      const frameId = Number.isInteger(sender && sender.frameId) ? sender.frameId : 0;
      if (!Number.isInteger(tabId)) return refuse("no_sender_tab");
      const role = Object.prototype.hasOwnProperty.call(CHECKOUT_ROLES, req.role) ? CHECKOUT_ROLES[req.role] : null;
      if (!role) return refuse(req.role === "cc-csc" ? "cvv_secure_input_only" : "role_not_supported");
      if (typeof req.nonce !== "string" || req.nonce.length < 16) return refuse("bad_nonce");
      if (!(await walletEnabled())) return refuse("wallet_disabled");
      const g = await gateTab(tabId); if (g.err) return g.err;
      const before = topOrigin(g.tab);
      const { top, frame } = await frameOf(tabId, frameId);
      const verdict = NW().frames.frameVerdict(frame, top, role);
      if (!verdict.ok) return refuse(verdict.reason, { origin: frame && frame.origin });
      if (req.frame_origin && req.frame_origin !== frame.origin) return refuse("frame_origin_mismatch");
      fillActive++;
      let value = null;
      try {
        let rel;
        try { rel = await native.releaseFill({ nonce: req.nonce, origin: frame.origin, frame_url: frame.url, role, tab: tabId, top_origin: top.origin }); }
        catch (e) { return refuse(e.reason || e.message || "native_error", { origin: frame.origin }); }
        value = rel && rel.value; rel = null;
        if (typeof value !== "string") return refuse("no_value");
        const g2 = await gateTab(tabId);
        if (g2.err || topOrigin(g2.tab) !== before) { value = null; return refuse("tab_navigated", { origin: frame.origin }); }
        const out = { ok: true, value }; value = null;
        return out;
      } finally { value = null; fillActive--; }
    }

    // A pay click inside the page or one of its payment frames. The token was made for the page (frame 0) by the daemon
    // after the user's yes; it names the tab, the top origin and the total. Single use, burnt even if the click is refused.
    async function verifyPay(req, sender) {
      req = req || {};
      const tabId = sender && sender.tab && sender.tab.id;
      const frameId = Number.isInteger(sender && sender.frameId) ? sender.frameId : 0;
      if (!Number.isInteger(tabId)) return { ok: false, reason: "no_sender_tab" };
      const g = await gateTab(tabId); if (g.err) return { ok: false, reason: g.err.reason };
      const origin = topOrigin(g.tab);
      if (req.origin && req.origin !== origin) return { ok: false, reason: "origin_mismatch" };
      const { top, frame } = await frameOf(tabId, frameId);
      const fv = NW().frames.frameVerdict(frame, top, "cc-number");
      if (!fv.ok) return { ok: false, reason: fv.reason };
      let paise;
      if (req.total !== undefined && req.total !== null) {
        paise = Math.round(Number(req.total) * 100);
        if (!Number.isFinite(paise) || paise < 0) return { ok: false, reason: "bad_total" };
      }
      let v = await redeem(req.token, tabId, frameId, origin, paise);
      if (!v.ok && v.reason === "token_tab_frame_mismatch" && frameId !== 0) v = await redeem(req.token, tabId, 0, origin, paise);
      if (!v.ok) return { ok: false, reason: v.reason };
      if (req.cart_hash && v.payload.cart_hash !== req.cart_hash) return { ok: false, reason: "token_cart_mismatch" };
      return { ok: true };
    }

    return {
      handles: (op) => OPS.has(op),
      deliver, verifyPay,
      run: (req) => ops[req.op](req),
      fillActive: () => fillActive > 0,
      helpers: (tabId) => inject(tabId, 0, HELPER_FILES),
      walletEnabled,
    };
  }
  return { createBroker, OPS, FILL_FILES, CART_FILES, HELPER_FILES };
});
