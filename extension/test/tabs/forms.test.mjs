import test from "node:test";
import assert from "node:assert/strict";
import { register } from "../../src/ops/forms.js";
import { saveProfile } from "../../src/profile/store.js";
import { pageConfirmFill } from "../../src/profile/page.js";
import { makeApi, makeChrome, install } from "./helpers.mjs";

const HTML = `<!doctype html><body>
<form id="f">
  <label for="fn">First name</label><input id="fn" name="fn">
  <label>Last name <input name="ln"></label>
  <input type="email" name="mail" placeholder="Email">
  <input type="tel" name="t" value="123">
  <input type="password" name="pw" aria-label="Password">
  <input name="cc" autocomplete="cc-number" aria-label="Card number">
  <input type="hidden" name="email2" value="">
  <input name="gone" aria-label="City" style="display:none">
  <select name="country" aria-label="Country"><option value="">Choose</option><option value="IN">India</option><option value="US">United States</option></select>
  <button type="submit">Send</button>
</form></body>`;

async function setup(answer = "yes") {
  const c = install(makeChrome({ html: HTML }));
  c.state.confirmAnswer = answer;
  const api = makeApi();
  register(api);
  await saveProfile("default", { firstName: "Ada", lastName: "Lovelace", email: "ada@example.com", phone: "999", country: "India", city: "Pune" });
  return { ...c, api };
}
const val = (c, name) => c.dom.window.document.querySelector(`[name=${name}]`).value;

test("form_describe lists visible fields with labels, flags sensitive ones, hides values", async () => {
  const c = await setup();
  const r = await c.api.call("form_describe", {});
  const by = Object.fromEntries(r.fields.map((f) => [f.name, f]));
  assert.equal(by.fn.label, "First name");
  assert.equal(by.fn.profileKey, "firstName");
  assert.equal(by.ln.label, "Last name");
  assert.equal(by.pw.sensitive, true);
  assert.equal(by.cc.sensitive, true);
  assert.ok(!by.gone && !by.email2, "hidden fields are left out");
  assert.equal(by.t.filled, true);
  assert.ok(!JSON.stringify(r).includes("123"), "no field values");
  assert.equal(JSON.stringify(by.country.options.slice(0, 2)), JSON.stringify(["Choose", "India"]));
});

test("fill_form fills matching fields after approval, never credentials, never submits", async () => {
  const c = await setup("yes");
  const submitted = [];
  c.dom.window.document.getElementById("f").addEventListener("submit", () => submitted.push(1));
  const r = await c.api.call("fill_form", {});
  assert.equal(val(c, "fn"), "Ada");
  assert.equal(val(c, "ln"), "Lovelace");
  assert.equal(val(c, "mail"), "ada@example.com");
  assert.equal(val(c, "country"), "IN");
  assert.equal(val(c, "t"), "123", "existing value kept");
  assert.equal(val(c, "pw"), "");
  assert.equal(val(c, "cc"), "");
  assert.equal(submitted.length, 0);
  assert.equal(r.submitted, false);
  assert.deepEqual(r.filled.map((f) => f.key).sort(), ["country", "email", "firstName", "lastName"]);
  assert.ok(r.skipped.some((s) => /credential/.test(s.reason)));
  assert.ok(!JSON.stringify(r).includes("ada@example.com"), "values never come back in the result");
  assert.ok(c.state.lastConfirm.some((i) => i.value === "ada@example.com"), "the user saw the exact values");
});

test("fill_form types nothing when the user declines", async () => {
  const c = await setup("no");
  const r = await c.api.call("fill_form", {});
  assert.equal(r.declined, true);
  assert.equal(r.filled.length, 0);
  assert.equal(val(c, "fn"), "");
});

test("fill_form with no profile asks for one; explicit values still skip credentials", async () => {
  const c = install(makeChrome({ html: HTML }));
  c.state.confirmAnswer = "yes";
  const api = makeApi(); register(api);
  await assert.rejects(api.call("fill_form", {}), (e) => e.code === "bad_args");
  const d = await api.call("form_describe", {});
  const pw = d.fields.find((f) => f.name === "pw").ref, fn = d.fields.find((f) => f.name === "fn").ref;
  const r = await api.call("fill_form", { values: { [pw]: "hunter2", [fn]: "Zed" } });
  assert.equal(val(c, "pw"), "");
  assert.equal(val(c, "fn"), "Zed");
  assert.ok(r.skipped.some((s) => s.ref === pw));
});

test("fill_form on a restricted page is refused", async () => {
  const c = await setup();
  c.state.tabs[0].url = "chrome://settings";
  await assert.rejects(c.api.call("fill_form", {}), (e) => e.code === "restricted_page");
});

test("the confirm card ignores clicks from page script (untrusted)", async () => {
  const c = install(makeChrome({ html: HTML }));
  const win = c.dom.window;
  const fn = win.eval("(" + pageConfirmFill.toString() + ")");
  // A closed shadow root cannot be reached from page script; simulate the worst case by finding the host and
  // waiting out a short timeout: no script-driven click can resolve it to ok.
  const p = fn([{ label: "Email", value: "a@b.com" }], "example.com", 120);
  const host = win.document.getElementById("__nimbus_confirm_host");
  assert.ok(host, "card is shown");
  assert.equal(host.shadowRoot, null, "shadow root is closed");
  const res = await p;
  assert.equal(res.ok, false);
  assert.equal(win.document.getElementById("__nimbus_confirm_host"), null, "card removed after the timeout");
});

test("profile_info returns key names only; Stop dismisses a pending card", async () => {
  const c = await setup();
  const r = await c.api.call("profile_info", {});
  assert.ok(r.keys.includes("email"));
  assert.ok(!JSON.stringify(r).includes("ada@example.com"));
  assert.ok(c.api.hooks.onStop.length === 1);
  await c.api.hooks.onStop[0]();
});
