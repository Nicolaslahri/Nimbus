/* Nimbus phone: share target, service worker half.
 *
 * Android Chrome lists the installed Nimbus app in the share sheet (manifest `share_target`, POST multipart to
 * /share-target). This script answers that POST on the phone: it reads the shared title, text, link and files, keeps
 * them in this phone's IndexedDB for at most 10 minutes, and sends the person to the app, which opens the "do X with
 * this" sheet (share.js). Nothing leaves the phone here; it is uploaded once, signed, when an action is picked.
 *
 * Load it from sw.js with importScripts("./share-sw.js") (sw.js lists extension scripts). With the shell's
 * NimbusSW.route it registers a route; without it, it adds its own fetch listener, so it also works alone.
 *
 * The same code runs in node for tests: planStash(entries) is pure.
 */
(function (root) {
  'use strict'

  var DB_NAME = 'nimbus-share'
  var STORE = 'stash'
  var TTL_MS = 10 * 60 * 1000
  var LIMITS = { files: 6, file: 12 * 1024 * 1024, total: 24 * 1024 * 1024, text: 20000, title: 200, url: 2048 }
  var TYPE_OK = /^(image\/(jpeg|png|webp|gif)|application\/pdf|text\/plain)$/
  var EXT_OK = /\.(jpe?g|png|webp|gif|pdf|txt)$/i
  var VAGUE = /^(|application\/octet-stream)$/

  function clean(s, n) {
    // control and bidi-override characters out, same as the PC does again on arrival
    return String(s == null ? '' : s).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f‪-‮⁦-⁩﻿]/g, '').trim().slice(0, n)
  }

  // entries: [[name, string | File], ...]  ->  what to keep, and what was left out and why
  function planStash(entries) {
    var out = { title: '', text: '', url: '', files: [], rejected: [] }
    var total = 0
    entries.forEach(function (e) {
      var name = e[0], v = e[1]
      if (typeof v === 'string') {
        if (name === 'title' && !out.title) out.title = clean(v, LIMITS.title)
        else if (name === 'text' && !out.text) out.text = clean(v, LIMITS.text)
        else if (name === 'url' && !out.url) out.url = clean(v, LIMITS.url)
        return
      }
      if (!v || typeof v.size !== 'number') return
      var fname = clean(v.name || 'file', 80) || 'file'
      var type = String(v.type || '').toLowerCase().split(';')[0]
      if (!v.size) return
      if (!(TYPE_OK.test(type) || (VAGUE.test(type) && EXT_OK.test(fname)))) { out.rejected.push({ name: fname, reason: 'type' }); return }
      if (out.files.length >= LIMITS.files) { out.rejected.push({ name: fname, reason: 'count' }); return }
      if (v.size > LIMITS.file || total + v.size > LIMITS.total) { out.rejected.push({ name: fname, reason: 'size' }); return }
      total += v.size
      out.files.push({ blob: v, name: fname, type: type, size: v.size })
    })
    return out
  }

  function empty(plan) { return !(plan.text || plan.url || plan.files.length) }

  // ---- IndexedDB (shared with share.js, same names)
  function openDb() {
    return new Promise(function (resolve, reject) {
      var rq = root.indexedDB.open(DB_NAME, 1)
      rq.onupgradeneeded = function () { rq.result.createObjectStore(STORE, { keyPath: 'id' }) }
      rq.onsuccess = function () { resolve(rq.result) }
      rq.onerror = function () { reject(rq.error) }
    })
  }
  function tx(db, mode, fn) {
    return new Promise(function (resolve, reject) {
      var t = db.transaction(STORE, mode), r = fn(t.objectStore(STORE))
      t.oncomplete = function () { resolve(r && r.result) }
      t.onerror = t.onabort = function () { reject(t.error) }
    })
  }
  function sweep(db, now) {
    return tx(db, 'readwrite', function (st) {
      var c = st.openCursor()
      c.onsuccess = function () {
        var cur = c.result
        if (!cur) return
        if (now - cur.value.created > TTL_MS) cur.delete()
        cur.continue()
      }
    })
  }
  function newId() {
    var b = new Uint8Array(12)
    root.crypto.getRandomValues(b)
    return Array.prototype.map.call(b, function (x) { return ('0' + x.toString(16)).slice(-2) }).join('')
  }

  function back(id) {
    var base = (root.registration && root.registration.scope) || root.location.origin + '/'
    return Response.redirect(new URL('./#/home?share=' + id, base).href, 303)
  }

  async function handle(request) {
    try {
      var fd = await request.formData()
      var plan = planStash(Array.from(fd.entries()))
      var db = await openDb()
      await sweep(db, Date.now())
      if (empty(plan) && !plan.rejected.length) return back('unavailable')
      var id = newId()
      plan.id = id
      plan.created = Date.now()
      await tx(db, 'readwrite', function (st) { return st.put(plan) })
      db.close()
      return back(id)
    } catch (e) {
      return back('unavailable')
    }
  }

  function isTarget(req, url) { return req.method === 'POST' && url.pathname === '/share-target' }

  if (typeof ServiceWorkerGlobalScope !== 'undefined' && root instanceof ServiceWorkerGlobalScope) {
    if (root.NimbusSW && typeof root.NimbusSW.route === 'function') {
      root.NimbusSW.route(isTarget, function (event) { return handle(event.request) })
    } else {
      root.addEventListener('fetch', function (event) {
        var url = new URL(event.request.url)
        if (url.origin === root.location.origin && isTarget(event.request, url)) event.respondWith(handle(event.request))
      })
    }
    root.addEventListener('activate', function (event) {
      event.waitUntil(openDb().then(function (db) { return sweep(db, Date.now()).then(function () { db.close() }) }).catch(function () {}))
    })
  }

  var api = { planStash: planStash, empty: empty, LIMITS: LIMITS, TTL_MS: TTL_MS, DB_NAME: DB_NAME, STORE: STORE }
  if (typeof module === 'object' && module.exports) module.exports = api
  else root.NimbusShareSW = api
})(typeof self !== 'undefined' ? self : this)
