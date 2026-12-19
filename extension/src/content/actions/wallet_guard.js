// Wallet guards for the page actions: Nimbus never types into a secret field and never presses a pay control by number
// or selector. The user confirms a payment on the Nimbus card; only the wallet's own click (shop.click_classified, with a
// pay token) presses it. Needs util.js and the wallet helpers (wallet/mask.js, wallet/cart.js), which the extension
// injects with every page script. Fails closed: without the helpers nothing that acts is allowed.
(function () {
  "use strict";
  const A = globalThis.__nimbus.actions;
  const missing = { code: "blocked_by_policy", message: "the wallet helpers are not loaded in this frame, so Nimbus did not act",
    hint: "Reload the tab and try again." };
  const kindOf = (NW, el) => {
    try { return NW.cart.classifyControl(el.closest("button, input[type=submit], [role=button], a[href]") || el).kind; } catch (e) { return "final_pay"; }
  };
  A.guards.push((action, el) => {
    const NW = globalThis.NimbusWallet;
    if (!NW || !NW.mask || !NW.cart) return missing;
    if (action === "type" || action === "key") {
      if (NW.mask.isMasked(el)) return { code: "blocked_by_policy", message: "this field holds a secret: Nimbus fills it from the wallet or the user types it",
        hint: "Ask the user to fill it in, or use the wallet fill." };
      if (action === "key" && el.form && [...el.form.querySelectorAll("button, input[type=submit]")].some((b) => NW.cart.classifyControl(b).kind === "final_pay")) {
        return { code: "blocked_by_policy", message: "a key press here could submit a payment form: the user confirms it on the Nimbus card",
          hint: "Ask the user to confirm the payment." };
      }
    }
    if (action === "click" || action === "key") {
      const k = kindOf(NW, el);
      if (k === "final_pay" || k === "buy_now") return { code: "blocked_by_policy", message: "this is a pay control: it is not pressed by number, the user confirms it on the Nimbus card",
        hint: "Ask the user to confirm the payment." };
    }
    return null;
  });
})();
