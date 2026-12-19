import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { register } from "../../src/wallet/index.js";
import { makeApi, makeChrome, install } from "../tabs/helpers.mjs";

function setup() {
  const c = install(makeChrome());
  c.chrome.runtime.connectNative = () => { throw new Error("no native host in this test"); };
  const api = makeApi();
  const parts = register(api);
  return { ...c, api, ...parts };
}
const run = (api, kind, ctx, ...rest) => { let v; for (const h of api.hooks[kind] || []) { const r = h(ctx, ...rest); if (r !== undefined) v = r; } return v; };

test("registers the wallet and shop ops, none of them needs the router to pick a tab", () => {
  const { api } = setup();
  for (const n of ["wallet.status", "wallet.ticket", "wallet.revoke", "wallet.frames", "wallet.probe", "wallet.fill", "wallet.cancel",
    "shop.read_cart", "shop.find_pay_control", "shop.click_classified", "shop.run_routine"]) {
    assert.ok(api.ops[n], n);
    assert.equal(api.ops[n].meta.needsTab, false, n);
  }
  assert.equal(api.ops["wallet.fill"].meta.kind, "act");
  assert.equal(api.ops["shop.read_cart"].meta.kind, "read");
});

test("navigate may only go to http(s) pages", () => {
  const { api } = setup();
  for (const url of ["javascript:alert(1)", "data:text/html,hi", "file:///etc/passwd", "chrome://settings", "blob:https://a/b"]) {
    assert.throws(() => run(api, "beforeOp", { op: "navigate", args: { url } }), (e) => e.code === "blocked_by_policy", url);
  }
  assert.doesNotThrow(() => run(api, "beforeOp", { op: "navigate", args: { url: "https://www.blinkit.com/" } }));
  assert.doesNotThrow(() => run(api, "beforeOp", { op: "navigate", args: { url: "blinkit.com" } }));
});

test("navigate grants a ticket for the origins the daemon names, and returns the tab id as `tab`", async () => {
  const { api, tickets } = setup();
  const out = run(api, "afterOp", { op: "navigate", args: { url: "https://www.blinkit.com/", ticket_origins: ["https://www.blinkit.com"], ticket_ttl_s: 600 } },
    { tabId: 7, url: "https://www.blinkit.com/" });
  assert.equal(out.tab, 7);
  assert.equal(tickets.check(7, "https://www.blinkit.com/cart").ok, true);
  assert.equal(tickets.check(7, "https://evil.example/").ok, false, "a redirect elsewhere gets no ticket");
  assert.equal(tickets.check(8, "https://www.blinkit.com/").ok, false, "another tab has none");
});

test("no ticket without the daemon naming one", () => {
  const { api, tickets } = setup();
  const out = run(api, "afterOp", { op: "navigate", args: { url: "https://a.example/" } }, { tabId: 9 });
  assert.equal(out.tab, 9);
  assert.equal(tickets.check(9, "https://a.example/").ok, false);
});

test("wallet.status says the wallet is off without the native host; a fill is refused", async () => {
  const { api } = setup();
  const s = await api.call("wallet.status", {});
  assert.equal(s.wallet, false);
  const f = await api.call("wallet.fill", { tab: 1, role: "cc-number", nonce: "x".repeat(20) });
  assert.equal(f.ok, false);
  assert.equal(f.reason, "wallet_disabled");
});

test("a pay token made under the connection key opens exactly one shop.click_classified, and only for its tab and origin", async () => {
  // The daemon side (bridge_auth.mint_pay_token) is tested in Python; here the extension side checks the same bytes.
  const { NimbusWallet } = globalThis;
  const key = new Uint8Array(32).fill(7);
  const enc = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const payload = { cart_hash: "h", total_paise: 4999, origin: "https://shop.example", tab: 5, frame: 0, exp: Math.floor(Date.now() / 1000) + 60, jti: "abc" };
  const body = enc(payload);
  const mac = Buffer.from(await webcrypto.subtle.sign("HMAC", await webcrypto.subtle.importKey("raw", key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]), new TextEncoder().encode("pay1|" + body))).toString("hex");
  const token = `v1.${body}.${mac}`;
  const ctx = { tab: 5, frame: 0, origin: "https://shop.example", total_paise: 4999 };
  assert.equal((await NimbusWallet.pair.verifyPayToken(token, key, ctx, new Set())).ok, true);
  assert.equal((await NimbusWallet.pair.verifyPayToken(token, key, { ...ctx, tab: 6 }, new Set())).reason, "token_tab_frame_mismatch");
  assert.equal((await NimbusWallet.pair.verifyPayToken(token, key, { ...ctx, origin: "https://evil.example" }, new Set())).reason, "token_origin_mismatch");
  assert.equal((await NimbusWallet.pair.verifyPayToken(token, key, ctx, new Set(["abc"]))).reason, "token_used");
  assert.equal((await NimbusWallet.pair.verifyPayToken(token, new Uint8Array(32).fill(8), ctx, new Set())).reason, "bad_token_mac");
});
