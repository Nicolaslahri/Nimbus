// Constants and config helpers for the bridge client. No chrome.* access here (pure, testable).

export const DEFAULT_PORT = 8777;
export const HOST = "127.0.0.1"; // never configurable: the daemon only ever listens on loopback
export const PATH = "/hands";

export const KEYS = {
  config: "nimbus.bridge.config",   // chrome.storage.local: { port, token, installId, enabled }
  runtime: "nimbus.bridge.runtime", // chrome.storage.local: { attempts, nextRetryAt, lastError, lastConnectedAt }
  status: "nimbus.bridge.status",   // chrome.storage.session: what the popup shows (never contains the token)
  outbox: "nimbus.bridge.outbox",   // chrome.storage.session: messages not yet delivered
  inflight: "nimbus.bridge.inflight", // chrome.storage.session: ids of ops running when the worker died
};

export const ALARM = "nimbus-bridge-wake";
export const ALARM_PERIOD_MIN = 0.5; // Chrome's minimum

export const MSG_TYPE = "nimbus:bridge";        // runtime message from popup/options: { type, cmd, ... }
export const STATUS_MSG = "nimbus:bridge:status"; // broadcast to popup on each status change

export const PROTOCOL = 2;
export const MIN_DAEMON = 1;

export const T = {
  helloWaitMs: 3000,      // no welcome after this: assume a v1 daemon
  connectTimeoutMs: 8000, // a socket stuck in CONNECTING
  pingEveryMs: 20000,     // also keeps the MV3 worker alive (ws traffic resets its idle timer)
  deadAfterMs: 45000,     // v2: nothing received for this long means the link is dead
  stableAfterMs: 10000,   // connected this long: reset the backoff counter
  backoffBaseMs: 1000,    // retries never stop: 1 s, 2 s, 4 s, 8 s, then every 10 s for as long as the daemon is away
  backoffCapMs: 10000,
  wakeMinGapMs: 2000,     // a tab/window event may connect at once, but not more often than this
  stuckHandshakeMs: 15000, // a socket still connecting / handshaking this long is dead (its timers died with the worker)
  replyTtlMs: 30000,      // a queued reply older than this is useless (the caller timed out)
  eventTtlMs: 300000,
  defaultOpTimeoutMs: 30000,
  maxOpTimeoutMs: 180000,
  // A refusal never ends the retrying (a daemon restart changes what it accepts); it only slows it, to 10 s at most.
  authRetryMs: 10000,
  replacedRetryMs: 5000,
  replacedStormRetryMs: 10000,
  incompatibleRetryMs: 10000,
};

export const LIMITS = {
  maxFrameBytes: 8 * 1024 * 1024 - 65536, // daemon caps frames at 8 MiB
  maxQueuedReplyBytes: 1024 * 1024,
  maxQueuedReplies: 100,
  maxQueuedEvents: 200,
};

export function normalizePort(p) {
  const n = typeof p === "string" && /^\d+$/.test(p.trim()) ? Number(p) : p;
  return Number.isInteger(n) && n >= 1024 && n <= 65535 ? n : null;
}

export function wsUrl(port) {
  return `ws://${HOST}:${normalizePort(port) ?? DEFAULT_PORT}${PATH}`;
}

export function defaultConfig() {
  return { port: DEFAULT_PORT, token: "", installId: "", enabled: true };
}

/** Merge stored config over defaults, dropping anything invalid. */
export function sanitizeConfig(raw) {
  const d = defaultConfig();
  const c = raw && typeof raw === "object" ? raw : {};
  return {
    port: normalizePort(c.port) ?? d.port,
    token: typeof c.token === "string" ? c.token.trim().slice(0, 256) : "",
    installId: typeof c.installId === "string" && /^[0-9a-f]{16,64}$/.test(c.installId) ? c.installId : "",
    enabled: c.enabled === false ? false : true,
  };
}

export function newInstallId(getRandomValues) {
  const b = new Uint8Array(16);
  getRandomValues(b);
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}
