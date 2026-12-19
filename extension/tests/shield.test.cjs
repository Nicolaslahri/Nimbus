// Red-team A: a screenshot of a page must not show a card number, CVV or code: those fields are drawn as bullets,
// by a stylesheet the page cannot reach, and without any change the page could observe.
const path = require("path");
const { test, run, assert } = require("./lib.cjs");
const { setup } = require("./harness/util.cjs");
const { FakeWallet } = require("./harness/fakewallet.cjs");
const W = path.join(__dirname, "..", "wallet");
for (const f of ["origin", "psl_data", "nav_ticket", "frames", "pair", "native", "broker"]) require(path.join(W, f + ".js"));
const NW = globalThis.NimbusWallet;

let env;
const disc = (t, sel) => t.page(`getComputedStyle(document.querySelector(${JSON.stringify(sel)})).webkitTextSecurity`);

(async () => {
  env = await setup();
  const mk = () => NW.broker.createBroker({ chrome: env.browser.chromeApi(), native: new FakeWallet().native, tickets: new NW.nav.NavTickets(), getKey: () => new Uint8Array(32) });

  test("helpers() (run before every page read) draws card-number, code and CVV boxes as bullets", async () => {
    const broker = mk();
    const t = await env.browser.newTab(env.shop.url("shop", "/card-offsite"));
    await t.page(`document.body.insertAdjacentHTML('beforeend','<input id="otp" autocomplete="one-time-code"><input id="q" name="search"><input id="cvv" name="cvc"><input id="pw" type="password">')`);
    assert.strictEqual(await disc(t, "#num"), "none");
    await broker.helpers(t.id);
    for (const id of ["#num", "#otp", "#cvv", "#pw"]) assert.strictEqual(await disc(t, id), "disc", id);
    assert.strictEqual(await disc(t, "#q"), "none");
  });

  test("the page cannot take the shield off, and sees no attribute change", async () => {
    const broker = mk();
    const t = await env.browser.newTab(env.shop.url("shop", "/card-offsite"));
    await t.page(`window.__attrs = []; new MutationObserver(r => r.forEach(x => __attrs.push(x.attributeName))).observe(document.documentElement, { attributes: true, subtree: true })`);
    await broker.helpers(t.id);
    assert.deepStrictEqual(await t.page("window.__attrs"), [], "injecting the shield changes nothing the page can see");
    await t.page(`(() => { const e = document.querySelector('#num'); e.removeAttribute('style'); e.style.cssText = ''; e.className = 'x'; })()`);
    await new Promise((r) => setTimeout(r, 100));
    assert.strictEqual(await disc(t, "#num"), "disc");
  });

  test("source: the shield is a USER-origin stylesheet inserted with every injection", async () => {
    const src = require("fs").readFileSync(path.join(W, "broker.js"), "utf8");
    assert.ok(/insertCSS\([^)]*origin: "USER"/.test(src));
    assert.ok(src.includes("-webkit-text-security: disc !important"));
  });

  const failed = await run("shield");
  await env.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
