// Fallback reader for any page: dispatches read_site to the right site reader by hostname, so ops/read.js
// injects one set of files and calls "site" with {site?, what?}. Registers "site".
(() => {
  const R = globalThis.__nimbus && globalThis.__nimbus.readers;
  if (!R) return;
  const { fail } = R;
  const detect = () => {
    const h = location.hostname, p = location.pathname;
    if (/(^|\.)youtube\.com$/.test(h)) return "youtube";
    if (h === "mail.google.com") return "gmail";
    if (h === "web.whatsapp.com") return "whatsapp";
    if (h === "docs.google.com" && /^\/document\//.test(p)) return "gdocs";
    return "";
  };
  R.register("site", async (args) => {
    const want = String(args.site || "auto").toLowerCase();
    const alias = { docs: "gdocs", "google-docs": "gdocs", googledocs: "gdocs", yt: "youtube", wa: "whatsapp", mail: "gmail" };
    const name = want === "auto" ? detect() : alias[want] || want;
    if (!name) fail("unsupported", "no special reader for " + location.hostname, "Use extract_text or state for ordinary pages. Readers: youtube, gmail, whatsapp, gdocs.");
    if (!["youtube", "gmail", "whatsapp", "gdocs"].includes(name)) fail("bad_args", "unknown site " + want, "youtube gmail whatsapp gdocs");
    const r = await R.run(name, args);
    if (!r.ok) fail(r.error.code, r.error.message, r.error.hint, r.error.retryable);
    return Object.assign({ site: name }, r.result);
  });
  R.detect = detect;
})();
