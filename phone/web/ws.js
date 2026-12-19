// Nimbus phone: signed WebSocket client with reconnect, last_seq resume and
// an expiring outbox. See crypto.js for the handshake. No DOM, no globals
// except the defaults injected below, so it runs under node for tests.
import * as C from "./crypto.js";

export const STATES = ["idle", "connecting", "authenticating", "open", "offline", "revoked", "unauthorized", "stopped"];

export class Emitter {
  constructor() { this.m = new Map(); }
  on(type, fn) {
    if (!this.m.has(type)) this.m.set(type, new Set());
    this.m.get(type).add(fn);
    return () => this.off(type, fn);
  }
  off(type, fn) { this.m.get(type)?.delete(fn); }
  emit(type, data) {
    for (const k of [type, "*"]) {
      for (const fn of [...(this.m.get(k) || [])]) {
        try { k === "*" ? fn(type, data) : fn(data, type); } catch (e) { console.error("nimbus handler", type, e); }
      }
    }
  }
}

export function wsUrl(base, ticket) {
  const u = new URL(base);
  u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
  u.pathname = "/ws";
  u.search = "ticket=" + encodeURIComponent(ticket);
  u.hash = "";
  return u.toString();
}

// Difference between the PC's clock and ours, from the HTTP Date header (ms). null when unknown.
export function clockSkewMs(res) {
  const d = res && res.headers && res.headers.get && res.headers.get("date");
  const t = d ? Date.parse(d) : NaN;
  return Number.isFinite(t) ? t - Date.now() : null;
}

export function backoffDelay(attempt, min = 1000, max = 15000, rnd = Math.random) {
  const base = Math.min(max, min * 2 ** Math.max(0, attempt - 1));
  return Math.round(base * (0.75 + rnd() * 0.5)); // +-25% jitter so a flaky PC is not hammered in lockstep
}

export class NimbusSocket extends Emitter {
  constructor(o) {
    super();
    this.identity = o.identity;
    this.base = o.base;                       // origin of the gateway
    this.fetchImpl = o.fetchImpl || globalThis.fetch?.bind(globalThis);
    this.WS = o.WebSocketImpl || globalThis.WebSocket;
    this.store = o.store || C.getStore();
    this.min = o.backoffMin ?? 1000;
    this.max = o.backoffMax ?? 15000;
    this.pingMs = o.pingMs ?? 20000;
    this.deadMs = o.deadMs ?? 45000;          // no frame at all for this long: reconnect
    this.outboxTtl = o.outboxTtl ?? 10 * 60 * 1000;
    this.rnd = o.rnd || Math.random;
    this.state = "idle";
    this.attempt = 0;
    this.lastSeq = 0;
    this.outbox = [];
    this._stopped = true;
    this._ws = null;
    this._timers = {};
    this._gen = 0;
    this._authFails = 0;
  }

  async start() {
    if (!this._stopped) return;
    this._stopped = false;
    const saved = await this.store.get("last_seq");
    if (typeof saved === "number") this.lastSeq = saved;
    this._connect();
  }

  stop(reason = "stopped") {
    this._stopped = true;
    this._gen++;
    this._clearTimers();
    const ws = this._ws; this._ws = null;
    if (ws) { try { ws.close(1000, "client stop"); } catch {} }
    this._set(reason === "revoked" || reason === "unauthorized" ? reason : "stopped");
  }

  // Page came to the foreground or the network came back: do not wait out the backoff.
  nudge() {
    if (this._stopped || this.state === "open" || this.state === "connecting" || this.state === "authenticating") return;
    clearTimeout(this._timers.retry);
    this.attempt = 0;
    this._connect();
  }

  _set(state, extra = {}) {
    if (this.state === state && !Object.keys(extra).length) return;
    this.state = state;
    this.emit("status", { state, attempt: this.attempt, ...extra });
  }

  _clearTimers() { for (const k of Object.keys(this._timers)) { clearTimeout(this._timers[k]); clearInterval(this._timers[k]); } this._timers = {}; }

  async _connect() {
    if (this._stopped) return;
    const gen = ++this._gen;
    this._set("connecting");
    let ticket;
    try {
      const r = await C.signedFetch(this.identity, "/api/ws-ticket", { method: "POST", body: "{}" }, this.fetchImpl, this.base);
      if (gen !== this._gen) return;
      if (r.status === 401 || r.status === 403) {
        // The PC never says why (no oracle). Wrong phone clock looks the same as a removed device, so retry a few
        // times and tell the person about the clock before giving up.
        this._authFails++;
        const skew = clockSkewMs(r);
        if (skew !== null && Math.abs(skew) > 50000) this.emit("clock", { skewMs: skew });
        if (this._authFails >= 3) { this.stop("unauthorized"); this.emit("unauthorized", { status: r.status, skewMs: skew }); return; }
        throw new Error("unauthorized");
      }
      this._authFails = 0;
      if (r.status === 429) throw new Error("slow down");
      if (!r.ok) throw new Error("ticket " + r.status);
      ticket = (await r.json()).ticket;
      if (!ticket) throw new Error("no ticket");
    } catch (e) {
      if (gen === this._gen) this._fail(String(e?.message || e));
      return;
    }
    if (gen !== this._gen) return;
    let ws;
    try { ws = new this.WS(wsUrl(this.base, ticket)); } catch (e) { this._fail(String(e)); return; }
    this._ws = ws;
    this._set("authenticating");
    this._touch(gen);
    ws.onmessage = (ev) => { if (gen === this._gen) this._onMessage(ev.data, ticket, ws); };
    ws.onclose = (ev) => {
      if (gen !== this._gen) return;
      this._ws = null;
      if (ev && ev.code === 4403) { this.stop("revoked"); this.emit("revoked", { code: 4403 }); return; } // the PC removed this phone
      this._fail("closed");
    };
    ws.onerror = () => {}; // onclose follows
  }

  _fail(reason) {
    if (this._stopped) return;
    this._gen++;
    this._clearTimers();
    const ws = this._ws; this._ws = null;
    if (ws) { ws.onclose = null; try { ws.close(); } catch {} }
    this.attempt++;
    const delay = backoffDelay(this.attempt, this.min, this.max, this.rnd);
    this._set("offline", { reason, retryIn: delay });
    this._timers.retry = setTimeout(() => this._connect(), delay);
  }

  _touch(gen) {
    clearTimeout(this._timers.dead);
    this._timers.dead = setTimeout(() => { if (gen === this._gen) this._fail("silent"); }, this.deadMs);
  }

  async _onMessage(data, ticket, ws) {
    let f;
    try { f = JSON.parse(typeof data === "string" ? data : new TextDecoder().decode(data)); } catch { return; }
    if (!f || typeof f.t !== "string") return;
    this._touch(this._gen);
    switch (f.t) {
      case "challenge": {
        ws.send(JSON.stringify(await C.signWsAuth(this.identity, f.nonce, { last_seq: this.lastSeq })));
        return;
      }
      case "hello": {
        this.attempt = 0;
        this._authFails = 0;
        // snapshot: the PC could not replay from last_seq (restart or too long away); its full state follows
        if (f.mode === "snapshot" || f.reset) { this.lastSeq = 0; this._saveSeq(); }
        this._set("open");
        this._timers.ping = setInterval(() => this._raw({ t: "ping", ts: Date.now() }), this.pingMs);
        this.emit("hello", f);
        this._flush();
        return;
      }
      case "bye": {
        this.emit("bye", f);
        if (f.reason === "revoked") { this.stop("revoked"); this.emit("revoked", f); }
        return;
      }
      case "pong": return;
    }
    if (typeof f.seq === "number") {
      if (f.seq <= this.lastSeq && !f.snapshot) return; // replay overlap

      this.lastSeq = f.seq;
      this._saveSeq();
    }
    this.emit(f.t, f);
  }

  _saveSeq() {
    clearTimeout(this._timers.seq);
    this._timers.seq = setTimeout(() => this.store.set("last_seq", this.lastSeq).catch(() => {}), 250);
  }

  _raw(obj) {
    const ws = this._ws;
    if (!ws || this.state !== "open") return false;
    try { ws.send(JSON.stringify(obj)); return true; } catch { return false; }
  }

  // Send now or fail. For live controls (cancel, answers).
  send(t, payload = {}) { return this._raw({ t, ...payload }); }

  // Send now or hold in the outbox for up to outboxTtl. For typed tasks.
  submit(t, payload = {}) {
    const item = { id: C.randomNonce(6), t, payload, at: Date.now(), status: "waiting" };
    if (this._raw({ t, ...payload, cid: item.id })) return item;
    this.outbox.push(item);
    if (this.outbox.length > 20) this.outbox.shift();
    item.timer = setTimeout(() => { if (item.status === "waiting") { item.status = "expired"; this.emit("outbox", this.outboxList()); } }, this.outboxTtl);
    this.emit("outbox", this.outboxList());
    return item;
  }

  outboxList() { return this.outbox.map(({ id, t, payload, at, status }) => ({ id, t, payload, at, status })); }

  resend(id) {
    const it = this.outbox.find((x) => x.id === id);
    if (!it) return false;
    it.status = "waiting"; it.at = Date.now();
    clearTimeout(it.timer);
    it.timer = setTimeout(() => { if (it.status === "waiting") { it.status = "expired"; this.emit("outbox", this.outboxList()); } }, this.outboxTtl);
    this.emit("outbox", this.outboxList());
    if (this.state === "open") this._flush();
    return true;
  }

  dismissOutbox(id) {
    const i = this.outbox.findIndex((x) => x.id === id);
    if (i >= 0) { clearTimeout(this.outbox[i].timer); this.outbox.splice(i, 1); this.emit("outbox", this.outboxList()); }
  }

  _flush() {
    let changed = false;
    for (const it of [...this.outbox]) {
      if (it.status !== "waiting") continue;
      if (Date.now() - it.at > this.outboxTtl) { it.status = "expired"; changed = true; continue; }
      if (this._raw({ t: it.t, ...it.payload, cid: it.id })) { clearTimeout(it.timer); this.outbox.splice(this.outbox.indexOf(it), 1); changed = true; }
    }
    if (changed) this.emit("outbox", this.outboxList());
  }
}
