// Real Chrome over CDP, no downloads and no npm packages: google-chrome-stable --headless, Node's WebSocket.
// Plays the part of chrome.scripting for the extension modules: files and functions run in an ISOLATED world of the
// exact frame (same DOM, separate JavaScript), which is what the real extension gets.
const { spawn, execFileSync } = require("child_process");
const fs = require("fs"), os = require("os"), path = require("path");

const CHROME = process.env.NIMBUS_TEST_CHROME || ["google-chrome-stable", "google-chrome", "chromium", "chromium-browser"].find((c) => {
  try { execFileSync("which", [c], { stdio: "ignore" }); return true; } catch (e) { return false; }
});
const WALLET_DIR = path.join(__dirname, "..", "..", "wallet");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Browser {
  static available() { return !!CHROME; }
  static async launch(opts) {
    const b = new Browser();
    b.dir = fs.mkdtempSync(path.join(os.tmpdir(), "nimbus-ext-test-"));
    b.proc = spawn(CHROME, ["--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
      "--user-data-dir=" + b.dir, "--remote-debugging-port=0", "--ignore-certificate-errors", "--window-size=1200,900",
      `--host-resolver-rules=MAP *.test 127.0.0.1`, "--disable-popup-blocking", "--disable-site-isolation-trials", "--disable-features=IsolateOrigins,site-per-process,SitePerProcess", "about:blank", ...(opts && opts.args || [])], { stdio: "ignore" });
    const portFile = path.join(b.dir, "DevToolsActivePort");
    for (let i = 0; i < 100 && !fs.existsSync(portFile); i++) await sleep(100);
    if (!fs.existsSync(portFile)) throw new Error("chrome did not start");
    const [port, wsPath] = fs.readFileSync(portFile, "utf8").trim().split("\n");
    b.ws = new WebSocket(`ws://127.0.0.1:${port}${wsPath}`);
    await new Promise((res, rej) => { b.ws.onopen = res; b.ws.onerror = () => rej(new Error("cdp connect")); });
    b.id = 0; b.cb = new Map(); b.handlers = [];
    b.ws.onmessage = (m) => {
      const d = JSON.parse(m.data);
      if (d.id && b.cb.has(d.id)) { const { res, rej } = b.cb.get(d.id); b.cb.delete(d.id); d.error ? rej(new Error(d.error.message)) : res(d.result); }
      else for (const h of b.handlers) h(d);
    };
    b.tabs = new Map(); b.nextTab = 1;
    return b;
  }
  send(method, params, sessionId) {
    const id = ++this.id;
    return new Promise((res, rej) => { this.cb.set(id, { res, rej }); this.ws.send(JSON.stringify({ id, method, params: params || {}, sessionId })); });
  }
  async newTab(url) {
    const { targetId } = await this.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await this.send("Target.attachToTarget", { targetId, flatten: true });
    const t = new Tab(this, this.nextTab++, targetId, sessionId);
    this.tabs.set(t.id, t);
    await t.init();
    if (url) await t.goto(url);
    return t;
  }
  async close() {
    try { this.ws.close(); } catch (e) { /* closed */ }
    try { this.proc.kill("SIGKILL"); } catch (e) { /* gone */ }
    await sleep(100);
    try { fs.rmSync(this.dir, { recursive: true, force: true }); } catch (e) { /* busy */ }
  }
  // chrome.scripting + chrome.tabs, enough for the broker
  chromeApi(extra) {
    const self = this;
    return Object.assign({
      runtime: { id: "testextensionidaaaaaaaaaaaaaaaaa" },
      tabs: {
        async get(id) { const t = self.tabs.get(id); if (!t) throw new Error("No tab with id: " + id); return { id, url: await t.href() }; },
      },
      scripting: {
        async executeScript(inj) {
          const t = self.tabs.get(inj.target.tabId); if (!t) throw new Error("No tab");
          const frames = await t.frames();
          const targets = inj.target.allFrames ? frames : frames.filter((f) => (inj.target.frameIds || [0]).includes(f.frameId));
          if (!targets.length) throw new Error("No frame");
          const out = [];
          for (const f of targets) {
            const ctx = await t.world(f.cdpId);
            if (inj.files) {
              for (const rel of inj.files) {
                const src = fs.readFileSync(path.join(WALLET_DIR, "..", rel), "utf8");
                const r = await t.send("Runtime.evaluate", { expression: src, contextId: ctx, returnByValue: true });
                if (r.exceptionDetails) throw new Error("inject " + rel + ": " + r.exceptionDetails.exception.description);
              }
              out.push({ frameId: f.frameId, result: null });
            } else {
              const r = await t.send("Runtime.callFunctionOn", { functionDeclaration: String(inj.func), executionContextId: ctx,
                arguments: (inj.args || []).map((v) => ({ value: v === undefined ? null : v })), returnByValue: true, awaitPromise: true });
              if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception.description || r.exceptionDetails.text);
              out.push({ frameId: f.frameId, result: r.result.value });
            }
          }
          return out;
        },
        // The real call adds a USER-origin sheet the page cannot see. Here an adopted sheet of the isolated world stands in.
        async insertCSS(inj) {
          const t = self.tabs.get(inj.target.tabId); if (!t) throw new Error("No tab");
          const frames = await t.frames();
          const targets = frames.filter((f) => (inj.target.frameIds || [0]).includes(f.frameId));
          if (!targets.length) throw new Error("No frame");
          for (const f of targets) {
            const ctx = await t.world(f.cdpId);
            await t.send("Runtime.evaluate", { expression: `(() => { const s = new CSSStyleSheet(); s.replaceSync(${JSON.stringify(inj.css)}); document.adoptedStyleSheets = [...document.adoptedStyleSheets, s]; })()`, contextId: ctx, returnByValue: true });
          }
        },
      },
    }, extra || {});
  }
}

class Tab {
  constructor(b, id, targetId, sessionId) { this.b = b; this.id = id; this.targetId = targetId; this.sessionId = sessionId; this.worlds = new Map(); }
  send(m, p) { return this.b.send(m, p, this.sessionId); }
  async init() {
    this.b.handlers.push((d) => {
      if (d.sessionId !== this.sessionId) return;
      if (d.method === "Runtime.executionContextDestroyed") for (const [k, v] of this.worlds) if (v === d.params.executionContextId) this.worlds.delete(k);
      if (d.method === "Runtime.executionContextsCleared") this.worlds.clear();
    });
    await this.send("Page.enable"); await this.send("Runtime.enable");
  }
  async goto(url) {
    await this.send("Page.navigate", { url });
    await this.settle();
  }
  async settle(ms) {
    await sleep(60);
    for (let i = 0; i < 80; i++) {
      try {
        const fr = await this.frames();
        const states = await Promise.all(fr.map(async (f) => { const r = await this.send("Runtime.evaluate", { expression: "document.readyState", contextId: await this.mainCtx(f.cdpId), returnByValue: true }).catch(() => null); return r && r.result.value; }));
        if (states.length && states.every((s) => s === "complete")) { await sleep(ms || 150); return; }
      } catch (e) { /* navigating */ }
      await sleep(100);
    }
  }
  async frames() {   // [{frameId (extension numbering: 0 = top), cdpId, url}]
    const { frameTree } = await this.send("Page.getFrameTree");
    const out = [];
    const walk = (n) => { out.push({ frameId: out.length, cdpId: n.frame.id, url: n.frame.url }); (n.childFrames || []).forEach(walk); };
    walk(frameTree);
    return out;
  }
  async mainCtx(cdpId) {   // the page's own world (where its scripts run)
    const { executionContextId } = await this.send("Page.createIsolatedWorld", { frameId: cdpId, worldName: "probe-" + cdpId + "-" + Math.random(), grantUniveralAccess: true });
    return executionContextId;
  }
  async world(cdpId) {     // the extension's isolated world, persistent per frame document
    let ctx = this.worlds.get(cdpId);
    if (ctx) {
      const ok = await this.send("Runtime.evaluate", { expression: "1", contextId: ctx }).then(() => true, () => false);
      if (ok) return ctx;
    }
    const { executionContextId } = await this.send("Page.createIsolatedWorld", { frameId: cdpId, worldName: "nimbus", grantUniveralAccess: true });
    this.worlds.set(cdpId, executionContextId);
    return executionContextId;
  }
  // Evaluate in the PAGE's world (what the site's own script sees). expr is a JS expression string.
  async page(expr, frameIndex) {
    const f = (await this.frames())[frameIndex || 0];
    const r = await this.send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true, ...(frameIndex ? { contextId: await this.pageCtx(f.cdpId) } : {}) });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception.description);
    return r.result.value;
  }
  async pageCtx(cdpId) {
    // default (page) world context of a child frame, from Runtime events
    if (!this._ctxs) {
      this._ctxs = new Map();
      this.b.handlers.push((d) => { if (d.sessionId === this.sessionId && d.method === "Runtime.executionContextCreated" && d.params.context.auxData && d.params.context.auxData.isDefault) this._ctxs.set(d.params.context.auxData.frameId, d.params.context.id); });
      await this.send("Runtime.disable"); await this.send("Runtime.enable"); await sleep(100);
    }
    return this._ctxs.get(cdpId);
  }
  async href() { const r = await this.send("Runtime.evaluate", { expression: "location.href", returnByValue: true }); return r.result.value; }
  // run a function in the extension world of a frame
  async ext(frameId, fn, ...args) {
    const f = (await this.frames())[frameId];
    const r = await this.send("Runtime.callFunctionOn", { functionDeclaration: String(fn), executionContextId: await this.world(f.cdpId), arguments: args.map((v) => ({ value: v === undefined ? null : v })), returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception.description || r.exceptionDetails.text);
    return r.result.value;
  }
  async inject(frameId, files) { return this.b.chromeApi().scripting.executeScript({ target: { tabId: this.id, frameIds: [frameId] }, files }); }
  async screenshotBytes() { const r = await this.send("Page.captureScreenshot", { format: "png" }); return r.data.length; }
}

module.exports = { Browser, sleep, WALLET_DIR };
