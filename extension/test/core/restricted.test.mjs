import test from "node:test";
import assert from "node:assert/strict";
import { classifyUrl, isRestrictedUrl, tabUrl } from "../../src/core/restricted.js";

test("browser-internal and store pages are restricted", () => {
  for (const u of ["chrome://settings", "chrome-extension://abc/popup.html", "edge://flags", "about:config", "view-source:https://a.com", "devtools://devtools/x", "chrome-error://chromewebcontent/", "data:text/html,hi", "blob:https://a.com/1", "javascript:void(0)", "https://chromewebstore.google.com/detail/x", "https://chrome.google.com/webstore/detail/x"]) {
    assert.equal(isRestrictedUrl(u), true, u);
  }
});

test("normal pages are not restricted", () => {
  for (const u of ["https://example.com/a?b=1", "http://localhost:3000/", "about:blank", "file:///home/x/a.html", "https://chrome.google.com/other"]) {
    assert.equal(isRestrictedUrl(u), false, u);
  }
});

test("an unknown (empty) url is not restricted but flagged", () => {
  assert.deepEqual(classifyUrl(""), { restricted: false, reason: "empty" });
  assert.deepEqual(classifyUrl(undefined), { restricted: false, reason: "empty" });
  assert.equal(classifyUrl("not a url").restricted, true);
  assert.equal(classifyUrl("file:///a").reason, "file");
});

test("tabUrl prefers the committed url, then the pending one", () => {
  assert.equal(tabUrl({ url: "a", pendingUrl: "b" }), "a");
  assert.equal(tabUrl({ pendingUrl: "b" }), "b");
  assert.equal(tabUrl(null), "");
});
