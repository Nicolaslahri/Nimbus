pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// The column of cards around the orb / command bar: confirm card, setup card, result card, review pill, review
// suggestion, task tray and settings. Pulled out of shell.qml so the orb-only look can reuse it.
//
// A one-column grid rather than a column, so the order can flip: bar last when it sits low (things stack above it),
// bar first when it hangs from the top (things stack below it). Children of CardStack (the bar capsule, for one) land
// in the same grid; give them `Layout.row` like the cards below (the bar uses 100 when `!down`, 0 when `down`).
//
// Hero mode: while the host shows only the orb (`ui.heroCollapsed`), cards still render and anchor to the orb. The
// stack then starts `orbInset + gap` in from the bar-side window edge so it clears the orb and its caption, and every
// card pops out from that edge (scale + fade) instead of from the middle.
Item {
    id: stack
    required property var ui
    property bool down: false                  // the bar hangs from the top of the screen: cards stack below it
    property bool heroMode: ui.heroCollapsed === true
    property real orbInset: 84                 // orb centre, measured in from the bar-side window edge
    property real gap: 70                      // orb centre to the nearest card edge: orbD/2 + 14 (the caption sits on the far side)
    property real edgeMargin: 24               // distance from the bar-side window edge when the bar is open
    property Item composerField: null          // the command bar's text field (the settings card refocuses it)
    default property alias content: grid.data

    readonly property alias permission: permission
    readonly property alias setup: setup
    readonly property alias cardSlot: cardSlot
    readonly property alias resultCard: resultCard
    readonly property alias reviewPill: reviewPill
    readonly property alias suggestCard: suggestCard
    readonly property alias tray: bubble
    readonly property alias settings: settingsCard
    readonly property alias grid: grid

    // Whether any cards are drawn in the collapsed (orb only) state; the host uses it for the caption side.
    readonly property bool anyCard: hitItems.length > 0
    // Every visible card, in stacking order, for the window's click mask. Re-evaluates as cards come and go.
    readonly property var hitItems: {
        const all = [permission, setup, cardSlot, reviewPill, suggestCard, bubble, settings]
        return all.filter(i => i && i.visible)
    }
    // The bounding rect of the visible cards in stack coordinates, for reportBar() and caption placement.
    readonly property rect hitRect: {
        let l = 1e9, t = 1e9, r = -1e9, b = -1e9
        for (const i of hitItems) {
            const p = i.mapToItem(stack, 0, 0)
            l = Math.min(l, p.x); t = Math.min(t, p.y)
            r = Math.max(r, p.x + i.width); b = Math.max(b, p.y + i.height)
        }
        return hitItems.length ? Qt.rect(l, t, r - l, b - t) : Qt.rect(0, 0, 0, 0)
    }
    // Pop origin shared by the cards: the edge nearest the orb.
    readonly property int origin: down ? Item.Top : Item.Bottom
    // Cards render while the orb is alone, or while the bar is open.
    readonly property bool cardsOn: ui.expanded || heroMode
    readonly property real popFrom: heroMode ? 0.86 : 0.95

    GridLayout {
        id: grid
        readonly property real inset: stack.heroMode ? stack.orbInset + stack.gap : stack.edgeMargin
        anchors.bottom: stack.down ? undefined : parent.bottom
        anchors.top: stack.down ? parent.top : undefined
        anchors.bottomMargin: inset
        anchors.topMargin: inset
        anchors.horizontalCenter: parent.horizontalCenter
        width: 640
        columns: 1
        rowSpacing: 10

        PermissionPrompt {
            id: permission
            ui: stack.ui
            popFrom: stack.popFrom
            transformOrigin: stack.origin
            Layout.row: stack.down ? 53 : 0
        }

        SetupCard {
            id: setup
            ui: stack.ui
            popFrom: stack.popFrom
            transformOrigin: stack.origin
            Layout.row: stack.down ? 52 : 1
        }

        // ---- result card (weather, timer, now playing, system, maths...)
        Item {
            id: cardSlot
            Layout.row: stack.down ? 51 : 2
            visible: stack.cardsOn && stack.ui.showResults && stack.ui.card !== null && !resultCard.contained
            Layout.alignment: Qt.AlignHCenter
            Layout.fillWidth: !resultCard.onOrb || !resultCard.simple
            implicitWidth: resultCard.onOrb && resultCard.simple ? 456 : 640
            implicitHeight: resultCard.implicitHeight
            ResultCard {
                id: resultCard
                width: parent.width
                ui: stack.ui
                d: stack.ui.card
                popFrom: stack.popFrom
                transformOrigin: stack.origin
                onAction: (what, arg) => stack.ui.cardAction(what, arg)
            }
        }

        // ---- review pause: the countdown card right above the command bar (or the orb), then the learning offer.
        // Neither takes keyboard focus.
        ReviewPill {
            id: reviewPill
            ui: stack.ui
            popFrom: stack.popFrom
            transformOrigin: stack.origin
            Layout.row: stack.down ? 1 : 98
        }

        Rectangle {
            id: suggestCard
            Layout.row: stack.down ? 2 : 97
            visible: stack.cardsOn && stack.ui.reviewSuggest !== null && !stack.ui.review
            Layout.fillWidth: true
            implicitHeight: suggestRow.implicitHeight + 28
            radius: 20; color: stack.ui.glassHi; border.color: stack.ui.hairline
            transformOrigin: stack.origin
            onVisibleChanged: if (visible) suggestArrive.restart()
            ParallelAnimation {
                id: suggestArrive
                NumberAnimation { target: suggestCard; property: "opacity"; from: 0; to: 1; duration: 170 }
                NumberAnimation { target: suggestCard; property: "scale"; from: stack.popFrom; to: 1; duration: 300; easing.type: Easing.OutCubic }
            }
            RowLayout {
                id: suggestRow
                x: 16; y: 14; width: parent.width - 32; spacing: 10
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: stack.ui.reviewSuggest ? stack.ui.reviewSuggest.text : ""
                    color: stack.ui.ink; font.family: stack.ui.sans; font.pixelSize: 14; lineHeight: 1.2
                }
                NimbusButton {
                    ui: stack.ui; text: "No thanks"; implicitHeight: 36; selected: true; accent: stack.ui.dim
                    focusPolicy: Qt.NoFocus
                    onClicked: stack.ui.answerReviewSuggest(false)
                }
                NimbusButton {
                    ui: stack.ui; primary: true; implicitHeight: 36
                    focusPolicy: Qt.NoFocus
                    text: stack.ui.reviewSuggest && stack.ui.reviewSuggest.seconds === 0 ? "Turn off" : "Shorten"
                    onClicked: stack.ui.answerReviewSuggest(true)
                }
            }
        }

        TaskTray {
            id: bubble
            ui: stack.ui
            entries: stack.ui.stepsModel
            transformOrigin: stack.origin
            Layout.row: stack.down ? 50 : 3
        }

        AssistantPanel {
            id: settingsCard
            Layout.row: stack.down ? 49 : 99
            transformOrigin: stack.origin
            ui: stack.ui
            field: stack.composerField
        }
    }
}
