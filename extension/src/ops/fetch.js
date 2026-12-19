// Op: fetch. Hidden, read-only GET of a page with the browser's own cookies and region, for the web watcher.
// No tab is opened, the page's scripts do not run, and nothing is clicked or submitted. Only http and https.
import { makeError } from "./util.js";

let api = null;

async function opFetch(args) {
  const url = String((args && args.url) || "");
  if (!/^https?:\/\//i.test(url)) throw makeError(api, "bad_args", "only http and https pages", "pass a full http or https address");
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 20000);
  try {
    const r = await fetch(url, { credentials: "include", redirect: "follow", signal: ctl.signal, cache: "no-store" });
    const text = (await r.text()).slice(0, 2000000);
    return { status: r.status, url: r.url, text };
  } finally { clearTimeout(timer); }
}

export function register(a) {
  api = a;
  a.registerOp("fetch", opFetch, { kind: "read", needsTab: false, frames: false });
}
