// Stand-in for wallet service + native host. Mirrors the service's release_fill rules (nonce one-shot and bound to
// role/tab/frame, frame URL must belong to the origin, origin must match the item's binding). Fake values only.
const path = require("path"), crypto = require("crypto");
require(path.join(__dirname, "..", "..", "wallet", "psl_data.js"));
const O = require(path.join(__dirname, "..", "..", "wallet", "origin.js"));

class FakeWallet {
  constructor() { this.items = new Map(); this.nonces = new Map(); this.up = true; this.log = []; this.beforeRelease = null; }
  put(handle, binding, values) { this.items.set(handle, { binding, values }); }
  authorize(handle, role, tab, frame) {
    const nonce = crypto.randomBytes(18).toString("base64url");
    this.nonces.set(nonce, { handle, role, tab, frame });
    return nonce;
  }
  get native() {
    const self = this;
    return {
      get state() { return self.up ? "connected" : "missing"; },
      available: async () => self.up,
      releaseFill: async (p) => {
        self.log.push({ origin: p.origin, role: p.role, tab: p.tab, frame: p.frame, top_origin: p.top_origin });
        const err = (reason) => { const e = new Error(reason); e.reason = reason; return e; };
        if (!self.up) throw err("native_unavailable");
        const n = self.nonces.get(p.nonce); self.nonces.delete(p.nonce);
        if (!n) throw err("not_approved");
        if (self.beforeRelease) await self.beforeRelease(p);
        if (n.role !== p.role || n.tab !== p.tab || n.frame !== p.frame) throw err("request_mismatch");
        if (O.originOfUrl(p.frame_url) !== p.origin) throw err("frame_origin_mismatch");
        const item = self.items.get(n.handle);
        const v = O.originMatches(p.origin, item.binding, { role: p.role });
        if (!v.ok) throw err(v.reason);
        // service rule: a cross-origin frame is filled only when the TOP page is one of the item's own origins
        if (p.top_origin !== p.origin && !(item.binding.origins || []).includes(p.top_origin)) throw err("top_origin_mismatch");
        return { ok: true, value: item.values[p.role] };
      },
    };
  }
}
module.exports = { FakeWallet };
