// Nimbus phone: service worker.
// Caches the app shell so the PWA opens with the PC unreachable. It never
// caches or touches /api/*, /pair*, /ws (those always go to the network).
//
// Extension points for other parts (loaded below with importScripts, each
// guarded so a missing file does not break the shell):
//   share-sw.js  (part 8)  NimbusSW.route(match, handler)   share target POST
//   push-sw.js   (part 9)  push / notificationclick listeners (or NimbusSW.on)
// API:
//   NimbusSW.route((request, url) => boolean, (event) => Response|Promise)
//       first matching route answers the fetch (any method).
//   NimbusSW.on(type, (event) => void)   type: push, notificationclick,
//       notificationclose, pushsubscriptionchange, message, sync.
//       Handlers call event.waitUntil() themselves.
//   NimbusSW.shell                 the precache list (read only)
const VERSION = "nimbus-pwa-v1";
const CACHE = VERSION;
const SHELL = [
  "./", "./index.html", "./app.js", "./router.js", "./ws.js", "./crypto.js",
  "./tokens.css", "./base.css", "./manifest.webmanifest",
  "./feed.js", "./status.js", "./chat.js", "./ptt.js", "./approvals.js", "./screen.js", "./quick.js", "./share.js", "./push.js",
  "./status.css", "./chat.css", "./ptt.css", "./approvals.css", "./screen.css", "./quick.css",
  "./share-sw.js", "./push-sw.js",
  "./icons/icon.svg", "./icons/icon-192.png", "./icons/icon-512.png", "./icons/icon-maskable-512.png", "./icons/apple-touch-icon.png",
];
const NETWORK_ONLY = [/^\/api\//, /^\/pair(\/|$)/, /^\/ws(\/|$)/];
const EXTENSION_SCRIPTS = ["./share-sw.js", "./push-sw.js"];

const hooks = { routes: [], handlers: {} };
self.NimbusSW = {
  version: VERSION,
  shell: SHELL,
  route(match, handler) { hooks.routes.push({ match, handler }); },
  on(type, fn) { (hooks.handlers[type] ||= []).push(fn); },
  _hooks: hooks,
};

// Both files must exist: importScripts of a missing file can fail the whole worker while it is first parsed
// (checked by tests/phone/test_pwa_shell.py). They run at first evaluation because push-sw.js adds its own
// push/notificationclick listeners, which the browser only accepts then.
for (const src of EXTENSION_SCRIPTS) {
  try { importScripts(src); } catch (e) { console.error("NimbusSW: could not load", src, e); }
}

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    // all-or-nothing for the shell: a half cached shell is worse than none
    await cache.addAll(SHELL.map((u) => new Request(u, { cache: "reload" })));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith("nimbus-pwa-") && k !== CACHE) await caches.delete(k);
    await self.clients.claim();
    const all = await self.clients.matchAll({ type: "window" });
    for (const c of all) c.postMessage({ t: "sw-activated", version: VERSION });
  })());
});

function networkOnly(url) {
  return NETWORK_ONLY.some((re) => re.test(url.pathname));
}

async function staleWhileRevalidate(request, event) {
  const cache = await caches.open(CACHE);
  const isNav = request.mode === "navigate";
  const key = isNav ? new Request("./index.html") : request;
  const hit = await cache.match(key, { ignoreSearch: true });
  const refresh = fetch(request).then((res) => {
    if (res && res.ok && res.type !== "opaque") cache.put(key, res.clone());
    return res;
  });
  if (hit) { event.waitUntil(refresh.catch(() => {})); return hit; }
  try { return await refresh; }
  catch (e) {
    if (isNav) { const shell = await cache.match("./index.html"); if (shell) return shell; }
    return new Response("Nimbus is offline", { status: 503, headers: { "Content-Type": "text/plain" } });
  }
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  for (const r of hooks.routes) {
    let hit = false;
    try { hit = r.match(req, url); } catch { hit = false; }
    if (hit) { event.respondWith(Promise.resolve().then(() => r.handler(event))); return; }
  }
  if (req.method === "POST" && url.pathname === "/share-target") {
    // part 8 normally answers this; without it, land on home instead of an error page
    event.respondWith(Response.redirect(new URL("./#/home", self.registration.scope).href, 303));
    return;
  }
  if (req.method !== "GET" || networkOnly(url)) return;
  event.respondWith(staleWhileRevalidate(req, event));
});

for (const type of ["push", "notificationclick", "notificationclose", "pushsubscriptionchange", "message", "sync"]) {
  self.addEventListener(type, (event) => {
    if (type === "message" && event.data && event.data.t === "skip-waiting") self.skipWaiting();
    for (const fn of hooks.handlers[type] || []) {
      try { fn(event); } catch (e) { console.error("NimbusSW", type, e); }
    }
  });
}
