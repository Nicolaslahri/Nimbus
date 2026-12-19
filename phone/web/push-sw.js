/* Nimbus phone: push handling for the service worker. Loaded by sw.js with
 *   importScripts("push-sw.js");
 * Classic script (no modules) so importScripts works on Android and iOS.
 *
 * Contract with the rest of the app:
 *  - The server sends a content-free JSON payload: {v, k, title, body, ts, id?, x?}
 *    k is "confirm" | "review" | "done" | "error"; id is the opaque confirm or
 *    review id; x=1 marks an extreme action. The task itself is never in a push.
 *  - A tap opens   ./#/home?card=<k>&id=<id>&from=push   (or focuses the open app
 *    and posts {type:"nimbus-push", ...} to it).
 *  - Android shows Approve / Cancel buttons on a normal confirm. An extreme action
 *    never gets Approve: the tap opens the app, where the fresh-signature confirm
 *    runs. iOS shows no buttons (maxActions is 0): tapping opens the card.
 *  - If sw.js defines  self.nimbusSwAnswer(id, ok) -> Promise<boolean>  (a signed
 *    POST made with the device key), the buttons answer without opening the app.
 *    Without it, or if it fails, the app opens with act=approve|cancel instead.
 */
(function () {
  "use strict";

  var ICON = "icons/icon-192.png";
  var BADGE = "icons/badge-72.png";
  var KINDS = { confirm: 1, review: 1, done: 1, error: 1 };
  var FALLBACK = { title: "Nimbus", body: "Tap to open Nimbus.", k: "done" };
  var QUIET_CLOSE_MS = 4000;

  function parsePayload(event) {
    var data = null;
    try {
      data = event.data ? event.data.json() : null;
    } catch (e) {
      data = null;
    }
    if (!data || typeof data !== "object") return Object.assign({}, FALLBACK);
    var k = KINDS[data.k] ? data.k : "done";
    return {
      k: k,
      title: typeof data.title === "string" && data.title ? data.title.slice(0, 80) : FALLBACK.title,
      body: typeof data.body === "string" ? data.body.slice(0, 160) : "",
      id: typeof data.id === "string" ? data.id.slice(0, 64) : "",
      x: data.x ? 1 : 0,
      ts: typeof data.ts === "number" ? data.ts : 0,
    };
  }

  function cardUrl(p, act) {
    var q = "card=" + encodeURIComponent(p.k) + "&id=" + encodeURIComponent(p.id || "") + "&from=push";
    if (act) q += "&act=" + act;
    return new URL("./#/home?" + q, self.registration.scope).href;
  }

  // Action buttons: only where the OS supports two, and never Approve for an extreme action.
  function actionsFor(p) {
    var max = typeof Notification !== "undefined" && Notification.maxActions ? Notification.maxActions : 0;
    if (p.k !== "confirm" || !p.id || max < 2 || p.x) return [];
    return [
      { action: "approve", title: "Approve" },
      { action: "cancel", title: "Cancel" },
    ];
  }

  function optionsFor(p, quiet) {
    var urgent = p.k === "confirm" || p.k === "review" || p.k === "error";
    var opts = {
      body: p.body,
      tag: "nimbus-" + p.k + (p.id ? "-" + p.id : ""),
      renotify: true,
      icon: ICON,
      badge: BADGE,
      timestamp: p.ts ? p.ts * 1000 : Date.now(),
      requireInteraction: urgent && p.k !== "error",
      silent: !!quiet,
      data: { k: p.k, id: p.id, x: p.x },
    };
    var actions = actionsFor(p);
    if (actions.length) opts.actions = actions;
    return opts;
  }

  function visibleClients() {
    return self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then(function (list) {
        return list.filter(function (c) { return c.visibilityState === "visible"; });
      })
      .catch(function () { return []; });
  }

  function onPush(event) {
    var p = parsePayload(event);
    event.waitUntil(
      visibleClients().then(function (seen) {
        // The app is open in front of the user: update it live and keep the
        // notification quiet. A notification is still shown because Safari and
        // Chrome both require one for every push; it closes itself shortly.
        seen.forEach(function (c) { c.postMessage({ type: "nimbus-push", k: p.k, id: p.id, x: p.x, live: true }); });
        var quiet = seen.length > 0;
        return self.registration.showNotification(p.title, optionsFor(p, quiet)).then(function () {
          if (!quiet) return null;
          return new Promise(function (resolve) { setTimeout(resolve, QUIET_CLOSE_MS); })
            .then(function () { return self.registration.getNotifications({ tag: optionsFor(p, true).tag }); })
            .then(function (open) { open.forEach(function (n) { n.close(); }); });
        });
      })
    );
  }

  function openApp(p, act) {
    var url = cardUrl(p, act);
    return self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        var c = list[i];
        if (c.url.indexOf(self.registration.scope) === 0 && "focus" in c) {
          c.postMessage({ type: "nimbus-push", k: p.k, id: p.id, x: p.x, act: act || "", open: true });
          return c.focus();
        }
      }
      return self.clients.openWindow ? self.clients.openWindow(url) : null;
    });
  }

  function onClick(event) {
    var n = event.notification;
    var d = n.data || {};
    var p = { k: d.k || "done", id: d.id || "", x: d.x ? 1 : 0 };
    var action = event.action || "";
    n.close();
    if ((action === "approve" || action === "cancel") && p.id && !p.x && typeof self.nimbusSwAnswer === "function") {
      event.waitUntil(
        Promise.resolve()
          .then(function () { return self.nimbusSwAnswer(p.id, action === "approve"); })
          .then(function (ok) { return ok ? null : openApp(p, action); })
          .catch(function () { return openApp(p, action); })
      );
      return;
    }
    // Approve on an extreme action cannot reach here (no button), but guard anyway:
    // it opens the app without an act so the user must confirm there.
    event.waitUntil(openApp(p, p.x ? "" : action));
  }

  // The browser rotated or dropped the subscription: resubscribe with the same
  // server key and let the app re-register it (signed) next time it opens.
  function onChange(event) {
    var old = event.oldSubscription;
    var key = old && old.options && old.options.applicationServerKey;
    if (!key) return;
    event.waitUntil(
      self.registration.pushManager
        .subscribe({ userVisibleOnly: true, applicationServerKey: key })
        .then(function (sub) {
          return self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
            list.forEach(function (c) { c.postMessage({ type: "nimbus-push-resub", subscription: sub.toJSON() }); });
            if (typeof self.nimbusSwResubscribe === "function") return self.nimbusSwResubscribe(sub.toJSON());
            return null;
          });
        })
        .catch(function () { return null; })
    );
  }

  self.addEventListener("push", onPush);
  self.addEventListener("notificationclick", onClick);
  self.addEventListener("pushsubscriptionchange", onChange);

  // Exposed for tests only.
  self.__nimbusPush = { parsePayload: parsePayload, actionsFor: actionsFor, cardUrl: cardUrl };
})();
