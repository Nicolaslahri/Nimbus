import test from "node:test";
import assert from "node:assert/strict";
import { register, hasDownloadsPermission, requestDownloadsPermission } from "../../src/ops/downloads.js";
import { makeApi, makeChrome, install } from "./helpers.mjs";

function setup() {
  const c = install(makeChrome());
  const api = makeApi();
  register(api);
  return { ...c, api };
}
const rejects = (p, code) => assert.rejects(p, (e) => e.code === code, "expected " + code);

test("nothing downloads before the optional permission is granted", async () => {
  const { api } = setup();
  assert.equal(await hasDownloadsPermission(), false);
  await rejects(api.call("download", { url: "https://x.com/a.pdf" }), "needs_confirm");
  await rejects(api.call("downloads_list", {}), "needs_confirm");
});

test("after the grant a safe file downloads with a cleaned name", async () => {
  const { api, state, calls } = setup();
  assert.equal(await requestDownloadsPermission(), true);
  const r = await api.call("download", { url: "https://x.com/a.pdf", filename: "../../evil/a.pdf" });
  assert.equal(r.id, 7);
  assert.equal(calls.find((c) => c[0] === "download")[1].filename, "evil/a.pdf");
  assert.equal(calls.find((c) => c[0] === "download")[1].conflictAction, "uniquify");
  assert.equal(state.downloads.length, 1);
});

test("risky types, bad schemes and bad ids are refused", async () => {
  const { api } = setup();
  await requestDownloadsPermission();
  await rejects(api.call("download", { url: "https://x.com/setup.exe" }), "blocked_by_policy");
  await rejects(api.call("download", { url: "https://x.com/a.pdf", filename: "run.bat" }), "blocked_by_policy");
  await rejects(api.call("download", { url: "file:///etc/passwd" }), "bad_args");
  await rejects(api.call("download_wait", { id: "x" }), "bad_args");
  await rejects(api.call("download_wait", { id: 99 }), "bad_args");
  const ok = await api.call("download", { url: "https://x.com/setup.exe", allowRisky: true });
  assert.equal(ok.id, 7);
});

test("download_wait resolves when the state changes, and times out otherwise", async () => {
  const { api, state, chrome } = setup();
  await requestDownloadsPermission();
  await api.call("download", { url: "https://x.com/a.pdf" });
  const slow = await api.call("download_wait", { id: 7, ms: 30 });
  assert.equal(slow.timedOut, true);
  const p = api.call("download_wait", { id: 7, ms: 5000 });
  setTimeout(() => { state.downloads[0].state = "complete"; chrome.downloads.onChanged.fire({ id: 7, state: { current: "complete" } }); }, 20);
  const done = await p;
  assert.equal(done.state, "complete");
  assert.equal(done.filename, "file.bin");
});
