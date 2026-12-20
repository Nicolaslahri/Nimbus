import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import * as C from "../../phone/web/crypto.js";
import { startGateway } from "./_fakegw.mjs";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// "Nimbus-Sig d=.., ts=.., n=.., s=.." -> {d, ts, n, s}
function parseAuth(h) {
  const m = /^Nimbus-Sig\s+(.+)$/.exec(h.Authorization);
  const o = {};
  for (const p of m[1].split(",")) { const [k, ...v] = p.trim().split("="); o[k] = v.join("="); }
  return o;
}

test("base64url round trips and has no padding", () => {
  for (const n of [0, 1, 2, 3, 31, 32, 65, 300]) {
    const b = crypto.getRandomValues(new Uint8Array(n));
    const s = C.b64u(b);
    assert.match(s, /^[A-Za-z0-9_-]*$/);
    assert.deepEqual(C.unb64u(s), b);
  }
});

test("identity: P-256, private key non-extractable, id and fingerprint derived from pub", async () => {
  const i = await C.generateIdentity("Pixel");
  assert.equal(i.privateKey.extractable, false);
  await assert.rejects(crypto.subtle.exportKey("pkcs8", i.privateKey));
  await assert.rejects(crypto.subtle.exportKey("jwk", i.privateKey));
  const raw = C.unb64u(i.pub);
  assert.equal(raw.length, 65);
  assert.equal(raw[0], 4);
  const h = createHash("sha256").update(raw).digest("hex");
  assert.equal(i.id, h.slice(0, 32));
  assert.equal(i.fingerprint, h.slice(0, 12).toUpperCase().match(/.{4}/g).join(" "));
  const j = await C.generateIdentity("Other");
  assert.notEqual(i.id, j.id);
});

test("canonical string layout is METHOD|path|ts|nonce|bodyhash", () => {
  assert.equal(C.canonical("post", "/pair", 5, "n", "h"), "POST|/pair|5|n|h");
});

test("signRequest: Authorization header with ms timestamp, verifies, and any change breaks it", async () => {
  const i = await C.generateIdentity();
  const body = JSON.stringify({ a: 1 });
  const hd = await C.signRequest(i, "post", "/api/x?y=1", body, { ts: 1700000000123, nonce: "nonce-nonce-nonce1" });
  assert.deepEqual(Object.keys(hd), ["Authorization"]);
  const p = parseAuth(hd);
  assert.equal(p.d, i.id); assert.equal(p.ts, "1700000000123"); assert.equal(p.n, "nonce-nonce-nonce1");
  const bh = createHash("sha256").update(body).digest("hex");
  assert.equal(C.unb64u(p.s).length, 64, "P1363 r||s");
  assert.ok(await C.verify(i.pub, C.canonical("POST", "/api/x?y=1", "1700000000123", "nonce-nonce-nonce1", bh), p.s));
  for (const bad of [
    C.canonical("GET", "/api/x?y=1", "1700000000123", "nonce-nonce-nonce1", bh),
    C.canonical("POST", "/api/x?y=2", "1700000000123", "nonce-nonce-nonce1", bh),
    C.canonical("POST", "/api/x?y=1", "1700000000124", "nonce-nonce-nonce1", bh),
    C.canonical("POST", "/api/x?y=1", "1700000000123", "nonce-nonce-nonce2", bh),
    C.canonical("POST", "/api/x?y=1", "1700000000123", "nonce-nonce-nonce1", createHash("sha256").update("{}").digest("hex")),
  ]) assert.equal(await C.verify(i.pub, bad, p.s), false);
  const other = await C.generateIdentity();
  assert.equal(await C.verify(other.pub, C.canonical("POST", "/api/x?y=1", "1700000000123", "nonce-nonce-nonce1", bh), p.s), false);
});

test("default timestamp is unix milliseconds; nonce matches the server pattern and is unique", async () => {
  const i = await C.generateIdentity();
  const t0 = Date.now();
  const a = parseAuth(await C.signRequest(i, "GET", "/api/ping", null));
  const b = parseAuth(await C.signRequest(i, "GET", "/api/ping", null));
  assert.ok(Number(a.ts) >= t0 && Number(a.ts) <= Date.now());
  assert.match(a.n, /^[A-Za-z0-9_-]{16,64}$/);
  assert.notEqual(a.n, b.n);
  const empty = createHash("sha256").update("").digest("hex");
  assert.ok(await C.verify(i.pub, C.canonical("GET", "/api/ping", a.ts, a.n, empty), a.s), "empty body hashes the empty string");
});

test("signedFetch adds the header, never sends cookies or referrer, refuses FormData", async () => {
  const i = await C.generateIdentity();
  let seen;
  const fake = async (url, init) => { seen = { url, init }; return new Response("{}"); };
  await C.signedFetch(i, "/api/devices", { method: "POST", body: '{"x":1}' }, fake, "http://127.0.0.1:1");
  assert.equal(seen.url, "http://127.0.0.1:1/api/devices");
  assert.equal(seen.init.credentials, "omit");
  assert.equal(seen.init.referrerPolicy, "no-referrer");
  assert.equal(seen.init.headers["Content-Type"], "application/json");
  assert.match(seen.init.headers.Authorization, /^Nimbus-Sig d=[0-9a-f]{32}, ts=\d+, n=\S+, s=\S+$/);
  await assert.rejects(C.signedFetch(i, "/x", { method: "POST", body: new FormData() }, fake));
  // Blob bodies are signed over their exact bytes
  await C.signedFetch(i, "/api/share", { method: "POST", body: new Blob(["hello"]) }, fake);
  const p = parseAuth(seen.init.headers);
  assert.ok(await C.verify(i.pub, C.canonical("POST", "/api/share", p.ts, p.n, createHash("sha256").update("hello").digest("hex")), p.s));
});

test("ws auth signs WS|device|nonce and carries last_seq; confirm signs CONFIRM|device|id|ok|ts|nonce", async () => {
  const i = await C.generateIdentity();
  const a = await C.signWsAuth(i, "CHAL", { last_seq: 7 });
  assert.equal(a.t, "auth"); assert.equal(a.last_seq, 7);
  assert.ok(await C.verify(i.pub, `WS|${i.id}|CHAL`, a.sig));
  assert.equal(await C.verify(i.pub, `WS|${i.id}|OTHER`, a.sig), false, "bound to this challenge");
  const c = await C.signConfirm(i, "cf9", true, { ts: 20, nonce: "m".repeat(20) });
  assert.ok(await C.verify(i.pub, `CONFIRM|${i.id}|cf9|1|20|${"m".repeat(20)}`, c.sig));
  assert.equal(await C.verify(i.pub, `CONFIRM|${i.id}|cf9|0|20|${"m".repeat(20)}`, c.sig), false, "approve cannot be replayed as deny");
  const now = await C.signConfirm(i, "cf9", false);
  assert.ok(Math.abs(now.ts - Date.now()) < 2000, "ts is unix ms");
});

test("name cleaning matches phone/devices.py clean_name", () => {
  assert.equal(C.cleanDeviceName("  Pixel <8>\n"), "Pixel 8");
  assert.equal(C.cleanDeviceName(""), "Phone");
  assert.equal(C.cleanDeviceName("a".repeat(100)).length, 40);
  assert.equal(C.cleanDeviceName("x\u200by"), "xy", "zero width characters dropped");
  assert.equal(C.cleanDeviceName("a\u00a0b"), "ab", "non-ASCII spaces are not printable in Python either");
  assert.equal(C.displayFingerprint("AB12 CD34 EF56"), "AB12-CD34-EF56");
});

test("identity storage round trip keeps CryptoKeys usable, clear wipes it", async () => {
  C.setStore(C.memoryStore());
  assert.equal(await C.loadIdentity(), null);
  const i = await C.generateIdentity("A");
  await C.saveIdentity(i);
  const back = await C.loadIdentity();
  assert.equal(back.id, i.id);
  assert.ok(await C.verify(i.pub, "m", await C.sign(back.privateKey, "m")));
  await C.clearIdentity();
  assert.equal(await C.loadIdentity(), null);
});

test("parsePairLink accepts the QR link and the pasted in-app form, and rejects everything else", () => {
  const sec = "a".repeat(43), fp = "ab".repeat(16);
  const qr = `https://pc.tail1234.ts.net/pair#s=${sec}&f=${fp}`;
  const r = C.parsePairLink(qr, "https://pc.tail1234.ts.net");
  assert.ok(r.ok); assert.equal(r.origin, "https://pc.tail1234.ts.net"); assert.equal(r.secret, sec); assert.equal(r.fp, fp);
  assert.ok(C.parsePairLink(`https://pc.ts.net/#/pair?s=${sec}&f=${fp}`).ok, "in-app route form");
  const nofp = C.parsePairLink(`https://pc.ts.net/pair#s=${sec}`);
  assert.ok(nofp.ok); assert.equal(nofp.fp, "", "fingerprint is optional (tailscale serve has a public certificate)");
  assert.equal(C.parsePairLink(qr, "https://evil.example").ok, false, "other origin refused");
  assert.equal(C.parsePairLink("not a url").ok, false);
  assert.equal(C.parsePairLink("https://x/#/home").ok, false);
  assert.equal(C.parsePairLink("https://x/pair#s=short").ok, false);
  assert.equal(C.parsePairLink(`https://x/pair#s=${sec}&f=zz`).ok, false);
  // the secret lives in the fragment, which browsers never send to the server
  assert.equal(new URL(qr).search, "");
});

test("pairDevice: full pairing against the fake gateway", async () => {
  const gw = await startGateway();
  try {
    const link = C.parsePairLink(gw.pairLink(), gw.origin);
    let pending;
    const res = await C.pairDevice({ base: gw.origin, link, name: "Pixel <8>", pollMs: 5, sleep, onPending: (x) => { pending = x; setTimeout(() => gw.approve(gw.pendingIds()[0]), 30); } });
    assert.ok(res.ok, res.error);
    assert.equal(res.identity.name, "Pixel 8");
    assert.equal(res.identity.server_fp, gw.fp);
    assert.equal(pending.fingerprint, res.identity.fingerprint);
    assert.ok(gw.state.devices.has(res.identity.id), "gateway registered only after approval");
    assert.equal([...gw.state.pending.values()][0].name, "Pixel 8");
  } finally { gw.close(); }
});

test("pairDevice: wrong secret, closed window, denied, unreachable, timeout; nothing registered on failure", async () => {
  const gw = await startGateway();
  try {
    const good = C.parsePairLink(gw.pairLink(), gw.origin);
    let r = await C.pairDevice({ base: gw.origin, link: { ...good, secret: "x".repeat(43) }, name: "n", sleep, pollMs: 5 });
    assert.equal(r.ok, false); assert.equal(r.code, "secret");
    r = await C.pairDevice({ base: gw.origin, link: good, name: "n", sleep, pollMs: 5, onPending: () => setTimeout(() => gw.deny(gw.pendingIds().at(-1)), 20) });
    assert.equal(r.code, "denied");
    r = await C.pairDevice({ base: gw.origin, link: good, name: "n", sleep, pollMs: 5 });
    assert.equal(r.code, "secret", "the secret is single use: a second try is refused");
    assert.equal(gw.state.devices.size, 0);
    r = await C.pairDevice({ base: "http://127.0.0.1:1", link: good, name: "n", sleep, pollMs: 5 });
    assert.equal(r.code, "network");
    gw.openWindow();
    r = await C.pairDevice({ base: gw.origin, link: good, name: "n", sleep, pollMs: 5, timeoutMs: 40 });
    assert.equal(r.code, "expired");
    gw.openWindow();
    const ctl = new AbortController();
    r = await C.pairDevice({ base: gw.origin, link: good, name: "n", sleep, pollMs: 5, signal: ctl.signal, onPending: () => ctl.abort() });
    assert.equal(r.code, "cancelled");
    assert.equal(gw.state.devices.size, 0, "nothing registered without approval");
  } finally { gw.close(); }
});

test("gateway rejects replayed nonce, stale timestamp and unknown device (sanity of the fake)", async () => {
  const gw = await startGateway();
  try {
    const link = C.parsePairLink(gw.pairLink(), gw.origin);
    const res = await C.pairDevice({ base: gw.origin, link, name: "n", sleep, pollMs: 5, onPending: () => setTimeout(() => gw.approve(gw.pendingIds()[0]), 10) });
    const idn = res.identity;
    const hd = await C.signRequest(idn, "POST", "/api/ws-ticket", "");
    const go = (h) => fetch(gw.origin + "/api/ws-ticket", { method: "POST", headers: h });
    assert.equal((await go(hd)).status, 200); assert.equal((await go(hd)).status, 401, "replay");
    assert.equal((await go(await C.signRequest(idn, "POST", "/api/ws-ticket", "", { ts: Date.now() - 120000 }))).status, 401, "skew");
    assert.equal((await go(await C.signRequest(await C.generateIdentity(), "POST", "/api/ws-ticket", ""))).status, 401, "unknown device");
  } finally { gw.close(); }
});
