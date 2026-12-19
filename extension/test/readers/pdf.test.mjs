import { test } from "node:test";
import assert from "node:assert/strict";
import zlib from "node:zlib";
import { extractPdfText } from "../../src/content/readers/pdf_text.js";

// Build small PDFs by hand. objs: array of {dict, stream?:Buffer}; object numbers start at 1.
function build(objs, root = 1) {
  const parts = [Buffer.from("%PDF-1.5\n%\xe2\xe3\xcf\xd3\n", "latin1")];
  objs.forEach((o, i) => {
    parts.push(Buffer.from(`${i + 1} 0 obj\n${o.dict}\n`, "latin1"));
    if (o.stream) parts.push(Buffer.from("stream\n", "latin1"), o.stream, Buffer.from("\nendstream\n", "latin1"));
    parts.push(Buffer.from("endobj\n", "latin1"));
  });
  parts.push(Buffer.from(`trailer\n<< /Root ${root} 0 R /Size ${objs.length + 1} >>\n%%EOF\n`, "latin1"));
  return new Uint8Array(Buffer.concat(parts));
}
const flate = (s) => zlib.deflateSync(Buffer.from(s, "latin1"));
const content = (text) => text;

function simple(pages, { compress = false, extra = [] } = {}) {
  // 1 catalog, 2 pages, 3 font, then per page: page obj + content obj
  const objs = [{ dict: "<< /Type /Catalog /Pages 2 0 R >>" }, null, { dict: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>" }];
  const kids = [];
  pages.forEach((c, i) => {
    const pn = 4 + i * 2, cn = pn + 1; kids.push(`${pn} 0 R`);
    objs.push({ dict: `<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 3 0 R >> >> /Contents ${cn} 0 R >>` });
    const body = compress ? flate(c) : Buffer.from(c, "latin1");
    objs.push({ dict: `<< /Length ${body.length}${compress ? " /Filter /FlateDecode" : ""} >>`, stream: body });
  });
  objs[1] = { dict: `<< /Type /Pages /Kids [${kids.join(" ")}] /Count ${pages.length} >>` };
  return build(objs.concat(extra));
}

test("plain text, TJ kerning gaps, lines by position, escapes", async () => {
  const c = "BT /F1 12 Tf 72 700 Td (Hello) Tj ( world) Tj 0 -14 Td [(Se) -20 (cond) -400 (line)] TJ 0 -14 Td (paren \\(x\\) \\101) Tj ET";
  const r = await extractPdfText(simple([c]));
  assert.equal(r.page_count, 1);
  assert.equal(r.pages[0].text, "Hello world\nSecond line\nparen (x) A");
});
test("compressed streams, several pages, page ranges", async () => {
  const pdf = simple(["BT 72 700 Td (one) Tj ET", "BT 72 700 Td (two) Tj ET", "BT 72 700 Td (three) Tj ET"], { compress: true });
  let r = await extractPdfText(pdf);
  assert.deepEqual(r.pages.map((p) => p.text), ["one", "two", "three"]);
  r = await extractPdfText(pdf, { pages: "2-3" });
  assert.deepEqual(r.pages.map((p) => [p.n, p.text]), [[2, "two"], [3, "three"]]);
  assert.equal(r.page_count, 3);
});
test("separate BT blocks on different lines break, same line join with a space", async () => {
  const r = await extractPdfText(simple(["BT 72 700 Td (a) Tj ET BT 120 700 Td (b) Tj ET BT 72 680 Td (c) Tj ET"]));
  assert.equal(r.pages[0].text, "a b\nc");
});
test("ToUnicode cmap with 2-byte codes (hex strings)", async () => {
  const cmap = "/CIDInit begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange 2 beginbfchar <0001> <0048> <0002> <0069> endbfchar 1 beginbfrange <0003> <0005> <0041> endbfrange endcmap";
  const cm = Buffer.from(cmap, "latin1");
  const objs = [
    { dict: "<< /Type /Catalog /Pages 2 0 R >>" },
    { dict: "<< /Type /Pages /Kids [4 0 R] /Count 1 >>" },
    { dict: "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H /ToUnicode 6 0 R >>" },
    { dict: "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>" },
    { dict: "<< /Length 60 >>", stream: Buffer.from("BT /F1 12 Tf 10 10 Td <00010002> Tj <000300040005> Tj ET", "latin1") },
    { dict: `<< /Length ${cm.length} >>`, stream: cm },
  ];
  const r = await extractPdfText(build(objs));
  assert.equal(r.pages[0].text, "HiABC");
});
test("page tree order beats object order; inherited resources", async () => {
  const objs = [
    { dict: "<< /Type /Catalog /Pages 2 0 R >>" },
    { dict: "<< /Type /Pages /Kids [5 0 R 4 0 R] /Count 2 /Resources << /Font << /F1 3 0 R >> >> >>" },
    { dict: "<< /Type /Font /Subtype /Type1 >>" },
    { dict: "<< /Type /Page /Parent 2 0 R /Contents 6 0 R >>" },
    { dict: "<< /Type /Page /Parent 2 0 R /Contents 7 0 R >>" },
    { dict: "<< /Length 30 >>", stream: Buffer.from("BT /F1 9 Tf 0 0 Td (second) Tj ET", "latin1") },
    { dict: "<< /Length 30 >>", stream: Buffer.from("BT /F1 9 Tf 0 0 Td (first) Tj ET", "latin1") },
  ];
  const r = await extractPdfText(build(objs));
  assert.deepEqual(r.pages.map((p) => p.text), ["first", "second"]);
});
test("object streams (modern files): page tree lives inside an ObjStm", async () => {
  const inner = ["<< /Type /Pages /Kids [4 0 R] /Count 1 >>", "<< /Type /Page /Parent 2 0 R /Resources << >> /Contents 5 0 R >>"];
  // objects 2 and 4 inside objstm 6; catalog 1 and content 5 plain
  const body = `2 0 4 ${inner[0].length + 1}\n${inner[0]}\n${inner[1]}`;
  const first = "2 0 4 " + (inner[0].length + 1) + "\n";
  const os = flate(body);
  const objs = [
    { dict: "<< /Type /Catalog /Pages 2 0 R >>" }, { dict: "null" }, { dict: "null" }, { dict: "null" },
    { dict: "<< /Length 25 >>", stream: Buffer.from("BT 0 0 Td (packed) Tj ET", "latin1") },
    { dict: `<< /Type /ObjStm /N 2 /First ${first.length} /Length ${os.length} /Filter /FlateDecode >>`, stream: os },
  ];
  const r = await extractPdfText(build(objs));
  assert.equal(r.pages[0].text, "packed");
});
test("encrypted, not-a-pdf and scanned (no text) PDFs", async () => {
  await assert.rejects(extractPdfText(new TextEncoder().encode("hello")), { code: "unsupported" });
  const enc = Buffer.from(Buffer.from(simple(["BT (x) Tj ET"])).toString("latin1").replace("/Size", "/Encrypt 9 0 R /Size"), "latin1");
  await assert.rejects(extractPdfText(new Uint8Array(enc)), { code: "unsupported", message: /password/ });
  const r = await extractPdfText(simple(["q 100 0 0 100 0 0 cm /Im0 Do Q"]));
  assert.equal(r.pages[0].text, "");
});
test("corrupt compressed stream is skipped, not fatal", async () => {
  const bad = Buffer.from("this is not deflate data at all");
  const objs = [{ dict: "<< /Type /Catalog /Pages 2 0 R >>" }, { dict: "<< /Type /Pages /Kids [3 0 R] /Count 1 >>" },
    { dict: "<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>" }, { dict: `<< /Length ${bad.length} /Filter /FlateDecode >>`, stream: bad }];
  const r = await extractPdfText(build(objs));
  assert.equal(r.pages[0].text, "");
});
