// WhatsApp Web (web.whatsapp.com): chat list and the open chat. Read only.
// Registers "whatsapp". Message metadata lives in data-pre-plain-text="[10:30, 19/12/2026] Name: " which is more
// stable than class names; text is the selectable-text span inside.
(() => {
  const R = globalThis.__nimbus && globalThis.__nimbus.readers;
  if (!R) return;
  const { fail, clean, clip, txt, visible, pick, pickAll, lines } = R;

  const SEL = {
    side: ["#pane-side", "[data-testid='chat-list']", "div[aria-label='Chat list']"],
    chatRows: ["#pane-side [role='listitem']", "#pane-side [role='row']", "[data-testid='cell-frame-container']", "div[aria-label='Chat list'] [role='listitem']"],
    rowTitle: ["span[title]", "[data-testid='cell-frame-title'] span", "span[dir='auto']"],
    rowTime: ["[data-testid='cell-frame-primary-detail'] span", "div[role='gridcell'][aria-colindex='3'] span", "span[class*='time']"],
    rowSnippet: ["[data-testid='last-msg-status'] ~ span", "span[title][dir='ltr']", "[data-testid='cell-frame-secondary-detail'] span[dir]", "div[role='gridcell'][aria-colindex='2'] span[dir]"],
    unread: ["[aria-label*='unread' i]", "[data-testid='icon-unread-count']", "span[aria-label*='unread' i]"],
    main: ["#main", "[data-testid='conversation-panel-wrapper']", "div[role='application']"],
    chatTitle: ["#main header span[title]", "#main header [data-testid='conversation-info-header-chat-title']", "#main header span[dir='auto']"],
    msgs: ["#main div[data-id]", "#main [data-testid='msg-container']", "#main div.message-in, #main div.message-out"],
    meta: ["[data-pre-plain-text]", ".copyable-text"],
    text: ["span.selectable-text.copyable-text", "span.selectable-text", "[data-testid='msg-text'] span", "span[dir='ltr']"],
    loading: ["[data-testid='intro-md-beta-logo-dark']", "progress", "div[data-testid='startup']"],
    qr: ["canvas[aria-label*='QR' i]", "[data-testid='qrcode']", "div[data-ref]"],
  };
  const onWA = () => /(^|\.)web\.whatsapp\.com$/.test(location.hostname);

  function chatList(max) {
    const rows = pickAll(SEL.chatRows).filter((r) => visible(r));
    const out = [];
    for (const r of rows) {
      const t = pick(SEL.rowTitle, r);
      const title = clean((t && (t.getAttribute("title") || txt(t))) || "");
      if (!title) continue;
      const un = pick(SEL.unread, r);
      const count = un ? Number((clean(un.getAttribute("aria-label") || txt(un)).match(/\d+/) || [1])[0]) : 0;
      const snipEl = Array.from(r.querySelectorAll(SEL.rowSnippet.join(","))).find((e) => e !== t && clean(e.getAttribute("title") || txt(e)) && clean(e.getAttribute("title") || txt(e)) !== title);
      const timeEl = pick(SEL.rowTime, r);
      out.push({
        n: out.length + 1, chat: clip(title, 80),
        last: clip(clean(snipEl ? snipEl.getAttribute("title") || txt(snipEl) : ""), 160),
        time: timeEl ? txt(timeEl) : "", unread: count,
        group: /,/.test(snipEl ? txt(snipEl) : "") && /:/.test(snipEl ? txt(snipEl) : "") ? true : undefined,
      });
      if (out.length >= max) break;
    }
    return out;
  }

  function parseMeta(s) {   // "[10:30, 19/12/2026] Name: "
    const m = String(s || "").match(/^\[([^\]]*)\]\s*(.*?):\s*$/s);
    return m ? { time: clean(m[1]), sender: clean(m[2]) } : { time: "", sender: "" };
  }

  function readChat(max) {
    const main = pick(SEL.main);
    if (!main) fail("not_visible", "no chat is open", "Open a chat first, or use what=chats for the list.");
    const title = clean((() => { const t = pick(SEL.chatTitle); return t ? t.getAttribute("title") || txt(t) : ""; })());
    const nodes = pickAll(SEL.msgs).filter((n) => visible(n));
    const msgs = [];
    let lastSender = "";
    for (const el of nodes) {
      const metaEl = el.matches && el.matches("[data-pre-plain-text]") ? el : el.querySelector("[data-pre-plain-text]");
      const meta = parseMeta(metaEl ? metaEl.getAttribute("data-pre-plain-text") : "");
      const dir = (el.className && /message-out/.test(el.className)) || /^true_/.test(el.getAttribute("data-id") || "") ? "out" : /message-in/.test(el.className || "") || /^false_/.test(el.getAttribute("data-id") || "") ? "in" : "";
      const textEls = Array.from(el.querySelectorAll(SEL.text.join(",")));
      let text = textEls.length ? textEls.map((e) => lines(e)).join("\n") : "";
      if (!text && metaEl) text = lines(metaEl);
      const media = el.querySelector("img[src^='blob:'], [data-icon='audio-play'], [data-icon='media-play'], video, [data-testid='audio-play']");
      const mediaKind = el.querySelector("[data-icon='audio-play'], [data-testid='audio-play']") ? "voice note" : el.querySelector("video, [data-icon='media-play']") ? "video" : el.querySelector("img[src^='blob:']") ? "image" : "";
      if (!text && !media) continue;
      const sender = meta.sender || (dir === "out" ? "me" : lastSender);
      if (meta.sender) lastSender = meta.sender;
      msgs.push({ from: dir === "out" ? "me" : clip(sender, 60), time: meta.time, text: clip(text, 1500), media: mediaKind || undefined });
    }
    const tail = msgs.slice(-max);
    return { kind: "chat", chat: clip(title, 80), count: tail.length, earlier_hidden: msgs.length - tail.length, messages: tail };
  }

  R.register("whatsapp", async (args) => {
    if (!onWA()) fail("unsupported", "not WhatsApp Web", "Open web.whatsapp.com.");
    const what = String(args.what || "auto").toLowerCase();
    if (pick(SEL.qr) && !pick(SEL.side)) fail("blocked_by_overlay", "WhatsApp Web is not linked to a phone yet", "Scan the QR code on screen with the phone, then try again.");
    if (!pick(SEL.side) && !pick(SEL.main)) fail("not_visible", "WhatsApp Web is still loading", "Wait a few seconds and read again.", true);
    const max = Math.max(1, Math.min(200, Number(args.max) || (what === "chats" ? 30 : 30)));
    if (what === "chats") { const items = chatList(max); return { kind: "chats", count: items.length, unread_chats: items.filter((i) => i.unread).length, items }; }
    if (what === "chat" || (what === "auto" && pick(SEL.main))) return readChat(max);
    const items = chatList(max);
    return { kind: "chats", count: items.length, unread_chats: items.filter((i) => i.unread).length, items };
  });
})();
