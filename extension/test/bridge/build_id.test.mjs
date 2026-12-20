import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { computeBuild, buildId } from "../../src/build_id.js";
import { FILES } from "../../src/build_files.js";

const fx = JSON.parse(fs.readFileSync(new URL("./fixtures/build_id.json", import.meta.url), "utf8"));
const bytes = (rel) => Uint8Array.from(Buffer.from(fx.files[rel], "latin1"));

test("same build id as ext_build.folder_build for the same folder (fixture made by Python)", async () => {
  const version = JSON.parse(fx.files["manifest.json"]).version;
  assert.equal(await computeBuild(version, async (rel) => bytes(rel), fx.list), fx.build);
});

test("a changed file or a missing file changes the id; an unreadable one is skipped, not fatal", async () => {
  const read = async (rel) => bytes(rel);
  const a = await computeBuild("1.2.3", read, fx.list);
  const b = await computeBuild("1.2.3", async (rel) => (rel === "checkout/z.js" ? new Uint8Array([1]) : bytes(rel)), fx.list);
  assert.notEqual(a, b);
  const c = await computeBuild("1.2.3", async (rel) => { if (rel === "checkout/z.js") throw new Error("x"); return bytes(rel); }, fx.list);
  assert.match(c, /^1\.2\.3\+[0-9a-f]{12}$/);
  assert.notEqual(a, c);
});

test("the shipped list is real files, matching what the Python side hashes", () => {
  assert.ok(FILES.includes("manifest.json") && FILES.includes("src/build_files.js") && !FILES.includes("src/build.js"));
  for (const f of FILES) assert.ok(fs.existsSync(new URL("../../" + f, import.meta.url)), f);
});

test("buildId fetches through the runtime, memoises, and never throws", async () => {
  let n = 0;
  const rt = { getManifest: () => ({ version: "9.9.9" }), getURL: (p) => "chrome-extension://x/" + p };
  const fetchFn = async () => { n++; return { ok: true, arrayBuffer: async () => new Uint8Array([1, 2]).buffer }; };
  const id = await buildId(rt, fetchFn);
  assert.match(id, /^9\.9\.9\+[0-9a-f]{12}$/);
  assert.equal(await buildId(rt, fetchFn), id);
  assert.equal(n, FILES.length);
});
