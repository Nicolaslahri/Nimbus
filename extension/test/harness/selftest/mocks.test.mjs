import test from "node:test";
import assert from "node:assert/strict";
import { createChrome, installChrome, FakeWebSocket, FakeDaemon, waitFor, RESTRICTED_URLS, isRestrictedUrl } from "../index.js";

test("storage: get/set/remove, defaults, onChanged, isolation of values", async () => {
  const c = createChrome(); const seen = [];
  c.storage.onChanged.addListener((ch, area) => seen.push([area, Object.keys(ch)]));
  await c.storage.local.set({ a: { n: 1 }, b: 2 });
  const got = await c.storage.local.get({ a: null, z: "dflt" });
  assert.deepEqual(got, { a: { n: 1 }, z: "dflt" });
  got.a.n = 99; assert.equal((await c.storage.local.get("a")).a.n, 1, "values are cloned");
  await c.storage.local.remove("b");
  assert.deepEqual(await c.storage.local.get(null), { a: { n: 1 } });
  assert.deepEqual(seen.map((s) => s[0]), ["local", "local"]);
  assert.equal((await c.storage.session.get("a")).a, undefined, "areas are separate");
});

test("alarms: 30 s minimum like Chrome, fire() dispatches", async () => {
  const c = createChrome(); let fired = 0;
  c.alarms.onAlarm.addListener(() => fired++);
  await assert.rejects(c.alarms.create("x", { periodInMinutes: 0.1 }));
  await c.alarms.create("nimbus-reconnect", { periodInMinutes: 0.5 });
  c.alarms.__fire("nimbus-reconnect"); assert.equal(fired, 1);
  assert.equal((await c.alarms.getAll()).length, 1, "periodic alarm stays");
});

test("tabs: seed, query active, navigate fires onUpdated loading then complete, history back/forward", async () => {
  const c = createChrome(); const t = c.__fake.seed({ url: "https://a.test/" }); const ev = [];
  c.tabs.onUpdated.addListener((id, info) => ev.push(info.status || "url"));
  assert.equal((await c.tabs.query({ active: true, lastFocusedWindow: true }))[0].id, t.id);
  await c.tabs.update(t.id, { url: "https://b.test/" });
  await waitFor(async () => (await c.tabs.get(t.id)).status === "complete");
  assert.deepEqual(ev.slice(0, 2), ["loading", "complete"]);
  await c.tabs.goBack(t.id); assert.equal((await c.tabs.get(t.id)).url, "https://a.test/");
  await c.tabs.goForward(t.id); assert.equal((await c.tabs.get(t.id)).url, "https://b.test/");
  await assert.rejects(c.tabs.goForward(t.id), /next page/);
  await assert.rejects(c.tabs.get(9999), /No tab/);
});

test("tabs: create activates, remove reactivates neighbour and fires onRemoved", async () => {
  const c = createChrome(); const t1 = c.__fake.seed(); let removed = null;
  c.tabs.onRemoved.addListener((id) => (removed = id));
  const t2 = await c.tabs.create({ url: "https://two.test/" });
  assert.equal((await c.tabs.query({ active: true }))[0].id, t2.id);
  await c.tabs.remove(t2.id); assert.equal(removed, t2.id);
  assert.equal((await c.tabs.query({ active: true }))[0].id, t1.id);
});

test("scripting: restricted pages reject like Chrome, normal pages run func", async () => {
  const c = createChrome();
  for (const url of RESTRICTED_URLS) { assert.ok(isRestrictedUrl(url), url); const t = c.__fake.seed({ url }); await assert.rejects(c.scripting.executeScript({ target: { tabId: t.id }, func: () => 1 }), /Cannot access/, url); c.__fake.reset(); }
  const t = c.__fake.seed({ url: "https://example.test/" });
  const [r] = await c.scripting.executeScript({ target: { tabId: t.id }, func: (a, b) => a + b, args: [2, 3] });
  assert.equal(r.result, 5); assert.equal(r.frameId, 0);
});

test("runtime.sendMessage reaches onMessage listeners, async reply via return true", async () => {
  const c = createChrome();
  c.runtime.onMessage.addListener((m, s, send) => { setTimeout(() => send({ echo: m }), 1); return true; });
  assert.deepEqual(await c.runtime.sendMessage({ hi: 1 }), { echo: { hi: 1 } });
});

test("downloads: lifecycle events", async () => {
  const c = createChrome(); const states = [];
  c.downloads.onChanged.addListener((d) => states.push(d.state.current));
  const id = await c.downloads.download({ url: "https://x.test/file.zip" });
  c.downloads.__complete(id);
  assert.deepEqual(states, ["complete"]); assert.equal((await c.downloads.search({ id }))[0].state, "complete");
});

test("permissions: optional request/contains/deny", async () => {
  const c = createChrome({ manifest: { permissions: ["tabs"] } });
  assert.equal(await c.permissions.contains({ permissions: ["tabs"] }), true);
  assert.equal(await c.permissions.contains({ permissions: ["downloads"] }), false);
  assert.equal(await c.permissions.request({ permissions: ["downloads"] }), true);
  assert.equal(await c.permissions.contains({ permissions: ["downloads"] }), true);
  c.permissions.__deny.add("history"); assert.equal(await c.permissions.request({ permissions: ["history"] }), false);
});

test("FakeWebSocket: lifecycle, send before open throws, refuse -> close 1006", async () => {
  const un = installChrome(createChrome());
  try {
    const ws = new WebSocket("ws://127.0.0.1:8777/hands"); let opened = false;
    ws.onopen = () => (opened = true);
    assert.throws(() => ws.send("x"), /not OPEN/);
    await waitFor(() => opened); ws.send(JSON.stringify({ a: 1 })); assert.deepEqual(ws.sent, [{ a: 1 }]);
    let code; ws.onclose = (e) => (code = e.code); ws.__close(1001); assert.equal(code, 1001);
    FakeWebSocket.refuse = true; const bad = new WebSocket("ws://x"); let c2; bad.onclose = (e) => (c2 = e.code);
    await waitFor(() => c2); assert.equal(c2, 1006);
  } finally { un(); }
});

test("FakeDaemon: hello/welcome, bad token rejects, same install id replaces older socket, request/reply", async () => {
  const un = installChrome(createChrome()); const d = new FakeDaemon({ token: "tok" }).attach();
  try {
    const mk = (token) => { const ws = new WebSocket("ws://127.0.0.1:8777/hands"); const got = []; ws.onmessage = (e) => got.push(JSON.parse(e.data)); ws.onopen = () => ws.send(JSON.stringify({ type: "hello", v: 2, token, id: "inst-1", caps: [] })); return { ws, got }; };
    const a = mk("tok"); await waitFor(() => a.got.some((m) => m.type === "welcome"));
    const bad = mk("nope"); await waitFor(() => bad.got.some((m) => m.type === "reject")); assert.equal(bad.ws.readyState, 3);
    const b = mk("tok"); await waitFor(() => b.got.some((m) => m.type === "welcome"));
    assert.ok(a.got.some((m) => m.type === "replaced")); assert.equal(a.ws.readyState, 3);
    b.ws.addEventListener("message", (e) => { const m = JSON.parse(e.data); if (m.op) b.ws.send(JSON.stringify({ id: m.id, ok: true, result: m.op })); });
    assert.deepEqual(await d.request("ping_op"), { id: 1, ok: true, result: "ping_op" });
  } finally { d.detach(); un(); }
});

test("killServiceWorker drops listeners and closes sockets but keeps storage and alarms", async () => {
  const c = createChrome(); const un = installChrome(c);
  try {
    await c.storage.local.set({ k: 1 }); await c.alarms.create("a", { periodInMinutes: 0.5 });
    c.alarms.onAlarm.addListener(() => {}); const ws = new WebSocket("ws://x"); await waitFor(() => ws.readyState === 1);
    c.__fake.killServiceWorker();
    assert.equal(ws.readyState, 3); assert.equal(c.alarms.onAlarm.listeners.length, 0);
    assert.equal((await c.storage.local.get("k")).k, 1); assert.equal((await c.alarms.getAll()).length, 1);
  } finally { un(); }
});
