// Review pause and drawing-follow page actions: highlight draws one overlay, unhighlight removes it, a timer removes
// it by itself, probe_el only reads, and none of them dispatches an event to the page.
import test from "node:test";
import assert from "node:assert/strict";
import { open, ok, sleep } from "./helper.mjs";

const HTML = `<body><p>Compose</p>
<button id="send" class="sendbtn" style="position:absolute;left:300px;top:400px;width:100px;height:40px">Send</button>
<button id="discard" disabled aria-label="Discard" style="position:absolute;left:300px;top:460px;width:100px;height:40px">Discard</button></body>`;

async function setup() {
  const t = await open(null, { html: HTML });
  const rect = (el) => ({ left: 300, top: 400, width: 100, height: 40, right: 400, bottom: 440 });
  t.win.document.getElementById("send").getBoundingClientRect = () => rect();
  t.win.document.getElementById("send").getClientRects = () => [rect()];
  t.win.document.getElementById("discard").getBoundingClientRect = () => ({ left: 300, top: 460, width: 100, height: 40, right: 400, bottom: 500 });
  t.log("click", "mousedown", "pointerdown", "input", "change", "submit");
  return t;
}
const overlays = (t) => [...t.doc.querySelectorAll("#__nimbus_review")];

test("highlight draws one ring, never dispatches an event, and replaces the old one", async () => {
  const t = await setup();
  let r = ok(await t.run("highlight", { selector: "#send", seconds: 5 }));
  assert.equal(r.exists, true);
  assert.equal(r.name, "Send");
  assert.deepEqual(r.rect, [300, 400, 100, 40]);
  assert.equal(overlays(t).length, 1);
  const ov = overlays(t)[0];
  assert.match(ov.style.cssText, /pointer-events:\s*none/);
  assert.match(ov.style.cssText, /z-index:\s*2147483647/);
  assert.match(ov.style.cssText, /rgb\(131, 228, 250\)|#83e4fa/i);
  assert.equal(ov.firstChild.textContent, "Nimbus is about to click this");
  assert.deepEqual(t.ev(), [], "the ring never dispatches an event");
  r = ok(await t.run("highlight", { selector: ".sendbtn", label: "Sending to Rahul" }));
  assert.equal(overlays(t).length, 1);
  assert.equal(overlays(t)[0].firstChild.textContent, "Sending to Rahul");
  t.close();
});

test("unhighlight removes the ring and a second call is harmless; a missing element draws nothing", async () => {
  const t = await setup();
  ok(await t.run("highlight", { selector: "#send" }));
  assert.equal(ok(await t.run("unhighlight")).removed, true);
  assert.equal(overlays(t).length, 0);
  assert.equal(ok(await t.run("unhighlight")).removed, false);
  assert.equal(ok(await t.run("highlight", { selector: "#nope" })).exists, false);
  assert.equal(overlays(t).length, 0);
  t.close();
});

test("probe_el only reads: name, box, disabled, url; no scrolling, no ring, no events", async () => {
  const t = await setup();
  let r = ok(await t.run("probe_el", { selector: "#send" }));
  assert.equal(r.exists, true);
  assert.equal(r.name, "Send");
  assert.equal(r.disabled, false);
  assert.ok(r.url);
  assert.equal(ok(await t.run("probe_el", { selector: "#discard", visible: false })).disabled, true);
  assert.equal(ok(await t.run("probe_el", { selector: "#nope" })).exists, false);
  assert.equal(overlays(t).length, 0);
  assert.deepEqual(t.ev(), []);
  t.close();
});

test("draw_anchor tags a stable id and draw_rects finds it again, null once it is gone", async () => {
  const t = await setup();
  const a = ok(await t.run("draw_anchor", { selector: "#send" }));
  assert.equal(a.nd, null, "anchor takes a number, not a selector");
  t.doc.getElementById("send").setAttribute("data-nd", "nd1");
  const r = ok(await t.run("draw_rects", { ids: ["nd1", "nd9"] }));
  assert.deepEqual(r.rects.nd1, [300, 400, 100, 40]);
  assert.equal(r.rects.nd9, null);
  assert.ok(Array.isArray(r.viewport) && Array.isArray(r.chrome));
  t.close();
});
