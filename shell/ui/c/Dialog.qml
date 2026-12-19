import QtQuick
import QtQuick.Layouts
import QtQuick.Shapes
import ".."

// Modal confirm over a scrim. Safe action (Cancel) is first-focused, so Return never approves.
// holdToConfirm: hold the confirm button / Enter / Space for 1 s. Tab is trapped; focus is restored on close.
// Layer-shell hosts: request KeyboardFocus.Exclusive while `shown`, release when it turns false.
FocusScope {
    id: root
    property string title: ""
    property string body: ""
    property string confirmText: qsTr("Confirm")
    property string cancelText: qsTr("Cancel")
    property bool destructive: false
    property bool holdToConfirm: false
    property int holdMs: 1000
    property int countdownS: 0               // >0 = auto-reject ring
    property bool shown: false
    property int dialogWidth: 420
    default property alias preview: previewCol.data
    signal accepted()
    signal rejected()
    signal countdownTick(int remaining)
    property int remaining: countdownS
    property Item _restore: null
    anchors.fill: parent
    visible: shown
    focus: shown
    Accessible.role: Accessible.AlertMessage
    Accessible.name: title
    Accessible.description: body

    function open() {
        _restore = Window.window ? Window.window.activeFocusItem : null
        remaining = countdownS
        shown = true
        cancelBtn.forceActiveFocus(Qt.TabFocusReason)
    }
    function close() {
        shown = false
        if (_restore) _restore.forceActiveFocus()
    }
    function _accept() { close(); accepted() }
    function _reject() { close(); rejected() }
    Keys.onEscapePressed: _reject()

    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
        opacity: root.shown ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Motion.base } }
        MouseArea { anchors.fill: parent }          // swallow clicks; scrim never dismisses a risky prompt
    }
    Item {
        id: card
        width: Math.min(root.dialogWidth, root.width - 32)
        height: col.implicitHeight + 48
        anchors.centerIn: parent
        scale: root.shown || Motion.reduced ? 1 : Motion.popFrom
        opacity: root.shown ? 1 : 0
        Behavior on scale { NumberAnimation { duration: Motion.slow; easing.type: Motion.enter } }
        Behavior on opacity { NumberAnimation { duration: Motion.base } }
        Elevation { level: 3; radius: Theme.r.lg }
        Rectangle {
            anchors.fill: parent; radius: Theme.r.lg; color: Theme.surfaceBase
            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
        }
        ColumnLayout {
            id: col
            anchors.fill: parent; anchors.margins: 24
            spacing: 12
            RowLayout {
                spacing: 12
                Label { Layout.fillWidth: true; text: root.title; role: "title" }
                Item {
                    visible: root.countdownS > 0
                    implicitWidth: 32; implicitHeight: 32
                    Accessible.ignored: true
                    Shape {
                        anchors.fill: parent
                        preferredRendererType: Shape.CurveRenderer
                        ShapePath { fillColor: "transparent"; strokeColor: Theme.stroke; strokeWidth: 3
                            PathAngleArc { centerX: 16; centerY: 16; radiusX: 13; radiusY: 13; startAngle: 0; sweepAngle: 360 } }
                        ShapePath { fillColor: "transparent"; strokeColor: root.remaining <= 10 ? Theme.warning : Theme.accent; strokeWidth: 3; capStyle: ShapePath.RoundCap
                            PathAngleArc { centerX: 16; centerY: 16; radiusX: 13; radiusY: 13; startAngle: -90
                                sweepAngle: root.countdownS > 0 ? 359.9 * root.remaining / root.countdownS : 0 } }
                    }
                    Text { anchors.centerIn: parent; text: root.remaining; color: Theme.text; font: Type.font("caption"); Accessible.ignored: true }
                }
            }
            Label { visible: root.body !== ""; Layout.fillWidth: true; text: root.body; dim: true }
            ColumnLayout { id: previewCol; Layout.fillWidth: true; spacing: 8 }
            Label { visible: root.holdToConfirm; Layout.fillWidth: true; role: "caption"; faint: true
                text: qsTr("Hold the button for one second to confirm.") }
            RowLayout {
                Layout.fillWidth: true; Layout.topMargin: 8
                spacing: 8
                Item { Layout.fillWidth: true }
                Button {
                    id: cancelBtn
                    text: root.cancelText
                    variant: "secondary"
                    large: true
                    KeyNavigation.tab: confirmBtn
                    KeyNavigation.backtab: confirmBtn
                    onClicked: root._reject()
                }
                Button {
                    id: confirmBtn
                    text: root.confirmText
                    variant: root.destructive ? "dangerSolid" : "primary"
                    large: true
                    property real hold: 0
                    KeyNavigation.tab: cancelBtn
                    KeyNavigation.backtab: cancelBtn
                    onClicked: if (!root.holdToConfirm) root._accept()
                    onPressedChanged: if (root.holdToConfirm) { pressed ? holdAnim.restart() : _release() }
                    function _release() { holdAnim.stop(); hold = 0 }
                    Keys.onPressed: function (e) {
                        if (root.holdToConfirm && !e.isAutoRepeat && (e.key === Qt.Key_Return || e.key === Qt.Key_Enter || e.key === Qt.Key_Space)) {
                            holdAnim.restart(); e.accepted = true
                        }
                    }
                    Keys.onReleased: function (e) {
                        if (root.holdToConfirm && !e.isAutoRepeat && (e.key === Qt.Key_Return || e.key === Qt.Key_Enter || e.key === Qt.Key_Space)) {
                            _release(); e.accepted = true
                        }
                    }
                    Keys.onReturnPressed: {}
                    Keys.onEnterPressed: {}
                    NumberAnimation { id: holdAnim; target: confirmBtn; property: "hold"; from: 0; to: 1; duration: root.holdMs
                        onFinished: { confirmBtn.hold = 0; root._accept() } }
                    Rectangle {
                        visible: confirmBtn.hold > 0
                        anchors.left: parent.left; anchors.bottom: parent.bottom
                        width: parent.width * confirmBtn.hold; height: 4; radius: 2
                        color: root.destructive ? Theme.textOnDanger : Theme.textOnAccent
                    }
                }
            }
        }
    }
    Timer {
        interval: 1000; repeat: true
        running: root.shown && root.countdownS > 0
        onTriggered: {
            root.remaining -= 1
            if (root.remaining === 30 || root.remaining === 10) root.countdownTick(root.remaining)
            if (root.remaining <= 0) root._reject()
        }
    }
}
