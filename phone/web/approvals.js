/* Nimbus phone: approvals. Confirm sheets, the review-pause card, and extreme actions.
 *
 *   const apv = NimbusApprovals.create({ root, send, sign, onChange });
 *   socket.onFrame = f => apv.handle(f);        // confirm, confirm_done, confirm_ack, review, review_end,
 *                                               // review_ack, pending_sync, hello (server_ms)
 *   apv.open(location.hash);                    // notification tap: "#confirm=<id>" or "#review=<id>"
 *
 * send(frame)  sends one JSON frame; return false when the socket is not open.
 * sign({id, ok}) -> Promise<{ts, nonce, sig}>  a FRESH device signature over this exact confirm. ts is unix
 *              milliseconds. The server (phone/approvals.py) checks it is under 30 s old and made after the card
 *              appeared. If sign is missing or throws, extreme confirms fall back to "approve on the PC".
 *
 * What the phone never decides: what is extreme, how long a card lives, whether a card exists. Those come from
 * the PC's frames. Countdowns are drawn from t0_ms + the PC's own length, not from a local timer start.
 *
 * Frames sent:   {t:"confirm_answer", id, ok, [ts, nonce, sig]}   {t:"review_answer", id, do:"cancel"|"now"}
 * Frames read:   see the list above; unknown frames are ignored.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.NimbusApprovals = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const HOLD_MS = 1200;           // extreme actions: hold this long to approve
  const HOLD_SLOP_PX = 28;        // finger may drift this far outside the button
  const ACK_TIMEOUT_MS = 6000;
  const CLOSE_MS = 1100;          // how long a "done" note stays up
  const LATE_MS = 2500;           // keep a timed-out card this long in case the PC's end frame is late
  const LINK_WAIT_MS = 6000;      // a notification tap waits this long for its card to arrive
  const ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

  // ---------------------------------------------------------------- pure helpers (tested in node)

  /** Milliseconds left on a card. Never negative. */
  function remainingMs(item, nowMs) {
    return Math.max(0, item.t0_ms + item.total_s * 1000 - nowMs);
  }

  /** 1 at the start, 0 at the end. */
  function fraction(item, nowMs) {
    const total = item.total_s * 1000;
    return total > 0 ? Math.min(1, remainingMs(item, nowMs) / total) : 0;
  }

  function caption(item, nowMs) {
    const rem = remainingMs(item, nowMs);
    if (rem <= 0) return item.kind === "review" ? "Going ahead" : "Time is up";
    const s = Math.ceil(rem / 1000);
    return (item.kind === "review" ? "Goes ahead in " : "Auto-cancel in ") + s + "s";
  }

  /** "#confirm=<id>", "?review=<id>", "#approve=<id>" -> {kind, id} or null. */
  function parseLink(text) {
    const m = /(?:^|[?#&])(confirm|review|approve)=([^&#]*)/.exec(String(text || ""));
    if (!m) return null;
    let id = m[2];
    try { id = decodeURIComponent(id); } catch (e) { return null; }
    if (!ID_RE.test(id)) return null;
    return { kind: m[1] === "review" ? "review" : "confirm", id };
  }

  function link(kind, id) { return "#" + (kind === "review" ? "review" : "confirm") + "=" + encodeURIComponent(id); }

  function num(v, lo, hi, dflt) {
    const n = Number(v);
    return Number.isFinite(n) ? Math.max(lo, Math.min(hi, n)) : dflt;
  }

  function text(v, max) {
    return typeof v === "string" ? v.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").slice(0, max) : "";
  }

  /** A confirm/review frame -> the item the controller keeps; null when it is not usable. */
  function toItem(frame, kind, nowMs) {
    if (!frame || typeof frame.id !== "string" || !ID_RE.test(frame.id)) return null;
    const t0 = Number.isFinite(Number(frame.t0_ms)) && Number(frame.t0_ms) > 0 ? Number(frame.t0_ms) : nowMs;
    if (kind === "confirm") {
      return { kind, id: frame.id, t0_ms: t0, total_s: num(frame.countdown_s, 1, 300, 60),
               summary: text(frame.summary, 600), extreme: frame.extreme === true,
               phase: "open", note: "", noteTone: "", pcOnly: false };
    }
    return { kind, id: frame.id, t0_ms: t0, total_s: num(frame.seconds, 0.5, 15, 5),
             label: text(frame.label, 160), short: text(frame.short, 24), nowLabel: text(frame.now_label, 24) || "Do it now",
             extreme: false, phase: "open", note: "", noteTone: "", pcOnly: false };
  }

  const CLOSING = { unknown_confirm: 1, unknown_review: 1, already_answered: 1, expired: 1 };
  const MESSAGES = {
    approve_on_pc: "This one has to be approved on the PC.",
    stale_signature: "That took too long. Hold again.",
    bad_signature: "Could not verify this phone. Try again.",
    bad_timestamp_or_nonce: "Check this phone's clock, then try again.",
    replay: "Could not verify this phone. Try again.",
    unknown_device: "This phone is no longer paired.",
    unknown_confirm: "That request is no longer waiting.",
    unknown_review: "That request is no longer waiting.",
    already_answered: "Already answered.",
    expired: "That request timed out.",
    bad_request: "Something went wrong. Try again.",
  };
  function messageFor(code) { return MESSAGES[code] || "Something went wrong. Try again."; }

  /** by: "phone:Pixel" | "pc" | ...; ok: true | false | undefined; mine: this phone answered. */
  function doneNote(by, ok, mine) {
    const what = ok === true ? "Approved" : ok === false ? "Cancelled" : "Handled";
    let where = "on the PC";
    if (mine) where = "from this phone";
    else if (typeof by === "string" && by.indexOf("phone:") === 0) where = "on " + (text(by.slice(6), 40) || "another phone");
    return what + " " + where;
  }

  // ---------------------------------------------------------------- icons (stroke, rounded, no font needed)

  const ICONS = {
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    shield: '<path d="M12 3l8 3v6c0 4.5-3.2 7.8-8 9-4.8-1.2-8-4.5-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
    alert: '<path d="M12 3l8 3v6c0 4.5-3.2 7.8-8 9-4.8-1.2-8-4.5-8-9V6z"/><path d="M12 8v5"/><path d="M12 16.5v.01"/>',
    monitor: '<rect x="3" y="4" width="18" height="12" rx="2.5"/><path d="M8 20h8M12 16v4"/>',
    check: '<path d="M5 12.5l4.5 4.5L19 7"/>',
    close: '<path d="M6 6l12 12M18 6L6 18"/>',
    hold: '<path d="M12 4v9"/><path d="M8 9l4 4 4-4"/><path d="M6 19h12"/>',
  };
  function icon(name) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("aria-hidden", "true");
    s.setAttribute("focusable", "false");
    s.innerHTML = ICONS[name] || "";
    return s;
  }

  function el(tag, cls, attrs) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (attrs) for (const k in attrs) { if (attrs[k] != null) e.setAttribute(k, attrs[k]); }
    return e;
  }

  // ---------------------------------------------------------------- controller

  function create(opts) {
    opts = opts || {};
    const host = opts.root || document.body;
    const send = typeof opts.send === "function" ? opts.send : () => false;
    const holdMs = num(opts.holdMs, 20, 5000, HOLD_MS);
    let offsetMs = 0;                       // server clock minus phone clock, from hello.server_ms
    const clock = typeof opts.now === "function" ? opts.now : () => Date.now() + offsetMs;
    const reduced = () => !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

    const items = new Map();                // id -> item (insertion order = arrival order)
    let wanted = null;                      // deep link target {kind,id}
    let wantedTimer = 0;
    let focusId = null;
    let shown = null;                       // {key, item, sheet, refs}
    let notice = null;                      // sheet with no item: "that request is gone"
    let ticker = 0;
    let lastFocus = null;
    const timers = new Set();

    const rootEl = el("div", "apv", { "data-open": "0" });
    const scrim = el("div", "apv-scrim");
    rootEl.appendChild(scrim);
    host.appendChild(rootEl);

    function later(fn, ms) {
      const t = setTimeout(() => { timers.delete(t); fn(); }, ms);
      timers.add(t);
      return t;
    }

    // ---- which card is in front: a running review pause first (seconds left), then the oldest confirm
    function current() {
      if (notice) return null;
      if (focusId && items.has(focusId)) return items.get(focusId);
      let best = null;
      for (const it of items.values()) {
        if (it.kind === "review" && it.phase !== "gone") return it;
        if (!best || (best.phase === "gone" && it.phase !== "gone")) best = it;
      }
      return best;
    }

    function waitingCount(cur) {
      let n = 0;
      for (const it of items.values()) if (it !== cur && it.phase !== "gone") n++;
      return n;
    }

    function summary() {
      let c = 0, r = 0;
      for (const it of items.values()) { if (it.kind === "confirm") c++; else r++; }
      return { confirms: c, reviews: r };
    }

    function changed() {
      render();
      if (typeof opts.onChange === "function") { try { opts.onChange(summary()); } catch (e) { /* app bug, not ours */ } }
    }

    function buzz(ms) {
      if (opts.haptics === false) return;
      try { if (document.visibilityState !== "hidden" && navigator.vibrate) navigator.vibrate(ms); } catch (e) { /* none */ }
    }

    // ---------------------------------------------------------------- frames in

    function handle(frame) {
      if (!frame || typeof frame !== "object") return;
      switch (frame.t) {
        case "hello":
          if (Number.isFinite(Number(frame.server_ms)) && Number(frame.server_ms) > 0) offsetMs = Number(frame.server_ms) - Date.now();
          if (frame.pending) handle(Object.assign({ t: "pending_sync" }, frame.pending));
          break;
        case "confirm": add(toItem(frame, "confirm", clock()), true); break;
        case "review": add(toItem(frame, "review", clock()), true); break;
        case "confirm_done": finish(frame.id, "confirm", frame.by, frame.ok); break;
        case "review_end": finish(frame.id, "review", frame.source, null, frame.outcome); break;
        case "confirm_ack": case "review_ack": ack(frame); break;
        case "pending_sync": sync(frame); break;
        default: break;
      }
    }

    function add(it, fresh) {
      if (!it) return;
      const had = items.get(it.id);
      if (had) { Object.assign(had, { t0_ms: it.t0_ms, total_s: it.total_s }); changed(); return; }
      items.set(it.id, it);
      if (fresh) buzz(it.extreme ? [40, 60, 40] : 30);
      if (wanted && wanted.id === it.id) { focusId = it.id; clearWanted(); }
      changed();
    }

    function sync(frame) {
      const now = clock();
      const keep = new Set();
      for (const f of (Array.isArray(frame.confirms) ? frame.confirms : [])) {
        const it = toItem(f, "confirm", now);
        if (it) { keep.add(it.id); if (!items.has(it.id)) items.set(it.id, it); else Object.assign(items.get(it.id), { t0_ms: it.t0_ms, total_s: it.total_s }); }
      }
      for (const f of (Array.isArray(frame.reviews) ? frame.reviews : [])) {
        const it = toItem(f, "review", now);
        if (it) { keep.add(it.id); if (!items.has(it.id)) items.set(it.id, it); else Object.assign(items.get(it.id), { t0_ms: it.t0_ms, total_s: it.total_s }); }
      }
      for (const id of Array.from(items.keys())) if (!keep.has(id)) items.delete(id);   // the PC is the source of truth
      if (wanted) {
        if (items.has(wanted.id)) { focusId = wanted.id; clearWanted(); }
        else { showNotice("That request is no longer waiting."); clearWanted(); }
      }
      if (focusId && !items.has(focusId)) focusId = null;
      changed();
    }

    function finish(id, kind, who, ok, outcome) {
      const it = items.get(id);
      if (!it || it.kind !== kind) return;
      if (it.phase === "gone") return;
      it.phase = "gone";
      if (kind === "confirm") {
        it.note = doneNote(who, ok, it.sent === true);
        it.noteTone = ok === false ? "dim" : "ok";
      } else {
        it.note = outcome === "cancelled" || outcome === "target_lost"
          ? (outcome === "target_lost" ? "Stopped: the target moved" : "Cancelled")
          : "Done";
        it.noteTone = outcome === "cancelled" || outcome === "target_lost" ? "dim" : "ok";
      }
      changed();
      later(() => { items.delete(id); if (focusId === id) focusId = null; changed(); }, CLOSE_MS);
    }

    function ack(frame) {
      const it = items.get(frame.id);
      if (!it) return;
      if (frame.accepted === true) {
        // wait for confirm_done / review_end to close the card; guard against a lost one
        it.accepted = true;
        later(() => { if (items.get(it.id) === it && it.phase === "sending") closeWith(it, "Sent."); }, ACK_TIMEOUT_MS);
        return;
      }
      const code = String(frame.code || "error");
      it.phase = "open";
      it.sent = false;
      it.note = messageFor(code);
      it.noteTone = "bad";
      if (code === "approve_on_pc") it.pcOnly = true;
      if (CLOSING[code]) { closeWith(it, it.note); return; }
      changed();
    }

    function closeWith(it, note) {
      it.phase = "gone";
      it.note = note;
      it.noteTone = "dim";
      changed();
      later(() => { items.delete(it.id); if (focusId === it.id) focusId = null; changed(); }, CLOSE_MS + 400);
    }

    // ---------------------------------------------------------------- deep link (notification tap)

    function clearWanted() { wanted = null; clearTimeout(wantedTimer); }

    function open(text) {
      const l = typeof text === "string" ? parseLink(text) : text;
      if (!l) return false;
      notice = null;
      if (items.has(l.id)) { focusId = l.id; changed(); return true; }
      wanted = l;
      clearTimeout(wantedTimer);
      wantedTimer = setTimeout(() => {
        if (wanted && wanted.id === l.id && !items.has(l.id)) { showNotice("That request is no longer waiting."); clearWanted(); }
      }, LINK_WAIT_MS);
      return true;
    }

    function showNotice(msg) {
      notice = { msg };
      changed();
    }

    function dismissNotice() { notice = null; changed(); }

    // ---------------------------------------------------------------- answers (phone to PC)

    function answerConfirm(it, ok) {
      if (!it || it.phase !== "open") return;
      it.note = ""; it.noteTone = "";
      if (!send({ t: "confirm_answer", id: it.id, ok })) { notFound(it); return; }
      it.phase = "sending"; it.sent = true;
      armAckTimeout(it);
      changed();
    }

    function notFound(it) {
      it.note = "Not connected. Try again.";
      it.noteTone = "bad";
      changed();
    }

    function armAckTimeout(it) {
      later(() => {
        if (items.get(it.id) === it && it.phase === "sending" && !it.accepted) {
          it.phase = "open"; it.sent = false;
          it.note = "No answer from the PC. Try again."; it.noteTone = "bad";
          changed();
        }
      }, ACK_TIMEOUT_MS);
    }

    async function approveExtreme(it) {
      if (!it || it.phase !== "open") return;
      if (typeof opts.sign !== "function" || (typeof opts.canSign === "function" && !opts.canSign())) {
        it.pcOnly = true; it.note = messageFor("approve_on_pc"); it.noteTone = "bad"; changed(); return;
      }
      it.phase = "signing"; it.note = ""; it.noteTone = ""; changed();
      let s;
      try { s = await opts.sign({ id: it.id, ok: true }); } catch (e) { s = null; }
      if (items.get(it.id) !== it || it.phase !== "signing") return;   // answered elsewhere while signing
      if (!s || !s.sig) { it.phase = "open"; it.pcOnly = true; it.note = messageFor("approve_on_pc"); it.noteTone = "bad"; changed(); return; }
      if (!send({ t: "confirm_answer", id: it.id, ok: true, ts: s.ts, nonce: s.nonce, sig: s.sig })) { it.phase = "open"; notFound(it); return; }
      it.phase = "sending"; it.sent = true;
      armAckTimeout(it);
      changed();
    }

    function answerReview(it, doWhat) {
      if (!it || it.phase !== "open") return;
      if (!send({ t: "review_answer", id: it.id, do: doWhat })) { notFound(it); return; }
      it.phase = "sending"; it.sent = true;
      armAckTimeout(it);
      changed();
    }

    // ---------------------------------------------------------------- hold-to-confirm gesture

    function holdGesture(btn, fill, onDone) {
      let t0 = 0, raf = 0, pid = null, done = false;
      const set = p => { btn.style.setProperty("--p", String(p)); btn.dataset.holding = p > 0 ? "1" : "0"; btn.dataset.half = p > 0.55 ? "1" : "0"; };
      const loop = () => {
        if (!t0) return;
        const p = Math.min(1, (performance.now() - t0) / holdMs);
        set(p);
        if (p >= 1) { finishHold(); return; }
        raf = requestAnimationFrame(loop);
      };
      function begin() {
        if (done || t0 || btn.disabled) return;
        t0 = performance.now(); loop();
      }
      function reset() {
        if (done) return;
        t0 = 0; cancelAnimationFrame(raf); set(0);
      }
      function finishHold() {
        done = true; t0 = 0; cancelAnimationFrame(raf); set(1); buzz(18);
        onDone();
      }
      btn.addEventListener("pointerdown", e => {
        if (e.button != null && e.button > 0) return;
        e.preventDefault();
        pid = e.pointerId;
        try { btn.setPointerCapture(pid); } catch (err) { /* synthetic events */ }
        begin();
      });
      btn.addEventListener("pointermove", e => {
        if (!t0 || e.pointerId !== pid) return;
        const r = btn.getBoundingClientRect();
        if (e.clientX < r.left - HOLD_SLOP_PX || e.clientX > r.right + HOLD_SLOP_PX ||
            e.clientY < r.top - HOLD_SLOP_PX || e.clientY > r.bottom + HOLD_SLOP_PX) reset();
      });
      for (const ev of ["pointerup", "pointercancel", "lostpointercapture"]) btn.addEventListener(ev, reset);
      btn.addEventListener("contextmenu", e => e.preventDefault());
      btn.addEventListener("keydown", e => { if ((e.key === " " || e.key === "Enter") && !e.repeat) { e.preventDefault(); begin(); } });
      btn.addEventListener("keyup", e => { if (e.key === " " || e.key === "Enter") reset(); });
      btn.addEventListener("blur", reset);
      return { reset };
    }

    // ---------------------------------------------------------------- rendering

    function toneOf(it) { return it.kind === "review" ? "cyan" : it.extreme ? "danger" : "amber"; }

    function keyOf(it) {
      return [it.kind, it.id, it.phase, it.pcOnly ? "pc" : "", it.note, it.noteTone, waitingCount(it)].join("|");
    }

    function button(cls, label, ico) {
      const b = el("button", "apv-btn " + cls, { type: "button" });
      if (ico) b.appendChild(icon(ico));
      const s = el("span", "apv-btn-label"); s.textContent = label;
      b.appendChild(s);
      return b;
    }

    function build(it) {
      const tone = toneOf(it);
      const busy = it.phase === "sending" || it.phase === "signing";
      const gone = it.phase === "gone";
      const sheet = el("section", "apv-sheet", {
        role: it.kind === "review" ? "dialog" : "alertdialog", "aria-modal": it.kind === "review" ? "false" : "true",
        "aria-labelledby": "apv-title", "aria-busy": busy ? "true" : "false",
        "data-kind": it.kind, "data-tone": tone, "data-phase": it.phase, "data-extreme": it.extreme ? "1" : "0", tabindex: "-1",
      });
      const refs = {};

      const head = el("div", "apv-head");
      const tile = el("div", "apv-tile");
      tile.appendChild(icon(it.kind === "review" ? "clock" : it.extreme ? "alert" : "shield"));
      head.appendChild(tile);
      const titles = el("div", "apv-titles");
      if (it.kind === "review") {
        const eb = el("div", "apv-eyebrow"); eb.textContent = "Review"; titles.appendChild(eb);
        const t = el("div", "apv-title apv-title-sm", { id: "apv-title" }); t.textContent = it.label || "Nimbus is about to act"; titles.appendChild(t);
      } else {
        const t = el("div", "apv-title", { id: "apv-title" });
        t.textContent = it.extreme ? "This could be hard to undo" : "Allow this?";
        titles.appendChild(t);
        const sub = el("div", "apv-sub");
        sub.textContent = it.extreme ? "Check it carefully before you approve." : "Nimbus is asking before it goes ahead.";
        titles.appendChild(sub);
      }
      head.appendChild(titles);
      const more = waitingCount(it);
      if (more > 0) { const m = el("div", "apv-more"); m.textContent = "+" + more + " waiting"; head.appendChild(m); }
      sheet.appendChild(head);

      if (it.kind === "confirm" && it.summary) {
        const body = el("div", "apv-body", { id: "apv-desc" });
        body.textContent = it.summary;
        sheet.appendChild(body);
        sheet.setAttribute("aria-describedby", "apv-desc");
      }

      if (!gone) {
        const cd = el("div", "apv-count");
        const track = el("div", "apv-track", { role: "presentation" });
        refs.bar = el("div", "apv-bar");
        track.appendChild(refs.bar);
        cd.appendChild(track);
        refs.cap = el("div", "apv-cap", { "aria-hidden": "true" });
        cd.appendChild(refs.cap);
        sheet.appendChild(cd);
      }

      const note = el("div", "apv-note", { role: "status", "aria-live": "polite" });
      note.dataset.tone = it.noteTone || "";
      note.textContent = it.note || (it.kind === "confirm" && it.extreme && !it.pcOnly && it.phase === "open"
        ? "Hold the button for a moment. This phone signs this one request." : it.kind === "review" && it.phase === "open" ? "Cancel stops it. Nothing has happened yet." : "");
      if (gone) note.classList.add("apv-note-big");
      sheet.appendChild(note);

      if (!gone) {
        const row = el("div", "apv-actions");
        const cancel = button("apv-cancel", "Cancel", "close");
        cancel.disabled = busy;
        cancel.addEventListener("click", () => (it.kind === "review" ? answerReview(it, "cancel") : answerConfirm(it, false)));
        row.appendChild(cancel);
        refs.cancel = cancel;

        if (it.kind === "review") {
          const go = button("apv-go", it.nowLabel, "check");
          go.disabled = busy;
          go.addEventListener("click", () => answerReview(it, "now"));
          row.appendChild(go);
        } else if (it.extreme && it.pcOnly) {
          const pc = button("apv-pc", "Approve on the PC", "monitor");
          pc.disabled = true;
          pc.setAttribute("aria-disabled", "true");
          row.appendChild(pc);
        } else if (it.extreme) {
          const hold = button("apv-hold", busy ? "Approving" : "Hold to approve", "hold");
          const fill = el("span", "apv-hold-fill", { "aria-hidden": "true" });
          hold.insertBefore(fill, hold.firstChild);
          hold.disabled = busy;
          hold.setAttribute("aria-label", "Hold to approve. Press and hold for about a second.");
          if (!busy) holdGesture(hold, fill, () => approveExtreme(it));
          row.appendChild(hold);
          refs.hold = hold;
        } else {
          const go = button("apv-go", busy ? "Sending" : "Approve", "check");
          go.disabled = busy;
          go.addEventListener("click", () => answerConfirm(it, true));
          row.appendChild(go);
        }
        sheet.appendChild(row);
      }
      return { sheet, refs };
    }

    function buildNotice() {
      const sheet = el("section", "apv-sheet", { role: "alertdialog", "aria-modal": "true", "aria-labelledby": "apv-title",
        "data-kind": "notice", "data-tone": "dim", "data-phase": "open", tabindex: "-1" });
      const head = el("div", "apv-head");
      const tile = el("div", "apv-tile"); tile.appendChild(icon("clock")); head.appendChild(tile);
      const titles = el("div", "apv-titles");
      const t = el("div", "apv-title", { id: "apv-title" }); t.textContent = notice.msg; titles.appendChild(t);
      head.appendChild(titles);
      sheet.appendChild(head);
      const row = el("div", "apv-actions");
      const ok = button("apv-go", "Close", "check");
      ok.addEventListener("click", dismissNotice);
      row.appendChild(ok);
      sheet.appendChild(row);
      return { sheet, refs: { cancel: ok } };
    }

    let shownKey = "";
    function render() {
      const cur = current();
      const want = notice ? "notice|" + notice.msg : cur ? keyOf(cur) : "";
      if (want === shownKey) { tick(); return; }
      const hadSheet = !!shown;
      shownKey = want;
      if (shown) { shown.sheet.remove(); shown = null; }
      if (!cur && !notice) {
        rootEl.dataset.open = "0";
        stopTicker();
        if (lastFocus && lastFocus.focus) { try { lastFocus.focus({ preventScroll: true }); } catch (e) { /* gone */ } }
        lastFocus = null;
        return;
      }
      if (!hadSheet) lastFocus = document.activeElement;
      const built = notice ? buildNotice() : build(cur);
      shown = { item: cur, sheet: built.sheet, refs: built.refs };
      if (!hadSheet) built.sheet.classList.add("apv-in");
      rootEl.appendChild(built.sheet);
      rootEl.dataset.open = "1";
      rootEl.dataset.modal = (notice || (cur && cur.kind === "confirm")) ? "1" : "0";
      if (!hadSheet) {
        // focus the sheet itself, never a button: an Enter or tap meant for something else must not answer it
        try { built.sheet.focus({ preventScroll: true }); } catch (e) { /* offscreen */ }
      }
      startTicker();
      tick();
    }

    function tick() {
      if (!shown || !shown.item) return;
      const it = shown.item, r = shown.refs;
      if (!r.bar) return;
      const now = clock();
      r.bar.style.transform = "scaleX(" + fraction(it, now).toFixed(4) + ")";
      const c = caption(it, now);
      if (r.cap.textContent !== c) r.cap.textContent = c;
      const rem = remainingMs(it, now);
      r.cap.dataset.low = it.kind === "confirm" && rem > 0 && rem < 10000 ? "1" : "0";
      if (rem <= 0 && !it.late) {
        it.late = true;
        later(() => { if (items.get(it.id) === it && it.phase !== "gone") { items.delete(it.id); if (focusId === it.id) focusId = null; changed(); } }, LATE_MS);
      }
    }

    function startTicker() { if (!ticker) ticker = setInterval(tick, 100); }
    function stopTicker() { clearInterval(ticker); ticker = 0; }

    document.addEventListener("keydown", onKey);
    function onKey(e) {
      if (e.key !== "Escape" || !shown || !shown.item) return;
      const it = shown.item;
      if (it.phase !== "open") return;
      e.preventDefault();
      if (it.kind === "review") answerReview(it, "cancel"); else answerConfirm(it, false);
    }

    function destroy() {
      document.removeEventListener("keydown", onKey);
      stopTicker();
      for (const t of timers) clearTimeout(t);
      clearTimeout(wantedTimer);
      rootEl.remove();
    }

    return {
      handle, open, destroy, tick,
      count: summary,
      ids: () => Array.from(items.keys()),
      get(id) { const it = items.get(id); return it ? Object.assign({}, it) : null; },
      setServerOffset(ms) { offsetMs = Number(ms) || 0; },
      el: rootEl,
    };
  }

  return { create, remainingMs, fraction, caption, parseLink, link, toItem, messageFor, doneNote, HOLD_MS };
});
