import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T

// Card chrome for every step: title 19 DemiBold, lead 15, a body slot (children go there), and one action row
// with Back, the progress dots, Skip and the single primary. Radius 24, navy gradient, 1 px hairline, padding 20.
//
// The body scrolls when the card would be taller than maxCardHeight, so large text and Devanagari never clip.
// Gate, do not grey out: with primaryEnabled false the primary is hidden until the step can really continue.
FocusScope {
    id: root
    property var ob: ({})
    property string stepId: ""
    property string title: ""
    property string lead: ""
    property string primaryText: qsTr("Continue")
    property string primaryIcon: ""
    property bool primaryEnabled: true
    property bool primaryBusy: false
    property string skipText: ""
    property bool showBack: dots.position !== 0          // the first step has nothing to go back to
    property bool showDots: true
    property real maxCardHeight: 460
    property color accent: Look.cyan              // border tint for state; hairline unless set by the step
    property bool tinted: false
    default property alias body: bodyCol.data
    readonly property bool hasLead: lead !== ""
    signal primary()
    signal skip()
    signal back()

    function focusHeading() { heading.forceActiveFocus(Qt.OtherFocusReason) }
    function activatePrimary() { if (primaryEnabled && !primaryBusy) primary() }
    // Scroll the body so `item` (a descendant of the body slot) is in view; an item taller than the view lines up at its top.
    // Runs after the layout has settled (a card that just opened has not grown yet when its signal arrives).
    property Item _want: null
    function revealItem(item) {
        var n = item
        while (n && n !== bodyCol) n = n.parent
        if (!n) return                       // not inside the scrolling body: nothing to bring into view
        _want = item
        revealTimer.restart()
    }
    Timer { id: revealTimer; interval: 40; onTriggered: root._reveal(root._want) }
    function _reveal(item) {
        if (!item) return
        var top = item.mapToItem(bodyCol, 0, 0).y
        var bottom = top + item.height
        var y = flick.contentY
        if (item.height > flick.height || top < y) y = top - 6
        else if (bottom > y + flick.height) y = bottom - flick.height + 6
        flick.contentY = Math.max(0, Math.min(y, flick.contentHeight - flick.height))
    }

    implicitWidth: Look.cardWidth
    implicitHeight: card.implicitHeight
    Accessible.role: Accessible.Pane
    Accessible.name: title
    Keys.onReturnPressed: function (e) { activatePrimary(); e.accepted = primaryEnabled }
    Keys.onEnterPressed: function (e) { activatePrimary(); e.accepted = primaryEnabled }
    Keys.onPressed: function (e) {
        if ((e.modifiers & Qt.AltModifier) && e.key === Qt.Key_Left && showBack) { back(); e.accepted = true }
    }

    Rectangle {
        id: card
        width: parent.width
        implicitHeight: col.implicitHeight + Look.padY * 2
        radius: Look.rCard
        gradient: Gradient {
            GradientStop { position: 0; color: root.tinted ? Qt.tint(Look.cardTop, Qt.alpha(root.accent, 0.06)) : Look.cardTop }
            GradientStop { position: 1; color: Look.cardBottom }
        }
        border.width: 1
        border.color: root.tinted ? Qt.alpha(root.accent, 0.28) : Look.hairline

        ColumnLayout {
            id: col
            x: Look.pad; y: Look.padY
            width: parent.width - Look.pad * 2
            spacing: Look.gap

            FocusScope {
                id: heading
                Layout.fillWidth: true
                implicitHeight: head.implicitHeight
                activeFocusOnTab: false
                Accessible.role: Accessible.Heading
                Accessible.name: dots.position >= 0 ? qsTr("%1. Step %2 of %3").arg(root.title).arg(dots.position + 1).arg(dots.items.length) : root.title
                Accessible.focusable: true
                ColumnLayout {
                    id: head
                    width: parent.width
                    spacing: 6
                    Txt { Layout.fillWidth: true; role: "title"; text: root.title; Accessible.ignored: true }
                    Txt { visible: root.hasLead; Layout.fillWidth: true; role: "lead"; text: root.lead; Accessible.ignored: true }
                }
            }

            Connections {      // keyboard focus must never land on something scrolled out of view
                target: root.Window.window
                function onActiveFocusItemChanged() { root.revealItem(root.Window.window.activeFocusItem) }
            }

            Flickable {
                id: flick
                Layout.fillWidth: true
                readonly property real chrome: Look.padY * 2 + heading.implicitHeight + actions.implicitHeight + Look.gap * 2
                Layout.preferredHeight: Math.max(0, Math.min(bodyCol.implicitHeight, root.maxCardHeight - chrome))
                visible: bodyCol.children.length > 0
                contentWidth: width
                contentHeight: bodyCol.implicitHeight
                clip: contentHeight > height
                interactive: contentHeight > height
                boundsBehavior: Flickable.StopAtBounds
                flickableDirection: Flickable.VerticalFlick
                T.ScrollBar.vertical: T.ScrollBar { policy: flick.contentHeight > flick.height ? T.ScrollBar.AlwaysOn : T.ScrollBar.AlwaysOff; implicitWidth: 6 }
                ColumnLayout { id: bodyCol; width: flick.width; spacing: Look.gap - 2 }
            }

            RowLayout {
                id: actions
                Layout.fillWidth: true
                spacing: 8
                Btn { visible: root.showBack; iconName: "arrow_back"; text: qsTr("Back"); onClicked: root.back() }
                Item { Layout.fillWidth: true; Layout.preferredHeight: 1
                    ProgressDots { id: dots; visible: root.showDots && items.length > 1 && parent.width > implicitWidth + 8
                        anchors.centerIn: parent; ob: root.ob; current: root.stepId } }
                Btn { visible: root.skipText !== ""; text: root.skipText; onClicked: root.skip() }
                Btn {
                    visible: root.primaryEnabled
                    primary: true
                    text: root.primaryText
                    iconName: root.primaryIcon
                    busy: root.primaryBusy
                    implicitHeight: 38
                    onClicked: root.activatePrimary()
                }
            }
        }
    }
}
