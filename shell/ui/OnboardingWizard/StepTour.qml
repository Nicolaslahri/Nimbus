import QtQuick
import QtQuick.Layouts
import "tourCards.js" as Tour

// Step "tour" (after setup, and from Settings > Discover): "What Nimbus can do". One short, scrollable screen of cards,
// each with one line, "Set up" (opens that Settings section) and "Try it" (runs a harmless example phrase).
// It is not part of the setup checklist: nothing here is required and Skip or Done closes it.
//
// Daemon out: run {text}                      (Try it: the normal path, the result card is the bar's)
// Host out  : openSection(id)                 the wizard closes itself and asks the host to open Settings at `id`; an id
//                                             this build has no page for is ignored by the host
// The step contract (ob, setup, live, osName, busy, send, advance, skip, back) is the same as the other screens.
FocusScope {
    id: root

    // ---- step contract ----
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: "linux"
    property bool busy: false
    property real maxCardHeight: 460
    signal send(string cmd, var payload)
    signal advance()
    signal skip()
    signal back()
    signal openSection(string id)
    function onShown() { frame.focusHeading() }

    readonly property var cards: Tour.CARDS

    implicitWidth: frame.implicitWidth
    implicitHeight: frame.implicitHeight

    function tryCard(card) {
        var text = card && card.say ? String(card.say).trim() : ""
        if (text !== "" && !busy) send("run", { text: text })
    }
    function setUpCard(card) { if (card && card.section) openSection(card.section) }

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "tour"
        maxCardHeight: root.maxCardHeight
        title: qsTr("What Nimbus can do")
        lead: qsTr("A quick look. Set up what you want now, or find it later in Settings.")
        primaryText: qsTr("Done")
        skipText: qsTr("Skip")
        showDots: false
        focus: true
        onPrimary: root.skip()
        onSkip: root.skip()
        onBack: root.back()

        Repeater {
            id: rows
            model: root.cards
            delegate: TourCard {
                required property var modelData
                required property int index
                Layout.fillWidth: true
                card: modelData
                divider: index < rows.count - 1
                onTryIt: function (c) { root.tryCard(c) }
                onSetUp: function (c) { root.setUpCard(c) }
            }
        }
    }
}
