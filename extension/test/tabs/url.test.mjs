import test from "node:test";
import assert from "node:assert/strict";
import { normalizeUrl } from "../../src/ops/tabs.js";
import { sanitizeFilename, checkDownloadUrl } from "../../src/ops/downloads.js";

test("localhost and private hosts get http, public hosts get https", () => {
  assert.equal(normalizeUrl("localhost:3000").url, "http://localhost:3000/");
  assert.equal(normalizeUrl("localhost:3000/app?x=1").url, "http://localhost:3000/app?x=1");
  assert.equal(normalizeUrl("127.0.0.1:8777").url, "http://127.0.0.1:8777/");
  assert.equal(normalizeUrl("192.168.0.62:8090/v1").url, "http://192.168.0.62:8090/v1");
  assert.equal(normalizeUrl("[::1]:5173").url, "http://[::1]:5173/");
  assert.equal(normalizeUrl("nas.local").url, "http://nas.local/");
  assert.equal(normalizeUrl("example.com").url, "https://example.com/");
  assert.equal(normalizeUrl("example.com:8443/x").url, "https://example.com:8443/x");
  assert.equal(normalizeUrl("localhost").local, true);
  assert.equal(normalizeUrl("example.com").local, false);
});

test("explicit schemes are kept, unsafe ones are refused", () => {
  assert.equal(normalizeUrl("http://example.com").url, "http://example.com/");
  assert.equal(normalizeUrl("file:///tmp/a.html").url, "file:///tmp/a.html");
  assert.equal(normalizeUrl("about:blank").url, "about:blank");
  for (const bad of ["javascript:alert(1)", "data:text/html,hi", "blob:https://x/1", "JAVASCRIPT:1"]) {
    assert.throws(() => normalizeUrl(bad), (e) => e.code === "blocked_by_policy", bad);
  }
  assert.throws(() => normalizeUrl("mailto:a@b.com"), (e) => e.code === "bad_args");
  assert.throws(() => normalizeUrl("ftp://x.com"), (e) => e.code === "bad_args");
});

test("bad input gets a clear error", () => {
  for (const bad of ["", "   ", "two words", "youtube", null, undefined]) {
    assert.throws(() => normalizeUrl(bad), (e) => e.code === "bad_args" && !!e.hint, String(bad));
  }
});

test("download filenames lose paths and traversal", () => {
  assert.equal(sanitizeFilename("../../etc/passwd"), "etc/passwd");
  assert.equal(sanitizeFilename("a\\b\\c.pdf"), "a/b/c.pdf");
  assert.equal(sanitizeFilename("we:ird*na?me.txt"), "we_ird_na_me.txt");
  assert.equal(sanitizeFilename(".."), undefined);
  assert.equal(sanitizeFilename(undefined), undefined);
  assert.equal(checkDownloadUrl("https://x.com/a.pdf"), null);
  assert.ok(checkDownloadUrl("file:///etc/passwd"));
  assert.ok(checkDownloadUrl("javascript:1"));
});
