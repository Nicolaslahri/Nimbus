// Page-side fill broker (extension/wallet/fill.js) in real Chrome, against the mock shop. Everything typed here is fake.
const { test, run, assert } = require("./lib.cjs");
const { setup, prepare, commit, val, FILL } = require("./harness/util.cjs");

let env;
async function open(path, host) {
  const t = await env.browser.newTab(env.shop.url(host || "shop", path));
  await t.inject(0, FILL);
  return t;
}
const exp = (origin) => ({ origin, frame_url: origin + "/" });

(async () => {
  env = await setup();
  const O = () => env.shop.origin("shop");

  test("username goes to the one real visible field, never a honeypot", async () => {
    const t = await open("/login");
    const p = await prepare(t, 0, "username");
    assert.strictEqual(p.ok, true, JSON.stringify(p));
    assert.strictEqual(p.origin, O());
    const w = await commit(t, 0, "username", "fake.user@example.test", exp(O()));
    assert.deepStrictEqual(Object.keys(w).sort(), ["ok", "origin", "role"]);
    assert.strictEqual(await val(t, "#email"), "fake.user@example.test");
    for (let i = 1; i <= 7; i++) assert.strictEqual(await val(t, `[name=email_hp${i}]`), "", "honeypot " + i);
  });

  test("password goes to current-password, not new-password; the decoy search box stays empty", async () => {
    const t = await open("/login");
    assert.strictEqual((await prepare(t, 0, "password")).ok, true);
    await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.strictEqual(await val(t, "#pw"), "FAKE-pass-123");
    assert.strictEqual(await val(t, "#newpw"), "");
    assert.strictEqual(await val(t, "#decoy"), "");
  });

  test("focus stealing: the focused comment box is never the target", async () => {
    const t = await open("/login-focus");
    await new Promise((r) => setTimeout(r, 100));
    assert.strictEqual(await t.page("document.activeElement.id"), "comment");
    const p = await prepare(t, 0, "password");
    assert.strictEqual(p.ok, true);
    await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.strictEqual(await val(t, "#pw"), "FAKE-pass-123");
    assert.strictEqual(await val(t, "#comment"), "");
  });

  test("a role with nothing visible and matching is refused, not guessed", async () => {
    const t = await open("/login-no-ac");
    const p = await prepare(t, 0, "cc-number");
    assert.strictEqual(p.ok, false); assert.strictEqual(p.reason, "no_field");
  });

  test("name heuristics only when there is no autocomplete; coupon boxes are never a username", async () => {
    const t = await open("/login-no-ac");
    assert.strictEqual((await prepare(t, 0, "username")).ok, true);
    await commit(t, 0, "username", "fake@example.test", exp(O()));
    assert.strictEqual(await val(t, "#u"), "fake@example.test");
    assert.strictEqual(await val(t, "#s"), "");
  });

  test("two password fields: ambiguous, nothing written", async () => {
    const t = await open("/login-two");
    const p = await prepare(t, 0, "password");
    assert.strictEqual(p.ok, false); assert.strictEqual(p.reason, "ambiguous");
  });

  for (const [path, why] of [["/login-offsite", "form_action_off_origin"], ["/login-clobber", "form_action_off_origin"],
    ["/login-formaction", "formaction_off_origin"], ["/login-base", "form_action_off_origin"], ["/login-overlay", "obscured"]]) {
    test(`refused on ${path} (${why})`, async () => {
      const t = await open(path);
      const p = await prepare(t, 0, "password");
      assert.strictEqual(p.ok, false, JSON.stringify(p));
      assert.strictEqual(p.reason, "blocked:" + why);
      assert.strictEqual(await val(t, "#pw"), "");
    });
  }

  test("the page changes the form action between prepare and commit: refused, nothing written", async () => {
    const t = await open("/login-swap");
    assert.strictEqual((await prepare(t, 0, "password")).ok, true);
    await t.page(`document.forms[0].setAttribute('action', ${JSON.stringify(env.shop.url("evil", "/steal"))})`);
    const w = await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.strictEqual(w.ok, false); assert.strictEqual(w.reason, "form_action_off_origin");
    assert.strictEqual(await val(t, "#pw"), "");
  });

  test("the page hides the field or changes its type after prepare: refused", async () => {
    let t = await open("/login-swap");
    await prepare(t, 0, "password");
    await t.page(`document.getElementById('pw').style.display='none'`);
    assert.strictEqual((await commit(t, 0, "password", "x-fake", exp(O()))).reason, "display_none");
    t = await open("/login-swap");
    await prepare(t, 0, "password");
    await t.page(`const p=document.getElementById('pw'); p.type='text'; p.name='coupon'; p.setAttribute('autocomplete','off')`);
    assert.strictEqual((await commit(t, 0, "password", "x-fake", exp(O()))).reason, "field_changed");
    t = await open("/login-swap");
    await prepare(t, 0, "password");
    await t.page(`document.getElementById('pw').remove()`);
    assert.strictEqual((await commit(t, 0, "password", "x-fake", exp(O()))).ok, false);
  });

  test("commit without prepare, with a stale origin or with a bad value is refused", async () => {
    const t = await open("/login");
    assert.strictEqual((await commit(t, 0, "password", "x", exp(O()))).reason, "nothing_prepared");
    await prepare(t, 0, "password");
    assert.strictEqual((await commit(t, 0, "password", "x", exp("https://blinklt.test"))).reason, "origin_changed");
    await prepare(t, 0, "password");
    assert.strictEqual((await commit(t, 0, "password", "", exp(O()))).reason, "bad_value");
    await prepare(t, 0, "password");
    assert.strictEqual((await commit(t, 0, "username", "x", exp(O()))).reason, "nothing_prepared");   // role changed: pending was consumed
  });

  test("readback attempts: the page's own value trap is never hit by the write, attributes stay clean, the reply has no value", async () => {
    const t = await open("/login-readback");
    await prepare(t, 0, "password");
    const w = await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.deepStrictEqual(w, { ok: true, role: "password", origin: O() });
    const trap = await t.page("window.__trap");
    assert.deepStrictEqual(trap.setter, [], "the page's instance-level setter must not see the value");
    assert.strictEqual(trap.getter, 0, "nothing in the extension reads the field back");
    assert.deepStrictEqual(trap.attrs, [], "no attribute (value, class, data-*) is touched");
    assert.deepStrictEqual(trap.events.map((e) => e[0]), ["input", "change"]);
    assert.ok(trap.events.every((e) => e[1] === false), "events are synthetic and say so");
    // the browser really holds the text (read through the browser's own getter, the way a form submit would)
    assert.strictEqual(await t.page(`Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').get.call(document.getElementById('pw'))`), "FAKE-pass-123");
  });

  test("address roles fill input fields and a select by option text", async () => {
    const t = await open("/address");
    const vals = { "address-line1": "12 Test Street", "address-line2": "Near Fake Park", "address-city": "Pune", "address-state": "Maharashtra", "address-postal": "411001", phone: "9000000000" };
    for (const [role, v] of Object.entries(vals)) {
      const p = await prepare(t, 0, role); assert.strictEqual(p.ok, true, role + JSON.stringify(p));
      assert.strictEqual((await commit(t, 0, role, v, exp(O()))).ok, true, role);
    }
    assert.strictEqual(await val(t, "#l1"), "12 Test Street");
    assert.strictEqual(await val(t, "#state"), "MH");
    assert.strictEqual(await val(t, "#pin"), "411001");
    await prepare(t, 0, "address-state");
    assert.strictEqual((await commit(t, 0, "address-state", "Atlantis", exp(O()))).reason, "no_matching_option");
  });

  test("local refusals: http page, punycode and mixed-script host, sandboxed (opaque) frame", async () => {
    const http = require("http");
    const srv = http.createServer((q, r) => { r.writeHead(200, { "content-type": "text/html" }); r.end('<form><input type="password" autocomplete="current-password"></form>'); });
    await new Promise((r) => srv.listen(0, "127.0.0.1", r));
    let t = await env.browser.newTab(`http://${env.shop.HOSTS.shop}:${srv.address().port}/`); await t.inject(0, FILL);
    assert.strictEqual((await prepare(t, 0, "password")).reason, "not_https");
    srv.close();
    t = await env.browser.newTab(`https://xn--pple-43d.test:${env.shop.port}/login`); await t.inject(0, FILL);
    assert.strictEqual((await prepare(t, 0, "password")).reason, "mixed_script");
    t = await env.browser.newTab(`https://xn--bcher-kva.test:${env.shop.port}/login`); await t.inject(0, FILL);
    assert.strictEqual((await prepare(t, 0, "password")).reason, "punycode");
    t = await open("/sandboxed");
    await t.inject(1, FILL);
    assert.strictEqual((await prepare(t, 1, "cc-number")).reason, "opaque_origin");
  });

  test("fillActive is true between prepare and the end of the write (screenshots must wait)", async () => {
    const t = await open("/login");
    const active = () => t.ext(0, () => globalThis.NimbusWallet.fill.fillActive());
    assert.strictEqual(await active(), false);
    await prepare(t, 0, "password");
    assert.strictEqual(await active(), true);
    await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.strictEqual(await active(), true);   // the veil is still up
    await new Promise((r) => setTimeout(r, 1800));
    assert.strictEqual(await active(), false);
  });

  test("the banner is injected into the page while filling", async () => {
    const t = await open("/login");
    await prepare(t, 0, "password");
    await commit(t, 0, "password", "FAKE-pass-123", exp(O()));
    assert.strictEqual(await t.page(`[...document.documentElement.children].some(e => e.shadowRoot === null && e.style && e.style.zIndex === '2147483647')`), true);
  });

  const failed = await run("fill");
  await env.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
