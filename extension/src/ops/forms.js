// Form ops: form_describe (what is on the page, with labels), fill_form (profile based, user confirmed),
// profile_info (which profile keys exist, never their values) and files_list (the user's upload store, metadata).
// Hard rules: credentials, payment and id fields are never filled; nothing is submitted; every fill shows the user
// the exact values in a card only a real click can approve.
import { makeError, isInt, arg, clip, hostOf, isRestrictedUrl } from "./util.js";
import { buildPlan, classifyField } from "../profile/match.js";
import { getProfile, listProfiles } from "../profile/store.js";
import { PROFILE_KEYS } from "../profile/schema.js";
import { listFiles } from "../profile/files.js";
import { pageCollectFields, pageConfirmFill, pageCancelConfirm, pageApplyFill } from "../profile/page.js";

const C = () => globalThis.chrome;
let api = null;
const fail = (code, message, hint, retryable) => makeError(api, code, message, hint, retryable);
const pendingConfirm = new Set();   // tab ids showing a confirm card (Stop dismisses them)
const MAX_FIELDS = 80;

async function targetTab(args, ctx) {
  const explicit = arg(args, "tab");
  let tab;
  try {
    if (explicit !== undefined && explicit !== null) tab = await C().tabs.get(Number(explicit));
    else if (ctx && isInt(ctx.tabId)) tab = await C().tabs.get(ctx.tabId);
    else {
      const wid = arg(args, "windowId");
      [tab] = await C().tabs.query(isInt(wid) ? { active: true, windowId: wid } : { active: true, lastFocusedWindow: true });
    }
  } catch (_) { tab = null; }
  if (!tab) throw fail("no_tab", "no such tab", "call tabs to list them");
  if (isRestrictedUrl(tab.url)) throw fail("restricted_page", "forms on this page can not be read", "chrome:// and store pages are off limits");
  return tab;
}

// Runs pageCollectFields in every frame; returns flat descriptors with frame ids.
async function collect(tabId) {
  let results;
  try { results = await C().scripting.executeScript({ target: { tabId, allFrames: true }, func: pageCollectFields }); }
  catch (e) { throw fail("restricted_page", "the page does not allow reading: " + clip(String((e && e.message) || e), 100), "try another tab", false); }
  const out = [];
  for (const r of results || []) {
    for (const f of r.result || []) out.push({ ...f, frameId: r.frameId, key: r.frameId + ":" + f.ref });
  }
  return out;
}

async function opDescribe(args, ctx) {
  const tab = await targetTab(args, ctx);
  const fields = await collect(tab.id);
  const rows = fields.slice(0, MAX_FIELDS).map((f) => {
    const c = classifyField(f);
    return { ref: f.key, frame: f.frameId, label: f.label || f.placeholder || f.name || f.id || "", type: f.type, tag: f.tag, name: f.name || undefined,
      required: f.required || undefined, filled: f.filled || undefined, form: f.form || undefined, options: f.options,
      profileKey: c.key || undefined, sensitive: c.sensitive || undefined };
  });
  return { url: tab.url, title: clip(tab.title || "", 100), count: fields.length, fields: rows, truncated: fields.length > MAX_FIELDS };
}

async function opFill(args, ctx) {
  const tab = await targetTab(args, ctx);
  const { id: profileId, profile } = await getProfile(arg(args, "profile"));
  const explicit = arg(args, "values");   // optional {ref: value} chosen by the agent, still confirmed and still filtered
  if (!Object.keys(profile).length && !explicit) {
    throw fail("bad_args", "there is no saved profile to fill from", "ask the user to add their details in the Nimbus options page");
  }
  const fields = await collect(tab.id);
  if (!fields.length) return { filled: [], skipped: [], note: "no fillable fields on this page" };

  const { plan, skipped } = buildPlan(fields, profile, { only: arg(args, "only"), overwrite: !!arg(args, "overwrite") });
  const byRef = new Map(fields.map((f) => [f.key, f]));
  for (const p of plan) { p.ref = p.frameId + ":" + p.ref; }
  if (explicit && typeof explicit === "object") {
    for (const [ref, value] of Object.entries(explicit)) {
      const f = byRef.get(ref);
      if (!f) { skipped.push({ ref, label: ref, reason: "no such field" }); continue; }
      if (classifyField(f).sensitive) { skipped.push({ ref, label: f.label || f.name, reason: "credential or payment field" }); continue; }
      const text = clip(String(value), 200);
      const i = plan.findIndex((p) => p.ref === ref);
      const item = { ref, frameId: f.frameId, sig: f.sig, label: f.label || f.placeholder || f.name || "field", key: "custom", value: text, tag: f.tag };
      if (i >= 0) plan[i] = item; else plan.push(item);
    }
  }
  if (!plan.length) return { filled: [], skipped, note: "nothing in the profile matches the fields on this page" };

  // One confirmation for the whole plan, shown in the top frame. Values appear only here, never in the result.
  const host = hostOf(tab.url);
  const items = plan.map((p) => {
    const f = byRef.get(p.ref);
    const foreign = f && f.origin && tab.url && !tab.url.startsWith(f.origin);
    return { label: p.label + (foreign ? " (" + hostOf(f.origin) + ")" : ""), value: clip(p.value, 80) };
  });
  pendingConfirm.add(tab.id);
  let decision;
  try {
    const [r] = await C().scripting.executeScript({ target: { tabId: tab.id, frameIds: [0] }, func: pageConfirmFill, args: [items, host, 120000] });
    decision = r && r.result;
  } catch (e) {
    throw fail("restricted_page", "could not show the confirmation card on this page", "open a normal web page", false);
  } finally { pendingConfirm.delete(tab.id); }
  if (!decision || !decision.ok) return { filled: [], declined: true, skipped, note: "the user did not approve; do not retry unless they ask" };

  const now = await C().tabs.get(tab.id).catch(() => null);
  if (!now || hostOf(now.url) !== host) throw fail("stale_snapshot", "the page changed while waiting for approval", "describe the form again and retry", true);

  const byFrame = new Map();
  for (const p of plan) { (byFrame.get(p.frameId) || byFrame.set(p.frameId, []).get(p.frameId)).push({ ref: Number(String(p.ref).split(":")[1]), sig: p.sig, value: p.value, label: p.label, key: p.key }); }
  const filled = [], failed = [];
  for (const [frameId, list] of byFrame) {
    let res;
    try { [res] = await C().scripting.executeScript({ target: { tabId: tab.id, frameIds: [frameId] }, func: pageApplyFill, args: [list.map(({ ref, sig, value }) => ({ ref, sig, value }))] }); }
    catch (e) { for (const it of list) failed.push({ label: it.label, reason: "frame is gone" }); continue; }
    for (const r of (res && res.result) || []) {
      const it = list.find((x) => x.ref === r.ref) || {};
      if (r.ok) filled.push({ label: it.label, key: it.key }); else failed.push({ label: it.label, reason: r.reason });
    }
  }
  return { filled, failed, skipped, profile: profileId, submitted: false };
}

async function opProfileInfo() {
  const lp = await listProfiles();
  const { id, profile } = await getProfile();
  return { active: id, profiles: lp.ids, keys: Object.keys(profile), available: PROFILE_KEYS, note: "values are never returned" };
}

async function opFilesList() {
  const files = await listFiles();
  return { files: files.map((f) => ({ id: f.id, name: f.name, type: f.type, size: f.size })), note: "the user adds files in the Nimbus options page" };
}

export function register(a) {
  api = a;
  a.registerOp("form_describe", opDescribe, { kind: "read", needsTab: false, frames: true });
  a.registerOp("fill_form", opFill, { kind: "sensitive", needsTab: false, frames: true, timeout: 125000 });   // the card waits up to 120 s for the user
  a.registerOp("profile_info", opProfileInfo, { kind: "read", needsTab: false, frames: false });
  a.registerOp("files_list", opFilesList, { kind: "read", needsTab: false, frames: false });
  a.registerHook && a.registerHook("onStop", async () => {
    for (const id of [...pendingConfirm]) { try { await C().scripting.executeScript({ target: { tabId: id, frameIds: [0] }, func: pageCancelConfirm }); } catch (_) {} }
  });
}
