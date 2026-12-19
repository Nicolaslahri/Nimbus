// Generic <audio>/<video> control and status, any site. Shadow DOM aware. Registers reader "media".
(() => {
  const R = globalThis.__nimbus && globalThis.__nimbus.readers;
  if (!R) return;
  const { fail, deepAll, fmtTime, parseTime, clean } = R;

  function allMedia() { return deepAll("video, audio", document, 200); }
  function area(m) { return (m.clientWidth || 0) * (m.clientHeight || 0); }
  // best candidate: currently playing, then has a source and is longest-visible, then largest
  function score(m) {
    let s = 0;
    if (!m.paused && !m.ended) s += 1000;
    if (m.readyState > 0 || m.currentSrc) s += 100;
    if (isFinite(m.duration) && m.duration > 5) s += 50;
    if (m.tagName === "VIDEO") s += 20;
    return s + Math.min(area(m) / 10000, 19);
  }
  function best(opts) {
    const list = allMedia();
    if (!list.length) return null;
    return list.slice().sort((a, b) => score(b) - score(a))[0];
  }
  function status(m, count) {
    const dur = isFinite(m.duration) ? m.duration : null;
    const buf = m.buffered && m.buffered.length ? m.buffered.end(m.buffered.length - 1) : 0;
    const tracks = [];
    for (const t of Array.from(m.textTracks || [])) tracks.push({ kind: t.kind, label: t.label, lang: t.language, mode: t.mode });
    let src = "";
    try { src = m.currentSrc ? new URL(m.currentSrc, location.href).hostname : ""; } catch (e) { /* blob: etc */ }
    return {
      has_media: true, kind: m.tagName.toLowerCase(), count,
      paused: m.paused, playing: !m.paused && !m.ended && m.readyState > 2, ended: m.ended,
      at: fmtTime(m.currentTime), current: Math.round(m.currentTime * 10) / 10,
      duration: dur === null ? null : Math.round(dur * 10) / 10, duration_text: dur === null ? "live" : fmtTime(dur), live: dur === null,
      buffered_to: Math.round(buf), speed: m.playbackRate, volume: Math.round(m.volume * 100) / 100, muted: m.muted, loop: m.loop,
      fullscreen: !!document.fullscreenElement, pip: !!document.pictureInPictureElement,
      title: clean(document.title).slice(0, 120), src_host: src, tracks,
      _score: score(m),
    };
  }
  async function playSafe(m) {
    try { await m.play(); }
    catch (e) {
      if (e && e.name === "NotAllowedError") fail("internal", "the browser blocked playback until the page gets a click", "Click anywhere on the page first, then try again.", true);
      if (e && e.name === "NotSupportedError") fail("unsupported", "this media cannot be played", "");
      throw e;
    }
  }
  const num = (v, what) => { const n = Number(v); if (!isFinite(n)) fail("bad_args", what + " needs a number, got " + JSON.stringify(v)); return n; };

  R.register("media", async (args) => {
    const action = String(args.action || "status").toLowerCase();
    const list = allMedia();
    const m = best();
    if (action === "status") return m ? status(m, list.length) : { has_media: false, count: 0 };
    if (!m) fail("not_visible", "no video or audio on this page", "Open the page that plays it, or check other tabs.");
    const value = args.value;
    switch (action) {
      case "play": await playSafe(m); break;
      case "pause": m.pause(); break;
      case "toggle": if (m.paused) await playSafe(m); else m.pause(); break;
      case "mute": m.muted = true; break;
      case "unmute": m.muted = false; break;
      case "toggle_mute": m.muted = !m.muted; break;
      case "volume": {
        let v = num(value, "volume"); if (v > 1) v = v / 100;
        m.volume = Math.max(0, Math.min(1, v)); if (m.volume > 0) m.muted = false; break;
      }
      case "volume_up": m.volume = Math.min(1, m.volume + 0.1); m.muted = false; break;
      case "volume_down": m.volume = Math.max(0, m.volume - 0.1); break;
      case "speed": {
        let r = value === "up" ? m.playbackRate + 0.25 : value === "down" ? m.playbackRate - 0.25 : num(value, "speed");
        m.playbackRate = Math.max(0.25, Math.min(4, r || 1)); break;
      }
      case "seek": m.currentTime = Math.max(0, m.currentTime + num(value === undefined ? 10 : value, "seek")); break;
      case "seek_to": {
        const t = typeof value === "string" && value.includes(":") ? parseTime(value) : num(value, "seek_to");
        if (!isFinite(t)) fail("bad_args", "seek_to needs seconds or h:mm:ss");
        m.currentTime = Math.max(0, isFinite(m.duration) ? Math.min(t, m.duration) : t); break;
      }
      case "loop": m.loop = value === undefined ? !m.loop : !!value; break;
      case "restart": m.currentTime = 0; await playSafe(m); break;
      case "fullscreen": {
        if (document.fullscreenElement) await document.exitFullscreen();
        else if (m.requestFullscreen) await m.requestFullscreen().catch(() => fail("internal", "fullscreen was refused by the browser", "Needs a recent click on the page.", true));
        else fail("unsupported", "fullscreen is not available here");
        break;
      }
      case "pip": {
        if (document.pictureInPictureElement) await document.exitPictureInPicture();
        else if (m.requestPictureInPicture && m.tagName === "VIDEO") await m.requestPictureInPicture().catch(() => fail("internal", "picture-in-picture was refused", "Needs a recent click on the page.", true));
        else fail("unsupported", "picture-in-picture is not available for this media");
        break;
      }
      case "captions": {
        const ts = Array.from(m.textTracks || []).filter((t) => t.kind === "subtitles" || t.kind === "captions");
        if (!ts.length) fail("unsupported", "this media has no caption tracks of its own", "Site players keep captions outside the element; use the video op on YouTube.");
        const on = ts.some((t) => t.mode === "showing");
        ts.forEach((t, i) => { t.mode = value === undefined ? (on ? "disabled" : i === 0 ? "showing" : "disabled") : value ? (i === 0 ? "showing" : "disabled") : "disabled"; });
        break;
      }
      default: fail("bad_args", "unknown media action " + action, "play pause toggle status mute unmute toggle_mute volume speed seek seek_to loop restart fullscreen pip captions");
    }
    return status(m, list.length);
  });
})();
