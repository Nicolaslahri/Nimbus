// Real headless Chromium + unpacked extension. Skipped (not failed) when playwright/Chromium or the manifest is missing.
import test from "node:test";
import assert from "node:assert/strict";
import { browserAvailable, launchExtension, serveFixtures } from "../browser.js";

const avail = await browserAvailable();
const skip = avail.ok ? false : avail.reason;

test("extension loads in headless Chromium and the service worker starts", { skip }, async () => {
  const b = await launchExtension(); const srv = await serveFixtures();
  try {
    assert.match(b.extensionId, /^[a-p]{32}$/);
    const page = await b.page(srv.url("forms.html"));
    assert.equal(await page.title(), "Forms fixture");
    const manifest = await b.evalWorker(() => chrome.runtime.getManifest());
    assert.equal(manifest.manifest_version, 3);
  } finally { await srv.close(); await b.close(); }
});

test("browser availability report is explicit when skipped", () => { assert.ok(avail.ok || typeof avail.reason === "string"); });
