import QtQuick
import QtTest
import "../../shell"

Item {
    width: 760; height: 700

    FakeUi { id: ui }
    CardStack {
        id: stack
        anchors.fill: parent
        ui: ui
        down: false
        orbInset: 84
        gap: 70
        edgeMargin: 24
        composerField: Item {}
    }

    TestCase {
        name: "CardStack"
        when: windowShown

        function init() {
            ui.expanded = false; ui.heroOrb = true; ui.alwaysShowBar = false
            ui.card = null; ui.review = null; ui.reviewSuggest = null; ui.confirm = null; ui.askConsent = false
            ui.setup = null; ui.errorText = ""; ui.sayText = ""; ui.showSettings = false; ui.busy = false
            stack.down = false
            wait(30)
        }

        function test_nothing_visible_when_idle() {
            compare(stack.hitItems.length, 0)
            verify(!stack.anyCard)
            compare(stack.hitRect.width, 0)
        }

        function test_result_card_shows_while_collapsed() {
            ui.card = { type: "calc", expr: "2+2", result: 4 }
            wait(30)
            verify(stack.heroMode)
            verify(stack.cardSlot.visible)
            verify(stack.hitItems.indexOf(stack.cardSlot) >= 0)
            verify(stack.anyCard)
        }

        function test_result_card_hidden_when_bar_mode_and_closed() {
            ui.alwaysShowBar = true
            ui.card = { type: "calc", expr: "2+2", result: 4 }
            wait(30)
            verify(!stack.heroMode)
            verify(!stack.cardSlot.visible)
            verify(!stack.reviewPill.visible)
        }

        function test_settings_hidden_when_collapsed() {
            ui.showSettings = true
            wait(30)
            verify(!stack.settings.visible)
        }

        function test_review_pill_and_confirm_card() {
            ui.review = { id: "r1", category: "email", label: "Send", short: "Send", seconds: 5, t0: Date.now(), kind: "mouse" }
            wait(30)
            verify(stack.reviewPill.visible)
            ui.confirm = { summary: "Delete 3 files", countdown: 8, t0: Date.now() }
            wait(30)
            verify(stack.permission.visible)
            verify(stack.hitItems.indexOf(stack.reviewPill) >= 0)
            verify(stack.hitItems.indexOf(stack.permission) >= 0)
        }

        function test_hero_inset_clears_orb() {
            // collapsed: the stack starts orbInset + gap above the bottom edge; open bar: edgeMargin
            compare(stack.grid.inset, 84 + 70)
            ui.expanded = true
            wait(10)
            compare(stack.grid.inset, 24)
        }

        function test_cards_stack_on_the_far_side_when_down() {
            ui.card = { type: "calc", expr: "1+1", result: 2 }
            wait(30)
            const lowY = stack.cardSlot.mapToItem(stack, 0, 0).y
            verify(lowY + stack.cardSlot.height <= stack.height - (84 + 70) + 1)   // above the orb zone
            stack.down = true
            wait(30)
            const topY = stack.cardSlot.mapToItem(stack, 0, 0).y
            verify(topY >= 84 + 70 - 1)                                           // below the orb zone
        }

        function test_pop_origin_faces_orb() {
            compare(stack.origin, Item.Bottom)
            compare(stack.cardSlot.children[0].transformOrigin, Item.Bottom)
            stack.down = true
            compare(stack.origin, Item.Top)
        }

        function test_pop_scale_lower_in_hero_mode() {
            verify(stack.popFrom < 0.9)
            ui.alwaysShowBar = true
            fuzzyCompare(stack.popFrom, 0.95, 0.001)
        }

        function test_hit_rect_encloses_cards() {
            ui.card = { type: "calc", expr: "1+1", result: 2 }
            wait(30)
            const r = stack.hitRect
            verify(r.width >= 600 && r.height > 40)
            compare(r.x, 60)
        }

        function test_tray_mini_arc_off_in_hero_mode() {
            ui.arcCtl = {}
            verify(!stack.tray.miniArc)
            ui.heroOrb = false
            verify(stack.tray.miniArc)
            ui.arcCtl = null
        }
    }
}
