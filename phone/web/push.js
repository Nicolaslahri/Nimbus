// Nimbus phone: opt-in push notifications (client side).
//
// `api(method, path, body)` is supplied by the app and must return the parsed
// JSON of a signed request (it wraps crypto.js signedFetch). Nothing here talks
// to the network on its own, and nothing happens until the user taps the toggle,
// which is also the user gesture the browser needs for the permission prompt.
//
//   import { renderPushSettings, syncPush } from "./push.js";
//   renderPushSettings(hostElement, { api });   // the Settings card
//   syncPush(api);                              // on app start: heal a lost registration

const DISCLOSURE =
  "Phone push goes through your phone's push service: Google on Android, Apple on iPhone, Mozilla on Firefox. " +
  "The message is encrypted and says only that Nimbus needs you, never what the task is. " +
  "Turn it off and nothing is sent.";

export function urlBase64ToBytes(b64) {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

export function isIOS(nav = globalThis.navigator) {
  const ua = (nav && nav.userAgent) || "";
  return /iPhone|iPad|iPod/.test(ua) || (nav && nav.platform === "MacIntel" && nav.maxTouchPoints > 1);
}

export function isStandalone(win = globalThis) {
  try {
    return !!(win.navigator && win.navigator.standalone) || !!(win.matchMedia && win.matchMedia("(display-mode: standalone)").matches);
  } catch { return false; }
}

// -> {ok, reason, message}. reason: "" | "no-sw" | "no-push" | "ios-install" | "insecure"
export function pushSupport(win = globalThis) {
  const nav = win.navigator || {};
  if (win.isSecureContext === false) return { ok: false, reason: "insecure", message: "Push needs the secure (https) address of Nimbus." };
  if (isIOS(nav) && !isStandalone(win)) {
    return { ok: false, reason: "ios-install", message: "On iPhone, add Nimbus to your Home Screen first, then open it from there. Push only works in the installed app (iOS 16.4 or later)." };
  }
  if (!("serviceWorker" in nav)) return { ok: false, reason: "no-sw", message: "This browser has no service worker, so it cannot receive push." };
  if (!("PushManager" in win) || !("Notification" in win)) return { ok: false, reason: "no-push", message: "This browser does not support push notifications." };
  return { ok: true, reason: "", message: "" };
}

async function registration(win = globalThis) {
  return win.navigator.serviceWorker.ready;
}

export async function currentSubscription(win = globalThis) {
  if (!pushSupport(win).ok) return null;
  try { return await (await registration(win)).pushManager.getSubscription(); } catch { return null; }
}

// Ask permission (needs a user gesture), subscribe with the PC's VAPID key, register with the PC.
export async function enablePush(api, win = globalThis) {
  const sup = pushSupport(win);
  if (!sup.ok) return { ok: false, error: sup.message };
  const st = await api("GET", "/api/push/status");
  if (!st || !st.enabled) return { ok: false, error: "Push is off on the PC. Turn it on in Nimbus settings there first." };
  const perm = win.Notification.permission === "granted" ? "granted" : await win.Notification.requestPermission();
  if (perm !== "granted") return { ok: false, error: perm === "denied" ? "Notifications are blocked for Nimbus in your phone settings." : "Permission was not given." };
  const reg = await registration(win);
  let sub = await reg.pushManager.getSubscription();
  if (sub) {
    // A subscription made with another server key (PC reinstalled) cannot be reused.
    const have = sub.options && sub.options.applicationServerKey ? new Uint8Array(sub.options.applicationServerKey) : null;
    const want = urlBase64ToBytes(st.public_key);
    if (!have || have.length !== want.length || have.some((b, i) => b !== want[i])) { await sub.unsubscribe(); sub = null; }
  }
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToBytes(st.public_key) });
  const res = await api("POST", "/api/push/subscribe", { subscription: sub.toJSON() });
  if (!res || !res.ok) { await sub.unsubscribe().catch(() => {}); return { ok: false, error: (res && res.error) || "The PC did not accept the subscription." }; }
  return { ok: true };
}

export async function disablePush(api, win = globalThis) {
  const sub = await currentSubscription(win);
  try { await api("POST", "/api/push/unsubscribe", {}); } catch { /* PC unreachable: still drop the local one */ }
  if (sub) await sub.unsubscribe().catch(() => {});
  return { ok: true };
}

export async function testPush(api) {
  const res = await api("POST", "/api/push/test", {});
  return res && res.ok ? { ok: true } : { ok: false, error: (res && res.error) || "Test failed." };
}

// On app start: if the phone is subscribed but the PC lost it (or the browser rotated it), register again.
export async function syncPush(api, win = globalThis) {
  if (!pushSupport(win).ok || win.Notification.permission !== "granted") return false;
  const sub = await currentSubscription(win);
  if (!sub) return false;
  try {
    const st = await api("GET", "/api/push/status");
    if (st && st.enabled && !st.subscribed) {
      const res = await api("POST", "/api/push/subscribe", { subscription: sub.toJSON() });
      return !!(res && res.ok);
    }
  } catch { /* offline: try next launch */ }
  return false;
}

// The service worker tells open pages when the browser rotated the subscription.
export function watchResubscribe(api, win = globalThis) {
  if (!win.navigator || !win.navigator.serviceWorker) return () => {};
  const onMsg = (e) => {
    if (e.data && e.data.type === "nimbus-push-resub" && e.data.subscription) {
      api("POST", "/api/push/subscribe", { subscription: e.data.subscription }).catch(() => {});
    }
  };
  win.navigator.serviceWorker.addEventListener("message", onMsg);
  return () => win.navigator.serviceWorker.removeEventListener("message", onMsg);
}

// ---------------------------------------------------------------- Settings card

const BELL = "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 0 1-3.4 0";

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (v !== false && v != null) n.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids) if (kid) n.append(kid);
  return n;
}

function bellIcon() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "ico"); svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(ns, "path"); p.setAttribute("d", BELL); svg.append(p);
  return svg;
}

// Renders the "Notifications" card into `host`. Returns {refresh}.
export function renderPushSettings(host, { api, win = globalThis } = {}) {
  host.textContent = "";
  const card = el("section", { class: "card plain np-push", "aria-labelledby": "np-push-h" });
  const head = el("div", { class: "heading", id: "np-push-h" }, bellIcon(), el("span", { text: "Notifications" }));
  const toggle = el("button", { class: "toggle", role: "switch", "aria-checked": "false", "aria-labelledby": "np-push-t", type: "button" });
  const pref = el("div", { class: "pref" },
    el("div", { class: "grow" }, el("div", { class: "t", id: "np-push-t", text: "Tell me when Nimbus needs me" }),
      el("div", { class: "d", text: "A question to approve, a countdown, a finished task or an error." })),
    toggle);
  const note = el("p", { class: "fine np-note", text: DISCLOSURE });
  const status = el("p", { class: "cap np-status", role: "status", "aria-live": "polite" });
  const test = el("button", { class: "btn selected", type: "button", hidden: true }, el("span", { text: "Send a test" }));
  card.append(head, pref, note, status, test);
  host.append(card);

  const setOn = (on) => toggle.setAttribute("aria-checked", on ? "true" : "false");
  const say = (msg, bad = false) => { status.textContent = msg || ""; status.style.color = bad ? "var(--danger)" : ""; };

  async function refresh() {
    const sup = pushSupport(win);
    if (!sup.ok) { setOn(false); toggle.disabled = true; test.hidden = true; say(sup.message, sup.reason !== "ios-install"); return; }
    toggle.disabled = false;
    const sub = await currentSubscription(win);
    let on = false;
    try { const st = await api("GET", "/api/push/status"); on = !!(sub && st && st.subscribed); } catch { on = !!sub; }
    setOn(on); test.hidden = !on;
    if (win.Notification.permission === "denied") say("Notifications are blocked for Nimbus in your phone settings.", true);
    else say(on ? "On for this phone." : "");
  }

  toggle.addEventListener("click", async () => {
    if (toggle.disabled) return;
    toggle.disabled = true;
    const wasOn = toggle.getAttribute("aria-checked") === "true";
    try {
      const r = wasOn ? await disablePush(api, win) : await enablePush(api, win);
      if (!r.ok) say(r.error, true);
    } catch (e) { say("Something went wrong. Try again.", true); }
    toggle.disabled = false;
    if (!status.textContent || status.style.color === "") await refresh();
    else { setOn(false); test.hidden = true; }
  });
  test.addEventListener("click", async () => {
    test.disabled = true; say("Sending...");
    const r = await testPush(api).catch(() => ({ ok: false, error: "Test failed." }));
    say(r.ok ? "Sent. It should arrive in a few seconds." : r.error, !r.ok);
    test.disabled = false;
  });

  refresh();
  return { refresh };
}
