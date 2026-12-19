// Nimbus phone: share to Nimbus ("do X with this").
//
// Where shares come from:
//   * Android: the installed app is in the share sheet. share-sw.js keeps what was shared in IndexedDB and opens
//     "./#/home?share=<id>"; this module opens the sheet for it.
//   * Anywhere (the only way on iPhone): the "Send something to Nimbus" row, which opens the same sheet with a
//     Paste button and a photo/file picker.
//   * iPhone Shortcut: a share-only token drops items in an inbox on the PC; the row shows "1 shared item waiting"
//     and the sheet then acts on them there (nothing is uploaded again).
//
// Picking an action uploads once, signed, as POST /api/share with a prompt (local items), or POST /api/share/<id>/do
// (items already waiting on the PC). Shared text, links and files are untrusted data: the PC wraps them so Nimbus
// reads them and does not obey them. This file only ever puts them in text nodes, never in HTML.
//
// Registers sheet "share" (props {id?} local stash, {waiting} items from the PC inbox, {} paste mode) and offers
// Nimbus.shareEntry() -> element, used by the quick tab. Needs quick.js (icons, signed requests, styles).

import { apiRequest, errorText, installIcons, ensureStyles } from "./quick.js";

export const LIMITS = { files: 6, file: 12 * 1024 * 1024, total: 24 * 1024 * 1024, text: 20000, title: 200, url: 2048 };
export const TTL_MS = 10 * 60 * 1000;
const DB_NAME = "nimbus-share";
const STORE = "stash";
const TYPE_OK = /^(image\/(jpeg|png|webp|gif)|application\/pdf|text\/plain)$/;
const EXT_OK = /\.(jpe?g|png|webp|gif|pdf|txt)$/i;
const VAGUE = /^(|application\/octet-stream)$/;
export const ACCEPT = "image/jpeg,image/png,image/webp,image/gif,application/pdf,text/plain";

// Same table as the PC's (phone/share.py). The PC's copy is fetched when online; this one works offline.
export const ACTIONS = {
  summarize: { label: "Summarize", icon: "notes", prompt: "Summarize this for me in a few short lines." },
  explain: { label: "Explain", icon: "info", prompt: "Explain what this is and what matters in it." },
  translate: { label: "Translate", icon: "language", prompt: "Translate this to English." },
  reply: { label: "Draft a reply", icon: "reply", prompt: "Draft a short, friendly reply to this. Do not send it." },
  note: { label: "Save as a note", icon: "note", prompt: "Save this as a note." },
  remind: { label: "Remind me later", icon: "bell", prompt: "Remind me about this this evening." },
  open: { label: "Open on my PC", icon: "open", prompt: "Open this link on my PC." },
  describe: { label: "What is this?", icon: "eye", prompt: "Tell me what is in this picture." },
  read: { label: "Read the text", icon: "text", prompt: "Read out the text that is in this picture." },
  save: { label: "Save to my PC", icon: "download", prompt: "Save this to my Downloads folder." },
  keypoints: { label: "Key points", icon: "list", prompt: "Pull out the key points and any dates or amounts." },
};
export const SUGGEST = {
  link: ["summarize", "open", "remind", "note"],
  text: ["summarize", "reply", "translate", "note"],
  image: ["describe", "read", "save", "note"],
  pdf: ["summarize", "keypoints", "save", "note"],
  file: ["summarize", "save", "note"],
};
const HUES = ["#89e5ff", "#c9b5ff", "#8fefcd", "#ffd293", "#ffb4ca", "#a2bdff"];

// ------------------------------------------------------------ pure helpers (unit tested in node) ---
export function cleanText(s, n) {
  return String(s == null ? "" : s).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f‪-‮⁦-⁩﻿]/g, "").trim().slice(0, n);
}

export function normalizeUrl(s) {
  const t = cleanText(s, LIMITS.url).replace(/^[<(["']+|[>)\]"'.,;]+$/g, "");
  if (!t || /\s/.test(t)) return "";
  try {
    const u = new URL(t);
    if ((u.protocol !== "http:" && u.protocol !== "https:") || !u.hostname) return "";
    u.hash = "";
    return u.href;
  } catch { return ""; }
}

export function findUrl(...parts) {
  for (const p of parts) {
    const s = String(p || "");
    const direct = normalizeUrl(s);
    if (direct) return direct;
    const m = /https?:\/\/[^\s<>"'`]+/i.exec(s);
    if (m) { const u = normalizeUrl(m[0]); if (u) return u; }
  }
  return "";
}

// What a paste is: a link on its own becomes the link; anything else is text.
export function splitPasted(raw) {
  const t = cleanText(raw, LIMITS.text);
  if (!t) return { url: "", text: "" };
  const u = normalizeUrl(t);
  if (u) return { url: u, text: "" };
  return { url: findUrl(t), text: t };
}

export function kindOfFile(f) {
  const t = String(f.type || "").toLowerCase().split(";")[0];
  if (t.startsWith("image/")) return "image";
  if (t === "application/pdf" || /\.pdf$/i.test(f.name || "")) return "pdf";
  if (/\.(jpe?g|png|webp|gif)$/i.test(f.name || "")) return "image";
  return "file";
}

export function kindsOf(rec) {
  const k = [];
  if (rec.url) k.push("link");
  if (rec.text) k.push("text");
  for (const f of rec.files || []) { const x = f.kind || kindOfFile(f); if (!k.includes(x)) k.push(x); }
  return k;
}

// Up to four action ids: the first kind's list first, then the others fill the gaps.
export function suggestFor(kinds, suggest = SUGGEST) {
  const out = [];
  for (const k of kinds.length ? kinds : ["text"]) for (const id of suggest[k] || []) if (!out.includes(id) && ACTIONS[id]) out.push(id);
  return out.slice(0, 4);
}

export function hostOf(url) { try { return new URL(url).host.replace(/^www\./, ""); } catch { return ""; } }
export function pathOf(url) {
  try { const u = new URL(url); const p = (u.pathname === "/" ? "" : u.pathname) + u.search; return p.length > 60 ? p.slice(0, 57) + "…" : p; } catch { return ""; }
}

export function humanSize(n) {
  if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
  return Math.max(1, Math.round(n / 1024)) + " KB";
}

// Can this file be added to what is already there? Returns "" or a plain reason. The PC checks the real bytes again.
export function checkFile(f, current) {
  const type = String(f.type || "").toLowerCase().split(";")[0];
  const name = String(f.name || "");
  if (!f.size) return "empty";
  if (!(TYPE_OK.test(type) || (VAGUE.test(type) && EXT_OK.test(name)))) return "type";
  if (current.length >= LIMITS.files) return "count";
  const total = current.reduce((s, x) => s + x.size, 0);
  if (f.size > LIMITS.file || total + f.size > LIMITS.total) return "size";
  return "";
}

export function rejectedNote(list) {
  if (!list || !list.length) return "";
  const n = list.length;
  const why = list.some((r) => r.reason === "type") ? "Pictures, PDFs and plain text work" : list.some((r) => r.reason === "count") ? "Up to " + LIMITS.files + " files at a time" : "Up to 12 MB each";
  return (n === 1 ? "1 file was left out. " : n + " files were left out. ") + why + ".";
}

export function isExpired(rec, now = Date.now()) { return !rec || now - (rec.created || 0) > TTL_MS; }

export function buildForm(rec, how) {
  const fd = new FormData();
  if (rec.title) fd.append("title", rec.title);
  if (rec.text) fd.append("text", rec.text);
  if (rec.url) fd.append("url", rec.url);
  if (how.action) fd.append("action", how.action);
  if (how.prompt) fd.append("prompt", how.prompt);
  for (const f of rec.files || []) fd.append("files", f.blob, f.name);
  return fd;
}

// The signed body has to be the exact bytes sent, so a FormData is turned into bytes plus its own Content-Type first.
export async function formToBlob(fd) {
  const res = new Response(fd);
  return { blob: await res.blob(), contentType: res.headers.get("content-type") };
}

// ------------------------------------------------------------ the phone-side stash (IndexedDB) ---
function openDb() {
  return new Promise((resolve, reject) => {
    const rq = indexedDB.open(DB_NAME, 1);
    rq.onupgradeneeded = () => rq.result.createObjectStore(STORE, { keyPath: "id" });
    rq.onsuccess = () => resolve(rq.result);
    rq.onerror = () => reject(rq.error);
  });
}
async function withStore(mode, fn) {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const t = db.transaction(STORE, mode);
      const r = fn(t.objectStore(STORE));
      t.oncomplete = () => resolve(r && r.result);
      t.onerror = t.onabort = () => reject(t.error);
    });
  } finally { db.close(); }
}
export const stashGet = (id) => withStore("readonly", (s) => s.get(id));
export const stashDel = (id) => withStore("readwrite", (s) => s.delete(id));
export const stashPut = (rec) => withStore("readwrite", (s) => s.put(rec));

// ------------------------------------------------------------ the sheet ---
function mountShare(el, props, Nimbus) {
  const { h, icon } = Nimbus.ui;
  const urls = [];
  let closed = false;
  // rec: what is being shared. remote = already waiting on the PC (items are descriptions, not files).
  const rec = { id: "", remote: false, title: "", text: "", url: "", files: [], rejected: [] };
  let suggest = SUGGEST;
  let actions = ACTIONS;
  let note = "";

  const root = h("div", { class: "sh" });
  const noteBox = h("div", { class: "sh-note", hidden: true });
  const itemsBox = h("div", { class: "sh-items" });
  const addRow = h("div", { class: "sh-add" });
  const pasteBox = h("div", { class: "sh-paste", hidden: true });
  const actsBox = h("div", { class: "sh-acts" });
  const status = h("div", { class: "sh-status", role: "status" });
  const say = h("input", { class: "input", type: "text", placeholder: "Or say what to do…", "aria-label": "What should Nimbus do with this?", enterkeyhint: "send", maxlength: "1000" });
  const sendBtn = h("button", { class: "btn primary sh-send", "aria-label": "Send", onclick: () => go({ prompt: say.value.trim() }) }, icon("send"));
  const sayRow = h("div", { class: "sh-say" }, say, sendBtn);
  const file = h("input", { type: "file", accept: ACCEPT, multiple: true, class: "sr-only", tabindex: "-1" });
  const fine = h("div", { class: "fine", text: "Shared items are read as information only, and Nimbus still asks before anything risky." });
  root.append(noteBox, itemsBox, addRow, pasteBox, actsBox, sayRow, status, fine, file);
  el.append(root);

  function setStatus(text, bad = false) { status.textContent = text || ""; status.classList.toggle("bad", !!bad); }
  function haveContent() { return !!(rec.url || rec.text || rec.files.length); }

  function viewItems() {
    const out = [];
    if (rec.url) out.push({ kind: "link", icon: "link", t1: rec.title || hostOf(rec.url), t2: hostOf(rec.url) + pathOf(rec.url), drop: () => { rec.url = ""; } });
    if (rec.text) out.push({ kind: "text", icon: "text", clamp: rec.text, t2: rec.text.length > 400 ? rec.text.length.toLocaleString() + " characters" : "", drop: () => { rec.text = ""; } });
    rec.files.forEach((f, i) => {
      const k = f.kind || kindOfFile(f);
      const it = { kind: k, icon: k === "image" ? "image" : "file", t1: f.name, t2: humanSize(f.size) + (f.w && f.h ? "  ·  " + f.w + " × " + f.h : ""), drop: () => { rec.files.splice(i, 1); } };
      if (k === "image" && f.blob) { const u = URL.createObjectURL(f.blob); urls.push(u); it.thumb = u; }
      out.push(it);
    });
    return out;
  }

  function paintItems() {
    urls.splice(0).forEach((u) => URL.revokeObjectURL(u));
    const items = viewItems();
    itemsBox.replaceChildren(...items.map((it) => h("div", { class: "sh-item " + it.kind },
      it.thumb ? h("img", { class: "sh-thumb", src: it.thumb, alt: "" }) : h("div", { class: "itile" }, icon(it.icon)),
      h("div", { class: "meta" }, it.clamp ? h("div", { class: "clamp", text: it.clamp }) : h("div", { class: "t1 ellipsis", text: it.t1 }), it.t2 ? h("div", { class: "t2 ellipsis", text: it.t2 }) : null),
      h("button", { class: "btn icon", "aria-label": "Remove", onclick: () => remove(it) }, icon("close")))));
    if (!items.length) itemsBox.replaceChildren(h("div", { class: "sh-empty", text: "Paste a link or some text, or add a photo." }));
    actsBox.hidden = sayRow.hidden = !items.length;
    paintActs();
    noteBox.hidden = !note;
    noteBox.replaceChildren(...(note ? [icon("info", "s18"), h("span", { text: note })] : []));
  }

  function paintActs() {
    const ids = suggestFor(kindsOf(rec.remote ? remoteKinds() : rec), suggest);
    actsBox.replaceChildren(...ids.map((id, i) => {
      const a = actions[id];
      const b = h("button", { class: "sh-act", onclick: () => go({ action: id }) }, icon(a.icon in Nimbus.ui.ICONS ? a.icon : "bolt", "s18"), h("span", { text: a.label }));
      b.style.setProperty("--accent", HUES[i % HUES.length]);
      b.style.setProperty("--i", String(i));
      return b;
    }));
  }
  function remoteKinds() { return { url: rec.url, text: rec.text, files: rec.files.map((f) => ({ kind: f.kind })) }; }

  async function remove(it) {
    if (rec.remote) {
      const r = await apiRequest(Nimbus, "DELETE", "/api/share/" + rec.id);
      if (!r.status || r.status >= 400) { setStatus(errorText(r), true); return; }
      Nimbus.toast("Removed");
      Nimbus.closeSheet("share");
      refreshWaiting(Nimbus);
      return;
    }
    it.drop();
    setStatus("");
    paintItems();
  }

  function addPasted(raw) {
    const p = splitPasted(raw);
    if (!p.url && !p.text) { setStatus("There was nothing to paste.", true); return false; }
    if (p.url && !rec.url) rec.url = p.url;
    if (p.text) rec.text = cleanText((rec.text ? rec.text + "\n\n" : "") + p.text, LIMITS.text);
    setStatus("");
    paintItems();
    return true;
  }

  function addFiles(list) {
    const left = [];
    for (const f of Array.from(list)) {
      const why = checkFile(f, rec.files);
      if (why) { left.push({ name: f.name, reason: why }); continue; }
      rec.files.push({ blob: f, name: cleanText(f.name, 80) || "file", type: f.type, size: f.size, kind: kindOfFile(f) });
    }
    note = rejectedNote(left);
    setStatus("");
    paintItems();
  }

  // buttons to add things (only for items that live on this phone)
  async function paste() {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        const t = await navigator.clipboard.readText();
        if (addPasted(t)) return;
        return;
      }
    } catch { /* blocked or dismissed: fall back to the box */ }
    showPasteBox();
  }
  function showPasteBox() {
    pasteBox.hidden = false;
    const ta = h("textarea", { class: "input", rows: "3", placeholder: "Paste here…", "aria-label": "Paste a link or text" });
    pasteBox.replaceChildren(ta, h("div", { class: "row" }, h("button", { class: "btn selected", onclick: () => { if (addPasted(ta.value)) { pasteBox.hidden = true; } } }, icon("check"), "Add")));
    setTimeout(() => ta.focus(), 50);
  }
  addRow.append(
    h("button", { class: "btn selected", onclick: paste }, icon("paste"), "Paste"),
    h("button", { class: "btn selected violet", onclick: () => file.click() }, icon("image"), "Photo or file"));
  file.addEventListener("change", () => { addFiles(file.files); file.value = ""; });
  say.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go({ prompt: say.value.trim() }); } });

  let sending = false;
  async function go(how) {
    if (sending) return;
    if (!how.action && !how.prompt) { setStatus("Say what to do, or pick one above.", true); say.focus(); return; }
    if (!haveContent() && !rec.remote) { setStatus("Add something to share first.", true); return; }
    sending = true;
    root.classList.add("sh-sending");
    setStatus("Sending…");
    let r;
    if (rec.remote) {
      r = await apiRequest(Nimbus, "POST", "/api/share/" + rec.id + "/do", { json: how.action ? { action: how.action } : { prompt: how.prompt } });
    } else {
      const { blob, contentType } = await formToBlob(buildForm(rec, how));
      r = await apiRequest(Nimbus, "POST", "/api/share", { blob, contentType });
    }
    sending = false;
    root.classList.remove("sh-sending");
    if (r.status === 200) {
      if (rec.id && !rec.remote) stashDel(rec.id).catch(() => {});
      Nimbus.toast("Sent to your PC");
      Nimbus.closeSheet("share");
      refreshWaiting(Nimbus);
      return;
    }
    setStatus(r.status === 0 ? "PC not reachable. Your share is kept for a few minutes. Try again when it is back." : errorText(r), true);
  }

  async function load() {
    paintItems();
    if (props && props.waiting) {
      const w = props.waiting;
      rec.remote = true; rec.id = w.id; rec.title = w.title || ""; rec.text = w.text || ""; rec.url = w.url || "";
      rec.files = (w.items || []).map((i) => ({ kind: i.kind, name: i.name, size: i.bytes, w: i.w, h: i.h }));
      addRow.hidden = true;
      paintItems();
    } else if (props && props.id && props.id !== "unavailable") {
      let s = null;
      try { s = await stashGet(props.id); } catch { /* no storage */ }
      if (closed) return;
      if (s && !isExpired(s)) {
        rec.id = s.id; rec.title = s.title || ""; rec.text = s.text || ""; rec.url = findUrl(s.url, s.text, s.title) || "";
        if (rec.url && rec.text === rec.url) rec.text = "";
        rec.files = (s.files || []).map((f) => ({ blob: f.blob, name: f.name, type: f.type, size: f.size, kind: kindOfFile(f) }));
        note = rejectedNote(s.rejected);
      } else {
        note = "That share expired. Share it again, or paste it here.";
      }
      paintItems();
    } else if (props && props.id === "unavailable") {
      note = "I could not get that share. Paste it here or add it as a photo or file instead.";
      paintItems();
    }
    // the PC's own wording and suggestions, when it can be reached
    apiRequest(Nimbus, "GET", "/api/share/actions").then((r) => {
      if (closed || r.status !== 200 || !r.data || !r.data.actions) return;
      actions = { ...ACTIONS, ...r.data.actions }; suggest = r.data.suggest || SUGGEST; paintActs();
    });
  }
  load();
  return { close() { closed = true; urls.splice(0).forEach((u) => URL.revokeObjectURL(u)); } };
}

// ------------------------------------------------------------ the entry row and the inbox ---
async function refreshWaiting(Nimbus) {
  const r = await apiRequest(Nimbus, "GET", "/api/share");
  if (r.status === 200 && r.data && Array.isArray(r.data.waiting)) {
    Nimbus.shareWaiting = r.data.waiting;
    Nimbus.emit("share-waiting", r.data.waiting);
  }
  return Nimbus.shareWaiting || [];
}

function entry(Nimbus) {
  const { h, icon } = Nimbus.ui;
  const sub = h("div", { class: "t2" });
  const title = h("div", { class: "t1" });
  const row = h("button", { class: "sh-item link sh-entry idle", onclick: () => open() },
    h("div", { class: "itile" }, icon("share")), h("div", { class: "meta" }, title, sub), icon("right", "s16"));
  function open() {
    const w = (Nimbus.shareWaiting || [])[0];
    Nimbus.openSheet("share", w ? { waiting: w } : {});
  }
  function paint(list) {
    const n = (list || Nimbus.shareWaiting || []).length;
    title.textContent = n ? (n === 1 ? "1 shared item waiting" : n + " shared items waiting") : "Send something to Nimbus";
    sub.textContent = n ? "Tap to choose what to do with it" : "Paste a link or text, or add a photo";
    row.classList.toggle("idle", n === 0);
  }
  paint();
  Nimbus.on("share-waiting", paint);
  return row;
}

// ------------------------------------------------------------ registration ---
export default function register(Nimbus) {
  installIcons(Nimbus);
  ensureStyles();
  Nimbus.registerSheet({ id: "share", title: "Do something with this", mount: mountShare });
  Nimbus.shareEntry = () => entry(Nimbus);

  // "./#/home?share=<id>" from the service worker: open the sheet once and clear the address.
  Nimbus.on("route", (r) => {
    const id = r && r.query && r.query.share;
    if (!id) return;
    try { Nimbus.router.go(r.tab, r.sub || "", {}, { replace: true }); } catch { /* router not ready */ }
    Nimbus.openSheet("share", { id });
  });

  // Items a Shortcut dropped on the PC: look when the link comes up, when the app is shown again, and when told.
  Nimbus.on("status", (s) => { if (s && s.state === "open") refreshWaiting(Nimbus); });
  Nimbus.on("share_waiting", () => refreshWaiting(Nimbus));
  document.addEventListener("visibilitychange", () => { if (!document.hidden && Nimbus.conn === "open") refreshWaiting(Nimbus); });
}
