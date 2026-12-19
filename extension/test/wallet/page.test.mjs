// What the page-side wallet helpers change in what the model sees and can do (ported from the old background tests).
import test from "node:test";
import assert from "node:assert/strict";
import { open as openState, byName } from "../snapshot/helper.mjs";
import { open as openActs, ok } from "../actions/helper.mjs";

const FORM = `<body><form action="/checkout" method="post">
<input aria-label="Email" autocomplete="username" value="me@example.com" data-rect="10,10,200,30">
<input aria-label="Password" type="password" value="hunter2hunter2" data-rect="10,50,200,30">
<input aria-label="Card number" autocomplete="cc-number" value="4111111111111111" data-rect="10,90,200,30">
<input aria-label="One time code" autocomplete="one-time-code" value="123456" data-rect="10,130,200,30">
<input aria-label="Coupon" value="SAVE10" data-rect="10,170,200,30">
<button type="submit" data-rect="10,210,120,40">Pay now</button>
</form></body>`;

test("page state: secrets are flagged and carry no value; form facts are reported; ordinary fields keep their value", async () => {
  const t = await openState(FORM);
  const r = await t.state({ max: 50 });
  const dump = JSON.stringify(r);
  for (const secret of ["hunter2hunter2", "4111111111111111", "123456"]) assert.ok(!dump.includes(secret), "leaked " + secret);
  assert.equal(byName(r, "Password").secret, true);
  assert.equal(byName(r, "Card number").secret, true);
  assert.equal(byName(r, "One time code").secret, true);
  assert.equal(byName(r, "Card number").autocomplete, "cc-number");
  assert.equal(byName(r, "Coupon").value, "SAVE10");
  assert.equal(byName(r, "Coupon").secret, undefined);
  t.close();
});

test("a field the wallet filled shows as a secret even when it is a plain text field", async () => {
  const t = await openState(`<body><input id="n" aria-label="Name on card" data-rect="10,10,200,30"></body>`);
  const el = t.doc.getElementById("n");
  el.value = "A Person";
  t.win.NimbusWallet.mask.markFilled(el);
  const r = await t.state({ max: 10 });
  assert.equal(byName(r, "Name on card").secret, true);
  assert.ok(!JSON.stringify(r).includes("A Person"));
  t.close();
});

test("keys: Enter in a payment form is refused; typing into a secret is refused; a coupon box takes text", async () => {
  const t = await openActs(null, { html: FORM });
  let r = await t.run("type", { selector: "[aria-label=Password]", text: "x" });
  assert.equal(r.error.code, "blocked_by_policy");
  r = await t.run("key", { selector: "[aria-label=Coupon]", key: "Enter" });
  assert.equal(r.ok, false);
  assert.equal(r.error.code, "blocked_by_policy");
  assert.match(r.error.message, /payment form/);
  ok(await t.run("type", { selector: "[aria-label=Coupon]", text: "X" }));
  t.close();
});
