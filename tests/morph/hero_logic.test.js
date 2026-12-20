// node tests/morph/hero_logic.test.js
const assert = require("assert")
const path = require("path")
const { load } = require("../arc/loader")
const raw = load(path.join(__dirname, "..", "..", "shell", "HeroLogic.js"))
// Results cross a vm realm: round-trip through JSON so deepStrictEqual compares plain objects.
const L = new Proxy({}, { get: (_, k) => (...a) => { const r = raw[k](...a); return r && typeof r === "object" ? JSON.parse(JSON.stringify(r)) : r } })
let n = 0
const t = (name, f) => { f(); n++; console.log("ok -", name) }

t("orb size snaps to 8 px steps inside 80..160", () => {
    assert.strictEqual(L.snapOrbSize(112), 112)
    assert.strictEqual(L.snapOrbSize(115), 112)
    assert.strictEqual(L.snapOrbSize(117), 120)
    assert.strictEqual(L.snapOrbSize(10), 80)
    assert.strictEqual(L.snapOrbSize(999), 160)
    for (const bad of [undefined, null, "", "abc", NaN]) assert.strictEqual(L.snapOrbSize(bad), 112)
})
t("inset is 84 for the default orb and grows for big ones", () => {
    assert.strictEqual(L.orbInset(112), 84)
    assert.strictEqual(L.orbInset(80), 84)
    assert.strictEqual(L.orbInset(160), 108)
    assert.strictEqual(L.cardGap(112), 70)
})
t("default centre is bottom middle with caption room", () => {
    const c = L.defaultCenter(1920, 1080, 112)
    assert.deepStrictEqual(c, { x: 960, y: 980 })
})
t("orb centre is clamped so the whole orb stays on screen", () => {
    const c = L.clampOrbCenter(10, 5, 1920, 1080, 112)
    assert.deepStrictEqual(c, { x: 68, y: 68 })          // right into the corner (orb radius 56 + 12)
    const d = L.clampOrbCenter(5000, 5000, 1920, 1080, 112)
    assert.deepStrictEqual(d, { x: 1852, y: 1012 })
})
t("window margins put the orb centre 84 px from the bar-side edge", () => {
    const w = L.windowMargins(960, 980, 1920, 1080, 84, 700)
    assert.strictEqual(w.top, false); assert.strictEqual(w.bottomMargin, 16); assert.strictEqual(w.left, 580)
    // window bottom = 1080 - 16, orb centre = bottom - 84 = 980
    assert.strictEqual(1080 - w.bottomMargin - 84, 980)
    const u = L.windowMargins(960, 100, 1920, 1080, 84, 700)
    assert.strictEqual(u.top, true); assert.strictEqual(u.topMargin, 16); assert.strictEqual(u.bottomMargin, 0)
    assert.strictEqual(u.topMargin + 84, 100)
})
t("window margins never leave more than 16 px off screen", () => {
    const w = L.windowMargins(20, 1075, 1920, 1080, 84, 700)
    assert.strictEqual(w.bottomMargin, -16)
    assert.strictEqual(w.left, -60)
    assert.strictEqual(L.windowMargins(5000, 500, 1920, 1080, 84, 700).left, 1220)
})
t("near a side edge the orb leaves the window's middle so it reaches the corner", () => {
    const l = L.windowMargins(68, 1012, 1920, 1080, 84, 700)
    assert.strictEqual(l.left, -60); assert.strictEqual(l.left + 380 + l.orbDX, 68)
    const r = L.windowMargins(1852, 1012, 1920, 1080, 84, 700)
    assert.strictEqual(r.left, 1220); assert.strictEqual(r.left + 380 + r.orbDX, 1852)
    assert.strictEqual(L.windowMargins(960, 980, 1920, 1080, 84, 700).orbDX, 0)   // the middle: no shift
})
t("shade follows the wallpaper: 0.30 dark, 0.40 mid, 0.50 bright", () => {
    assert.strictEqual(L.shadeFromLuma(0.05), 0.30)
    assert.ok(Math.abs(L.shadeFromLuma(0.45) - 0.40) < 1e-9)
    assert.strictEqual(L.shadeFromLuma(0.95), 0.50)
    assert.strictEqual(L.shadeFromLuma(NaN), 0.40)
    let prev = 0
    for (let l = 0; l <= 1.0001; l += 0.05) { const s = L.shadeFromLuma(l); assert.ok(s >= prev); prev = s }
})
t("luma of pixels", () => {
    assert.ok(Math.abs(L.lumaOf([255, 255, 255, 255, 255, 255]) - 1) < 1e-9)
    assert.strictEqual(L.lumaOf([0, 0, 0]), 0)
    assert.ok(isNaN(L.lumaOf([])))
})
t("probe region stays on screen and its points sit outside the orb", () => {
    const p = L.probeRegion(960, 980, 1920, 1080, 112)
    assert.ok(p.x >= 0 && p.y >= 0 && p.x + p.w <= 1920 && p.y + p.h <= 1080)
    assert.ok(p.points.length >= 2)
    for (const [x, y] of p.points) {
        const dx = p.x + x - 960, dy = p.y + y - 980
        assert.ok(Math.hypot(dx, dy) >= 112 * 0.875, "outside the glow canvas")
    }
    const corner = L.probeRegion(70, 70, 1920, 1080, 112)
    assert.ok(corner.x === 0 && corner.y === 0)
    assert.ok(corner.points.every(([x, y]) => x >= 0 && y >= 0 && x <= corner.w && y <= corner.h))
})
t("Esc order: settings, voice, task, collapse", () => {
    const base = { busy: false, listening: false, expanded: true, settingsOpen: false, blocked: false }
    assert.strictEqual(L.escAction({ ...base, settingsOpen: true, busy: true }), "settings")
    assert.strictEqual(L.escAction({ ...base, listening: true }), "voice")
    assert.strictEqual(L.escAction({ ...base, busy: true }), "task")
    assert.strictEqual(L.escAction({ ...base, busy: true, expanded: false }), "task")
    assert.strictEqual(L.escAction(base), "collapse")
    assert.strictEqual(L.escAction({ ...base, blocked: true }), "none")
    assert.strictEqual(L.escAction({ ...base, expanded: false }), "none")
})
t("auto collapse waits for every hold", () => {
    const ok = { expanded: true }
    assert.strictEqual(L.mayCollapse(ok), true)
    for (const k of ["busy", "listening", "transcribing", "inputFocus", "inputDrafted", "settingsOpen", "card", "confirm", "askConsent", "review", "reviewSuggest", "trayHasText"])
        assert.strictEqual(L.mayCollapse({ ...ok, [k]: true }), false, k)
    assert.strictEqual(L.mayCollapse({ expanded: false }), false)
})
t("click away needs 600 ms outside, a past focus, and no pointer inside", () => {
    let s = { hadFocus: true, inputFocus: false, pointerInside: false, since: 0 }
    let r = L.clickAway(s, 1000); assert.deepStrictEqual(r, { away: false, since: 1000 })
    r = L.clickAway({ ...s, since: r.since }, 1500); assert.strictEqual(r.away, false)
    r = L.clickAway({ ...s, since: 1000 }, 1600); assert.strictEqual(r.away, true)
    assert.strictEqual(L.clickAway({ ...s, pointerInside: true, since: 1000 }, 5000).away, false)
    assert.strictEqual(L.clickAway({ ...s, inputFocus: true, since: 1000 }, 5000).away, false)
    assert.strictEqual(L.clickAway({ ...s, hadFocus: false, since: 1000 }, 5000).away, false)
})
t("idle dims the orb but never hides it", () => {
    assert.strictEqual(L.idleOpacity(false, false), 1)
    assert.ok(L.idleOpacity(true, false) > 0.5 && L.idleOpacity(true, false) < 1)
    assert.strictEqual(L.idleOpacity(true, true), 1)
})
console.log(n + " passed")
