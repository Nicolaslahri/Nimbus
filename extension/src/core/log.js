// Tiny leveled logger with a ring buffer the popup can fetch ("logs" UI command). Never logs page text or tokens:
// callers pass short strings and ids only.

const LEVELS = { debug: 10, info: 20, warn: 30, error: 40 };

export function createLogger({ capacity = 300, level = "info", sink = globalThis.console, now = () => Date.now() } = {}) {
  const buf = [];
  let min = LEVELS[level] || 20;
  const fmt = (a) => a.map((x) => {
    if (typeof x === "string") return x;
    if (x instanceof Error) return x.message;
    try { return JSON.stringify(x); } catch (_) { return String(x); }
  }).join(" ").slice(0, 600);
  function write(lvl, args) {
    const entry = { t: now(), lvl, msg: fmt(args) };
    buf.push(entry);
    if (buf.length > capacity) buf.splice(0, buf.length - capacity);
    if (LEVELS[lvl] >= min && sink) {
      const fn = lvl === "debug" ? sink.debug : lvl === "info" ? sink.info : lvl === "warn" ? sink.warn : sink.error;
      try { fn && fn.call(sink, "[nimbus]", entry.msg); } catch (_) { /* ignore */ }
    }
  }
  const log = (...a) => write("info", a);
  log.debug = (...a) => write("debug", a);
  log.info = (...a) => write("info", a);
  log.warn = (...a) => write("warn", a);
  log.error = (...a) => write("error", a);
  log.entries = (n = 100) => buf.slice(-n);
  log.setLevel = (l) => { if (LEVELS[l]) min = LEVELS[l]; };
  return log;
}
