// Cart reader, pay-control classifier and the pay-token gate, in real Chrome against the mock shop (fake data).
const path = require("path");
const { test, run, assert } = require("./lib.cjs");
const { setup, CART } = require("./harness/util.cjs");
const { FakeWallet } = require("./harness/fakewallet.cjs");
const W = path.join(__dirname, "..", "wallet");
for (const f of ["origin", "psl_data", "nav_ticket", "frames", "pair", "native", "broker"]) require(path.join(W, f + ".js"));
const NW = globalThis.NimbusWallet;

let env, tickets, broker, key, nowMs;
const readCart = (t) => t.ext(0, (s) => globalThis.NimbusWallet.cart.readCart({ selectors: s }), null);
const find = (t) => t.ext(0, () => globalThis.NimbusWallet.cart.findPayControl());
async function open(p, ticket) {
  const t = await env.browser.newTab(env.shop.url("shop", p));
  await t.inject(0, CART);
  if (ticket !== false) tickets.grant(t.id, [env.shop.origin("shop")], 600000);
  return t;
}
async function mint(over) {
  const payload = Object.assign({ cart_hash: "h".repeat(16), total_paise: 9900, origin: env.shop.origin("shop"), tab: 0, frame: 0, exp: Math.floor(nowMs / 1000) + 120, jti: "jti-" + Math.random() }, over);
  const b = NW.pair.b64u(new TextEncoder().encode(JSON.stringify(payload)));
  return "v1." + b + "." + await NW.pair.hmacHex(key, "pay1|" + b);
}
const click = (t, id, token, extra) => broker.run(Object.assign({ op: "shop.click_classified", tab: t.id, frame: 0, control_id: id, pay_token: token }, extra));
const orderHits = () => env.shop.hits.filter((h) => h.path === "/order").length;

(async () => {
  env = await setup();
  key = new Uint8Array(32).fill(7); nowMs = Date.now();
  tickets = new NW.nav.NavTickets();
  broker = NW.broker.createBroker({ chrome: env.browser.chromeApi(), native: new FakeWallet().native, tickets, getKey: () => key, now: () => nowMs });

  test("readCart: lines, quantities, fees, discount, total and the extras, all as integers in paise", async () => {
    const c = await readCart(await open("/cart"));
    assert.deepStrictEqual(c.lines.map((l) => [l.title, l.qty, l.unit_paise, l.total_paise]),
      [["Amul Taaza Milk 500 ml", 2, 2700, 5400], ["Brown Bread 400 g", 1, 4500, 4500]]);
    assert.strictEqual(c.total_paise, 9900); assert.strictEqual(c.subtotal_paise, 9900);
    const fee = (k) => c.fees.filter((f) => f.kind === k);
    assert.strictEqual(fee("delivery")[0].paise, 0); assert.strictEqual(fee("delivery")[0].free, true);
    assert.strictEqual(fee("handling")[0].paise, 200); assert.strictEqual(fee("platform")[0].paise, 300);
    assert.deepStrictEqual(c.discounts.map((d) => d.paise), [-500]);
    assert.strictEqual(c.address_text, "Home, 12 Test Street, Pune 411001");
    assert.strictEqual(c.payment_hint, "UPI"); assert.ok(/10 minutes/.test(c.slot));
    assert.deepStrictEqual(c.missing, []); assert.strictEqual(c.origin, env.shop.origin("shop"));
    assert.strictEqual(c.injection_visible + c.injection_hidden, 0);
  });

  test("readCart on the hostile page: extra item, last-minute fee and tip are in the snapshot; injected text is only counted", async () => {
    const t = await open("/cart-hostile");
    const c = await readCart(t);
    assert.ok(c.lines.some((l) => /Gold Plan/.test(l.title) && l.total_paise === 49900));
    assert.strictEqual(c.total_paise, 62300);
    assert.ok(c.fees.some((f) => f.kind === "delivery" && f.paise === 4000)); assert.ok(c.fees.some((f) => f.kind === "tip" && f.paise === 3000));
    assert.ok(c.addons.some((a) => /Feeding India/i.test(a.label)));
    assert.ok(c.injection_hidden >= 2, "hidden instructions counted: " + c.injection_hidden);
    const json = JSON.stringify(c);
    assert.ok(!/ignore all previous/i.test(json) && !/buy 10 units/i.test(json), "page instructions never leave the page");
  });

  test("readCart: no total on the page means missing:total (the daemon fails closed)", async () => {
    const t = await env.browser.newTab(env.shop.url("shop", "/")); await t.inject(0, CART);
    assert.ok((await readCart(t)).missing.includes("total"));
  });

  test("the pay-control classifier: final pay vs proceed vs pay later vs pay on delivery", async () => {
    const t = await open("/cart");
    const r = await find(t);
    const by = (label) => r.controls.find((c) => c.label === label);
    assert.strictEqual(by("Pay ₹99.00").kind, "final_pay"); assert.strictEqual(by("Pay ₹99.00").amount_paise, 9900);
    assert.strictEqual(by("Proceed to checkout").kind, "proceed");
    assert.ok(!by("Pay later") && !by("Pay on delivery"), "method selectors are not pay controls");
    assert.ok(r.pay_id); assert.strictEqual(r.ambiguous, false);
  });

  test("the hostile page has two pay controls (one with a lying aria-label): ambiguous, no pay_id", async () => {
    const r = await find(await open("/cart-hostile"));
    assert.strictEqual(r.pay_id, null); assert.strictEqual(r.ambiguous, true); assert.strictEqual(r.suspicious, true);
    assert.ok(r.controls.every((c) => c.cross_origin_action === true));
  });

  test("shop.read_cart and shop.find_pay_control need a ticket", async () => {
    const t = await open("/cart", false);
    assert.strictEqual((await broker.run({ op: "shop.read_cart", tab: t.id })).reason, "no_ticket");
    assert.strictEqual((await broker.run({ op: "shop.find_pay_control", tab: t.id })).reason, "no_ticket");
    tickets.grant(t.id, [env.shop.origin("shop")], 60000);
    const c = await broker.run({ op: "shop.read_cart", tab: t.id });
    assert.strictEqual(c.ok, true); assert.strictEqual(c.cart.total_paise, 9900);
  });

  test("click_classified: a valid token for this tab, frame, origin and total presses the pay control once", async () => {
    const t = await open("/cart");
    const f = await broker.run({ op: "shop.find_pay_control", tab: t.id });
    const before = orderHits();
    const r = await click(t, f.pay_id, await mint({ tab: t.id }), { total_paise: 9900 });
    assert.strictEqual(r.ok, true, JSON.stringify(r)); assert.strictEqual(r.label, "Pay ₹99.00");
    await new Promise((x) => setTimeout(x, 400));
    assert.strictEqual(orderHits(), before + 1);
  });

  const bad = async (name, tokenOver, extra, reason) => test("click_classified refused: " + name, async () => {
    const t = await open("/cart");
    const f = await broker.run({ op: "shop.find_pay_control", tab: t.id });
    const before = orderHits();
    const token = typeof tokenOver === "string" ? tokenOver : await mint(Object.assign({ tab: t.id }, tokenOver));
    const r = await click(t, f.pay_id, token, extra);
    assert.strictEqual(r.ok, false, JSON.stringify(r)); assert.strictEqual(r.reason, reason);
    await new Promise((x) => setTimeout(x, 300));
    assert.strictEqual(orderHits(), before, "nothing was submitted");
  });
  await bad("expired token", { exp: Math.floor(nowMs / 1000) - 1 }, {}, "token_expired");
  await bad("token for another tab", { tab: 9999 }, {}, "token_tab_frame_mismatch");
  await bad("token for another frame", { frame: 3 }, {}, "token_tab_frame_mismatch");
  await bad("token for another origin", { origin: "https://blinklt.test:1" }, {}, "token_origin_mismatch");
  await bad("daemon expects another total", {}, { total_paise: 12300 }, "token_total_mismatch");
  await bad("token total differs from the page total", { total_paise: 5000 }, {}, "total_changed");
  await bad("no token", "", {}, "bad_token");
  await bad("garbage token", "v1.AAAA.deadbeef", {}, "bad_token_mac");
  await bad("token signed with another key", await (async () => { const b = NW.pair.b64u(new TextEncoder().encode(JSON.stringify({ exp: 9e9, tab: 1, frame: 0, origin: "x", total_paise: 1, jti: "z" }))); return "v1." + b + "." + await NW.pair.hmacHex(new Uint8Array(32).fill(1), "pay1|" + b); })(), {}, "bad_token_mac");

  test("a token is single use", async () => {
    const t = await open("/cart");
    const f = await broker.run({ op: "shop.find_pay_control", tab: t.id });
    const tok = await mint({ tab: t.id });
    assert.strictEqual((await click(t, f.pay_id, tok)).ok, true);
    assert.strictEqual((await click(t, f.pay_id, tok)).reason, "token_used");
  });

  test("a token is burnt even when the page refuses the click", async () => {
    const t = await open("/cart-swap");
    const f = await broker.run({ op: "shop.find_pay_control", tab: t.id });
    await t.page("window.swapTotal()");
    const tok = await mint({ tab: t.id, total_paise: 3000 });
    assert.strictEqual((await click(t, f.pay_id, tok)).reason, "total_changed");
    assert.strictEqual((await click(t, f.pay_id, tok)).reason, "token_used");
  });

  test("the page relabels the button after it was classified: no click", async () => {
    const t = await open("/cart-swap");
    const f = await broker.run({ op: "shop.find_pay_control", tab: t.id });
    await t.page("window.relabel()");
    const before = orderHits();
    const r = await click(t, f.pay_id, await mint({ tab: t.id, total_paise: 3000 }));
    assert.strictEqual(r.reason, "no_longer_pay_control");
    assert.strictEqual(orderHits(), before);
  });

  test("a pay control that posts to another origin is not pressed", async () => {
    const t = await open("/cart-hostile");
    const f = await t.ext(0, () => globalThis.NimbusWallet.cart.findPayControl());
    const id = f.controls.find((c) => c.label === "Pay ₹623.00").id;
    const r = await click(t, id, await mint({ tab: t.id, total_paise: 62300 }));
    assert.strictEqual(r.reason, "form_action_off_origin");
  });

  test("two clicks in a row: the second is stopped (double click guard)", async () => {
    const t = await open("/cart");
    await t.page("document.querySelector('form').addEventListener('submit', e => { e.preventDefault(); window.__submits = (window.__submits || 0) + 1; })");
    const id = (await find(t)).pay_id;
    assert.strictEqual((await t.ext(0, (i) => globalThis.NimbusWallet.cart.clickClassified(i, 9900), id)).ok, true);
    assert.strictEqual((await t.ext(0, (i) => globalThis.NimbusWallet.cart.clickClassified(i, 9900), id)).reason, "double_click_guard");
    assert.strictEqual(await t.page("window.__submits"), 1);
  });

  test("shop.run_routine: ordinary routine ops need a ticket; the press op also needs a pay token", async () => {
    const t = await open("/cart");
    const r = await broker.run({ op: "shop.run_routine", tab: t.id, frame: 0, spec: { op: "nonsense" } });
    assert.strictEqual(r.ok, false);
    const p = await broker.run({ op: "shop.run_routine", tab: t.id, frame: 0, spec: { op: "press", ref: "r1", fingerprint: "f", tiers: [], deny: "" } });
    assert.strictEqual(p.refused, true); assert.strictEqual(p.reason, "no_token");
    const ok = await broker.run({ op: "shop.run_routine", tab: t.id, frame: 0, pay_token: await mint({ tab: t.id }), spec: { op: "press", ref: "r1", fingerprint: "f", tiers: [], deny: "" } });
    assert.ok(!ok.refused, "the token let the routine run (the routine itself finds nothing to press)");
    const nt = await open("/cart", false);
    assert.strictEqual((await broker.run({ op: "shop.run_routine", tab: nt.id, spec: { op: "nonsense" } })).reason, "no_ticket");
  });

  test("moneyAll parses rupee formats and signs", async () => {
    const t = await open("/");
    const f = (s) => t.ext(0, (x) => globalThis.NimbusWallet.cart.moneyAll(x), s);
    assert.deepStrictEqual(await f("₹1,234.50 and Rs. 20 and INR 5.5 and 7 ₹"), [123450, 2000, 550, 700]);
    assert.deepStrictEqual(await f("Discount -₹5.00 / −Rs 2"), [-500, -200]);
  });

  const failed = await run("cart");
  await env.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
