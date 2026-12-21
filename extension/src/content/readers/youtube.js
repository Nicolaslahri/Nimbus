// YouTube: page reader (watch, results, feeds, chapters, transcript) and player controls. Registers "youtube" and
// "video". Selector lists live here, in shipped code only; each field tries several, newest markup first.
(() => {
  const R = globalThis.__nimbus && globalThis.__nimbus.readers;
  if (!R) return;
  const { fail, clean, clip, txt, visible, pick, pickAll, waitFor, fmtTime, parseTime, deepAll } = R;

  const SEL = {
    title: ["ytd-watch-metadata h1 yt-formatted-string", "ytd-watch-metadata h1", "#title h1", "h1.title", "h1"],
    channel: ["ytd-watch-metadata ytd-channel-name a", "#owner ytd-channel-name a", "ytd-video-owner-renderer a.yt-simple-endpoint", "#upload-info a", "#channel-name a", "yt-page-header-view-model h1"],
    subs: ["#owner-sub-count", "ytd-video-owner-renderer #owner-sub-count", "yt-content-metadata-view-model span"],
    info: ["ytd-watch-info-text #info", "#info-container #info", "#description-inner #info", "ytd-watch-metadata #info-container"],
    desc: ["ytd-watch-metadata #description-inline-expander", "#description-inline-expander", "ytd-text-inline-expander", "#description ytd-text-inline-expander", "#description"],
    player: [".html5-video-player", "#movie_player", "ytd-player"],
    mainVideo: ["video.html5-main-video", ".html5-video-player video", "#movie_player video", "video"],
    cards: ["ytd-video-renderer", "ytd-rich-item-renderer", "ytd-compact-video-renderer", "ytd-grid-video-renderer", "yt-lockup-view-model", "ytd-playlist-video-renderer", "ytd-playlist-panel-video-renderer", "ytd-reel-item-renderer"],
    cardLink: ["a#video-title", "a#video-title-link", "a.yt-lockup-metadata-view-model-wiz__title", "a.yt-lockup-view-model-wiz__content-image", "h3 a", "a[href*='/watch']", "a[href*='/shorts/']", "a[href*='/playlist']"],
    cardTitle: ["#video-title", "a.yt-lockup-metadata-view-model-wiz__title", "h3", "yt-formatted-string#video-title"],
    cardChannel: ["ytd-channel-name a", "ytd-channel-name", "#channel-name", ".yt-content-metadata-view-model-wiz__metadata-text", "#byline-container a"],
    cardMeta: ["#metadata-line", ".yt-content-metadata-view-model-wiz__metadata-row", "#metadata"],
    cardDur: ["ytd-thumbnail-overlay-time-status-renderer #text", "ytd-thumbnail-overlay-time-status-renderer", ".badge-shape-wiz__text", "span.ytd-thumbnail-overlay-time-status-renderer"],
    chapterPanel: ['ytd-engagement-panel-section-list-renderer[target-id="engagement-panel-macro-markers-description-chapters"]', 'ytd-engagement-panel-section-list-renderer[target-id="engagement-panel-structured-description"]'],
    transcriptBtn: ["ytd-video-description-transcript-section-renderer button", "button[aria-label*='transcript' i]", "ytd-button-renderer button[aria-label*='transcript' i]", "yt-button-view-model button[aria-label*='transcript' i]"],
    expandDesc: ["#description-inline-expander #expand", "tp-yt-paper-button#expand", "#expand"],
    seg: ["ytd-transcript-segment-renderer", "transcript-segment-view-model"],
  };
  const btn = {
    skip: [".ytp-skip-ad-button", ".ytp-ad-skip-button-modern", ".ytp-ad-skip-button", "button[id^='skip-button']", ".ytp-ad-skip-button-container button"],
    like: ["like-button-view-model button", "#segmented-like-button button", "ytd-toggle-button-renderer#button button", "button[aria-label^='like this video' i]"],
    dislike: ["dislike-button-view-model button", "#segmented-dislike-button button", "button[aria-label^='dislike this video' i]"],
    subscribe: ["ytd-watch-metadata #subscribe-button button", "#subscribe-button button", "yt-subscribe-button-view-model button", "ytd-subscribe-button-renderer button"],
    captions: [".ytp-subtitles-button"], theater: [".ytp-size-button"], miniplayer: [".ytp-miniplayer-button"],
    fullscreen: [".ytp-fullscreen-button"], next: [".ytp-next-button"], prev: [".ytp-prev-button"],
  };

  const isYT = () => /(^|\.)youtube\.com$|(^|\.)youtube-nocookie\.com$/.test(location.hostname);
  const needYT = () => { if (!isYT()) fail("unsupported", "that only works on YouTube", "Open a youtube.com tab."); };
  const videoId = () => {
    try {
      const u = new URL(location.href);
      return u.searchParams.get("v") || (u.pathname.match(/^\/(?:shorts|embed|live)\/([\w-]{6,})/) || [])[1] || "";
    } catch (e) { return ""; }
  };
  // The video the user is watching: on Shorts the old watch-page player stays in the page, hidden, and was picked
  // first (live 2026-12-21: "fast forward" moved an invisible video). Visible and playing wins, then visible, then the old picks.
  const mainVideo = () => {
    const area = (a, b) => b.clientWidth * b.clientHeight - a.clientWidth * a.clientHeight;
    const shown = deepAll("video", document, 30).filter((x) => x.clientWidth > 80 && x.clientHeight > 80 && visible(x));
    const playing = shown.filter((x) => !x.paused);
    if (playing.length) return playing.sort(area)[0];
    if (/^\/shorts\//.test(location.pathname) && shown.length) return shown.sort(area)[0];
    const v = pick(SEL.mainVideo);
    if (v && (visible(v) || !shown.length)) return v;
    return shown.sort(area)[0] || v || null;
  };
  const adShowing = () => { const p = pick(SEL.player); return !!(p && p.classList.contains("ad-showing")); };
  const firstVisible = (sels) => { for (const s of sels) { for (const e of document.querySelectorAll(s)) if (visible(e)) return e; } return null; };
  const press = (sels, what) => {
    const e = firstVisible(sels);
    if (!e) fail("not_visible", "no " + what + " button here", what === "skip ad" ? "There is no skippable ad right now." : "The page may have changed or the control is hidden.");
    e.click();
    return { ok: true, what };
  };

  // ---- chapters
  function chapters(v) {
    const seen = new Set(), out = [];
    const panel = pick(SEL.chapterPanel);
    for (const it of (panel || document).querySelectorAll("ytd-macro-markers-list-item-renderer")) {
      const title = txt(it.querySelector("h3.macro-markers, h4.macro-markers, h3, h4"));
      const ts = txt(it.querySelector("#time"));
      const t = parseTime(ts);
      if (!ts || isNaN(t) || seen.has(ts)) continue;
      seen.add(ts); out.push({ t, title });
    }
    if (out.length > 1) return out.sort((a, b) => a.t - b.t);
    // description timestamps: "0:00 Intro" lines, only trusted when they start at 0:00
    const d = pick(SEL.desc);
    if (d) {
      const found = [];
      const lines = String(d.innerText || d.textContent || "").split(/\r?\n/);
      for (const l of lines) {
        const m = l.match(/^\s*[-•]?\s*\(?((?:\d+:)?\d{1,2}:\d{2})\)?\s*[-–—:]?\s*(.+?)\s*$/);
        if (m) found.push({ t: parseTime(m[1]), title: clean(m[2]) });
      }
      if (found.length > 1 && found[0].t === 0 && found.every((c, i) => i === 0 || c.t > found[i - 1].t)) return found;
    }
    const segs = Array.from(document.querySelectorAll(".ytp-chapters-container .ytp-chapter-hover-container"));
    if (segs.length > 1 && v && isFinite(v.duration)) {
      const widths = segs.map((s) => s.getBoundingClientRect().width), total = widths.reduce((a, b) => a + b, 0);
      if (total > 0) { let acc = 0; return widths.map((w) => { const c = { t: acc / total * v.duration, title: "" }; acc += w; return c; }); }
    }
    return out;
  }
  const chapterText = (cs) => cs.map((c) => fmtTime(c.t) + " " + c.title);

  // ---- lists
  function cardOf(el) {
    const a = pick(SEL.cardLink, el);
    const href = a ? a.href || a.getAttribute("href") || "" : "";
    const titleEl = pick(SEL.cardTitle, el);
    const title = clean((titleEl && (titleEl.getAttribute("title") || titleEl.getAttribute("aria-label"))) || txt(titleEl) || (a && (a.getAttribute("title") || a.getAttribute("aria-label"))) || "");
    if (!href || !title) return null;
    const meta = pickAll(SEL.cardMeta, el);
    const type = /\/shorts\//.test(href) ? "short" : /[?&]list=/.test(href) && !/[?&]v=/.test(href) ? "playlist" : /\/(channel|@|c\/|user\/)/.test(href) ? "channel" : "video";
    const sponsored = !!(el.closest && el.closest("ytd-ad-slot-renderer, ytd-promoted-sparkles-web-renderer, ytd-display-ad-renderer")) || el.tagName.toLowerCase() === "ytd-ad-slot-renderer";
    return {
      type, title: clip(title, 140), url: href.split("&pp=")[0],
      channel: clip(txt(pick(SEL.cardChannel, el)), 60),
      meta: clip(meta.length ? txt(meta[0]) : "", 80),
      duration: txt(pick(SEL.cardDur, el)).replace(/\s+/g, ""),
      sponsored,
    };
  }
  function listItems(max) {
    const seen = new Set(), out = [];
    const nodes = deepAll(SEL.cards.join(","), document, 400);
    for (const el of nodes) {
      if (el.parentElement && el.parentElement.closest(SEL.cards.join(","))) continue;   // nested card renderers
      if (!visible(el)) continue;
      const c = cardOf(el);
      if (!c || seen.has(c.url)) continue;
      seen.add(c.url);
      if (c.sponsored) { out.push(c); continue; }
      out.push(c);
    }
    let n = 0;
    const items = out.map((c) => { const it = Object.assign({}, c); if (!c.sponsored) it.n = ++n; return it; });
    return items.slice(0, max);
  }

  // ---- transcript
  function jsonAt(s, start) {   // extract a balanced JSON array/object starting at s[start]
    const open = s[start], close = open === "[" ? "]" : "}";
    let d = 0, str = false, esc = false;
    for (let i = start; i < s.length; i++) {
      const c = s[i];
      if (str) { if (esc) esc = false; else if (c === "\\") esc = true; else if (c === '"') str = false; continue; }
      if (c === '"') str = true; else if (c === open) d++; else if (c === close && --d === 0) return s.slice(start, i + 1);
    }
    return null;
  }
  function captionTracks() {
    const vid = videoId();
    for (const sc of document.querySelectorAll("script")) {
      const s = sc.textContent || "";
      const k = s.indexOf('"captionTracks":');
      if (k < 0) continue;
      const own = s.match(/"videoDetails":\{"videoId":"([\w-]+)"/);
      if (vid && own && own[1] !== vid) continue;   // stale player response after in-app navigation
      const j = jsonAt(s, s.indexOf("[", k));
      if (!j) continue;
      try { return JSON.parse(j); } catch (e) { /* try next */ }
    }
    return [];
  }
  function pickTrack(tracks, lang) {
    const want = String(lang || "").toLowerCase();
    if (want) { const t = tracks.find((x) => String(x.languageCode || "").toLowerCase().startsWith(want)); if (t) return t; }
    const manual = tracks.filter((x) => x.kind !== "asr");
    const pref = (list) => list.find((x) => /^en/i.test(x.languageCode || "")) || list[0];
    return pref(manual.length ? manual : tracks);
  }
  async function transcriptViaApi(lang) {
    const tracks = captionTracks();
    if (!tracks.length) return null;
    const t = pickTrack(tracks, lang);
    if (!t || !t.baseUrl) return null;
    let url;
    try { url = new URL(t.baseUrl, location.href); } catch (e) { return null; }
    if (!/(^|\.)youtube\.com$/.test(url.hostname)) return null;   // never follow a caption url to another site
    url.searchParams.set("fmt", "json3");
    let data;
    try { const r = await fetch(url.href, { credentials: "include" }); if (!r.ok) return null; const body = await r.text(); if (!body) return null; data = JSON.parse(body); }
    catch (e) { return null; }
    const segments = [];
    for (const ev of data.events || []) {
      if (!ev.segs) continue;
      const text = clean(ev.segs.map((s) => s.utf8 || "").join(""));
      if (text) segments.push({ t: Math.round((ev.tStartMs || 0) / 100) / 10, text });
    }
    if (!segments.length) return null;
    return { source: "captions", lang: t.languageCode || "", auto: t.kind === "asr", segments };
  }
  function readSegments() {
    const out = [];
    for (const el of deepAll(SEL.seg.join(","), document, 5000)) {
      const ts = txt(el.querySelector(".segment-timestamp, .ytwTranscriptSegmentViewModelTimestamp, [class*='imestamp']"));
      const text = txt(el.querySelector(".segment-text, .yt-core-attributed-string, [class*='egmentText'], yt-formatted-string")) || "";
      const t = parseTime(ts);
      if (text) out.push({ t: isNaN(t) ? out.length ? out[out.length - 1].t : 0 : t, text });
    }
    return out;
  }
  async function transcriptViaPanel() {
    let segs = readSegments();
    if (!segs.length) {
      let b = firstVisible(SEL.transcriptBtn);
      if (!b) { const ex = firstVisible(SEL.expandDesc); if (ex) { ex.click(); b = await waitFor(() => firstVisible(SEL.transcriptBtn), 1500); } }
      if (!b) return null;
      b.click();
      await waitFor(() => readSegments().length, 4000, 150);
      segs = readSegments();
    }
    return segs.length ? { source: "panel", lang: "", auto: false, segments: segs } : null;
  }
  async function transcript(args) {
    needYT();
    const r = (await transcriptViaApi(args.lang)) || (await transcriptViaPanel());
    if (!r) fail("unsupported", "this video has no transcript I can read", "It may have captions turned off, be live, or be age restricted.");
    const maxChars = Math.max(500, Math.min(200000, Number(args.max_chars) || 30000));
    let text = "", used = 0;
    for (const s of r.segments) {
      const line = "[" + fmtTime(s.t) + "] " + s.text + "\n";
      if (text.length + line.length > maxChars) break;
      text += line; used++;
    }
    return { kind: "transcript", video_id: videoId(), source: r.source, lang: r.lang, auto_generated: r.auto, segments: r.segments.length, truncated: used < r.segments.length, text: text.trimEnd() };
  }

  // ---- the read
  R.register("youtube", async (args) => {
    needYT();
    const what = String(args.what || "auto").toLowerCase();
    const max = Math.max(1, Math.min(100, Number(args.max) || 20));
    const path = location.pathname;
    if (what === "transcript") return transcript(args);
    const onWatch = path === "/watch" || /^\/(shorts|live)\//.test(path);
    if (what === "chapters") { const cs = chapters(mainVideo()); return { kind: "chapters", video_id: videoId(), count: cs.length, chapters: chapterText(cs) }; }
    if (what === "results" || what === "list" || (what === "auto" && !onWatch)) {
      const items = listItems(max);
      const kind = path === "/results" ? "results" : path === "/" ? "home" : "list";
      return { kind, query: path === "/results" ? new URLSearchParams(location.search).get("search_query") || "" : undefined, count: items.length, items };
    }
    if (!onWatch && what !== "watch") fail("unsupported", "not a video page", "Open a video, or use what=results for lists.");
    const v = mainVideo();
    const infoEl = pick(SEL.info);
    const info = txt(infoEl);
    const meta = (n) => { const m = document.querySelector('meta[itemprop="' + n + '"]'); return m ? m.getAttribute("content") || "" : ""; };
    const cs = chapters(v);
    const now = v ? v.currentTime : 0;
    const cur = cs.filter((c) => c.t <= now + 0.5).pop();
    const title = txt(pick(SEL.title)) || clean(document.title.replace(/\s*-\s*YouTube$/, ""));
    const out = {
      kind: "watch", video_id: videoId(), title: clip(title, 200), channel: clip(txt(pick(SEL.channel)), 80),
      subscribers: txt(pick(SEL.subs)), info: clip(info, 160), views: (info.match(/([\d.,KMB]+)\s+views?/i) || [])[1] || meta("interactionCount"), published: meta("uploadDate") || (info.match(/(?:Premiered|Streamed live on|Streamed|Published)?\s*((?:\d+ \w+ ago)|(?:\w{3,9} \d{1,2}, \d{4})|(?:\d{1,2} \w{3,9} \d{4}))/) || [])[1] || "",
      description: clip(lines(pick(SEL.desc)) || (document.querySelector('meta[name="description"]') || {}).content || "", args.description_chars ? Number(args.description_chars) : 1500),
      chapters: chapterText(cs), chapter_now: cur ? cur.title : "",
      has_transcript: !!(captionTracks().length || firstVisible(SEL.transcriptBtn)),
      ad_playing: adShowing(),
    };
    if (v) Object.assign(out, { at: fmtTime(v.currentTime), duration: isFinite(v.duration) ? fmtTime(v.duration) : "live", live: !isFinite(v.duration), paused: v.paused, speed: v.playbackRate, muted: v.muted });
    if (args.related) out.related = listItems(Number(args.related) || 8);
    return out;
  });
  function lines(el) { return R.lines(el); }

  // ---- player controls
  R.register("video", async (args) => {
    const action = String(args.action || "status").toLowerCase();
    const value = args.value === undefined ? null : args.value;
    const v = mainVideo();
    const needV = () => { if (!v) fail("not_visible", "no video on this page", "Open the video page first."); return v; };
    const done = (o) => Object.assign({ ok: true }, o);
    switch (action) {
      case "status": {
        if (!v) return { ok: true, has_video: false };
        const cs = chapters(v), cur = cs.filter((c) => c.t <= v.currentTime + 0.5).pop();
        return done({ has_video: true, at: fmtTime(v.currentTime), duration: isFinite(v.duration) ? fmtTime(v.duration) : "live", paused: v.paused, speed: v.playbackRate, muted: v.muted, ad: adShowing(), chapter: cur ? cur.title : "", chapters: cs.length });
      }
      case "speed": { needV(); const r = value === "up" ? v.playbackRate + 0.25 : value === "down" ? v.playbackRate - 0.25 : Number(value); v.playbackRate = Math.max(0.25, Math.min(4, r || 1)); return done({ speed: v.playbackRate }); }
      case "seek": needV(); v.currentTime = Math.max(0, v.currentTime + Number(value === null ? 10 : value)); return done({ at: fmtTime(v.currentTime) });
      case "seek_to": {
        needV(); const t = typeof value === "string" && value.includes(":") ? parseTime(value) : Number(value || 0);
        if (!isFinite(t)) fail("bad_args", "seek_to needs seconds or h:mm:ss");
        v.currentTime = Math.max(0, t); return done({ at: fmtTime(v.currentTime) });
      }
      case "mute": needV(); v.muted = value === null ? !v.muted : !!value; return done({ muted: v.muted });
      case "chapters": return done({ chapters: chapterText(chapters(v)) });
      case "next_chapter": case "prev_chapter": case "chapter": {
        needV();
        const cs = chapters(v);
        if (cs.length < 2) fail("unsupported", "this video has no sections", "Only videos with chapters can jump by section.");
        const now = v.currentTime;
        let c;
        if (action === "next_chapter") c = cs.find((x) => x.t > now + 1);
        else if (action === "prev_chapter") {
          const cur = cs.filter((x) => x.t <= now + 0.5).pop();
          c = cur && now - cur.t > 3 ? cur : cs.filter((x) => x.t < (cur ? cur.t : now) - 0.5).pop() || cs[0];
        } else {
          const want = String(value || "").toLowerCase(), n = Number(want);
          if (n && n <= cs.length && String(n) === want) c = cs[n - 1];
          else {
            const stop = new Set(["the", "and", "about", "where", "with", "talk", "talks", "part", "section", "chapter", "bit", "they", "this", "that", "for", "how"]);
            const words = want.split(/\W+/).filter((w) => w.length > 1 && !stop.has(w));
            let best = 0;
            for (const x of cs) {
              const t = x.title.toLowerCase(), tw = t.split(/\W+/);
              const sc = words.reduce((a, w) => a + (tw.includes(w) ? 2 : t.includes(w) ? 1 : 0), 0) + (t.includes(want) && want ? 5 : 0) - tw.length * 0.01;
              if (sc > best) { best = sc; c = x; }
            }
          }
        }
        if (!c) fail(action === "next_chapter" ? "unsupported" : "not_visible", action === "next_chapter" ? "this is the last section" : "no section like that", "Say 'chapters' to list them.");
        v.currentTime = c.t + 0.05; if (v.paused) v.play().catch(() => {});
        return done({ title: c.title, at: fmtTime(c.t), index: cs.indexOf(c) + 1, of: cs.length });
      }
      case "play": case "pause": case "toggle": case "volume": case "fullscreen": case "pip": case "loop": case "restart": case "unmute": case "volume_up": case "volume_down": {
        const ns = globalThis.__nimbus.readers;
        const r = await ns.run("media", { action, value: args.value });
        if (!r.ok) fail(r.error.code, r.error.message, r.error.hint, r.error.retryable);
        return r.result;
      }
    }
    needYT();
    switch (action) {
      case "skip_ad": return press(btn.skip, "skip ad");
      case "like": return press(btn.like, "like");
      case "dislike": return press(btn.dislike, "dislike");
      case "subscribe": return press(btn.subscribe, "subscribe");
      case "captions": return press(btn.captions, "captions");
      case "theater": return press(btn.theater, "theater mode");
      case "miniplayer": return press(btn.miniplayer, "miniplayer");
      case "next": { const b = pick(btn.next); if (!b) fail("not_visible", "no next video here"); b.click(); return done({ what: "next video" }); }
      case "prev": { const b = pick(btn.prev); if (!b) fail("not_visible", "no previous video here"); b.click(); return done({ what: "previous video" }); }
      case "track": {
        const want = String(value || "").toLowerCase(), words = want.split(/\W+/).filter((w) => w.length > 1);
        let best = null, bs = 0;
        for (const it of document.querySelectorAll("ytd-playlist-panel-video-renderer")) {
          const t = txt(it.querySelector("#video-title")).toLowerCase();
          const sc = words.reduce((a, w) => a + (t.includes(w) ? 1 : 0), 0) + (want && t.includes(want) ? 3 : 0);
          if (sc > bs) { bs = sc; best = it; }
        }
        if (!best || bs < Math.max(1, Math.ceil(words.length / 2))) fail("not_visible", "no song like that in this playlist");
        (best.querySelector("a#wc-endpoint") || best.querySelector("a")).click();
        return done({ title: txt(best.querySelector("#video-title")) });
      }
    }
    fail("bad_args", "unknown video action " + action, "speed seek seek_to mute chapters chapter next_chapter prev_chapter skip_ad like dislike subscribe captions theater miniplayer next prev track play pause toggle status");
  });
})();
