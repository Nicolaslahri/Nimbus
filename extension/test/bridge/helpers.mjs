// Fakes for the bridge tests: manual clock, fake WebSocket, fake storage areas.
import { BridgeClient } from "../../src/bridge/client.js";
import { KEYS } from "../../src/bridge/config.js";

export class Clock {
  constructor() { this.t = 1_000_000; this.timers = []; this.id = 1; }
  now = () => this.t;
  setTimeout = (f, ms) => { const id = this.id++; this.timers.push({ id, at: this.t + ms, f }); return id; };
  clearTimeout = (id) => { this.timers = this.timers.filter((x) => x.id !== id); };
  setInterval = (f, ms) => { const id = this.id++; this.timers.push({ id, at: this.t + ms, f, every: ms }); return id; };
  clearInterval = (id) => this.clearTimeout(id);
  pending() { return this.timers.length; }
  async advance(ms) {
    const end = this.t + ms;
    for (;;) {
      await settle();
      const due = this.timers.filter((x) => x.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      this.t = Math.max(this.t, due.at);
      if (due.every) due.at += due.every; else this.timers = this.timers.filter((x) => x !== due);
      due.f();
    }
    this.t = end;
    await settle();
  }
}

export async function settle() { for (let i = 0; i < 10; i++) await new Promise((r) => setImmediate(r)); }

export function makeWS() {
  const instances = [];
  class FakeWS {
    static CONNECTING = 0; static OPEN = 1; static CLOSED = 3;
    constructor(url) {
      this.url = url; this.readyState = 0; this.sent = []; this.closed = null; this.failSend = false;
      instances.push(this);
    }
    send(s) {
      if (this.failSend) throw new Error("InvalidStateError");
      if (this.readyState !== 1) throw new Error("not open");
      this.sent.push(JSON.parse(s));
    }
    close(code, reason) { if (this.readyState === 3) return; this.readyState = 3; this.closed = { code, reason }; }
    // test side
    open() { this.readyState = 1; this.onopen && this.onopen({}); }
    recv(obj) { this.onmessage && this.onmessage({ data: typeof obj === "string" ? obj : JSON.stringify(obj) }); }
    drop(code = 1006) { this.readyState = 3; this.onclose && this.onclose({ code }); }
    types() { return this.sent.map((m) => m.type || (m.pong ? "pong" : m.windows !== undefined ? "report" : m.id !== undefined ? "reply" : "?")); }
  }
  return { FakeWS, instances };
}

export function makeArea(init = {}) {
  const data = { ...init };
  return {
    data,
    async get(k) {
      if (k === null || k === undefined) return { ...data };
      const keys = Array.isArray(k) ? k : [k];
      const o = {}; for (const x of keys) if (x in data) o[x] = JSON.parse(JSON.stringify(data[x]));
      return o;
    },
    async set(o) { for (const [k, v] of Object.entries(o)) data[k] = JSON.parse(JSON.stringify(v)); },
    async remove(k) { for (const x of [].concat(k)) delete data[x]; },
  };
}

/** A client wired to fakes. opts: { local, session, dispatch, config } */
export function rig(opts = {}) {
  const clock = opts.clock || new Clock();
  const { FakeWS, instances } = makeWS();
  const local = opts.local || makeArea(opts.config ? { [KEYS.config]: opts.config } : {});
  const session = opts.session || makeArea();
  const hooks = [];
  const statuses = [];
  const client = new BridgeClient({
    WebSocket: FakeWS, local, session,
    now: clock.now, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval, clearInterval: clock.clearInterval,
    random: opts.random || (() => 1), // jitter 1.0 => full delay, deterministic
    getRandomValues: (b) => { for (let i = 0; i < b.length; i++) b[i] = (i * 37 + 11) & 255; },
    extVersion: "9.9.9", build: opts.build === undefined ? "9.9.9+abc123def456" : opts.build,
    listOps: () => ["state", "click"],
    dispatch: opts.dispatch === undefined ? async (req) => ({ ok: true, result: { echoed: req.op, args: req.args } }) : opts.dispatch,
    runHooks: (kind, ctx) => hooks.push([kind, ctx]),
    getWindows: async () => ({ windows: 2, focus: true }),
    onStatus: (s) => statuses.push(s),
    log: () => {},
  });
  return { client, clock, instances, local, session, hooks, statuses, last: () => instances[instances.length - 1] };
}

/** Start the client and complete a v2 handshake. */
export async function connectV2(r) {
  await r.client.start();
  const ws = r.last();
  ws.open();
  ws.recv({ type: "welcome", v: 2, daemon: "1.2.3", server_nonce: "n", replaced: false });
  await settle();
  return ws;
}
