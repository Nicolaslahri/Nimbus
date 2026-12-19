import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const m = JSON.parse(readFileSync(join(ROOT, "manifest.json"), "utf8"));
const has = (rel) => existsSync(join(ROOT, rel));

test("manifest is MV3 with a module service worker that exists", () => {
  assert.equal(m.manifest_version, 3);
  assert.equal(m.minimum_chrome_version, "116");
  assert.equal(m.background.service_worker, "src/background.js");
  assert.equal(m.background.type, "module");
  assert.ok(has(m.background.service_worker));
});

test("permissions are minimal", () => {
  assert.deepEqual([...m.permissions].sort(), ["activeTab", "alarms", "scripting", "storage"]);
  assert.deepEqual([...m.optional_permissions].sort(), ["debugger", "downloads", "nativeMessaging"]);   // nativeMessaging: the opt-in wallet, asked for in Options
  assert.deepEqual(m.optional_host_permissions, ["<all_urls>"]);
  assert.equal(m.host_permissions, undefined, "no host access at install time");
  assert.equal(m.content_scripts, undefined, "nothing runs on a page until the daemon asks");
  assert.equal(m.externally_connectable, undefined);
  assert.equal(m.web_accessible_resources, undefined);
});

test("CSP forbids remote and inline script", () => {
  const csp = m.content_security_policy.extension_pages;
  assert.match(csp, /script-src 'self'/);
  assert.doesNotMatch(csp, /unsafe-eval|unsafe-inline|https?:/);
});

test("popup, options and icons exist", () => {
  assert.ok(has(m.action.default_popup));
  assert.ok(has(m.options_ui.page));
  for (const p of Object.values(m.icons)) assert.ok(has(p), p);
  for (const s of ["16", "32", "48", "128"]) assert.ok(m.icons[s], s);
});

test("the stable key yields the pinned extension id", () => {
  const der = Buffer.from(m.key, "base64");
  const id = createHash("sha256").update(der).digest("hex").slice(0, 32).replace(/./g, (c) => String.fromCharCode(97 + parseInt(c, 16)));
  assert.equal(id, "idgokfnigjmednegilnbojaeglgechhk");
});

test("background.js imports the fixed module list and every file exists and exports register()", async () => {
  const src = readFileSync(join(ROOT, "src/background.js"), "utf8");
  const files = ["safety/index.js", "ops/tabs.js", "ops/state.js", "ops/act.js", "ops/read.js", "ops/downloads.js", "ops/forms.js", "bridge/index.js"];
  let last = -1;
  for (const f of files) {
    const i = src.indexOf(`"./${f}"`);
    assert.ok(i > last, `${f} imported in order`); last = i;
    assert.ok(has("src/" + f), f);
    const body = readFileSync(join(ROOT, "src", f), "utf8");
    assert.match(body, /export (async )?function register\b|export \{[^}]*\bregister\b/, f + " exports register");
  }
  assert.doesNotMatch(src.replace(/\/\/.*$/gm, ""), /import\(/, "dynamic import is not allowed in service workers");
});

test("no remote code anywhere in src", async () => {
  const { readdirSync, statSync } = await import("node:fs");
  const walk = (d) => readdirSync(d).flatMap((n) => { const p = join(d, n); return statSync(p).isDirectory() ? walk(p) : [p]; });
  for (const f of walk(join(ROOT, "src")).filter((p) => /\.(js|mjs|html)$/.test(p))) {
    const s = readFileSync(f, "utf8");
    assert.doesNotMatch(s, /<script[^>]+src=["']https?:/i, f);
    assert.doesNotMatch(s, /\beval\s*\(|new Function\s*\(/, f);
  }
});
