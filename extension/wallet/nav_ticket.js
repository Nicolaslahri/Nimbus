// Navigation tickets. nimbusd grants {tab -> allowed origins} when the user's task or a shop adapter navigates.
// A page the user did not ask for (redirect to another origin, popup, link the model followed) has no ticket, so
// nothing can be filled into it. Also: the model may only navigate to http(s) URLs.
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  (root.NimbusWallet = root.NimbusWallet || {}).nav = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const originMod = () => (typeof module === "object" && module.exports && !(root.NimbusWallet && root.NimbusWallet.origin) ? require("./origin.js") : root.NimbusWallet.origin);
  const MAX_TTL_MS = 30 * 60 * 1000;

  class NavTickets {
    constructor(opts) { this.now = (opts && opts.now) || Date.now; this.map = new Map(); }
    grant(tab, origins, ttlMs) {
      const O = originMod();
      const set = new Set((Array.isArray(origins) ? origins : []).map(O.originOf).filter(Boolean));
      if (!Number.isInteger(tab) || !set.size) throw new Error("bad ticket");
      const ttl = Math.max(1000, Math.min(Number(ttlMs) || 10 * 60 * 1000, MAX_TTL_MS));
      this.map.set(tab, { origins: set, exp: this.now() + ttl });
      return { tab, origins: Array.from(set), expires_in_ms: ttl };
    }
    revoke(tab) { return this.map.delete(tab); }
    clear() { this.map.clear(); }
    // Is the tab's current URL (or origin) one the daemon sent the user to?
    check(tab, urlOrOrigin) {
      const t = this.map.get(tab);
      if (!t) return { ok: false, reason: "no_ticket" };
      if (this.now() >= t.exp) { this.map.delete(tab); return { ok: false, reason: "ticket_expired" }; }
      const o = originMod().originOf(urlOrOrigin);
      if (!o) return { ok: false, reason: "bad_origin" };
      return t.origins.has(o) ? { ok: true, reason: "ok" } : { ok: false, reason: "origin_not_ticketed" };
    }
    list() { return Array.from(this.map, ([tab, t]) => ({ tab, origins: Array.from(t.origins), expires_in_ms: Math.max(0, t.exp - this.now()) })); }
  }

  // Turn what the model typed into an http(s) URL, or refuse. Never javascript:, data:, file:, chrome:, blob:, ...
  function modelNavigation(input) {
    if (typeof input !== "string") return { ok: false, reason: "bad_url" };
    const s = input.trim();
    const bare = s.replace(/[\t\r\n]/g, "");
    const hasScheme = /^[a-z][a-z0-9+.-]*:(\/\/|(?!\d))/i.test(bare);
    const full = hasScheme ? bare : "https://" + bare;
    const o = originMod().originOf(full);
    if (!o) return { ok: false, reason: hasScheme ? "scheme_refused" : "bad_url" };
    return { ok: true, url: full };
  }

  return { NavTickets, modelNavigation, MAX_TTL_MS };
});
