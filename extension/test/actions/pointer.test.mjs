import test from "node:test";
import assert from "node:assert/strict";
import { open, ok } from "./helper.mjs";

test("hover: full enter sequence, menus open, title and tooltip reported", async () => {
  const t = await open("hover");
  t.log("pointerover", "mouseover", "mouseenter", "mousemove");
  const r = ok(await t.run("hover", { selector: "#tip-target", hold_ms: 10 }));
  assert.equal(t.win.__hovered, "tip-target");
  assert.equal(r.title, "More info");
  const names = t.ev().map((e) => e[0]);
  assert.ok(names.indexOf("pointerover") < names.indexOf("mouseover"));
  assert.ok(names.includes("mouseenter"));
  ok(await t.run("hover", { selector: "#trigger", hold_ms: 10 }));
  assert.equal(t.doc.getElementById("menu").style.display, "block");
  t.close();
});

test("hover: hovering through an overlay still works (menus sit under banners), strict refuses", async () => {
  const t = await open("overlay");
  ok(await t.run("hover", { selector: "#buy", hold_ms: 0 }));
  const r = await t.run("hover", { selector: "#buy", strict: true, retries: 0 });
  assert.equal(r.error.code, "blocked_by_overlay");
  t.close();
});

test("drag: a mouse drag moves through steps from source to target", async () => {
  const t = await open("dragdrop");
  const r = ok(await t.run("drag", { selector: "#thumb", dx: 100, dy: 0, mode: "mouse", steps: 5 }));
  assert.equal(r.mode, "mouse");
  const m = JSON.parse(JSON.stringify(t.win.__mouse));
  const down = m.find((e) => e[0] === "mousedown");
  assert.ok(down);
  assert.equal(m.at(-1)[0], "mouseup");
  const moves = m.filter((e) => e[0] === "mousemove");
  assert.ok(moves.length >= 5);
  assert.ok(moves.at(-1)[1] > moves[0][1], "moves to the right");
  assert.equal(m.at(-1)[1] - down[1], 100);
  t.close();
});

test("drag: draggable items use HTML5 drag events and drop on the target element", async () => {
  const t = await open("dragdrop");
  const r = ok(await t.run("drag", { selector: "#a", to_selector: "#bin" }));
  assert.equal(r.mode, "html5");
  const dnd = JSON.parse(JSON.stringify(t.win.__dnd));
  const kinds = dnd.map((e) => e[0]);
  assert.equal(kinds[0], "dragstart");
  assert.ok(kinds.includes("dragenter"));
  assert.ok(kinds.includes("dragover"));
  assert.ok(kinds.includes("drop"));
  assert.equal(kinds.at(-1), "dragend");
  assert.deepEqual(dnd.find((e) => e[0] === "drop"), ["drop", "bin"]);
  t.close();
});

test("drag: needs a destination; by ref and by coordinates", async () => {
  const t = await open("dragdrop");
  let r = await t.run("drag", { selector: "#a" });
  assert.equal(r.error.code, "bad_args");
  r = ok(await t.run("drag", { selector: "#b", to_x: 450, to_y: 100, mode: "html5" }));
  assert.equal(r.to[0], 450);
  t.close();
});
