#!/usr/bin/env python3
"""Tests for the "offline" arc scene (shell/arc/scenes/more/offline.js).

Part 1 runs the scene on the pure-JS engine under node: contract, no NaN, bounds, determinism, the 3x40 arc
layout, the 4 s attempt cadence, lock on ackAt, reduced motion. Part 2 renders 44 and 360 px offscreen through
a temporary copy of shell/arc whose registry also lists the scene (the shared registry is not edited here).
Always offscreen (QT_QPA_PLATFORM is forced).
"""
import os, shutil, subprocess, sys, tempfile, json

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JS = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(ROOT, "tests", "arc", "loader.js"))
const arc = path.join(ROOT, "shell", "arc")
const Engine = load(path.join(arc, "ArcEngine.js")), P = load(path.join(arc, "ArcPalette.js"))
const M = load(path.join(arc, "scenes", "more", "offline.js"))
const entry = { index: 99, id: M.id, title: M.title, subtitle: M.subtitle, params: M.params, enter: M.enter,
                prepare: M.prepare, node: M.node, mark: M.mark || null, hold: 0, paletteRGB: P.resolve(M.params.palette) }
assert.strictEqual(M.id, "offline")
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch", "palette"]) assert(M.params[k] !== undefined, k)
for (const s of ["a", "b", "hot", "deep"]) assert.strictEqual(entry.paletteRGB[s].length, 3)
for (const v of Object.values(M.params.palette)) assert(["cyan", "violet", "danger", "ink", "dim"].includes(v), "palette " + v)

const full = { sc: 1, ink: 1, halo: 1 }
const orb = { sc: 44 / 360, halo: 0.3, drawEvery: 5, edges: false, trails: false, spokes: false, sparks: false, extraArc: false, rays: false, lineBoost: 2.2, dotBoost: 3, minW: 1 }
function mk(reduced) { const e = Engine.create({}); if (reduced) e.setReduced(true); e.select(entry, false); return e }
function ang(e, i) { const B = e.beads(); return Math.atan2(B.y[i], B.x[i]) }
function wrap(a) { while (a > Math.PI) a -= 2 * Math.PI; while (a < -Math.PI) a += 2 * Math.PI; return a }
function gapAt(e, k) {          // angular gap (rad) between the last node of arc k and the first of arc k+1
    const B = e.beads(), a = (k * 40 + 39), b = (((k + 1) % 3) * 40)
    return Math.abs(wrap(Math.atan2(B.y[b], B.x[b]) - Math.atan2(B.y[a], B.x[a])))
}
function sim(e, from, to, fn) { for (let f = from; f < to; f++) { e.step(1 / 60, null); const D = e.build(full); if (fn) fn(f / 60, D) } }

// determinism, finite, bounds, cost
let sig = [0, 0], cost = 0, frames = 0
for (let run = 0; run < 2; run++) {
    const e = mk(false)
    for (let f = 0; f < 900; f++) {
        e.step(1 / 60, null)
        const t0 = process.hrtime.bigint(); const D = e.build(run ? full : full); cost += Number(process.hrtime.bigint() - t0) / 1e6; frames++
        const B = e.beads()
        for (let i = 0; i < 120; i++) {
            for (const a of [B.x, B.y, B.z, B.br, B.sz, B.ht, B.px, B.py]) assert(Number.isFinite(a[i]), "NaN")
            assert(Math.hypot(B.px[i] - 180, B.py[i] - 180) < 175, "bead out of bounds")
        }
        assert(D.nd <= 700)
        sig[run] += D.lines * 31 + D.nd * 17 + B.px[7] + B.py[91]
    }
}
assert.strictEqual(sig[0], sig[1], "not deterministic")
{ const e = mk(false); for (let f = 0; f < 200; f++) { e.step(1 / 60, null); e.build(orb) } }

// layout: 3 arcs with gaps, ring radius ~0.6 of the half view, nodes of one arc evenly spaced
{
    const e = mk(false); sim(e, 0, 150)             // 2.5 s: well inside the first cycle (first attempt at 4 s)
    const B = e.beads()
    for (let k = 0; k < 3; k++) assert(gapAt(e, k) > 0.1, "gap " + k + " visible: " + gapAt(e, k))
    for (let i = 0; i < 120; i++) { const r = Math.hypot(B.x[i], B.y[i]); assert(r > 85 && r < 125, "radius " + r) }
    for (let k = 0; k < 3; k++) for (let j = 1; j < 40; j++) assert(Math.abs(wrap(ang(e, k * 40 + j) - ang(e, k * 40 + j - 1))) < 0.12, "spacing")
}

// attempt cadence: the arcs pull together around t=4.3 s and 8.3 s and are apart in between
{
    const e = mk(false), gap = []
    sim(e, 0, 60 * 10, (t) => gap.push([t, gapAt(e, 0) + gapAt(e, 1) + gapAt(e, 2)]))
    const at = (t) => gap[Math.round(t * 60)][1]
    assert(at(3.5) > at(4.42) + 0.5, "attempt 1 closes the gaps: " + at(3.5) + " vs " + at(4.42))
    assert(at(5.5) > at(4.42) + 0.5, "attempt 1 springs apart again")
    assert(at(7.5) > at(8.42) + 0.5, "attempt 2 closes the gaps")
    assert(at(6.2) > at(4.42) + 0.5, "apart between attempts")
    // closes within 420 ms of the 4.0 s mark: mostly closed by 4.35
    assert(at(4.35) < at(3.9) * 0.45, "pull is fast (" + at(4.35) + " vs " + at(3.9) + ")")
    // springs apart within ~0.6 s of failure (4.46 + 0.26 s)
    assert(at(5.1) > at(3.9) * 0.8, "spring apart restores gaps")
}

// reconnect: ackAt after enter locks the ring (all gaps closed, heat 0 = cyan) and stays closed
{
    const e = mk(false); sim(e, 0, 90)
    e.inp.ackAt = e.S.t
    sim(e, 90, 60 * 8)
    for (let k = 0; k < 3; k++) assert(gapAt(e, k) < 0.08, "locked gap " + k + ": " + gapAt(e, k))
    const B = e.beads(); let heat = 0; for (let i = 0; i < 120; i++) heat += B.ht[i]
    assert(heat / 120 < 0.1, "locked ring is cyan (heat " + heat / 120 + ")")
    sim(e, 60 * 8, 60 * 14)
    for (let k = 0; k < 3; k++) assert(gapAt(e, k) < 0.08, "stays locked past the next attempt")
}
// an ack from before the scene started does not lock it
{
    const Reg = load(path.join(arc, "ArcScenes.js")), e = Engine.create({})
    e.select(Reg.get("ready"), false); sim(e, 0, 30); e.inp.ackAt = e.S.t; sim(e, 0, 30)
    e.select(entry, false); for (let f = 0; f < 60 * 3; f++) { e.step(1 / 60, null); e.build(full) }
    assert(gapAt(e, 0) > 0.1, "old ack ignored")
}

// reduced motion: static 3-segment ring, identical frames
{
    const e = mk(true), a = [], b = []
    e.step(1 / 60, null); e.build(full); for (let i = 0; i < 120; i++) a.push(e.beads().px[i], e.beads().py[i])
    for (let f = 0; f < 120; f++) { e.step(1 / 60, null); e.build(full) }
    for (let i = 0; i < 120; i++) b.push(e.beads().px[i], e.beads().py[i])
    assert.deepStrictEqual(a, b, "reduced frames identical")
    for (let k = 0; k < 3; k++) assert(gapAt(e, k) > 0.2, "reduced shows 3 segments")
}
// morph in from another scene and out again
{
    const Reg = load(path.join(arc, "ArcScenes.js")), e = Engine.create({})
    for (let n = 0; n < 3; n++) for (const sc of [Reg.get("thinking"), entry, Reg.get("ready"), entry]) {
        e.select(sc, false); sim(e, 0, 30)
    }
    const B = e.beads(); for (let i = 0; i < 120; i++) assert(Number.isFinite(B.px[i]))
}
console.log(JSON.stringify({ ok: true, buildMs: cost / frames }))
"""


def test_sim():
    r = subprocess.run(["node", "-e", "const ROOT=%s;\n%s" % (json.dumps(ROOT), JS)],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    res = json.loads(r.stdout.strip().splitlines()[-1])
    print("offline: build %.3f ms/frame (full view, node)" % res["buildMs"])
    assert res["buildMs"] < 2.5


def render_copy(size, seconds, extra=()):
    """Render through a temp copy of shell/arc + tools whose registry also lists offline (shared files untouched)."""
    tmp = tempfile.mkdtemp(prefix="offline_render_")
    shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(tmp, "shell", "arc"))
    os.makedirs(os.path.join(tmp, "tools"))
    shutil.copy(os.path.join(ROOT, "tools", "render_arc.py"), os.path.join(tmp, "tools"))
    reg = os.path.join(tmp, "shell", "arc", "ArcScenes.js")
    s = open(reg).read()
    s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/offline.js" as M0')
    s = s.replace("    entry(25, S25)", "    entry(25, S25)\n    entry(26, M0)")
    open(reg, "w").write(s)
    out = os.path.join(tmp, "out")
    r = subprocess.run([sys.executable, os.path.join(tmp, "tools", "render_arc.py"), "--scene", "offline", "--size", str(size),
                        "--seconds", str(seconds), "--fps", "20", "--out", out, "--no-title"] + list(extra),
                       capture_output=True, text=True, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    assert r.returncode == 0, r.stdout + r.stderr
    ms = float([l for l in r.stdout.splitlines() if "per frame" in l][0].split("(smoothed):")[1].split("ms")[0])
    return tmp, out, ms


def lit(path):
    from PySide6.QtGui import QImage
    img = QImage(path); bg = img.pixelColor(1, 1); n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40: n += 1
    return n


def test_render_sizes():
    for size in (44, 360):
        tmp, out, ms = render_copy(size, 6)
        frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        px = lit(os.path.join(out, frames[-1]))
        print("offline %3d px: %.2f ms/frame JS, %d lit px" % (size, ms, px))
        assert px > 30, "nothing painted at %d" % size
        assert ms < 8, "frame cost"
        shutil.rmtree(tmp, ignore_errors=True)


def test_reduced_static():
    tmp, out, ms = render_copy(160, 1, ("--reduced",))
    frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    assert open(os.path.join(out, frames[2]), "rb").read() == open(os.path.join(out, frames[-1]), "rb").read()
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_sim(); test_render_sizes(); test_reduced_static(); print("ok")
