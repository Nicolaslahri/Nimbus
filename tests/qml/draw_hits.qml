import QtQuick
import QtTest
import "../../shell/draw/HitGeometry.js" as HG
import "../../shell/draw"

TestCase {
    name: "DrawHits"
    when: windowShown

    function sum(rs) { let a = 0; for (const r of rs) a += r[2] * r[3]; return a }

    function test_hollow_box_passes_clicks_inside() {
        const rects = HG.boxEdges(100, 100, 300, 200, 8).map(r => ({ x: r[0], y: r[1], w: r[2], h: r[3] }))
        compare(rects.length, 4)
        verify(HG.hitAt(rects, 250, 100) !== null)       // top edge
        verify(HG.hitAt(rects, 100, 200) !== null)       // left edge
        compare(HG.hitAt(rects, 250, 200), null)         // inside
        compare(HG.hitAt(rects, 600, 600), null)         // outside
    }

    function test_diagonal_is_small_rects_not_bbox() {
        const rs = HG.polyline([[0, 0], [400, 400]], 8)
        verify(rs.length >= 2 && rs.length <= 5)
        const bbox = 416 * 416
        verify(sum(rs) < bbox / 3)
        const local = rs.map(r => ({ x: r[0], y: r[1], w: r[2], h: r[3] }))
        verify(HG.hitAt(local, 200, 200) !== null)
        compare(HG.hitAt(local, 380, 20), null)          // far corner of the bbox stays click-through
    }

    function test_axis_aligned_is_one_rect() { compare(HG.polyline([[0, 50], [300, 50]], 8).length, 1) }

    function test_cap_merges_to_limit() {
        const many = []
        for (let i = 0; i < 300; i++) many.push([i * 10, 0, 8, 8])
        const c = HG.cap(many, 64)
        verify(c.length <= 64)
        // every original rect is still covered
        for (const r of many) {
            let ok = false
            for (const q of c) if (r[0] >= q[0] - 0.1 && r[0] + r[2] <= q[0] + q[2] + 0.1) ok = true
            verify(ok)
        }
    }

    function test_flatten_curve_and_derive() {
        const pts = HG.flatten("M 0 0 C 50 0 100 50 100 100")
        compare(pts.length, 9)
        fuzzyCompare(pts[8][0], 100, 0.01)
        const d = { id: "d1", screen: "A", prims: [{ k: "path", role: "stroke", d: "M 0 0 L 200 0", w: 4 },
                                                    { k: "dim", x: 0, y: 0, w: 1920, h: 1080 },
                                                    { k: "path", role: "casing", d: "M 0 9 L 9 9" }] }
        const r = HG.forDrawing(d)
        compare(r.length, 1)                              // dim and casing add nothing
    }

    function test_for_screen_filters_leaving_and_chip() {
        const ds = [{ id: "a", screen: "A", hits: [[10, 10, 20, 20]], chip: { rect: [50, 50, 100, 30] } },
                    { id: "b", screen: "B", hits: [[1, 1, 5, 5]] },
                    { id: "c", screen: "A", hits: [[300, 300, 9, 9]], leaving: true }]
        const rs = HG.forScreen(ds, "A")
        compare(rs.length, 2)
        compare(rs[1].chip, true)
        compare(HG.forScreen([], "A").length, 0)
    }

    function test_window_cap() {
        const hits = []
        for (let i = 0; i < 64; i++) hits.push([i * 20, 0, 10, 10])
        const ds = [{ id: "a", screen: "A", hits: hits }, { id: "b", screen: "A", hits: hits }]
        compare(HG.forScreen(ds, "A").length, 96)
    }

    function test_to_local_maps_origin_and_dpr() {
        const l = HG.toLocal([{ id: "a", x: 2020, y: 120, w: 40, h: 20, chip: false }], { x: 1920, y: 0, dpr: 2 })
        compare(l[0].x, 50); compare(l[0].y, 60); compare(l[0].w, 20); compare(l[0].h, 10)
    }

    // the mask follows the drawings: one Region per rect, none when there is nothing
    Component { id: maskC; DrawMask { } }
    function test_mask_regions_follow_rects() {
        const m = createTemporaryObject(maskC, this, {})
        compare(m.region.regions.length, 0)
        m.rects = [{ x: 1, y: 2, w: 3, h: 4 }, { x: 10, y: 20, w: 30, h: 40 }]
        compare(m.region.regions.length, 2)
        compare(m.region.regions[1].x, 10); compare(m.region.regions[1].height, 40)
        m.rects = [{ x: 5, y: 5, w: 5, h: 5 }]
        compare(m.region.regions.length, 1)
        m.rects = []
        compare(m.region.regions.length, 0)
    }
}
