// Universal checkout module: the browser side of nimbusd's checkout engine (python checkout/). Three ops, all on top of the
// per-frame content scripts in extension/checkout/ (message ns "nimbus.checkout"):
//   checkout_observe  every frame of the tab describes itself; the answers are merged into one form graph
//   checkout_act      one action, sent to the frame its node lives in, after that frame's origin is checked again
//   checkout_settle   wait until the page stops changing
// The content scripts are injected on demand (nothing is declared statically: the extension does nothing on a page until the
// daemon asks). What a page must never be able to claim comes from the browser here: the origin of each frame is read in the
// extension's own world, frames are addressed by the id the browser reported, and a node id only reaches the frame whose real
// origin still matches what the engine saw. Nothing returned to the daemon carries a field value.
//
// The content scripts also talk back: {ns:"nimbus.wallet", type:"deliver"|"verify_pay_token"} reaches the wallet broker (value
// for one field / pay token check), and {ns:"nimbus.checkout.bg", type:"network_idle"} is answered "unknown" (the page falls
// back to watching its own DOM).
import "../../wallet/origin.js";
import "../../wallet/psl_data.js";
import "../../wallet/frames.js";
import { getParts } from "../wallet/index.js";

export const CK = "nimbus.checkout";
export const FILES = ["text.js", "dom.js", "a11y.js", "observer.js", "settle.js", "wallet_hook.js", "executor.js", "content.js"].map((f) => "checkout/" + f);

const C = () => globalThis.chrome;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const frames = () => globalThis.NimbusWallet.frames;
const originOf = (o) => { try { const u = new URL(o); return /^https?:$/.test(u.protocol) ? u.origin.toLowerCase() : ""; } catch (_) { return ""; } };

// tabId -> Map(framePath -> {frameId, origin}) from the last observe: where each node id lives
const seen = new Map();

function fail(api, code, message, hint) {
  const E = api && api.errors && api.errors.NimbusError;
  const e = E ? new E(code, message, { hint, retryable: false }) : new Error(message);
  e.code = e.code || code;
  return e;
}

function ask(tabId, frameId, msg, ms = 5000) {
  return new Promise((resolve) => {
    const t = setTimeout(() => resolve(null), ms);
    const done = (r) => { clearTimeout(t); resolve(r || null); };
    try { Promise.resolve(C().tabs.sendMessage(tabId, { ns: CK, ...msg }, { frameId })).then(done, () => done(null)); }   // a frame without our script rejects
    catch (_) { done(null); }
  });
}

// Runs in every frame. Must be self-contained.
function probeEngine() { return !!(globalThis.NimbusCheckout && globalThis.NimbusCheckout.engine); }

/** The tab's frames (browser-reported ids, origins read in the extension's world), with the content scripts in each. */
async function frameList(tabId) {
  const list = (await frames().listFrames(C(), tabId)).map((f) => ({ ...f, origin: f.origin === "null" ? "" : originOf(f.origin) }));
  if (!list.length) return [];
  const probe = await C().scripting.executeScript({ target: { tabId, allFrames: true }, func: probeEngine });
  const have = new Set((probe || []).filter((r) => r && r.result).map((r) => r.frameId));
  const missing = list.filter((f) => !have.has(f.frameId) && f.origin).map((f) => f.frameId);
  if (missing.length) await C().scripting.executeScript({ target: { tabId, frameIds: missing }, files: FILES });
  return list;
}

export function register(api) {
  const opObserve = async (args, ctx) => {
    const tab = await ctx.getTab();
    const fs = await frameList(tab.id);
    const map = new Map();
    const nodes = [], groups = [], origins = new Set();
    let top = null;
    await Promise.all(fs.filter((f) => f.origin).map(async (f) => {
      await ask(tab.id, f.frameId, { type: "set_frame_id", frame_id: f.frameId }, 1500);
      const r = await ask(tab.id, f.frameId, { type: "observe", options: (args && args.options) || {} }, 6000);
      if (!r || r.ok === false || !r.graph || !Array.isArray(r.graph.nodes)) return;
      map.set(r.frame_path || "t", { frameId: f.frameId, origin: f.origin });
      origins.add(f.origin);
      if (f.is_top || f.frameId === 0) top = r.graph;
      for (const n of r.graph.nodes) nodes.push({ ...n, frame_origin: f.origin });   // the origin the browser knows, not the one the page claims
      for (const g of (r.graph.groups || [])) groups.push(g);
    }));
    seen.set(tab.id, map);
    const g = top || {};
    const topFrame = fs.find((f) => f.is_top || f.frameId === 0);
    let path = "/";
    try { path = new URL((topFrame && topFrame.url) || tab.url || "about:blank").pathname; } catch (_) { /* keep "/" */ }
    return { graph: { url_origin: (topFrame && topFrame.origin) || originOf(tab.url), url_path: path, title: g.title || "", lang: g.lang || "",
      nodes, groups, frames: [...origins], captured_at: Date.now() / 1000, source: "dom" } };
  };

  const opAct = async (args, ctx) => {
    const tab = await ctx.getTab();
    const a = (args && args.action) || {}, want = (args && args.expect) || {};
    if (a.op === "wait") return { ok: true };
    const map = seen.get(tab.id);
    const nid = String(a.nid || "");
    const bar = nid.indexOf("|");
    if (!map || bar < 0) throw fail(api, "stale_snapshot", "Observe the page first.", "Read the page again, then act.");
    const target = map.get(nid.slice(0, bar));
    if (!target) throw fail(api, "frame_gone", "That frame is gone.", "Read the page again.");
    const fs = await frameList(tab.id);
    const live = fs.find((f) => f.frameId === target.frameId);
    const topFrame = fs.find((f) => f.is_top || f.frameId === 0);
    // the page may have moved since the engine looked: refuse rather than act on a different origin
    if (!live || !live.origin || live.origin !== target.origin || (want.frame_origin && want.frame_origin !== live.origin)) throw fail(api, "frame_gone", "The frame's origin changed.", "Read the page again.");
    if (want.top_origin && topFrame && topFrame.origin !== want.top_origin) throw fail(api, "frame_gone", "The page's origin changed.", "Read the page again.");
    const r = await ask(tab.id, target.frameId, { type: "perform", action: { ...a, expect_origin: live.origin } }, 15000);
    if (!r) return { ok: false, error: { code: "no_answer" } };
    return { ok: r.ok !== false, error: r.error ? { code: String(r.error.code || "error").slice(0, 40) } : undefined };   // a code only: never page text, never a value
  };

  const opSettle = async (args, ctx) => {
    const tab = await ctx.getTab();
    await frameList(tab.id);
    const a = args || {};
    const r = await ask(tab.id, 0, { type: "settle", options: { quiet_ms: a.quiet_ms || 400, timeout_ms: a.timeout_ms || 8000 } }, (a.timeout_ms || 8000) + 1500);
    for (let i = 0; i < 6; i++) {   // a navigation in flight: give it a moment
      let t = null; try { t = await C().tabs.get(tab.id); } catch (_) { break; }
      if (!t || t.status !== "loading") break;
      await sleep(250);
    }
    return { settled: !!(r && r.ok !== false) };
  };

  api.registerOp("checkout_observe", opObserve, { kind: "read", needsTab: true, frames: false, timeout: 20000 });
  api.registerOp("checkout_act", opAct, { kind: "act", needsTab: true, frames: false, timeout: 30000 });
  api.registerOp("checkout_settle", opSettle, { kind: "read", needsTab: true, frames: false, timeout: 20000 });

  const c = C();
  if (c && c.tabs && c.tabs.onRemoved && c.tabs.onRemoved.addListener) c.tabs.onRemoved.addListener((id) => { seen.delete(id); });
  if (c && c.runtime && c.runtime.onMessage && c.runtime.onMessage.addListener) {
    c.runtime.onMessage.addListener((msg, sender, sendResponse) => {
      if (!msg || typeof msg !== "object") return false;
      if (sender && sender.id && c.runtime.id && sender.id !== c.runtime.id) return false;   // our own content scripts only
      if (msg.ns === "nimbus.checkout.bg" && msg.type === "network_idle") { sendResponse({ idle: true, known: false }); return false; }
      if (msg.ns === "nimbus.wallet" && (msg.type === "deliver" || msg.type === "verify_pay_token")) {
        const broker = getParts() && getParts().broker;
        const fn = broker && (msg.type === "deliver" ? broker.deliver : broker.verifyPay);
        if (!fn || !sender || !sender.tab) { sendResponse({ ok: false, reason: "wallet_unavailable" }); return false; }
        fn(msg.req, sender).then((r) => sendResponse(r), () => sendResponse({ ok: false, reason: "error" }));
        return true;
      }
      return false;
    });
  }
}
