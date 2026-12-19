import test from "node:test";
import assert from "node:assert/strict";
import { open, ok } from "./helper.mjs";

const b64 = (s) => Buffer.from(s).toString("base64");
const pdf = { name: "cv.pdf", type: "application/pdf", data_base64: b64("%PDF-1.4 test") };

test("upload: sets the file on a file input and fires input and change", async () => {
  const t = await open("upload");
  const r = ok(await t.run("upload", { selector: "#doc", files: [pdf] }));
  assert.equal(r.via, "input");
  assert.equal(r.uploaded[0].name, "cv.pdf");
  assert.equal(r.uploaded[0].size, 13);
  assert.deepEqual(JSON.parse(JSON.stringify(t.win.__files)), [["cv.pdf"]]);
  t.close();
});

test("upload: enforces accept and multiple, ignore_accept overrides", async () => {
  const t = await open("upload");
  let r = await t.run("upload", { selector: "#doc", files: [{ name: "a.exe", type: "application/x-msdownload", data_base64: b64("MZ") }] });
  assert.equal(r.error.code, "bad_args");
  assert.match(r.error.message, /not an accepted type/);
  r = await t.run("upload", { selector: "#doc", files: [pdf, pdf] });
  assert.match(r.error.message, /one file/);
  ok(await t.run("upload", { selector: "#photos", files: [pdf, { ...pdf, name: "b.pdf" }] }));
  ok(await t.run("upload", { selector: "#doc", ignore_accept: true, files: [{ name: "a.exe", data_base64: b64("MZ") }] }));
  t.close();
});

test("upload: a label or wrapper resolves to its file input", async () => {
  const t = await open("upload");
  ok(await t.run("upload", { selector: "#fancy", files: [pdf] }));
  assert.equal(t.doc.getElementById("hidden-file").files.length, 1);
  t.close();
});

test("upload: a drop zone with no input gets drag events carrying the files", async () => {
  const t = await open("upload");
  t.doc.body.innerHTML = `<div id="dz" data-rect="20,20,300,100">Drop</div>`;
  t.win.eval(`window.__drops = []; const dz = document.getElementById('dz'); dz.addEventListener('dragover', e => e.preventDefault()); dz.addEventListener('drop', e => { e.preventDefault(); window.__drops.push([...(e.dataTransfer.files || [])].map(f => f.name)); })`);
  const r = ok(await t.run("upload", { selector: "#dz", files: [pdf] }));
  assert.equal(r.via, "drop");
  assert.deepEqual(JSON.parse(JSON.stringify(t.win.__drops)), [["cv.pdf"]]);
  t.close();
});

test("upload: no files, or several inputs without a target, are bad_args", async () => {
  const t = await open("upload");
  let r = await t.run("upload", { selector: "#doc", files: [] });
  assert.equal(r.error.code, "bad_args");
  r = await t.run("upload", { files: [pdf] });
  assert.equal(r.error.code, "bad_args");
  assert.match(r.error.message, /several/);
  t.close();
});

test("rect: scrolls the element into view and returns its box, dpr and viewport", async () => {
  const t = await open("long");
  t.doc.body.insertAdjacentHTML("beforeend", `<div id="card" data-rect="40,2500,300,120">Card</div>`);
  const r = ok(await t.run("rect", { selector: "#card" }));
  assert.equal(r.rect.width, 300);
  assert.equal(r.rect.height, 120);
  assert.ok(r.rect.y >= 0 && r.rect.y < 800);
  assert.deepEqual(r.viewport, [1280, 800]);
  assert.equal(r.dpr, 1);
  assert.equal(r.clipped, false);
  t.close();
});
