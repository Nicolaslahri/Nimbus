// Profile storage: chrome.storage.local only (never sync), under one key. Read by the service worker and the
// options page (same origin, so the UI can import this module directly).
import { sanitizeProfile } from "./schema.js";

const KEY = "nimbus.profiles";
const DEFAULT_ID = "default";

function area() {
  const c = globalThis.chrome;
  if (!c || !c.storage || !c.storage.local) throw new Error("chrome.storage.local is not available");
  return c.storage.local;
}

async function readAll() {
  const got = await area().get(KEY);
  const v = got && got[KEY];
  if (v && typeof v === "object" && v.profiles) return v;
  return { active: DEFAULT_ID, profiles: {} };
}

export async function listProfiles() {
  const all = await readAll();
  return { active: all.active, ids: Object.keys(all.profiles) };
}

export async function getProfile(id) {
  const all = await readAll();
  const pid = id || all.active || DEFAULT_ID;
  return { id: pid, profile: all.profiles[pid] || {} };
}

export async function saveProfile(id, input) {
  const pid = String(id || DEFAULT_ID).slice(0, 40);
  const { profile, dropped } = sanitizeProfile(input);
  const all = await readAll();
  all.profiles[pid] = profile;
  if (!all.active || !all.profiles[all.active]) all.active = pid;
  await area().set({ [KEY]: all });
  return { id: pid, profile, dropped };
}

export async function setActiveProfile(id) {
  const all = await readAll();
  if (!all.profiles[id]) throw new Error("no such profile: " + id);
  all.active = id;
  await area().set({ [KEY]: all });
  return id;
}

export async function deleteProfile(id) {
  const all = await readAll();
  delete all.profiles[id];
  if (all.active === id) all.active = Object.keys(all.profiles)[0] || DEFAULT_ID;
  await area().set({ [KEY]: all });
}
