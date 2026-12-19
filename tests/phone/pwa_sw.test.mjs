import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import { readFileSync } from "node:fs";

const SRC = readFileSync(new URL("../../phone/web/sw.js", import.meta.url), "utf8");
const ORIGIN = "https://pc.example.ts.net";

function makeSW({ state = "parsed", ext = {}, network = {}, cached = {} } = {}) {
  const listeners = {};
  const store = new Map(Object.entries(cached)); // url -> Response (current cache)
  const caches = new Map([["nimbus-pwa-v1", store]]);
  const fetchLog = [];
  const imported = [];
  const mkCache = (m) => ({
    async addAll(reqs) { for (const r of reqs) { const u = new URL(r.url ?? r, ORIGIN + "/").href; m.set(u, new Response("shell:" + u)); } },
    async match(req, opts) { const u = new URL(req.url ?? req, ORIGIN + "/").href; const key = opts?.ignoreSearch ? u.split("?")[0] : u; return m.get(key)?.clone(); },
    async put(req, res) { m.set(new URL(req.url ?? req, ORIGIN + "/").href, res); },
  });
  const ctx = {
    console, URL, Response, Promise, setTimeout,
    // a worker resolves relative URLs against its own location; node's Request does not
    Request: class extends Request { constructor(u, o) { super(typeof u === "string" ? new URL(u, ORIGIN + "/").href : u, o); } },
    location: { origin: ORIGIN, href: ORIGIN + "/sw.js" },
    registration: { scope: ORIGIN + "/" },
    caches: {
      async open(n) { if (!caches.has(n)) caches.set(n, new Map()); return mkCache(caches.get(n)); },
      async keys() { return [...caches.keys()]; },
      async delete(n) { return caches.delete(n); },
    },
    fetch: async (req) => { const u = new URL(req.url ?? req, ORIGIN + "/"); fetchLog.push(u.pathname); if (network[u.pathname] === "fail") throw new TypeError("net"); return new Response(network[u.pathname] ?? "net:" + u.pathname); },
    importScripts(src) { const n = src.replace("./", ""); if (!(n in ext)) throw new Error("NetworkError"); ext[n](ctx.self); imported.push(n); },
    skipWaiting: async () => { ctx.skipped = true; },
    clients: { claim: async () => { ctx.claimed = true; }, matchAll: async () => [{ postMessage: (m) => (ctx.posted ||= []).push(m) }] },
    serviceWorker: state ? { state } : undefined,
    addEventListener(t, f) { (listeners[t] ||= []).push(f); },
  };
  ctx.self = ctx;
  vm.createContext(ctx);
  vm.runInContext(SRC, ctx);
  const waits = [];
  const ev = (extra = {}) => ({ waitUntil: (p) => waits.push(Promise.resolve(p)), ...extra });
  return {
    ctx, listeners, store, caches, fetchLog, imported, waits,
    async install() { const e = ev(); listeners.install.forEach((f) => f(e)); await Promise.all(waits.splice(0)); },
    async activate() { const e = ev(); listeners.activate.forEach((f) => f(e)); await Promise.all(waits.splice(0)); },
    // returns {handled, res}
    async fetchEv(url, { method = "GET", mode = "cors" } = {}) {
      const request = Object.assign(new Request(url, { method: method === "POST" ? "POST" : "GET", body: method === "POST" ? "x" : undefined }), {});
      Object.defineProperty(request, "mode", { value: mode });
      let handled = false, res;
      const e = ev({ request, respondWith: (p) => { handled = true; res = Promise.resolve(p); } });
      listeners.fetch.forEach((f) => f(e));
      const r = handled ? await res : null;
      await Promise.all(waits.splice(0));
      return { handled, res: r };
    },
    dispatch(type, extra = {}) { const e = ev(extra); listeners[type]?.forEach((f) => f(e)); return e; },
  };
}

test("install precaches the whole shell and activates at once", async () => {
  const sw = makeSW();
  await sw.install();
  const cached = [...sw.store.keys()];
  for (const p of sw.ctx.NimbusSW.shell) assert.ok(cached.includes(new URL(p, ORIGIN + "/").href), p);
  assert.ok(sw.ctx.skipped);
});

test("activate drops old nimbus caches only, claims clients, tells pages", async () => {
  const sw = makeSW();
  sw.caches.set("nimbus-pwa-v0", new Map()); sw.caches.set("other-app", new Map());
  await sw.activate();
  assert.ok(!sw.caches.has("nimbus-pwa-v0")); assert.ok(sw.caches.has("other-app")); assert.ok(sw.caches.has("nimbus-pwa-v1"));
  assert.ok(sw.ctx.claimed); assert.equal(sw.ctx.posted[0].t, "sw-activated");
});

test("API, pairing and websocket paths are never cached or intercepted", async () => {
  const sw = makeSW();
  for (const p of ["/api/ticket", "/api/devices?x=1", "/pair", "/pair/status?id=1", "/ws?ticket=a"]) {
    const r = await sw.fetchEv(ORIGIN + p);
    assert.equal(r.handled, false, p);
  }
  const post = await sw.fetchEv(ORIGIN + "/api/share", { method: "POST" });
  assert.equal(post.handled, false);
  assert.equal((await sw.fetchEv("https://elsewhere.example/app.js")).handled, false, "cross-origin untouched");
});

test("shell files are served from cache first and refreshed in the background", async () => {
  const sw = makeSW({ network: { "/app.js": "NEW" } });
  await sw.install();
  const r = await sw.fetchEv(ORIGIN + "/app.js");
  assert.ok(r.handled);
  assert.match(await r.res.text(), /^shell:/);
  assert.ok(sw.fetchLog.includes("/app.js"), "revalidated");
  assert.equal(await sw.store.get(ORIGIN + "/app.js").clone().text(), "NEW");
});

test("offline: navigation falls back to the cached shell, other misses give 503", async () => {
  const sw = makeSW({ network: { "/index.html": "fail", "/": "fail", "/new.js": "fail" } });
  await sw.install();
  sw.store.delete(ORIGIN + "/"); // force the fallback path
  const nav = await sw.fetchEv(ORIGIN + "/#/talk?x=1", { mode: "navigate" });
  assert.ok(nav.handled);
  assert.match(await nav.res.text(), /index\.html/);
  const miss = await sw.fetchEv(ORIGIN + "/new.js");
  assert.equal(miss.res.status, 503);
});

test("route hook: first matching route answers (share target for part 8)", async () => {
  const sw = makeSW();
  sw.ctx.NimbusSW.route((req, url) => req.method === "POST" && url.pathname === "/share-target", async () => new Response("shared", { status: 200 }));
  const r = await sw.fetchEv(ORIGIN + "/share-target", { method: "POST" });
  assert.equal(await r.res.text(), "shared");
  sw.ctx.NimbusSW.route(() => { throw new Error("bad matcher"); }, () => new Response("x"));
  assert.ok(!(await sw.fetchEv(ORIGIN + "/api/ticket")).handled, "a throwing matcher does not break the worker");
});

test("share target without part 8 redirects home instead of failing", async () => {
  const sw = makeSW();
  const r = await sw.fetchEv(ORIGIN + "/share-target", { method: "POST" });
  assert.equal(r.res.status, 303);
  assert.equal(r.res.headers.get("location"), ORIGIN + "/#/home");
});

test("push and notification hooks reach registered handlers; a crashing handler is isolated", () => {
  const sw = makeSW();
  const calls = [];
  sw.ctx.NimbusSW.on("push", () => { throw new Error("boom"); });
  sw.ctx.NimbusSW.on("push", (e) => calls.push("push2"));
  sw.ctx.NimbusSW.on("notificationclick", (e) => calls.push("click:" + e.action));
  sw.dispatch("push");
  sw.dispatch("notificationclick", { action: "approve" });
  assert.deepEqual(calls, ["push2", "click:approve"]);
  const m = sw.dispatch("message", { data: { t: "skip-waiting" } });
  assert.ok(sw.ctx.skipped);
});

test("extension scripts share-sw.js and push-sw.js are imported when the worker first runs, each guarded", () => {
  const seen = [];
  const sw = makeSW({ state: "parsed", ext: { "share-sw.js": (s) => { seen.push("share"); s.NimbusSW.route(() => false, () => {}); }, "push-sw.js": (s) => { seen.push("push"); s.NimbusSW.on("push", () => {}); } } });
  assert.deepEqual(sw.imported, ["share-sw.js", "push-sw.js"]);
  assert.equal(sw.ctx.NimbusSW._hooks.routes.length, 1);
  assert.equal(sw.ctx.NimbusSW._hooks.handlers.push.length, 1);
});

test("a missing or throwing extension script does not stop the shell from working", async () => {
  const sw = makeSW({ ext: { "push-sw.js": () => { throw new Error("boom"); } } });
  assert.deepEqual(sw.imported, [], "share-sw.js missing, push-sw.js threw");
  await sw.install();
  assert.ok(sw.ctx.skipped, "install still completes");
});

test("version and cache name stay in step", () => {
  const sw = makeSW();
  assert.equal(sw.ctx.NimbusSW.version, "nimbus-pwa-v1");
});
