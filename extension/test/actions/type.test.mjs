import test from "node:test";
import assert from "node:assert/strict";
import { open, ok } from "./helper.mjs";

test("type: per-key events in order, native setter value, change fired, reports verified", async () => {
  const t = await open("forms");
  t.log("keydown", "keypress", "beforeinput", "input", "keyup", "change");
  const r = ok(await t.run("type", { selector: "#name", text: "Ab" }));
  assert.equal(t.doc.getElementById("name").value, "Ab");
  assert.equal(r.typed, 2);
  assert.equal(r.verified, true);
  assert.equal(r.mode, "keys");
  const seq = t.ev().map((e) => e[0]).join(",");
  assert.equal(seq, "keydown,keypress,beforeinput,input,keyup,keydown,keypress,beforeinput,input,keyup,change");
  t.close();
});

test("type: a React-style tracker only sees changes made through the native setter plus an input event", async () => {
  const t = await open("forms");
  t.win.eval(`(() => {
    const el = document.getElementById('name'); let tracked = '';
    Object.defineProperty(el, 'value', { configurable: true, get() { return Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').get.call(this); }, set(v) { tracked = 'instance-setter'; Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(this, v); } });
    window.__seen = []; el.addEventListener('input', () => window.__seen.push([el.value, tracked]));
  })()`);
  ok(await t.run("type", { selector: "#name", text: "hello" }));
  const seen = JSON.parse(JSON.stringify(t.win.__seen));
  assert.equal(seen.at(-1)[0], "hello");
  assert.equal(seen.at(-1)[1], "", "the instance setter (React's tracker) must be bypassed");
  t.close();
});

test("type: replaces by default, appends with mode:append, clears with empty text", async () => {
  const t = await open("forms");
  ok(await t.run("type", { selector: "#name", text: "one" }));
  ok(await t.run("type", { selector: "#name", text: "two" }));
  assert.equal(t.doc.getElementById("name").value, "two");
  ok(await t.run("type", { selector: "#name", text: "+three", mode: "append" }));
  assert.equal(t.doc.getElementById("name").value, "two+three");
  ok(await t.run("type", { selector: "#name", text: "", clear: true }));
  assert.equal(t.doc.getElementById("name").value, "");
  t.close();
});

test("type: long text goes in one beforeinput/input pair (fast path)", async () => {
  const t = await open("forms");
  t.log("input", "keydown");
  const text = "x".repeat(200);
  const r = ok(await t.run("type", { selector: "#msg", text }));
  assert.equal(r.mode, "bulk");
  assert.equal(t.doc.getElementById("msg").value, text);
  assert.equal(t.ev().filter((e) => e[0] === "input").length, 1);
  t.close();
});

test("type: textarea keeps newlines; maxlength truncates and says so", async () => {
  const t = await open("forms");
  ok(await t.run("type", { selector: "#msg", text: "a\nb" }));
  assert.equal(t.doc.getElementById("msg").value, "a\nb");
  t.doc.getElementById("name").setAttribute("maxlength", "3");
  const r = ok(await t.run("type", { selector: "#name", text: "abcdef" }));
  assert.equal(t.doc.getElementById("name").value, "abc");
  assert.equal(r.truncated_to, 3);
  t.close();
});

test("type: password and card fields are refused, nothing is typed", async () => {
  const t = await open("forms");
  let r = await t.run("type", { selector: "#pw", text: "hunter2" });
  assert.equal(r.ok, false);
  assert.equal(r.error.code, "blocked_by_policy");
  assert.equal(t.doc.getElementById("pw").value, "");
  t.doc.getElementById("name").setAttribute("autocomplete", "cc-number");
  r = await t.run("type", { selector: "#name", text: "4111" });
  assert.equal(r.error.code, "blocked_by_policy");
  r = await t.run("key", { selector: "#pw", key: "a" });
  assert.equal(r.error.code, "blocked_by_policy");
  t.close();
});

test("type: extra guards registered by other parts can veto", async () => {
  const t = await open("forms");
  t.win.eval(`globalThis.__nimbus.actions.guards.push((action, el) => el.name === 'phone' ? { code: 'blocked_by_policy', message: 'no phones' } : null)`);
  const r = await t.run("type", { selector: "input[name=phone]", text: "123" });
  assert.equal(r.error.code, "blocked_by_policy");
  assert.equal(r.error.message, "no phones");
  t.close();
});

test("type: refuses non-text targets with a useful hint", async () => {
  const t = await open("forms");
  let r = await t.run("type", { selector: "input[name=news]", text: "x" });
  assert.equal(r.error.code, "bad_args");
  assert.match(r.error.hint, /click/i);
  r = await t.run("type", { selector: "#fake-button", text: "x" });
  assert.equal(r.error.code, "bad_args");
  r = await t.run("type", { text: "x" });
  assert.equal(r.error.code, "bad_args");
  t.close();
});

test("type: types into the focused element when none is named; wrapper div resolves to the inner field", async () => {
  const t = await open("forms");
  t.doc.getElementById("name").focus();
  ok(await t.run("type", { text: "focused" }));
  assert.equal(t.doc.getElementById("name").value, "focused");
  t.doc.body.insertAdjacentHTML("beforeend", `<div id="wrap" data-rect="20,500,300,40"><input id="inner" aria-label="Inner"></div>`);
  ok(await t.run("type", { selector: "#wrap", text: "via wrapper" }));
  assert.equal(t.doc.getElementById("inner").value, "via wrapper");
  t.close();
});

test("type: enter submits the form (page handler runs) and reports it", async () => {
  const t = await open("forms");
  const r = ok(await t.run("type", { selector: "#name", text: "Ann", enter: true }));
  assert.ok(r.enter);
  assert.equal(t.win.__submitted.length, 1);
  assert.equal(t.win.__submitted[0].name, "Ann");
  t.close();
});

test("type: a page that cancels beforeinput (its own editor) is reported, not forced", async () => {
  const t = await open("forms");
  t.win.eval(`document.getElementById('name').addEventListener('beforeinput', e => e.preventDefault())`);
  const r = ok(await t.run("type", { selector: "#name", text: "ab" }));
  assert.equal(r.page_cancelled, 2);
  t.close();
});

test("type: contenteditable rich editor gets beforeinput and the text", async () => {
  const t = await open("editor");
  const r = ok(await t.run("type", { selector: "#editor", text: "Hello\nWorld" }));
  assert.equal(r.verified, true);
  const text = t.doc.getElementById("editor").textContent;
  assert.match(text, /Hello/);
  assert.match(text, /World/);
  const types = JSON.parse(JSON.stringify(t.win.__beforeinput)).map((b) => b.type);
  assert.ok(types.includes("insertText"));
  assert.ok(types.includes("insertParagraph"));
  t.close();
});

test("type: contenteditable replace vs append", async () => {
  const t = await open("editor");
  ok(await t.run("type", { selector: "#editor", text: "first" }));
  ok(await t.run("type", { selector: "#editor", text: "second" }));
  assert.doesNotMatch(t.doc.getElementById("editor").textContent, /first/);
  ok(await t.run("type", { selector: "#editor", text: " more", mode: "append" }));
  assert.match(t.doc.getElementById("editor").textContent, /second more/);
  t.close();
});

test("type: readonly and disabled fields are refused", async () => {
  const t = await open("forms");
  t.doc.getElementById("name").readOnly = true;
  let r = await t.run("type", { selector: "#name", text: "x" });
  assert.equal(r.error.code, "bad_args");
  t.doc.getElementById("name").readOnly = false;
  t.doc.getElementById("name").disabled = true;
  r = await t.run("type", { selector: "#name", text: "x" });
  assert.equal(r.error.code, "bad_args");
  t.close();
});

test("key: Enter on a button clicks it; Space on a checkbox toggles; Escape just fires events", async () => {
  const t = await open("forms");
  t.win.eval(`window.__c = []; document.getElementById('icon-only').addEventListener('click', () => window.__c.push('icon'))`);
  let r = ok(await t.run("key", { selector: "#icon-only", key: "Enter" }));
  assert.equal(r.effect, "click");
  assert.deepEqual([...t.win.__c], ["icon"]);
  ok(await t.run("key", { selector: "input[name=news]", key: "Space" }));
  assert.equal(t.doc.querySelector("input[name=news]").checked, true);
  t.log("keydown", "keyup");
  ok(await t.run("key", { key: "Escape" }));
  assert.deepEqual(t.ev().map((e) => e[0] + ":" + e[2]), ["keydown:Escape", "keyup:Escape"]);
  t.close();
});

test("key: typing printable keys, Backspace, Ctrl+A, arrows in an input", async () => {
  const t = await open("forms");
  const el = t.doc.getElementById("name");
  ok(await t.run("key", { selector: "#name", keys: ["a", "b", "c"] }));
  assert.equal(el.value, "abc");
  ok(await t.run("key", { key: "Backspace" }));
  assert.equal(el.value, "ab");
  ok(await t.run("key", { key: "Control+A" }));
  assert.equal(el.selectionStart, 0);
  assert.equal(el.selectionEnd, 2);
  ok(await t.run("key", { key: "x" }));
  assert.equal(el.value, "x");
  ok(await t.run("key", { key: "ArrowLeft" }));
  assert.equal(el.selectionStart, 0);
  t.close();
});

test("key: Tab moves focus forward and Shift+Tab back; Enter in a text field submits its form", async () => {
  const t = await open("forms");
  t.doc.getElementById("name").focus();
  ok(await t.run("key", { key: "Tab" }));
  assert.notEqual(t.doc.activeElement.id, "name");
  ok(await t.run("key", { key: "Shift+Tab" }));
  assert.equal(t.doc.activeElement.id, "name");
  t.doc.getElementById("name").value = "z";
  ok(await t.run("key", { key: "Enter" }));
  assert.equal(t.win.__submitted.length, 1);
  t.close();
});

test("key: bad names fail with bad_args; a handler that cancels keydown suppresses the default", async () => {
  const t = await open("forms");
  let r = await t.run("key", { key: "Hyper+Q" });
  assert.equal(r.error.code, "bad_args");
  r = await t.run("key", { key: "Banana" });
  assert.equal(r.error.code, "bad_args");
  t.win.eval(`document.getElementById('name').addEventListener('keydown', e => e.preventDefault())`);
  r = ok(await t.run("key", { selector: "#name", key: "q" }));
  assert.equal(r.default_prevented, true);
  assert.equal(t.doc.getElementById("name").value, "");
  t.close();
});
