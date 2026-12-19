// Download ops: download, downloads_list, download_wait, download_cancel. The "downloads" permission is optional
// (declared in optional_permissions), so nothing here works until the user grants it once from the popup, which
// calls requestDownloadsPermission() inside its click handler (Chrome only allows the prompt from a user gesture).
import { makeError, isInt, arg, clip } from "./util.js";

const C = () => globalThis.chrome;
let api = null;
const fail = (code, message, hint, retryable) => makeError(api, code, message, hint, retryable);

// Extensions that run code when opened. Refused unless the user explicitly allowed it for this call.
const RISKY = /\.(exe|msi|bat|cmd|com|scr|ps1|psm1|vbs|vbe|js|jse|jar|apk|dmg|pkg|app|sh|run|bin|dll|lnk|reg|hta|cpl)$/i;

export function sanitizeFilename(name) {
  if (name == null || name === "") return undefined;
  const parts = String(name).split(/[\\/]+/).filter((p) => p && p !== "." && p !== "..");
  const clean = parts.map((p) => p.replace(/[<>:"|?*\u0000-\u001f]/g, "_").replace(/^\.+/, "").slice(0, 100)).filter(Boolean).slice(-3);
  return clean.length ? clean.join("/") : undefined;
}

export function checkDownloadUrl(url) {
  let u;
  try { u = new URL(String(url)); } catch (_) { return "not a valid address"; }
  if (u.protocol !== "https:" && u.protocol !== "http:") return "only http and https addresses can be downloaded";
  return null;
}

export async function hasDownloadsPermission() {
  try { return await C().permissions.contains({ permissions: ["downloads"] }); } catch (_) { return false; }
}

// Call from a click handler in the popup or options page.
export async function requestDownloadsPermission() {
  return C().permissions.request({ permissions: ["downloads"] });
}

async function needPermission() {
  if (await hasDownloadsPermission() && C().downloads) return;
  throw fail("needs_confirm", "downloads are not enabled yet", "ask the user to turn on Downloads in the Nimbus popup; Chrome will ask them once");
}

function row(d) {
  return { id: d.id, filename: d.filename ? d.filename.split(/[\\/]/).pop() : undefined, path: d.filename, url: clip(d.finalUrl || d.url || "", 200),
    state: d.state, bytes: d.fileSize > 0 ? d.fileSize : d.totalBytes > 0 ? d.totalBytes : undefined, received: d.bytesReceived,
    error: d.error, paused: d.paused || undefined, mime: d.mime || undefined, startTime: d.startTime, endTime: d.endTime };
}

function emit(name, data) { try { api && api.emit && api.emit(name, data); } catch (_) {} }

async function opDownload(args) {
  const url = arg(args, "url");
  const problem = checkDownloadUrl(url);
  if (problem) throw fail("bad_args", problem, "pass an http(s) link to the file");
  const filename = sanitizeFilename(arg(args, "filename"));
  const probe = filename || decodeURIComponent(new URL(url).pathname.split("/").pop() || "");
  if (RISKY.test(probe) && !arg(args, "allowRisky")) {
    throw fail("blocked_by_policy", "that file type can run code when opened", "ask the user first, then pass allowRisky:true");
  }
  await needPermission();
  let id;
  try { id = await C().downloads.download({ url, filename, saveAs: !!arg(args, "saveAs"), conflictAction: "uniquify" }); }
  catch (e) { throw fail("bad_args", "Chrome refused the download: " + clip(String((e && e.message) || e), 120), "check the link and file name"); }
  if (id === undefined) throw fail("internal", "the download did not start", "retry", true);
  if (arg(args, "wait", false)) return opDownloadWait({ id, ms: arg(args, "ms", 60000) });
  const [d] = await C().downloads.search({ id });
  return d ? row(d) : { id, state: "in_progress" };
}

async function opList(args) {
  await needPermission();
  const q = { orderBy: ["-startTime"], limit: Math.min(Math.max(Number(arg(args, "limit", 10)) || 10, 1), 50) };
  const state = arg(args, "state");
  if (state) q.state = state;
  const text = arg(args, "query");
  if (text) q.query = [String(text)];
  return { downloads: (await C().downloads.search(q)).map(row) };
}

// Waits for a download to finish or fail. Waiting is event driven and capped, so it never wedges the queue.
async function opDownloadWait(args) {
  const id = arg(args, "id");
  if (!isInt(id)) throw fail("bad_args", "id must be a download id", "call downloads_list for the ids");
  await needPermission();
  const ms = Math.min(Math.max(Number(arg(args, "ms", 30000)) || 30000, 0), 120000);
  const cur = async () => (await C().downloads.search({ id }))[0];
  const first = await cur();
  if (!first) throw fail("bad_args", "no download " + id, "call downloads_list for the ids");
  if (first.state !== "in_progress") return row(first);
  return new Promise((resolve) => {
    let done = false;
    const finish = async (timedOut) => {
      if (done) return; done = true;
      C().downloads.onChanged.removeListener(on); clearTimeout(t);
      const d = await cur();
      resolve({ ...(d ? row(d) : { id }), ...(timedOut ? { timedOut: true } : {}) });
    };
    const on = (delta) => { if (delta.id === id && delta.state && delta.state.current !== "in_progress") finish(false); };
    C().downloads.onChanged.addListener(on);
    const t = setTimeout(() => finish(true), ms);
  });
}

async function opCancel(args) {
  const id = arg(args, "id");
  if (!isInt(id)) throw fail("bad_args", "id must be a download id", "call downloads_list for the ids");
  await needPermission();
  await C().downloads.cancel(id);
  return { id, state: "interrupted" };
}

export function register(a) {
  api = a;
  a.registerOp("download", opDownload, { kind: "act", needsTab: false, frames: false });
  a.registerOp("downloads_list", opList, { kind: "read", needsTab: false, frames: false });
  a.registerOp("download_wait", opDownloadWait, { kind: "read", needsTab: false, frames: false });
  a.registerOp("download_cancel", opCancel, { kind: "act", needsTab: false, frames: false });
  // Tell the daemon when a download finishes, once the permission exists (also right after the user grants it).
  attachListener();
  try { if (C() && C().permissions && C().permissions.onAdded) C().permissions.onAdded.addListener(attachListener); } catch (_) {}
}

let attached = false;
function attachListener() {
  if (attached || !C() || !C().downloads || !C().downloads.onChanged) return;
  attached = true;
  C().downloads.onChanged.addListener((delta) => {
    if (delta.state && delta.state.current !== "in_progress") emit("download", { id: delta.id, state: delta.state.current });
  });
}
