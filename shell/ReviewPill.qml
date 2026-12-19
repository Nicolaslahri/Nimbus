import QtQuick
import QtQuick.Layouts
import QtQuick.Shapes

// The review pause card: the short hold before Nimbus does the final, hard-to-undo thing you asked for (send, post,
// submit...). A cyan ring drains while the pointer rests on the button; "Cancel" stops it, "Send now" skips the wait.
// Shared by the Linux shell and the Windows bar. It never takes keyboard focus: Esc reaches the daemon through the
// bar's global shortcut, so typing in another app is never interrupted.
//
// Contract with the host (`ui`): ui.review = {id, category, label, short, seconds, t0 (ms), kind, canMouseCancel,
// detail, ended}, ui.reviewAnswer("cancel" | "now"), plus the shell palette (cyan, danger, ink, dim, glassHi, sans).
Rectangle {
    id: pill
    required property var ui
    readonly property var r: ui.review
    readonly property string rid: r ? r.id : ""
    readonly property string ended: r && r.ended ? r.ended : ""     // "" while counting; fired | instant | cancelled | target_lost
    readonly property bool counting: r !== null && ended === ""
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font

    property real now: Date.now()
    property real popFrom: 0.95             // start scale of the pop-in (lower in orb-only mode: it grows out of the orb)
    property bool answered: false           // a button was pressed: wait for the daemon's review_end
    readonly property real total: r ? Math.max(0.1, r.seconds) : 1
    readonly property real remaining: r ? Math.max(0, Math.min(total, total - (now - r.t0) / 1000)) : 0
    readonly property real fraction: remaining / total
    readonly property int numeral: Math.ceil(remaining - 0.0001)

    // "Send now", "Post now", "Merge now"... from `short` when it is a single word or already "<verb> now", else the category.
    readonly property var verbs: ({ message: "Send", email: "Send", post: "Post", submit: "Submit", calendar: "Accept",
                                    git: "Merge", bulk_delete: "Delete", command: "Run", order_final: "Order" })
    readonly property string nowText: {
        const s = r && r.short ? String(r.short).trim() : ""
        if (/^[A-Za-z]+ now$/i.test(s)) return s.charAt(0).toUpperCase() + s.slice(1).toLowerCase()
        if (/^[A-Za-z]+$/.test(s)) return s.charAt(0).toUpperCase() + s.slice(1).toLowerCase() + " now"
        return (r && verbs[r.category] ? verbs[r.category] : "Do it") + " now"
    }
    readonly property string noun: r && r.short && /^[A-Za-z]+$/.test(String(r.short).trim()) ? String(r.short).trim().toLowerCase()
                                   : r && r.category === "email" ? "send" : "action"
    readonly property bool keyboardKind: r !== null && (r.kind === "keyboard" || r.kind === "command")
    readonly property string hint: {
        if (!r) return ""
        if (r.kind === "command" && r.detail) return r.detail
        if (!keyboardKind && r.canMouseCancel === true) return "Say “wait”, press Esc, or move the mouse to stop."
        return "Say “wait” or press Esc to stop."
    }

    Layout.fillWidth: true
    implicitHeight: 72
    visible: (ui.expanded || ui.heroCollapsed === true) && r !== null
    radius: 22
    transformOrigin: Item.Center
    gradient: Gradient {
        orientation: Gradient.Horizontal
        GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(pill.ui.cyan, 0.13)) }
        GradientStop { position: 1; color: "#fa181a2b" }
    }
    border.color: Qt.alpha(ui.cyan, 0.28)
    Accessible.role: Accessible.Pane
    Accessible.name: r ? "Review pause. " + r.label + " in " + numeral + " seconds" : ""

    onRidChanged: { now = Date.now(); answered = false; leave.stop(); if (visible) arrive.restart() }
    onVisibleChanged: if (visible) { now = Date.now(); arrive.restart() }
    onEndedChanged: if (ended !== "") leave.restart()

    ParallelAnimation {
        id: arrive
        NumberAnimation { target: pill; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: pill; property: "scale"; from: pill.popFrom; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }
    // On "fired" the ring turns into a check for a moment, then the card fades; any other ending fades at once.
    SequentialAnimation {
        id: leave
        PauseAnimation { duration: pill.ended === "fired" ? 200 : 0 }
        NumberAnimation { target: pill; property: "opacity"; to: 0; duration: 160 }
    }
    Timer {
        running: pill.visible && pill.counting; interval: 33; repeat: true
        onTriggered: pill.now = Date.now()
    }

    function press(what) {
        if (!counting || answered) return
        answered = true
        ui.reviewAnswer(what)
    }

    // ---- ring
    Item {
        id: ring
        x: 18; y: (parent.height - height) / 2
        width: 44; height: 44
        readonly property bool done: pill.ended === "fired"
        Rectangle {
            anchors.fill: parent; radius: width / 2
            color: Qt.alpha(pill.ui.cyan, 0.16); opacity: ring.done ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 140 } }
        }
        Shape {
            anchors.fill: parent; antialiasing: true; opacity: ring.done ? 0 : 1
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: "#20ffffff"; strokeWidth: 3; fillColor: "transparent"
                PathAngleArc { centerX: 22; centerY: 22; radiusX: 20; radiusY: 20; startAngle: -90; sweepAngle: 359.9 }
            }
            ShapePath {
                strokeColor: pill.ui.cyan; strokeWidth: 3; fillColor: "transparent"; capStyle: ShapePath.RoundCap
                PathAngleArc { centerX: 22; centerY: 22; radiusX: 20; radiusY: 20; startAngle: -90; sweepAngle: Math.max(0.1, pill.fraction * 359.9) }
            }
        }
        Text {
            anchors.centerIn: parent; visible: !ring.done
            text: pill.numeral
            color: pill.ui.ink; font.family: pill.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
        Text {
            anchors.centerIn: parent; visible: ring.done
            text: pill.icons ? "check" : "✓"
            color: pill.ui.cyan; font.pixelSize: 24
            font.family: pill.icons ? "Material Symbols Rounded" : pill.ui.sans
        }
    }

    // ---- words
    ColumnLayout {
        x: 76; y: 0; height: parent.height
        width: buttons.x - 76 - 14
        spacing: 3
        Item { Layout.fillHeight: true }
        RowLayout {
            spacing: 5
            Text {
                text: pill.icons ? "schedule" : "◔"
                color: pill.ui.cyan; font.pixelSize: 18
                font.family: pill.icons ? "Material Symbols Rounded" : pill.ui.sans
            }
            Text {
                text: "Review"
                color: pill.ui.cyan; font.family: pill.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold
            }
        }
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText; maximumLineCount: 1
            text: pill.r ? pill.r.label : ""
            color: pill.ui.ink; font.family: pill.ui.sans; font.pixelSize: 15
        }
        Text {
            Layout.fillWidth: true; maximumLineCount: 1; textFormat: Text.PlainText
            elide: pill.r && pill.r.kind === "command" && pill.r.detail ? Text.ElideMiddle : Text.ElideRight
            text: pill.hint
            color: pill.ui.dim; font.family: pill.ui.sans; font.pixelSize: 12
        }
        Item { Layout.fillHeight: true }
    }

    // ---- buttons (never take focus)
    RowLayout {
        id: buttons
        x: parent.width - width - 18; y: (parent.height - height) / 2
        spacing: 8
        opacity: pill.counting ? 1 : 0.5
        NimbusButton {
            objectName: "reviewCancel"
            ui: pill.ui; selected: true; accent: pill.ui.danger; implicitHeight: 36
            focusPolicy: Qt.NoFocus; activeFocusOnTab: false
            enabled: pill.counting && !pill.answered
            text: "Cancel  ·  Esc"
            hint: "Cancel the " + pill.noun
            onClicked: pill.press("cancel")
        }
        NimbusButton {
            objectName: "reviewNow"
            ui: pill.ui; primary: true; accent: pill.ui.cyan; implicitHeight: 36
            focusPolicy: Qt.NoFocus; activeFocusOnTab: false
            enabled: pill.counting && !pill.answered
            text: pill.nowText
            onClicked: pill.press("now")
        }
    }
}
