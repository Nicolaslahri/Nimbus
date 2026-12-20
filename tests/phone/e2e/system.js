// Wires the real PWA pieces to one signed socket, the way the shell's modules will. Test hooks live on window.sys.
import * as C from "/crypto.js";
import { NimbusSocket } from "/ws.js";

const NP = window.NimbusPhone;
const S = (window.sys = { C, socket: null, identity: null, frames: [], status: "idle", pairState: "idle", pairError: "" });
document.body.dataset.view = "chat";

const send = (f) => !!(S.socket && S.socket.send(f.t, f));
const chat = (S.chat = NP.chat.mount(document.getElementById("chat"), {
  transport: { send, reconnect: () => S.socket && S.socket.nudge() },
}));
const talk = (S.ptt = window.NimbusPTT.create({ root: document.getElementById("talk"), send }));
const sv = (S.sv = window.NimbusScreen.create({ root: document.getElementById("screen"), send }));
const apv = (S.apv = window.NimbusApprovals.create({
  root: document.getElementById("apv-host"),
  send,
  sign: ({ id, ok }) => C.signConfirm(S.identity, id, ok),
}));

const APV = new Set(["confirm", "confirm_done", "confirm_ack", "review", "review_end", "review_ack", "pending_sync", "hello"]);

function route(type, f) {
  S.frames.push(f);
  if (S.frames.length > 500) S.frames.shift();
  chat.onFrame(f);
  if (APV.has(type)) apv.handle(f);
  if (type.startsWith("audio_")) talk.handleFrame(f);
  if (type.startsWith("screen_")) sv.handle(f);
}

async function start(identity) {
  S.identity = identity;
  S.socket = new NimbusSocket({ identity, base: location.origin, backoffMin: 200, backoffMax: 800, pingMs: 1500, deadMs: 6000 });
  S.socket.on("*", (type, f) => { if (!["status", "outbox", "security", "revoked"].includes(type)) route(type, f); });
  S.socket.on("status", (s) => {
    S.status = s.state;
    document.documentElement.dataset.conn = s.state;
    chat.onConnection(s.state === "open" ? "open" : s.state === "offline" || s.state === "stopped" ? "closed" : "connecting");
  });
  S.socket.on("revoked", async () => { await C.clearIdentity(); S.revoked = true; document.documentElement.dataset.conn = "revoked"; });
  S.socket.on("security", (s) => { S.security = s.reason; });
  await S.socket.start();
}

S.pair = async (linkText, name = "Pixel 8") => {
  const link = C.parsePairLink(linkText, location.origin);
  if (!link.ok) { S.pairState = "bad-link"; S.pairError = link.error; return link; }
  S.pairState = "contacting";
  const res = await C.pairDevice({
    base: link.origin, link, name, pollMs: 150,
    onPending: ({ fingerprint }) => { S.pairState = "pending"; S.fingerprint = fingerprint; },
  });
  if (!res.ok) { S.pairState = "failed"; S.pairError = res.code; return res; }
  await C.saveIdentity(res.identity);
  S.pairState = "paired";
  await start(res.identity);
  return { ok: true, id: res.identity.id };
};

S.view = (v) => { document.body.dataset.view = v; };
S.startFromStore = async () => { const idn = await C.loadIdentity(); if (idn) { await start(idn); return true; } return false; };

// A signed multipart upload, the way the share sheet will do it (a Blob, so the signed bytes are the sent bytes).
S.share = async (fields, files = []) => {
  const b = "----nimbus" + Math.random().toString(16).slice(2);
  const parts = [];
  const enc = new TextEncoder();
  for (const [k, v] of Object.entries(fields)) parts.push(enc.encode(`--${b}\r\nContent-Disposition: form-data; name="${k}"\r\n\r\n${v}\r\n`));
  for (const f of files) {
    parts.push(enc.encode(`--${b}\r\nContent-Disposition: form-data; name="files"; filename="${f.name}"\r\nContent-Type: ${f.type}\r\n\r\n`));
    parts.push(new Uint8Array(f.bytes));
    parts.push(enc.encode("\r\n"));
  }
  parts.push(enc.encode(`--${b}--\r\n`));
  const body = new Blob(parts);
  const r = await C.signedFetch(S.identity, "/api/share", { method: "POST", body, headers: { "Content-Type": "multipart/form-data; boundary=" + b } }, undefined, location.origin);
  return { status: r.status, body: await r.json() };
};
S.api = async (method, path, body) => {
  const r = await C.signedFetch(S.identity, path, { method, body: body == null ? undefined : JSON.stringify(body) }, undefined, location.origin);
  let j = null; try { j = await r.json(); } catch {}
  return { status: r.status, body: j };
};
S.ready = true;
