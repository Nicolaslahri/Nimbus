import test from "node:test";
import assert from "node:assert/strict";
import { createRegistry, normalizeMeta, HOOK_KINDS } from "../../src/registry.js";

test("meta defaults: reads share, acts are exclusive and snapshot-checked, nav may run on restricted pages", () => {
  assert.deepEqual(normalizeMeta({ kind: "read" }), { kind: "read", needsTab: true, frames: false, timeout: undefined, allowRestricted: false, snap: false, lock: "shared" });
  const act = normalizeMeta({ kind: "act" });
  assert.equal(act.lock, "exclusive"); assert.equal(act.snap, true);
  assert.equal(normalizeMeta({ kind: "nav" }).allowRestricted, true);
  assert.equal(normalizeMeta({ kind: "nope" }).kind, "act");   // security: an op with no valid kind is policed as an acting op, never as a free read
  assert.equal(normalizeMeta().kind, "act");
  assert.equal(normalizeMeta({ kind: "act", snap: false }).snap, false);
  assert.equal(normalizeMeta({ needsTab: false }).needsTab, false);
});

test("registering the same op twice keeps the last and records the conflict", () => {
  const r = createRegistry();
  r.registerOp("x", () => 1); r.registerOp("x", () => 2);
  assert.equal(r.getOp("x").handler(), 2);
  assert.deepEqual(r.conflicts, ["x"]);
});

test("registerOp validates input", () => {
  const r = createRegistry();
  assert.throws(() => r.registerOp("", () => 1), TypeError);
  assert.throws(() => r.registerOp("a", "no"), TypeError);
  assert.throws(() => r.registerHook("bogus", () => {}), TypeError);
});

test("hooks run in registration order; chain passes the value; notify survives a throwing hook", async () => {
  const r = createRegistry(); const seen = [];
  r.registerHook("afterOp", (c, v) => { seen.push("a"); return v + 1; });
  r.registerHook("afterOp", (c, v) => { seen.push("b"); return undefined; });
  r.registerHook("afterOp", (c, v) => { seen.push("c"); return v * 10; });
  assert.equal(await r.chainHooks("afterOp", {}, 1), 20);
  assert.deepEqual(seen, ["a", "b", "c"]);
  const n = []; r.registerHook("onStop", () => { throw new Error("x"); }); r.registerHook("onStop", () => n.push(1));
  await r.notify("onStop", {});
  assert.deepEqual(n, [1]);
});

test("hook unregister function works; all documented hook kinds exist", () => {
  const r = createRegistry(); const off = r.registerHook("beforeOp", () => {});
  assert.equal(r.getHooks("beforeOp").length, 1); off(); assert.equal(r.getHooks("beforeOp").length, 0);
  for (const k of ["beforeOp", "afterOp", "onStop", "onTabEvent", "onStartup", "onStatus"]) assert.ok(HOOK_KINDS.includes(k));
});

test("listOps lists name and meta", () => {
  const r = createRegistry(); r.registerOp("click", () => 1, { kind: "act" });
  assert.deepEqual(r.listOps().map((o) => [o.name, o.kind]), [["click", "act"]]);
});
