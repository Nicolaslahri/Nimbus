#!/usr/bin/env node
// Nimbus Hands extension test runner.
//   node test/run.mjs                 all node suites (test/**/*.test.mjs, excluding *.browser.test.mjs)
//   node test/run.mjs --browser       also the headless-Chromium suites (*.browser.test.mjs); individual tests skip if no browser
//   node test/run.mjs --cjs           also the repo-level tests/ext_*.cjs files (run with plain node)
//   node test/run.mjs --part bridge   only test/bridge/**   (repeatable; comma list ok)
//   node test/run.mjs --filter snap   only files whose path contains "snap"
//   node test/run.mjs --list          print the files that would run
//   node test/run.mjs --watch         node --test --watch
// Anything after `--` is passed to `node --test` (e.g. `-- --test-name-pattern=click`).
// Exit code = node --test exit code (non-zero on any failure). Missing jsdom => exit 2 with an install hint.
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const extRoot = path.resolve(here, "..");
const repoRoot = path.resolve(extRoot, "..");
const argv = process.argv.slice(2);
const dd = argv.indexOf("--"); const pass = dd >= 0 ? argv.slice(dd + 1) : []; const own = dd >= 0 ? argv.slice(0, dd) : argv;
const flag = (n) => own.includes(n);
const values = (n) => own.flatMap((a, i) => (a === n && own[i + 1] ? own[i + 1].split(",") : []));
const withBrowser = flag("--browser") || process.env.NIMBUS_BROWSER === "1";
const parts = values("--part"); const filters = values("--filter");

if (!fs.existsSync(path.join(extRoot, "node_modules", "jsdom"))) {
  console.error("jsdom missing. Run:  cd " + extRoot + " && npm install"); process.exit(2);
}

function walk(dir, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    if (e.name === "node_modules" || e.name === "fixtures" || e.name.startsWith(".")) continue;
    const p = path.join(dir, e.name);
    if (e.isDirectory()) walk(p, out); else if (/\.test\.m?js$/.test(e.name)) out.push(p);
  }
  return out;
}
let files = walk(here).sort();
if (!withBrowser) files = files.filter((f) => !/\.browser\.test\.m?js$/.test(f));
if (parts.length) files = files.filter((f) => parts.some((p) => path.relative(here, f).split(path.sep)[0] === p));
if (filters.length) files = files.filter((f) => filters.some((x) => f.includes(x)));

let cjs = [];
if (flag("--cjs")) {
  const td = path.join(repoRoot, "tests");
  if (fs.existsSync(td)) cjs = fs.readdirSync(td).filter((n) => /^ext_.*\.cjs$/.test(n)).map((n) => path.join(td, n)).sort();
  if (filters.length) cjs = cjs.filter((f) => filters.some((x) => f.includes(x)));
}

if (flag("--list")) { for (const f of [...files, ...cjs]) console.log(path.relative(extRoot, f)); process.exit(0); }
if (!files.length && !cjs.length) { console.error("No test files matched."); process.exit(flag("--allow-empty") ? 0 : 1); }

const env = { ...process.env, NIMBUS_EXT_ROOT: extRoot, NODE_ENV: "test" };
let code = 0;
if (files.length) {
  const args = ["--test", "--test-reporter=" + (process.env.NIMBUS_REPORTER || "spec"), ...(flag("--watch") ? ["--watch"] : []), ...pass, ...files];
  console.log(`# ${files.length} node test file(s)${withBrowser ? " (browser suites enabled)" : ""}`);
  code = spawnSync(process.execPath, args, { stdio: "inherit", env, cwd: extRoot }).status ?? 1;
}
for (const f of cjs) {
  console.log("# " + path.relative(repoRoot, f));
  const r = spawnSync(process.execPath, [f], { stdio: "inherit", env, cwd: repoRoot });
  if (r.status) code = r.status;
}
process.exit(code);
