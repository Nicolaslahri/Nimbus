// Gmail (mail.google.com): inbox/search list and open thread. Read only; sending is never done here.
// Registers "gmail". Gmail's class names are obfuscated and change rarely but they do change, so every field
// has a fallback list and a row that cannot be understood is skipped, not guessed.
(() => {
  const R = globalThis.__nimbus && globalThis.__nimbus.readers;
  if (!R) return;
  const { fail, clean, clip, txt, visible, pick, pickAll } = R;

  const SEL = {
    main: ["[role='main']", "div.AO", "body"],
    rows: ["tr.zA", "[role='main'] tr[role='row']"],
    from: [".yW .zF", ".yW span[email]", ".yP", ".zF", ".bA4 span"],
    subject: [".bog", ".y6 span", "[data-thread-perm-id] .bqe"],
    snippet: [".y2", ".y6 + .y2"],
    time: [".xW span[title]", ".xW span", "td.xW"],
    thread: ["h2.hP", "h2[data-thread-perm-id]", "[role='main'] h2"],
    msgs: ["div.h7, div.adn", "[role='listitem'][data-message-id]"],
    msgFrom: [".gD", "span[email].gD", ".go", ".gF"],
    msgDate: [".g3", ".gH .g3", "span.g3"],
    msgTo: [".g2", "span.hb"],
    body: [".a3s.aiL", ".a3s", ".ii.gt", "[data-message-id] .ii"],
    collapsedSnippet: [".xS", ".y2", ".iA"],
    attach: [".aZo", ".aQH span.aV3", ".brc"],
    loading: [".bkL", "#loading"],
  };

  const onGmail = () => /(^|\.)mail\.google\.com$/.test(location.hostname);
  const hashPath = () => decodeURIComponent((location.hash || "").replace(/^#/, "")).split("?")[0];
  function mailbox() {
    const p = hashPath();
    return (p.split("/")[0] || "inbox").replace(/^search$/, "search");
  }
  function inThread() {
    const p = hashPath().split("/");
    return p.length >= 2 && /^[A-Za-z0-9_-]{12,}$/.test(p[p.length - 1]) && !!pick(SEL.thread);
  }

  function readList(max) {
    const rows = pickAll(SEL.rows).filter((r) => visible(r));
    const items = [];
    for (const row of rows) {
      const fromEl = pick(SEL.from, row);
      const subject = txt(pick(SEL.subject, row));
      if (!fromEl && !subject) continue;
      const tid = (row.querySelector("[data-legacy-thread-id]") || {}).getAttribute ? row.querySelector("[data-legacy-thread-id]").getAttribute("data-legacy-thread-id") : "";
      const timeEl = pick(SEL.time, row);
      const snip = txt(pick(SEL.snippet, row)).replace(/^[-–—]\s*/, "");
      const labels = Array.from(row.querySelectorAll(".ar .at, .av")).map((l) => txt(l)).filter(Boolean);
      items.push({
        n: items.length + 1,
        from: clip(txt(fromEl), 60),
        from_email: fromEl && fromEl.getAttribute ? fromEl.getAttribute("email") || undefined : undefined,
        subject: clip(subject, 160),
        snippet: clip(snip, 200),
        time: timeEl ? timeEl.getAttribute("title") || txt(timeEl) : "",
        unread: row.classList.contains("zE"),
        starred: !!row.querySelector("[aria-label^='Starred'], .T-KT-Jp"),
        attachment: !!row.querySelector("[aria-label*='ttachment'], .brd, .bqX"),
        labels: labels.length ? labels : undefined,
        thread_id: tid || undefined,
      });
      if (items.length >= max) break;
    }
    return items;
  }

  function bodyText(el, maxChars) {
    if (!el) return { text: "", quoted_removed: false };
    const c = el.cloneNode(true);
    let removed = false;
    for (const q of c.querySelectorAll(".gmail_quote, .gmail_extra, blockquote[type='cite'], .adL, .yj6qo, .ajR, script, style")) { q.remove(); removed = true; }
    const raw = String(c.innerText !== undefined && c.innerText !== "" ? c.innerText : c.textContent || "");
    const text = raw.split(/\r?\n/).map((l) => clean(l)).filter(Boolean).join("\n");
    return { text: clip(text, maxChars), quoted_removed: removed };
  }

  function readThread(args) {
    const maxChars = Math.max(300, Math.min(20000, Number(args.max_chars) || 4000));
    const subject = txt(pick(SEL.thread));
    const msgs = [];
    const found = pickAll(SEL.msgs);
    for (const m of found) {
      if (!visible(m)) continue;
      if (found.some((o) => o !== m && o.contains(m))) continue;   // keep the outermost wrapper only
      const fromEl = pick(SEL.msgFrom, m);
      const bodyEl = pick(SEL.body, m);
      const dateEl = pick(SEL.msgDate, m);
      const to = Array.from(m.querySelectorAll(SEL.msgTo.join(","))).map((e) => clean(e.getAttribute("email") || e.getAttribute("name") || txt(e))).filter(Boolean);
      const expanded = !!bodyEl && txt(bodyEl).length > 0;
      if (!fromEl && !expanded) continue;
      const b = bodyText(bodyEl, maxChars);
      msgs.push({
        n: msgs.length + 1,
        from: clip(clean((fromEl && (fromEl.getAttribute("name") || txt(fromEl))) || ""), 80),
        from_email: fromEl && fromEl.getAttribute ? fromEl.getAttribute("email") || undefined : undefined,
        to: to.length ? to.slice(0, 8) : undefined,
        date: dateEl ? dateEl.getAttribute("title") || txt(dateEl) : "",
        expanded,
        body: expanded ? b.text : clip(txt(pick(SEL.collapsedSnippet, m)), 200),
        quoted_removed: expanded ? b.quoted_removed : undefined,
        attachments: Array.from(m.querySelectorAll(SEL.attach.join(","))).map((a) => clip(txt(a), 80)).filter(Boolean).slice(0, 10),
      });
    }
    if (!msgs.length) fail("not_visible", "the conversation has not finished loading", "Wait a moment and read again.", true);
    return { kind: "thread", subject: clip(subject, 200), count: msgs.length, messages: msgs };
  }

  R.register("gmail", async (args) => {
    if (!onGmail()) fail("unsupported", "not Gmail", "Open mail.google.com.");
    const what = String(args.what || "auto").toLowerCase();
    const max = Math.max(1, Math.min(100, Number(args.max) || 25));
    if (what === "thread" || (what === "auto" && inThread())) return readThread(args);
    const items = readList(max);
    if (!items.length) {
      if (pick(SEL.loading) && visible(pick(SEL.loading))) fail("not_visible", "Gmail is still loading", "Wait a moment and read again.", true);
      if (what === "list" || what === "auto") return { kind: "list", mailbox: mailbox(), count: 0, items: [], note: "no conversations visible" };
    }
    return { kind: "list", mailbox: mailbox(), count: items.length, unread: items.filter((i) => i.unread).length, items };
  });
})();
