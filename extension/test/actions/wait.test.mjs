import test from "node:test";
import assert from "node:assert/strict";
import { open, ok, sleep } from "./helper.mjs";

test("wait_for: selector appears later -> returns as soon as it does", async () => {
  const t = await open("forms");
  t.win.setTimeout(() => t.doc.body.insertAdjacentHTML("beforeend", `<div id="result" data-rect="20,600,100,30">Done</div>`), 150);
  const t0 = Date.now();
  const r = ok(await t.run("wait_for", { selector: "#result", timeout: 3000 }));
  assert.deepEqual(r.met, ["selector"]);
  assert.ok(Date.now() - t0 < 1500, "did not wait for the whole timeout");
  t.close();
});

test("wait_for: states hidden / detached, count, and text / text_gone", async () => {
  const t = await open("forms");
  t.win.setTimeout(() => { t.doc.getElementById("privacy").style.display = "none"; }, 100);
  ok(await t.run("wait_for", { selector: "#privacy", state: "hidden", timeout: 2000 }));
  t.win.setTimeout(() => t.doc.getElementById("fake-button").remove(), 100);
  ok(await t.run("wait_for", { selector: "#fake-button", state: "detached", timeout: 2000 }));
  ok(await t.run("wait_for", { selector: "input[type=radio]", count: 2, timeout: 500 }));
  ok(await t.run("wait_for", { text: "contact us", timeout: 500 }));
  t.win.setTimeout(() => { t.doc.querySelector("h1").textContent = "Thanks"; }, 100);
  ok(await t.run("wait_for", { text_gone: "Contact us", timeout: 2000 }));
  t.close();
});

test("wait_for: timeout is a structured error naming what is still unmet", async () => {
  const t = await open("forms");
  const t0 = Date.now();
  const r = await t.run("wait_for", { selector: "#never", timeout: 300 });
  assert.equal(r.ok, false);
  assert.equal(r.error.code, "timeout");
  assert.deepEqual(r.error.detail.unmet, ["selector"]);
  assert.ok(Date.now() - t0 < 1500);
  t.close();
});

test("wait_for: any mode returns on the first condition", async () => {
  const t = await open("forms");
  const r = ok(await t.run("wait_for", { selector: "#never", text_gone: "Not on this page", any: true, timeout: 500 }));
  assert.deepEqual(r.met, ["text_gone"]);
  t.close();
});

test("wait_for: dom_settle waits for a quiet DOM", async () => {
  const t = await open("forms");
  let n = 0;
  const iv = t.win.setInterval(() => { t.doc.body.appendChild(t.doc.createElement("i")); if (++n >= 6) t.win.clearInterval(iv); }, 40);
  const t0 = Date.now();
  const r = ok(await t.run("wait_for", { dom_settle: 150, timeout: 3000 }));
  assert.ok(Date.now() - t0 >= 6 * 40, "waited through the churn");
  assert.deepEqual(r.met, ["dom_settle"]);
  t.close();
});

test("wait_for: network_idle uses the hook's in-flight count", async () => {
  const t = await open("forms");
  t.win.eval(`document.dispatchEvent(new CustomEvent('__nimbus_net', { detail: JSON.stringify({ inflight: 1, last: performance.now() }) }))`);
  t.win.setTimeout(() => t.win.eval(`document.dispatchEvent(new CustomEvent('__nimbus_net', { detail: JSON.stringify({ inflight: 0, last: performance.now() }) }))`), 200);
  const t0 = Date.now();
  ok(await t.run("wait_for", { network_idle: 100, timeout: 3000 }));
  assert.ok(Date.now() - t0 >= 250);
  t.close();
});

test("wait_for: no condition is bad_args; abort ends a wait with stopped", async () => {
  const t = await open("forms");
  let r = await t.run("wait_for", {});
  assert.equal(r.error.code, "bad_args");
  const p = t.run("wait_for", { selector: "#never", timeout: 5000 });
  await sleep(100);
  t.win.eval(`globalThis.__nimbus.actions.abort()`);
  r = await p;
  assert.equal(r.error.code, "stopped");
  t.close();
});

test("net-main hook counts fetches and reports through the document event", async () => {
  const t = await open("forms");
  const seen = [];
  t.doc.addEventListener("__nimbus_net", (e) => seen.push(JSON.parse(e.detail)));
  let resolveFetch;
  t.win.fetch = () => new Promise((res) => { resolveFetch = res; });
  t.page.inject("src/content/actions/net-main.js");
  const p = t.win.fetch("/x");
  assert.equal(seen.at(-1).inflight, 1);
  resolveFetch({});
  await p;
  await sleep(0);
  assert.equal(seen.at(-1).inflight, 0);
  t.close();
});
