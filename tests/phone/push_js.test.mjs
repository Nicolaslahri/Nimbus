// Node tests for phone/web/push-sw.js and phone/web/push.js with fake browser globals.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "..", "phone", "web");

// ---------------------------------------------------------------- service worker
function makeSW({ maxActions = 2, clients = [], answer } = {}) {
  const listeners = {};
  const shown = [];
  const opened = [];
  const self = {
    registration: {
      scope: "https://pc.tailnet.ts.net/",
      showNotification: async (title, opts) => { shown.push({ title, opts }); },
      getNotifications: async () => [],
      pushManager: { subscribe: async () => ({ toJSON: () => ({ endpoint: "https://fcm.googleapis.com/x" }) }) },
    },
    clients: {
      matchAll: async () => clients,
      openWindow: async (url) => { opened.push(url); },
    },
    addEventListener: (t, f) => { listeners[t] = f; },
  };
  if (answer) self.nimbusSwAnswer = answer;
  const ctx = { self, Notification: { maxActions }, URL, setTimeout: (f) => f(), Promise, JSON, Date, Object, console };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(web, "push-sw.js"), "utf8"), ctx);
  const fire = async (type, ev) => {
    const waits = [];
    await listeners[type]({ ...ev, waitUntil: (p) => waits.push(p) });
    await Promise.all(waits);
  };
  return { self, listeners, shown, opened, fire };
}
const pushEvent = (obj) => ({ data: { json: () => { if (obj instanceof Error) throw obj; return obj; } } });
const click = (data, action = "") => ({ action, notification: { data, close() { this.closed = true; } } });

test("registers push, click and subscription-change handlers", () => {
  const sw = makeSW();
  for (const t of ["push", "notificationclick", "pushsubscriptionchange"]) assert.equal(typeof sw.listeners[t], "function");
});

test("confirm push on Android shows Approve and Cancel", async () => {
  const sw = makeSW();
  await sw.fire("push", pushEvent({ v: 1, k: "confirm", title: "Nimbus needs you", body: "Tap", id: "c1", ts: 5 }));
  const n = sw.shown[0];
  assert.equal(n.title, "Nimbus needs you");
  assert.equal(n.opts.actions.map((a) => a.action).join(), "approve,cancel");
  assert.equal(n.opts.tag, "nimbus-confirm-c1");
  assert.equal(n.opts.requireInteraction, true);
  assert.equal(n.opts.silent, false);
});

test("iOS (maxActions 0) gets no buttons", async () => {
  const sw = makeSW({ maxActions: 0 });
  await sw.fire("push", pushEvent({ k: "confirm", title: "T", body: "b", id: "c1" }));
  assert.equal(sw.shown[0].opts.actions, undefined);
});

test("extreme confirm never offers Approve", async () => {
  const sw = makeSW();
  await sw.fire("push", pushEvent({ k: "confirm", title: "T", body: "b", id: "c1", x: 1 }));
  assert.equal(sw.shown[0].opts.actions, undefined);
});

test("review, done and error carry no buttons", async () => {
  const sw = makeSW();
  for (const k of ["review", "done", "error"]) await sw.fire("push", pushEvent({ k, title: "T", body: "b", id: "i" }));
  assert.equal(sw.shown.length, 3);
  assert.ok(sw.shown.every((s) => s.opts.actions === undefined));
  assert.equal(sw.shown[1].opts.requireInteraction, false);
});

test("bad or missing payload still shows a generic notification", async () => {
  for (const ev of [pushEvent(new Error("x")), { data: null }, pushEvent("str"), pushEvent({ k: "evil<script>", title: 5 })]) {
    const sw = makeSW();
    await sw.fire("push", ev);
    assert.equal(sw.shown.length, 1);
    assert.equal(typeof sw.shown[0].title, "string");
    assert.ok(sw.shown[0].title.length > 0);
  }
});

test("long fields are clipped", async () => {
  const sw = makeSW();
  await sw.fire("push", pushEvent({ k: "done", title: "t".repeat(500), body: "b".repeat(500), id: "i".repeat(500) }));
  assert.ok(sw.shown[0].title.length <= 80);
  assert.ok(sw.shown[0].opts.body.length <= 160);
  assert.ok(sw.shown[0].opts.data.id.length <= 64);
});

test("visible app: notification is silent and the page is told", async () => {
  const msgs = [];
  const page = { visibilityState: "visible", postMessage: (m) => msgs.push(m), url: "https://pc.tailnet.ts.net/", focus: async () => {} };
  const sw = makeSW({ clients: [page] });
  await sw.fire("push", pushEvent({ k: "confirm", title: "T", body: "b", id: "c1" }));
  assert.equal(sw.shown[0].opts.silent, true);
  assert.equal(msgs[0].type, "nimbus-push");
  assert.equal(msgs[0].live, true);
});

test("tap opens the card when no window exists", async () => {
  const sw = makeSW();
  await sw.fire("notificationclick", click({ k: "confirm", id: "c1" }));
  assert.equal(sw.opened[0], "https://pc.tailnet.ts.net/#/home?card=confirm&id=c1&from=push");
});

test("tap focuses an open window and posts to it", async () => {
  const msgs = []; let focused = false;
  const page = { visibilityState: "hidden", url: "https://pc.tailnet.ts.net/#/talk", postMessage: (m) => msgs.push(m), focus: async () => { focused = true; } };
  const sw = makeSW({ clients: [page] });
  await sw.fire("notificationclick", click({ k: "review", id: "r1" }));
  assert.ok(focused);
  assert.equal(sw.opened.length, 0);
  assert.equal(msgs[0].id, "r1");
});

test("Approve button answers via the signed hook without opening the app", async () => {
  const calls = [];
  const sw = makeSW({ answer: async (id, ok) => { calls.push([id, ok]); return true; } });
  await sw.fire("notificationclick", click({ k: "confirm", id: "c1" }, "approve"));
  await sw.fire("notificationclick", click({ k: "confirm", id: "c2" }, "cancel"));
  assert.deepEqual(calls, [["c1", true], ["c2", false]]);
  assert.equal(sw.opened.length, 0);
});

test("a failed signed answer falls back to opening the app with the action", async () => {
  const sw = makeSW({ answer: async () => { throw new Error("offline"); } });
  await sw.fire("notificationclick", click({ k: "confirm", id: "c1" }, "approve"));
  assert.match(sw.opened[0], /act=approve/);
});

test("without the hook, buttons open the app with the action", async () => {
  const sw = makeSW();
  await sw.fire("notificationclick", click({ k: "confirm", id: "c1" }, "cancel"));
  assert.match(sw.opened[0], /act=cancel/);
});

test("extreme: even a forged approve action opens the app without act", async () => {
  const calls = [];
  const sw = makeSW({ answer: async (id, ok) => { calls.push(id); return true; } });
  await sw.fire("notificationclick", click({ k: "confirm", id: "c1", x: 1 }, "approve"));
  assert.equal(calls.length, 0);
  assert.doesNotMatch(sw.opened[0], /act=/);
});

test("subscription change resubscribes with the same key and tells pages", async () => {
  const msgs = []; let used;
  const page = { postMessage: (m) => msgs.push(m), url: "x" };
  const sw = makeSW({ clients: [page] });
  sw.self.registration.pushManager.subscribe = async (o) => { used = o; return { toJSON: () => ({ endpoint: "https://fcm.googleapis.com/new" }) }; };
  await sw.fire("pushsubscriptionchange", { oldSubscription: { options: { applicationServerKey: new Uint8Array([1, 2]) } } });
  assert.deepEqual([...used.applicationServerKey], [1, 2]);
  assert.equal(used.userVisibleOnly, true);
  assert.equal(msgs[0].type, "nimbus-push-resub");
});

// ---------------------------------------------------------------- push.js
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "np-"));
fs.copyFileSync(path.join(web, "push.js"), path.join(tmp, "push.mjs"));
const P = await import(pathToFileURL(path.join(tmp, "push.mjs")).href);

function fakeWin({ ua = "Android", standalone = false, perm = "default", grant = "granted", sub = null, secure = true } = {}) {
  const state = { sub, perm, subscribeCalls: 0 };
  const mk = (key) => ({
    options: { applicationServerKey: key.buffer },
    toJSON: () => ({ endpoint: "https://fcm.googleapis.com/e", keys: { p256dh: "a", auth: "b" } }),
    unsubscribe: async () => { state.sub = null; return true; },
  });
  if (state.sub === "same") state.sub = mk(P.urlBase64ToBytes("AQID"));
  if (state.sub === "other") state.sub = mk(new Uint8Array([9, 9, 9]));
  const reg = { pushManager: {
    getSubscription: async () => state.sub,
    subscribe: async (o) => { state.subscribeCalls++; assert.equal(o.userVisibleOnly, true); state.sub = mk(o.applicationServerKey); return state.sub; },
  } };
  const win = {
    isSecureContext: secure,
    navigator: { userAgent: ua, standalone, serviceWorker: { ready: Promise.resolve(reg), addEventListener() {}, removeEventListener() {} } },
    PushManager: function () {},
    Notification: { get permission() { return state.perm; }, requestPermission: async () => { state.perm = grant; return grant; } },
    matchMedia: () => ({ matches: false }),
  };
  return { win, state };
}

test("base64url key decodes", () => {
  assert.deepEqual([...P.urlBase64ToBytes("AQID")], [1, 2, 3]);
  assert.deepEqual([...P.urlBase64ToBytes("-_8")], [251, 255]);
});

test("support: iPhone browser tab must be installed first", () => {
  const s = P.pushSupport(fakeWin({ ua: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4)" }).win);
  assert.equal(s.reason, "ios-install");
  assert.ok(P.pushSupport(fakeWin({ ua: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4)", standalone: true }).win).ok);
  assert.ok(P.pushSupport(fakeWin().win).ok);
  assert.equal(P.pushSupport(fakeWin({ secure: false }).win).reason, "insecure");
});

test("enable: asks permission, subscribes with the PC key, registers it", async () => {
  const { win, state } = fakeWin();
  const seen = [];
  const api = async (m, p, b) => { seen.push([m, p]); return p.endsWith("status") ? { enabled: true, public_key: "AQID" } : { ok: true }; };
  const r = await P.enablePush(api, win);
  assert.equal(r.ok, true);
  assert.equal(state.subscribeCalls, 1);
  assert.deepEqual(seen.map((s) => s[1]), ["/api/push/status", "/api/push/subscribe"]);
});

test("enable: refuses when the PC has push off, and when permission is denied", async () => {
  let f = fakeWin();
  let r = await P.enablePush(async () => ({ enabled: false }), f.win);
  assert.equal(r.ok, false);
  assert.equal(f.state.subscribeCalls, 0);
  f = fakeWin({ grant: "denied" });
  r = await P.enablePush(async () => ({ enabled: true, public_key: "AQID" }), f.win);
  assert.equal(r.ok, false);
  assert.match(r.error, /blocked/);
});

test("enable: a subscription made with another server key is replaced", async () => {
  const f = fakeWin({ perm: "granted", sub: "other" });
  const r = await P.enablePush(async (m, p) => (p.endsWith("status") ? { enabled: true, public_key: "AQID" } : { ok: true }), f.win);
  assert.equal(r.ok, true);
  assert.equal(f.state.subscribeCalls, 1);
});

test("enable: an unaccepted subscription is dropped locally", async () => {
  const f = fakeWin();
  const r = await P.enablePush(async (m, p) => (p.endsWith("status") ? { enabled: true, public_key: "AQID" } : { ok: false, error: "nope" }), f.win);
  assert.equal(r.ok, false);
  assert.equal(f.state.sub, null);
});

test("disable unsubscribes locally even when the PC is unreachable", async () => {
  const f = fakeWin({ perm: "granted", sub: "same" });
  await P.disablePush(async () => { throw new Error("offline"); }, f.win);
  assert.equal(f.state.sub, null);
});

test("sync re-registers a subscription the PC lost", async () => {
  const f = fakeWin({ perm: "granted", sub: "same" });
  const posts = [];
  const api = async (m, p) => { if (m === "POST") posts.push(p); return { enabled: true, subscribed: false, ok: true }; };
  assert.equal(await P.syncPush(api, f.win), true);
  assert.deepEqual(posts, ["/api/push/subscribe"]);
  const g = fakeWin({ perm: "default" });
  assert.equal(await P.syncPush(api, g.win), false);
});
