// origin.js against the shared golden vectors (tests/vectors/origin.json, also run by the Python twin) plus extras.
const fs = require("fs"), path = require("path");
const { test, run, assert } = require("./lib.cjs");
const W = path.join(__dirname, "..", "wallet");
require(path.join(W, "psl_data.js"));
const O = require(path.join(W, "origin.js"));
const V = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "..", "tests", "vectors", "origin.json"), "utf8"));

test("vectors: every case in 'cases' (ok and reason)", () => {
  const bad = [];
  for (const c of V.cases) {
    const v = O.originMatches(c.origin, c.binding || V.binding);
    if (v.ok !== c.ok || (c.reason !== undefined && v.reason !== c.reason)) bad.push(`${c.name}: ${c.origin} -> ${v.ok}/${v.reason}, want ${c.ok}/${c.reason}`);
  }
  assert.deepStrictEqual(bad, []);
});
test("vectors: parse", () => {
  for (const [input, origin, reason] of V.parse) {
    if (origin) assert.strictEqual(O.parseOrigin(input).origin, origin, input);
    else assert.throws(() => O.parseOrigin(input), (e) => e.reason === reason, input + " " + reason);
  }
});
test("vectors: etld1", () => { for (const [h, want] of V.etld1) assert.strictEqual(O.etld1(h), want, h); });
test("vectors: skeleton", () => { for (const [s, want] of V.skeleton) assert.strictEqual(O.skeleton(s), O.skeleton(want), s); });
test("vectors: mixed_script", () => { for (const [s, want] of V.mixed_script) assert.strictEqual(O.isMixedScript(s), want, s); });
test("vectors: confusable table is identical to the Python one", () => { assert.deepStrictEqual(O.CONFUSABLES, V.confusables); });

const B = { origins: ["https://blinkit.com"], payment_iframe_origins: ["https://checkout.razorpay.com"] };
test("a payment iframe origin never receives a login or address role", () => {
  assert.strictEqual(O.originMatches("https://checkout.razorpay.com", B, { role: "cc-number" }).ok, true);
  assert.strictEqual(O.originMatches("https://checkout.razorpay.com", B, { role: "password" }).ok, false);
  assert.strictEqual(O.originMatches("https://checkout.razorpay.com", B, { role: "address-line1" }).ok, false);
});
test("look-alike hosts are refused with a suspicious reason", () => {
  for (const o of ["https://blinklt.com", "https://b1inkit.com", "https://blinkit.com.evil.test", "https://xn--blinkt-5ve.com"]) {
    const v = O.originMatches(o, B); assert.strictEqual(v.ok, false, o);
  }
  assert.strictEqual(O.originMatches("https://blinklt.com", B).reason, "lookalike");
  assert.strictEqual(O.originMatches("https://blinkit.com.evil.test", B).reason, "embedded_domain");
});
test("strictRefusal: http, punycode and plain https", () => {
  assert.strictEqual(O.strictRefusal("http://blinkit.com"), "not_https");
  assert.strictEqual(O.strictRefusal("https://xn--80ak6aa92e.com"), "punycode");
  assert.strictEqual(O.strictRefusal("https://xn--pple-43d.com"), "mixed_script");
  assert.strictEqual(O.strictRefusal("https://blinkit.com"), null);
  assert.strictEqual(O.strictRefusal("null"), "malformed");
});
run("origin").then((f) => process.exit(f ? 1 : 0));
