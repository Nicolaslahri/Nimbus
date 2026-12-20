// What the AI step loop may do through the page routines: choose a drop-down option, press ordinary controls, type a search
// query; and what it can never do, whatever the spec says: press, select into, or submit toward a pay control.
import test from "node:test";
import assert from "node:assert";
import { JSDOM } from "jsdom";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, "../../wallet/routines.js"), "utf8");
function page(html) {
  const dom = new JSDOM(`<body>${html}</body>`, { url: "https://shop.example/checkout", runScripts: "outside-only" });
  dom.window.HTMLElement.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 100, bottom: 20, width: 100, height: 20 });
  dom.window.HTMLElement.prototype.scrollIntoView = () => {};
  dom.window.TextEncoder = TextEncoder;
  dom.window.eval(src);
  const R = dom.window.NimbusRoutines;
  const events = [];
  dom.window.document.addEventListener("click", (e) => events.push("click:" + (e.target.id || e.target.tagName)), true);
  dom.window.document.addEventListener("change", (e) => events.push("change:" + (e.target.id || e.target.tagName)), true);
  const run = (spec) => R.run(spec, dom.window.document);
  const refOf = (css) => ({ loc: { css } });   // a target by selector: the routine resolves it like any other
  return { dom, run, refOf, events };
}
const NO = { deny_label: "^$" };   // a caller that forgot to pass any deny rule at all

test("select chooses an option by its text and fires change", () => {
  const p = page(`<select id="s" aria-label="Size"><option>Select size</option><option>500 ml</option><option>1 L</option></select>`);
  const ref = p.refOf("#s");
  const r = p.run({ op: "select", target: ref, value: "1 l" });
  assert.strictEqual(r.ok, true);
  assert.strictEqual(r.selected, "1 L");
  assert.strictEqual(p.dom.window.document.getElementById("s").value, "1 L");
  assert.ok(p.events.includes("change:s"));
});
test("select: unknown option, ambiguous option, not a select, disabled option", () => {
  const p = page(`<select id="s" aria-label="Pack"><option>Select</option><option>Pack of 2</option><option>Pack of 3</option><option disabled>Gone</option></select><button id="b">Go</button>`);
  const ref = p.refOf("#s");
  assert.strictEqual(p.run({ op: "select", target: ref, value: "Pack of 9" }).reason, "no_such_option");
  assert.strictEqual(p.run({ op: "select", target: ref, value: "Pack of" }).reason, "ambiguous_option");
  assert.strictEqual(p.run({ op: "select", target: ref, value: "Gone" }).reason, "option_disabled");
  assert.strictEqual(p.run({ op: "select", target: p.refOf("#b"), value: "x" }).reason, "not_a_select");
});
test("select is refused for sensitive drop-downs and in a form that holds a pay control", () => {
  const a = page(`<select id="s" name="cardExpiryMonth"><option>01</option><option>02</option></select>`);
  assert.strictEqual(a.run({ op: "select", target: a.refOf("#s"), value: "02", ...NO }).reason, "sensitive_field");
  const b = page(`<form action="/x"><select id="s" aria-label="EMI"><option>3 months</option><option>6 months</option></select><button type="submit">Place your order</button></form>`);
  const r = b.run({ op: "select", target: b.refOf("#s"), value: "6 months", ...NO });
  assert.strictEqual(r.reason, "pay_control_denied");
  assert.strictEqual(b.dom.window.document.getElementById("s").value, "3 months");
});
test("elements lists a select's options and its current choice, and a radio's state", () => {
  const p = page(`<select aria-label="Size"><option>Select size</option><option selected>M</option></select><input type="radio" aria-label="UPI" checked><input type="radio" aria-label="COD">`);
  const r = p.run({ op: "elements", max: 80, pay_re: "^$", advance_re: "^$", advance_deny: "^$" });
  const sel = r.elements.find((x) => x.kind === "select"), radios = r.elements.filter((x) => x.kind === "choice");
  assert.deepStrictEqual(Array.from(sel.options), ["Select size", "M"]);
  assert.strictEqual(sel.selected, "M");
  assert.deepStrictEqual(Array.from(radios.map((x) => x.checked)), [true, false]);
});
test("a click on a pay control is refused even when the spec carries no deny rule", () => {
  const p = page(`<button id="b">Place your order</button><form action="/spc/place"><button id="c" type="submit">Continue</button></form>`);
  assert.strictEqual(p.run({ op: "click", target: p.refOf("#b") }).reason, "pay_control_denied");
  assert.strictEqual(p.run({ op: "click", target: p.refOf("#c") }).reason, "pay_control_denied");
  assert.ok(!p.events.some((e) => e.startsWith("click:")));
});
test("a click inside a pay button, or on a pay button named by aria-labelledby or aria-label, is refused", () => {
  const p = page(`<button id="b1"><span id="s1">now</span> <span>Place your order</span></button>
    <span id="lbl">Place your order</span><button id="b2" aria-labelledby="lbl"></button>
    <button id="b3" aria-label="Pay now"></button><div role="button" id="b4"><div id="in4">Buy now</div></div>`);
  for (const [css, text] of [["#s1", "now"], ["#b2", null], ["#b3", null], ["#in4", "Buy now"]]) {
    const ref = p.refOf(css);
    assert.strictEqual(p.run({ op: "click", target: ref, ...NO }).reason, "pay_control_denied", css);
  }
  assert.ok(!p.events.some((e) => e.startsWith("click:")));
});
test("an ordinary control still clicks", () => {
  const p = page(`<button id="b">No thanks</button>`);
  const r = p.run({ op: "click", target: p.refOf("#b") });
  assert.strictEqual(r.ok, true);
  assert.ok(p.events.includes("click:b"));
});
test("typing a query is refused when its form would submit a pay control or also takes a card or password", () => {
  const a = page(`<form action="/find"><input id="q" type="text" name="q" placeholder="Search"><button type="submit">Place your order</button></form>`);
  assert.strictEqual(a.run({ op: "type_search", target: a.refOf("#q"), text: "milk", ...NO }).reason, "pay_control_denied");
  assert.strictEqual(a.dom.window.document.getElementById("q").value, "");
  const b = page(`<form action="/find"><input id="q" type="text" name="q" placeholder="Search"><input type="password" name="pw"><button type="submit">Go</button></form>`);
  assert.strictEqual(b.run({ op: "type_search", target: b.refOf("#q"), text: "milk", ...NO }).reason, "not_a_search_box");
  const c = page(`<form action="/find"><input id="q" type="text" name="q" placeholder="Search"><button type="submit">Go</button></form>`);
  assert.strictEqual(c.run({ op: "type_search", target: c.refOf("#q"), text: "milk", ...NO }).ok, true);
});
test("there is no key op, and scroll only scrolls", () => {
  const p = page(`<button>Go</button>`);
  assert.strictEqual(p.run({ op: "key", key: "Enter" }).reason, "unknown_op");
  let moved = 0;
  p.dom.window.scrollBy = () => { moved++; };
  assert.strictEqual(p.run({ op: "scroll", dir: "down" }).ok, true);
  assert.strictEqual(moved, 1);
});
test("red team: a pay control with a harmless label is refused by its code name, link target, form or sibling pay button", () => {
  const p = page(`<button id="a" class="btn" data-testid="place-order">Continue</button>
    <button id="b" onclick="placeOrder()">Next</button>
    <a id="c" href="/cart?step=2&action=place_order">Next</a>
    <a id="d" href="/checkout/submit-order">Continue</a>
    <button id="e"><img alt="Place order"></button>
    <form action="/checkout" id="f1"><button id="g" type="submit">Continue</button><button type="submit">Place your order</button></form>
    <form action="/checkout" id="place-order-form"><button id="h" type="submit">Continue</button></form>
    <button id="i" type="submit" form="f1">Continue</button>
    <button id="j" name="confirmOrder">Done</button>`);
  for (const id of "abcdeghij") assert.strictEqual(p.run({ op: "click", target: p.refOf("#" + id), ...NO }).reason, "pay_control_denied", id);
  assert.ok(!p.events.some((e) => e.startsWith("click:")));
});
test("red team: a select that submits an order form is refused by the form's name", () => {
  const p = page(`<form action="/checkout/place-order"><select id="s" aria-label="Delivery"><option>Standard</option><option>Express</option></select><button type="button">Back</button></form>`);
  assert.strictEqual(p.run({ op: "select", target: p.refOf("#s"), value: "Express", ...NO }).reason, "pay_control_denied");
});
test("ordinary Continue or Skip buttons still click", () => {
  const p = page(`<form action="/checkout/address"><button id="a" type="submit">Continue</button></form><a id="b" href="/checkout/payment-method">Continue to payment</a><button id="c" class="skip-offer">No thanks</button>`);
  for (const id of "abc") assert.strictEqual(p.run({ op: "click", target: p.refOf("#" + id) }).ok, true, id);
});
