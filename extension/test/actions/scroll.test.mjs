import test from "node:test";
import assert from "node:assert/strict";
import { open, ok } from "./helper.mjs";

test("scroll: page scrolls by dy, reports position and edges", async () => {
  const t = await open("long");
  let r = ok(await t.run("scroll", { dy: 300 }));
  assert.equal(r.y, 300);
  assert.equal(r.moved, true);
  assert.equal(r.at_top, false);
  r = ok(await t.run("scroll", { to: "bottom" }));
  assert.equal(r.at_bottom, true);
  r = ok(await t.run("scroll", { dy: 500 }));
  assert.equal(r.moved, false);
  assert.match(r.hint, /bottom/);
  r = ok(await t.run("scroll", { to: "top" }));
  assert.equal(r.y, 0);
  assert.equal(r.at_top, true);
  t.close();
});

test("scroll: default is a screenful-ish 600, pages:1 scrolls 90% of the viewport", async () => {
  const t = await open("long");
  let r = ok(await t.run("scroll", {}));
  assert.equal(r.y, 600);
  r = ok(await t.run("scroll", { to: "top" }));
  r = ok(await t.run("scroll", { pages: 1 }));
  assert.equal(r.y, Math.round(800 * 0.9));
  t.close();
});

test("scroll: an element with no delta is brought into view", async () => {
  const t = await open("long");
  const last = t.win.eval(`(() => { const all = document.querySelectorAll('p,h2,li,div'); return all[all.length - 1].tagName; })()`);
  assert.ok(last);
  t.doc.body.insertAdjacentHTML("beforeend", `<button id="far" data-rect="20,3000,100,30">Far away</button>`);
  const r = ok(await t.run("scroll", { selector: "#far" }));
  assert.equal(r.in_view, true);
  assert.ok(r.y > 2000);
  t.close();
});

test("scroll: a nested scroll container scrolls when the page cannot, and when named", async () => {
  const t = await open("forms");
  t.doc.body.insertAdjacentHTML("beforeend", `<div id="panel" style="overflow-y:auto" data-rect="20,100,300,200"><div id="row" data-rect="20,100,300,40">row</div></div>`);
  const panel = t.doc.getElementById("panel");
  let top = 0;
  Object.defineProperty(panel, "scrollHeight", { configurable: true, get: () => 1000 });
  Object.defineProperty(panel, "clientHeight", { configurable: true, get: () => 200 });
  Object.defineProperty(panel, "scrollTop", { configurable: true, get: () => top, set: (v) => { top = v; } });
  panel.scrollBy = (o) => { top = Math.max(0, Math.min(800, top + (o.top || 0))); };
  const r = ok(await t.run("scroll", { selector: "#row", dy: 300 }));   // the row is inside the panel: the panel scrolls
  assert.equal(top, 300);
  assert.equal(r.container.id, "panel");
  assert.equal(r.y, 300);
  t.close();
});

test("scroll: the page gets to see the wheel first (virtual lists); cancelled wheel is reported", async () => {
  const t = await open("long");
  t.win.eval(`window.__w = []; document.addEventListener('wheel', e => { window.__w.push(e.deltaY); e.preventDefault(); }, { passive: false })`);
  const r = ok(await t.run("scroll", { dy: 200 }));
  assert.deepEqual([...t.win.__w], [200]);
  assert.equal(r.handled_by_page, true);
  assert.equal(r.y, 0);
  t.close();
});
