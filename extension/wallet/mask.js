// pageState masking. Anything that is, or was filled as, a secret is reported as bullets, whoever typed it.
(function (root, factory) {
  // Injected again before every op: keep the instance that already holds this frame's state (pending fill, control ids).
  const ns = (root.NimbusWallet = root.NimbusWallet || {});
  const api = ns.mask || factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  ns.mask = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function () {
  "use strict";
  const BULLETS = "••••";
  const filled = new WeakSet();   // lives in the extension's isolated world: the page cannot see or clear it
  const attr = (el, n) => Element.prototype.getAttribute.call(el, n);

  function acTokens(el) {
    return String(attr(el, "autocomplete") || "").toLowerCase().split(/\s+/).filter(Boolean);
  }
  const SENSITIVE_AC = /^(cc-(number|exp|exp-month|exp-year|csc|name|type|given-name|family-name|additional-name)|one-time-code|current-password|new-password)$/;
  // Conservative name/id hints, for sites that do not set autocomplete.
  // "_" counts as a separator here (otp_box, card_pin), unlike with \b
  const SENSITIVE_NAME = /(card[\s_.-]*(number|no|num)|cardnumber|(?<![a-z0-9])pan(?![a-z0-9])|cvv|cvc|csc|security[\s_.-]*code|(?<![a-z0-9])otp(?![a-z0-9])|one[\s_.-]*time|passcode|(?<![a-z0-9])pin(?![a-z0-9])(?![\s_.-]*code)|passw)/i;

  function isSensitive(el) {
    if (!el || el.nodeType !== 1) return false;
    const tag = el.tagName.toLowerCase();
    if (tag !== "input" && tag !== "textarea" && tag !== "select") return false;
    const type = String(attr(el, "type") || "text").toLowerCase();
    if (type === "password") return true;
    if (acTokens(el).some((t) => SENSITIVE_AC.test(t))) return true;
    const hint = [attr(el, "name"), el.id, attr(el, "aria-label"), attr(el, "placeholder")].filter(Boolean).join(" ");
    return SENSITIVE_NAME.test(hint);
  }

  function markFilled(el) { if (el && typeof el === "object") filled.add(el); }
  function isFilled(el) { return filled.has(el); }
  function isMasked(el) { return isSensitive(el) || filled.has(el); }

  // The value to report for an input: bullets when masked and non-empty, "" when empty, a trimmed value otherwise.
  function reportValue(el, max) {
    let v = "";
    try { v = String(el.value || ""); } catch (e) { return ""; }
    if (!v) return "";
    return isMasked(el) ? BULLETS : v.slice(0, max || 40);
  }

  // URL as shown to the model and the guard: origin and path only, a marker when a query was dropped.
  function safeUrl(u) {
    try {
      const x = new URL(u, (typeof document !== "undefined" && document.baseURI) || undefined);
      return x.origin === "null" ? x.protocol : x.origin + x.pathname + (x.search ? "?…" : "");
    } catch (e) { return ""; }
  }

  // Structural facts for the guard and risk gate: type, autocomplete, href, form action. Never a secret.
  function describe(el) {
    const tag = el.tagName.toLowerCase();
    const d = { type: tag === "input" ? String(attr(el, "type") || "text").toLowerCase() : tag };
    const ac = attr(el, "autocomplete");
    if (ac) d.autocomplete = ac.slice(0, 40);
    if (tag === "a" && attr(el, "href")) d.href = safeUrl(attr(el, "href"));
    let form = null;
    try { form = (el.form !== undefined ? Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "form").get.call(el) : null); } catch (e) { form = el.closest ? el.closest("form") : null; }
    if (!form && el.closest) form = el.closest("form");
    const fa = (tag === "button" || tag === "input") && attr(el, "formaction");
    if (fa) d.formAction = safeUrl(fa);
    else if (form) { const a = attr(form, "action"); d.formAction = a ? safeUrl(a) : safeUrl(location.href); }
    if (isMasked(el)) d.masked = true;
    return d;
  }

  return { BULLETS, isSensitive, isMasked, isFilled, markFilled, reportValue, describe, safeUrl };
});
