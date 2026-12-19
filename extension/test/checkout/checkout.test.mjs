// The universal checkout module against a real (jsdom) page: on-demand injection, frame routing, origin re-checks and the
// relay to the wallet. The content scripts themselves are covered in extension/checkout/tests.
import test from "node:test";
import assert from "node:assert/strict";
import { loadHTML, pageChrome, installChrome } from "../harness/index.js";
import { register as registerWallet } from "../../src/wallet/index.js";
import { register, FILES } from "../../src/checkout/index.js";

const SHOP = "https://www.shop.test";
const PAGE = `<body><form action="/s"><label>Search <input id="q" name="q" type="search" data-rect="10,10,200,30"></label>
<label>Password <input id="pw" type="password" value="hunter2hunter2" data-rect="10,50,200,30"></label>
<button id="go" type="button" data-rect="10,90,100,30">Apply</button></form></body>`;

async function boot(html = PAGE, url = SHOP + "/cart") {
  const page = await loadHTML(html, { url });
  const { chrome, tab } = await pageChrome(page);
  chrome.runtime.connectNative = () => { throw new Error("no native host in this test"); };
  const un = installChrome(chrome);
  const ops = {}, hooks = {};
  const api = { registerOp: (n, h, m) => { ops[n] = { h, m }; }, registerHook: (k, f) => { (hooks[k] ||= []).push(f); }, errors: {}, log() {} };
  registerWallet(api);
  register(api);
  const ctx = { getTab: async () => chrome.tabs.get ? chrome.tabs.get(tab.id) : tab, tabId: tab.id };
  const call = async (op, args = {}) => JSON.parse(JSON.stringify(await ops[op].h(args, ctx)));
  return { page, chrome, tab, ops, hooks, call, close() { un(); page.close(); } };
}

test("registers the three ops on the router, each needing a tab", async () => {
  const b = await boot();
  assert.deepEqual(Object.keys(b.ops).filter((n) => n.startsWith("checkout_")).sort(), ["checkout_act", "checkout_observe", "checkout_settle"]);
  for (const n of ["checkout_observe", "checkout_act", "checkout_settle"]) assert.equal(b.ops[n].m.needsTab, true, n);
  assert.equal(b.ops.checkout_act.m.kind, "act");
  assert.equal(b.ops.checkout_observe.m.kind, "read");
  b.close();
});

test("the content scripts all exist and none is declared in the manifest (injected on demand only)", async () => {
  const fs = await import("node:fs");
  const m = JSON.parse(fs.readFileSync(new URL("../../manifest.json", import.meta.url), "utf8"));
  assert.equal(m.content_scripts, undefined);
  for (const f of FILES) assert.ok(fs.existsSync(new URL("../../" + f, import.meta.url)), f);
});

test("observe injects the scripts, merges the frames and never reports a field value", async () => {
  const b = await boot();
  const r = await b.call("checkout_observe");
  assert.equal(r.graph.url_origin, SHOP);
  assert.equal(r.graph.source, "dom");
  assert.ok(r.graph.nodes.length >= 3, "found the fields and the button");
  assert.ok(r.graph.nodes.every((n) => n.frame_origin === SHOP));
  assert.ok(!JSON.stringify(r).includes("hunter2"), "a typed secret never leaves the page");
  b.close();
});

test("act: a node id the engine never saw is refused, then fills a plain field in the frame the node lives in", async () => {
  const b = await boot();
  const q = "x";
  await assert.rejects(b.call("checkout_act", { action: { op: "fill_intent", nid: "no-frame-prefix", text: q } }), (e) => e.code === "stale_snapshot");
  await assert.rejects(b.call("checkout_act", { action: { op: "fill_intent", nid: "f9|#q", text: q } }), (e) => e.code === "frame_gone" || e.code === "stale_snapshot");
  const r = await b.call("checkout_observe");
  const node = r.graph.nodes.find((n) => n.input_type === "search" || /search/i.test(n.label || ""));
  assert.ok(node, "the search box is in the graph");
  const out = await b.call("checkout_act", { action: { op: "fill_intent", nid: node.nid, text: "milk 1 litre", role: "search" }, expect: { frame_origin: SHOP, top_origin: SHOP } });
  assert.equal(out.ok, true, JSON.stringify(out));
  assert.equal(b.page.document.getElementById("q").value, "milk 1 litre");
  b.close();
});

test("act: refused when the page's origin is not the one the engine saw", async () => {
  const b = await boot();
  const r = await b.call("checkout_observe");
  const node = r.graph.nodes.find((n) => /search/i.test(n.label || "") || n.input_type === "search");
  await assert.rejects(b.call("checkout_act", { action: { op: "fill_intent", nid: node.nid, text: "x" }, expect: { frame_origin: "https://evil.test", top_origin: SHOP } }), (e) => e.code === "frame_gone");
  await assert.rejects(b.call("checkout_act", { action: { op: "fill_intent", nid: node.nid, text: "x" }, expect: { top_origin: "https://evil.test" } }), (e) => e.code === "frame_gone");
  assert.equal(b.page.document.getElementById("q").value, "");
  b.close();
});

test("act: a secret field takes no intent text, and the reply is only a code", async () => {
  const b = await boot();
  const r = await b.call("checkout_observe");
  const pw = r.graph.nodes.find((n) => n.is_password);
  assert.ok(pw);
  const out = await b.call("checkout_act", { action: { op: "fill_intent", nid: pw.nid, text: "abc" } });
  assert.equal(out.ok, false);
  assert.deepEqual(Object.keys(out.error), ["code"]);
  assert.equal(b.page.document.getElementById("pw").value, "hunter2hunter2");
  b.close();
});

test("settle answers settled", async () => {
  const b = await boot();
  await b.call("checkout_observe");
  const r = await b.call("checkout_settle", { quiet_ms: 20, timeout_ms: 400 });
  assert.equal(r.settled, true);
  b.close();
});

// ---- the relay from the content scripts

function fire(chrome, msg, sender) {
  return new Promise((resolve) => {
    let handled = false;
    for (const fn of chrome.runtime.onMessage.listeners.slice()) {
      const r = fn(msg, sender, (v) => resolve(v));
      if (r === true) handled = true;
    }
    if (!handled) setTimeout(() => resolve(undefined), 20);
  });
}

test("relay: network_idle is answered 'unknown'; messages from other extensions or the wrong namespace are ignored", async () => {
  const b = await boot();
  const own = { id: b.chrome.runtime.id, tab: { id: b.tab.id }, frameId: 0 };
  assert.deepEqual(await fire(b.chrome, { ns: "nimbus.checkout.bg", type: "network_idle" }, own), { idle: true, known: false });
  assert.equal(await fire(b.chrome, { ns: "nimbus.checkout.bg", type: "network_idle" }, { id: "someone-else", tab: { id: b.tab.id } }), undefined);
  assert.equal(await fire(b.chrome, { ns: "other", type: "deliver" }, own), undefined);
  b.close();
});

test("relay: a value is refused without a navigation ticket, without the wallet, and for the card security code", async () => {
  const b = await boot();
  const own = { id: b.chrome.runtime.id, tab: { id: b.tab.id }, frameId: 0 };
  const nonce = "n".repeat(24);
  let r = await fire(b.chrome, { ns: "nimbus.wallet", type: "deliver", req: { nonce, role: "password", handle: "login:shop" } }, own);
  assert.equal(r.ok, false);
  assert.ok(!("value" in r));
  r = await fire(b.chrome, { ns: "nimbus.wallet", type: "deliver", req: { nonce, role: "cc-csc", handle: "card:x" } }, own);
  assert.equal(r.reason, "cvv_secure_input_only");
  r = await fire(b.chrome, { ns: "nimbus.wallet", type: "deliver", req: { nonce, role: "address-landmark", handle: "address:home" } }, own);
  assert.equal(r.reason, "role_not_supported");
  r = await fire(b.chrome, { ns: "nimbus.wallet", type: "deliver", req: { nonce, role: "password" } }, { id: b.chrome.runtime.id });
  assert.equal(r.reason, "wallet_unavailable", "no tab on the sender: not a content script");
  b.close();
});

test("relay: a pay token is not accepted without a ticket and a session key, and never grants more than ok:false", async () => {
  const b = await boot();
  const own = { id: b.chrome.runtime.id, tab: { id: b.tab.id }, frameId: 0 };
  let r = await fire(b.chrome, { ns: "nimbus.wallet", type: "verify_pay_token", req: { token: "v1.a.b", origin: SHOP } }, own);
  assert.equal(r.ok, false);
  b.close();
});
