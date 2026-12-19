import test from "node:test";
import assert from "node:assert/strict";
import { register } from "../../src/ops/tabs.js";
import { makeApi, makeChrome, install } from "./helpers.mjs";

function setup(opts) {
  const c = install(makeChrome(opts));
  const api = makeApi();
  register(api);
  return { ...c, api };
}
const rejects = (p, code) => assert.rejects(p, (e) => e.code === code, "expected " + code);

test("registers the spec'd ops", () => {
  const { api } = setup();
  for (const n of ["navigate", "back", "forward", "reload", "reload_page", "switch_tab", "close_tab", "tabs", "windows", "wait_load", "screenshot", "open_tabs", "close_tabs", "wait_tabs"]) assert.ok(api.ops[n], n);
});

test("navigate adds http for localhost, waits for the new load, does not raise the window", async () => {
  const { api, calls, state } = setup();
  const r = await api.call("navigate", { url: "localhost:3000/x" });
  assert.equal(r.url, "http://localhost:3000/x");
  assert.equal(r.loaded, true);
  assert.equal(r.local, true);
  assert.equal(state.tabs[0].url, "http://localhost:3000/x");
  assert.ok(!calls.some((c) => c[0] === "windows.update"));
});

test("navigate does not return early on the previous page's complete status", async () => {
  const { api, state } = setup();
  state.loadDelay = 120;
  const t0 = Date.now();
  const r = await api.call("navigate", { url: "example.org" });
  assert.ok(Date.now() - t0 >= 100, "waited for the new load");
  assert.equal(r.status, "complete");
});

test("navigate wait:none returns at once; a slow page reports timedOut instead of throwing", async () => {
  const { api, state } = setup();
  state.loadDelay = 400;
  const fast = await api.call("navigate", { url: "example.org", wait: "none" });
  assert.equal(fast.requested, "https://example.org/");
  const slow = await api.call("navigate", { url: "example.net", ms: 50 });
  assert.equal(slow.timedOut, true);
  assert.equal(slow.loaded, false);
});

test("navigate newTab focuses the window only when asked", async () => {
  const { api, calls } = setup();
  const a = await api.call("navigate", { url: "example.org", newTab: true });
  assert.ok(a.tabId > 1);
  assert.ok(!calls.some((c) => c[0] === "windows.update"));
  await api.call("navigate", { url: "example.net", newTab: true, focus: true });
  assert.ok(calls.some((c) => c[0] === "windows.update" && c[2].focused));
});

test("navigate rejects javascript: and junk", async () => {
  const { api } = setup();
  await rejects(api.call("navigate", { url: "javascript:alert(1)" }), "blocked_by_policy");
  await rejects(api.call("navigate", { url: "no spaces here" }), "bad_args");
});

test("back with no history is a clear error", async () => {
  const { api, state } = setup();
  await rejects(api.call("back", {}), "unsupported");
  state.history = true;
  const r = await api.call("back", {});
  assert.equal(r.url, "https://example.com/prev");
});

test("switch_tab and close_tab validate ids", async () => {
  const { api, state } = setup();
  await rejects(api.call("switch_tab", { tab: 999 }), "no_tab");
  await rejects(api.call("switch_tab", { tab: "abc" }), "bad_args");
  await rejects(api.call("close_tab", { tab: 999 }), "no_tab");
  await rejects(api.call("close_tab", {}), "bad_args");              // only tab of the only window
  const t = await api.call("navigate", { url: "example.org", newTab: true });
  const r = await api.call("close_tab", { tab: t.tabId });
  assert.equal(r.closed, t.tabId);
  assert.equal(state.tabs.length, 1);
});

test("switch_tab focuses the window only on request", async () => {
  const { api, calls } = setup();
  const t = await api.call("navigate", { url: "example.org", newTab: true, active: false });
  await api.call("switch_tab", { tab: t.tabId });
  assert.ok(!calls.some((c) => c[0] === "windows.update"));
  await api.call("switch_tab", { tab: 1, focus: true });
  assert.ok(calls.some((c) => c[0] === "windows.update"));
});

test("tabs and windows keep v1 fields", async () => {
  const { api } = setup();
  const t = await api.call("tabs", {});
  assert.equal(t.tabs[0].id, 1);
  assert.equal(t.tabs[0].active, true);
  const w = await api.call("windows", {});
  assert.deepEqual([w[0].id, w[0].focused, w[0].title], [1, true, "Example"]);
});

test("reload with no page args reloads the extension (v1), with a tab reloads the page", async () => {
  const { api, calls } = setup();
  const r = await api.call("reload", {});
  assert.equal(r.reloading, "extension");
  await new Promise((r2) => setTimeout(r2, 150));
  assert.ok(calls.includes("runtime.reload"));
  await api.call("reload", { tab: 1 });
  assert.ok(calls.some((c) => c[0] === "reload"));
});

test("wait_load returns immediately for a loaded tab and Stop cancels a pending wait", async () => {
  const { api, state } = setup();
  const r = await api.call("wait_load", {});
  assert.equal(r.loaded, true);
  state.tabs[0].status = "loading";
  const p = api.call("wait_load", { ms: 20000 });
  setTimeout(() => api.hooks.onStop.forEach((f) => f()), 30);
  const t0 = Date.now();
  const res = await p;
  assert.ok(Date.now() - t0 < 2000);
  assert.equal(res.loaded, false);
});

test("screenshot refuses restricted pages and background tabs, captures the visible one", async () => {
  const { api, state, calls } = setup();
  const shot = await api.call("screenshot", {});
  assert.match(shot.image, /^data:image\/png/);
  assert.deepEqual(calls.find((c) => c[0] === "capture").slice(1, 2), [1]);
  state.tabs[0].url = "chrome://settings";
  await rejects(api.call("screenshot", {}), "restricted_page");
  state.tabs[0].url = "https://example.com/";
  const t = await api.call("navigate", { url: "example.org", newTab: true, active: false });
  await rejects(api.call("screenshot", { tab: t.tabId }), "not_visible");
  const ok = await api.call("screenshot", { tab: t.tabId, activate: true, format: "jpeg" });
  assert.equal(ok.mime, "image/jpeg");
});

test("open_tabs, find via tabs query, close_tabs 'opened'", async () => {
  const { api, state } = setup();
  const r = await api.call("open_tabs", { urls: ["example.org", "bad url", "example.net"] });
  assert.equal(r.tabs.length, 3);
  assert.equal(r.tabs[1].code, "bad_args");
  assert.equal(state.tabs.length, 3);
  const w = await api.call("wait_tabs", { tabs: [r.tabs[0].tabId, 4242] });
  assert.equal(w.tabs[1].status, "gone");
  const found = await api.call("tabs", { all: true, query: "example" });
  assert.equal(found.tabs.length, 3);
  const c = await api.call("close_tabs", { tabs: "opened" });
  assert.equal(c.closed.length, 2);
  assert.equal(state.tabs.length, 1);              // the user's own tab is untouched
  await rejects(api.call("open_tabs", { urls: [] }), "bad_args");
});
