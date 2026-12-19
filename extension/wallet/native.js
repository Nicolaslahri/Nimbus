// Native Messaging client for the wallet host (stdio JSON, extension ID pinned by the host manifest).
// If the host is not installed the wallet is simply off: there is no fallback to the WebSocket bridge, and no
// secret ever travels any other way.
//
// Protocol of wallet/host/nimbus_native_host.py. Requests {type, id, ...}, replies {ok, id, ...}:
//   {type:"ping"}                                          -> {ok:true, pong:true, protocol:1}
//   {type:"fill", nonce, origin, frame_url, role, tab, frame} -> {ok:true, value} or {ok:false, error, reason?}
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  (root.NimbusWallet = root.NimbusWallet || {}).native = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const HOST = "app.nimbus.wallet";

  class NativeClient {
    constructor(chromeApi, opts) {
      this.chrome = chromeApi; this.host = (opts && opts.host) || HOST; this.timeoutMs = (opts && opts.timeoutMs) || 15000;
      this.retryMs = (opts && opts.retryMs) || 30000; this.now = (opts && opts.now) || Date.now;
      this.port = null; this.nextId = 1; this.pending = new Map(); this.missingUntil = 0; this.lastError = "";
    }
    get state() { return this.port ? "connected" : this.now() < this.missingUntil ? "missing" : "idle"; }
    _fail(msg) {
      this.lastError = String(msg || "native host unavailable");
      this.missingUntil = this.now() + this.retryMs;
      const p = this.pending; this.pending = new Map(); this.port = null;
      for (const { reject, timer } of p.values()) { clearTimeout(timer); reject(new Error("native_unavailable")); }
    }
    _connect() {
      if (this.port) return this.port;
      if (this.now() < this.missingUntil) throw new Error("native_unavailable");
      if (!this.chrome || !this.chrome.runtime || !this.chrome.runtime.connectNative) { this._fail("no nativeMessaging"); throw new Error("native_unavailable"); }
      let port;
      try { port = this.chrome.runtime.connectNative(this.host); } catch (e) { this._fail(e && e.message); throw new Error("native_unavailable"); }
      port.onMessage.addListener((m) => {
        const w = m && this.pending.get(m.id);
        if (!w) return;
        this.pending.delete(m.id); clearTimeout(w.timer);
        if (m.ok) w.resolve(m); else { const why = m.reason || m.error || "native_error"; const e = new Error(why); e.reason = why; w.reject(e); }
      });
      port.onDisconnect.addListener(() => { const le = this.chrome.runtime.lastError; this._fail(le && le.message); });
      this.port = port;
      return port;
    }
    request(type, params) {
      return new Promise((resolve, reject) => {
        let port; try { port = this._connect(); } catch (e) { reject(e); return; }
        const id = this.nextId++;
        const timer = setTimeout(() => { this.pending.delete(id); reject(new Error("native_timeout")); }, this.timeoutMs);
        this.pending.set(id, { resolve, reject, timer });
        try { port.postMessage({ ...(params || {}), id, type }); } catch (e) { this.pending.delete(id); clearTimeout(timer); this._fail(e && e.message); reject(new Error("native_unavailable")); }
      });
    }
    // true only when the host answered hello: this is what "wallet enabled" means
    async available() { try { const r = await this.request("ping"); return !!r.pong; } catch (e) { return false; } }
    releaseFill(params) { return this.request("fill", params); }
    close() { try { if (this.port) this.port.disconnect(); } catch (e) { /* gone */ } this.port = null; }
  }
  return { NativeClient, HOST };
});
