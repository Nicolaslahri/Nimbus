// Files the user chose for Nimbus to upload into pages. Bytes stay in this browser profile (IndexedDB); nothing is sent anywhere.
// Metadata is mirrored to the service worker via FILES_CHANGED so ops can list them; the worker reads bytes from the same DB.
export const DB_NAME = 'nimbus-files';
const STORE = 'files';

function open(idb = globalThis.indexedDB) {
  return new Promise((resolve, reject) => {
    const req = idb.open(DB_NAME, 1);
    req.onupgradeneeded = () => { req.result.createObjectStore(STORE, { keyPath: 'id' }); };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}
const wrap = (req) => new Promise((res, rej) => { req.onsuccess = () => res(req.result); req.onerror = () => rej(req.error); });
const meta = (r) => ({ id: r.id, name: r.name, size: r.size, type: r.type, added: r.added });

export async function listFiles(idb) {
  const db = await open(idb);
  const all = await wrap(db.transaction(STORE).objectStore(STORE).getAll());
  db.close();
  return all.map(meta).sort((a, b) => a.added - b.added);
}
export async function addFile(file, idb) {
  const id = 'f_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  const rec = { id, name: file.name, size: file.size, type: file.type || 'application/octet-stream', added: Date.now(), blob: file };
  const db = await open(idb);
  await wrap(db.transaction(STORE, 'readwrite').objectStore(STORE).put(rec));
  db.close();
  return meta(rec);
}
export async function removeFile(id, idb) {
  const db = await open(idb);
  await wrap(db.transaction(STORE, 'readwrite').objectStore(STORE).delete(id));
  db.close();
}
