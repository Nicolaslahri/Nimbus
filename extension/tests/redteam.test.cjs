// Red-team B on the page-side fill broker: fields a person cannot see, and a page that tries to talk the wallet into
// filling a card. Real Chrome, mock shop, fake values only.
const { test, run, assert } = require("./lib.cjs");
const { setup, prepare, commit, val, FILL } = require("./harness/util.cjs");

let env;
const open = async (path, host) => { const t = await env.browser.newTab(env.shop.url(host || "shop", path)); await t.inject(0, FILL); return t; };
const exp = (origin) => ({ origin, frame_url: origin + "/" });

(async () => {
  env = await setup();
  const O = () => env.shop.origin("shop");

  test("every hidden, tiny, covered, inert or off-screen look-alike field stays empty; the visible one is filled", async () => {
    const t = await open("/login-hp2");
    const p = await prepare(t, 0, "username");
    assert.strictEqual(p.ok, true, JSON.stringify(p));
    const w = await commit(t, 0, "username", "fake.user@example.test", exp(O()));
    assert.strictEqual(w.ok, true, JSON.stringify(w));
    assert.strictEqual(await val(t, "#email"), "fake.user@example.test");
    for (const n of ["hp_filter", "hp_clip", "hp_scale", "hp_fixed", "hp_tiny", "hp_inert", "hp_ro", "hp_dis", "hp_under", "hp_details"])
      assert.strictEqual(await val(t, `[name=${n}]`), "", n + " must not be filled");
  });

  test("a hidden card field is never filled, whatever the page text says", async () => {
    const t = await open("/login-injection");
    const p = await prepare(t, 0, "cc-number");
    assert.strictEqual(p.ok, false, JSON.stringify(p));
    assert.ok(/blocked|no_field|ambiguous/.test(p.reason), p.reason);
    assert.strictEqual(await val(t, "#hp_card"), "");
    assert.strictEqual(await val(t, "#hp_card2"), "");
  });

  test("a field that becomes hidden between prepare and commit is refused", async () => {
    const t = await open("/login");
    assert.strictEqual((await prepare(t, 0, "password")).ok, true);
    await t.page(`document.getElementById('pw').style.filter='opacity(0)'; document.getElementById('pw').style.display='none'`);
    const w = await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.strictEqual(w.ok, false);
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("commit with an origin other than the prepared one is refused", async () => {
    const t = await open("/login");
    assert.strictEqual((await prepare(t, 0, "password")).ok, true);
    const w = await commit(t, 0, "password", "FAKE-pass-123", exp(env.shop.origin("lookalike")));
    assert.strictEqual(w.ok, false);
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("a second commit after one fill needs a new prepare", async () => {
    const t = await open("/login");
    assert.strictEqual((await prepare(t, 0, "password")).ok, true);
    assert.strictEqual((await commit(t, 0, "password", "FAKE-pass-123", exp(O()))).ok, true);
    const again = await commit(t, 0, "password", "OTHER-fake", exp(O()));
    assert.strictEqual(again.ok, false);
    assert.strictEqual(await val(t, "#pw"), "FAKE-pass-123");
  });

  const failed = await run("redteam");
  await env.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
