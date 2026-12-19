#!/usr/bin/env node
// Manifest lint for Chrome Web Store readiness. No dependencies.
//   node lint-manifest.mjs [extensionDir] [--json] [--strict]
// Exit 1 on any error (or any warning with --strict).
import { readFileSync, existsSync, readdirSync, statSync } from 'node:fs';
import { join, resolve, dirname, extname, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ICON_SIZES = [16, 32, 48, 128];
const LIMITS = { name: 75, description: 132, justification: 1000 };
// Permissions that trigger extra review or cannot be justified for a page-assistant.
const DISALLOWED = ['debugger', 'nativeMessaging', 'cookies', 'history', 'webRequest', 'webRequestBlocking',
  'proxy', 'management', 'privacy', 'browsingData', 'identity', 'identity.email', 'pageCapture', 'tabCapture',
  'desktopCapture', 'clipboardRead', 'geolocation', 'bookmarks', 'topSites', 'contentSettings', 'vpnProvider',
  'enterprise.platformKeys', 'declarativeNetRequestFeedback', 'system.storage', 'unlimitedStorage'];
const KNOWN = new Set(['activeTab', 'alarms', 'clipboardWrite', 'contextMenus', 'declarativeNetRequest', 'downloads',
  'idle', 'notifications', 'offscreen', 'scripting', 'sidePanel', 'storage', 'tabs', 'webNavigation', 'windows',
  'tabGroups', 'commands', ...DISALLOWED]);
const MATCH_ALL = new Set(['<all_urls>', '*://*/*', 'http://*/*', 'https://*/*']);

export function pngSize(buf) {
  if (buf.length < 24 || buf.readUInt32BE(0) !== 0x89504e47 || buf.toString('ascii', 12, 16) !== 'IHDR') return null;
  return { w: buf.readUInt32BE(16), h: buf.readUInt32BE(20) };
}

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'test' || name === 'tests' || name === 'scripts' || name === 'store' || name.startsWith('.')) continue;
    const p = join(dir, name);
    const st = statSync(p);
    if (st.isDirectory()) walk(p, out); else out.push(p);
  }
  return out;
}

export function lint(dirArg) {
  const dir = resolve(dirArg || join(HERE, '..'));
  const errors = [];
  const warnings = [];
  const err = (m) => errors.push(m);
  const warn = (m) => warnings.push(m);
  const mpath = join(dir, 'manifest.json');
  if (!existsSync(mpath)) return { dir, errors: ['manifest.json not found in ' + dir], warnings };
  let m;
  try { m = JSON.parse(readFileSync(mpath, 'utf8')); } catch (e) { return { dir, errors: ['manifest.json is not valid JSON: ' + e.message], warnings }; }
  const exists = (rel, what) => { if (!existsSync(join(dir, rel))) err(`${what} points to a missing file: ${rel}`); };

  // basics
  if (m.manifest_version !== 3) err('manifest_version must be 3');
  if (!m.name || typeof m.name !== 'string') err('name is required'); else if (m.name.length > LIMITS.name) err(`name is over ${LIMITS.name} characters`);
  if (!m.description) err('description is required'); else if (m.description.length > LIMITS.description) err(`description is ${m.description.length} characters, store limit is ${LIMITS.description}`);
  if (!/^\d{1,5}(\.\d{1,5}){0,3}$/.test(m.version || '')) err('version must be 1 to 4 dot-separated integers');
  const minv = parseInt(m.minimum_chrome_version, 10);
  if (!m.minimum_chrome_version) warn('minimum_chrome_version is not set (design says 116)'); else if (!(minv >= 116)) warn(`minimum_chrome_version ${m.minimum_chrome_version} is below 116`);
  if (m.update_url) warn('update_url is set; the store rejects self-hosted update URLs');
  if (m.key) warn('manifest has a "key" (keeps the dev extension id stable); scripts/package.sh strips it from the store zip. After the first upload, pin the store-assigned id in the daemon.');

  // icons
  for (const [where, icons] of [['icons', m.icons], ['action.default_icon', m.action && m.action.default_icon]]) {
    if (!icons || typeof icons !== 'object') { (where === 'icons' ? err : warn)(`${where} missing`); continue; }
    for (const s of ICON_SIZES) {
      const rel = icons[s] || icons[String(s)];
      if (!rel) { (where === 'icons' ? err : warn)(`${where} has no ${s}px entry`); continue; }
      const p = join(dir, rel);
      if (!existsSync(p)) { err(`${where}[${s}] file missing: ${rel}`); continue; }
      const sz = pngSize(readFileSync(p));
      if (!sz) err(`${where}[${s}] is not a PNG: ${rel}`);
      else if (sz.w !== s || sz.h !== s) err(`${where}[${s}] is ${sz.w}x${sz.h}, expected ${s}x${s}: ${rel}`);
    }
  }

  // entry points
  const sw = m.background && m.background.service_worker;
  if (!sw) err('background.service_worker is required'); else exists(sw, 'background.service_worker');
  if (m.background && m.background.scripts) warn('background.scripts is not used by Chrome MV3 service workers');
  if (sw && m.background.type !== 'module') warn('background.type is not "module" but the design uses ES modules');
  if (m.action && m.action.default_popup) exists(m.action.default_popup, 'action.default_popup');
  if (m.options_page) exists(m.options_page, 'options_page');
  if (m.options_ui && m.options_ui.page) exists(m.options_ui.page, 'options_ui.page');
  if (!m.action) warn('no action: users get no toolbar popup');
  for (const [i, cs] of (m.content_scripts || []).entries()) {
    for (const f of [...(cs.js || []), ...(cs.css || [])]) exists(f, `content_scripts[${i}]`);
    for (const mt of cs.matches || []) if (MATCH_ALL.has(mt)) warn(`content_scripts[${i}] runs on all sites (${mt}); prefer on-demand scripting.executeScript`);
  }

  // security
  const csp = m.content_security_policy;
  const cspText = typeof csp === 'string' ? csp : JSON.stringify(csp || {});
  if (/unsafe-eval|unsafe-inline/.test(cspText)) err('content_security_policy allows unsafe-eval or unsafe-inline');
  if (/https?:\/\/(?!127\.0\.0\.1|localhost)/.test(cspText) && /script-src/.test(cspText)) err('content_security_policy allows remote script sources');
  if (m.externally_connectable) {
    const ec = m.externally_connectable;
    if ((ec.matches || []).some((x) => MATCH_ALL.has(x) || /^\*:/.test(x) || /\*:\/\/\*/.test(x))) err('externally_connectable matches too broadly');
    else warn('externally_connectable is set; permissions.json says it is not used');
  }
  for (const [i, w] of (m.web_accessible_resources || []).entries()) {
    if ((w.matches || []).some((x) => MATCH_ALL.has(x))) warn(`web_accessible_resources[${i}] is exposed to all sites (fingerprinting risk)`);
  }

  // permissions vs justifications
  let just = null;
  const jpath = join(dir, 'store', 'permissions.json');
  if (!existsSync(jpath)) err('store/permissions.json (justifications) not found');
  else { try { just = JSON.parse(readFileSync(jpath, 'utf8')); } catch (e) { err('store/permissions.json invalid: ' + e.message); } }
  const checkSet = (kind, declared, table) => {
    for (const p of declared) {
      if (!table || !(p in table)) err(`${kind} "${p}" has no justification in store/permissions.json`);
      else if (typeof table[p] !== 'string' || table[p].trim().length < 40) err(`${kind} "${p}" justification is too short`);
      else if (table[p].length > LIMITS.justification) err(`${kind} "${p}" justification is over ${LIMITS.justification} characters`);
    }
    for (const p of Object.keys(table || {})) if (!declared.includes(p)) warn(`justification for ${kind} "${p}" is stale (not declared in manifest)`);
  };
  const perms = m.permissions || [];
  const optPerms = m.optional_permissions || [];
  for (const p of [...perms, ...optPerms]) {
    if (p === 'debugger' && optPerms.includes(p) && !perms.includes(p)) warn('optional permission "debugger" is declared: it draws extra store review, keep the justification specific');
    else if (p === 'nativeMessaging' && optPerms.includes(p) && !perms.includes(p)) warn('optional permission "nativeMessaging" is declared (the opt-in wallet): never required at install, keep the justification specific');
    else if (DISALLOWED.includes(p)) err(`permission "${p}" is not allowed for this extension`);
    else if (!KNOWN.has(p)) warn(`unknown permission "${p}"`);
  }
  const dup = perms.filter((p) => optPerms.includes(p));
  if (dup.length) err(`permission declared both required and optional: ${dup.join(', ')}`);
  // activeTab is justified in the same table but it is only a "permission" entry.
  if (just) {
    checkSet('permission', [...perms, ...optPerms], just.permissions);
    const hosts = [...(m.host_permissions || [])];
    const optHosts = [...(m.optional_host_permissions || [])];
    for (const h of hosts) if (!(h in (just.host_permissions || {}))) err(`host permission "${h}" has no justification in store/permissions.json`);
    for (const h of optHosts) if (!(h in (just.optional_host_permissions || just.host_permissions || {}))) err(`optional host permission "${h}" has no justification in store/permissions.json`);
    for (const h of hosts) if (MATCH_ALL.has(h) && !optHosts.length) warn(`required broad host access (${h}); consider optional_host_permissions so users opt in`);
    for (const k of Object.keys(just.host_permissions || {})) if (![...hosts].includes(k) && !(just.optional_host_permissions && k in just.optional_host_permissions)) warn(`justification for host "${k}" is stale`);
    if (typeof just.remote_code !== 'string' || !/^no/i.test(just.remote_code)) err('permissions.json remote_code must be a "No..." statement');
  }
  if (perms.includes('tabs') && perms.includes('activeTab')) warn('tabs and activeTab are both required; activeTab is redundant with tabs plus host access');

  // remote code scan
  let files = [];
  try { files = walk(dir).filter((f) => ['.js', '.mjs', '.cjs', '.html'].includes(extname(f))); } catch { /* ignore */ }
  for (const f of files) {
    const rel = relative(dir, f);
    const txt = readFileSync(f, 'utf8');
    const code = txt.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1');
    if (/\beval\s*\(/.test(code)) err(`${rel}: uses eval()`);
    if (/\bnew\s+Function\s*\(/.test(code)) err(`${rel}: uses new Function()`);
    if (/\bimport\s*\(\s*['"`]https?:/.test(code) || /\bfrom\s+['"]https?:\/\//.test(code)) err(`${rel}: imports remote code`);
    if (extname(f) === '.html' && /<script[^>]+src=["']https?:\/\//i.test(txt)) err(`${rel}: loads a remote script`);
    if (extname(f) === '.html' && /<script(?![^>]*\bsrc=)[^>]*>\s*\S/i.test(txt)) err(`${rel}: has an inline script (blocked by MV3 CSP)`);
    if (/importScripts\s*\(\s*['"`]https?:/.test(code)) err(`${rel}: importScripts from a remote URL`);
    if (/WebAssembly\./.test(code)) warn(`${rel}: uses WebAssembly (needs wasm-unsafe-eval in CSP)`);
    if (/\bfetch\s*\(\s*['"`]https?:\/\/(?!127\.0\.0\.1|localhost)/.test(code)) warn(`${rel}: fetches a non-loopback URL; privacy policy says loopback only`);
    if (/new\s+WebSocket\s*\(\s*['"`]wss?:\/\/(?!127\.0\.0\.1|localhost)/.test(code)) err(`${rel}: opens a non-loopback WebSocket`);
  }
  return { dir, errors, warnings };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  const json = args.includes('--json');
  const strict = args.includes('--strict');
  const res = lint(args.find((a) => !a.startsWith('--')));
  if (json) console.log(JSON.stringify(res, null, 2));
  else {
    for (const w of res.warnings) console.log('warn  ' + w);
    for (const e of res.errors) console.log('error ' + e);
    console.log(`${res.errors.length} error(s), ${res.warnings.length} warning(s) in ${res.dir}`);
  }
  process.exit(res.errors.length || (strict && res.warnings.length) ? 1 : 0);
}
