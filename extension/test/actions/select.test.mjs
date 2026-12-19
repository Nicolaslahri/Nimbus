import test from "node:test";
import assert from "node:assert/strict";
import { open, ok } from "./helper.mjs";

test("select: native by label, by value, by 1-based index; fires input and change", async () => {
  const t = await open("select");
  t.log("input", "change");
  let r = ok(await t.run("select", { selector: "#country", option: "India" }));
  assert.deepEqual(r.selected, ["India"]);
  assert.equal(t.doc.getElementById("country").value, "in");
  ok(await t.run("select", { selector: "#country", value: "us" }));
  assert.equal(t.doc.getElementById("country").value, "us");
  ok(await t.run("select", { selector: "#size", index: 3 }));
  assert.equal(t.doc.getElementById("size").value, "L");
  assert.equal(t.win.__changes, 3);
  assert.ok(t.ev().some((e) => e[0] === "input"));
  t.close();
});

test("select: partial label match, unknown option lists the choices, disabled option refused", async () => {
  const t = await open("select");
  ok(await t.run("select", { selector: "#country", option: "united" }));
  assert.equal(t.doc.getElementById("country").value, "us");
  let r = await t.run("select", { selector: "#country", option: "Narnia" });
  assert.equal(r.error.code, "bad_args");
  assert.match(r.error.hint, /India/);
  assert.ok(r.error.detail.options.includes("United States"));
  r = await t.run("select", { selector: "#country", option: "Germany" });
  assert.equal(r.error.code, "bad_args");
  assert.match(r.error.message, /disabled/);
  t.close();
});

test("select: multiple takes a list and replaces the old choice", async () => {
  const t = await open("select");
  const r = ok(await t.run("select", { selector: "#multi", options: ["Cheese", "Basil"] }));
  assert.deepEqual(r.selected, ["Cheese", "Basil"]);
  ok(await t.run("select", { selector: "#multi", option: "Olives" }));
  assert.deepEqual([...t.doc.getElementById("multi").selectedOptions].map((o) => o.text), ["Olives"]);
  const bad = await t.run("select", { selector: "#size", options: ["S", "L"] });
  assert.equal(bad.error.code, "bad_args");
  t.close();
});

test("select: custom combobox opens, picks the option by text, ignores disabled ones", async () => {
  const t = await open("select");
  const r = ok(await t.run("select", { selector: "#combo", option: "Banana" }));
  assert.deepEqual(r.selected, ["Banana"]);
  assert.equal(t.win.__picked, "Banana");
  const bad = await t.run("select", { selector: "#combo", option: "Zucchini" });
  assert.equal(bad.error.code, "bad_args");
  assert.match(bad.error.hint, /Apple/);
  t.close();
});

test("select: a datalist input takes the value; a checkbox can be set with checked", async () => {
  const t = await open("select");
  const r = ok(await t.run("select", { selector: "input[list]", option: "delhi" }));
  assert.deepEqual(r.selected, ["Delhi"]);
  const f = await open("forms");
  ok(await f.run("select", { selector: "input[name=news]", checked: true }));
  assert.equal(f.doc.querySelector("input[name=news]").checked, true);
  ok(await f.run("select", { selector: "input[name=news]", checked: true }));
  assert.equal(f.doc.querySelector("input[name=news]").checked, true);
  ok(await f.run("select", { selector: "input[name=news]", checked: false }));
  assert.equal(f.doc.querySelector("input[name=news]").checked, false);
  t.close(); f.close();
});
