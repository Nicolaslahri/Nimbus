// Minimal PDF text extractor, no dependencies. ES module (imported by ops/read.js in the service worker, not
// injected into pages). Handles: classic and compressed (object stream) files, FlateDecode content streams,
// ToUnicode maps, Tj/TJ/'/" operators, reading order by line position. Does not handle: encryption, scanned
// pages (no text layer), LZW/ASCII85 streams, Type3 fonts without ToUnicode. Those produce empty pages and the
// caller says so rather than guessing.

const LATIN1_CHUNK = 0x8000;
export function latin1(u8) {
  let s = "";
  for (let i = 0; i < u8.length; i += LATIN1_CHUNK) s += String.fromCharCode.apply(null, u8.subarray(i, i + LATIN1_CHUNK));
  return s;
}
function bytesOf(str) { const u = new Uint8Array(str.length); for (let i = 0; i < str.length; i++) u[i] = str.charCodeAt(i) & 255; return u; }

async function inflate(u8) {
  try {
    const ds = new DecompressionStream("deflate");
    const w = ds.writable.getWriter();
    w.write(u8).catch(() => {}); w.close().catch(() => {});
    return new Uint8Array(await new Response(ds.readable).arrayBuffer());
  } catch (e) { return null; }
}

// ---- dictionary helpers (on raw text)
function balanced(s, i, open, close) {
  let d = 0;
  for (let k = i; k < s.length; k++) {
    if (s[k] === "(") { k = skipString(s, k); continue; }
    if (s.startsWith(open, k)) { d++; k += open.length - 1; }
    else if (s.startsWith(close, k)) { d--; k += close.length - 1; if (d === 0) return k + 1; }
  }
  return s.length;
}
function skipString(s, i) {
  let d = 0;
  for (let k = i; k < s.length; k++) {
    const c = s[k];
    if (c === "\\") k++;
    else if (c === "(") d++;
    else if (c === ")" && --d === 0) return k;
  }
  return s.length;
}
// value of /Key in a dict string: "n g R" | "<<...>>" | "[...]" | a name | a number
export function dictGet(dict, key) {
  const re = new RegExp("/" + key + "(?![A-Za-z0-9_.-])\\s*");
  const m = re.exec(dict);
  if (!m) return null;
  const i = m.index + m[0].length;
  const c = dict[i];
  if (dict.startsWith("<<", i)) return dict.slice(i, balanced(dict, i, "<<", ">>"));
  if (c === "[") return dict.slice(i, balanced(dict, i, "[", "]"));
  const ref = /^(\d+)\s+(\d+)\s+R\b/.exec(dict.slice(i, i + 24));
  if (ref) return ref[0];
  const tok = /^\/?[^\s/<>\[\]()]+/.exec(dict.slice(i, i + 200));
  return tok ? tok[0] : null;
}
const refNum = (v) => { const m = v && /^(\d+)\s+\d+\s+R/.exec(v); return m ? Number(m[1]) : 0; };
const refsIn = (v) => { const out = []; const re = /(\d+)\s+\d+\s+R/g; let m; while (v && (m = re.exec(v))) out.push(Number(m[1])); return out; };

// ---- object table
async function loadObjects(s, u8) {
  const objs = new Map();   // num -> {dict, start, end} (stream bytes are s[start,end))
  const re = /(\d+)\s+(\d+)\s+obj\b/g;
  let m;
  while ((m = re.exec(s))) {
    const num = Number(m[1]);
    const hdrEnd = m.index + m[0].length;
    const endobj = s.indexOf("endobj", hdrEnd);
    const stream = s.indexOf("stream", hdrEnd);
    let dict, next;
    if (stream !== -1 && (endobj === -1 || stream < endobj) && /(>>|\s)$/.test(s.slice(Math.max(hdrEnd, stream - 3), stream))) {
      dict = s.slice(hdrEnd, stream);
      let a = stream + 6;
      if (s[a] === "\r") a++;
      if (s[a] === "\n") a++;
      let b = -1;
      const len = Number((dictGet(dict, "Length") || "").match(/^\d+$/) || NaN);
      if (isFinite(len) && /^\s*endstream/.test(s.slice(a + len, a + len + 12))) b = a + len;
      else { b = s.indexOf("endstream", a); if (b === -1) b = s.length; else { if (s[b - 1] === "\n") b--; if (s[b - 1] === "\r") b--; } }
      objs.set(num, { dict, start: a, end: b });
      next = s.indexOf("endobj", b);
      next = next === -1 ? b : next + 6;
    } else {
      const end = endobj === -1 ? s.length : endobj;
      objs.set(num, { dict: s.slice(hdrEnd, end), start: -1, end: -1 });
      next = end;
    }
    re.lastIndex = next;
  }
  // object streams hold the rest (page tree and fonts in modern files)
  for (const [num, o] of Array.from(objs)) {
    if (o.start < 0 || !/\/Type\s*\/ObjStm/.test(o.dict)) continue;
    const data = await streamBytes(s, u8, o);
    if (!data) continue;
    const t = latin1(data);
    const n = Number(dictGet(o.dict, "N")), first = Number(dictGet(o.dict, "First"));
    if (!n || !first) continue;
    const head = t.slice(0, first).trim().split(/\s+/).map(Number);
    for (let k = 0; k < n; k++) {
      const on = head[k * 2], off = head[k * 2 + 1];
      const nextOff = k + 1 < n ? head[(k + 1) * 2 + 1] : t.length - first;
      if (!isFinite(on) || objs.has(on) && objs.get(on).start >= 0) continue;
      objs.set(on, { dict: t.slice(first + off, first + nextOff), start: -1, end: -1 });
    }
  }
  return objs;
}
async function streamBytes(s, u8, o) {
  if (!o || o.start < 0) return null;
  const raw = u8.subarray(o.start, o.end);
  const f = dictGet(o.dict, "Filter") || "";
  if (!f) return raw;
  const filters = f.match(/[A-Za-z0-9]+/g) || [];
  if (filters.length === 1 && /^(FlateDecode|Fl)$/.test(filters[0])) {
    const out = await inflate(raw);
    return out ? undoPredictor(out, o.dict) : null;
  }
  return null;   // LZW, ASCII85, DCT and friends: not text we can read
}
function undoPredictor(data, dict) {
  const parms = dictGet(dict, "DecodeParms") || "";
  const pred = Number(dictGet(parms, "Predictor") || 1);
  if (pred < 10) return data;
  const cols = Number(dictGet(parms, "Columns") || 1), colors = Number(dictGet(parms, "Colors") || 1), bpc = Number(dictGet(parms, "BitsPerComponent") || 8);
  const bpp = Math.max(1, Math.ceil(colors * bpc / 8)), row = Math.ceil(colors * bpc * cols / 8);
  const rows = Math.floor(data.length / (row + 1));
  const out = new Uint8Array(rows * row);
  for (let r = 0; r < rows; r++) {
    const ft = data[r * (row + 1)];
    for (let i = 0; i < row; i++) {
      const x = data[r * (row + 1) + 1 + i];
      const a = i >= bpp ? out[r * row + i - bpp] : 0, b = r ? out[(r - 1) * row + i] : 0, c = r && i >= bpp ? out[(r - 1) * row + i - bpp] : 0;
      let v = x;
      if (ft === 1) v = x + a; else if (ft === 2) v = x + b; else if (ft === 3) v = x + ((a + b) >> 1);
      else if (ft === 4) { const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c); v = x + (pa <= pb && pa <= pc ? a : pb <= pc ? b : c); }
      out[r * row + i] = v & 255;
    }
  }
  return out;
}

// ---- ToUnicode
function hexToStr(h) {   // UTF-16BE hex -> string
  h = h.replace(/\s+/g, ""); if (h.length % 4) h = h.padStart(h.length + (4 - h.length % 4), "0");
  let out = "";
  for (let i = 0; i < h.length; i += 4) out += String.fromCharCode(parseInt(h.slice(i, i + 4), 16));
  return out;
}
function parseCMap(t) {
  const map = new Map();
  let width = 1;
  for (const m of t.matchAll(/begincodespacerange([\s\S]*?)endcodespacerange/g)) {
    const h = /<([0-9a-fA-F]+)>/.exec(m[1]); if (h) width = Math.max(width, h[1].length / 2);
  }
  for (const m of t.matchAll(/beginbfchar([\s\S]*?)endbfchar/g)) {
    for (const p of m[1].matchAll(/<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>/g)) map.set(parseInt(p[1], 16), hexToStr(p[2]));
  }
  for (const m of t.matchAll(/beginbfrange([\s\S]*?)endbfrange/g)) {
    for (const p of m[1].matchAll(/<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*(<[0-9a-fA-F]+>|\[[^\]]*\])/g)) {
      const lo = parseInt(p[1], 16), hi = Math.min(parseInt(p[2], 16), lo + 65535);
      if (p[3][0] === "[") { const arr = Array.from(p[3].matchAll(/<([0-9a-fA-F]+)>/g)); for (let c = lo; c <= hi && c - lo < arr.length; c++) map.set(c, hexToStr(arr[c - lo][1])); }
      else { const base = hexToStr(p[3].slice(1, -1)); for (let c = lo; c <= hi; c++) { const last = base.charCodeAt(base.length - 1) + (c - lo); map.set(c, base.slice(0, -1) + String.fromCharCode(last)); } }
    }
  }
  return { map, width };
}

// ---- content stream
function* tokens(t) {
  let i = 0; const n = t.length;
  while (i < n) {
    const c = t[i];
    if (c <= " ") { i++; continue; }
    if (c === "%") { while (i < n && t[i] !== "\n" && t[i] !== "\r") i++; continue; }
    if (c === "(") {
      const bytes = []; let d = 0; i++; d = 1;
      while (i < n && d) {
        let ch = t[i];
        if (ch === "\\") {
          ch = t[++i];
          if (ch >= "0" && ch <= "7") { let o = ch; while (o.length < 3 && t[i + 1] >= "0" && t[i + 1] <= "7") o += t[++i]; bytes.push(parseInt(o, 8) & 255); }
          else if (ch === "n") bytes.push(10); else if (ch === "r") bytes.push(13); else if (ch === "t") bytes.push(9);
          else if (ch === "b") bytes.push(8); else if (ch === "f") bytes.push(12);
          else if (ch === "\n") { /* line continuation */ } else if (ch === "\r") { if (t[i + 1] === "\n") i++; }
          else bytes.push(ch.charCodeAt(0) & 255);
        } else if (ch === "(") { d++; bytes.push(40); }
        else if (ch === ")") { if (--d) bytes.push(41); }
        else bytes.push(ch.charCodeAt(0) & 255);
        i++;
      }
      yield { s: bytes }; continue;
    }
    if (c === "<" && t[i + 1] !== "<") {
      const e = t.indexOf(">", i); let h = t.slice(i + 1, e === -1 ? n : e).replace(/[^0-9a-fA-F]/g, ""); if (h.length % 2) h += "0";
      const bytes = []; for (let k = 0; k < h.length; k += 2) bytes.push(parseInt(h.slice(k, k + 2), 16));
      i = e === -1 ? n : e + 1; yield { s: bytes }; continue;
    }
    if (c === "[") { yield { op: "[" }; i++; continue; }
    if (c === "]") { yield { op: "]" }; i++; continue; }
    if (c === "<" || c === ">") { i += t[i + 1] === c ? 2 : 1; continue; }
    if (c === "/") { let k = i + 1; while (k < n && !/[\s\/\[\]<>()%]/.test(t[k])) k++; yield { name: t.slice(i + 1, k) }; i = k; continue; }
    let k = i; while (k < n && !/[\s\/\[\]<>()%]/.test(t[k])) k++;
    if (k === i) { i++; continue; }
    const w = t.slice(i, k); i = k;
    if (/^[-+]?(\d+\.?\d*|\.\d+)$/.test(w)) yield { num: Number(w) }; else yield { op: w };
  }
}

function decodeBytes(bytes, font) {
  if (font && font.cmap) {
    const w = font.cmap.width, m = font.cmap.map; let out = "";
    for (let i = 0; i < bytes.length; i += w) {
      let code = 0; for (let k = 0; k < w; k++) code = code * 256 + (bytes[i + k] || 0);
      const u = m.get(code); out += u !== undefined ? u : w === 1 && code >= 32 ? String.fromCharCode(code) : "";
    }
    return out;
  }
  if (font && font.twoByte) { let o = ""; for (let i = 0; i + 1 < bytes.length; i += 2) { const c = bytes[i] * 256 + bytes[i + 1]; o += c >= 32 ? String.fromCharCode(c) : ""; } return o; }
  let o = ""; for (const b of bytes) o += b === 0 ? "" : String.fromCharCode(b);
  return o;
}

function readContent(t, fonts) {
  let out = "", font = null, y = 0, lastY = null, leading = 0, gap = false;
  const st = [];
  const show = (bytes) => {
    const s = decodeBytes(bytes, font);
    if (!s) return;
    if (lastY !== null && Math.abs(y - lastY) > 1) out = out.replace(/[ \t]+$/, "") + "\n";
    else if (gap && out && !/[\s]$/.test(out) && !/^\s/.test(s)) out += " ";
    gap = false; lastY = y; out += s;
  };
  const nl = () => { y -= leading; };
  const arr = [];
  let inArr = false;
  for (const tk of tokens(t)) {
    if (tk.op === "[") { inArr = true; arr.length = 0; continue; }
    if (tk.op === "]") { inArr = false; st.push({ arr: arr.slice() }); continue; }
    if (inArr) { arr.push(tk); continue; }
    if (!tk.op) { st.push(tk); if (st.length > 64) st.shift(); continue; }
    const a = st;
    switch (tk.op) {
      case "BT": y = 0; gap = true; break;
      case "Tf": { const nm = a[a.length - 2]; font = nm && nm.name !== undefined ? fonts[nm.name] || null : null; break; }
      case "TL": leading = (a[a.length - 1] || {}).num || 0; break;
      case "Td": { const ty = (a[a.length - 1] || {}).num || 0; y += ty; gap = true; break; }
      case "TD": { const ty = (a[a.length - 1] || {}).num || 0; y += ty; leading = -ty; gap = true; break; }
      case "Tm": { y = (a[a.length - 1] || {}).num || 0; gap = true; break; }
      case "T*": nl(); break;
      case "Tj": { const s = a[a.length - 1]; if (s && s.s) show(s.s); break; }
      case "'": { nl(); const s = a[a.length - 1]; if (s && s.s) show(s.s); break; }
      case '"': { nl(); const s = a[a.length - 1]; if (s && s.s) show(s.s); break; }
      case "TJ": {
        const l = a[a.length - 1];
        if (l && l.arr) for (const e of l.arr) { if (e.s) show(e.s); else if (e.num !== undefined && e.num < -250) gap = true; }
        break;
      }
      default: break;
    }
    st.length = 0;
  }
  return out;
}

function pageRange(spec, total) {
  if (!spec) return null;
  const set = new Set();
  for (const part of String(spec).split(",")) {
    const m = /^\s*(\d+)\s*(?:-\s*(\d+))?\s*$/.exec(part);
    if (!m) continue;
    const a = Number(m[1]), b = m[2] ? Number(m[2]) : a;
    for (let p = a; p <= Math.min(b, total); p++) set.add(p);
  }
  return set.size ? set : null;
}

// bytes: Uint8Array. opts: {pages:"1-3,7", max_chars, max_pages}
export async function extractPdfText(bytes, opts = {}) {
  if (!(bytes instanceof Uint8Array)) bytes = new Uint8Array(bytes);
  const head = latin1(bytes.subarray(0, 1024));
  if (!/%PDF-/.test(head)) throw Object.assign(new Error("not a PDF file"), { code: "unsupported" });
  const s = latin1(bytes);
  if (/\/Encrypt\s+(\d+\s+\d+\s+R|<<)/.test(s)) throw Object.assign(new Error("this PDF is password protected"), { code: "unsupported" });
  const objs = await loadObjects(s, bytes);
  const get = (n) => objs.get(n);

  // page order from the tree
  const pagesNums = [];
  const seen = new Set();
  const walk = (n) => {
    if (seen.has(n)) return; seen.add(n);
    const o = get(n); if (!o) return;
    if (/\/Type\s*\/Pages\b/.test(o.dict) || (dictGet(o.dict, "Kids") && !/\/Type\s*\/Page\b/.test(o.dict))) refsIn(dictGet(o.dict, "Kids")).forEach(walk);
    else if (/\/Type\s*\/Page\b/.test(o.dict)) pagesNums.push(n);
  };
  const rootRef = /\/Root\s+(\d+)\s+\d+\s+R/.exec(s);
  if (rootRef) { const root = get(Number(rootRef[1])); if (root) walk(refNum(dictGet(root.dict, "Pages"))); }
  if (!pagesNums.length) for (const [n, o] of objs) if (/\/Type\s*\/Page\b/.test(o.dict)) pagesNums.push(n);
  if (!rootRef || !pagesNums.length) pagesNums.sort((a, b) => a - b);

  const fontCache = new Map();
  const loadFont = async (n) => {
    if (fontCache.has(n)) return fontCache.get(n);
    const o = get(n); const f = { cmap: null, twoByte: false };
    fontCache.set(n, f);
    if (!o) return f;
    f.twoByte = /\/Subtype\s*\/Type0/.test(o.dict) || /Identity-H/.test(o.dict);
    const tu = refNum(dictGet(o.dict, "ToUnicode"));
    if (tu && get(tu)) { const b = await streamBytes(s, bytes, get(tu)); if (b) { const c = parseCMap(latin1(b)); if (c.map.size) f.cmap = c; } }
    return f;
  };
  const inherited = (o, key) => {
    for (let o2 = o, hops = 0; o2 && hops < 8; hops++) {
      const v = dictGet(o2.dict, key); if (v) return v;
      const p = refNum(dictGet(o2.dict, "Parent")); o2 = p ? get(p) : null;
    }
    return null;
  };
  const maxPages = Math.max(1, Math.min(Number(opts.max_pages) || 200, 1000));
  const want = pageRange(opts.pages, pagesNums.length);
  const out = [];
  for (let i = 0; i < pagesNums.length && out.length < maxPages; i++) {
    if (want && !want.has(i + 1)) continue;
    const po = get(pagesNums[i]);
    let res = inherited(po, "Resources") || "";
    if (refNum(res) && get(refNum(res))) res = get(refNum(res)).dict;
    let fd = dictGet(res, "Font") || "";
    if (refNum(fd) && get(refNum(fd))) fd = get(refNum(fd)).dict;
    const fonts = {};
    for (const m of fd.matchAll(/\/([^\s/<>\[\]()]+)\s*(\d+)\s+\d+\s+R/g)) fonts[m[1]] = await loadFont(Number(m[2]));
    const cv = dictGet(po.dict, "Contents") || "";
    let text = "";
    for (const cn of refsIn(cv)) {
      const co = get(cn); if (!co) continue;
      const b = await streamBytes(s, bytes, co);
      if (b) text += readContent(latin1(b), fonts) + "\n";
    }
    text = text.split("\n").map((l) => l.replace(/\s+/g, " ").trim()).filter((l, k, arr) => l || (k && arr[k - 1])).join("\n").trim();
    out.push({ n: i + 1, text });
  }
  return { page_count: pagesNums.length, pages: out };
}
