// Frame awareness for payment widgets: every frame of a tab is listed and checked on its own origin.
// A card iframe (Razorpay, Juspay, PayU, Stripe, ...) is only ever filled with payment roles, only when its
// own origin passes the wallet service's binding check, and only when the top page has a navigation ticket.
(function (root, factory) {
  // Injected again before every op: keep the instance that already holds this frame's state (pending fill, control ids).
  const ns = (root.NimbusWallet = root.NimbusWallet || {});
  const api = ns.frames || factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  ns.frames = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const O = () => (typeof module === "object" && module.exports && !(root.NimbusWallet && root.NimbusWallet.origin) ? require("./origin.js") : root.NimbusWallet.origin);

  // Names a gateway for display and warnings. NEVER used to authorise a fill: the item's own binding decides.
  const GATEWAYS = [
    ["razorpay", /(^|\.)razorpay\.com$/], ["juspay", /(^|\.)juspay\.(in|io)$/], ["payu", /(^|\.)payu\.in$|(^|\.)payu\.com$/],
    ["stripe", /(^|\.)stripe\.com$|(^|\.)stripe\.network$/], ["cashfree", /(^|\.)cashfree\.com$/], ["phonepe", /(^|\.)phonepe\.com$/],
    ["billdesk", /(^|\.)billdesk\.com$/], ["paytm", /(^|\.)paytm\.(com|in)$/], ["ccavenue", /(^|\.)ccavenue\.com$/],
  ];
  function gatewayOf(origin) {
    try { const h = new URL(origin).hostname; const g = GATEWAYS.find(([, re]) => re.test(h)); return g ? g[0] : null; } catch (e) { return null; }
  }

  // Runs inside each frame (allFrames). Must be self-contained.
  function frameProbe() {
    let anc = [];
    try { anc = Array.from(location.ancestorOrigins || []); } catch (e) { /* none */ }
    return { url: location.href, origin: window.origin === location.origin ? location.origin : "null", is_top: window.top === window, ancestors: anc };
  }

  // chrome.scripting results -> [{frameId, url, origin, is_top, gateway}]
  function fromResults(results) {
    return (results || []).filter((r) => r && r.result).map((r) => ({
      frameId: r.frameId, url: r.result.url, origin: r.result.origin, is_top: !!r.result.is_top, ancestors: r.result.ancestors || [],
      gateway: gatewayOf(r.result.origin),
    }));
  }
  async function listFrames(chromeApi, tabId) {
    const res = await chromeApi.scripting.executeScript({ target: { tabId, allFrames: true }, func: frameProbe });
    return fromResults(res);
  }

  // Local gate for one frame before any value is requested. Returns {ok, reason}. top = the tab's top-level frame.
  function frameVerdict(frame, top, role) {
    const o = O();
    if (!frame || !top) return { ok: false, reason: "frame_unknown" };
    if (!frame.origin || frame.origin === "null") return { ok: false, reason: "opaque_origin" };
    const fo = o.originOf(frame.url);
    if (!fo || fo !== frame.origin) return { ok: false, reason: "frame_url_unknown" };   // missing or lying frame URL: no fill
    if (new URL(fo).protocol !== "https:") return { ok: false, reason: "not_https" };
    const risk = o.strictRefusal(fo);                     // punycode, mixed script, IP host, odd port ...
    if (risk) return { ok: false, reason: risk };
    if (frame.frameId === top.frameId) return { ok: true, reason: "ok", cross_origin: false };
    if (frame.origin === top.origin) return { ok: true, reason: "ok", cross_origin: false };
    if (!o.PAYMENT_ROLES.has(role)) return { ok: false, reason: "cross_origin_frame_nonpayment" };   // logins and addresses stay out of iframes
    // the immediate chain of ancestors must end at the page the user is on
    if (frame.ancestors && frame.ancestors.length && frame.ancestors[frame.ancestors.length - 1] !== top.origin) return { ok: false, reason: "ancestor_mismatch" };
    return { ok: true, reason: "ok", cross_origin: true, gateway: frame.gateway || gatewayOf(frame.origin) };
  }

  return { GATEWAYS, gatewayOf, frameProbe, fromResults, listFrames, frameVerdict };
});
