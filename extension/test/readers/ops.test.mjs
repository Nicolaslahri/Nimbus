import { test } from "node:test";
import assert from "node:assert/strict";
import zlib from "node:zlib";
import { JSDOM } from "jsdom";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { createReadOps, READER_FILES, register } from "../../src/ops/read.js";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "../..");

class NimbusError extends Error {
  constructor(code, message, o = {}) { super(message); this.code = code; this.hint = o.hint; this.retryable = o.retryable; }
}
// Fake chrome whose scripting.executeScript really runs the code inside jsdom windows (one per frame).
function fakeChrome(tabs) {
  const injected = new Map();   // "tab:frame" -> true
  const chrome = {
    _log: [],
    tabs: {
      get: async (id) => { const t = tabs.find((x) => x.id === id); if (!t) throw new Error("No tab with id: " + id); return t; },
      query: async (q) => (q && q.active ? tabs.filter((t) => t.active) : tabs),
    },
    scripting: {
      executeScript: async ({ target, func, args = [], files }) => {
        chrome._log.push({ target, files: !!files });
        const t = tabs.find((x) => x.id === target.tabId);
        if (!t) throw new Error("No tab with id: " + target.tabId);
        if (/^chrome:/.test(t.url)) throw new Error("Cannot access a chrome:// URL");
        const ids = target.allFrames ? t.frames.map((f) => f.id) : target.frameIds || [0];
        const out = [];
        for (const id of ids) {
          const f = t.frames.find((x) => x.id === id);
          if (!f) throw new Error("Frame with ID " + id + " was removed.");
          if (files) { for (const file of files) f.win.eval(readFileSync(join(ROOT, file), "utf8")); out.push({ frameId: id, result: null }); continue; }
          const fn = f.win.eval("(" + func.toString() + ")");
          out.push({ frameId: id, result: JSON.parse(JSON.stringify(await fn(...args)) ?? "null") });
        }
        return out;
      },
    },
  };
  return chrome;
}
const frame = (id, html, url) => ({ id, win: new JSDOM(html, { url, runScripts: "outside-only" }).window });
const tab = (id, url, frames, extra = {}) => ({ id, url, active: false, status: "complete", frames, ...extra });
const api = { errors: { NimbusError }, registerOp() {} };
const rejects = async (p, code) => { try { await p; } catch (e) { assert.equal(e.code, code, e.message); return e; } assert.fail("expected " + code); };

test("register() registers the four ops with kinds", () => {
  const seen = {};
  register({ registerOp: (n, h, m) => { seen[n] = m; }, errors: { NimbusError } });
  assert.deepEqual(Object.keys(seen).sort(), ["media", "pdf_text", "read_site", "video"]);
  assert.equal(seen.read_site.kind, "read"); assert.equal(seen.media.frames, true);
});
test("every injected file exists", () => { for (const f of READER_FILES) readFileSync(join(ROOT, f), "utf8"); });

test("read_site injects once, reads, and returns tab/url with the result", async () => {
  const t = tab(1, "https://mail.google.com/mail/u/0/#inbox", [frame(0, `<div role=main><table><tr class="zA zE"><td><span class="zF">Al</span><span class="bog">Hi</span></td></tr></table></div>`, "https://mail.google.com/mail/u/0/#inbox")], { active: true });
  const c = fakeChrome([t]);
  const ops = createReadOps(api, c);
  const r = await ops.readSite({});
  assert.equal(r.site, "gmail"); assert.equal(r.tab, 1); assert.equal(r.count, 1); assert.equal(r.items[0].subject, "Hi");
  await ops.readSite({ what: "list" });
  assert.equal(c._log.filter((l) => l.files).length, 1, "scripts injected only once");
});
test("read_site errors are thrown NimbusErrors with code and hint", async () => {
  const t = tab(1, "https://example.com/", [frame(0, "<p>hi</p>", "https://example.com/")], { active: true });
  const ops = createReadOps(api, fakeChrome([t]));
  const e = await rejects(ops.readSite({}), "unsupported");
  assert.ok(e instanceof NimbusError); assert.match(e.hint, /extract_text/);
  await rejects(ops.readSite({ site: "bogus" }), "bad_args");
});
test("restricted pages and missing tabs fail gracefully before any injection", async () => {
  const chromeTab = tab(1, "chrome://settings/", [frame(0, "", "about:blank")], { active: true });
  const store = tab(2, "https://chromewebstore.google.com/detail/x", [frame(0, "", "https://example.com/")]);
  const c = fakeChrome([chromeTab, store]);
  const ops = createReadOps(api, c);
  await rejects(ops.readSite({}), "restricted_page");
  await rejects(ops.media({ tab: 2 }), "restricted_page");
  await rejects(ops.video({ tab: 2 }), "restricted_page");
  assert.equal(c._log.length, 0);
  await rejects(ops.readSite({ tab: 99 }), "no_tab");
  await rejects(createReadOps(api, fakeChrome([])).readSite({}), "no_tab");
});
test("script blocked by the browser maps to restricted_page; closed frame to frame_gone", async () => {
  const t = tab(1, "https://example.com/", [frame(0, "<p/>", "https://example.com/")], { active: true });
  const c = fakeChrome([t]);
  const orig = c.scripting.executeScript;
  c.scripting.executeScript = async () => { throw new Error("Cannot access contents of the page. Extension manifest must request permission"); };
  await rejects(createReadOps(api, c).readSite({}), "restricted_page");
  c.scripting.executeScript = orig;
  await rejects(createReadOps(api, c).readSite({ frame: 7 }), "frame_gone");
});
test("a hung page times out with a retryable error", async () => {
  const t = tab(1, "https://example.com/", [frame(0, "<p/>", "https://example.com/")], { active: true });
  const c = fakeChrome([t]);
  const orig = c.scripting.executeScript;
  c.scripting.executeScript = (o) => (o.func && o.args && o.args[0] === "site" ? new Promise(() => {}) : orig(o));
  const e = await rejects(createReadOps(api, c).readSite({ timeout: 1000 }), "timeout");
  assert.equal(e.retryable, true);
});

test("media finds the player in a child frame and acts there", async () => {
  const top = frame(0, "<p>article</p>", "https://news.example/");
  const emb = frame(5, "<video></video>", "https://player.example/embed");
  const v = emb.win.document.querySelector("video");
  let paused = false; Object.defineProperty(v, "paused", { get: () => paused }); v.pause = () => { paused = true; };
  const t = tab(1, "https://news.example/", [top, emb], { active: true });
  const ops = createReadOps(api, fakeChrome([t]));
  let r = await ops.media({});
  assert.equal(r.has_media, true); assert.equal(r.frame, 5); assert.equal(r.frames_with_media, 1); assert.ok(!("_score" in r));
  r = await ops.media({ action: "pause" });
  assert.equal(paused, true); assert.equal(r.paused, true); assert.equal(r.frame, 5);
  const none = createReadOps(api, fakeChrome([tab(2, "https://x.example/", [frame(0, "<p/>", "https://x.example/")], { active: true })]));
  assert.equal((await none.media({})).has_media, false);
  await rejects(none.media({ action: "play" }), "not_visible");
});
test("media all_tabs lists audible tabs only, skipping unreadable ones", async () => {
  const mk = (id, url, audible) => tab(id, url, [frame(0, "<video></video>", url)], { audible, title: "T" + id });
  const ops = createReadOps(api, fakeChrome([mk(1, "https://a.example/", true), mk(2, "https://b.example/", false), mk(3, "chrome://x/", true)]));
  const r = await ops.media({ all_tabs: true });
  assert.deepEqual(r.tabs.map((x) => x.tab), [1]);
});

// ---- pdf_text
function pdf(text) {
  const c = `BT 72 700 Td (${text}) Tj ET`;
  const objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>", "<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>"];
  let s = "%PDF-1.4\n"; objs.forEach((o, i) => { s += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  s += `4 0 obj\n<< /Length ${c.length} >>\nstream\n${c}\nendstream\nendobj\ntrailer\n<< /Root 1 0 R >>\n`;
  return Buffer.from(s, "latin1");
}
test("pdf_text downloads, caches, extracts, and reports pages", async () => {
  const real = globalThis.fetch; let n = 0;
  globalThis.fetch = async (u) => { n++; return new Response(pdf("Invoice total 42"), { status: 200 }); };
  try {
    const ops = createReadOps(api, fakeChrome([tab(1, "https://x.example/a.pdf", [frame(0, "", "https://x.example/a.pdf")], { active: true })]));
    const r = await ops.pdfText({});
    assert.equal(r.page_count, 1); assert.match(r.text, /--- page 1 ---\nInvoice total 42/); assert.equal(r.truncated, false);
    await ops.pdfText({ pages: "1" }); assert.equal(n, 1, "second call used the cache");
    await rejects(ops.pdfText({ url: "javascript:alert(1)" }), "bad_args");
    globalThis.fetch = async () => new Response("nope", { status: 404 });
    await rejects(ops.pdfText({ url: "https://x.example/other.pdf", tab: 1 }), "internal");
    globalThis.fetch = async () => new Response("<html>not a pdf</html>", { status: 200 });
    await rejects(ops.pdfText({ url: "https://x.example/fake.pdf" }), "unsupported");
  } finally { globalThis.fetch = real; }
});
test("pdf_text: scanned pdf says so; oversized declared length refused", async () => {
  const real = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response(pdf(""), { status: 200 });
    const ops = createReadOps(api, fakeChrome([]));
    // empty text object still has no characters
    const r = await ops.pdfText({ url: "https://x.example/scan.pdf" }); assert.equal(r.scanned, true); assert.match(r.note, /scanned/);
    globalThis.fetch = async () => new Response("x", { status: 200, headers: { "content-length": String(500 * 1024 * 1024) } });
    await rejects(ops.pdfText({ url: "https://x.example/huge.pdf" }), "unsupported");
  } finally { globalThis.fetch = real; }
});
test("pdf_text falls back to fetching inside the tab when the worker cannot", async () => {
  const real = globalThis.fetch;
  const b64 = pdf("from the tab").toString("base64");
  try {
    globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
    const t = tab(1, "https://x.example/p.pdf", [frame(0, "", "https://x.example/p.pdf")], { active: true });
    const c = fakeChrome([t]);
    t.frames[0].win.fetch = async () => new Response(Buffer.from(b64, "base64"), { status: 200 });
    t.frames[0].win.btoa = (s) => Buffer.from(s, "latin1").toString("base64");
    const r = await createReadOps(api, c).pdfText({});
    assert.match(r.text, /from the tab/);
  } finally { globalThis.fetch = real; }
});
