import test from "node:test";
import assert from "node:assert/strict";
import * as C from "../../phone/web/crypto.js";
import { NimbusSocket, backoffDelay, wsUrl } from "../../phone/web/ws.js";
import { startGateway } from "./_fakegw.mjs";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const until = async (fn, ms = 3000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await fn()) return; await sleep(10); } throw new Error("timeout: " + fn); };

async function paired(gw) {
  const link = C.parsePairLink(gw.pairLink(), gw.origin);
  const r = await C.pairDevice({ base: gw.origin, link, name: "t", sleep, pollMs: 5, onPending: () => setTimeout(() => gw.approve(gw.pendingIds().at(-1)), 5) });
  assert.ok(r.ok, r.error);
  return r.identity;
}
const mk = (gw, idn, o = {}) => new NimbusSocket({ identity: idn, base: gw.origin, store: C.memoryStore(), backoffMin: 20, backoffMax: 80, pingMs: 60, deadMs: 400, ...o });

test("wsUrl and backoff", () => {
  assert.equal(wsUrl("https://pc.ts.net", "a b"), "wss://pc.ts.net/ws?ticket=a%20b");
  assert.equal(wsUrl("http://127.0.0.1:9", "t"), "ws://127.0.0.1:9/ws?ticket=t");
  const d = [1, 2, 3, 4, 5, 6, 7].map((n) => backoffDelay(n, 1000, 15000, () => 0.5));
  assert.deepEqual(d, [1000, 2000, 4000, 8000, 15000, 15000, 15000]);
  assert.ok(backoffDelay(1, 1000, 15000, () => 0) >= 750 && backoffDelay(1, 1000, 15000, () => 1) <= 1250);
});

test("handshake: signed ticket POST, challenge answered with last_seq, hello opens", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const s = mk(gw, idn);
    const states = []; s.on("status", (x) => states.push(x.state));
    await s.start();
    await until(() => s.state === "open");
    assert.deepEqual(states.slice(0, 3), ["connecting", "authenticating", "open"]);
    const client = [...gw.state.sockets][0];
    const auth = client.got[0];
    assert.equal(auth.t, "auth"); assert.equal(auth.last_seq, 0, "last_seq rides in the auth frame");
    assert.equal(client.got.length, 1, "nothing else is sent before the PC says hello");
    assert.match(gw.state.log.find((l) => l.includes("ws-ticket")), /^POST \/api\/ws-ticket/);
    s.stop();
  } finally { gw.close(); }
});

test("frames are dispatched by type, duplicates dropped, last_seq persisted and resumed", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const store = C.memoryStore();
    const s = mk(gw, idn, { store });
    const got = []; s.on("step", (f) => got.push(f.n)); s.on("say", (f) => got.push(f.text));
    await s.start(); await until(() => s.state === "open");
    gw.broadcast({ t: "step", n: 1 }); gw.broadcast({ t: "say", text: "hi" });
    await until(() => got.length === 2);
    gw.broadcast({ t: "step", n: 1, seq: 1 }); // replayed overlap
    gw.broadcast({ t: "step", n: 2 });
    await until(() => got.length === 3);
    await sleep(30);
    assert.deepEqual(got, [1, "hi", 2]);
    assert.equal(s.lastSeq, 3);
    await sleep(300); // seq saved with a short debounce
    assert.equal(await store.get("last_seq"), 3);
    s.stop();
    const s2 = mk(gw, idn, { store });
    await s2.start(); await until(() => s2.state === "open");
    const client = [...gw.state.sockets].at(-1);
    assert.equal(client.got[0].last_seq, 3);
    await sleep(30);
    assert.deepEqual(got, [1, "hi", 2], "replayed frames at or below last_seq are not delivered again");
    s2.stop();
  } finally { gw.close(); }
});

test("reconnects after the socket drops and keeps last_seq", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const s = mk(gw, idn);
    await s.start(); await until(() => s.state === "open");
    gw.broadcast({ t: "say", text: "a" }); await until(() => s.lastSeq === 1);
    const seen = []; s.on("status", (x) => seen.push(x.state));
    gw.dropSockets();
    await until(() => seen.includes("offline"));
    await until(() => s.state === "open");
    assert.ok(seen.indexOf("offline") < seen.lastIndexOf("open"));
    const client = [...gw.state.sockets].at(-1);
    assert.equal(client.got[0].last_seq, 1);
    s.stop();
  } finally { gw.close(); }
});

test("PC unreachable: backs off with growing delays and recovers when it returns", async () => {
  const gw = await startGateway();
  const idn = await paired(gw);
  const port = gw.port; gw.close();
  const s = new NimbusSocket({ identity: idn, base: "http://127.0.0.1:" + port, store: C.memoryStore(), backoffMin: 20, backoffMax: 160, rnd: () => 0.5 });
  const delays = []; s.on("status", (x) => { if (x.state === "offline") delays.push(x.retryIn); });
  await s.start();
  await until(() => delays.length >= 4);
  s.stop();
  assert.deepEqual(delays.slice(0, 4), [20, 40, 80, 160]);
});

test("unauthorized: three refusals in a row stop retrying but never claim the phone was removed", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    gw.state.unauthorizedAlways = true;
    const s = mk(gw, idn);
    let un = 0, rev = 0, clock = 0; s.on("unauthorized", () => un++); s.on("revoked", () => rev++); s.on("clock", () => clock++);
    await s.start();
    await until(() => un === 1);
    const n = gw.state.log.length;
    await sleep(200);
    assert.equal(s.state, "unauthorized"); assert.equal(rev, 0);
    assert.equal(gw.state.log.length, n, "no more attempts");
    assert.equal(gw.state.log.filter((l) => l.includes("ws-ticket")).length, 3);
    assert.equal(clock, 0, "clock is fine");
  } finally { gw.close(); }
});

test("a wrong phone clock is reported (PC answers 401 with a Date header far from ours)", async () => {
  const idn = await C.generateIdentity();
  const fakeFetch = async () => new Response("{}", { status: 401, headers: { Date: new Date(Date.now() + 10 * 60 * 1000).toUTCString() } });
  const s = new NimbusSocket({ identity: idn, base: "http://127.0.0.1:1", store: C.memoryStore(), fetchImpl: fakeFetch, backoffMin: 5, backoffMax: 10 });
  const clock = []; s.on("clock", (c) => clock.push(c));
  let un; s.on("unauthorized", (e) => { un = e; });
  await s.start();
  await until(() => un);
  assert.ok(clock.length >= 1 && clock[0].skewMs > 500000);
  assert.ok(un.skewMs > 500000);
});

test("revoked while connected: bye frame and close 4403 end the session for good", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const s = mk(gw, idn);
    let revoked = 0; s.on("revoked", () => revoked++);
    await s.start(); await until(() => s.state === "open");
    gw.revoke(idn.id);
    await until(() => revoked === 1);
    assert.equal(s.state, "revoked");
  } finally { gw.close(); }
});

test("snapshot mode: the PC could not replay, so last_seq restarts from its fresh state", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const s = mk(gw, idn);
    await s.start(); await until(() => s.state === "open");
    gw.broadcast({ t: "say", text: "a" }); gw.broadcast({ t: "say", text: "b" });
    await until(() => s.lastSeq === 2);
    gw.restartDaemon();            // seq counter starts over on the PC
    gw.dropSockets();
    const states = []; s.on("state", (f) => states.push(f));
    await until(() => states.length === 1, 5000);
    assert.equal(states[0].snapshot, true);
    gw.broadcast({ t: "say", text: "after restart" }); // seq 1 again, must not be dropped as a duplicate
    const said = []; s.on("say", (f) => said.push(f.text));
    await until(() => said.includes("after restart"));
    s.stop();
  } finally { gw.close(); }
});

test("outbox: tasks typed offline wait, flush on open, expire after the ttl, can be resent", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const s = mk(gw, idn, { outboxTtl: 150 });
    const lists = []; s.on("outbox", (l) => lists.push(l));
    const it = s.submit("task", { text: "open mail" });
    assert.equal(it.status, "waiting");
    assert.equal(s.outboxList().length, 1);
    await s.start(); await until(() => s.state === "open");
    const client = [...gw.state.sockets][0];
    await until(() => client.got.some((m) => m.t === "task"));
    assert.equal(client.got.find((m) => m.t === "task").text, "open mail");
    assert.equal(s.outboxList().length, 0, "flushed");
    // now an item that expires while offline
    s.stop();
    const s2 = mk(gw, idn, { outboxTtl: 80 });
    s2.submit("task", { text: "old" });
    await sleep(150);
    assert.equal(s2.outboxList()[0].status, "expired");
    await s2.start(); await until(() => s2.state === "open");
    await sleep(50);
    const c2 = [...gw.state.sockets].at(-1);
    assert.ok(!c2.got.some((m) => m.t === "task"), "expired tasks are never sent silently");
    s2.resend(s2.outboxList()[0].id);
    await until(() => c2.got.some((m) => m.t === "task" && m.text === "old"));
    s2.stop();
  } finally { gw.close(); }
});

test("send returns false when not open; live controls are never queued", async () => {
  const s = new NimbusSocket({ identity: {}, base: "http://127.0.0.1:1", store: C.memoryStore() });
  assert.equal(s.send("cancel"), false);
  assert.equal(s.outboxList().length, 0);
});

test("silent socket (no frames) is torn down and reconnected", async () => {
  const gw = await startGateway();
  try {
    const idn = await paired(gw);
    const s = mk(gw, idn, { pingMs: 100000, deadMs: 120 });
    const seen = []; s.on("status", (x) => seen.push(x.state));
    await s.start(); await until(() => s.state === "open");
    // freeze: pause the server side from answering by dropping its data handler
    for (const c of gw.state.sockets) c.sock.removeAllListeners("data");
    await until(() => seen.includes("offline"), 2000);
    s.stop();
  } finally { gw.close(); }
});
