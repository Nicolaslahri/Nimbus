import QtQuick
import QtQuick.Layouts
import ".."
import "../c"
import "Timecode.js" as TC

// One proposed / applied / failed edit. Enter = Apply, Undo or Retry. Up/Down move between edits.
// Tab reaches the buttons inside the row. Thumbs only appear once an edit has run.
FocusScope {
    id: root
    property var op: ({})
    property int pos: 0
    property int count: 0
    property real fps: 24
    property bool hours: false
    property bool selected: false
    property bool online: true
    property bool busy: false
    property string rating: ""              // "" | good | bad | bad-open
    signal activated()
    signal primaryRequested()                // Apply / Retry
    signal undoRequested()
    signal rateRequested(string verdict)
    signal noteSubmitted(string note)
    signal noteSkipped()
    signal moveRequested(int delta)

    readonly property string status: op.status || "proposed"
    readonly property var rg: TC.rangeOf(op)
    readonly property string labelText: op.label || ""
    readonly property string statusText: status === "applied" ? qsTr("Applied") : status === "failed" ? qsTr("Failed") : qsTr("Proposed")
    readonly property string statusTone: status === "applied" ? "success" : status === "failed" ? "danger" : "accent"
    readonly property string statusGlyph: status === "applied" ? "check_circle" : status === "failed" ? "error" : "radio_button_unchecked"
    readonly property string offlineReason: qsTr("Premiere is not connected")
    readonly property string spokenRange: rg.ok ? qsTr("From %1 to %2, %3 long").arg(TC.words(rg.a)).arg(TC.words(rg.b)).arg(TC.words(rg.b - rg.a)) : ""

    implicitHeight: col.implicitHeight + 24
    implicitWidth: 360
    activeFocusOnTab: true
    opacity: 1
    Accessible.role: Accessible.ListItem
    Accessible.name: labelText
    Accessible.description: statusText + ". " + spokenRange + ". " + (count > 0 ? qsTr("%1 of %2").arg(pos + 1).arg(count) : "")
    Accessible.selected: selected
    Accessible.focusable: true
    Accessible.onPressAction: root.status === "applied" ? undoRequested() : primaryRequested()

    property bool mouseFocused: false
    Keys.onPressed: function (e) {
        mouseFocused = false
        if (e.key === Qt.Key_Down) { moveRequested(1); e.accepted = true }
        else if (e.key === Qt.Key_Up) { moveRequested(-1); e.accepted = true }
        else if (e.key === Qt.Key_Home) { moveRequested(-1000); e.accepted = true }
        else if (e.key === Qt.Key_End) { moveRequested(1000); e.accepted = true }
        else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && root.online && !root.busy) {
            if (root.status === "applied") undoRequested(); else primaryRequested()
            e.accepted = true
        }
    }

    Rectangle {
        id: face
        anchors.fill: parent
        radius: Theme.r.md
        color: root.selected ? Theme.surfaceRaised : Qt.alpha(Theme.text, tap.pressed ? 0.06 : hover.hovered ? 0.035 : 0)
        border.width: 1
        border.color: root.status === "failed" ? Theme.tint(Theme.danger, 0.55) : Theme.hc ? Theme.text : Theme.stroke
        Behavior on color { ColorAnimation { duration: Motion.fast } }
        Rectangle {
            visible: root.selected
            width: 3; height: 18; radius: 1.5
            x: LayoutMirroring.enabled ? parent.width - 3 : 0
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.accent
        }
    }
    HoverHandler { id: hover }
    TapHandler { id: tap; onTapped: { root.mouseFocused = true; self.forceActiveFocus(); root.activated() } }

    ColumnLayout {
        id: col
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Icon {
                name: root.statusGlyph; size: 20
                color: root.status === "applied" ? Theme.success : root.status === "failed" ? Theme.danger : Theme.accentText
                filled: root.status === "applied"
                Layout.alignment: Qt.AlignTop
            }
            Label {
                Layout.fillWidth: true
                text: root.labelText
                role: "bodyStrong"
                maximumLineCount: 2
                elide: Text.ElideRight
                Accessible.ignored: true
            }
            Badge { text: root.statusText; tone: root.statusTone; Layout.alignment: Qt.AlignTop; Accessible.ignored: true }
        }

        // timecodes: spoken in words through the row description, caps are visual only
        RowLayout {
            visible: root.rg.ok
            Layout.fillWidth: true
            Layout.leftMargin: 30
            spacing: 8
            KeyCap { keys: [TC.fmt(root.rg.a, root.fps, root.hours)]; Accessible.ignored: true }
            Icon { name: "arrow_forward"; size: 16; color: Theme.textFaint; Accessible.ignored: true }
            KeyCap { keys: [TC.fmt(root.rg.b, root.fps, root.hours)]; Accessible.ignored: true }
            Label { text: TC.span(root.rg.b - root.rg.a); role: "caption"; faint: true; wrapMode: Text.NoWrap; Accessible.ignored: true }
            Item { Layout.fillWidth: true }
        }

        Label {
            visible: root.status === "failed" && (root.op.error || "") !== ""
            Layout.fillWidth: true
            Layout.leftMargin: 30
            text: root.op.error || ""
            role: "caption"
            color: Theme.danger
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 30
            spacing: 8
            Button {
                id: act
                visible: root.status !== "applied"
                text: root.status === "failed" ? qsTr("Retry") : qsTr("Apply")
                iconName: root.status === "failed" ? "replay" : "check"
                variant: root.status === "failed" ? "secondary" : "primary"
                enabled: root.online && !root.busy
                busy: root.busy
                reason: root.online ? "" : root.offlineReason
                Accessible.name: (root.status === "failed" ? qsTr("Retry ") : qsTr("Apply ")) + root.labelText
                onClicked: root.primaryRequested()
            }
            Button {
                visible: root.status === "applied"
                text: qsTr("Undo")
                iconName: "undo"
                enabled: root.online && !root.busy
                busy: root.busy
                reason: root.online ? "" : root.offlineReason
                Accessible.name: qsTr("Undo ") + root.labelText
                onClicked: root.undoRequested()
            }
            Item { Layout.fillWidth: true }
            IconButton {
                visible: root.status !== "proposed"
                iconName: "thumb_up"
                tip: qsTr("Good edit")
                selected: root.rating === "good"
                Accessible.name: qsTr("Good edit: ") + root.labelText
                onClicked: root.rateRequested("good")
            }
            IconButton {
                visible: root.status !== "proposed"
                iconName: "thumb_down"
                tip: qsTr("Needs work")
                selected: root.rating === "bad" || root.rating === "bad-open"
                Accessible.name: qsTr("Needs work: ") + root.labelText
                onClicked: root.rateRequested("bad")
            }
        }

        // optional note after a thumbs-down
        ColumnLayout {
            id: noteBox
            visible: root.rating === "bad-open"
            Layout.fillWidth: true
            Layout.leftMargin: 30
            spacing: 8
            TextField {
                id: note
                Layout.fillWidth: true
                placeholder: qsTr("What went wrong? (optional)")
                clearable: false
                onAccepted: root.noteSubmitted(text)
                Keys.onEscapePressed: root.noteSkipped()
            }
            RowLayout {
                spacing: 8
                Button { text: qsTr("Send"); variant: "primary"; onClicked: root.noteSubmitted(note.text) }
                Button { text: qsTr("Skip"); variant: "subtle"; onClicked: root.noteSkipped() }
                Item { Layout.fillWidth: true }
            }
        }
    }
    onRatingChanged: if (rating === "bad-open") Qt.callLater(function () { note.forceActiveFocus() })

    // keyboard focus ring for the row itself (buttons inside draw their own)
    Item { id: self; focus: true }
    Rectangle {
        visible: self.activeFocus && !root.mouseFocused
        anchors.fill: face
        anchors.margins: -2
        radius: Theme.r.md + 2
        color: "transparent"
        border.width: Theme.focusW
        border.color: Theme.focusRing
        z: 100
        Accessible.ignored: true
    }
}
