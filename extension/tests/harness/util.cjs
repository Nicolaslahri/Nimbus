const { Browser } = require("./browser.cjs");
const mock = require("./mockshop.cjs");
const FILL = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/fill.js"];
const CART = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/cart.js"];

async function setup() {
  if (!Browser.available()) {
    if (process.env.NIMBUS_REQUIRE_CHROME) throw new Error("Chrome is required (NIMBUS_REQUIRE_CHROME)");
    console.log("SKIP: no Chrome found (set NIMBUS_TEST_CHROME)"); process.exit(0);
  }
  const shop = await mock.start();
  const browser = await Browser.launch();
  return { shop, browser, async close() { await browser.close(); shop.close(); } };
}
const prepare = (tab, frame, role) => tab.ext(frame, (r) => globalThis.NimbusWallet.fill.prepare(r), role);
const commit = (tab, frame, role, value, expect) => tab.ext(frame, (r, v, e) => globalThis.NimbusWallet.fill.commit(r, v, e), role, value, expect);
const val = (tab, sel, frame) => tab.page(`document.querySelector(${JSON.stringify(sel)}).value`, frame);
module.exports = { setup, prepare, commit, val, FILL, CART };
