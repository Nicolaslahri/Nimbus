import test from "node:test";
import assert from "node:assert/strict";
import { backoffDelay } from "../../src/bridge/backoff.js";
import { normalizeRequest, buildReply, serializeReply, classify, buildHello } from "../../src/bridge/protocol.js";
import { sanitizeConfig, normalizePort, wsUrl, KEYS, T } from "../../src/bridge/config.js";
import { rig, connectV2, settle, makeArea } from "./helpers.mjs";

// ---------------------------------------------------------------- pure helpers

test("backoff grows 1 s -> 10 s, caps there for ever, jitter stays within 50-100%", () => {
  assert.equal(backoffDelay(0, () => 1), 1000);
  assert.equal(backoffDelay(3, () => 1), 8000);
  assert.equal(backoffDelay(4, () => 1), 10000);
  assert.equal(backoffDelay(20, () => 1), 10000);
  assert.equal(backoffDelay(20, () => 0), 5000);
  for (let a = 0; a < 40; a++) {
    const d = backoffDelay(a);
    assert.ok(d >= 500 && d <= 10000);
  }
});

test("config: port validation and sanitising", () => {
  assert.equal(normalizePort("8777"), 8777);
  assert.equal(normalizePort(80), null);
  assert.equal(normalizePort("abc"), null);
  assert.equal(wsUrl(9000), "ws://127.0.0.1:9000/hands");
  assert.equal(wsUrl("junk"), "ws://127.0.0.1:8777/hands");
  const c = sanitizeConfig({ port: 1, token: "  abc ", installId: "zz", enabled: false });
  assert.deepEqual(c, { port: 8777, token: "abc", installId: "", enabled: false });
});

test("protocol: classify and v1/v2 normalisation", () => {
  assert.equal(classify({ type: "welcome" }), "welcome");
  assert.equal(classify({ ping: true }), "ping");
  assert.equal(classify({ id: 1, op: "state" }), "request");
  assert.equal(classify([]), "junk");
  assert.deepEqual(normalizeRequest({ id: 3, op: "click", n: 5, tab: 9 }), { id: 3, v: 1, op: "click", args: { n: 5, tab: 9 } });
  assert.deepEqual(normalizeRequest({ id: 4, v: 2, op: "click", args: { n: 5 }, tab: 9, snap: "s1", timeout: 500 }),
    { id: 4, v: 2, op: "click", args: { n: 5 }, tab: 9, snap: "s1", timeout: 500 });
});

test("protocol: reply shapes", () => {
  assert.deepEqual(buildReply({ id: 1, v: 1 }, { ok: true, result: { a: 1 } }), { id: 1, ok: true, data: { a: 1 } });
  assert.deepEqual(buildReply({ id: 1, v: 1 }, { ok: false, error: { code: "no_tab", message: "no tab" } }), { id: 1, ok: false, error: "no tab", code: "no_tab" });
  assert.deepEqual(buildReply({ id: 2, v: 2 }, { a: 1 }), { id: 2, ok: true, result: { a: 1 } });
  assert.deepEqual(buildReply({ id: 2, v: 2 }, { ok: false, error: { code: "stale_ref", message: "m", hint: "h", retryable: true } }),
    { id: 2, ok: false, error: { code: "stale_ref", message: "m", hint: "h", retryable: true } });
});

test("protocol: oversize and unserializable results become explicit errors", () => {
  const big = serializeReply({ id: 1, v: 2 }, { ok: true, result: { t: "x".repeat(9 * 1024 * 1024) } });
  const p = JSON.parse(big);
  assert.equal(p.ok, false);
  assert.match(p.error.message, /too large/);
  const cyc = {}; cyc.self = cyc;
  assert.equal(JSON.parse(serializeReply({ id: 1, v: 2 }, { ok: true, result: cyc })).error.code, "internal");
});

test("hello carries token, id, caps, versions", () => {
  const h = buildHello({ token: "t", ext: "1.0", id: "abc", caps: ["state"] });
  assert.equal(h.type, "hello"); assert.equal(h.v, 2); assert.equal(h.token, "t"); assert.equal(h.min_daemon, 1);
});

test("hello without a build reports an empty string, never undefined", () => {
  assert.equal(buildHello({ token: "t", ext: "1.0", id: "abc", caps: [] }).build, "");
  assert.equal(buildHello({ token: "t", ext: "1.0", id: "abc", caps: [], build: "1.0+ff" }).build, "1.0+ff");
});

test("the bridge computes its build id (a function) and the hello waits for it; no src/build.js write target", async () => {
  const { readFileSync, existsSync } = await import("node:fs");
  assert.match(readFileSync(new URL("../../src/bridge/index.js", import.meta.url), "utf8"), /from "\.\.\/build_id\.js"/);
  assert.equal(existsSync(new URL("../../src/build.js", import.meta.url)), false);
});

test("a function build is awaited before the hello goes out", async () => {
  const r = rig({ config: { port: 9100, token: "T", enabled: true }, build: async () => "1.0+aaaaaaaaaaaa" });
  await r.client.start();
  const ws = r.last();
  ws.open();
  await settle();
  assert.equal(ws.sent[0].type, "hello");
  assert.equal(ws.sent[0].build, "1.0+aaaaaaaaaaaa");
});

test("a build that throws is reported as empty, the hello still goes out", async () => {
  const r = rig({ config: { port: 9100, token: "T", enabled: true }, build: () => { throw new Error("x"); } });
  await r.client.start();
  const ws = r.last();
  ws.open();
  await settle();
  assert.equal(ws.sent[0].build, "");
});

// ---------------------------------------------------------------- handshake

test("v2: hello sent on open, welcome makes it connected, popup status has no token", async () => {
  const r = rig({ config: { port: 9100, token: "SECRET", enabled: true } });
  await r.client.start();
  const ws = r.last();
  assert.equal(ws.url, "ws://127.0.0.1:9100/hands");
  ws.open();
  const hello = ws.sent[0];
  assert.equal(hello.type, "hello"); assert.equal(hello.token, "SECRET"); assert.equal(hello.ext, "9.9.9");
  assert.deepEqual(hello.caps, ["state", "click"]);
  assert.equal(hello.build, "9.9.9+abc123def456");   // the build baked at load; the daemon reloads the extension when it differs from disk
  assert.match(hello.id, /^[0-9a-f]{32}$/);
  assert.equal(r.client.getStatus().state, "handshaking");
  ws.recv({ type: "welcome", v: 2, daemon: "2.0" });
  await settle();
  const st = r.client.getStatus();
  assert.equal(st.state, "connected"); assert.equal(st.protocol, 2); assert.equal(st.daemon.version, "2.0");
  assert.equal(st.paired, true);
  await r.client.flush();
  assert.ok(!JSON.stringify(r.session.data).includes("SECRET"), "token must not leak into session status");
  assert.ok(ws.sent.some((m) => m.windows === 2 && m.focus === true), "profile report sent");
});

test("install id is generated once and persisted", async () => {
  const r = rig();
  await r.client.start();
  const id = r.local.data[KEYS.config].installId;
  assert.match(id, /^[0-9a-f]{32}$/);
  const r2 = rig({ local: r.local });
  await r2.client.start();
  assert.equal(r2.client.cfg.installId, id);
});

test("v1 daemon: no welcome within 3 s means v1 mode, requests answered with data/error string", async () => {
  const r = rig();
  await r.client.start();
  const ws = r.last(); ws.open();
  await r.clock.advance(T.helloWaitMs + 1);
  assert.equal(r.client.getStatus().protocol, 1);
  ws.recv({ id: 7, op: "click", n: 3 });
  await settle();
  const rep = ws.sent.find((m) => m.id === 7);
  assert.deepEqual(rep, { id: 7, ok: true, data: { echoed: "click", args: { n: 3 } } });
});

test("v1 daemon that sends a request first skips the hello wait", async () => {
  const r = rig();
  await r.client.start();
  const ws = r.last(); ws.open();
  ws.recv({ id: 1, op: "state" });
  await settle();
  assert.equal(r.client.getStatus().protocol, 1);
  assert.equal(ws.sent.find((m) => m.id === 1).ok, true);
});

test("v1 error replies carry a string error", async () => {
  const r = rig({ dispatch: async () => { throw Object.assign(new Error("no tab here"), { code: "no_tab" }); } });
  await r.client.start();
  const ws = r.last(); ws.open(); ws.recv({ id: 2, op: "state" });
  await settle();
  const rep = ws.sent.find((m) => m.id === 2);
  assert.equal(rep.ok, false); assert.equal(rep.error, "no tab here"); assert.equal(rep.code, "no_tab");
});

test("v2 requests: envelope passed through, result wrapped, thrown NimbusError mapped", async () => {
  let seen;
  const r = rig({ dispatch: async (req) => { seen = req; if (req.op === "boom") throw Object.assign(new Error("gone"), { code: "frame_gone", hint: "reload", retryable: true }); return { ok: true, result: { n: 1 } }; } });
  const ws = await connectV2(r);
  ws.recv({ id: 10, v: 2, op: "state", args: { max: 5 }, tab: 4, frame: 0, snap: "s9", timeout: 5000 });
  ws.recv({ id: 11, v: 2, op: "boom", args: {} });
  await settle();
  assert.deepEqual(seen.args, {}); // last call was boom
  assert.deepEqual(ws.sent.find((m) => m.id === 10), { id: 10, ok: true, result: { n: 1 } });
  assert.deepEqual(ws.sent.find((m) => m.id === 11), { id: 11, ok: false, error: { code: "frame_gone", message: "gone", hint: "reload", retryable: true } });
});

test("op timeout gives a timeout error and the late result is ignored", async () => {
  let release;
  const r = rig({ dispatch: () => new Promise((res) => { release = res; }) });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "wait_for", args: {}, timeout: 2000 });
  await settle();
  await r.clock.advance(2001);
  const rep = ws.sent.filter((m) => m.id === 1);
  assert.equal(rep.length, 1); assert.equal(rep[0].error.code, "timeout"); assert.equal(rep[0].error.retryable, true);
  release({ ok: true, result: {} }); await settle();
  assert.equal(ws.sent.filter((m) => m.id === 1).length, 1);
});

test("no dispatcher: explicit internal error, not silence", async () => {
  const r = rig({ dispatch: null });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "state", args: {} }); await settle();
  assert.equal(ws.sent.find((m) => m.id === 1).error.code, "internal");
});

test("duplicate request id while running is ignored", async () => {
  let calls = 0;
  const r = rig({ dispatch: async () => { calls++; await new Promise((x) => setTimeout(x, 5)); return {}; } });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "a", args: {} }); ws.recv({ id: 1, v: 2, op: "a", args: {} });
  await new Promise((x) => setTimeout(x, 30)); await settle();
  assert.equal(calls, 1);
});

// ---------------------------------------------------------------- reconnect

test("close -> backoff retry with growing delay; success resets attempts after stability", async () => {
  const r = rig();
  await connectV2(r);
  r.last().drop();
  assert.equal(r.client.getStatus().state, "backoff");
  assert.equal(r.instances.length, 1);
  await r.clock.advance(999); assert.equal(r.instances.length, 1);
  await r.clock.advance(2); assert.equal(r.instances.length, 2);
  r.last().drop(); // second failure: 2000 ms
  await r.clock.advance(1999); assert.equal(r.instances.length, 2);
  await r.clock.advance(2); assert.equal(r.instances.length, 3);
  const ws = r.last(); ws.open(); ws.recv({ type: "welcome", v: 2 }); await settle();
  assert.ok(r.client.attempts > 0);
  await r.clock.advance(T.stableAfterMs + 1);
  assert.equal(r.client.attempts, 0);
});

test("single owner: repeated triggers never open a second socket", async () => {
  const r = rig();
  await r.client.start();
  for (const why of ["startup", "alarm", "manual", "alarm", "retry", "config"]) r.client.ensureConnected(why);
  assert.equal(r.instances.length, 1);
  r.last().open();
  for (let i = 0; i < 5; i++) r.client.ensureConnected("alarm");
  assert.equal(r.instances.length, 1);
});

test("alarm during a live backoff timer does not connect early; alarm after a lost timer does", async () => {
  const r = rig();
  await connectV2(r);
  r.last().drop();
  r.client.ensureConnected("alarm");
  assert.equal(r.instances.length, 1, "timer still pending");
  r.clock.timers = []; // simulate the worker having been killed: timers are gone
  r.client.retryTimer = null;
  r.client.ensureConnected("alarm");
  assert.equal(r.instances.length, 2);
});

test("events of a replaced (stale) socket are ignored", async () => {
  const r = rig();
  await r.client.start();
  const old = r.last();
  r.client.disconnect(); r.client.ensureConnected("manual");
  const fresh = r.last();
  assert.notEqual(old, fresh);
  fresh.open(); fresh.recv({ type: "welcome", v: 2 }); await settle();
  old.drop(); old.recv({ type: "reject", code: "auth" }); await settle();
  assert.equal(r.client.getStatus().state, "connected");
});

test("connect timeout in CONNECTING retries", async () => {
  const r = rig();
  await r.client.start();
  await r.clock.advance(T.connectTimeoutMs + 1);
  assert.equal(r.client.getStatus().state, "backoff");
  assert.equal(r.client.getStatus().lastError.code, "connect");
  await r.clock.advance(1100);
  assert.equal(r.instances.length, 2);
});

test("constructor throwing is a retry, not a crash", async () => {
  const r = rig();
  r.client.d.WebSocket = function () { throw new Error("blocked"); };
  await r.client.start();
  assert.equal(r.client.getStatus().state, "backoff");
});

// ---------------------------------------------------------------- reject / replaced

test("auth reject: shown as auth_failed, an alarm inside the 10 s wait does not retry, a new token or manual connect does at once", async () => {
  const r = rig({ config: { token: "bad" } });
  await r.client.start();
  const ws = r.last(); ws.open(); ws.recv({ type: "reject", code: "auth" }); await settle();
  assert.equal(r.client.getStatus().state, "auth_failed");
  assert.match(r.client.getStatus().lastError.hint, /pairing code/);
  await r.clock.advance(T.authRetryMs - 1000); r.client.ensureConnected("alarm");
  assert.equal(r.instances.length, 1);
  await r.client.setConfig({ token: "good" });
  assert.equal(r.instances.length, 2);
  assert.equal(r.last().url, "ws://127.0.0.1:8777/hands");
  r.last().open(); assert.equal(r.last().sent[0].token, "good");
  r.last().recv({ type: "reject", code: "auth" }); await settle();
  r.client.ensureConnected("manual");
  assert.equal(r.instances.length, 3);
});

test("auth_failed never gives up: it retries by itself every 10 s, hour after hour", async () => {
  const r = rig();
  await r.client.start();
  for (let i = 1; i <= 30; i++) {
    const ws = r.last(); ws.open(); ws.recv({ type: "reject", code: "auth" }); await settle();
    assert.equal(r.client.getStatus().state, "auth_failed");
    await r.clock.advance(T.authRetryMs + 1);
    assert.equal(r.instances.length, i + 1, "retry " + i);
  }
  // and it connects as soon as the daemon accepts the code again (a daemon restart changed what it accepts)
  const ws = r.last(); ws.open(); ws.recv({ type: "welcome", v: 2 }); await settle();
  assert.equal(r.client.getStatus().state, "connected");
});

test("incompatible daemon is retried too (the daemon may have been updated)", async () => {
  const r = rig();
  await r.client.start();
  const ws = r.last(); ws.open(); ws.recv({ type: "reject", code: "version" }); await settle();
  assert.equal(r.client.getStatus().state, "incompatible");
  await r.clock.advance(T.incompatibleRetryMs + 1);
  assert.equal(r.instances.length, 2);
});

test("incompatible daemon version halts", async () => {
  const r = rig();
  await r.client.start();
  const ws = r.last(); ws.open(); ws.recv({ type: "reject", code: "version", message: "daemon too old" }); await settle();
  assert.equal(r.client.getStatus().state, "incompatible");
});

test("unknown reject code backs off normally", async () => {
  const r = rig();
  await r.client.start();
  const ws = r.last(); ws.open(); ws.recv({ type: "reject", code: "busy" }); await settle();
  assert.equal(r.client.getStatus().state, "backoff");
});

test("replaced: wait 5 s then reconnect; a storm of three slows to 10 s but never stops", async () => {
  const r = rig();
  let ws = await connectV2(r);
  ws.recv({ type: "replaced" }); await settle();
  assert.equal(r.client.getStatus().state, "replaced");
  assert.equal(ws.closed.code, 1000);
  await r.clock.advance(T.replacedRetryMs + 1);
  assert.equal(r.instances.length, 2);
  for (let i = 0; i < 2; i++) { ws = r.last(); ws.open(); ws.recv({ type: "welcome", v: 2 }); await settle(); ws.recv({ type: "replaced" }); await settle(); await r.clock.advance(T.replacedRetryMs + 1); }
  const n = r.instances.length;
  assert.equal(r.client.getStatus().state, "replaced");
  await r.clock.advance(T.replacedStormRetryMs + 1);
  assert.equal(r.instances.length, n + 1, "storm: still retried, at the slow rate");
});

// ---------------------------------------------------------------- keepalive

test("pings every 20 s in v2 and answers daemon pings", async () => {
  const r = rig();
  const ws = await connectV2(r);
  await r.clock.advance(20001);
  assert.equal(ws.sent.filter((m) => m.type === "ping").length, 1);
  ws.recv({ type: "ping", t: 5 }); ws.recv({ ping: true });
  assert.ok(ws.sent.some((m) => m.type === "pong" && m.t === 5));
  assert.ok(ws.sent.some((m) => m.pong === true));
});

test("45 s of silence on v2 kills the socket and reconnects", async () => {
  const r = rig();
  const ws = await connectV2(r);
  await r.clock.advance(44000);
  ws.recv({ type: "pong" }); // activity resets the clock
  await r.clock.advance(44000);
  assert.equal(r.instances.length, 1);
  await r.clock.advance(12000); // next 20 s tick sees 49+ s of silence
  assert.equal(r.client.getStatus().state, "backoff");
  await r.clock.advance(1000);
  assert.equal(r.instances.length, 2);
});

test("v1 mode never declares silence dead", async () => {
  const r = rig();
  await r.client.start(); const ws = r.last(); ws.open();
  await r.clock.advance(T.helloWaitMs + 1);
  await r.clock.advance(120000);
  assert.equal(r.client.getStatus().state, "connected");
  assert.ok(ws.sent.some((m) => m.pong === true), "v1 keepalive frame");
});

test("alarm wake with a socket that died silently reconnects", async () => {
  const r = rig();
  const ws = await connectV2(r);
  r.clock.t += 50000; // worker was suspended; no timers ran
  r.client.ensureConnected("alarm");
  assert.equal(r.client.getStatus().state, "backoff");
  assert.equal(ws.closed.code, 1000);
});

// ---------------------------------------------------------------- send failures and queues

test("reply produced while disconnected is queued, persisted, and flushed after reconnect", async () => {
  let release;
  const r = rig({ dispatch: () => new Promise((res) => { release = res; }) });
  const ws = await connectV2(r);
  ws.recv({ id: 5, v: 2, op: "state", args: {} }); await settle();
  ws.drop();
  release({ ok: true, result: { late: true } }); await settle();
  assert.equal(r.client.getStatus().queued, 1);
  await r.client.flush();
  assert.equal(r.session.data[KEYS.outbox].length, 1);
  await r.clock.advance(1100);
  const ws2 = r.last(); ws2.open(); ws2.recv({ type: "welcome", v: 2 }); await settle();
  assert.deepEqual(ws2.sent.find((m) => m.id === 5), { id: 5, ok: true, result: { late: true } });
  assert.equal(r.client.getStatus().queued, 0);
});

test("queued replies expire after their TTL", async () => {
  let release;
  const r = rig({ dispatch: () => new Promise((res) => { release = res; }) });
  const ws = await connectV2(r);
  ws.recv({ id: 5, v: 2, op: "state", args: {} }); await settle();
  ws.drop(); release({}); await settle();
  r.clock.t += T.replyTtlMs + 1000;
  r.client.ensureConnected("manual");
  const ws2 = r.last(); ws2.open(); ws2.recv({ type: "welcome", v: 2 }); await settle();
  assert.ok(!ws2.sent.some((m) => m.id === 5));
  assert.ok(r.client.getStatus().dropped >= 1, "expiry is counted, not silent");
});

test("ws.send throwing queues the message and triggers a reconnect", async () => {
  const r = rig();
  const ws = await connectV2(r);
  ws.failSend = true;
  assert.equal(r.client.emitEvent("tab", { id: 1 }), "queued");
  assert.equal(r.client.getStatus().state, "backoff");
  assert.equal(r.client.getStatus().queued, 1);
  await r.clock.advance(1100);
  const ws2 = r.last(); ws2.open(); ws2.recv({ type: "welcome", v: 2 }); await settle();
  assert.ok(ws2.sent.some((m) => m.type === "event" && m.name === "tab"));
});

test("events: sent when connected, coalesced when queued, capped", async () => {
  const r = rig();
  await r.client.start();
  assert.equal(r.client.emitEvent("stop", { n: 1 }, { coalesce: "stop" }), "queued");
  assert.equal(r.client.emitEvent("stop", { n: 2 }, { coalesce: "stop" }), "queued");
  assert.equal(r.client.getStatus().queued, 1);
  for (let i = 0; i < 300; i++) r.client.emitEvent("tab", { i });
  assert.equal(r.client.outbox.filter((m) => m.k === "event").length, 200);
  assert.ok(r.client.getStatus().dropped > 0);
  const ws = r.last(); ws.open(); ws.recv({ type: "welcome", v: 2 }); await settle();
  const ev = ws.sent.filter((m) => m.type === "event");
  assert.equal(ev.length, 200);
  assert.equal(r.client.emitEvent("nav", { url: "x" }), "sent");
});

test("oversize result is replaced by an explicit error frame", async () => {
  const r = rig({ dispatch: async () => ({ ok: true, result: { t: "x".repeat(9 * 1024 * 1024) } }) });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "read_site", args: {} }); await settle();
  const rep = ws.sent.find((m) => m.id === 1);
  assert.equal(rep.ok, false); assert.match(rep.error.message, /too large/);
});

// ---------------------------------------------------------------- worker death

test("worker death: running ops are reported lost after the next welcome; outbox survives", async () => {
  const r1 = rig({ dispatch: () => new Promise(() => {}) });
  const ws1 = await connectV2(r1);
  ws1.recv({ id: 21, v: 2, op: "state", args: {} });
  ws1.recv({ id: 22, op: "click" });
  await settle(); await r1.client.flush();
  r1.client.emitEvent("tab", { x: 1 }); // queued? connected so sent; make one queued:
  ws1.drop(); r1.client.emitEvent("download", { id: 9 }); await r1.client.flush();
  // new worker instance, same storage
  const r2 = rig({ local: r1.local, session: r1.session });
  await r2.client.start();
  const ws2 = r2.last(); ws2.open(); ws2.recv({ type: "welcome", v: 2 }); await settle();
  const lost21 = ws2.sent.find((m) => m.id === 21);
  assert.equal(lost21.ok, false); assert.equal(lost21.error.code, "internal"); assert.equal(lost21.error.retryable, true);
  const lost22 = ws2.sent.find((m) => m.id === 22);
  assert.equal(lost22.ok, false); assert.equal(typeof lost22.error, "string");
  assert.ok(ws2.sent.some((m) => m.type === "event" && m.name === "download"));
  await r2.client.flush();
  assert.deepEqual(r2.session.data[KEYS.inflight], {});
});

test("cold start with stored config connects immediately", async () => {
  const r = rig({ config: { port: 9333, token: "t", installId: "a".repeat(32), enabled: true } });
  await r.client.start();
  assert.equal(r.instances.length, 1);
  assert.equal(r.last().url, "ws://127.0.0.1:9333/hands");
});

// ---------------------------------------------------------------- stop

test("daemon stop aborts running ops with 'stopped' and runs onStop hooks", async () => {
  const r = rig({ dispatch: (req, ctx) => new Promise((res, rej) => ctx.signal.addEventListener("abort", () => rej(new Error("aborted")))) });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "wait_for", args: {} }); await settle();
  ws.recv({ type: "stop", reason: "user said stop" }); await settle();
  assert.equal(ws.sent.find((m) => m.id === 1).error.code, "stopped");
  assert.deepEqual(r.hooks[0], ["onStop", { source: "daemon", reason: "user said stop" }]);
  assert.ok(!ws.sent.some((m) => m.type === "event" && m.name === "stop"), "no echo");
});

test("local stop (indicator/popup) aborts ops and tells the daemon, queued when offline", async () => {
  const r = rig({ dispatch: (req, ctx) => new Promise((res, rej) => ctx.signal.addEventListener("abort", () => rej(new Error("aborted")))) });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "wait_for", args: {} }); await settle();
  r.client.notifyStop({ source: "indicator", reason: "button", tab: 7 }); await settle();
  assert.equal(ws.sent.find((m) => m.id === 1).error.code, "stopped");
  const ev = ws.sent.find((m) => m.type === "event" && m.name === "stop");
  assert.deepEqual(ev.data, { reason: "button", tab: 7, source: "indicator" });
  ws.drop();
  assert.equal(r.client.emitEvent("stop", {}, { coalesce: "stop" }), "queued");
  r.client.notifyStop({ source: "daemon" });
  assert.equal(r.client.getStatus().queued, 1, "daemon-sourced stop is not echoed");
});

test("daemon cancel aborts just that request", async () => {
  const r = rig({ dispatch: (req, ctx) => new Promise((res, rej) => ctx.signal.addEventListener("abort", () => rej(new Error("x")))) });
  const ws = await connectV2(r);
  ws.recv({ id: 1, v: 2, op: "a", args: {} }); ws.recv({ id: 2, v: 2, op: "b", args: {} }); await settle();
  ws.recv({ type: "cancel", id: 1 }); await settle();
  assert.equal(ws.sent.find((m) => m.id === 1).error.code, "stopped");
  assert.ok(!ws.sent.some((m) => m.id === 2));
  assert.equal(r.client.getStatus().inflight, 1);
});

test("op 'stop' is handled by the bridge itself and answered", async () => {
  const r = rig({ dispatch: async () => { throw new Error("must not be routed"); } });
  const ws = await connectV2(r);
  ws.recv({ id: 3, v: 2, op: "stop", args: {} }); await settle();
  assert.deepEqual(ws.sent.find((m) => m.id === 3), { id: 3, ok: true, result: { stopped: true } });
});

// ---------------------------------------------------------------- config

test("changing the port reconnects to the new port; bad port is refused", async () => {
  const r = rig();
  await connectV2(r);
  await assert.rejects(() => r.client.setConfig({ port: 22 }), /1024-65535/);
  await r.client.setConfig({ port: 9200 });
  assert.equal(r.last().url, "ws://127.0.0.1:9200/hands");
  assert.equal(r.instances.length, 2);
});

test("disabling stops the connection; alarm does not bring it back; enabling does", async () => {
  const r = rig();
  const ws = await connectV2(r);
  await r.client.setConfig({ enabled: false });
  assert.equal(r.client.getStatus().state, "disabled");
  assert.equal(ws.closed.code, 1000);
  r.client.ensureConnected("alarm"); r.client.ensureConnected("startup");
  assert.equal(r.instances.length, 1);
  await r.client.setConfig({ enabled: true });
  assert.equal(r.instances.length, 2);
});

test("popup writing the config key directly is picked up by reloadConfig", async () => {
  const r = rig();
  await connectV2(r);
  const id = r.local.data[KEYS.config].installId;
  r.local.data[KEYS.config] = { port: 9400, token: "new", installId: "", enabled: true };
  await r.client.reloadConfig();
  assert.equal(r.last().url, "ws://127.0.0.1:9400/hands");
  assert.equal(r.client.cfg.installId, id, "install id is kept");
  await r.client.reloadConfig(); // no change: no reconnect
  assert.equal(r.instances.length, 2);
});

test("status is published on each change and persisted for the popup", async () => {
  const r = rig();
  await connectV2(r); await r.client.flush();
  assert.ok(r.statuses.some((s) => s.state === "handshaking"));
  assert.equal(r.session.data[KEYS.status].state, "connected");
});

// ---------------------------------------------------------------- never give up (r28)

test("keeps reconnecting for ever with the delay capped at 10 s (daemon gone for hours)", async () => {
  const r = rig();
  await r.client.start();
  let tries = r.instances.length;
  for (let i = 0; i < 400; i++) { // ~ an hour of failures
    r.last().drop(1006);
    const before = r.clock.t;
    let waited = 0;
    while (r.instances.length === tries && waited < 11000) { await r.clock.advance(250); waited += 250; }
    assert.equal(r.instances.length, tries + 1, "attempt " + i + " came within 11 s");
    tries++;
    assert.ok(r.clock.t - before <= T.backoffCapMs + 250);
  }
  // the daemon comes back: the very next attempt connects
  const ws = r.last(); ws.open(); ws.recv({ type: "welcome", v: 2 }); await settle();
  assert.equal(r.client.getStatus().state, "connected");
});

test("a worker killed and restarted (timers lost) reconnects from the 30 s alarm, whatever it was doing", async () => {
  for (const kill of ["backoff", "auth_failed", "connecting"]) {
    const r = rig();
    await r.client.start();
    const ws = r.last();
    if (kill === "backoff") ws.drop();
    if (kill === "auth_failed") { ws.open(); ws.recv({ type: "reject", code: "auth" }); await settle(); }
    // a fresh worker: same storage, new client object, no timers
    const r2 = rig({ local: r.local, session: r.session });
    await r2.client.start();
    assert.equal(r2.instances.length, 1, kill + ": a new worker connects at once");
  }
});

test("alarm with a socket stuck in CONNECTING (its timers died) tears it down and retries", async () => {
  const r = rig();
  await r.client.start();
  r.clock.timers = []; // the worker slept through connectTimeout
  r.clock.t += T.stuckHandshakeMs + 1000;
  r.client.ensureConnected("alarm");
  assert.equal(r.client.getStatus().state, "backoff");
  await r.clock.advance(1100);
  assert.equal(r.instances.length, 2);
});

test("a socket already CLOSED without onclose is replaced on the next wake", async () => {
  const r = rig();
  const ws = await connectV2(r);
  ws.readyState = 3; // closed under us, no event
  r.client.ensureConnected("alarm");
  assert.equal(r.client.getStatus().state, "backoff");
  await r.clock.advance(1100);
  assert.equal(r.instances.length, 2);
});

test("wake (tab / window event) connects at once, throttled to one attempt per 2 s, and never opens a second socket", async () => {
  const r = rig();
  await r.client.start();
  r.last().drop(); // backoff, timer pending ~1 s
  await r.clock.advance(100);
  r.client.ensureConnected("wake");
  assert.equal(r.instances.length, 1, "first attempt was under 2 s ago: wait for the timer");
  await r.clock.advance(T.wakeMinGapMs);
  r.client.ensureConnected("wake");
  assert.ok(r.instances.length >= 2);
  const n = r.instances.length;
  for (let i = 0; i < 10; i++) r.client.ensureConnected("wake");
  assert.equal(r.instances.length, n, "a socket is already trying");
  // a wake never overrides a refusal wait
  const ws = r.last(); ws.open(); ws.recv({ type: "reject", code: "auth" }); await settle();
  const m = r.instances.length;
  await r.clock.advance(T.wakeMinGapMs + 1);
  r.client.ensureConnected("wake");
  assert.equal(r.instances.length, m);
});
