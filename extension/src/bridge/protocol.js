// Wire protocol helpers: hello, inbound classification, v1 shim, reply shaping. Pure functions.

import { PROTOCOL, MIN_DAEMON, LIMITS } from "./config.js";

export function buildHello({ token, ext, id, caps, build }) {
  return {
    type: "hello", v: PROTOCOL, token: token || "", ext, build: build || "", id, caps: caps || [], min_daemon: MIN_DAEMON,
    // v1 daemons ignore unknown frames; this keeps the old greeting available to anything that still reads it.
    hello: "nimbus-hands", version: ext,
  };
}

/** What kind of frame did the daemon send? */
export function classify(msg) {
  if (!msg || typeof msg !== "object" || Array.isArray(msg)) return "junk";
  if (msg.type === "welcome") return "welcome";
  if (msg.type === "reject") return "reject";
  if (msg.type === "replaced") return "replaced";
  if (msg.type === "ping" || msg.ping === true) return "ping";
  if (msg.type === "pong" || msg.pong === true) return "pong";
  if (msg.type === "stop") return "stop";
  if (msg.type === "cancel") return "cancel";
  if (typeof msg.op === "string" && msg.id !== undefined && msg.id !== null) return "request";
  return "unknown";
}

/**
 * One request shape for the router, whatever the wire version.
 * v2: { id, v:2, op, args, tab?, frame?, snap?, timeout? }
 * v1: { id, op, ...flat }  -> args = every flat field (v1 ops read req.tab, req.n ... from there), v = 1.
 */
export function normalizeRequest(msg) {
  if (msg.v === 2 || (msg.args && typeof msg.args === "object" && !Array.isArray(msg.args))) {
    const out = {
      id: msg.id, v: 2, op: msg.op,
      args: msg.args && typeof msg.args === "object" ? msg.args : {},
    };
    for (const k of ["tab", "frame", "snap", "timeout"]) if (msg[k] !== undefined) out[k] = msg[k];
    return out;
  }
  const { id, op, ...flat } = msg;
  return { id, v: 1, op, args: flat };
}

export function toError(e) {
  if (e && typeof e === "object" && typeof e.code === "string") {
    const o = { code: e.code, message: String(e.message ?? e.code) };
    if (e.hint) o.hint = String(e.hint);
    if (typeof e.retryable === "boolean") o.retryable = e.retryable;
    for (const k of ["confirm_id", "reason", "summary", "expires_ms", "rule", "matches", "n"]) {
      const v = e[k];
      if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") o[k] = typeof v === "string" ? v.slice(0, 300) : v;
    }
    return o;
  }
  return { code: "internal", message: String((e && e.message) || e || "unknown error") };
}

/** Accept a handler outcome: { ok, result|error } as is, a thrown error, or a bare value as the result. */
export function normalizeOutcome(out) {
  if (out && typeof out === "object" && typeof out.ok === "boolean") {
    if (out.ok) return { ok: true, result: out.result !== undefined ? out.result : out.data };
    return { ok: false, error: toError(out.error ?? { message: "failed" }) };
  }
  return { ok: true, result: out === undefined ? {} : out };
}

/** Frame (as an object) answering request `req`, shaped for its wire version. */
export function buildReply(req, outcome) {
  const o = normalizeOutcome(outcome);
  if (req.v === 2) {
    return o.ok ? { id: req.id, ok: true, result: o.result } : { id: req.id, ok: false, error: o.error };
  }
  // v1 daemon reads msg["data"] and msg["error"] (a string)
  return o.ok
    ? { id: req.id, ok: true, data: o.result }
    : { id: req.id, ok: false, error: o.error.message, code: o.error.code };
}

function byteLength(s) {
  return s.length < 1_000_000 ? s.length : new TextEncoder().encode(s).length;
}

/** JSON string for a reply; an oversize or unserializable result becomes an explicit error, never a dropped frame. */
export function serializeReply(req, outcome) {
  let s;
  try { s = JSON.stringify(buildReply(req, outcome)); } catch (e) {
    s = JSON.stringify(buildReply(req, { ok: false, error: { code: "internal", message: "result not serializable: " + e.message } }));
  }
  if (byteLength(s) > LIMITS.maxFrameBytes) {
    const size = byteLength(s);
    s = JSON.stringify(buildReply(req, {
      ok: false,
      error: { code: "internal", message: `result too large (${size} bytes)`, hint: "ask for less: a smaller max, a since snapshot, or one frame", retryable: false },
    }));
  }
  return s;
}
