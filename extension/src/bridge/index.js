// Bridge entry (module #8 of the fixed list in background.js). Wires BridgeClient to chrome.*:
// worker wake-ups (startup, install, alarm), config changes, popup commands, window focus reports, and the
// onStop hook. Everything that must wake a dead service worker is registered synchronously in register().

import { ALARM, ALARM_PERIOD_MIN, KEYS, MSG_TYPE, STATUS_MSG } from "./config.js";
import { BridgeClient } from "./client.js";
import { toUiStatus } from "../ui/status.js";
import { buildId } from "../build_id.js";

let client = null;
let dispatcher = null;

/** Core hands the router over: api.dispatch(req, ctx) or setDispatcher(fn). req = { id, v, op, args, tab?, frame?, snap?, timeout? } */
export function setDispatcher(fn) { dispatcher = fn; }

/** Other parts push unsolicited events (tab, nav, download, stop, status) through here. Returns "sent" | "queued". */
export function emitEvent(name, data, opts) {
  return client ? client.emitEvent(name, data, opts) : "queued";
}

export function getClient() { return client; }

function area(a) {
  return {
    async get(k) { return (await a.get(k)) || {}; },
    async set(o) { await a.set(o); },
    async remove(k) { await a.remove(k); },
  };
}

async function getWindows() {
  const wins = await chrome.windows.getAll({ windowTypes: ["normal"] });
  return { windows: wins.length, focus: wins.some((w) => w.focused) };
}

export function register(api = {}) {
  if (client) return client;
  const g = globalThis;
  const c = g.chrome;
  const session = c.storage.session || c.storage.local; // session needs Chrome 102+, the manifest requires 116

  const fallbackDispatch = async (req, ctx) => {
    const found = api.getOp && api.getOp(req.op);
    const handler = found && (found.handler || found);
    if (typeof handler !== "function") {
      return { ok: false, error: { code: "unsupported", message: `unknown op ${req.op}` } };
    }
    return handler(req.args, { ...ctx, req, tab: req.tab, frame: req.frame, snap: req.snap });
  };

  client = new BridgeClient({
    WebSocket: g.WebSocket,
    local: area(c.storage.local),
    session: area(session),
    now: () => Date.now(),
    setTimeout: (f, ms) => g.setTimeout(f, ms),
    clearTimeout: (t) => g.clearTimeout(t),
    setInterval: (f, ms) => g.setInterval(f, ms),
    clearInterval: (t) => g.clearInterval(t),
    random: Math.random,
    getRandomValues: (b) => g.crypto.getRandomValues(b),
    extVersion: c.runtime.getManifest().version,
    build: () => buildId(c.runtime),   // hashed from the files Chrome actually loaded (nothing is written to disk); the daemon compares it with its own folder
    opTimeout: (op) => { const f = api.getOp && api.getOp(op); return f && f.meta && f.meta.timeout; },   // ops that wait for the user (fill_form) ask for longer than the default
    listOps: () => (api.listOps ? api.listOps() : []),
    dispatch: (req, ctx) => (api.dispatch || api.handleRequest || dispatcher || fallbackDispatch)(req, ctx),
    runHooks: (kind, ctx) => (api.runHooks ? api.runHooks(kind, ctx) : undefined),
    getWindows,
    log: (...a) => (api.log ? api.log("bridge", ...a) : undefined),
    onStatus: (status) => {
      try { c.runtime.sendMessage({ type: STATUS_MSG, status }).catch(() => {}); } catch { /* no popup open */ }
      try { if (api.broadcast) api.broadcast("status", toUiStatus(status)); } catch { /* popup closed */ }
    },
  });

  api.emitEvent = emitEvent; // convenience for parts that only see `api`
  if (api.registerHook) api.registerHook("onStop", (ctx) => client.notifyStop(ctx || {}));

  // The 30 s wake-up alarm: recreated whenever it is missing or has a different period (alarms do not survive a browser restart).
  const ensureAlarm = () => c.alarms.get(ALARM).then((a) => {
    if (!a || a.periodInMinutes !== ALARM_PERIOD_MIN) c.alarms.create(ALARM, { delayInMinutes: ALARM_PERIOD_MIN, periodInMinutes: ALARM_PERIOD_MIN });
  }).catch(() => {});
  // --- worker wake-ups: all registered synchronously so a cold-started worker receives the event that woke it
  c.runtime.onStartup.addListener(() => { ensureAlarm(); client.ensureConnected("startup"); });
  c.runtime.onInstalled.addListener(() => { ensureAlarm(); client.ensureConnected("startup"); });
  c.alarms.onAlarm.addListener((a) => { if (a.name === ALARM) client.ensureConnected("alarm"); });
  // Any browser activity may mean the daemon is back and this worker is the only thing that has not noticed: try at once
  // (throttled inside the client). The listeners also wake a suspended worker, which then starts and connects.
  const wake = () => { if (client.started) client.ensureConnected("wake"); else client.start().catch(() => {}); };
  for (const ev of [c.tabs && c.tabs.onCreated, c.tabs && c.tabs.onActivated, c.tabs && c.tabs.onUpdated, c.tabs && c.tabs.onRemoved,
                    c.windows && c.windows.onFocusChanged, c.windows && c.windows.onCreated]) {
    try { if (ev && ev.addListener) ev.addListener(wake); } catch { /* an event this Chrome lacks */ }
  }
  c.storage.onChanged.addListener((changes, areaName) => { if (areaName === "local" && changes[KEYS.config]) client.reloadConfig(); });

  // Chrome profiles: tell the daemon which profile has focus and how many windows (it routes actions by this)
  const report = (extra) => client.report(extra).catch(() => {});
  c.windows.onFocusChanged.addListener((id) => { if (id !== c.windows.WINDOW_ID_NONE) report({ focus: true }); });
  c.windows.onCreated.addListener(() => report());
  c.windows.onRemoved.addListener(() => report());

  // --- popup / options commands (extension pages only; content scripts have sender.tab and are refused)
  c.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    // The page's scroll / resize / layout nudges (content/actions/review.js, content scripts only) go on to nimbusd, which
    // moves the drawings. Nothing else a page can say is relayed.
    if (msg && typeof msg === "object" && typeof msg.draw_ev === "string" && sender && sender.id === c.runtime.id && sender.tab) {
      client.sendFlat({ draw_ev: msg.draw_ev.slice(0, 12) });
      return false;
    }
    if (!msg || msg.type !== MSG_TYPE) return false;
    const fromExtPage = typeof sender.url === "string" && sender.url.startsWith(c.runtime.getURL(""));   // the options page opens in a tab, so a tab alone does not mean content script
    if (sender.id !== c.runtime.id || (sender.tab && !fromExtPage)) { sendResponse({ ok: false, error: "not allowed" }); return false; }
    handleCommand(msg).then((r) => sendResponse({ ok: true, ...r }), (e) => sendResponse({ ok: false, error: String((e && e.message) || e) }));
    return true;
  });

  ensureAlarm();

  client.start().catch((e) => api.log && api.log("bridge start failed", e));
  return client;
}

async function handleCommand(msg) {
  await client.start(); // no-op once started; makes a command that woke a cold worker wait for stored config
  switch (msg.cmd) {
    case "status": client.ensureConnected("wake"); return { status: client.getStatus() }; // opening the popup is a wake-up too
    case "connect": await client.setConfig({ enabled: true }); client.ensureConnected("manual"); return { status: client.getStatus() };
    case "disconnect": return { status: await client.setConfig({ enabled: false }) };
    case "set_config": return { status: await client.setConfig(pick(msg)) };
    case "stop": client.notifyStop({ source: "popup", reason: msg.reason || "popup stop" }); return { status: client.getStatus() };
    default: throw new Error("unknown bridge command: " + msg.cmd);
  }
}

function pick(msg) {
  const o = {};
  for (const k of ["port", "token", "enabled"]) if (k in msg && msg[k] !== undefined) o[k] = msg[k];
  return o;
}
