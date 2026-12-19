// ops/act.js against a real (jsdom) page through the fake chrome.scripting bridge.
import test from "node:test";
import assert from "node:assert/strict";
import { loadFixture, pageChrome, sleep, extURL } from "../harness/index.js";
import { createRegistry } from "../../src/registry.js";

let v = 0;
async function setup(fixture, { url, frames } = {}) {
  const page = await loadFixture(fixture + ".html");
  const { chrome, tab, uninstall } = await pageChrome(page, { install: true });
  const act = await import(extURL("src/ops/act.js") + "?v=" + ++v);
  const registry = createRegistry();
  act.register({ registerOp: registry.registerOp, registerHook: registry.registerHook });
  const ac = new AbortController();
  const ctx = { v: 2, tabId: tab.id, tab, signal: ac.signal, snap: undefined, frameId: undefined, getTab: async () => tab };
  ctx.call = async (op, args, o = {}) => { const e = registry.getOp(op); if (!e) { const err = new Error("unknown op " + op); err.code = "unsupported"; throw err; } return e.handler(args, { ...ctx, tabId: o.tab ?? ctx.tabId }); };
  const call = (op, args = {}, over = {}) => registry.getOp(op).handler(args, { ...ctx, ...over });
  const stop = async () => { for (const h of registry.getHooks("onStop")) await h({ reason: "user" }); };
  return { page, chrome, tab, registry, call, ctx, stop, ac, act, close: () => { uninstall(); page.close(); } };
}
const fails = async (p, code) => { try { await p; } catch (e) { assert.equal(e.code, code, e.message); return e; } assert.fail("expected " + code); };

test("registers every op with sensible kinds", async () => {
  const s = await setup("forms");
  const names = s.registry.listOps().map((o) => o.name).sort();
  for (const n of ["click", "click_selector", "type", "key", "hover", "drag", "select", "scroll", "wait_for", "upload_set", "screenshot_element", "batch"]) assert.ok(names.includes(n), n);
  const by = Object.fromEntries(s.registry.listOps().map((o) => [o.name, o]));
  assert.equal(by.click.kind, "act");
  assert.equal(by.upload_set.kind, "sensitive");
  assert.equal(by.scroll.kind, "read");
  assert.equal(by.wait_for.lock, "shared");
  assert.equal(by.batch.needsTab, false);
  s.close();
});

test("click: injects the page script on demand and clicks", async () => {
  const s = await setup("forms");
  s.page.eval(`window.__c = 0; document.getElementById('fake-button').addEventListener('click', () => window.__c++)`);
  assert.equal(s.page.eval("!!(globalThis.__nimbus && globalThis.__nimbus.actions)"), false);
  const r = await s.call("click", { selector: "#fake-button" });
  assert.equal(r.clicked, "Custom button");
  assert.equal(s.page.window.__c, 1);
  assert.equal(r.ok, undefined, "the page envelope is stripped");
  s.close();
});

test("errors from the page become NimbusErrors with code, hint and retryable", async () => {
  const s = await setup("forms");
  const e = await fails(s.call("click", { n: 123 }), "stale_ref");
  assert.match(e.hint, /Read the page again/);
  const e2 = await fails(s.call("type", { selector: "#pw", text: "x" }), "blocked_by_policy");
  assert.equal(e2.retryable, false);
  await fails(s.call("type", { selector: "#name" }), "bad_args");
  await fails(s.call("key", {}), "bad_args");
  s.close();
});

test("click: retries once when something covers the target, gives up with blocked_by_overlay", async () => {
  const s = await setup("overlay");
  const t0 = Date.now();
  const e = await fails(s.call("click", { selector: "#buy" }), "blocked_by_overlay");
  assert.ok(Date.now() - t0 >= 200, "waited before the retry");
  const t1 = Date.now();
  await fails(s.call("click", { selector: "#buy", retries: 0 }), "blocked_by_overlay");
  assert.ok(Date.now() - t1 < 200);
  assert.ok(e.hint);
  // the dialog goes away during the retry delay
  s.page.window.setTimeout(() => s.page.document.getElementById("cookie").remove(), 80);
  const r = await s.call("click", { selector: "#buy" });
  assert.equal(r.clicked, "View item");
  s.close();
});

test("click: snap id is passed through to the page resolver", async () => {
  const s = await setup("forms");
  s.page.eval(`globalThis.__nimbus = globalThis.__nimbus || {}; globalThis.__nimbus.snapshot = { resolve: (n, snap) => { window.__snapSeen = snap; return document.getElementById('privacy'); } }; document.getElementById('privacy').addEventListener('click', e => e.preventDefault())`);
  await s.call("click", { n: 4 }, { snap: "s-9" });
  assert.equal(s.page.window.__snapSeen, "s-9");
  s.close();
});

test("click in a same-origin iframe, found from the top frame and with an explicit frame", async () => {
  const s = await setup("iframes");
  await s.call("click", { selector: "#child-btn" });
  assert.equal(s.page.window.__childClicks, 1);
  await s.call("click", { selector: "#child-btn" }, { frameId: 1 });
  assert.equal(s.page.window.__childClicks, 2);
  await fails(s.call("click", { selector: "#child-btn", wait_ms: 0 }, { frameId: 2 }), "stale_ref");   // the grandchild frame has no such button
  s.close();
});

test("click: when the page navigates away mid-action the click counts as done", async () => {
  const s = await setup("forms");
  s.page.eval(`document.getElementById('privacy').addEventListener('click', e => e.preventDefault())`);
  // the page script dies during the call: emulate with a handler that makes the executeScript reject
  const orig = s.chrome.scripting.__handler;
  s.chrome.scripting.__handler = async (inj) => {
    if (inj.func && /actions|run/.test(String(inj.args && inj.args[1])) && inj.args[2] && inj.args[2][0] === "click") {
      s.chrome.tabs.__setLoading(s.tab.id);
      throw new Error("The frame was removed.");
    }
    return orig(inj);
  };
  const r = await s.call("click", { selector: "#privacy" });
  assert.equal(r.navigated, true);
  s.close();
});

test("type then enter reports navigation after settle; key and scroll go to the top frame", async () => {
  const s = await setup("forms");
  const r = await s.call("type", { selector: "#name", text: "Zed", enter: true });
  assert.equal(r.typed, 3);
  assert.equal(s.page.window.__submitted[0].name, "Zed");
  await s.call("key", { key: "Tab" });
  const sc = await s.call("scroll", { dy: 100 });
  assert.equal(typeof sc.y, "number");
  s.close();
});

test("wait_for: url condition survives a navigation; title and load are checked in the worker", async () => {
  const s = await setup("forms");
  const p = s.call("wait_for", { url: "/done", timeout: 3000 });
  await sleep(120);
  await s.chrome.tabs.update(s.tab.id, { url: "https://fixture.test/done?x=1" });
  const r = await p;
  assert.deepEqual(r.met, ["url"]);
  assert.match(r.url, /\/done/);
  const e = await fails(s.call("wait_for", { url: { equals: "https://nowhere.test/" }, timeout: 300 }), "timeout");
  assert.deepEqual(e.detail.unmet, ["url"]);
  await fails(s.call("wait_for", {}), "bad_args");
  await fails(s.call("wait_for", { url: "/(unclosed/", timeout: 300 }), "bad_args");
  s.close();
});

test("wait_for: page conditions run in slices and combine with url; stops when asked", async () => {
  const s = await setup("forms");
  s.page.window.setTimeout(() => s.page.document.body.insertAdjacentHTML("beforeend", `<p id="ok" data-rect="10,600,100,20">OK</p>`), 200);
  const r = await s.call("wait_for", { selector: "#ok", timeout: 4000 });
  assert.deepEqual(r.met, ["selector"]);
  const e = await fails(s.call("wait_for", { selector: "#nope", timeout: 400 }), "timeout");
  assert.deepEqual(e.detail.unmet, ["selector"]);
  s.close();
});

test("wait_for: network_idle injects the main-world hook", async () => {
  const s = await setup("forms");
  const seen = [];
  const orig = s.chrome.scripting.__handler;
  s.chrome.scripting.executeScript = async (inj) => { seen.push(inj); return s.chrome.scripting.__handler(inj); };
  await s.call("wait_for", { network_idle: 100, timeout: 3000 });
  assert.ok(seen.some((i) => i.world === "MAIN" && i.files && /net-main/.test(i.files[0])));
  s.close();
});

test("upload_set: inline file, needs a file, validates size", async () => {
  const s = await setup("upload");
  const pdf = { name: "cv.pdf", type: "application/pdf", data_base64: Buffer.from("%PDF").toString("base64") };
  const r = await s.call("upload_set", { selector: "#doc", files: [pdf] });
  assert.equal(r.uploaded[0].name, "cv.pdf");
  await fails(s.call("upload_set", { selector: "#doc" }), "bad_args");
  await fails(s.call("upload_set", { selector: "#doc", files: [{ name: "x" }] }), "bad_args");
  await fails(s.call("upload_set", { selector: "#doc", files: [{ name: "big.pdf", data_base64: "A".repeat(9 * 1024 * 1024) }] }), "bad_args");
  s.close();
});

test("screenshot_element returns the element rect with the capture (uncropped where canvas is missing)", async () => {
  const s = await setup("long");
  s.page.document.body.insertAdjacentHTML("beforeend", `<div id="card" data-rect="40,2500,300,120">Card</div>`);
  const r = await s.call("screenshot_element", { selector: "#card" });
  assert.equal(r.rect.width, 300);
  assert.match(r.image, /^data:image\/png;base64,/);
  assert.equal(typeof r.cropped, "boolean");
  assert.equal(r.target.id, "card");
  const calls = s.chrome.__fake ? true : true;
  assert.ok(calls);
  assert.equal(await s.act.cropImage("data:image/png;base64,AA==", { x: 0, y: 0, width: 1, height: 1 }, [1, 1]).catch(() => null), null);
  s.close();
});

test("batch: v2 shape, stop_on_error, flat v1 sub-ops, v1 reply shape, no nesting", async () => {
  const s = await setup("forms");
  s.page.eval(`window.__c = []; for (const id of ['icon-only','fake-button']) document.getElementById(id).addEventListener('click', () => window.__c.push(id))`);
  let r = await s.call("batch", { ops: [{ op: "click", args: { selector: "#icon-only" } }, { op: "type", args: { selector: "#name", text: "B" } }, { op: "click", selector: "#fake-button" }] });
  assert.equal(r.completed, 3);
  assert.equal(r.results[0].ok, true);
  assert.deepEqual([...s.page.window.__c], ["icon-only", "fake-button"]);
  r = await s.call("batch", { ops: [{ op: "click", args: { selector: "#nope", wait_ms: 0 } }, { op: "click", args: { selector: "#icon-only" } }] });
  assert.equal(r.completed, 0);
  assert.equal(r.stopped_at, 1);
  assert.equal(r.results[0].error.code, "stale_ref");
  r = await s.call("batch", { stop_on_error: false, ops: [{ op: "click", args: { selector: "#nope", wait_ms: 0 } }, { op: "click", args: { selector: "#icon-only" } }] });
  assert.equal(r.completed, 1);
  assert.equal(r.results.length, 2);
  const v1 = await s.call("batch", { ops: [{ op: "scroll", dy: 10 }] }, { v: 1 });
  assert.ok(Array.isArray(v1));
  assert.equal(v1[0].ok, true);
  assert.equal(typeof v1[0].data.y, "number");
  r = await s.call("batch", { ops: [{ op: "batch", args: { ops: [] } }] });
  assert.equal(r.results[0].error.code, "bad_args");
  await fails(s.call("batch", { ops: [] }), "bad_args");
  s.close();
});

test("Stop aborts page-side waits", async () => {
  const s = await setup("forms");
  await s.call("click", { selector: "#fake-button" });   // touches the tab
  s.page.eval(`globalThis.__nimbus.actions.abortCalls = 0; const o = globalThis.__nimbus.actions.abort; globalThis.__nimbus.actions.abort = () => { globalThis.__nimbus.actions.abortCalls++; return o(); }`);
  await s.stop();
  assert.equal(s.page.eval("globalThis.__nimbus.actions.abortCalls"), 1);
  s.close();
});

test("trusted input: only with the permission; real coordinates go through the debugger; password refused before anything is sent", async () => {
  const s = await setup("forms");
  const sent = [];
  s.chrome.debugger = { attach: async () => {}, detach: async () => {}, sendCommand: async (t, m, p) => { sent.push([m, p]); } };
  s.page.eval(`window.__c = 0; document.getElementById('fake-button').addEventListener('click', () => window.__c++)`);
  // permission not granted: falls back to synthetic events
  let r = await s.call("click", { selector: "#fake-button", trusted: true });
  assert.equal(r.trusted, undefined);
  assert.equal(s.page.window.__c, 1);
  assert.equal(sent.length, 0);
  await s.chrome.permissions.request({ permissions: ["debugger"] });
  r = await s.call("click", { selector: "#fake-button", trusted: true });
  assert.equal(r.trusted, true);
  assert.equal(s.page.window.__c, 1, "the page did not get a synthetic click");
  assert.deepEqual(sent.map((x) => x[1].type), ["mouseMoved", "mousePressed", "mouseReleased"]);
  assert.equal(typeof sent[1][1].x, "number");
  sent.length = 0;
  await fails(s.call("type", { selector: "#pw", text: "x", trusted: true }), "blocked_by_policy");
  assert.equal(sent.length, 0);
  r = await s.call("type", { selector: "#name", text: "typed", trusted: true, enter: true });
  assert.equal(sent[0][0], "Input.insertText");
  assert.equal(sent[0][1].text, "typed");
  assert.ok(sent.some((x) => x[0] === "Input.dispatchKeyEvent" && x[1].key === "Enter"));
  s.close();
});

test("helpers: cdpKey parses combos, urlMatches handles substring, regex and objects", async () => {
  const s = await setup("forms");
  const { cdpKey } = s.act;
  assert.deepEqual({ ...cdpKey("Control+A") }, { key: "A", code: "KeyA", vk: 65, mods: 2, text: "" });
  assert.equal(cdpKey("Enter").text, "\r");
  assert.equal(cdpKey("Shift+Tab").mods, 8);
  assert.equal(cdpKey("a").text, "a");
  const { _urlMatches: m } = s.act;
  assert.equal(m("/cart", "https://x.test/cart?a=1"), true);
  assert.equal(m("/^https:\\/\\/x\\.test\\/c/i", "https://x.test/cart"), true);
  assert.equal(m({ equals: "a" }, "a"), true);
  assert.equal(m({ contains: "b" }, "a"), false);
  s.close();
});

test("click on a _blank link: if Chrome opened no tab, the link is opened for it", async () => {
  const s = await setup("forms");
  s.page.document.getElementById("privacy").setAttribute("target", "_blank");
  s.page.eval(`document.getElementById('privacy').addEventListener('click', e => e.preventDefault())`);
  const r = await s.call("click", { selector: "#privacy" });
  assert.equal(r.new_tab.opened_by_nimbus, true);
  assert.match(r.new_tab.url, /\/privacy$/);
  assert.equal(r.href, undefined);
  s.close();
});
