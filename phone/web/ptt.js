/* Nimbus phone: hold-to-talk.
 *
 * Streams the microphone to the PC as audio_start / audio_chunk / audio_end frames; the PC turns it into text
 * and starts the task. Uses getUserMedia({audio:true}) only. The microphone is released the moment you let go.
 *
 *   const ptt = NimbusPTT.create({ root, send, onText });
 *   socket.onFrame = f => ptt.handleFrame(f);       // audio_state / audio_error come back from the PC
 *
 * send(frame) must return false when the socket is not open. onText(text) is only used by the optional cloud
 * speech fallback (off by default), which hands the text back so the app can send it as a normal task.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.NimbusPTT = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const MIN_HOLD_MS = 450;        // shorter than this is a tap, not speech
  const MAX_MS = 110000;          // PC cap is 120 s
  const CHUNK_MS = 250;
  const CANCEL_PX = 90;           // slide this far up to cancel
  const REPLY_TIMEOUT_MS = 60000;
  const CLOUD_KEY = "nimbus.ptt.cloud";

  // Chrome/Firefox/Android: webm+opus. Safari/iOS: mp4 (aac). The PC accepts either.
  const MIMES = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm", "audio/ogg;codecs=opus"];

  function pickMime(isTypeSupported) {
    if (typeof isTypeSupported !== "function") return "";
    for (const m of MIMES) {
      try { if (isTypeSupported(m)) return m; } catch (e) { /* try the next */ }
    }
    return "";
  }

  function toBase64(bytes) {
    let s = "";
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }

  function newId() {
    const a = new Uint8Array(8);
    (self.crypto || {}).getRandomValues ? self.crypto.getRandomValues(a) : a.forEach((_, i) => (a[i] = Math.random() * 256));
    return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function micMessage(err) {
    const n = err && err.name;
    if (n === "NotAllowedError" || n === "SecurityError") return "Microphone is blocked. Allow it in the browser's site settings.";
    if (n === "NotFoundError" || n === "OverconstrainedError") return "No microphone found on this phone.";
    if (n === "NotReadableError" || n === "AbortError") return "The microphone is busy in another app.";
    return "Could not open the microphone.";
  }

  const ICONS = {
    mic: '<path d="M12 14a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v5a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2Z"/>',
    hourglass: '<path d="M7 3h10v2.5a5 5 0 0 1-2 4L13.2 11 15 12.5a5 5 0 0 1 2 4V21H7v-4.5a5 5 0 0 1 2-4L10.8 11 9 9.5a5 5 0 0 1-2-4V3Z"/>',
    close: '<path d="M18.3 5.7a1 1 0 0 0-1.4 0L12 10.6 7.1 5.7a1 1 0 0 0-1.4 1.4L10.6 12l-4.9 4.9a1 1 0 1 0 1.4 1.4L12 13.4l4.9 4.9a1 1 0 0 0 1.4-1.4L13.4 12l4.9-4.9a1 1 0 0 0 0-1.4Z"/>',
  };
  const svg = (k) => '<svg viewBox="0 0 24 24" width="30" height="30" aria-hidden="true" fill="currentColor">' + ICONS[k] + "</svg>";

  function create(opts) {
    const env = opts.env || self;                       // tests pass a fake
    const doc = opts.document || env.document;
    const storage = opts.storage || (function () { try { return env.localStorage; } catch (e) { return null; } })();
    const send = opts.send;
    const root = opts.root;
    const Rec = env.MediaRecorder;
    const SR = env.SpeechRecognition || env.webkitSpeechRecognition;
    const reduce = !!(env.matchMedia && env.matchMedia("(prefers-reduced-motion: reduce)").matches);

    const el = doc.createElement("div");
    el.className = "ptt";
    el.dataset.state = "idle";
    el.innerHTML =
      '<div class="ptt-heard" aria-live="polite"></div>' +
      '<div class="ptt-status" role="status" aria-live="polite">Hold to talk</div>' +
      '<button type="button" class="ptt-btn" aria-label="Hold to talk" aria-pressed="false">' +
      '<span class="ptt-ring" aria-hidden="true"></span><span class="ptt-icon"></span></button>' +
      '<div class="ptt-hint">Slide up to cancel</div>' +
      (SR
        ? '<label class="ptt-cloud"><input type="checkbox" class="ptt-cloud-box">' +
          '<span class="ptt-switch" aria-hidden="true"></span>' +
          '<span class="ptt-cloud-text"><b>Use this phone\'s speech recognition</b>' +
          "<small>Sends your voice to the browser's cloud service (Google or Apple) instead of your PC. Off by default.</small></span></label>"
        : "");
    root.appendChild(el);

    const q = (s) => el.querySelector(s);
    const btn = q(".ptt-btn"), icon = q(".ptt-icon"), status = q(".ptt-status"), heard = q(".ptt-heard"), hint = q(".ptt-hint");
    const cloudBox = q(".ptt-cloud-box");
    if (cloudBox) {
      cloudBox.checked = !!(storage && storage.getItem(CLOUD_KEY) === "1");
      cloudBox.addEventListener("change", () => {
        try { storage && storage.setItem(CLOUD_KEY, cloudBox.checked ? "1" : "0"); } catch (e) { /* private mode */ }
        setState("idle");
      });
    }

    let state = "idle", rec = null, stream = null, sid = "", n = 0, chain = Promise.resolve();
    let t0 = 0, startY = 0, cancelling = false, wantStop = false, pressed = false, maxTimer = 0, replyTimer = 0, resetTimer = 0;
    let actx = null, raf = 0, cloud = null, finishing = false;

    function setState(s, text) {
      state = s;
      el.dataset.state = s;
      const labels = {
        idle: cloudBox && cloudBox.checked ? "Hold to talk (cloud speech)" : "Hold to talk",
        requesting: "Allow the microphone…",
        recording: "Listening",
        cancel: "Release to cancel",
        transcribing: "Understanding…",
        error: text || "Something went wrong",
      };
      status.textContent = text && s !== "error" ? text : labels[s] || "";
      icon.innerHTML = svg(s === "transcribing" ? "hourglass" : s === "error" ? "mic" : s === "cancel" ? "close" : "mic");
      btn.setAttribute("aria-pressed", s === "recording" || s === "cancel" ? "true" : "false");
      btn.disabled = s === "transcribing";
      hint.hidden = !(s === "recording" || s === "cancel");
      if (opts.onState) opts.onState(s);
    }
    setState("idle");

    function later(fn, ms) { return env.setTimeout(fn, ms); }
    function backToIdle(ms) { env.clearTimeout(resetTimer); resetTimer = later(() => { if (state === "error" || state === "idle") setState("idle"); }, ms); }
    function fail(msg) {
      release();
      env.clearTimeout(replyTimer);
      setState("error", msg);
      backToIdle(5000);
    }

    function buzz(ms) { try { env.navigator.vibrate && env.navigator.vibrate(ms); } catch (e) { /* not supported */ } }

    // ---- microphone level drives the ring (CSS var --lvl, 0..1)
    function meter(s) {
      try {
        const AC = env.AudioContext || env.webkitAudioContext;
        if (!AC || reduce) return;
        actx = new AC();
        const an = actx.createAnalyser();
        an.fftSize = 256;
        actx.createMediaStreamSource(s).connect(an);
        const buf = new Uint8Array(an.fftSize);
        const tick = () => {
          an.getByteTimeDomainData(buf);
          let peak = 0;
          for (let i = 0; i < buf.length; i++) peak = Math.max(peak, Math.abs(buf[i] - 128));
          btn.style.setProperty("--lvl", Math.min(1, peak / 64).toFixed(2));
          raf = env.requestAnimationFrame(tick);
        };
        tick();
      } catch (e) { /* the ring just stays calm */ }
    }

    function release() {
      env.clearTimeout(maxTimer);
      env.cancelAnimationFrame && env.cancelAnimationFrame(raf);
      btn.style.removeProperty("--lvl");
      if (actx) { try { actx.close(); } catch (e) { /* closed */ } actx = null; }
      if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }   // mic indicator off
      rec = null;
    }

    // ---- recording to the PC
    async function begin(ev) {
      if (state !== "idle" && state !== "error") return;
      env.clearTimeout(resetTimer);
      pressed = true; wantStop = false; cancelling = false;
      startY = ev && typeof ev.clientY === "number" ? ev.clientY : 0;
      heard.textContent = "";
      buzz(8);
      if (cloudBox && cloudBox.checked && SR) return beginCloud();
      if (!env.navigator.mediaDevices || !env.navigator.mediaDevices.getUserMedia || !Rec) {
        return fail(env.isSecureContext === false ? "The microphone needs a secure (HTTPS) connection." : "This browser cannot record audio.");
      }
      const mime = pickMime(Rec.isTypeSupported && Rec.isTypeSupported.bind(Rec));
      setState("requesting");
      let s;
      try {
        s = await env.navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (e) {
        return fail(micMessage(e));
      }
      if (!pressed && wantStop) {            // let go while the permission prompt was up: do not record
        s.getTracks().forEach((t) => t.stop());
        return setState("idle");
      }
      stream = s;
      finishing = false; sid = newId(); n = 0; chain = Promise.resolve(); t0 = Date.now();
      try {
        rec = mime ? new Rec(s, { mimeType: mime }) : new Rec(s);
      } catch (e) {
        return fail("This browser cannot record audio.");
      }
      const type = rec.mimeType || mime || "audio/webm";
      if (send({ t: "audio_start", id: sid, mime: type }) === false) return fail("Your PC is not reachable.");
      rec.ondataavailable = (e) => {
        if (!e.data || !e.data.size) return;
        const seq = n++, id = sid;
        chain = chain.then(() => e.data.arrayBuffer()).then((buf) => {
          send({ t: "audio_chunk", id, n: seq, b64: toBase64(new Uint8Array(buf)) });
        });
      };
      rec.onerror = () => fail("Recording stopped unexpectedly.");
      rec.start(CHUNK_MS);
      meter(s);
      setState("recording");
      maxTimer = later(() => finish(false), MAX_MS);
    }

    async function finish(cancel) {
      if (state !== "recording" && state !== "cancel") { wantStop = true; cancelling = cancel; return; }
      pressed = false;
      const r = rec, id = sid, held = Date.now() - t0;
      if (!r || finishing) return;
      finishing = true;
      env.clearTimeout(maxTimer);
      await new Promise((res) => { r.onstop = res; try { r.stop(); } catch (e) { res(); } });
      release();
      try { await chain; } catch (e) { return fail("Lost the connection to your PC."); }
      if (cancel) {
        send({ t: "audio_cancel", id });
        return setState("idle");
      }
      if (held < MIN_HOLD_MS) {
        send({ t: "audio_cancel", id });
        setState("error", "Hold the button while you speak.");
        return backToIdle(2200);
      }
      send({ t: "audio_end", id });
      setState("transcribing");
      env.clearTimeout(replyTimer);
      replyTimer = later(() => fail("No answer from your PC."), REPLY_TIMEOUT_MS);
    }

    // ---- optional cloud speech (labelled, opt-in)
    function beginCloud() {
      try {
        cloud = new SR();
        cloud.interimResults = true;
        cloud.continuous = false;
        cloud.lang = (env.navigator && env.navigator.language) || "en-US";
        let text = "";
        cloud.onresult = (e) => {
          text = Array.from(e.results, (r) => r[0].transcript).join(" ").trim();
          heard.textContent = text;
        };
        cloud.onerror = (e) => { cloud = null; fail(e.error === "not-allowed" ? "Speech recognition is blocked." : "Speech recognition failed."); };
        cloud.onend = () => {
          cloud = null;
          if (state === "error") return;
          if (cancelling || !text) { setState("idle"); return; }
          setState("idle");
          if (opts.onText) opts.onText(text);
        };
        cloud.start();
        t0 = Date.now();
        setState("recording", "Listening (cloud speech)");
        if (wantStop) endCloud();
      } catch (e) { fail("Speech recognition is not available."); }
    }
    function endCloud() { pressed = false; if (cloud) { try { cancelling ? cloud.abort() : cloud.stop(); } catch (e) { /* ended */ } } }

    // ---- gestures: pointer capture so a slide off the button still counts
    btn.addEventListener("pointerdown", (ev) => {
      if (ev.button > 0) return;
      try { btn.setPointerCapture(ev.pointerId); } catch (e) { /* synthetic */ }
      begin(ev);
    });
    btn.addEventListener("pointermove", (ev) => {
      if (!pressed || (state !== "recording" && state !== "cancel")) return;
      const away = startY - ev.clientY > CANCEL_PX;
      if (away !== cancelling) { cancelling = away; setState(away ? "cancel" : "recording", !away && cloud ? "Listening (cloud speech)" : undefined); if (away) buzz(12); }
    });
    const up = (cancelFlag) => () => {
      if (!pressed) return;
      if (cancelFlag) cancelling = true;
      wantStop = true;
      if (cloud) return endCloud();
      if (state === "recording" || state === "cancel") finish(cancelling);
    };
    btn.addEventListener("pointerup", up(false));
    btn.addEventListener("pointercancel", up(true));
    btn.addEventListener("contextmenu", (e) => e.preventDefault());   // long-press menu on Android
    btn.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) { e.preventDefault(); begin(); } });
    btn.addEventListener("keyup", (e) => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); up(false)(); } });
    env.addEventListener && env.addEventListener("pagehide", () => { cancelling = true; wantStop = true; if (state === "recording" || state === "cancel") finish(true); });
    env.document && env.document.addEventListener && env.document.addEventListener("visibilitychange", () => {
      if (env.document.hidden && (state === "recording" || state === "cancel")) { cancelling = true; finish(true); }   // never record in the background
    });

    // ---- frames from the PC
    function handleFrame(f) {
      if (!f || !String(f.t).startsWith("audio_") || (f.id && sid && f.id !== sid && state !== "idle")) return;
      if (f.t === "audio_state") {
        if (f.state === "transcribing") setState("transcribing");
        else if (f.state === "done") {
          env.clearTimeout(replyTimer);
          heard.textContent = f.text ? "“" + f.text + "”" : "";
          setState("idle");
        } else if (f.state === "cancelled") { env.clearTimeout(replyTimer); setState("idle"); }
      } else if (f.t === "audio_error") {
        env.clearTimeout(replyTimer);
        fail(f.message || "Could not understand that.");
      }
    }

    function destroy() { release(); env.clearTimeout(replyTimer); env.clearTimeout(resetTimer); el.remove(); }

    return { el, handleFrame, destroy, get state() { return state; } };
  }

  return { create, pickMime, toBase64, micMessage, MIMES, MIN_HOLD_MS };
});
