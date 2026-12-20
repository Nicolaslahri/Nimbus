// Runs the site-readers suites (extension/test/readers). Needs `npm install` in extension/ for jsdom.
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const dir = path.join(__dirname, "..", "extension");
try { require.resolve("jsdom", { paths: [dir] }) } catch (e) {
  console.log("ext_readers: skipped (jsdom not installed; run `npm install` in extension/)")
  process.exit(0)
}
const files = ["readers", "pdf", "ops"].map((n) => path.join("test", "readers", n + ".test.mjs"));
const r = spawnSync(process.execPath, ["--test", ...files], { cwd: dir, stdio: "inherit" });
process.exit(r.status === null ? 1 : r.status);
