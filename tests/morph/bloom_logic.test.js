// node tests/morph/bloom_logic.test.js : the stage's geometry rules
const fs = require("fs"), assert = require("assert")
const load = f => { const m = {}; new Function("m", fs.readFileSync(__dirname + "/../../shell/bloom/" + f, "utf8").replace(".pragma library", "") + ";" + "Object.assign(m, {" +
    [...fs.readFileSync(__dirname + "/../../shell/bloom/" + f, "utf8").matchAll(/^function (\w+)/gm)].map(x => x[1]).join(",") + "})")(m); return m }
const L = load("BloomLogic.js")
const wa = { x: 0, y: 0, w: 1920, h: 1080 }

assert.deepStrictEqual(L.defaultOrb(wa, 184), { x: 960, y: 1080 - 92 - 96 })
assert.deepStrictEqual(L.clampOrb(-50, 5000, 184, wa), { x: 92, y: 988 })
assert.deepStrictEqual(L.orbCenter({ x: -1, y: -1 }, 184, wa), L.defaultOrb(wa, 184))
assert.deepStrictEqual(L.orbCenter({ x: 10, y: 10 }, 184, wa), { x: 92, y: 92 })
// a work area that does not start at 0,0 (Windows: taskbar on top)
assert.deepStrictEqual(L.defaultOrb({ x: 0, y: 40, w: 1920, h: 1040 }, 184), { x: 960, y: 40 + 1040 - 92 - 96 })
// side picking: right first, then left, then top, then bottom
assert.strictEqual(L.pickSide(500, 900, 92, wa, 400, 100), "right")
assert.strictEqual(L.pickSide(1800, 900, 92, wa, 400, 100), "left")
assert.strictEqual(L.pickSide(100, 900, 92, { x: 0, y: 0, w: 500, h: 1080 }, 400, 100), "top")
assert.strictEqual(L.pickSide(100, 100, 92, { x: 0, y: 0, w: 500, h: 400 }, 400, 100), "bottom")
assert.strictEqual(L.menuBelow(100, 92, wa), true)
assert.strictEqual(L.menuBelow(900, 92, wa), false)
assert.deepStrictEqual(L.orbHit(100, 100, 100), [54, 54, 92, 92, "e"])
assert.deepStrictEqual(L.look(960 + 1000, 540, 960, 540), { x: 1, y: 0 })
assert.strictEqual(L.readMs("hi"), 6000)
assert.strictEqual(L.readMs(Array(100).fill("w").join(" ")), 15000)
console.log("bloom_logic ok")
