// User-chosen file store for uploads. The user picks files in the options page (a real file chooser); Nimbus can
// only attach files from this store, never read arbitrary paths. Blobs live in IndexedDB (extension origin).
// The agent only ever sees metadata (id, name, size, type), never contents, until a page upload consumes it.

export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 100 * 1024 * 1024;
export const MAX_FILES = 50;

const DB = "nimbus-files", STORE = "files";

function idb() {
  return globalThis.indexedDB;
}

function open() {
  return new Promise((resolve, reject) => {
    const req = idb().open(DB, 1);
    req.onupgradeneeded = () => { req.result.createObjectStore(STORE, { keyPath: "id" }); };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("could not open file store"));
  });
}

function tx(db, mode, fn) {
  return new Promise((resolve, reject) => {
    const t = db.transaction(STORE, mode);
    const store = t.objectStore(STORE);
    let out;
    Promise.resolve(fn(store)).then(v => { out = v; }, reject);
    t.oncomplete = () => resolve(out);
    t.onerror = () => reject(t.error);
    t.onabort = () => reject(t.error || new Error("aborted"));
  });
}

const wrap = (r) => new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });

function safeName(name) {
  return String(name || "file").replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").replace(/^\.+/, "").slice(0, 120) || "file";
}

function meta(r) {
  return { id: r.id, name: r.name, type: r.type, size: r.size, added: r.added };
}

export async function listFiles() {
  const db = await open();
  try {
    const all = await tx(db, "readonly", (s) => wrap(s.getAll()));
    return all.map(meta).sort((a, b) => b.added - a.added);
  } finally { db.close(); }
}

// blob: Blob/File picked by the user. Returns metadata.
export async function putFile(blob, name) {
  if (!blob || typeof blob.size !== "number") throw new Error("not a file");
  if (blob.size > MAX_FILE_BYTES) throw new Error("file is over " + (MAX_FILE_BYTES >> 20) + " MB");
  const existing = await listFiles();
  if (existing.length >= MAX_FILES) throw new Error("file store is full (" + MAX_FILES + " files)");
  const total = existing.reduce((a, f) => a + f.size, 0);
  if (total + blob.size > MAX_TOTAL_BYTES) throw new Error("file store would pass " + (MAX_TOTAL_BYTES >> 20) + " MB");
  const id = (globalThis.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2);
  const rec = { id, name: safeName(name || blob.name), type: blob.type || "application/octet-stream", size: blob.size, added: Date.now(), blob };
  const db = await open();
  try { await tx(db, "readwrite", (s) => wrap(s.put(rec))); } finally { db.close(); }
  return meta(rec);
}

export async function getFile(id) {
  const db = await open();
  try {
    const r = await tx(db, "readonly", (s) => wrap(s.get(id)));
    return r || null;   // { id, name, type, size, blob }
  } finally { db.close(); }
}

export async function removeFile(id) {
  const db = await open();
  try { await tx(db, "readwrite", (s) => wrap(s.delete(id))); } finally { db.close(); }
}

// For a page upload: serialisable payload (base64) so it can be handed to a content script, which rebuilds a File
// and sets it on the input. Kept small by MAX_FILE_BYTES.
export async function readFilePayload(id) {
  const r = await getFile(id);
  if (!r) return null;
  const buf = new Uint8Array(await r.blob.arrayBuffer());
  let bin = "";
  for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  return { id: r.id, name: r.name, type: r.type, size: r.size, base64: btoa(bin) };
}
