// In-process fake of the phone gateway, for PWA tests only. Loopback, random
// port. It speaks the wire format in phone/web/crypto.js and verifies every
// signature the way the real gateway must (skew, nonce reuse, unknown device).
import { createServer } from "node:http";
import { createHash, randomBytes } from "node:crypto";
import { readFileSync, existsSync, statSync } from "node:fs";
import { join } from "node:path";
import * as C from "../../phone/web/crypto.js";

const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml", ".png": "image/png" };

function wsFrame(text) {
  const p = Buffer.from(text);
  const h = p.length < 126 ? Buffer.from([0x81, p.length]) : p.length < 65536 ? Buffer.from([0x81, 126, p.length >> 8, p.length & 255]) : null;
  return Buffer.concat([h, p]);
}

function* parseFrames(buf) {
  let o = 0;
  while (buf.length - o >= 2) {
    const b1 = buf[o], b2 = buf[o + 1]; let len = b2 & 127; let p = o + 2;
    if (len === 126) { len = buf.readUInt16BE(p); p += 2; } else if (len === 127) { len = Number(buf.readBigUInt64BE(p)); p += 8; }
    const masked = !!(b2 & 128); let mask; if (masked) { mask = buf.subarray(p, p + 4); p += 4; }
    if (buf.length - p < len) return;
    const data = Buffer.from(buf.subarray(p, p + len));
    if (masked) for (let i = 0; i < data.length; i++) data[i] ^= mask[i % 4];
    yield { op: b1 & 15, data };
    o = p + len;
  }
}

export async function startGateway({ webRoot, secret = "S".repeat(43), skew = 60, tlsFp = "ab".repeat(16) } = {}) {
  const fp = tlsFp; // what the QR carries as f=; the browser cannot check a TLS cert, so it only displays it
  const st = { devices: new Map(), pending: new Map(), nonces: new Set(), tickets: new Map(), sockets: new Set(), log: [], approved: new Set(), denied: new Set(), revokeNext: false, serverFrames: [], unauthorizedAlways: false, snapshotNext: false, window: true, badSecrets: 0 };

  // mirrors phone/auth.py Authenticator.verify_request
  async function auth(req, body, pubOverride) {
    const m = /^Nimbus-Sig\s+(.+)$/.exec(req.headers.authorization || "");
    if (!m) return { ok: false, why: "bad_header" };
    const h = {};
    for (const part of m[1].split(",")) { const [k, ...v] = part.trim().split("="); if (["d", "ts", "n", "s"].includes(k) && v.length && !(k in h)) h[k] = v.join("="); }
    if (Object.keys(h).length !== 4) return { ok: false, why: "bad_header" };
    const pub = pubOverride || st.devices.get(h.d)?.pub;
    if (!pub) return { ok: false, why: "unknown_device" };
    if (Math.abs(Date.now() - Number(h.ts)) > skew * 1000 || !/^[A-Za-z0-9_-]{16,64}$/.test(h.n)) return { ok: false, why: "bad_timestamp_or_nonce" };
    const bodyHash = createHash("sha256").update(body).digest("hex");
    if (!(await C.verify(pub, C.canonical(req.method, req.url, h.ts, h.n, bodyHash), h.s))) return { ok: false, why: "bad_signature" };
    if (st.nonces.has(h.d + h.n)) return { ok: false, why: "replay" };
    st.nonces.add(h.d + h.n);
    return { ok: true, id: h.d };
  }
  const json = (res, code, obj, extra = {}) => { res.writeHead(code, { "Content-Type": "application/json", ...extra }); res.end(JSON.stringify(obj)); };
  const readBody = (req) => new Promise((r) => { const c = []; req.on("data", (d) => c.push(d)); req.on("end", () => r(Buffer.concat(c))); });
  const shortFp = (pubB64) => createHash("sha256").update(Buffer.from(C.unb64u(pubB64))).digest("hex").slice(0, 12).toUpperCase().match(/.{4}/g).join("-");

  const srv = createServer(async (req, res) => {
    const u = new URL(req.url, "http://x");
    const body = await readBody(req);
    st.log.push(req.method + " " + req.url);
    const date = { Date: new Date().toUTCString() };
    // mirrors phone/pairing.py PairingManager.submit / status
    if (u.pathname === "/pair" && req.method === "POST") {
      let b; try { b = JSON.parse(body.toString()); } catch { return json(res, 400, { error: "bad_request" }); }
      if (!st.window || b.secret !== secret) { st.badSecrets++; return json(res, 403, { error: "pairing_failed" }); }
      let raw; try { raw = C.unb64u(b.pub); } catch { return json(res, 403, { error: "bad_key" }); }
      if (raw.length !== 65) return json(res, 403, { error: "bad_key" });
      const name = String(b.name || "Phone");
      if (!(await C.verify(b.pub, `PAIR|${b.secret}|${name}|${b.pub}`, b.proof || ""))) return json(res, 403, { error: "bad_proof" });
      const id = await C.deviceIdFromPub(b.pub);
      if (st.devices.has(id)) return json(res, 403, { error: "already_paired" });
      st.window = false; // single use
      const request_id = randomBytes(9).toString("base64url"), poll_token = randomBytes(24).toString("base64url");
      st.pending.set(request_id, { pub: b.pub, name, id, poll_token });
      return json(res, 200, { request_id, poll_token, fingerprint: shortFp(b.pub) });
    }
    if (u.pathname === "/pair/status" && req.method === "POST") {
      let b; try { b = JSON.parse(body.toString()); } catch { return json(res, 400, {}); }
      const p = st.pending.get(b.request_id);
      if (!p || p.poll_token !== b.poll_token) return json(res, 403, { error: "no_such_request" });
      if (st.denied.has(b.request_id)) return json(res, 200, { state: "denied" });
      if (st.approved.has(b.request_id)) { st.devices.set(p.id, { pub: p.pub, name: p.name }); return json(res, 200, { state: "approved", device_id: p.id }); }
      return json(res, 200, { state: "pending" });
    }
    if (u.pathname === "/api/ws-ticket" && req.method === "POST") {
      if (st.down) return json(res, 503, { error: "down" });
      const a = await auth(req, body);
      if (!a.ok || st.revokeNext || st.unauthorizedAlways) return json(res, 401, { error: "unauthorized" }, date);
      const ticket = randomBytes(12).toString("base64url");
      st.tickets.set(ticket, a.id);
      return json(res, 200, { ticket }, date);
    }
    if (u.pathname === "/api/ping") {
      const a = await auth(req, body);
      return a.ok ? json(res, 200, { ok: true }) : json(res, 401, { error: "unauthorized" });
    }
    if (u.pathname === "/modules.json") { res.writeHead(404); return res.end(); }
    if (!webRoot) { res.writeHead(404); return res.end(); }
    let p = decodeURIComponent(u.pathname); if (p === "/" || p === "/pair") p = "/index.html";
    const f = join(webRoot, p);
    if (!f.startsWith(webRoot) || !existsSync(f) || !statSync(f).isFile()) { res.writeHead(404); return res.end("nf"); }
    res.writeHead(200, { "Content-Type": types[f.slice(f.lastIndexOf("."))] || "application/octet-stream", "Cache-Control": "no-store" });
    res.end(readFileSync(f));
  });

  srv.on("upgrade", async (req, sock) => {
    const u = new URL(req.url, "http://x");
    const ticket = u.searchParams.get("ticket");
    const devId = st.tickets.get(ticket);
    if (u.pathname !== "/ws" || !devId) { sock.end("HTTP/1.1 401 Unauthorized\r\n\r\n"); return; }
    st.tickets.delete(ticket); // single use
    const accept = createHash("sha1").update(req.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
    sock.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
    const client = { sock, id: devId, authed: false, got: [], send: (o) => sock.write(wsFrame(JSON.stringify(o))) };
    st.sockets.add(client);
    sock.on("close", () => st.sockets.delete(client));
    sock.on("error", () => {});
    const nonce = randomBytes(18).toString("base64url");
    client.send({ t: "challenge", nonce, proto: 1 });
    sock.on("data", async (buf) => {
      for (const f of parseFrames(buf)) {
        if (f.op === 8) { sock.end(); return; }
        if (f.op !== 1) continue;
        const m = JSON.parse(f.data.toString());
        client.got.push(m);
        if (!client.authed) {
          const pub = st.devices.get(devId)?.pub;
          // mirrors Authenticator.verify_challenge: signature over WS|device|nonce
          const ok = m.t === "auth" && pub && await C.verify(pub, `WS|${devId}|${nonce}`, m.sig || "");
          if (!ok) { sock.write(Buffer.from([0x88, 0x02, 0x11, 0x31])); sock.end(); return; } // close 4401
          client.authed = true;
          const last = Math.max(0, Number(m.last_seq) || 0);
          const snap = st.snapshotNext; st.snapshotNext = false;
          client.send({ t: "hello", device: devId, proto: 1, mode: snap ? "snapshot" : "replay", server_ms: Date.now(), ping_s: 25 });
          if (snap) client.send({ t: "state", snapshot: true, seq: st.serverFrames.length, state: "idle" });
          else for (const f of st.serverFrames) if (f.seq > last) client.send(f);
        } else if (m.t === "ping") client.send({ t: "pong", n: m.n, server_ms: Date.now() });
      }
    });
  });

  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  const port = srv.address().port;
  return {
    port, origin: `http://127.0.0.1:${port}`, state: st, fp, secret,
    pairLink: () => `http://127.0.0.1:${port}/pair#s=${secret}&f=${fp}`,
    pairLinkNoFp: () => `http://127.0.0.1:${port}/pair#s=${secret}`,
    openWindow() { st.window = true; },
    approve(id) { st.approved.add(id); }, deny(id) { st.denied.add(id); },
    pendingIds: () => [...st.pending.keys()],
    broadcast(obj) { const o = { seq: st.serverFrames.length + 1, ...obj }; if (obj.seq === undefined) st.serverFrames.push(o); for (const c of st.sockets) if (c.authed) c.send(o); },
    restartDaemon() { st.serverFrames.length = 0; st.snapshotNext = true; },
    revoke(id) { st.devices.delete(id); for (const c of st.sockets) if (c.id === id) { c.send({ t: "bye", reason: "revoked" }); c.sock.write(Buffer.from([0x88, 0x02, 0x11, 0x33])); c.sock.end(); } }, // close 4403
    dropSockets() { for (const c of st.sockets) c.sock.destroy(); },
    close() { for (const c of st.sockets) c.sock.destroy(); srv.close(); },
  };
}
