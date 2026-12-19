import test from "node:test";
import assert from "node:assert/strict";
import { TabQueue } from "../../src/core/queue.js";
import { tick } from "./helpers.mjs";

test("exclusive ops on one tab run in order, one at a time", async () => {
  const q = new TabQueue(); const log = [];
  const run = async (name, ms) => { const rel = await q.acquire(1, "w"); log.push("s" + name); await tick(ms); log.push("e" + name); rel(); };
  await Promise.all([run("a", 15), run("b", 1), run("c", 1)]);
  assert.deepEqual(log, ["sa", "ea", "sb", "eb", "sc", "ec"]);
  assert.equal(q.size, 0);
});

test("reads share the lock, a write waits for them, later reads wait for the write", async () => {
  const q = new TabQueue(); const log = [];
  const r = async (n, ms) => { const rel = await q.acquire(1, "r"); log.push("rs" + n); await tick(ms); log.push("re" + n); rel(); };
  const w = async (n, ms) => { const rel = await q.acquire(1, "w"); log.push("ws" + n); await tick(ms); log.push("we" + n); rel(); };
  await Promise.all([r(1, 15), r(2, 15), w(1, 5), r(3, 1)]);
  assert.deepEqual(log.slice(0, 2), ["rs1", "rs2"]);
  assert.ok(log.indexOf("ws1") > log.indexOf("re1") && log.indexOf("ws1") > log.indexOf("re2"));
  assert.ok(log.indexOf("rs3") > log.indexOf("we1"));
});

test("different tabs do not block each other", async () => {
  const q = new TabQueue();
  const a = await q.acquire(1, "w");
  const b = await Promise.race([q.acquire(2, "w"), tick(50).then(() => null)]);
  assert.ok(b);
  a(); b();
});

test("an aborted waiter leaves the queue and does not wedge it", async () => {
  const q = new TabQueue();
  const first = await q.acquire(1, "w");
  const ac = new AbortController();
  const waiting = q.acquire(1, "w", ac.signal);
  const third = q.acquire(1, "w");
  ac.abort(new Error("nope"));
  await assert.rejects(waiting, /nope/);
  first();
  const rel = await Promise.race([third, tick(100).then(() => null)]);
  assert.ok(rel, "third got the lock");
  rel();
  assert.equal(q.size, 0);
});

test("release is idempotent", async () => {
  const q = new TabQueue();
  const rel = await q.acquire(1, "r");
  rel(); rel();
  const w = await Promise.race([q.acquire(1, "w"), tick(50).then(() => null)]);
  assert.ok(w); w();
});
