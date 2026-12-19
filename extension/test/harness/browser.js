// Optional real-Chromium suite helper. Everything here degrades to "skip" when Playwright or a browser binary is missing.
//
//   import { browserAvailable, launchExtension, serveFixtures } from "../harness/browser.js";
//   const avail = await browserAvailable();
//   test("loads", { skip: avail.ok ? false : avail.reason }, async () => { const b = await launchExtension(); ... await b.close(); });
//
// Safety: always a throw-away temp profile and a Playwright-managed Chromium (or an explicit NIMBUS_CHROMIUM path).
// It never attaches to, or reuses the profile of, the user's running Chrome, and never touches the running Nimbus daemon:
// the extension is pointed at a FakeDaemon-style ws server you start yourself (see startFakeDaemon).
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import http from "node:http";
import { createHash } from "node:crypto";
import { EXT_ROOT, FIXTURES_DIR } from "./index.js";

let _pw;
async function loadPlaywright() { if (_pw !== undefined) return _pw; try { _pw = await import("playwright"); } catch { _pw = null; } return _pw; }

export async function browserAvailable() {
  if (process.env.NIMBUS_NO_BROWSER) return { ok: false, reason: "NIMBUS_NO_BROWSER set" };
  const pw = await loadPlaywright();
  if (!pw) return { ok: false, reason: "playwright not installed (npm i -D playwright && npx playwright install chromium)" };
  const exe = process.env.NIMBUS_CHROMIUM || pw.chromium.executablePath();
  if (!exe || !fs.existsSync(exe)) return { ok: false, reason: "no Chromium binary (run: npx playwright install chromium, or set NIMBUS_CHROMIUM)" };
  if (!fs.existsSync(path.join(EXT_ROOT, "manifest.json"))) return { ok: false, reason: "extension/manifest.json missing" };
  return { ok: true, pw, exe };
}

// Launch Chromium (new headless, which supports extensions) with the unpacked extension. Returns { context, extensionId, worker, page(url), close }.
export async function launchExtension({ extensionDir = EXT_ROOT, headless = true, args = [] } = {}) {
  const a = await browserAvailable(); if (!a.ok) throw new Error("browser suite unavailable: " + a.reason);
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "nimbus-ext-profile-"));
  const context = await a.pw.chromium.launchPersistentContext(profile, {
    executablePath: a.exe, headless, ignoreDefaultArgs: ["--disable-extensions"],
    args: [`--disable-extensions-except=${extensionDir}`, `--load-extension=${extensionDir}`, "--disable-features=DisableLoadExtensionCommandLineSwitch", ...(headless ? ["--headless=new"] : []), "--no-first-run", "--no-default-browser-check", ...args],
  });
  let [worker] = context.serviceWorkers();
  if (!worker) worker = await context.waitForEvent("serviceworker", { timeout: 15000 });
  const extensionId = new URL(worker.url()).host;
  return {
    context, extensionId, worker,
    async page(url) { const p = await context.newPage(); if (url) await p.goto(url); return p; },
    // evaluate in the service worker (e.g. inspect chrome.storage / registered ops)
    evalWorker: (fn, arg) => worker.evaluate(fn, arg),
    async close() { await context.close().catch(() => {}); fs.rmSync(profile, { recursive: true, force: true }); },
  };
}

// Serve test/fixtures over http://127.0.0.1:<port>/ so content scripts see a normal http origin. Returns { url(name), close }.
export async function serveFixtures({ dir = FIXTURES_DIR, extra = {} } = {}) {
  const types = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".pdf": "application/pdf", ".png": "image/png" };
  const server = http.createServer((req, res) => {
    const u = new URL(req.url, "http://x"); const p = decodeURIComponent(u.pathname);
    if (extra[p]) { res.writeHead(200, { "content-type": extra[p].type || "text/html" }); return res.end(extra[p].body); }
    const f = path.join(dir, path.normalize(p).replace(/^(\.\.[/\\])+/, ""));
    if (!f.startsWith(dir) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); return res.end("not found"); }
    res.writeHead(200, { "content-type": types[path.extname(f)] || "application/octet-stream" }); fs.createReadStream(f).pipe(res);
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const port = server.address().port;
  return { port, origin: `http://127.0.0.1:${port}`, url: (name) => `http://127.0.0.1:${port}/${name}`, close: () => new Promise((r) => server.close(r)) };
}

// Minimal RFC 6455 text-frame WebSocket server on 127.0.0.1 (no deps) so a real extension can connect to a scripted "daemon".
// onConnection(conn) where conn = { send(obj), onMessage(fn), close() }. Returns { port, close }.
export async function startFakeDaemonServer(onConnection, { port = 0 } = {}) {
  const server = http.createServer((q, r) => { r.writeHead(426); r.end(); });
  server.on("upgrade", (req, socket) => {
    const key = req.headers["sec-websocket-key"];
    const accept = createHash("sha1").update(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
    socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
    const handlers = []; let buf = Buffer.alloc(0);
    const conn = {
      origin: req.headers.origin, headers: req.headers, url: req.url,
      send(o) { const data = Buffer.from(typeof o === "string" ? o : JSON.stringify(o)); let h; if (data.length < 126) h = Buffer.from([0x81, data.length]); else if (data.length < 65536) { h = Buffer.alloc(4); h[0] = 0x81; h[1] = 126; h.writeUInt16BE(data.length, 2); } else { h = Buffer.alloc(10); h[0] = 0x81; h[1] = 127; h.writeBigUInt64BE(BigInt(data.length), 2); } socket.write(Buffer.concat([h, data])); },
      onMessage(fn) { handlers.push(fn); }, close() { socket.end(); },
    };
    socket.on("data", (d) => {
      buf = Buffer.concat([buf, d]);
      for (;;) {
        if (buf.length < 2) return; const op = buf[0] & 0x0f; let len = buf[1] & 0x7f; let off = 2;
        if (len === 126) { if (buf.length < 4) return; len = buf.readUInt16BE(2); off = 4; } else if (len === 127) { if (buf.length < 10) return; len = Number(buf.readBigUInt64BE(2)); off = 10; }
        const masked = !!(buf[1] & 0x80); const need = off + (masked ? 4 : 0) + len; if (buf.length < need) return;
        let payload = buf.subarray(off + (masked ? 4 : 0), need);
        if (masked) { const m = buf.subarray(off, off + 4); payload = Buffer.from(payload.map((b, i) => b ^ m[i % 4])); }
        buf = buf.subarray(need);
        if (op === 8) { socket.end(); return; }
        if (op === 9) { socket.write(Buffer.concat([Buffer.from([0x8a, payload.length]), payload])); continue; }
        if (op === 1) { let v = payload.toString("utf8"); try { v = JSON.parse(v); } catch {} handlers.forEach((h) => h(v)); }
      }
    });
    socket.on("error", () => {});
    onConnection(conn);
  });
  await new Promise((r) => server.listen(port, "127.0.0.1", r));
  return { port: server.address().port, close: () => new Promise((r) => { server.closeAllConnections?.(); server.close(r); }) };
}
