// Tiny test runner: node file.cjs. Tests are async functions; failures print and set exit code 1.
const assert = require("assert");
const tests = [];
function test(name, fn) { tests.push([name, fn]); }
async function run(title) {
  let failed = 0;
  for (const [name, fn] of tests) {
    try { await fn(); console.log("  ok   " + name); }
    catch (e) { failed++; console.log("  FAIL " + name + "\n       " + String(e && e.stack || e).split("\n").slice(0, 6).join("\n       ")); }
  }
  console.log(`${title}: ${tests.length - failed}/${tests.length} passed`);
  return failed;
}
module.exports = { test, run, assert };
