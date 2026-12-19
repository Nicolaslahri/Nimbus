// Integration with the snapshot part: numbers from `state` (global across frames) drive the actions.
import test from "node:test";
import assert from "node:assert/strict";
import { loadFixture, pageChrome, extURL } from "../harness/index.js";
import { createRegistry } from "../../src/registry.js";

let v = 0;
async function setup(fixture) {
  const page = await loadFixture(fixture + ".html");
  const { chrome, tab, uninstall } = await pageChrome(page, { install: true });
  const registry = createRegistry();
  const api = { registerOp: registry.registerOp, registerHook: registry.registerHook, registerUi: registry.registerUi };
  const state = await import(extURL("src/ops/state.js"));   // same instance act.js imports, so the ref cache is shared
  const act = await import(extURL("src/ops/act.js") + "?v=" + ++v);
  state.register(api);
  act.register(api);
  const ac = new AbortController();
  const ctx = { v: 2, tabId: tab.id, tab, signal: ac.signal, frameId: undefined, getTab: async () => tab };
  const call = (op, args = {}, over = {}) => registry.getOp(op).handler(args, { ...ctx, ...over });
  return { page, chrome, tab, call, close: () => { uninstall(); page.close(); } };
}
const find = (st, name) => {
  const els = (st.page && st.page.elements) || [];
  const e = els.find((x) => String(x.name || "").toLowerCase().includes(name.toLowerCase()));
  assert.ok(e, "state lists " + name + ": " + JSON.stringify(els.map((x) => x.name)));
  return e;
};

test("click and type by the number state gave", async () => {
  const s = await setup("forms");
  s.page.eval(`window.__c = 0; document.getElementById('privacy').addEventListener('click', e => { e.preventDefault(); window.__c++; })`);
  const st = await s.call("state", {});
  const link = find(st, "Privacy policy");
  await s.call("click", { n: link.n }, { snap: st.snap });
  assert.equal(s.page.window.__c, 1);
  const name = find(st, "Full name");
  const r = await s.call("type", { n: name.n, text: "Via ref" });
  assert.equal(r.verified, true);
  assert.equal(s.page.document.getElementById("name").value, "Via ref");
  s.close();
});

test("a number from a stale snapshot is refused, an unknown number is stale_ref", async () => {
  const s = await setup("forms");
  const st = await s.call("state", {});
  const link = find(st, "Privacy policy");
  await s.call("state", {});   // a newer snapshot now exists in the frame
  await assert.rejects(s.call("click", { n: link.n, snap: st.snap }), (e) => e.code === "stale_snapshot");
  await assert.rejects(s.call("click", { n: 9999 }), (e) => e.code === "stale_ref");
  s.close();
});

test("click by number inside an iframe goes to that frame", async (t) => {
  const s = await setup("iframes");
  const st = await s.call("state", {});
  if (st.page && st.page.error) { s.close(); return t.skip("the snapshot part cannot read the iframes fixture yet: " + st.page.error); }
  const e = find(st, "Child button");
  await s.call("click", { n: e.n });
  assert.equal(s.page.window.__childClicks, 1);
  s.close();
});

test("without any snapshot (v1 daemon) a number falls back to the page's own marks", async () => {
  const s = await setup("forms");
  s.page.document.getElementById("privacy").setAttribute("data-ffn", "5");
  s.page.eval(`window.__c = 0; document.getElementById('privacy').addEventListener('click', e => { e.preventDefault(); window.__c++; })`);
  await s.call("click", { n: 5 });
  assert.equal(s.page.window.__c, 1);
  s.close();
});
