/* Nimbus phone: screen view (view only, opt-in per session).
 *
 *   const sv = NimbusScreen.create({ root, send });
 *   socket.onFrame = f => { if (/^screen_/.test(f.t)) sv.handle(f); };
 *   socket.onClose = () => sv.connectionLost();
 *
 * The card in `root` asks the PC for a session ("screen_start"). The PC owner approves on the PC and a light shows on
 * the bar the whole time. Frames arrive as screen_frame {n, w, h, b64} (JPEG), are shown in a full-screen viewer with
 * pinch-zoom, pan and double-tap, and acknowledged with screen_ack {n}. Stop sends screen_stop. There is no input
 * back to the PC. send(frame) must return false when the socket is not open.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.NimbusScreen = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const MIN_SCALE = 1, MAX_SCALE = 6, DOUBLE_TAP_SCALE = 2.5, DOUBLE_TAP_MS = 300, TAP_SLOP = 10;
  const KEEPALIVE_MS = 5000;     // server stops a session whose viewer goes quiet
  const PENDING_MS = 60000;

  // ---- pure geometry (unit-tested in node) -------------------------------------------------------------------

  // Size of the picture when it fits inside the stage at scale 1.
  function fitSize(vw, vh, w, h) {
    if (!(vw > 0 && vh > 0 && w > 0 && h > 0)) return { w: 0, h: 0 };
    const k = Math.min(vw / w, vh / h);
    return { w: w * k, h: h * k };
  }

  // Keep the picture inside the stage: centred when smaller than the stage, never panned past an edge when larger.
  function clampView(v, vw, vh, fw, fh) {
    const s = Math.min(MAX_SCALE, Math.max(MIN_SCALE, v.s || 1));
    const cw = fw * s, ch = fh * s;
    const ax = (a, c, f) => (c <= a ? (a - c) / 2 : Math.min(0, Math.max(a - c, f)));
    return { s: s, x: ax(vw, cw, v.x || 0), y: ax(vh, ch, v.y || 0) };
  }

  // Zoom by `factor` keeping the point (cx, cy), in stage pixels, fixed under the fingers.
  function zoomAt(v, factor, cx, cy, vw, vh, fw, fh) {
    const s = Math.min(MAX_SCALE, Math.max(MIN_SCALE, v.s * factor));
    const k = s / v.s;
    return clampView({ s: s, x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k }, vw, vh, fw, fh);
  }

  function fmtClock(sec) {
    sec = Math.max(0, Math.round(sec));
    return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
  }

  const WHY = {
    user: "You stopped screen view.",
    pc: "Screen view was stopped on your PC.",
    idle: "Stopped because this phone went quiet.",
    locked: "Stopped because your PC locked.",
    disconnect: "Stopped because the connection dropped.",
    max_duration: "Stopped at the time limit.",
    killed: "Screen view was switched off on your PC.",
    disabled: "Screen view is off. Turn it on in Settings on your PC.",
    error: "Your PC could not capture its screen.",
    indicator: "Stopped because your PC could not show its light.",
    no_capture: "Your PC has no screen capture tool installed.",
    no_indicator: "Your PC could not show its light, so nothing was started.",
    busy: "Another phone is already viewing.",
    cooldown: "Try again in a moment.",
    rate: "Too many requests. Try again in a moment.",
    denied: "Your PC said no.",
    timeout: "Nobody approved on your PC in time.",
    offline: "Your PC is not reachable.",
    shutdown: "Nimbus on your PC is closing.",
  };
  const why = (r) => WHY[r] || "Screen view ended.";

  const ICONS = {
    monitor: '<path fill-rule="evenodd" d="M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-6v2h2a1 1 0 1 1 0 2H8a1 1 0 1 1 0-2h2v-2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm0 2v9h16V6H4Z"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2.5"/>',
    fit: '<path d="M4 9V5a1 1 0 0 1 1-1h4v2H6v3H4Zm16 0V5a1 1 0 0 0-1-1h-4v2h3v3h2ZM4 15v4a1 1 0 0 0 1 1h4v-2H6v-3H4Zm16 0v4a1 1 0 0 1-1 1h-4v-2h3v-3h2Z"/>',
    eye: '<path fill-rule="evenodd" d="M12 5c5 0 8.6 4.2 9.8 6.3a1.5 1.5 0 0 1 0 1.4C20.6 14.8 17 19 12 19S3.4 14.8 2.2 12.7a1.5 1.5 0 0 1 0-1.4C3.4 9.2 7 5 12 5Zm0 3.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Z"/>',
    close: '<path d="M18.3 5.7a1 1 0 0 0-1.4 0L12 10.6 7.1 5.7a1 1 0 0 0-1.4 1.4L10.6 12l-4.9 4.9a1 1 0 1 0 1.4 1.4L12 13.4l4.9 4.9a1 1 0 0 0 1.4-1.4L13.4 12l4.9-4.9a1 1 0 0 0 0-1.4Z"/>',
    info: '<path fill-rule="evenodd" d="M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm-1 7h2v7h-2v-7Zm1-3.2a1.2 1.2 0 1 1 0 2.4 1.2 1.2 0 0 1 0-2.4Z"/>',
  };
  const svg = (k, size) =>
    '<svg class="ico" viewBox="0 0 24 24" width="' + (size || 22) + '" height="' + (size || 22) + '" aria-hidden="true" fill="currentColor" stroke="none">' + ICONS[k] + "</svg>";

  function create(opts) {
    const env = opts.env || self;
    const doc = opts.document || env.document;
    const send = opts.send;
    const now = opts.now || (() => Date.now());
    const setT = opts.setTimeout || env.setTimeout.bind(env);
    const clearT = opts.clearTimeout || env.clearTimeout.bind(env);
    const reduce = !!(env.matchMedia && env.matchMedia("(prefers-reduced-motion: reduce)").matches);

    // ---- in-flow card (idle / pending / ended)
    const card = doc.createElement("section");
    card.className = "sv card";
    card.setAttribute("aria-label", "Screen view");
    opts.root.appendChild(card);

    // ---- full-screen viewer
    const live = doc.createElement("div");
    live.className = "sv-live";
    live.hidden = true;
    live.setAttribute("role", "dialog");
    live.setAttribute("aria-label", "PC screen, view only");
    live.innerHTML =
      '<div class="sv-head"><span class="sv-dot" aria-hidden="true"></span>' +
      '<div class="sv-title"><div class="sv-line">Viewing your PC</div><div class="sv-sub num" aria-live="off"></div></div>' +
      '<button type="button" class="btn icon sv-fit" aria-label="Fit to screen">' + svg("fit") + "</button></div>" +
      '<div class="sv-stage" tabindex="0"><div class="sv-pan"><img class="sv-img" alt="Your PC screen" draggable="false"></div>' +
      '<div class="sv-wait">Waiting for the first picture…</div></div>' +
      '<div class="sv-foot"><div class="sv-note">' + svg("eye", 16) +
      "<span>View only. Your PC shows a light while this is on.</span></div>" +
      '<button type="button" class="btn primary danger block sv-stop">' + svg("stop", 18) + "<span>Stop</span></button></div>";
    doc.body.appendChild(live);

    const $ = (s) => live.querySelector(s);
    const stage = $(".sv-stage"), pan = $(".sv-pan"), img = $(".sv-img"), wait = $(".sv-wait");
    const sub = $(".sv-sub"), stopBtn = $(".sv-stop"), fitBtn = $(".sv-fit");

    let state = "idle", reason = "", pendingTimer = 0, tickTimer = 0, keepTimer = 0, pendingUntil = 0;
    let startedAt = 0, maxS = 0, fps = 1, frames = 0, nat = { w: 0, h: 0 }, lastN = 0, decoding = false, queued = null;
    let view = { s: 1, x: 0, y: 0 }, wake = null, id = 0;

    // ---- card
    function drawCard(extra) {
      card.dataset.state = state;
      card.classList.toggle("warn", state === "ended" && !!reason && reason !== "user" && reason !== "pc");
      let html;
      if (state === "pending") {
        html =
          '<div class="heading">' + svg("monitor", 18) + "<span>Screen view</span></div>" +
          '<h3 class="sv-h">Approve on your PC</h3>' +
          '<p class="sv-p">A card is waiting on your PC bar. Nothing is shown until you approve it there.</p>' +
          '<div class="sv-bar" aria-hidden="true"><i></i></div>' +
          '<div class="sv-row"><span class="sv-count num cap"></span>' +
          '<button type="button" class="btn selected sv-cancel">Cancel</button></div>';
      } else if (state === "ended") {
        html =
          '<div class="heading">' + svg("monitor", 18) + "<span>Screen view</span></div>" +
          '<h3 class="sv-h">' + (reason === "user" || reason === "pc" ? "Screen view stopped" : "Screen view isn’t running") + "</h3>" +
          '<p class="sv-p">' + esc(why(reason)) + "</p>" +
          '<div class="sv-row"><span></span><button type="button" class="btn primary sv-ask">Ask again</button></div>';
      } else {
        html =
          '<div class="heading">' + svg("monitor", 18) + "<span>Screen view</span></div>" +
          '<h3 class="sv-h">See your PC screen</h3>' +
          '<p class="sv-p">View only. Your PC asks you first, shows a light on the bar the whole time, and stops on its own after a while.</p>' +
          '<div class="sv-row"><span></span><button type="button" class="btn primary sv-ask">Ask to view</button></div>';
      }
      card.innerHTML = html;
      const ask = card.querySelector(".sv-ask"), cancel = card.querySelector(".sv-cancel");
      if (ask) ask.addEventListener("click", request);
      if (cancel) cancel.addEventListener("click", cancelRequest);
      if (state === "pending") tickPending();
    }
    function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

    function tickPending() {
      clearT(pendingTimer);
      if (state !== "pending") return;
      const left = Math.max(0, pendingUntil - now());
      const bar = card.querySelector(".sv-bar i"), cnt = card.querySelector(".sv-count");
      if (bar) bar.style.width = Math.max(0, Math.min(100, (left / PENDING_MS) * 100)) + "%";
      if (cnt) cnt.textContent = "Auto-cancel in " + Math.ceil(left / 1000) + "s";
      pendingTimer = setT(tickPending, 500);
    }

    // ---- viewer
    function stageSize() { return { w: stage.clientWidth, h: stage.clientHeight }; }
    function fit() { const v = stageSize(); return fitSize(v.w, v.h, nat.w, nat.h); }
    function applyView() {
      const v = stageSize(), f = fit();
      view = clampView(view, v.w, v.h, f.w, f.h);
      img.style.width = f.w + "px";
      img.style.height = f.h + "px";
      pan.style.transform = "translate(" + view.x + "px," + view.y + "px) scale(" + view.s + ")";
      fitBtn.classList.toggle("on", view.s > 1.001);
    }
    function resetView() { view = { s: 1, x: 0, y: 0 }; applyView(); }

    function drawSub() {
      const el = (now() - startedAt) / 1000, left = maxS ? Math.max(0, maxS - el) : 0;
      sub.textContent = fmtClock(el) + "  ·  " + fps + " fps" + (maxS ? "  ·  " + fmtClock(left) + " left" : "");
      sub.classList.toggle("short", !!maxS && left < 60);
    }
    function tickLive() {
      clearT(tickTimer);
      if (state !== "live") return;
      drawSub();
      tickTimer = setT(tickLive, 1000);
    }
    function keepalive() {
      clearT(keepTimer);
      if (state !== "live") return;
      if (!doc.hidden) send({ t: "screen_ack", n: lastN });
      keepTimer = setT(keepalive, KEEPALIVE_MS);
    }

    function showFrame(m) {
      if (decoding) { queued = m; return; }   // newest wins, the older one is dropped
      decoding = true;
      const w = m.w | 0, h = m.h | 0;
      img.onload = img.onerror = () => {
        decoding = false;
        if (state === "live") {
          nat = { w: w, h: h };
          if (!frames) { wait.hidden = true; }
          frames++;
          lastN = m.n;
          applyView();
          send({ t: "screen_ack", n: m.n });
        }
        if (queued) { const q = queued; queued = null; showFrame(q); }
      };
      img.src = "data:image/jpeg;base64," + m.b64;
    }

    // ---- pointer gestures: one finger pans, two fingers pinch, double tap zooms, wheel zooms
    const ptrs = new Map();
    let pinch = null, lastTap = { t: 0, x: 0, y: 0 }, downAt = null;
    const local = (e) => { const r = stage.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

    stage.addEventListener("pointerdown", (e) => {
      try { stage.setPointerCapture(e.pointerId); } catch (x) { /* not capturable */ }
      ptrs.set(e.pointerId, local(e));
      downAt = ptrs.size === 1 ? { p: local(e), t: now(), moved: false } : null;
      if (ptrs.size === 2) { const [a, b] = [...ptrs.values()]; pinch = { d: dist(a, b), c: mid(a, b) }; }
    });
    stage.addEventListener("pointermove", (e) => {
      if (!ptrs.has(e.pointerId)) return;
      const p = local(e), prev = ptrs.get(e.pointerId);
      ptrs.set(e.pointerId, p);
      const v = stageSize(), f = fit();
      if (ptrs.size >= 2 && pinch) {
        const [a, b] = [...ptrs.values()], d = dist(a, b), c = mid(a, b);
        if (pinch.d > 0) view = zoomAt(view, d / pinch.d, c.x, c.y, v.w, v.h, f.w, f.h);
        view = clampView({ s: view.s, x: view.x + (c.x - pinch.c.x), y: view.y + (c.y - pinch.c.y) }, v.w, v.h, f.w, f.h);
        pinch = { d: d, c: c };
        if (downAt) downAt.moved = true;
        applyView();
      } else if (ptrs.size === 1) {
        if (downAt && dist(downAt.p, p) > TAP_SLOP) downAt.moved = true;
        if (view.s > 1) { view = clampView({ s: view.s, x: view.x + (p.x - prev.x), y: view.y + (p.y - prev.y) }, v.w, v.h, f.w, f.h); applyView(); }
      }
    });
    function up(e) {
      if (!ptrs.has(e.pointerId)) return;
      const p = local(e), wasOne = ptrs.size === 1;
      ptrs.delete(e.pointerId);
      if (ptrs.size < 2) pinch = null;
      if (ptrs.size === 1) downAt = null;
      if (wasOne && downAt && !downAt.moved && e.type === "pointerup") {
        const t = now();
        if (t - lastTap.t < DOUBLE_TAP_MS && dist(lastTap, p) < 40) { toggleZoom(p.x, p.y); lastTap = { t: 0, x: 0, y: 0 }; }
        else lastTap = { t: t, x: p.x, y: p.y };
      }
      if (!ptrs.size) downAt = null;
    }
    stage.addEventListener("pointerup", up);
    stage.addEventListener("pointercancel", up);
    stage.addEventListener("wheel", (e) => {
      e.preventDefault();
      const p = local(e), v = stageSize(), f = fit();
      view = zoomAt(view, Math.exp(-e.deltaY * 0.002), p.x, p.y, v.w, v.h, f.w, f.h);
      applyView();
    }, { passive: false });
    function toggleZoom(x, y) {
      const v = stageSize(), f = fit();
      if (view.s > 1.05) view = { s: 1, x: 0, y: 0 };
      else view = zoomAt(view, DOUBLE_TAP_SCALE, x, y, v.w, v.h, f.w, f.h);
      pan.classList.toggle("anim", !reduce);
      applyView();
      setT(() => pan.classList.remove("anim"), 260);
    }
    fitBtn.addEventListener("click", () => { pan.classList.toggle("anim", !reduce); resetView(); setT(() => pan.classList.remove("anim"), 260); });
    stopBtn.addEventListener("click", () => stop());
    env.addEventListener && env.addEventListener("resize", () => { if (state === "live") applyView(); });
    env.addEventListener && env.addEventListener("pagehide", () => { if (state === "live" || state === "pending") send({ t: "screen_stop" }); });

    // ---- actions
    function request() {
      if (state === "pending" || state === "live") return;
      const ok = send({ t: "screen_start" });
      if (ok === false) { end("offline"); return; }
      state = "pending"; reason = "";
      pendingUntil = now() + PENDING_MS;
      drawCard();
    }
    function cancelRequest() {
      if (state !== "pending") return;
      send({ t: "screen_cancel" });
      clearT(pendingTimer);
      state = "idle"; reason = "";
      drawCard();
    }
    function stop() {
      if (state === "live") { send({ t: "screen_stop" }); end("user"); }
      else if (state === "pending") cancelRequest();
    }
    function begin(m) {
      clearT(pendingTimer);
      state = "live"; reason = "";
      fps = Number(m.fps) || 1; maxS = Number(m.max_s) || 0;
      startedAt = now(); frames = 0; lastN = 0; nat = { w: 0, h: 0 }; queued = null; decoding = false;
      img.removeAttribute("src");
      wait.hidden = false;
      view = { s: 1, x: 0, y: 0 };
      live.hidden = false;
      live.classList.remove("out");
      drawCard();
      drawSub(); tickLive(); keepalive();
      try { if (env.navigator && env.navigator.wakeLock) env.navigator.wakeLock.request("screen").then((l) => { wake = l; }, () => {}); } catch (e) { /* optional */ }
    }
    function end(r) {
      clearT(pendingTimer); clearT(tickTimer); clearT(keepTimer);
      const wasLive = state === "live";
      state = "ended"; reason = r || "user";
      live.hidden = true;
      img.removeAttribute("src");
      queued = null; decoding = false;
      if (wake) { try { wake.release(); } catch (e) { /* ignore */ } wake = null; }
      drawCard();
      return wasLive;
    }

    function handle(m) {
      if (!m || typeof m.t !== "string") return;
      switch (m.t) {
        case "screen_pending":
          if (state === "pending") { pendingUntil = now() + (Number(m.expires_s) || 60) * 1000; tickPending(); }
          break;
        case "screen_started": if (state === "pending" || state === "idle" || state === "ended") begin(m); break;
        case "screen_frame": if (state === "live" && typeof m.b64 === "string") showFrame(m); break;
        case "screen_denied": if (state === "pending" || state === "idle") end(m.reason || "denied"); break;
        case "screen_stopped": if (state === "live" || state === "pending") end(m.reason || "pc"); break;
      }
    }
    function connectionLost() { if (state === "live" || state === "pending") end("disconnect"); }
    function destroy() { clearT(pendingTimer); clearT(tickTimer); clearT(keepTimer); card.remove(); live.remove(); }

    drawCard();
    return {
      el: card, viewer: live, handle: handle, request: request, stop: stop, cancel: cancelRequest,
      connectionLost: connectionLost, destroy: destroy,
      get state() { return state; }, get reason() { return reason; }, get view() { return view; }, get frames() { return frames; },
    };
  }

  return { create: create, util: { fitSize: fitSize, clampView: clampView, zoomAt: zoomAt, fmtClock: fmtClock, why: why, MAX_SCALE: MAX_SCALE } };
});
