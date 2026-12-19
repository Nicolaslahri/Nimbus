// Runs extension/background.js against a fake chrome and checks navigate's window and focus handling.
const vm = require("vm"), fs = require("fs"), path = require("path"), assert = require("assert");
const calls = [];
const noop = { addListener() {}, removeListener() {}, create() {} };
const chrome = {
  runtime: { getManifest: () => ({ version: "0" }), onStartup: noop, onInstalled: noop, reload() {} },
  alarms: { create() {}, onAlarm: noop },
  windows: {
    onFocusChanged: noop, onCreated: noop, onRemoved: noop, WINDOW_ID_NONE: -1,
    getAll: async () => [{ id: 1, focused: true }, { id: 2, focused: false }],
    update: async (id, o) => { calls.push(["windows.update", id, o]); },
  },
  tabs: {
    onUpdated: noop,
    query: async (q) => { calls.push(["tabs.query", q]); return [{ id: 9, active: true, windowId: q.windowId || 1 }]; },
    create: async (o) => { calls.push(["tabs.create", o]); return { id: 50 }; },
    update: async (id, o) => { calls.push(["tabs.update", id, o]); },
    get: async () => ({ status: "complete" }),
  },
};
const ctx = vm.createContext({ chrome, WebSocket: class { static OPEN = 1; static CONNECTING = 0; }, setTimeout, clearTimeout, console });
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "extension", "background.js"), "utf8"), ctx);
const handle = vm.runInContext("handle", ctx);
const names = () => calls.map(c => c[0]);
(async () => {
  await handle({ op: "navigate", url: "youtube.com", newTab: true, windowId: 2 });
  assert.strictEqual(calls.find(c => c[0] === "tabs.create")[1].windowId, 2);
  assert(!names().includes("windows.update"), "must not focus the window unless asked");
  calls.length = 0;
  await handle({ op: "navigate", url: "youtube.com", newTab: true, windowId: 2, focus: true });
  assert.strictEqual(JSON.stringify(calls.find(c => c[0] === "windows.update").slice(1)), '[2,{"focused":true}]');
  calls.length = 0;
  await handle({ op: "navigate", url: "youtube.com", newTab: false, windowId: 2 });
  assert.strictEqual(JSON.stringify(calls.find(c => c[0] === "tabs.query")[1]), '{"active":true,"windowId":2}');
  assert(calls.some(c => c[0] === "tabs.update" && c[1] === 9), "same tab is reused");
  assert(!names().includes("windows.update"));
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
