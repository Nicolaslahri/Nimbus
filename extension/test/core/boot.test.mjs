// Boots the real service-worker entry against a fake chrome: the whole static import graph must load, every module
// must register without throwing, and the core ops must answer.
import test from "node:test";
import assert from "node:assert/strict";
import { fakeChrome, tick } from "./helpers.mjs";

test("background.js boots with the real module list", async () => {
  const chrome = fakeChrome();
  // namespaces other parts touch at register() time
  chrome.alarms = { create() {}, get: async () => null, onAlarm: { addListener() {} } };
  chrome.windows = { onFocusChanged: { addListener() {} }, onCreated: { addListener() {} }, onRemoved: { addListener() {} }, getAll: async () => [], WINDOW_ID_NONE: -1 };
  chrome.storage.onChanged = { addListener() {} };
  chrome.runtime.sendMessage = async () => {};
  globalThis.chrome = chrome;
  globalThis.WebSocket = class { constructor() { this.readyState = 0; } send() {} close() {} addEventListener() {} };   // no network in tests
  const bg = await import("../../src/background.js");
  await bg.core.ready;
  const bad = Object.entries(bg.core.modules).filter(([, v]) => v !== "ok");
  assert.deepEqual(bad, [], "modules failed: " + JSON.stringify(bad));
  const out = await bg.core.handle({ id: 1, v: 2, op: "caps", args: {} });
  assert.equal(out.ok, true);
  assert.equal(out.result.degraded.length, 0);
  assert.deepEqual(out.result.conflicts, [], "two parts registered the same op/ui command: " + out.result.conflicts);
  await tick(5);
  setTimeout(() => process.exit(process.exitCode || 0), 50).unref?.();   // the bridge keeps timers alive
});
