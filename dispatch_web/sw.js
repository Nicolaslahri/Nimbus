// Only the page itself is cached, so it opens at once; the API is never cached.
const NAME = "nimbus-dispatch-1", FILES = ["/", "/app.js", "/style.css", "/icon.svg"];
self.addEventListener("install", e => e.waitUntil(caches.open(NAME).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== NAME).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.pathname.startsWith("/api/")) return;
  e.respondWith(fetch(e.request).then(r => { const c = r.clone(); caches.open(NAME).then(x => x.put(e.request, c)); return r; })
    .catch(() => caches.match(e.request)));
});
