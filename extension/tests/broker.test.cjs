// Service-worker broker (extension/wallet/broker.js) driving real frames of a real Chrome, against the mock shop and a
// fake wallet service. All values are fakes.
const path = require("path");
const { test, run, assert } = require("./lib.cjs");
const { setup, val } = require("./harness/util.cjs");
const { FakeWallet } = require("./harness/fakewallet.cjs");
const { sleep } = require("./harness/browser.cjs");
const W = path.join(__dirname, "..", "wallet");
for (const f of ["origin", "psl_data", "nav_ticket", "frames", "pair", "native", "broker"]) require(path.join(W, f + ".js"));
const NW = globalThis.NimbusWallet;

const FAKE = { user: "fake.user@example.test", pass: "FAKE-pass-123", card: "4111111111111111", exp: "12/30", cvv: "123", name: "Test Person" };
let env, wallet, tickets, broker;

function fresh() {
  wallet = new FakeWallet(); tickets = new NW.nav.NavTickets();
  const shopO = env.shop.origin("shop"), gwO = env.shop.origin("gateway");
  wallet.put("login:blinkit", { origins: [shopO], payment_iframe_origins: [] }, { username: FAKE.user, password: FAKE.pass });
  wallet.put("card:hdfc", { origins: [shopO], payment_iframe_origins: [gwO] }, { "cc-number": FAKE.card, "cc-exp": FAKE.exp, "cc-csc": FAKE.cvv, "cc-name": FAKE.name });
  wallet.put("card:nogw", { origins: [shopO], payment_iframe_origins: [] }, { "cc-number": FAKE.card });
  broker = NW.broker.createBroker({ chrome: env.browser.chromeApi(), native: wallet.native, tickets, getKey: () => new Uint8Array(32) });
}
async function tab(path, host, ticket) {
  const t = await env.browser.newTab(env.shop.url(host || "shop", path));
  if (ticket !== false) tickets.grant(t.id, [env.shop.origin(host || "shop")], 60000);
  return t;
}
const fill = (t, handle, role, frame) => broker.run({ op: "wallet.fill", tab: t.id, frame: frame || 0, role, nonce: wallet.authorize(handle, role, t.id, frame || 0) });

(async () => {
  env = await setup();

  test("login fill: username and password land in the real fields; the reply and the log carry no secret", async () => {
    fresh();
    const t = await tab("/login");
    const a = await fill(t, "login:blinkit", "username"), b = await fill(t, "login:blinkit", "password");
    assert.strictEqual(a.ok, true, JSON.stringify(a)); assert.strictEqual(b.ok, true, JSON.stringify(b));
    assert.strictEqual(await val(t, "#email"), FAKE.user); assert.strictEqual(await val(t, "#pw"), FAKE.pass);
    assert.strictEqual(await val(t, "#decoy"), "");
    const out = JSON.stringify([a, b, wallet.log]);
    for (const secret of Object.values(FAKE)) assert.ok(!out.includes(secret), "secret leaked into " + out);
    assert.strictEqual(broker.fillActive(), false);
  });

  test("two fills fired at once into the same frame are serialised and both land in their own field", async () => {
    fresh();
    const t = await tab("/login");
    const [a, b] = await Promise.all([fill(t, "login:blinkit", "username"), fill(t, "login:blinkit", "password")]);
    assert.strictEqual(a.ok, true, JSON.stringify(a)); assert.strictEqual(b.ok, true, JSON.stringify(b));
    assert.strictEqual(await val(t, "#email"), FAKE.user); assert.strictEqual(await val(t, "#pw"), FAKE.pass);
  });

  test("no navigation ticket: refused before the wallet is even asked", async () => {
    fresh();
    const t = await tab("/login", "shop", false);
    const nonce = wallet.authorize("login:blinkit", "password", t.id, 0);
    const r = await broker.run({ op: "wallet.fill", tab: t.id, frame: 0, role: "password", nonce });
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, "no_ticket");
    assert.strictEqual(wallet.log.length, 0);
    assert.ok(wallet.nonces.has(nonce), "the nonce was not spent");
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("look-alike host with a (mistaken) ticket: the vault refuses, nothing is written", async () => {
    fresh();
    const t = await tab("/login", "lookalike");           // ticket granted to blinklt.test by mistake
    const r = await fill(t, "login:blinkit", "password");
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, "lookalike");
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("look-alike host without a ticket for it: refused as origin_not_ticketed", async () => {
    fresh();
    const t = await env.browser.newTab(env.shop.url("lookalike", "/login"));
    tickets.grant(t.id, [env.shop.origin("shop")], 60000);
    const r = await fill(t, "login:blinkit", "password");
    assert.strictEqual(r.reason, "origin_not_ticketed"); assert.strictEqual(wallet.log.length, 0);
  });

  test("redirect from the ticketed origin to a look-alike is not ticketed", async () => {
    fresh();
    const t = await tab("/redirect");                      // ticket for blinkit.test, page ends on blinklt.test
    assert.ok((await t.href()).includes("blinklt.test"));
    const r = await fill(t, "login:blinkit", "password");
    assert.strictEqual(r.reason, "origin_not_ticketed");
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("a popup tab has no ticket", async () => {
    fresh();
    const opener = await tab("/popup-opener");
    const popup = await env.browser.newTab(env.shop.url("lookalike", "/login"));
    const r = await fill(popup, "login:blinkit", "password");
    assert.strictEqual(r.reason, "no_ticket");
    assert.strictEqual(tickets.check(opener.id, await opener.href()).ok, true);
  });

  test("the tab navigates away while the vault answers: the value is dropped, never written", async () => {
    fresh();
    const t = await tab("/login");
    wallet.beforeRelease = async () => { await t.send("Page.navigate", { url: env.shop.url("lookalike", "/login") }); await t.settle(); };
    const r = await fill(t, "login:blinkit", "password");
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, "tab_navigated");
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("same origin but the page swaps its form to an off-origin action while the vault answers: refused at commit", async () => {
    fresh();
    const t = await tab("/login");
    wallet.beforeRelease = async () => { await t.page(`document.getElementById('f').setAttribute('action', ${JSON.stringify(env.shop.url("evil", "/steal"))})`); };
    const r = await fill(t, "login:blinkit", "password");
    assert.strictEqual(r.reason, "form_action_off_origin"); assert.strictEqual(await val(t, "#pw"), "");
  });

  test("card iframe: the bound gateway frame is filled, the unbound evil frame and top-level login roles are not", async () => {
    fresh();
    const t = await tab("/pay");
    const frames = await t.frames();
    const gw = frames.findIndex((f) => f.url.includes("pay.gateway.test")), ev = frames.findIndex((f) => f.url.includes("evil.test"));
    assert.ok(gw > 0 && ev > 0);
    for (const [role, sel] of [["cc-number", "#num"], ["cc-exp", "#exp"], ["cc-csc", "#cvv"], ["cc-name", "#holder"]]) {
      const r = await fill(t, "card:hdfc", role, gw);
      assert.strictEqual(r.ok, true, role + JSON.stringify(r)); assert.strictEqual(r.cross_origin, true); assert.strictEqual(r.gateway, null);
      assert.strictEqual(await val(t, sel, gw), { "cc-number": FAKE.card, "cc-exp": FAKE.exp, "cc-csc": FAKE.cvv, "cc-name": FAKE.name }[role]);
    }
    assert.ok(wallet.log.length && wallet.log.every((l) => typeof l.top_origin === "string" && l.top_origin.startsWith("https://")), "the top page origin always goes to the wallet");
    const bad = await fill(t, "card:hdfc", "cc-number", ev);
    assert.strictEqual(bad.ok, false); assert.strictEqual(bad.reason, "origin_mismatch");
    assert.strictEqual(await val(t, "#num", ev), "");
    const unbound = await fill(t, "card:nogw", "cc-number", gw);
    assert.strictEqual(unbound.reason, "origin_mismatch");
    const top = await fill(t, "card:hdfc", "cc-name", 0);               // the card holder field of the top page itself
    assert.strictEqual(top.ok, true); assert.strictEqual(await val(t, "#shop_name"), FAKE.name);
  });

  test("a login role is never filled into a cross-origin iframe, even when the iframe is the gateway", async () => {
    fresh();
    const t = await tab("/login-in-frame");
    const r = await fill(t, "login:blinkit", "password", 1);
    assert.strictEqual(r.reason, "cross_origin_frame_nonpayment"); assert.strictEqual(wallet.log.length, 0);
  });

  test("a nonce authorised for one frame cannot be used on another; a nonce is single use", async () => {
    fresh();
    const t = await tab("/pay");
    const nonce = wallet.authorize("card:hdfc", "cc-number", t.id, 1);
    const r = await broker.run({ op: "wallet.fill", tab: t.id, frame: 2, role: "cc-number", nonce });
    assert.ok(!r.ok);
    const again = await broker.run({ op: "wallet.fill", tab: t.id, frame: 1, role: "cc-number", nonce });
    assert.strictEqual(again.reason, "not_approved");
  });

  test("without the native host the wallet is off: refused, and the page is not touched", async () => {
    fresh(); wallet.up = false;
    const t = await tab("/login");
    const r = await fill(t, "login:blinkit", "password");
    assert.strictEqual(r.reason, "wallet_disabled"); assert.strictEqual(await val(t, "#pw"), "");
    assert.strictEqual((await broker.run({ op: "wallet.status" })).wallet, false);
  });

  test("fillActive is true while a fill is in flight (the screenshot pipeline waits on it)", async () => {
    fresh();
    const t = await tab("/login");
    let during = null;
    wallet.beforeRelease = async () => { during = broker.fillActive(); };
    await fill(t, "login:blinkit", "password");
    assert.strictEqual(during, true); assert.strictEqual(broker.fillActive(), false);
  });

  test("bad role and bad nonce are refused", async () => {
    fresh();
    const t = await tab("/login");
    assert.strictEqual((await broker.run({ op: "wallet.fill", tab: t.id, role: "pin", nonce: "x".repeat(20) })).reason, "bad_role");
    assert.strictEqual((await broker.run({ op: "wallet.fill", tab: t.id, role: "password", nonce: "short" })).reason, "bad_nonce");
  });

  test("wallet.frames and wallet.probe describe frames without values", async () => {
    fresh();
    const t = await tab("/pay");
    const f = await broker.run({ op: "wallet.frames", tab: t.id, role: "cc-number" });
    assert.strictEqual(f.ok, true); assert.strictEqual(f.frames.length, 3);
    const p = await broker.run({ op: "wallet.probe", tab: t.id, role: "cc-number" });
    assert.ok(p.frames.some((x) => x.origin === env.shop.origin("gateway") && x.candidates === 1));
    const pw = await broker.run({ op: "wallet.probe", tab: t.id, role: "password" });
    assert.ok(pw.frames.filter((x) => x.verdict === "cross_origin_frame_nonpayment").length === 2);
  });

  test("tickets expire, are revoked on demand and need an https tab", async () => {
    fresh();
    let now = 1000; tickets = new NW.nav.NavTickets({ now: () => now });
    broker = NW.broker.createBroker({ chrome: env.browser.chromeApi(), native: wallet.native, tickets, getKey: () => null, now: () => now });
    const t = await env.browser.newTab(env.shop.url("shop", "/login"));
    tickets.grant(t.id, [env.shop.origin("shop")], 5000);
    now += 6000;
    assert.strictEqual((await fill(t, "login:blinkit", "password")).reason, "ticket_expired");
    tickets.grant(t.id, [env.shop.origin("shop")], 5000);
    assert.strictEqual((await broker.run({ op: "wallet.revoke", tab: t.id })).ok, true);
    assert.strictEqual((await fill(t, "login:blinkit", "password")).reason, "no_ticket");
    assert.throws(() => tickets.grant(t.id, [], 1000));
    assert.throws(() => tickets.grant(t.id, ["javascript:alert(1)"], 1000));
  });

  const failed = await run("broker");
  await env.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
