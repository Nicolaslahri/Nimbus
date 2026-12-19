import QtQuick
import QtTest
import "../../shell/draw"

TestCase {
    id: tc
    name: "DrawShapes"
    width: 960; height: 520
    visible: true
    when: windowShown

    Gallery { id: gal; animate: false }
    Component { id: animGal; Gallery { animate: true } }

    function find(root, name, nth) {
        let n = 0
        function walk(it) {
            if (it.objectName === name) { if (n++ === (nth || 0)) return it }
            for (let i = 0; i < it.children.length; i++) { const r = walk(it.children[i]); if (r) return r }
            return null
        }
        return walk(root)
    }
    function inside(r, x, y) { return x >= r.x && x <= r.x + r.width && y >= r.y && y <= r.y + r.height }
    function hit(it, x, y) { for (const r of it.hits) if (inside(r, x, y)) return true; return false }
    // fraction of non-background pixels in a rect of an image grab of the gallery's light half
    function inked(img, x, y, w, h) {
        let n = 0
        for (let j = y; j < y + h; j += 2) for (let i = x; i < x + w; i += 2) {
            if (img.red(i, j) < 150 || img.green(i, j) < 150) n++      // light backdrop is ~235
        }
        return n
    }
    function grab(item) { waitForRendering(item); wait(100); return grabImage(item) }

    function test_tokens_and_contrast() {
        compare(DrawTokens.color("cyan"), DrawTokens.cyan)
        compare(DrawTokens.color("#112233").toString(), "#112233")
        verify(DrawTokens.contrast("#000000", "#ffffff") > 20)
        verify(DrawTokens.contrast(DrawTokens.ink, DrawTokens.glass) > 7)
        compare(DrawTokens.onColor("#ffffff").toString(), DrawTokens.glass.toString())
        compare(DrawTokens.onColor("#101322").toString(), DrawTokens.ink.toString())
        verify(DrawTokens.drawMs(0) === 240 && DrawTokens.drawMs(5000) === 620)
    }

    function test_every_shape_exposes_hits() {
        for (const n of ["arrow", "carrow", "ellipse", "circle", "box", "rbox", "hl", "ul", "wul", "ink", "measure"]) {
            const it = find(gal, n)
            verify(it, n + " exists")
            verify(it.hits.length > 0, n + " has hits")
            verify(it.hits.length <= 48, n + " hit count bounded")
        }
    }

    function test_hits_follow_the_stroke_not_the_interior() {
        const e = find(gal, "ellipse")            // box 40..210 x 170..250
        verify(hit(e, 40, 210), "left edge hit")
        verify(hit(e, 125, 170), "top edge hit")
        verify(!hit(e, 125, 210), "centre is click-through")
        const b = find(gal, "box")
        verify(hit(b, 370, 200)); verify(!hit(b, 415, 200), "box interior click-through")
        b.solid = true; verify(hit(b, 415, 200), "solid box hits inside"); b.solid = false
        const a = find(gal, "arrow")
        verify(hit(a, 130, 100), "arrow shaft midpoint hit"); verify(!hit(a, 40, 40), "far from the arrow")
        const c = find(gal, "carrow")             // curve bows away from the straight line
        verify(hit(c, 440, 150), "curved arrow tip")
        const straightMid = { x: 350, y: 110 }
        verify(!hit(c, straightMid.x, straightMid.y), "curved arrow does not pass through the chord midpoint")
        verify(hit(find(gal, "hl"), 300, 300))
        verify(hit(find(gal, "measure"), 350, 450), "measure label")
    }

    function test_arrow_geometry() {
        const a = find(gal, "arrow")
        compare(a.len, Math.hypot(180, -40), 0.01)
        const c = find(gal, "carrow")
        verify(c.len > Math.hypot(180, 80), "curved is longer than the chord")
        a.x2 = a.x1; a.y2 = a.y1                  // degenerate: nothing to draw, no crash
        compare(a.svg, "")
        a.x2 = 220; a.y2 = 80
    }

    function test_wavy_underline_is_longer_than_flat() {
        verify(find(gal, "wul").len > 200)
        compare(find(gal, "ul").len, 160, 0.01)
    }

    function test_freehand_accepts_flat_and_degenerate_points() {
        const f = find(gal, "ink")
        verify(f.len > 150)
        f.points = [10, 10, 60, 40, 110, 10]
        compare(f.norm.length, 3)
        f.points = [{ x: 5, y: 5 }]
        verify(f.svg !== "")                      // a dot still draws
        f.points = []
        compare(f.svg, ""); compare(f.hits.length, 0)
        f.points = [{x:40,y:460},{x:80,y:430},{x:120,y:465},{x:160,y:430},{x:200,y:465},{x:230,y:440}]
    }

    function test_measure_label_text() {
        const m = find(gal, "measure")
        compare(m.text, "180 px")
        m.label = "gap"; compare(m.text, "gap"); m.label = ""
    }

    function test_static_render_has_ink_in_the_right_places() {
        const img = grab(gal)
        verify(inked(img, 40, 160, 180, 100) > 40, "ellipse drawn")
        verify(inked(img, 40, 372, 170, 16) > 20, "underline drawn")
        compare(inked(img, 120, 205, 30, 10), 0, "ellipse centre empty")
    }

    function test_draw_on_animation_progresses_then_finishes() {
        const g = createTemporaryObject(animGal, tc)
        const a = find(g, "arrow")
        verify(a.animating)
        compare(a.duration, DrawTokens.drawMs(a.len))
        verify(a.progress < 1)
        const spy = createTemporaryQmlObject('import QtTest; SignalSpy {}', tc)
        spy.target = a; spy.signalName = "finished"
        spy.wait(1500)
        compare(a.progress, 1); verify(a.drawn)
    }

    function test_reduced_motion_draws_at_once() {
        const g = createTemporaryObject(animGal, tc)
        const e = find(g, "ellipse")
        e.reducedMotion = true
        e.replay()
        compare(e.progress, 1)
        compare(e.duration, 0)
        const h = find(g, "hl"); h.reducedMotion = true; h.replay(); compare(h.progress, 1)
    }

    function test_hits_follow_geometry_changes() {
        const a = find(gal, "arrow")
        const before = a.hits.length
        a.x2 = 400; a.y2 = 300
        verify(hit(a, 220, 200), "hit moved with the stroke")
        verify(!hit(a, 130, 100))
        a.x2 = 220; a.y2 = 80
        verify(before > 0)
    }
}
