// Pure-logic tests: model navigation rules, frame verdicts, native client, routines.js copy.
const fs = require("fs"), path = require("path");
const { test, run, assert } = require("./lib.cjs");
const W = path.join(__dirname, "..", "wallet");
for (const f of ["origin", "psl_data", "nav_ticket", "frames", "native"]) require(path.join(W, f + ".js"));
const NW = globalThis.NimbusWallet;

test("modelNavigation: only http(s); bare hosts get https; odd spellings of javascript: are refused", () => {
  const ok = (u, want) => { const r = NW.nav.modelNavigation(u); assert.strictEqual(r.ok, true, u); assert.strictEqual(r.url, want || u, u); };
  ok("https://blinkit.com/"); ok("http://example.com/a"); ok("blinkit.com", "https://blinkit.com"); ok("  zepto.com/x?q=1 ", "https://zepto.com/x?q=1");
  ok("localhost:3000", "https://localhost:3000"); ok("example.com:8080/p", "https://example.com:8080/p");
  for (const u of ["javascript:alert(1)", "JAVASCRIPT:alert(1)", "java\tscript:alert(1)", " javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "chrome://settings", "chrome-extension://abc/x.html",
    "blob:https://a/b", "ftp://example.com", "view-source:https://a.test", "about:blank", "vbscript:x", "", "https://", "http://", 42, null, undefined, {}]) {
    assert.strictEqual(NW.nav.modelNavigation(u).ok, false, String(u));
  }
});

test("tickets: origins only, https or http page origins, capped lifetime, per tab", () => {
  let now = 0; const t = new NW.nav.NavTickets({ now: () => now });
  const g = t.grant(1, ["https://blinkit.com/path", "https://blinkit.com"], 10 ** 12);
  assert.deepStrictEqual(g.origins, ["https://blinkit.com"]); assert.strictEqual(g.expires_in_ms, NW.nav.MAX_TTL_MS);
  assert.strictEqual(t.check(1, "https://blinkit.com/x").ok, true);
  assert.strictEqual(t.check(2, "https://blinkit.com/x").reason, "no_ticket");
  assert.strictEqual(t.check(1, "https://blinkit.com.evil.test/").reason, "origin_not_ticketed");
  assert.strictEqual(t.check(1, "about:blank").reason, "bad_origin");
  now += NW.nav.MAX_TTL_MS; assert.strictEqual(t.check(1, "https://blinkit.com/").reason, "ticket_expired");
  assert.throws(() => t.grant("1", ["https://a.com"])); assert.throws(() => t.grant(1, []));
});

const top = { frameId: 0, origin: "https://blinkit.test", url: "https://blinkit.test/pay", is_top: true };
const fr = (o, over) => Object.assign({ frameId: 1, origin: o, url: o + "/card", is_top: false, ancestors: ["https://blinkit.test"] }, over);
test("frameVerdict: same-origin frames pass; cross-origin only for payment roles; opaque, http, punycode and URL-less frames never", () => {
  const V = (f, role) => NW.frames.frameVerdict(f, top, role);
  assert.strictEqual(V(top, "password").ok, true);
  assert.strictEqual(V(fr("https://blinkit.test"), "password").ok, true);
  assert.strictEqual(V(fr("https://checkout.razorpay.com"), "cc-number").ok, true);
  assert.strictEqual(V(fr("https://checkout.razorpay.com"), "cc-number").gateway, "razorpay");
  for (const role of ["password", "username", "totp", "address-line1", "phone"]) assert.strictEqual(V(fr("https://checkout.razorpay.com"), role).reason, "cross_origin_frame_nonpayment", role);
  assert.strictEqual(V(fr("null", { url: "https://x.test/" }), "cc-number").reason, "opaque_origin");
  assert.strictEqual(V(fr("https://pay.test", { url: "" }), "cc-number").reason, "frame_url_unknown");
  assert.strictEqual(V(fr("https://pay.test", { url: "https://other.test/x" }), "cc-number").reason, "frame_url_unknown");
  assert.strictEqual(V(fr("http://pay.test"), "cc-number").reason, "not_https");
  assert.strictEqual(V(fr("https://xn--pple-43d.test"), "cc-number").reason, "mixed_script");
  assert.strictEqual(V(fr("https://pay.test", { ancestors: ["https://evil.test"] }), "cc-number").reason, "ancestor_mismatch");
  assert.strictEqual(V(null, "cc-number").reason, "frame_unknown");
  for (const g of ["razorpay.com", "juspay.in", "payu.in", "stripe.com", "cashfree.com"]) assert.ok(NW.frames.gatewayOf("https://x." + g), g);
  assert.strictEqual(NW.frames.gatewayOf("https://razorpay.com.evil.test"), null);
});

function fakeChrome(behaviour) {
  const listeners = { msg: [], dis: [] };
  const port = { onMessage: { addListener: (f) => listeners.msg.push(f) }, onDisconnect: { addListener: (f) => listeners.dis.push(f) },
    postMessage: (m) => { port.sent.push(m); if (behaviour.reply) setImmediate(() => behaviour.reply(m, (r) => listeners.msg.forEach((f) => f(r)))); }, disconnect() {}, sent: [] };
  const runtime = { lastError: null, connectNative(name) { runtime.name = name; if (behaviour.throws) throw new Error("Specified native messaging host not found."); return port; } };
  return { chrome: { runtime }, port, listeners, runtime };
}
test("native client: ping and fill round trip use the host's protocol; errors carry the host's reason", async () => {
  const f = fakeChrome({ reply: (m, send) => send(m.type === "ping" ? { ok: true, pong: true, protocol: 1, id: m.id } : m.nonce === "bad" ? { ok: false, error: "origin_refused", reason: "lookalike", id: m.id } : { ok: true, value: "FAKE", id: m.id }) });
  const n = new NW.native.NativeClient(f.chrome);
  assert.strictEqual(await n.available(), true); assert.strictEqual(f.runtime.name, "app.nimbus.wallet");
  const r = await n.releaseFill({ nonce: "ok", origin: "https://a.test", frame_url: "https://a.test/", role: "password", tab: 1, frame: 0 });
  assert.strictEqual(r.value, "FAKE"); assert.strictEqual(f.port.sent[1].type, "fill");
  await assert.rejects(n.releaseFill({ nonce: "bad", origin: "https://a.test", frame_url: "https://a.test/", role: "password", tab: 1, frame: 0 }), (e) => e.reason === "lookalike");
});
test("native client: host missing means wallet off, with a retry pause and no fallback", async () => {
  let t = 0; const f = fakeChrome({ throws: true });
  const n = new NW.native.NativeClient(f.chrome, { now: () => t, retryMs: 1000 });
  assert.strictEqual(await n.available(), false); assert.strictEqual(n.state, "missing");
  await assert.rejects(n.releaseFill({}), /native_unavailable/);
  t = 2000; assert.strictEqual(n.state, "idle");
});
test("native client: a disconnect fails every pending request; a silent host times out", async () => {
  const f = fakeChrome({}); const n = new NW.native.NativeClient(f.chrome, { timeoutMs: 50 });
  const p = n.request("ping"); f.listeners.dis.forEach((d) => d());
  await assert.rejects(p, /native_unavailable/);
  const n2 = new NW.native.NativeClient(fakeChrome({}).chrome, { timeoutMs: 30 });
  await assert.rejects(n2.request("ping"), /native_timeout/);
});

test("extension/wallet/routines.js is the same file as shop/merchants/routines.js (copy, do not edit here)", () => {
  const a = path.join(W, "routines.js"), b = path.join(__dirname, "..", "..", "shop", "merchants", "routines.js");
  assert.ok(fs.existsSync(a));
  if (fs.existsSync(b)) assert.strictEqual(fs.readFileSync(a, "utf8"), fs.readFileSync(b, "utf8"), "copy shop/merchants/routines.js to extension/wallet/routines.js");
});

test("manifest: the wallet's native messaging is optional (opt-in in Options), storage is required, no debugger in the wallet", () => {
  const m = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "manifest.json"), "utf8"));
  assert.ok((m.optional_permissions || []).includes("nativeMessaging") && !m.permissions.includes("nativeMessaging"), "asked for in Options, never at install");
  assert.ok(m.permissions.includes("storage"));
  assert.ok(!m.permissions.includes("debugger"));
  for (const f of ["src/wallet/index.js", "src/content/actions/wallet_guard.js", "wallet/broker.js", "wallet/fill.js", "wallet/cart.js", "wallet/mask.js", "wallet/origin.js", "wallet/psl_data.js", "wallet/frames.js", "wallet/nav_ticket.js", "wallet/native.js", "wallet/pair.js", "wallet/routines.js"])
    assert.ok(fs.existsSync(path.join(__dirname, "..", f)), f);
  for (const f of fs.readdirSync(W)) if (f.endsWith(".js")) assert.ok(!/chrome\.debugger/.test(fs.readFileSync(path.join(W, f), "utf8")), f);
  assert.ok(!/chrome\.debugger/.test(fs.readFileSync(path.join(__dirname, "..", "src", "wallet", "index.js"), "utf8")));
});

run("unit").then((f) => process.exit(f ? 1 : 0));
