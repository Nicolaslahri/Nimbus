import test from "node:test";
import assert from "node:assert/strict";
import { sanitizeProfile, isForbiddenKey } from "../../src/profile/schema.js";
import { classifyField, buildPlan } from "../../src/profile/match.js";
import { saveProfile, getProfile, listProfiles, deleteProfile, setActiveProfile } from "../../src/profile/store.js";
import { makeChrome, install } from "./helpers.mjs";

test("credentials and unknown keys never make it into a profile", () => {
  const { profile, dropped } = sanitizeProfile({ email: " a@b.com ", password: "x", cardNumber: "4111", ssn: "1", apiKey: "k", otp: "1", hobby: "x", fullName: "Ada Lovelace" });
  assert.deepEqual(Object.keys(profile).sort(), ["email", "firstName", "fullName", "lastName"]);
  assert.equal(profile.firstName, "Ada");
  assert.equal(profile.lastName, "Lovelace");
  for (const k of ["password", "cardNumber", "ssn", "apiKey", "otp", "hobby"]) assert.ok(dropped.includes(k), k);
  assert.ok(isForbiddenKey("accountNumber"));
});

test("values are trimmed, control characters removed, length capped", () => {
  const { profile } = sanitizeProfile({ city: "  Pune\n\t ", organization: "x".repeat(500) });
  assert.equal(profile.city, "Pune");
  assert.equal(profile.organization.length, 200);
});

test("classifyField uses autocomplete first, then labels, and flags credentials", () => {
  assert.equal(classifyField({ type: "text", autocomplete: "given-name" }).key, "firstName");
  assert.equal(classifyField({ type: "text", autocomplete: "shipping postal-code" }).key, "postalCode");
  assert.equal(classifyField({ type: "email" }).key, "email");
  assert.equal(classifyField({ type: "text", label: "Mobile number" }).key, "phone");
  assert.equal(classifyField({ type: "text", name: "zip" }).key, "postalCode");
  assert.equal(classifyField({ type: "text", label: "Last name" }).key, "lastName");
  assert.equal(classifyField({ type: "text", label: "Address line 2" }).key, "addressLine2");
  assert.equal(classifyField({ type: "text", label: "Street address" }).key, "addressLine1");
  assert.equal(classifyField({ type: "text", label: "Your name" }).key, "fullName");
  for (const f of [{ type: "password" }, { type: "text", autocomplete: "cc-number" }, { type: "text", label: "Card number" }, { type: "text", name: "cvv" },
                   { type: "text", label: "One-time code" }, { type: "text", autocomplete: "one-time-code" }, { type: "text", label: "Aadhaar" }, { type: "text", name: "iban" }]) {
    const c = classifyField(f);
    assert.equal(c.key, null, JSON.stringify(f));
    assert.equal(c.sensitive, true, JSON.stringify(f));
  }
  assert.equal(classifyField({ type: "hidden", name: "email" }).key, null);
  assert.equal(classifyField({ type: "text", label: "Favourite colour" }).key, null);
});

test("buildPlan skips filled fields, missing values and sensitive fields", () => {
  const fields = [
    { ref: 0, frameId: 0, sig: "s0", type: "email", label: "Email" },
    { ref: 1, frameId: 0, sig: "s1", type: "text", label: "First name", filled: true },
    { ref: 2, frameId: 0, sig: "s2", type: "text", label: "Phone" },
    { ref: 3, frameId: 0, sig: "s3", type: "password", label: "Password" },
    { ref: 4, frameId: 0, sig: "s4", type: "text", label: "Last name" },
  ];
  const { plan, skipped } = buildPlan(fields, { email: "a@b.com", firstName: "Ada", lastName: "L" });
  assert.deepEqual(plan.map((p) => p.key), ["email", "lastName"]);
  const reasons = Object.fromEntries(skipped.map((s) => [s.label, s.reason]));
  assert.match(reasons["First name"], /already/);
  assert.match(reasons["Phone"], /no phone/);
  assert.match(reasons["Password"], /credential/);
  assert.equal(buildPlan(fields, { firstName: "Ada" }, { overwrite: true }).plan[0].key, "firstName");
  assert.equal(buildPlan(fields, { email: "a@b.com", lastName: "L" }, { only: ["email"] }).plan.length, 1);
});

test("profile store round trip, several profiles, and no credentials stored", async () => {
  const c = install(makeChrome());
  const r = await saveProfile("home", { email: "a@b.com", password: "no" });
  assert.deepEqual(r.dropped, ["password"]);
  await saveProfile("work", { email: "w@b.com" });
  assert.equal((await getProfile()).id, "home");
  assert.equal((await getProfile("work")).profile.email, "w@b.com");
  await setActiveProfile("work");
  assert.equal((await getProfile()).profile.email, "w@b.com");
  assert.deepEqual((await listProfiles()).ids.sort(), ["home", "work"]);
  assert.ok(!JSON.stringify(c.state.storageLocal).includes("password"));
  await deleteProfile("work");
  assert.equal((await listProfiles()).active, "home");
  await assert.rejects(setActiveProfile("nope"));
});
