import test from "node:test";
import assert from "node:assert/strict";
import { open, ok, sleep } from "./helper.mjs";

test("click: full pointer sequence on the target, reports what it clicked", async () => {
  const t = await open("forms");
  t.log("pointerdown", "mousedown", "pointerup", "mouseup", "click");
  const r = ok(await t.run("click", { selector: "#fake-button" }));
  assert.equal(r.clicked, "Custom button");
  assert.deepEqual(t.ev().map((e) => e[0]), ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]);
  t.close();
});

test("click: by ref number through the snapshot resolver, falls back to data-ffn marks", async () => {
  const t = await open("forms");
  t.win.eval(`globalThis.__nimbus.snapshot = { resolve: (n) => n === 7 ? document.getElementById('privacy') : null }`);
  t.win.eval(`window.__c = 0; document.getElementById('privacy').addEventListener('click', e => { e.preventDefault(); window.__c++; })`);
  ok(await t.run("click", { n: 7 }));
  assert.equal(t.win.__c, 1);
  t.win.document.getElementById("cancel").removeAttribute("disabled");
  t.win.document.getElementById("send").setAttribute("data-ffn", "3");
  t.win.eval(`document.getElementById('send').addEventListener('click', () => { window.__c += 10; })`);
  const r = await t.run("click", { n: 3 });
  assert.equal(r.ok, true);
  assert.equal(t.win.__c, 11);
  t.close();
});

test("click: stale ref gives stale_ref with a hint; role/name hint rescues it", async () => {
  const t = await open("forms");
  let r = await t.run("click", { n: 99 });
  assert.equal(r.ok, false);
  assert.equal(r.error.code, "stale_ref");
  assert.match(r.error.hint, /Read the page again/);
  assert.equal(r.error.retryable, true);
  t.win.eval(`window.__c = 0; document.getElementById('privacy').addEventListener('click', e => { e.preventDefault(); window.__c++; })`);
  r = await t.run("click", { n: 99, hint: { role: "link", name: "Privacy policy" } });
  assert.equal(r.ok, true);
  assert.equal(t.win.__c, 1);
  t.close();
});

test("click: by role and name, and by visible text", async () => {
  const t = await open("forms");
  t.win.eval(`window.__c = []; for (const id of ['send','icon-only']) document.getElementById(id).addEventListener('click', e => { e.preventDefault(); window.__c.push(id); })`);
  ok(await t.run("click", { role: "button", name: "Send message" }));
  ok(await t.run("click", { role: "button", name: "Close" }));
  ok(await t.run("click", { text: "Send message" }));
  assert.deepEqual([...t.win.__c], ["send", "icon-only", "send"]);
  t.close();
});

test("click_selector semantics: nth from 1 and from the end, and text filter", async () => {
  const t = await open("forms");
  t.win.eval(`window.__c = []; for (const [i, el] of document.querySelectorAll('input[type=radio]').entries()) el.addEventListener('click', () => window.__c.push(i))`);
  ok(await t.run("click", { selector: "input[type=radio]", nth: 2 }));
  ok(await t.run("click", { selector: "input[type=radio]", nth: -2 }));
  assert.deepEqual([...t.win.__c], [1, 0]);
  const r = await t.run("click", { selector: "input[type=radio]", nth: 5, wait_ms: 100 });
  assert.equal(r.error.code, "bad_args");
  assert.match(r.error.message, /only 2/);
  ok(await t.run("click", { selector: "a", text: "privacy" }));
  t.close();
});

test("click: covered by a cookie dialog -> blocked_by_overlay with a hint; works after accepting", async () => {
  const t = await open("overlay");
  let r = await t.run("click", { selector: "#buy" });
  assert.equal(r.ok, false);
  assert.equal(r.error.code, "blocked_by_overlay");
  assert.match(r.error.hint, /dialog|banner/);
  assert.ok(r.error.detail.blocker);
  ok(await t.run("click", { selector: "#accept" }));
  assert.deepEqual([...t.win.__clicks], ["accept"]);
  r = ok(await t.run("click", { selector: "#buy" }));   // pointer-events:none cover does not block
  assert.deepEqual([...t.win.__clicks], ["accept", "buy"]);
  t.close();
});

test("click: invisible but hit-testable cover blocks; force goes through", async () => {
  const t = await open("overlay");
  ok(await t.run("click", { selector: "#accept" }));
  let r = await t.run("click", { selector: "#other" });
  assert.equal(r.error.code, "blocked_by_overlay");
  ok(await t.run("click", { selector: "#other", force: true }));
  assert.ok(t.win.__clicks.includes("other"));
  t.close();
});

test("click: hidden element -> not_visible with the reason; disabled -> not_visible/disabled", async () => {
  const t = await open("forms");
  let r = await t.run("click", { selector: "input[name=hp]", visible: false });
  assert.equal(r.error.code, "not_visible");
  assert.match(r.error.message, /display:none|not visible/);
  r = await t.run("click", { selector: "#cancel" });
  assert.equal(r.error.code, "not_visible");
  assert.equal(r.error.detail.reason, "disabled");
  t.close();
});

test("click: a file input is refused with a pointer to upload_set", async () => {
  const t = await open("upload");
  const r = await t.run("click", { selector: "#doc" });
  assert.equal(r.error.code, "unsupported");
  assert.match(r.error.hint, /upload_set/);
  t.close();
});

test("click: right and double click, modifiers", async () => {
  const t = await open("forms");
  t.log("contextmenu", "dblclick", "click");
  t.win.eval(`window.__m = []; document.getElementById('fake-button').addEventListener('click', e => window.__m.push([e.ctrlKey, e.detail]))`);
  ok(await t.run("click", { selector: "#fake-button", button: "right" }));
  ok(await t.run("click", { selector: "#fake-button", double: true }));
  ok(await t.run("click", { selector: "#fake-button", modifiers: "ctrl" }));
  const names = t.ev().map((e) => e[0]);
  assert.deepEqual(names, ["contextmenu", "click", "click", "dblclick", "click"]);
  assert.deepEqual(JSON.parse(JSON.stringify(t.win.__m)).pop(), [true, 1]);
  t.close();
});

test("click: finds an element that appears late (selector waits)", async () => {
  const t = await open("forms");
  t.win.setTimeout(() => { const b = t.doc.createElement("button"); b.id = "late"; b.textContent = "Late"; t.doc.body.appendChild(b); }, 200);
  const r = ok(await t.run("click", { selector: "#late", wait_ms: 2000 }));
  assert.equal(r.clicked, "Late");
  const miss = await t.run("click", { selector: "#never", wait_ms: 150 });
  assert.equal(miss.error.code, "stale_ref");
  t.close();
});

test("click: sees through open shadow roots", async () => {
  const t = await open("shadowOpen");
  const host = t.doc.querySelector("*:not(html):not(body):not(head)") && t.win.eval(`(() => { for (const e of document.querySelectorAll('*')) if (e.shadowRoot && e.shadowRoot.querySelector('button')) return e.tagName; return null; })()`);
  assert.ok(host, "fixture has a shadow host with a button");
  t.win.eval(`window.__c = 0; for (const e of document.querySelectorAll('*')) if (e.shadowRoot) for (const b of e.shadowRoot.querySelectorAll('button')) b.addEventListener('click', () => window.__c++)`);
  ok(await t.run("click", { role: "button" }));
  assert.equal(t.win.__c, 1);
  t.close();
});

test("click: result reports new-tab links and prepare mode returns a point without clicking", async () => {
  const t = await open("forms", { });
  t.doc.getElementById("privacy").setAttribute("target", "_blank");
  t.win.eval(`window.__c = 0; document.getElementById('privacy').addEventListener('click', e => { e.preventDefault(); window.__c++; })`);
  let r = await t.run("click", { selector: "#privacy", prepare: true });
  assert.equal(t.win.__c, 0);
  assert.equal(r.point.length, 2);
  r = ok(await t.run("click", { selector: "#privacy" }));
  assert.equal(r.opens_new_tab, true);
  t.close();
});

test("click: an invisible custom checkbox is toggled through its visible label", async () => {
  const t = await open("forms");
  const cb = t.doc.querySelector("input[name=news]");
  cb.style.opacity = "0";
  cb.style.display = "none";
  t.doc.querySelector("label:has(input[name=news])").style.display = "block";
  const r = ok(await t.run("click", { selector: "input[name=news]", visible: false }));
  assert.equal(r.via, "label");
  assert.equal(cb.checked, true);
  t.close();
});
