// Google Docs (docs.google.com/document): full text via the same-origin export endpoint (the editor only keeps
// the on-screen pages in the DOM), with the rendered paragraphs as fallback. Read only. Registers "gdocs".
(() => {
  const R = globalThis.__nimbus && globalThis.__nimbus.readers;
  if (!R) return;
  const { fail, clean, clip, txt, pick, pickAll, lines } = R;

  const SEL = {
    title: [".docs-title-input", "input.docs-title-input", "#docs-title-widget input"],
    paras: [".kix-paragraphrenderer", ".kix-page-paginated .kix-paragraphrenderer", "[role='document'] p"],
    blocks: [".kix-lineview-text-block", ".kix-wordhtmlgenerator-word-node"],
    pages: [".kix-page-paginated", ".kix-page"],
  };
  const onDocs = () => location.hostname === "docs.google.com" && /^\/document\//.test(location.pathname);
  const docId = () => (location.pathname.match(/\/document\/(?:u\/\d+\/)?d\/([\w-]+)/) || [])[1] || "";

  async function viaExport(id, maxChars) {
    if (!id) return null;
    try {
      const r = await fetch("/document/d/" + id + "/export?format=txt", { credentials: "include", redirect: "manual" });
      if (!r.ok) return null;
      const t = (await r.text()).replace(/^﻿/, "");
      if (/^\s*<(!doctype|html)/i.test(t)) return null;   // a sign-in page, not the document
      return t.split(/\r?\n/).map((l) => l.replace(/\s+$/, "")).join("\n").replace(/\n{3,}/g, "\n\n").trim();
    } catch (e) { return null; }
  }
  function viaDom() {
    const paras = pickAll(SEL.paras);
    const out = [];
    for (const p of paras) {
      const blocks = Array.from(p.querySelectorAll(SEL.blocks[0]));
      const t = blocks.length ? blocks.map((b) => (b.textContent || "")).join("") : lines(p);
      const s = t.replace(/​| /g, (c) => (c === " " ? " " : "")).replace(/\s+$/, "");
      if (s || out.length && out[out.length - 1] !== "") out.push(s);
    }
    return out.join("\n").trim();
  }

  R.register("gdocs", async (args) => {
    if (!onDocs()) fail("unsupported", "not a Google Doc", "Open a docs.google.com/document page.");
    const maxChars = Math.max(500, Math.min(400000, Number(args.max_chars) || 40000));
    const titleEl = pick(SEL.title);
    const title = clean((titleEl && (titleEl.value || txt(titleEl))) || document.title.replace(/\s*-\s*Google Docs$/, ""));
    const sel = (() => { try { return String(getSelection().toString()); } catch (e) { return ""; } })();
    let text = args.source === "dom" ? null : await viaExport(docId(), maxChars);
    let source = "export";
    if (!text) { text = viaDom(); source = "dom"; }
    if (!text) fail("not_visible", "the document text is not available", "It may still be loading, or you may not have access. Wait a moment and read again.", true);
    const truncated = text.length > maxChars;
    return {
      kind: "doc", doc_id: docId(), title: clip(title, 200), source, chars: text.length, truncated,
      selection: sel ? clip(sel, 1000) : undefined, text: truncated ? text.slice(0, maxChars) : text,
      note: source === "dom" ? "only the pages currently rendered are included" : undefined,
    };
  });
})();
