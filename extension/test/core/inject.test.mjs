import test from "node:test";
import assert from "node:assert/strict";
import { build } from "./helpers.mjs";

// The injected func runs in this process: give it a fake page global.
function withPage(ns, mod, fn) {
  const had = globalThis.__nimbus; globalThis.__nimbus = ns ? { [ns]: mod } : {};
  return Promise.resolve(fn()).finally(() => { globalThis.__nimbus = had; });
}

test("page.call runs func in the frame and returns JSON", async () => {
  const { chrome, api } = await build();
  chrome.scripting.handler = async (inj) => [{ frameId: 0, result: await inj.func(...inj.args) }];
  await withPage("snap", { run: (a, b) => ({ sum: a + b }) }, async () => {
    assert.deepEqual(await api.page.call(1, "snap", "run", [2, 3]), { sum: 5 });
  });
});

test("page.call turns a page-side throw into a NimbusError with the page's code", async () => {
  const { chrome, api } = await build();
  chrome.scripting.handler = async (inj) => [{ frameId: 0, result: await inj.func(...inj.args) }];
  await withPage("a", { run() { throw Object.assign(new Error("covered"), { code: "blocked_by_overlay" }); }, async arun() { throw new Error("async"); } }, async () => {
    await assert.rejects(api.page.call(1, "a", "run"), (e) => e.code === "blocked_by_overlay" && e.message === "covered");
    await assert.rejects(api.page.call(1, "a", "arun"), (e) => e.code === "internal");
  });
});

test("page.call injects the files when the namespace is missing, then retries once", async () => {
  const { chrome, api } = await build(); const injected = [];
  chrome.scripting.handler = async (inj) => {
    if (inj.files) { injected.push(inj.files); globalThis.__nimbus = { a: { run: () => "now" } }; return [{ frameId: 0, result: null }]; }
    return [{ frameId: 0, result: await inj.func(...inj.args) }];
  };
  await withPage(null, null, async () => {
    assert.equal(await api.page.call(1, "a", "run", [], { files: ["src/content/a.js"] }), "now");
  });
  assert.deepEqual(injected, [["src/content/a.js"]]);
});

test("page.call without files and no namespace -> unsupported", async () => {
  const { chrome, api } = await build();
  chrome.scripting.handler = async (inj) => [{ frameId: 0, result: await inj.func(...inj.args) }];
  await withPage(null, null, async () => {
    await assert.rejects(api.page.call(1, "a", "run"), (e) => e.code === "unsupported");
  });
});

test("executeScript failures are mapped (restricted, no tab, frame gone)", async () => {
  const { chrome, api } = await build();
  for (const [msg, code] of [["Cannot access contents of url \"chrome://x\". Extension manifest must request permission", "restricted_page"], ["No tab with id: 9.", "no_tab"], ["Frame with ID 2 was removed.", "frame_gone"]]) {
    chrome.scripting.handler = async () => { throw new Error(msg); };
    await assert.rejects(api.page.exec(1, { func: () => 1 }), (e) => e.code === code, msg);
  }
});

test("frame targeting: frameId, allFrames, ensure", async () => {
  const { chrome, api } = await build();
  chrome.scripting.handler = async () => [{ frameId: 0, result: true }, { frameId: 5, result: false }];
  await api.page.exec(1, { func: () => 1, frameId: 5 });
  assert.deepEqual(chrome._scriptingCalls.at(-1).target, { tabId: 1, frameIds: [5] });
  await api.page.exec(1, { func: () => 1, allFrames: true });
  assert.deepEqual(chrome._scriptingCalls.at(-1).target, { tabId: 1, allFrames: true });
  chrome._scriptingCalls.length = 0;
  const r = await api.page.ensure(1, "ns", ["f.js"], { allFrames: true });
  assert.deepEqual(r.injected, [5]);
  assert.deepEqual(chrome._scriptingCalls.at(-1).target, { tabId: 1, frameIds: [5] });
});

test("no frame answered -> frame_gone", async () => {
  const { chrome, api } = await build();
  chrome.scripting.handler = async () => [];
  await assert.rejects(api.page.call(1, "a", "run"), (e) => e.code === "frame_gone");
});
