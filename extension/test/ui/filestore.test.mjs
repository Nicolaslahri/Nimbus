import test from 'node:test';
import assert from 'node:assert/strict';
import { addFile, listFiles, removeFile } from '../../src/ui/filestore.js';

// Minimal in-memory IndexedDB double covering only what filestore uses.
function fakeIDB() {
  const data = new Map();
  const req = (fn) => { const r = {}; queueMicrotask(() => { try { r.result = fn(); r.onsuccess && r.onsuccess(); } catch (e) { r.error = e; r.onerror && r.onerror(); } }); return r; };
  const db = { close() {}, createObjectStore() {}, transaction: () => ({ objectStore: () => ({
    getAll: () => req(() => [...data.values()]), put: (v) => req(() => { data.set(v.id, v); }), delete: (k) => req(() => { data.delete(k); }) }) }) };
  return { open() { const r = { result: db }; queueMicrotask(() => { r.onupgradeneeded && r.onupgradeneeded(); r.onsuccess && r.onsuccess(); }); return r; } };
}
test('add, list, remove', async () => {
  const idb = fakeIDB();
  const a = await addFile({ name: 'cv.pdf', size: 10, type: 'application/pdf' }, idb);
  await addFile({ name: 'b.png', size: 5, type: '' }, idb);
  let l = await listFiles(idb);
  assert.deepEqual(l.map((f) => f.name), ['cv.pdf', 'b.png']);
  assert.equal(l[1].type, 'application/octet-stream');
  assert.ok(!('blob' in l[0]));
  await removeFile(a.id, idb);
  l = await listFiles(idb);
  assert.deepEqual(l.map((f) => f.name), ['b.png']);
});
