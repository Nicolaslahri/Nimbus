import test from "node:test";
import assert from "node:assert/strict";
import { build, tick } from "./helpers.mjs";

test("registerModules calls register(api) synchronously, in order", async () => {
  const { core } = await build(); const order = [];
  core.registerModules([["a", { register: () => order.push("a") }], ["b", { register: () => order.push("b") }]]);
  assert.deepEqual(order, ["a", "b"]);
  assert.deepEqual(core.modules, { a: "ok", b: "ok" });
});

test("a failing optional module is isolated; a failing safety module puts Nimbus in read-only safe mode", async () => {
  const { core, api } = await build();
  api.registerOp("rd", () => "r", { kind: "read" });
  api.registerOp("ac", () => "a", { kind: "act", snap: false });
  core.registerModules([["forms", { register: () => { throw new Error("boom"); } }]]);
  assert.match(core.modules.forms, /^error: boom/);
  assert.equal((await api.handle({ id: 1, v: 2, op: "ac", args: {} })).ok, true);
  core.registerModules([["safety", { register: () => { throw new Error("no safety"); } }]]);
  assert.deepEqual(core.degraded(), ["safety"]);
  assert.equal((await api.handle({ id: 1, v: 2, op: "rd", args: {} })).ok, true);
  const out = await api.handle({ id: 1, v: 2, op: "ac", args: {} });
  assert.equal(out.error.code, "blocked_by_policy"); assert.match(out.error.message, /safe mode/);
});

test("a module missing register() is recorded, not fatal", async () => {
  const { core } = await build();
  core.registerModules([["x", {}]]);
  assert.match(core.modules.x, /no register/);
});

test("async register is awaited by core.ready", async () => {
  const { core } = await build(); let done = false;
  core.registerModules([["slow", { register: async () => { await tick(10); done = true; } }]]);
  await core.ready; assert.equal(done, true); assert.equal(core.modules.slow, "ok");
});

test("emit queues until the bridge defines api.emitEvent, then flushes in order", async () => {
  const { api } = await build(); const got = [];
  api.emit("tab", { n: 1 }); api.emit("nav", { n: 2 });
  api.emitEvent = (name, data) => got.push([name, data.n]);
  api.emit("stop", { n: 3 });
  assert.deepEqual(got, [["tab", 1], ["nav", 2], ["stop", 3]]);
});

test("an explicit event sink wins", async () => {
  const { api } = await build(); const got = [];
  api.setEventSink((ev) => got.push(ev));
  api.emit("status", { x: 1 });
  assert.deepEqual(got, [{ type: "event", name: "status", data: { x: 1 } }]);
});

test("chrome tab events become daemon events", async () => {
  const { chrome, api } = await build({ wire: true }); const got = [];
  api.setEventSink((e) => got.push(e));
  chrome.tabs.onCreated.fire({ id: 7, windowId: 1 });
  chrome.tabs.onUpdated.fire(7, { status: "complete" }, { id: 7, url: "https://a.com/" });
  chrome.tabs.onUpdated.fire(7, { status: "complete" }, { id: 7, url: "chrome://x" });
  assert.deepEqual(got.map((e) => e.name), ["tab", "nav", "nav"]);
  assert.equal(got[1].data.restricted, false); assert.equal(got[2].data.restricted, true);
});

function send(chrome, msg, sender) {
  return new Promise((resolve) => {
    const r = chrome.runtime.onMessage.fire(msg, sender, resolve);
    if (!r.some((x) => x === true)) resolve(undefined);
  });
}
const POPUP = { id: "ext-id", url: "chrome-extension://ext-id/src/ui/popup.html" };

test("UI commands: dispatched for extension pages, refused for content scripts and web pages", async () => {
  const { chrome, api } = await build({ wire: true });
  api.registerUi("hello", async (m) => ({ got: m.x }));
  assert.deepEqual(await send(chrome, { type: "nimbus:ui", cmd: "hello", x: 5 }, POPUP), { ok: true, got: 5 });
  const evil = await send(chrome, { type: "nimbus:ui", cmd: "hello", x: 5 }, { id: "ext-id", url: "https://evil.com/", tab: { id: 3 } });
  assert.equal(evil.ok, false); assert.equal(evil.error.code, "blocked_by_policy");
  const other = await send(chrome, { type: "nimbus:ui", cmd: "hello" }, { id: "other-ext", url: "chrome-extension://other-ext/x.html" });
  assert.equal(other.ok, false);
});

test("UI commands the core does not own are left to other listeners; errors are structured", async () => {
  const { chrome, api } = await build({ wire: true });
  assert.equal(await send(chrome, { type: "nimbus:ui", cmd: "status" }, POPUP), undefined);
  assert.equal(await send(chrome, { type: "other" }, POPUP), undefined);
  api.registerUi("bad", async () => { throw new api.errors.NimbusError("bad_args", "nope"); });
  const r = await send(chrome, { type: "nimbus:ui", cmd: "bad" }, POPUP);
  assert.equal(r.ok, false); assert.equal(r.error.code, "bad_args");
});

test("UI stop aborts in-flight ops; stop shortcut does too", async () => {
  const { chrome, api } = await build({ wire: true });
  api.registerOp("long", () => new Promise(() => {}), { kind: "act", snap: false });
  const p = api.handle({ id: 1, v: 2, op: "long", args: {} }); await tick(5);
  const r = await send(chrome, { type: "nimbus:ui", cmd: "stop" }, POPUP);
  assert.equal(r.ok, true); assert.equal(r.aborted, 1);
  assert.equal((await p).error.code, "stopped");
  const p2 = api.handle({ id: 2, v: 2, op: "long", args: {} }); await tick(5);
  chrome.commands.onCommand.fire("stop-nimbus"); 
  assert.equal((await p2).error.code, "stopped");
});

test("UI perm_status and logs", async () => {
  const { chrome } = await build({ wire: true });
  const p = await send(chrome, { type: "nimbus:ui", cmd: "perm_status" }, POPUP);
  assert.equal(p.ok, true); assert.equal(p.host_all, false);
  const l = await send(chrome, { type: "nimbus:ui", cmd: "logs", n: 5 }, POPUP);
  assert.equal(Array.isArray(l.logs), true);
});

test("onStartup/onInstalled reach hooks", async () => {
  const { chrome, api } = await build({ wire: true }); const got = [];
  api.registerHook("onStartup", (i) => got.push(i.reason));
  chrome.runtime.onStartup.fire(); chrome.runtime.onInstalled.fire({ reason: "update", previousVersion: "0.3.0" });
  await tick(2);
  assert.deepEqual(got, ["startup", "update"]);
});

test("snapshot ids survive a service-worker restart (storage.session)", async () => {
  const { createCore } = await import("../../src/core/index.js");
  const { createRegistry } = await import("../../src/registry.js");
  const { createLogger } = await import("../../src/core/log.js");
  const { fakeChrome } = await import("./helpers.mjs");
  const chrome = fakeChrome();
  const a = createCore({ chrome, registry: createRegistry(), log: createLogger({ sink: null }), wire: false });
  a.snapshots.set(1, "snapA"); await tick(200);
  const b = createCore({ chrome, registry: createRegistry(), log: createLogger({ sink: null }), wire: false });
  await b.ready;
  assert.equal(b.snapshots.get(1), "snapA");
  assert.throws(() => b.snapshots.check(1, "other"), /out of date/);
  b.snapshots.check(1, "snapA");
});
