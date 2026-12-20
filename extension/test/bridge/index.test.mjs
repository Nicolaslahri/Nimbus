import test from "node:test";
import assert from "node:assert/strict";
import { makeArea, makeWS, settle } from "./helpers.mjs";
import { MSG_TYPE, ALARM, KEYS } from "../../src/bridge/config.js";

function fakeChrome() {
  const L = () => { const a = []; return { a, addListener: (f) => a.push(f) }; };
  const ev = { startup: L(), installed: L(), alarm: L(), storage: L(), focus: L(), created: L(), removed: L(), msg: L(), tcreated: L(), tactivated: L(), tupdated: L(), tremoved: L() };
  const alarms = {};
  const sentMessages = [];
  return {
    ev, alarms, sentMessages,
    chrome: {
      runtime: { id: "me", getManifest: () => ({ version: "0.4.0" }), onStartup: ev.startup, onInstalled: ev.installed, onMessage: ev.msg,
        sendMessage: async (m) => { sentMessages.push(m); } },
      alarms: { onAlarm: ev.alarm, get: async (n) => alarms[n], create: (n, o) => { alarms[n] = o; } },
      storage: { local: Object.assign(makeArea(), {}), session: makeArea(), onChanged: ev.storage },
      tabs: { onCreated: ev.tcreated, onActivated: ev.tactivated, onUpdated: ev.tupdated, onRemoved: ev.tremoved },
      windows: { WINDOW_ID_NONE: -1, onFocusChanged: ev.focus, onCreated: ev.created, onRemoved: ev.removed,
        getAll: async () => [{ focused: true }] },
    },
  };
}

test("register wires listeners synchronously, creates the wake alarm, answers popup commands, refuses content scripts", async () => {
  const { FakeWS, instances } = makeWS();
  globalThis.WebSocket = FakeWS;
  const fc = fakeChrome();
  globalThis.chrome = fc.chrome;
  const hooks = {};
  const api = { registerHook: (k, f) => { hooks[k] = f; }, listOps: () => ["state"], dispatch: async (req) => ({ ok: true, result: { op: req.op } }) };
  const { register, emitEvent } = await import("../../src/bridge/index.js");
  const client = register(api);
  // synchronous registration
  for (const k of ["startup", "installed", "alarm", "storage", "msg", "tcreated", "tactivated", "tupdated", "tremoved"]) assert.equal(fc.ev[k].a.length, 1, k);
  for (const k of ["focus", "created"]) assert.equal(fc.ev[k].a.length, 2, k + " (profile report + wake)");
  assert.equal(fc.ev.removed.a.length, 1);
  assert.equal(typeof hooks.onStop, "function");
  assert.equal(register(api), client, "idempotent");
  await settle();
  assert.deepEqual(fc.alarms[ALARM], { delayInMinutes: 0.5, periodInMinutes: 0.5 });
  assert.equal(instances.length, 1);
  assert.equal(instances[0].url, "ws://127.0.0.1:8777/hands");

  const ws = instances[0]; ws.open(); ws.recv({ type: "welcome", v: 2, daemon: "1" }); await settle();
  assert.equal(emitEvent("nav", { url: "u" }), "sent");
  ws.recv({ id: 1, v: 2, op: "state", args: {} }); await settle();
  assert.deepEqual(ws.sent.find((m) => m.id === 1), { id: 1, ok: true, result: { op: "state" } });
  assert.ok(fc.sentMessages.some((m) => m.type === "nimbus:bridge:status" && m.status.state === "connected"));

  const ask = (msg, sender = { id: "me" }) => new Promise((res) => {
    const keep = fc.ev.msg.a[0](msg, sender, res);
    if (keep !== true) assert.ok(false || sender.tab || msg.type !== MSG_TYPE);
  });
  const st = await ask({ type: MSG_TYPE, cmd: "status" });
  assert.equal(st.ok, true); assert.equal(st.status.state, "connected");
  assert.ok(!JSON.stringify(st).includes("token\":\"") || st.status.paired === false);

  const bad = await new Promise((res) => { fc.ev.msg.a[0]({ type: MSG_TYPE, cmd: "set_config", token: "x" }, { id: "me", tab: { id: 3 } }, res); });
  assert.equal(bad.ok, false);
  const other = await new Promise((res) => { fc.ev.msg.a[0]({ type: MSG_TYPE, cmd: "status" }, { id: "evil" }, res); });
  assert.equal(other.ok, false);

  const set = await ask({ type: MSG_TYPE, cmd: "set_config", port: 9555, token: "pair-123" });
  assert.equal(set.ok, true); assert.equal(set.status.port, 9555); assert.equal(set.status.paired, true);
  assert.ok(!JSON.stringify(set).includes("pair-123"));
  assert.equal(instances.at(-1).url, "ws://127.0.0.1:9555/hands");
  const badPort = await ask({ type: MSG_TYPE, cmd: "set_config", port: 5 });
  assert.equal(badPort.ok, false);
  const unknown = await ask({ type: MSG_TYPE, cmd: "nope" });
  assert.equal(unknown.ok, false);

  // alarm wakes, storage change reloads, focus reports
  fc.ev.alarm.a[0]({ name: "other" });
  fc.chrome.storage.local.data[KEYS.config] = { port: 9556, token: "pair-123", installId: "", enabled: true };
  fc.ev.storage.a[0]({ [KEYS.config]: {} }, "local"); await settle();
  assert.equal(instances.at(-1).url, "ws://127.0.0.1:9556/hands");

  // tab and window activity is a wake-up: a suspended worker that is woken by it reconnects at once
  const seen = [];
  const orig = client.ensureConnected.bind(client);
  client.ensureConnected = (why) => { seen.push(why); return orig(why); };
  for (const k of ["tcreated", "tactivated", "tupdated", "tremoved", "created"]) fc.ev[k].a[0]({});
  fc.ev.focus.a[0](5);
  assert.deepEqual(seen.filter((x) => x === "wake").length, 6);
  fc.ev.startup.a[0]();
  assert.ok(seen.includes("startup"));
  client.ensureConnected = orig;

  await ask({ type: MSG_TYPE, cmd: "disconnect" });
  assert.equal(client.getStatus().state, "disabled");
});

