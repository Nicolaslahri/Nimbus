// BridgeClient: the one owner of the websocket to nimbusd. Everything it touches is injected (deps), so the same
// class runs in the service worker and in node tests with a fake socket and a fake clock.
//
// deps: {
//   WebSocket,                      constructor
//   local, session,                 storage areas: { get(key)->Promise<obj>, set(obj), remove(key) }
//   now(), setTimeout, clearTimeout, setInterval, clearInterval, random(), getRandomValues(u8)
//   extVersion, listOps()->[name], dispatch(req, ctx)->Promise<outcome>, runHooks(kind, ctx)
//   getWindows()->Promise<{windows, focus}>, onStatus(status), log(...)
// }

import {
  KEYS, T, LIMITS, wsUrl, sanitizeConfig, normalizePort, newInstallId,
} from "./config.js";
import { backoffDelay } from "./backoff.js";
import { buildHello, classify, normalizeRequest, serializeReply, toError } from "./protocol.js";

const OPEN = 1;
// Refused states: the retry timer is short (10 s at most) but it never stops; only a new token / manual connect makes it immediate.
const HALTED = new Set(["auth_failed", "replaced", "incompatible"]);

export class BridgeClient {
  constructor(deps) {
    this.d = deps;
    this.cfg = sanitizeConfig(null);
    this.ws = null;
    this.gen = 0;                 // bumps on every socket; callbacks of an older socket are ignored (single owner)
    this.state = "disabled";
    this.mode = null;             // 1 | 2 once the handshake is settled
    this.attempts = 0;
    this.nextRetryAt = 0;
    this.haltedUntil = 0;
    this.retryTimer = null;
    this.helloTimer = null;
    this.connectTimer = null;
    this.pingTimer = null;
    this.stableTimer = null;
    this.stateSince = 0;
    this.lastOpenAt = 0;
    this.lastRx = 0;
    this.connectedAt = 0;
    this.lastError = null;
    this.daemon = null;
    this.replacedAt = [];
    this.inflight = new Map();    // id -> { ctl, req, finish }
    this.lostIds = [];            // ids that were running when the previous worker died
    this.outbox = [];             // { k:'reply'|'event', key?, id?, s, at, ttl }
    this.dropped = 0;
    this.started = false;
    this._writes = Promise.resolve();
    this._lastFocus = false;
  }

  // ------------------------------------------------------------------ lifecycle

  /** Load persisted state, then connect. Safe to call on every worker start. */
  async start() {
    if (this.started) return;
    this.started = true;
    await this._loadConfig();
    const rt = (await this.d.local.get(KEYS.runtime))[KEYS.runtime] || {};
    this.attempts = Number.isInteger(rt.attempts) ? rt.attempts : 0;
    this.lastError = rt.lastError || null;
    const s = await this.d.session.get([KEYS.outbox, KEYS.inflight]);
    this.outbox = Array.isArray(s[KEYS.outbox]) ? s[KEYS.outbox].filter((m) => m && typeof m.s === "string") : [];
    const inf = s[KEYS.inflight];
    this.lostIds = inf && typeof inf === "object" ? Object.entries(inf).map(([id, v]) => ({ id: v.id ?? id, v: v.v })) : [];
    if (this.lostIds.length) this._persist(KEYS.inflight, {});
    this.state = this.cfg.enabled ? "connecting" : "disabled";
    this._publish();
    this.ensureConnected("startup");
  }

  async _loadConfig() {
    const raw = (await this.d.local.get(KEYS.config))[KEYS.config];
    this.cfg = sanitizeConfig(raw);
    if (!this.cfg.installId) {
      this.cfg.installId = newInstallId(this.d.getRandomValues);
      await this.d.local.set({ [KEYS.config]: this.cfg });
    }
  }

  /** Every trigger (startup, alarm, popup, config change, retry timer) funnels here. Idempotent. */
  ensureConnected(reason = "unknown") {
    if (!this.started) return;
    if (!this.cfg.enabled) { this._setState("disabled"); return; }
    const manual = reason === "manual" || reason === "config";
    if (this.ws && !manual) {
      this._checkLiveness(); // a dead socket (closed under us, or stuck connecting) is torn down and retried right away
      if (this.ws) return;
    }
    if (this.ws) return;
    if (manual) {
      this.attempts = 0;
      this.haltedUntil = 0;
      this._clearRetry();
      this._open(reason);
      return;
    }
    if (HALTED.has(this.state) && this.d.now() < this.haltedUntil) return;
    // A live timer will fire; an alarm must not cut it short. A tab/window event ("wake") may: the daemon could be back
    // right now, and one attempt every wakeMinGapMs costs nothing.
    if (reason === "wake") {
      if (this.d.now() - this.lastOpenAt < T.wakeMinGapMs) return;
    } else if (reason === "alarm" && this.retryTimer && this.d.now() < this.nextRetryAt) return;
    this._clearRetry();
    this._open(reason);
  }

  /** Drop the connection and stay down (popup toggle off, or shutdown). */
  disconnect(reason = "disconnect") {
    this._clearRetry();
    this._teardown(reason);
    this._setState(this.cfg.enabled ? "idle" : "disabled");
  }

  async setConfig(patch = {}) {
    const next = { ...this.cfg };
    if ("port" in patch) {
      const p = normalizePort(patch.port);
      if (p === null) throw Object.assign(new Error("port must be 1024-65535"), { code: "bad_args" });
      next.port = p;
    }
    if ("token" in patch) next.token = String(patch.token ?? "").trim().slice(0, 256);
    if ("enabled" in patch) next.enabled = patch.enabled !== false;
    const changed = next.port !== this.cfg.port || next.token !== this.cfg.token || next.enabled !== this.cfg.enabled;
    this.cfg = next;
    await this.d.local.set({ [KEYS.config]: next });
    if (changed) this._applyConfigChange();
    else this._publish();
    return this.getStatus();
  }

  /** storage.onChanged told us the config key changed (popup wrote it directly). */
  async reloadConfig() {
    const before = JSON.stringify([this.cfg.port, this.cfg.token, this.cfg.enabled]);
    const raw = (await this.d.local.get(KEYS.config))[KEYS.config];
    const next = sanitizeConfig(raw);
    next.installId = this.cfg.installId || next.installId;
    this.cfg = next;
    if (JSON.stringify([next.port, next.token, next.enabled]) !== before) this._applyConfigChange();
  }

  _applyConfigChange() {
    this._clearRetry();
    this._teardown("config changed");
    this.attempts = 0;
    this.haltedUntil = 0;
    if (!this.cfg.enabled) { this._setState("disabled"); return; }
    this._setState("connecting");
    this.ensureConnected("config");
  }

  // ------------------------------------------------------------------ socket

  _open(reason) {
    if (this.ws) return;
    const gen = ++this.gen;
    this.lastOpenAt = this.stateSince = this.d.now();
    let ws;
    try { ws = new this.d.WebSocket(wsUrl(this.cfg.port)); } catch (e) { this._failed(gen, { code: "connect", message: String(e.message || e) }); return; }
    this.ws = ws;
    this.mode = null;
    this.lastRx = this.d.now();
    this._setState("connecting");
    this.connectTimer = this.d.setTimeout(() => {
      if (gen !== this.gen || this.state !== "connecting") return;
      this._failed(gen, { code: "connect", message: "connection timed out" });
    }, T.connectTimeoutMs);
    ws.onopen = () => {
      if (gen !== this.gen) { try { ws.close(); } catch { /* already gone */ } return; }
      this._clear("connectTimer");
      this._setState("handshaking");
      this.lastRx = this.d.now();
      this._sendHello(gen);
    };
    ws.onmessage = (e) => { if (gen === this.gen) { this.lastRx = this.d.now(); this._onData(gen, e.data); } };
    ws.onclose = (e) => { if (gen === this.gen) this._onClosed(gen, e); };
    ws.onerror = () => { /* onclose always follows; nothing useful in the event */ };
  }

  _sendHello(gen) {
    const b = this.d.build;
    if (typeof b !== "function") return this._sendHelloWith(gen, b);   // a plain string (tests): no waiting
    // The build id is computed from the shipped files (src/build_id.js); the hello waits for it, then goes out as before.
    Promise.resolve().then(b).catch(() => "").then((v) => { if (gen === this.gen && this.state === "handshaking") this._sendHelloWith(gen, v); });
  }

  _sendHelloWith(gen, build) {
    const caps = (() => { try { return this.d.listOps ? this.d.listOps() : []; } catch { return []; } })();
    const hello = buildHello({ token: this.cfg.token, ext: this.d.extVersion, build, id: this.cfg.installId, caps });
    if (!this._rawSend(JSON.stringify(hello))) return;
    this.helloTimer = this.d.setTimeout(() => { if (gen === this.gen && this.state === "handshaking") this._ready(1); }, T.helloWaitMs);
  }

  /** Close and forget the current socket without scheduling anything. */
  _teardown(reason) {
    this.gen++; // orphan the old socket's callbacks
    const ws = this.ws;
    this.ws = null;
    this.mode = null;
    for (const k of ["connectTimer", "helloTimer", "stableTimer"]) this._clear(k);
    this._stopPing();
    if (ws) { try { ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null; ws.close(1000, String(reason || "").slice(0, 100)); } catch { /* ignore */ } }
  }

  _failed(gen, err) {
    if (gen !== this.gen) return;
    this.lastError = err;
    this._teardown(err.message);
    this._scheduleRetry();
  }

  _onClosed(gen, e) {
    if (gen !== this.gen) return;
    this.sessionNonce = null; this._sessionKey = null;
    const wasReady = this.state === "connected";
    this.ws = null;
    this.mode = null;
    for (const k of ["connectTimer", "helloTimer", "stableTimer"]) this._clear(k);
    this._stopPing();
    if (HALTED.has(this.state)) { this._publish(); return; } // reject/replaced already decided what happens next
    if (wasReady && this.d.now() - this.connectedAt > T.stableAfterMs) this.attempts = 0;
    this.lastError = { code: "closed", message: `connection closed${e && e.code ? " (" + e.code + ")" : ""}` };
    this._scheduleRetry();
  }

  _scheduleRetry(fixedMs) {
    this._clearRetry();
    if (!this.cfg.enabled) { this._setState("disabled"); return; }
    const delay = fixedMs ?? backoffDelay(this.attempts, this.d.random);
    if (fixedMs === undefined) this.attempts++;
    this.nextRetryAt = this.d.now() + delay;
    this._setState("backoff");
    this.retryTimer = this.d.setTimeout(() => { this.retryTimer = null; this.ensureConnected("retry"); }, delay);
    this._persistRuntime();
  }

  _halt(state, err, retryMs) {
    this.lastError = err;
    this.haltedUntil = this.d.now() + retryMs;
    this._clearRetry();
    this._setState(state); // before teardown so _onClosed (if any) sees HALTED
    this._teardown(err.message);
    this._persistRuntime();
    this._publish();
    // Never give up: the refusal is retried after retryMs (a daemon restart changes what it accepts). The state stays
    // visible until the attempt is made.
    this.nextRetryAt = this.haltedUntil;
    this.retryTimer = this.d.setTimeout(() => { this.retryTimer = null; this.haltedUntil = 0; this.ensureConnected("retry"); }, retryMs);
  }

  _clear(k) { if (this[k] !== null) { (k === "pingTimer" ? this.d.clearInterval : this.d.clearTimeout)(this[k]); this[k] = null; } }
  _clearRetry() { this._clear("retryTimer"); this.nextRetryAt = 0; }

  // ------------------------------------------------------------------ inbound

  _onData(gen, data) {
    if (typeof data !== "string") return;
    let msg;
    try { msg = JSON.parse(data); } catch { return; }
    switch (classify(msg)) {
      case "welcome":
        this.daemon = { version: msg.daemon ?? null };
        this.sessionNonce = typeof msg.session_nonce === "string" ? msg.session_nonce.slice(0, 64) : null;
        this._sessionKey = null;
        this._ready(2);
        break;
      case "reject": this._onReject(msg); break;
      case "replaced": this._onReplaced(); break;
      case "ping": this._rawSend(JSON.stringify(msg.ping === true ? { pong: true } : { type: "pong", t: msg.t })); break;
      case "stop": this._stopAll({ source: "daemon", reason: msg.reason || "daemon stop" }); break;
      case "cancel": { const f = this.inflight.get(msg.id); if (f) f.ctl.abort(); break; }
      case "request":
        if (this.state === "handshaking") this._ready(1); // a daemon that talks first is a v1 daemon
        this._onRequest(msg);
        break;
      default: break;
    }
  }

  /**
   * The key this connection shares with the daemon: HMAC-SHA256(pairing code, "session1|<nonce>|<install id>"), the nonce
   * coming in the daemon's welcome. Nothing extra is sent for it. The wallet checks pay tokens (made under the same key by
   * the daemon) with it before it presses a pay control. null when unpaired, v1 daemon, or not connected.
   * @returns {Promise<Uint8Array|null>}
   */
  async sessionKey() {
    if (this.state !== "connected" || !this.sessionNonce || !this.cfg.token) return null;
    if (this._sessionKey) return this._sessionKey;
    const subtle = (this.d.subtle) || (globalThis.crypto && globalThis.crypto.subtle);
    if (!subtle) return null;
    const token = String(this.cfg.token).replace(/[\s-]+/g, "").toUpperCase();
    if (!token) return null;
    const enc = new TextEncoder();
    const k = await subtle.importKey("raw", enc.encode(token), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    const mac = await subtle.sign("HMAC", k, enc.encode(`session1|${this.sessionNonce}|${this.cfg.installId || ""}`));
    return (this._sessionKey = new Uint8Array(mac));
  }

  _onReject(msg) {
    const code = String(msg.code || "rejected");
    const message = msg.message ? String(msg.message) : code === "auth" ? "pairing code rejected" : `daemon rejected the connection (${code})`;
    if (code === "auth") this._halt("auth_failed", { code, message, hint: "paste the pairing code shown by nimbusd in the popup" }, T.authRetryMs);
    else if (code === "version" || code === "incompatible") this._halt("incompatible", { code, message }, T.incompatibleRetryMs);
    else { this.lastError = { code, message }; this._teardown(message); this._scheduleRetry(); }
  }

  _onReplaced() {
    const now = this.d.now();
    this.replacedAt = this.replacedAt.filter((t) => now - t < 120000).concat(now);
    const storm = this.replacedAt.length >= 3;
    this._halt("replaced", { code: "replaced", message: "another connection with this install id took over" },
      storm ? T.replacedStormRetryMs : T.replacedRetryMs);
  }

  /** Handshake settled: mode 2 on welcome, mode 1 when the daemon never greeted. */
  _ready(mode) {
    if (this.state === "connected" && this.mode === mode) return;
    const upgrade = this.state === "connected";
    this.mode = mode;
    this._clear("helloTimer");
    this._clear("connectTimer");
    this._setState("connected");
    if (!upgrade) {
      this.connectedAt = this.d.now();
      this.lastError = null;
      this._clear("stableTimer");
      this.stableTimer = this.d.setTimeout(() => { this.stableTimer = null; this.attempts = 0; this._persistRuntime(); }, T.stableAfterMs);
      this._startPing();
      this._persistRuntime();
      this.report().catch(() => {});
      this._flushLost();
      this._flushOutbox();
    }
  }

  // ------------------------------------------------------------------ requests

  async _onRequest(msg) {
    const req = normalizeRequest(msg);
    if (this.inflight.has(req.id)) return; // a replay of something already running
    if (req.op === "stop") {
      this._stopAll({ source: "daemon", reason: "stop op" });
      this._reply(req, { ok: true, result: { stopped: true } });
      return;
    }
    const ctl = new AbortController();
    let done = false;
    const entry = { ctl, req, v: req.v };
    const finish = (outcome) => {
      if (done) return;
      done = true;
      this._clear2(entry);
      this.inflight.delete(req.id);
      this._persistInflight();
      this._reply(req, outcome);
    };
    entry.finish = finish;
    this.inflight.set(req.id, entry);
    this._persistInflight();

    const ms = Math.min(T.maxOpTimeoutMs, Math.max(1000, req.v === 2 && Number(req.timeout) > 0 ? Number(req.timeout) : (this.d.opTimeout && Number(this.d.opTimeout(req.op))) || T.defaultOpTimeoutMs));
    entry.timer = this.d.setTimeout(() => {
      finish({ ok: false, error: { code: "timeout", message: `${req.op} did not finish in ${ms} ms`, retryable: true } });
      ctl.abort();
    }, ms);
    ctl.signal.addEventListener("abort", () => {
      if (!done) finish({ ok: false, error: { code: "stopped", message: "stopped by the user or the daemon" } });
    });

    try {
      if (!this.d.dispatch) throw Object.assign(new Error("no dispatcher wired into the bridge"), { code: "internal" });
      const out = await this.d.dispatch(req, { signal: ctl.signal, source: "bridge", v: req.v });
      finish(out);
    } catch (e) {
      finish({ ok: false, error: toError(e) });
    }
  }

  _clear2(entry) { if (entry.timer) { this.d.clearTimeout(entry.timer); entry.timer = null; } }

  _reply(req, outcome) {
    let s = serializeReply(req, outcome);
    if (this._canSend(true) && this._rawSend(s)) return;
    // Not deliverable now: keep it (a v1 daemon is still waiting on the id; a v2 daemon ignores a late id).
    if (s.length > LIMITS.maxQueuedReplyBytes) {
      s = serializeReply(req, { ok: false, error: { code: "internal", message: "connection lost before the result could be sent", retryable: true } });
    }
    this._enqueue({ k: "reply", id: req.id, s, at: this.d.now(), ttl: T.replyTtlMs });
  }

  /** User pressed Stop (any part calls the onStop hook) or the daemon asked: abort running ops. */
  _stopAll({ source, reason, tab }) {
    for (const e of [...this.inflight.values()]) e.ctl.abort();
    if (source === "daemon") {
      try { this.d.runHooks && this.d.runHooks("onStop", { source, reason }); } catch (e) { this.d.log && this.d.log("onStop hook failed", e); }
    }
  }

  /** The onStop hook: someone else (indicator button, popup) stopped Nimbus; tell the daemon and abort our ops. */
  notifyStop(ctx = {}) {
    if (ctx.source === "daemon") return;
    this._stopAll({ source: ctx.source || "user", reason: ctx.reason });
    this.emitEvent("stop", { reason: ctx.reason || "user", tab: ctx.tab ?? null, source: ctx.source || "user" }, { coalesce: "stop" });
  }

  // ------------------------------------------------------------------ outbound

  _canSend(allowHandshake = false) {
    return !!this.ws && this.ws.readyState === OPEN && (this.state === "connected" || (allowHandshake && this.state === "handshaking"));
  }

  _rawSend(s) {
    const ws = this.ws;
    if (!ws || ws.readyState !== OPEN) return false;
    try { ws.send(s); return true; } catch (e) {
      const gen = this.gen;
      this.d.log && this.d.log("send failed", e);
      this._failed(gen, { code: "send", message: "send failed: " + String(e.message || e) });
      return false;
    }
  }

  /** Unsolicited event to the daemon. Returns "sent" or "queued" (never throws, never drops silently). */
  emitEvent(name, data = {}, opts = {}) {
    const s = JSON.stringify({ type: "event", name, data });
    if (this._canSend() && this._rawSend(s)) return "sent";
    this._enqueue({ k: "event", key: opts.coalesce || null, s, at: this.d.now(), ttl: opts.ttl || T.eventTtlMs });
    return "queued";
  }

  /** Flat frame the daemon reads without an id (drawing follow: {draw_ev}). Dropped when not connected: it is only a nudge. */
  sendFlat(obj) {
    if (this._canSend()) return this._rawSend(JSON.stringify(obj));
    return false;
  }

  /** Flat v1 status frame the daemon uses to pick the active profile: { windows, focus }. */
  async report(extra = {}) {
    if (!this.d.getWindows) return;
    const w = await this.d.getWindows();
    if (extra.focus === true) this._lastFocus = true;
    if (this._canSend()) this._rawSend(JSON.stringify({ windows: w.windows, focus: !!(w.focus || extra.focus) }));
  }

  _enqueue(m) {
    const now = this.d.now();
    this.outbox = this.outbox.filter((x) => now - x.at < x.ttl);
    if (m.key) this.outbox = this.outbox.filter((x) => x.key !== m.key);
    this.outbox.push(m);
    const cap = (kind, max) => {
      const items = this.outbox.filter((x) => x.k === kind);
      for (const x of items.slice(0, Math.max(0, items.length - max))) { this.outbox.splice(this.outbox.indexOf(x), 1); this.dropped++; }
    };
    cap("reply", LIMITS.maxQueuedReplies);
    cap("event", LIMITS.maxQueuedEvents);
    this._persist(KEYS.outbox, this.outbox);
    this._publish();
  }

  _flushOutbox() {
    const now = this.d.now();
    const live = this.outbox.filter((x) => now - x.at < x.ttl);
    this.dropped += this.outbox.length - live.length;
    let i = 0;
    while (i < live.length && this._canSend(true) && this._rawSend(live[i].s)) i++;
    this.outbox = live.slice(i);
    this._persist(KEYS.outbox, this.outbox);
    this._publish();
  }

  /** Ops that were running when the previous worker died will never answer: say so, so the caller can retry. */
  _flushLost() {
    const lost = this.lostIds;
    this.lostIds = [];
    for (const l of lost) {
      this._reply({ id: l.id, v: l.v === 2 ? 2 : 1 }, {
        ok: false, error: { code: "internal", message: "the extension restarted before this op finished", retryable: true },
      });
    }
  }

  // ------------------------------------------------------------------ keepalive

  _startPing() {
    this._stopPing();
    this.pingTimer = this.d.setInterval(() => this._tick(), T.pingEveryMs);
  }
  _stopPing() { this._clear("pingTimer"); }

  _tick() {
    if (!this._checkLiveness()) return;
    this._rawSend(JSON.stringify(this.mode === 2 ? { type: "ping", t: this.d.now() } : { pong: true }));
  }

  /** Returns false if it tore the socket down. Catches every way a socket can be dead without telling us: v2 daemons ping us
   *  every 20 s (silence = dead link), a socket that is no longer OPEN, and one stuck connecting / handshaking because the
   *  timers that guard those died with a suspended worker. */
  _checkLiveness() {
    if (!this.ws) return true;
    const now = this.d.now();
    if (this.state === "connected" && this.mode === 2 && now - this.lastRx > T.deadAfterMs) {
      this._failed(this.gen, { code: "dead", message: "no data from the daemon for 45 s" });
      return false;
    }
    const rs = this.ws.readyState;
    if (rs !== undefined && rs > OPEN && !HALTED.has(this.state)) { // CLOSING / CLOSED but onclose never reached us
      this._failed(this.gen, { code: "dead", message: "socket no longer open" });
      return false;
    }
    if ((this.state === "connecting" || this.state === "handshaking") && this.stateSince && now - this.stateSince > T.stuckHandshakeMs) {
      this._failed(this.gen, { code: "connect", message: "connection attempt stuck" });
      return false;
    }
    return true;
  }

  // ------------------------------------------------------------------ status

  _setState(s) {
    if (this.state === s) { return; }
    this.state = s;
    this.stateSince = this.d.now();
    this._publish();
  }

  getStatus() {
    return {
      state: this.state,
      protocol: this.state === "connected" ? this.mode : null,
      port: this.cfg.port,
      enabled: this.cfg.enabled,
      paired: !!this.cfg.token,
      installId: this.cfg.installId,
      attempts: this.attempts,
      nextRetryAt: this.state === "backoff" || HALTED.has(this.state) ? (this.nextRetryAt || this.haltedUntil || null) : null,
      lastError: this.lastError,
      daemon: this.daemon,
      connectedAt: this.state === "connected" ? this.connectedAt : null,
      lastRx: this.lastRx || null,
      queued: this.outbox.length,
      dropped: this.dropped,
      inflight: this.inflight.size,
      updatedAt: this.d.now(),
    };
  }

  _publish() {
    const st = this.getStatus();
    this._persist(KEYS.status, st, "session");
    try { this.d.onStatus && this.d.onStatus(st); } catch { /* a popup that is gone is fine */ }
  }

  // ------------------------------------------------------------------ persistence (serialized, never throws)

  _persist(key, value, area = "session") {
    const a = area === "local" ? this.d.local : this.d.session;
    this._writes = this._writes.then(() => a.set({ [key]: value })).catch((e) => { this.d.log && this.d.log("persist failed", key, e); });
  }
  _persistRuntime() {
    this._persist(KEYS.runtime, { attempts: this.attempts, nextRetryAt: this.nextRetryAt, lastError: this.lastError, lastConnectedAt: this.connectedAt || null }, "local");
  }
  _persistInflight() {
    const o = {};
    for (const [id, e] of this.inflight) o[String(id)] = { id, v: e.v };
    this._persist(KEYS.inflight, o);
  }

  /** Resolves when queued writes have landed (tests, and a clean shutdown). */
  async flush() { await this._writes; }
}
