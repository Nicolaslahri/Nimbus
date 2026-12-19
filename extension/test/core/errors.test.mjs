import test from "node:test";
import assert from "node:assert/strict";
import { NimbusError, CODES, fromChrome, toWire } from "../../src/core/errors.js";

test("all protocol error codes exist", () => {
  for (const c of ["restricted_page", "no_tab", "stale_ref", "stale_snapshot", "not_visible", "blocked_by_overlay", "frame_gone", "timeout", "blocked_by_policy", "needs_confirm", "site_readonly", "stopped", "bad_args", "unsupported", "internal"]) assert.ok(CODES.includes(c), c);
});

test("NimbusError carries hint and retryable defaults", () => {
  const e = new NimbusError("stale_snapshot", "x");
  assert.equal(e.retryable, true);
  assert.ok(e.hint);
  assert.equal(new NimbusError("blocked_by_policy", "x").retryable, false);
  assert.equal(new NimbusError("bogus", "x").code, "internal");
});

test("toWire shapes any thrown value", () => {
  assert.deepEqual(Object.keys(toWire(new NimbusError("no_tab", "gone"))).sort(), ["code", "hint", "message", "retryable"]);
  assert.equal(toWire(new Error("boom")).code, "internal");
  assert.equal(toWire("str").message, "str");
  assert.equal(toWire({ code: "stale_ref", message: "m" }).code, "stale_ref");   // duck-typed (ops/util.js errors)
});

test("fromChrome maps chrome.* error strings", () => {
  const m = (s, ctx) => fromChrome(new Error(s), ctx).code;
  assert.equal(m("No tab with id: 5."), "no_tab");
  assert.equal(m("The tab was closed."), "no_tab");
  assert.equal(m("Frame with ID 3 was removed."), "frame_gone");
  assert.equal(m("The extensions gallery cannot be scripted."), "restricted_page");
  assert.equal(m("Cannot access a chrome:// URL"), "restricted_page");
  assert.equal(m("Cannot access contents of url \"https://x.com/\". Extension manifest must request permission to access this host."), "restricted_page");
  assert.equal(m("Could not establish connection. Receiving end does not exist."), "frame_gone");
  assert.equal(m("element 4 is gone; read the page again"), "stale_ref");
  assert.equal(m("whatever"), "internal");
  assert.equal(m("Tabs cannot be edited right now (user may be dragging a tab)."), "internal");
});

test("no host permission error explains how to fix it and keeps the reason", () => {
  const e = fromChrome(new Error("Cannot access contents of the page. Extension manifest must request permission to access the respective host."), { url: "" });
  assert.equal(e.code, "restricted_page");
  assert.equal(e.detail.reason, "no_host_permission");
  assert.match(e.hint, /grant|access/i);
});

test("fromChrome keeps NimbusError and duck-typed errors untouched", () => {
  const a = new NimbusError("timeout", "t");
  assert.equal(fromChrome(a), a);
  const d = Object.assign(new Error("m"), { code: "not_visible" });
  assert.equal(fromChrome(d), d);
});
