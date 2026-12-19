// Nimbus phone: device identity and request signing (WebCrypto).
//
// WIRE FORMAT. This is exactly what phone/auth.py, phone/pairing.py and
// phone/gateway.py read; tests/phone/test_security.py (WireContract) runs this
// file under node against those modules.
//   key        ECDSA P-256 generated on the phone, private key non-extractable,
//              stored as a CryptoKey in IndexedDB. It never leaves the device.
//   pub        raw uncompressed point (65 bytes), base64url, no padding.
//   device id  first 32 hex chars of sha256(pub raw bytes).
//   fingerprint  first 12 hex chars of that sha256, uppercase, groups of 4.
//              identity.fingerprint uses spaces ("A1B2 C3D4 E5F6"); the PC shows
//              dashes, so use displayFingerprint() for anything on screen.
//   signature  WebCrypto ECDSA/SHA-256 output: IEEE P1363, r||s, 64 bytes, base64url.
//   every API request (not /pair):
//       Authorization: Nimbus-Sig d=<device id>, ts=<unix ms>, n=<nonce>, s=<sig>
//       signed string  METHOD|path+query|ts|nonce|sha256hex(body)
//       path+query is the raw request target as sent; nonce is 16 random bytes
//       base64url (22 chars); empty body hashes the empty string.
//   pairing    QR link  <origin>/pair#s=<secret>&f=<tls fingerprint, optional>
//              POST /pair {secret, pub, name, proof}      (no Authorization)
//                  proof = sign("PAIR|secret|name|pub")   name already cleaned
//                  -> {request_id, poll_token, fingerprint}   fingerprint of OUR key
//              POST /pair/status {request_id, poll_token}
//                  -> {state: pending|approved|denied|expired, device_id?}
//   websocket  POST /api/ws-ticket (signed, empty body) -> {ticket}
//              connect /ws?ticket=<ticket>; server sends {t:"challenge", nonce};
//              client answers {t:"auth", sig, last_seq} with
//              sig = sign("WS|<device id>|<nonce>"); server sends {t:"hello",
//              mode:"replay"|"snapshot", ...} then the missed frames.
//   extreme confirm   {t:"confirm_answer", id, ok, ts, nonce, sig}
//              sig = sign("CONFIRM|<device id>|<confirm id>|<1|0>|ts|nonce"),
//              ts in unix ms, accepted for 30 s.
//
// Nothing here touches the network or the DOM except the IndexedDB default
// store, which tests replace with setStore().

const enc = new TextEncoder();
const subtle = () => globalThis.crypto.subtle;

export function b64u(bytes) {
  const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let s = "";
  for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode(...u8.subarray(i, i + 0x8000));
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function unb64u(str) {
  const s = String(str).replace(/-/g, "+").replace(/_/g, "/");
  const bin = atob(s + "=".repeat((4 - (s.length % 4)) % 4));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function hex(bytes) {
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function sha256(data) {
  const buf = typeof data === "string" ? enc.encode(data) : data;
  return new Uint8Array(await subtle().digest("SHA-256", buf));
}
export async function sha256Hex(data) { return hex(await sha256(data)); }

export function randomNonce(n = 16) {
  return b64u(globalThis.crypto.getRandomValues(new Uint8Array(n)));
}

// ---- storage: tiny key/value over IndexedDB, swappable for tests ----
function idbStore() {
  let dbp = null;
  const open = () => dbp || (dbp = new Promise((res, rej) => {
    const r = indexedDB.open("nimbus", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("kv");
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  }));
  const run = async (mode, fn) => {
    const db = await open();
    return new Promise((res, rej) => {
      const tx = db.transaction("kv", mode);
      const rq = fn(tx.objectStore("kv"));
      tx.oncomplete = () => res(rq && rq.result);
      tx.onerror = tx.onabort = () => rej(tx.error);
    });
  };
  return {
    get: (k) => run("readonly", (s) => s.get(k)),
    set: (k, v) => run("readwrite", (s) => s.put(v, k)),
    del: (k) => run("readwrite", (s) => s.delete(k)),
  };
}

export function memoryStore() {
  const m = new Map();
  return { get: async (k) => m.get(k), set: async (k, v) => { m.set(k, v); }, del: async (k) => { m.delete(k); } };
}

let store = null;
export function setStore(s) { store = s; }
export function getStore() { return store || (store = idbStore()); }

// ---- identity ----
export async function deviceIdFromPub(pubB64) {
  return (await sha256Hex(unb64u(pubB64))).slice(0, 32);
}

export async function fingerprintOf(rawBytesOrB64) {
  const raw = typeof rawBytesOrB64 === "string" ? unb64u(rawBytesOrB64) : rawBytesOrB64;
  const h = (await sha256Hex(raw)).slice(0, 12).toUpperCase();
  return h.match(/.{4}/g).join(" ");
}

// The PC shows A1B2-C3D4-E5F6; show the same thing on the phone.
export function displayFingerprint(fp) { return String(fp || "").trim().replace(/\s+/g, "-"); }

// Same cleaning phone/devices.py applies, so the pairing proof (signed over the name) still verifies.
export function cleanDeviceName(name) {
  const s = Array.from(String(name ?? "")).filter((c) => !/[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}<>]|[^\S ]/u.test(c)).join("").trim();
  return Array.from(s).slice(0, 40).join("") || "Phone";
}

export async function generateIdentity(name = "Phone") {
  const pair = await subtle().generateKey({ name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"]);
  const pubRaw = new Uint8Array(await subtle().exportKey("raw", pair.publicKey));
  const pub = b64u(pubRaw);
  return {
    privateKey: pair.privateKey, // CryptoKey, non-extractable
    publicKey: pair.publicKey,
    pub,
    id: await deviceIdFromPub(pub),
    fingerprint: await fingerprintOf(pubRaw),
    name,
    created: Date.now(),
  };
}

// The record kept in IndexedDB: key objects plus pairing state.
export async function saveIdentity(idn) { await getStore().set("identity", idn); return idn; }
export async function loadIdentity() { return (await getStore().get("identity")) || null; }
export async function clearIdentity() { await getStore().del("identity"); await getStore().del("last_seq"); }

// ---- signing ----
export function canonical(method, pathWithQuery, ts, nonce, bodyHash) {
  return [String(method).toUpperCase(), pathWithQuery, String(ts), nonce, bodyHash].join("|");
}

export async function sign(privateKey, message) {
  const sig = await subtle().sign({ name: "ECDSA", hash: "SHA-256" }, privateKey, typeof message === "string" ? enc.encode(message) : message);
  return b64u(sig);
}

export async function verify(pubB64, message, sigB64) {
  const key = await subtle().importKey("raw", unb64u(pubB64), { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
  return subtle().verify({ name: "ECDSA", hash: "SHA-256" }, key, unb64u(sigB64), typeof message === "string" ? enc.encode(message) : message);
}

export function authHeader(id, ts, nonce, sig) { return `Nimbus-Sig d=${id}, ts=${ts}, n=${nonce}, s=${sig}`; }

// Returns {Authorization}. opts.ts (unix ms) and opts.nonce exist for tests.
export async function signRequest(idn, method, pathWithQuery, body, opts = {}) {
  const ts = opts.ts ?? Date.now();
  const nonce = opts.nonce ?? randomNonce();
  const bytes = body == null ? new Uint8Array(0) : typeof body === "string" ? enc.encode(body) : body instanceof ArrayBuffer ? new Uint8Array(body) : body;
  const sig = await sign(idn.privateKey, canonical(method, pathWithQuery, ts, nonce, await sha256Hex(bytes)));
  return { Authorization: authHeader(idn.id, ts, nonce, sig) };
}

// fetch() with the Authorization header added. `path` is origin-relative.
export async function signedFetch(idn, path, init = {}, fetchImpl = globalThis.fetch.bind(globalThis), base = "") {
  const method = (init.method || "GET").toUpperCase();
  const body = init.body;
  if (typeof FormData !== "undefined" && body instanceof FormData) throw new Error("signedFetch: send multipart as a Blob so the signed bytes match");
  let bytes = body;
  if (typeof Blob !== "undefined" && body instanceof Blob) bytes = new Uint8Array(await body.arrayBuffer());
  const headers = { ...(init.headers || {}), ...(await signRequest(idn, method, path, bytes)) };
  if (typeof body === "string" && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  return fetchImpl(base + path, { ...init, method, body, headers, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
}

// Answer to the socket challenge: first frame after {t:"challenge", nonce}.
export async function signWsAuth(idn, challenge, extra = {}) {
  return { t: "auth", sig: await sign(idn.privateKey, `WS|${idn.id}|${challenge}`), ...extra };
}

// Fresh signature for an extreme confirm. ts is unix ms; the PC rejects it after 30 s.
export async function signConfirm(idn, confirmId, ok, opts = {}) {
  const ts = opts.ts ?? Date.now();
  const nonce = opts.nonce ?? randomNonce();
  const sig = await sign(idn.privateKey, ["CONFIRM", idn.id, confirmId, ok ? "1" : "0", ts, nonce].join("|"));
  return { ts, nonce, sig };
}

// ---- pairing link parsing ----
// QR link: <origin>/pair#s=<one-time secret>&f=<tls fingerprint, optional>.
// The in-app route form <origin>/#/pair?s=..&f=.. is accepted too (paste box).
export function parsePairLink(text, originNow) {
  let u;
  try { u = new URL(String(text).trim()); } catch { return { ok: false, error: "That is not a Nimbus pairing link." }; }
  let q;
  const hash = u.hash.replace(/^#/, "");
  if (/^\/?pair(\?|$)/.test(hash)) q = new URLSearchParams(hash.split("?")[1] || "");
  else if (/\/pair\/?$/.test(u.pathname)) q = new URLSearchParams(hash);
  else return { ok: false, error: "That is not a Nimbus pairing link." };
  const secret = q.get("s") || "";
  const fp = (q.get("f") || q.get("fp") || "").replace(/[\s:-]+/g, "").toLowerCase();
  if (!/^[A-Za-z0-9_-]{16,128}$/.test(secret)) return { ok: false, error: "The pairing code looks damaged. Show a new one on your PC." };
  if (fp && !/^[0-9a-f]{16,64}$/.test(fp)) return { ok: false, error: "The pairing code looks damaged. Show a new one on your PC." };
  if (originNow && u.origin !== originNow) return { ok: false, error: "This code is for a different address. Open the link from your PC.", origin: u.origin };
  return { ok: true, secret, fp, origin: u.origin };
}

// ---- pairing protocol (network, no DOM) ----
// link = result of parsePairLink(). Resolves {ok:true, identity} (not yet
// saved: the caller saves it) or {ok:false, code, error}.
export async function pairDevice({ base, link, name, fetchImpl = globalThis.fetch?.bind(globalThis), onPending = () => {}, sleep = (ms) => new Promise((r) => setTimeout(r, ms)), timeoutMs = 125 * 1000, pollMs = 1500, signal }) {
  const cleaned = cleanDeviceName(name);
  const idn = await generateIdentity(cleaned);
  const fail = (code, error, extra = {}) => ({ ok: false, code, error, ...extra });
  const post = (path, obj) => fetchImpl(base + path, { method: "POST", body: JSON.stringify(obj), headers: { "Content-Type": "application/json" }, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
  let res;
  try {
    const proof = await sign(idn.privateKey, `PAIR|${link.secret}|${cleaned}|${idn.pub}`);
    res = await post("/pair", { secret: link.secret, pub: idn.pub, name: cleaned, proof });
  } catch { return fail("network", "Could not reach your PC. Check that Tailscale is on and try again."); }
  let body = {};
  try { body = await res.json(); } catch { /* not json */ }
  if (res.status === 429) return fail("rate", "Too many attempts. Wait a minute and try again.");
  if (!res.ok) {
    const e = body.error;
    if (e === "too_many_devices") return fail("full", "This PC already has the most phones it allows. Remove one in Settings first.");
    if (e === "already_paired") return fail("already", "This phone is already paired. Remove it in Settings on your PC to pair it again.");
    if (res.status === 404) return fail("closed", "Pairing is not open on your PC. Tap Pair phone there first.");
    return fail("secret", "That code was not accepted. It may have expired. Show a new one on your PC.");
  }
  if (!body.request_id || !body.poll_token) return fail("server", "Unexpected reply from your PC.");
  if (body.fingerprint && String(body.fingerprint).replace(/-/g, "") !== idn.fingerprint.replace(/ /g, "")) {
    return fail("fingerprint", "Your PC saw a different key than this phone made. Nothing was saved.");
  }
  onPending({ fingerprint: idn.fingerprint, requestId: body.request_id, expiresAt: Date.now() + timeoutMs });
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if (signal?.aborted) return fail("cancelled", "Pairing cancelled.");
    await sleep(pollMs);
    let r;
    try { r = await post("/pair/status", { request_id: body.request_id, poll_token: body.poll_token }); } catch { continue; }
    if (r.status === 429) { await sleep(pollMs * 2); continue; }
    if (!r.ok) return fail("server", "Your PC stopped the pairing.");
    const st = (await r.json()).state;
    if (st === "approved") return { ok: true, identity: { ...idn, server_fp: link.fp, origin: base, paired_at: Date.now() } };
    if (st === "denied") return fail("denied", "Pairing was declined on your PC.");
    if (st === "expired") return fail("expired", "Nobody approved this on the PC in time. Try again.");
  }
  return fail("expired", "Nobody approved this on the PC in time. Try again.");
}
