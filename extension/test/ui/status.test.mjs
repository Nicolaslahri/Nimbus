import test from "node:test";
import assert from "node:assert/strict";
import { toUiStatus, siteModeFromLevel, levelFromSiteMode, profileToSchema, profileToUi, hostFromOrigin, stripWildcard } from "../../src/ui/status.js";

test("bridge states map to the states the popup knows", () => {
  const b = { enabled: true, paired: true };
  assert.equal(toUiStatus({ ...b, state: "connected", daemon: { version: "9" } }).state, "connected");
  assert.equal(toUiStatus({ ...b, state: "connected", daemon: { version: "9" } }).daemon, "9");
  assert.equal(toUiStatus({ ...b, state: "backoff" }).state, "offline");
  assert.equal(toUiStatus({ ...b, state: "incompatible" }).state, "offline");
  assert.equal(toUiStatus({ ...b, state: "connecting" }).state, "connecting");
  assert.equal(toUiStatus({ ...b, state: "auth_failed" }).state, "auth_failed");
  assert.equal(toUiStatus({ ...b, state: "replaced" }).state, "replaced");
  assert.equal(toUiStatus({ ...b, enabled: false, state: "disabled" }).state, "paused");
  assert.equal(toUiStatus({ enabled: true, paired: false, state: "backoff" }).state, "unpaired");
  assert.equal(toUiStatus(null).state, "unpaired");
});

test("lastError becomes text", () => {
  assert.equal(toUiStatus({ enabled: true, paired: true, state: "backoff", lastError: { message: "refused" } }).lastError, "refused");
});

test("site modes round-trip", () => {
  assert.equal(siteModeFromLevel("allow", "default"), "ask");
  assert.equal(siteModeFromLevel("allow", "user"), "allow");
  assert.equal(siteModeFromLevel("readonly", "default"), "readonly");
  assert.equal(siteModeFromLevel("block", "user"), "blocked");
  assert.equal(levelFromSiteMode("allow"), "allow");
  assert.equal(levelFromSiteMode("ask"), null);
  assert.equal(levelFromSiteMode("blocked"), "block");
  assert.throws(() => levelFromSiteMode("nope"));
});

test("profile keys translate both ways and secrets never appear", () => {
  const schema = profileToSchema({ address1: "1 Main", postal: "123", company: "Acme", fullName: "Ada", password: "x" });
  assert.deepEqual(schema, { addressLine1: "1 Main", postalCode: "123", organization: "Acme", fullName: "Ada" });
  assert.deepEqual(profileToUi({ addressLine1: "1 Main", postalCode: "123", organization: "Acme", jobTitle: "x" }), { address1: "1 Main", postal: "123", company: "Acme" });
});

test("host helpers", () => {
  assert.equal(hostFromOrigin("https://Example.com:8080"), "example.com");
  assert.equal(hostFromOrigin("file://"), "");
  assert.equal(stripWildcard("*.Bank.com"), "bank.com");
});
