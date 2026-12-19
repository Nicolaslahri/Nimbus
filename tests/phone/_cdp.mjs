// Tiny Chrome DevTools Protocol driver for the PWA tests. Headless Chrome,
// 127.0.0.1 only, temp profile. Skips (returns null) when no Chrome exists.
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

export function findChrome() {
  for (const p of [process.env.NIMBUS_TEST_CHROME, "/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"]) {
    if (p && existsSync(p)) return p;
  }
  return null;
}

export async function launch({ width = 390, height = 844, dpr = 2, args = [] } = {}) {
  const bin = findChrome();
  if (!bin) return null;
  const dir = mkdtempSync(join(tmpdir(), "nimbus-cdp-"));
  const proc = spawn(bin, [
    "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`, "--no-first-run", "--no-default-browser-check",
    "--disable-gpu", "--no-sandbox", "--disable-extensions", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    `--window-size=${width},${height}`, "about:blank", ...args,
  ], { stdio: ["ignore", "ignore", "pipe"] });
  const wsUrl = await new Promise((res, rej) => {
    let buf = "";
    const t = setTimeout(() => rej(new Error("chrome did not start")), 15000);
    proc.stderr.on("data", (d) => { buf += d; const m = /DevTools listening on (ws:\/\/\S+)/.exec(buf); if (m) { clearTimeout(t); res(m[1]); } });
    proc.on("exit", () => rej(new Error("chrome exited")));
  });
  const port = new URL(wsUrl).port;
  const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
  const page = targets.find((t) => t.type === "page");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener("open", r, { once: true }));
  let id = 0; const pending = new Map(); const listeners = [];
  ws.addEventListener("message", (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); }
    else listeners.forEach((f) => f(m));
  });
  const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params })); });
  await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: dpr, mobile: true });
  const logs = [];
  listeners.push((m) => {
    if (m.method === "Runtime.consoleAPICalled") logs.push({ type: m.params.type, text: m.params.args.map((a) => a.value ?? a.description).join(" ") });
    if (m.method === "Log.entryAdded" && m.params.entry.level === "error") logs.push({ type: "logerror", text: m.params.entry.text + " " + (m.params.entry.url || "") });
    if (m.method === "Runtime.exceptionThrown") logs.push({ type: "exception", text: m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text });
  });
  const api = {
    logs, send,
    async goto(url) { const l = new Promise((r) => { const f = (m) => { if (m.method === "Page.loadEventFired" || m.method === "Page.navigatedWithinDocument") { listeners.splice(listeners.indexOf(f), 1); r(); } }; listeners.push(f); }); await send("Page.navigate", { url }); await l; },
    async eval(expr) {
      const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
      return r.result.value;
    },
    async waitFor(expr, ms = 8000) {
      const t0 = Date.now();
      while (Date.now() - t0 < ms) { try { if (await api.eval(expr)) return true; } catch {} await new Promise((r) => setTimeout(r, 50)); }
      throw new Error("timeout waiting for " + expr);
    },
    async shot(file) { const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(file, Buffer.from(r.data, "base64")); },
    async setMedia(features) { await send("Emulation.setEmulatedMedia", { features }); },
    async close() { try { ws.close(); } catch {} proc.kill("SIGKILL"); await new Promise((r) => setTimeout(r, 100)); rmSync(dir, { recursive: true, force: true }); },
  };
  return api;
}

// static server for phone/web on a random loopback port
import { createServer } from "node:http";
import { readFileSync, statSync } from "node:fs";
export function serveDir(root, handlers = {}) {
  const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml", ".png": "image/png", ".json": "application/json" };
  const srv = createServer((req, res) => {
    const u = new URL(req.url, "http://x");
    if (handlers[u.pathname]) return handlers[u.pathname](req, res);
    let p = decodeURIComponent(u.pathname); if (p === "/") p = "/index.html";
    const f = join(root, p);
    if (!f.startsWith(root) || !existsSync(f) || !statSync(f).isFile()) { res.writeHead(404); res.end("nf"); return; }
    const ext = f.slice(f.lastIndexOf("."));
    res.writeHead(200, { "Content-Type": types[ext] || "application/octet-stream", "Cache-Control": "no-store" });
    res.end(readFileSync(f));
  });
  return new Promise((r) => srv.listen(0, "127.0.0.1", () => r({ port: srv.address().port, close: () => srv.close() })));
}
