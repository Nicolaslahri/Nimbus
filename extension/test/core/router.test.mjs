import test from "node:test";
import assert from "node:assert/strict";
import { build, tick } from "./helpers.mjs";

const req = (op, args = {}, extra = {}) => ({ id: 1, v: 2, op, args, ...extra });

test("unknown op -> unsupported, lists the known ops", async () => {
  const { api } = await build();
  const out = await api.handle(req("nope"));
  assert.equal(out.ok, false); assert.equal(out.error.code, "unsupported"); assert.match(out.error.hint, /ping/);
});

test("v2 and v1 request shapes both reach the handler with args", async () => {
  const { api } = await build(); const seen = [];
  api.registerOp("echo", (args, ctx) => { seen.push([args, ctx.v, ctx.tabId]); return { got: args }; }, { kind: "read" });
  assert.deepEqual((await api.handle(req("echo", { a: 1 }))).result, { got: { a: 1 } });
  assert.deepEqual((await api.handle({ id: 2, op: "echo", n: 5, text: "hi" })).result, { got: { n: 5, text: "hi" } });
  assert.deepEqual(seen.map((s) => [s[1], s[2]]), [[2, 1], [1, 1]]);
});

test("timing is reported", async () => {
  const { api } = await build();
  api.registerOp("slow", async () => { await tick(20); return 1; });
  const out = await api.handle(req("slow"));
  assert.ok(out.timing.run_ms >= 15); assert.ok(out.timing.total_ms >= out.timing.run_ms);
});

test("explicit tab, window and default targeting", async () => {
  const { api } = await build({ tabs: [
    { id: 1, windowId: 1, active: true, url: "https://a.com/" },
    { id: 2, windowId: 1, active: false, url: "https://b.com/" },
    { id: 3, windowId: 2, active: true, url: "https://c.com/" }] });
  api.registerOp("which", (a, ctx) => ctx.tabId);
  assert.equal((await api.handle(req("which", {}, { tab: 2 }))).result, 2);
  assert.equal((await api.handle(req("which", { windowId: 2 }))).result, 3);
  assert.equal((await api.handle(req("which"))).result, 1);
  assert.equal((await api.handle(req("which", {}, { tab: 99 }))).error.code, "no_tab");
  assert.equal((await api.handle(req("which", {}, { tab: -1 }))).error.code, "bad_args");
});

test("no open tab -> no_tab", async () => {
  const { api } = await build({ tabs: [] });
  api.registerOp("which", (a, ctx) => ctx.tabId);
  assert.equal((await api.handle(req("which"))).error.code, "no_tab");
});

test("restricted pages: refused for reads/acts, allowed for nav and allowRestricted", async () => {
  const { api } = await build({ tabs: [{ id: 1, windowId: 1, active: true, url: "chrome://settings" }] });
  api.registerOp("read1", () => 1, { kind: "read" });
  api.registerOp("go", () => "went", { kind: "nav" });
  api.registerOp("pdf", () => "pdf", { kind: "read", allowRestricted: true });
  const r = await api.handle(req("read1"));
  assert.equal(r.error.code, "restricted_page"); assert.match(r.error.message, /browser-internal/);
  assert.equal((await api.handle(req("go"))).result, "went");
  assert.equal((await api.handle(req("pdf"))).result, "pdf");
});

test("ops without a tab never resolve one, but ctx.getTab works lazily", async () => {
  const { api } = await build({ tabs: [] });
  api.registerOp("free", async (a, ctx) => { try { await ctx.getTab(); } catch (e) { return e.code; } }, { needsTab: false });
  assert.equal((await api.handle(req("free"))).result, "no_tab");
});

test("acts on one tab never overlap; reads may", async () => {
  const { api } = await build(); const log = [];
  api.registerOp("act", async (a) => { log.push("s" + a.n); await tick(15); log.push("e" + a.n); }, { kind: "act", snap: false });
  api.registerOp("rd", async (a) => { log.push("rs" + a.n); await tick(15); log.push("re" + a.n); }, { kind: "read" });
  await Promise.all([api.handle(req("act", { n: 1 })), api.handle(req("act", { n: 2 }))]);
  assert.deepEqual(log, ["s1", "e1", "s2", "e2"]);
  log.length = 0;
  await Promise.all([api.handle(req("rd", { n: 1 })), api.handle(req("rd", { n: 2 }))]);
  assert.deepEqual(log.slice(0, 2), ["rs1", "rs2"]);
});

test("handler timeout -> timeout error, and the lock is freed", async () => {
  const { api } = await build();
  api.registerOp("hang", () => new Promise(() => {}), { kind: "act", snap: false });
  api.registerOp("ok", () => "fine", { kind: "act", snap: false });
  const out = await api.handle(req("hang", {}, { timeout: 250 }));
  assert.equal(out.error.code, "timeout"); assert.equal(out.error.retryable, true);
  assert.equal((await api.handle(req("ok"))).result, "fine");
});

test("stop aborts the running op and the queued ones with code stopped, and runs onStop hooks", async () => {
  const { api } = await build(); let hook = 0; let sawAbort = false;
  api.registerHook("onStop", () => { hook++; });
  api.registerOp("long", async (a, ctx) => { await new Promise((r) => ctx.signal.addEventListener("abort", () => { sawAbort = true; r(); })); return "late"; }, { kind: "act", snap: false });
  const a = api.handle(req("long")); const b = api.handle(req("long", {}, {}));
  await tick(10);
  const r = await api.stop("user");
  const [oa, ob] = await Promise.all([a, b]);
  assert.equal(oa.error.code, "stopped"); assert.equal(ob.error.code, "stopped");
  assert.equal(hook, 1); assert.equal(sawAbort, true); assert.equal(r.aborted, 2);
  assert.equal((await api.handle(req("ping"))).ok, true, "router works after stop");
});

test("runHooks('onStop') (daemon / safety stop) aborts in-flight ops too", async () => {
  const { api } = await build();
  api.registerOp("long", () => new Promise(() => {}), { kind: "act", snap: false });
  const a = api.handle(req("long")); await tick(5);
  await api.runHooks("onStop", { source: "daemon", reason: "x" });
  assert.equal((await a).error.code, "stopped");
});

test("an external abort signal (bridge) stops that one request", async () => {
  const { api } = await build(); const ac = new AbortController();
  api.registerOp("long", () => new Promise(() => {}), { kind: "act", snap: false });
  const p = api.handle(req("long"), { signal: ac.signal }); await tick(5); ac.abort();
  assert.equal((await p).error.code, "stopped");
});

test("beforeOp veto, and a crashing beforeOp fails closed", async () => {
  const { api } = await build();
  api.registerOp("click", () => "clicked", { kind: "act", snap: false });
  const off = api.registerHook("beforeOp", (ctx) => { throw new api.errors.NimbusError("site_readonly", "bank"); });
  const out = await api.handle(req("click")); assert.equal(out.error.code, "site_readonly");
  off();
  api.registerHook("beforeOp", () => { throw new TypeError("bug"); });
  const out2 = await api.handle(req("click")); assert.equal(out2.error.code, "blocked_by_policy"); assert.equal(out2.error.retryable, false);
});

test("beforeOp sees tab, url and op meta", async () => {
  const { api } = await build(); let c;
  api.registerHook("beforeOp", (ctx) => { c = ctx; });
  api.registerOp("x", () => 1, { kind: "sensitive", snap: false });
  await api.handle(req("x"));
  assert.equal(c.url, "https://example.com/"); assert.equal(c.meta.kind, "sensitive"); assert.equal(c.op, "x"); assert.equal(c.tabId, 1);
});

test("afterOp can rewrite the result (fencing); a crashing afterOp withholds the result", async () => {
  const { api } = await build();
  api.registerOp("text", () => ({ text: "SECRET" }));
  const off = api.registerHook("afterOp", (ctx, r) => (ctx.ok ? { text: `<<${r.text}>>` } : undefined));
  assert.deepEqual((await api.handle(req("text"))).result, { text: "<<SECRET>>" });
  off();
  api.registerHook("afterOp", () => { throw new Error("fence bug"); });
  const out = await api.handle(req("text"));
  assert.equal(out.ok, false); assert.equal(out.error.code, "blocked_by_policy");
  assert.equal(JSON.stringify(out).includes("SECRET"), false);
});

test("afterOp observers also see failures", async () => {
  const { api } = await build(); const seen = [];
  api.registerHook("afterOp", (ctx) => { seen.push([ctx.ok, ctx.error && ctx.error.code]); });
  api.registerOp("bad", () => { throw new api.errors.NimbusError("not_visible", "x"); });
  await api.handle(req("bad"));
  assert.deepEqual(seen, [[false, "not_visible"]]);
});

test("handler errors are mapped: chrome strings, duck-typed codes, unknown", async () => {
  const { api } = await build();
  api.registerOp("a", () => { throw new Error("Frame with ID 4 was removed."); });
  api.registerOp("b", () => { throw Object.assign(new Error("m"), { code: "blocked_by_overlay", hint: "close it" }); });
  api.registerOp("c", () => { throw new Error("weird"); });
  assert.equal((await api.handle(req("a"))).error.code, "frame_gone");
  const b = await api.handle(req("b")); assert.equal(b.error.code, "blocked_by_overlay"); assert.equal(b.error.hint, "close it");
  assert.equal((await api.handle(req("c"))).error.code, "internal");
});

test("stale snapshot: acts with a wrong, unknown or invalidated snap are refused; reads record the snap", async () => {
  const { api } = await build();
  api.registerOp("state", () => ({ snap: "s1", lines: [] }), { kind: "read" });
  api.registerOp("click", () => "ok", { kind: "act" });
  api.registerOp("click_free", () => "ok", { kind: "act", snap: false });
  assert.equal((await api.handle(req("click", {}, { snap: "s1" }))).error.code, "stale_snapshot");   // never read
  await api.handle(req("state"));
  assert.equal((await api.handle(req("click", {}, { snap: "s1" }))).result, "ok");
  assert.equal((await api.handle(req("click", {}, { snap: "s0" }))).error.code, "stale_snapshot");
  assert.equal((await api.handle(req("click"))).result, "ok", "no snap given: not checked");
  assert.equal((await api.handle(req("click_free", {}, { snap: "zzz" }))).result, "ok");
  api.snapshots.invalidate(1);
  assert.equal((await api.handle(req("click", {}, { snap: "s1" }))).error.code, "stale_snapshot");
});

test("a nav op invalidates the tab's snapshot", async () => {
  const { api } = await build();
  api.registerOp("state", () => ({ snap: "s1" }));
  api.registerOp("click", () => "ok", { kind: "act" });
  api.registerOp("go", () => ({ url: "x" }), { kind: "nav" });
  await api.handle(req("state"));
  await api.handle(req("go"));
  assert.equal((await api.handle(req("click", {}, { snap: "s1" }))).error.code, "stale_snapshot");
});

test("tab navigation events invalidate the snapshot and reach onTabEvent hooks", async () => {
  const { api, chrome, core } = await build({ wire: true }); const evs = [];
  api.registerHook("onTabEvent", (e) => { evs.push(e.type); });
  api.registerOp("state", () => ({ snap: "s1" }));
  api.registerOp("click", () => "ok", { kind: "act" });
  await api.handle(req("state"));
  chrome.tabs.onUpdated.fire(1, { status: "loading", url: "https://x.com/" }, { id: 1, url: "https://x.com/" });
  await tick(5);
  assert.ok(evs.includes("navigated"));
  assert.equal((await api.handle(req("click", {}, { snap: "s1" }))).error.code, "stale_snapshot");
  chrome.tabs.onRemoved.fire(1, {});
  await tick(1);
  assert.ok(evs.includes("removed"));
});

test("ctx.call runs sub-ops inside the parent's lock (no deadlock), skips afterOp, and surfaces errors", async () => {
  const { api } = await build(); const fenced = [];
  api.registerHook("afterOp", (ctx, r) => { fenced.push(ctx.op); return r; });
  api.registerOp("click", (a) => ({ clicked: a.n }), { kind: "act", snap: false });
  api.registerOp("boom", () => { throw new api.errors.NimbusError("not_visible", "off screen"); }, { kind: "act", snap: false });
  api.registerOp("batch", async (a, ctx) => {
    const res = [];
    for (const o of a.ops) {
      try { res.push({ ok: true, result: await ctx.call(o.op, o.args) }); } catch (e) { res.push({ ok: false, code: e.code }); if (a.stop_on_error) break; }
    }
    return { res };
  }, { kind: "act", snap: false });
  const out = await api.handle(req("batch", { ops: [{ op: "click", args: { n: 1 } }, { op: "boom" }, { op: "click", args: { n: 3 } }] }));
  assert.deepEqual(out.result.res, [{ ok: true, result: { clicked: 1 } }, { ok: false, code: "not_visible" }, { ok: true, result: { clicked: 3 } }]);
  assert.deepEqual(fenced, ["batch"]);
});

test("v1 'reload' means reload the extension, v2 'reload' is the tab op", async () => {
  const { api, chrome } = await build(); let tabReload = 0;
  api.registerOp("reload", () => { tabReload++; return {}; }, { kind: "nav" });
  const v1 = await api.handle({ id: 0, op: "reload" });
  assert.equal(v1.ok, true); assert.equal(v1.result.reloading, true);
  await tick(150); assert.equal(chrome._reloaded, true); assert.equal(tabReload, 0);
  await api.handle(req("reload")); assert.equal(tabReload, 1);
});

test("reload_extension (what the daemon asks for when the files on disk changed) replies, then reloads once", async () => {
  const { api, chrome } = await build();
  const out = await api.handle(req("reload_extension"));
  assert.equal(out.ok, true); assert.equal(out.result.reloading, true);
  assert.equal(chrome._reloaded, undefined, "the reply goes out before the reload");
  await tick(150); assert.equal(chrome._reloaded, true);
});

test("builtin ops: ping, caps, status", async () => {
  const { api } = await build();
  assert.equal((await api.handle(req("ping"))).result.pong, true);
  const caps = (await api.handle(req("caps"))).result;
  assert.equal(caps.protocol, 2); assert.equal(caps.version, "9.9.9");
  for (const n of ["ping", "caps", "stop", "status", "reload_extension"]) assert.ok(caps.ops.some((o) => o.name === n), n);
  assert.deepEqual(caps.degraded, []);
  assert.equal((await api.handle(req("status"))).result.inflight.length >= 1, true);   // itself
});

test("a bad request object -> bad_args", async () => {
  const { api } = await build();
  const out = await api.handle(null);
  assert.equal(out.ok, false); assert.equal(out.error.code, "bad_args");
});

test("timeout is clamped", async () => {
  const { api } = await build();
  api.registerOp("fast", () => 1);
  assert.equal((await api.handle(req("fast", {}, { timeout: 1 }))).ok, true);
});
