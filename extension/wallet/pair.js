// Bridge authentication, extension side. Speaks the protocol of bridge_auth.py (the daemon side). HMAC-SHA256 only,
// through WebCrypto: no home-made crypto.
//
//   daemon -> {auth:"challenge", v:1, nonce:ND}
//   ext    -> {auth:"hello", ext:ID, nonce:NE, proof:HMAC(token,"ext1|ND|NE|ID")}          paired before
//        or   {auth:"pair",  ext:ID, nonce:NE, code:"123456"}                              first time, code from the bar
//   daemon -> {auth:"ok", proof:HMAC(token,"daemon1|ND|NE|ID")}     (or "paired" + token; "denied" + reason)
//   The extension verifies the daemon's proof BEFORE it sends or does anything. The key is the ASCII bytes of the
//   64-hex-char token. Session key SK = HMAC(token,"session1|ND|NE|ID") (raw bytes). Then every frame, both ways:
//   {n, m, mac}  with n = 1,2,3... per direction and mac = hex HMAC(SK, DIR|n|canonical(m)), DIR "e2d" or "d2e".
//   canonical(m) = Python json.dumps(m, sort_keys=True, separators=(",",":"), ensure_ascii=True). Avoid floats.
//
// Pay tokens (minted by the daemon's confirmation handler, checked here before any pay control is pressed):
//   "v1." + base64url(JSON payload) + "." + hex HMAC(SK, "pay1|" + base64url(payload))
//   payload {cart_hash, total_paise, origin, tab, frame, exp (unix seconds), jti}. SK is per connection, so a token
//   cannot be replayed on another connection and only the paired daemon can mint one.
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  (root.NimbusWallet = root.NimbusWallet || {}).pair = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";
  const cryptoObj = () => root.crypto || require("node:crypto").webcrypto;
  const subtle = () => cryptoObj().subtle;
  const te = new TextEncoder();

  const toHex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  function fromHex(h) {
    if (typeof h !== "string" || h.length % 2 || /[^0-9a-f]/i.test(h)) throw new Error("bad_hex");
    const out = new Uint8Array(h.length / 2); for (let i = 0; i < out.length; i++) out[i] = parseInt(h.substr(i * 2, 2), 16); return out;
  }
  function b64u(bytes) { let s = ""; for (const b of bytes) s += String.fromCharCode(b); return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); }
  function unb64u(str) {
    const s = String(str).replace(/-/g, "+").replace(/_/g, "/"); const bin = atob(s + "=".repeat((4 - (s.length % 4)) % 4));
    const out = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i); return out;
  }
  // Same bytes as Python's json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
  function canonical(x) {
    if (x === null || typeof x !== "object") {
      return JSON.stringify(x).replace(/[\u007f-￿]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
    }
    if (Array.isArray(x)) return "[" + x.map(canonical).join(",") + "]";
    return "{" + Object.keys(x).filter((k) => x[k] !== undefined).sort().map((k) => canonical(k) + ":" + canonical(x[k])).join(",") + "}";
  }
  const hkey = (raw) => subtle().importKey("raw", raw, { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
  const hmacRaw = async (key, msg) => new Uint8Array(await subtle().sign("HMAC", await hkey(key), te.encode(msg)));
  const hmacHex = async (key, msg) => toHex(await hmacRaw(key, msg));
  async function verifyHex(key, msg, macHex) {   // constant time inside WebCrypto
    let sig; try { sig = fromHex(macHex); } catch (e) { return false; }
    return subtle().verify("HMAC", await hkey(key), sig, te.encode(msg));
  }
  const rand = (n) => cryptoObj().getRandomValues(new Uint8Array(n));
  const TOKEN_RE = /^[0-9a-f]{64}$/;

  class BridgeSession {
    // store: {getToken(): Promise<string|null>, setToken(t), takePairCode(): string|null, peekPairCode(): string|null}
    constructor(extId, store) { this.extId = String(extId); this.store = store; this.reset(); }
    reset() { this.state = "wait_challenge"; this.nd = this.ne = this.mode = this.token = null; this.k = null; this.tx = 0; this.rx = 0; }
    get ready() { return this.state === "ready"; }
    get key() { return this.k; }

    // Handshake frames only. Returns the object to send, or null. Throws Error(reason) to abort the connection.
    async step(msg) {
      if (!msg || typeof msg !== "object") throw new Error("bad_frame");
      if (this.state === "wait_challenge") {
        if (msg.auth !== "challenge" || typeof msg.nonce !== "string" || !/^[0-9a-f]{16,64}$/.test(msg.nonce)) throw new Error("bad_challenge");
        this.nd = msg.nonce; this.ne = toHex(rand(16));
        const code = this.store.peekPairCode(), token = await this.store.getToken();
        if (code) { this.mode = "pair"; this.state = "wait_ok"; return { auth: "pair", ext: this.extId, nonce: this.ne, code }; }
        if (!token || !TOKEN_RE.test(token)) throw new Error("not_paired");
        this.mode = "hello"; this.token = token; this.state = "wait_ok";
        return { auth: "hello", ext: this.extId, nonce: this.ne, proof: await hmacHex(te.encode(token), `ext1|${this.nd}|${this.ne}|${this.extId}`) };
      }
      if (this.state === "wait_ok") {
        if (msg.auth === "denied") { const e = new Error("denied: " + String(msg.reason || "").slice(0, 60)); e.denied = true; throw e; }
        const token = this.mode === "pair" ? msg.token : this.token;
        if ((this.mode === "pair" ? msg.auth !== "paired" : msg.auth !== "ok") || typeof token !== "string" || !TOKEN_RE.test(token)) throw new Error("bad_reply");
        if (!(await verifyHex(te.encode(token), `daemon1|${this.nd}|${this.ne}|${this.extId}`, msg.proof))) throw new Error("daemon_not_authentic");
        if (this.mode === "pair") { await this.store.setToken(token); this.store.takePairCode(); }
        this.k = await hmacRaw(te.encode(token), `session1|${this.nd}|${this.ne}|${this.extId}`);
        this.state = "ready"; this.token = null;
        return null;
      }
      throw new Error("unexpected_handshake");
    }
    async seal(m) { this.tx++; return { n: this.tx, m, mac: await hmacHex(this.k, `e2d|${this.tx}|${canonical(m)}`) }; }
    async open(frame) {
      if (!this.ready) throw new Error("not_ready");
      if (!frame || typeof frame !== "object" || !Number.isSafeInteger(frame.n) || typeof frame.mac !== "string" || !("m" in frame)) throw new Error("unsealed_frame");
      if (frame.n !== this.rx + 1) throw new Error("bad_sequence");
      if (!(await verifyHex(this.k, `d2e|${frame.n}|${canonical(frame.m)}`, frame.mac))) throw new Error("bad_mac");
      this.rx = frame.n;
      return frame.m;
    }
  }

  async function verifyPayToken(token, key, ctx, seen) {
    const bad = (reason) => ({ ok: false, reason });
    if (!key) return bad("no_session");
    if (typeof token !== "string") return bad("no_token");
    const parts = token.split(".");
    if (parts.length !== 3 || parts[0] !== "v1") return bad("bad_token");
    if (!(await verifyHex(key, "pay1|" + parts[1], parts[2]))) return bad("bad_token_mac");
    let p; try { p = JSON.parse(new TextDecoder().decode(unb64u(parts[1]))); } catch (e) { return bad("bad_token"); }
    const now = Math.floor((ctx.now ? ctx.now() : Date.now()) / 1000);
    if (!Number.isFinite(p.exp) || now >= p.exp) return bad("token_expired");
    if (p.tab !== ctx.tab || p.frame !== ctx.frame) return bad("token_tab_frame_mismatch");
    if (p.origin !== ctx.origin) return bad("token_origin_mismatch");
    if (!Number.isInteger(p.total_paise) || p.total_paise < 0) return bad("bad_token");
    if (ctx.total_paise !== undefined && ctx.total_paise !== null && p.total_paise !== ctx.total_paise) return bad("token_total_mismatch");
    if (typeof p.jti !== "string" || !p.jti) return bad("bad_token");
    if (seen && seen.has(p.jti)) return bad("token_used");
    return { ok: true, payload: p };
  }

  return { toHex, fromHex, b64u, unb64u, canonical, hmacHex, hmacRaw, verifyHex, BridgeSession, verifyPayToken, TOKEN_RE };
});
