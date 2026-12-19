import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// answer: {text, q?}. Reads like prose; long answers scroll inside the card (Up/Down/PageUp/PageDown).
FocusScope {
    id: root
    property var payload: ({})
    readonly property string copyText: payload.text || ""
    signal copy(string text)
    readonly property int maxH: 232
    implicitWidth: 560
    implicitHeight: col.implicitHeight
    activeFocusOnTab: flick.contentHeight > flick.height
    Accessible.role: Accessible.Grouping
    Accessible.name: payload.q ? qsTr("Answer to %1").arg(payload.q) : qsTr("Answer")

    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.sm
        RowLayout {
            visible: !!root.payload.q
            Layout.fillWidth: true
            Label { Layout.fillWidth: true; text: root.payload.q || ""; role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Item {
              Layout.fillWidth: true
              Layout.preferredHeight: Math.min(body.implicitHeight, root.maxH)
              FocusRing { target: flick; gap: 0; active: flick.activeFocus && flick.contentHeight > flick.height }
            Flickable {
                id: flick
                anchors.fill: parent
                contentWidth: width
                contentHeight: body.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                focus: true
                T.ScrollBar.vertical: Scroller {}
                Keys.onPressed: (e) => {
                    var step = 36
                    if (e.key === Qt.Key_Down) contentY = Math.min(contentHeight - height, contentY + step)
                    else if (e.key === Qt.Key_Up) contentY = Math.max(0, contentY - step)
                    else if (e.key === Qt.Key_PageDown) contentY = Math.min(contentHeight - height, contentY + height * 0.9)
                    else if (e.key === Qt.Key_PageUp) contentY = Math.max(0, contentY - height * 0.9)
                    else return
                    e.accepted = true
                }
                Label {
                    id: body
                    width: flick.width - Theme.sp.sm
                    text: root.payload.text || ""
                    role: "bodyLg"
                    Accessible.name: text
                }
            }
                // more below: fade the cut line so it reads as scrollable, not clipped
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                    height: 28
                    visible: flick.contentHeight > flick.height && flick.contentY < flick.contentHeight - flick.height - 1
                    gradient: Gradient {
                        GradientStop { position: 0; color: Qt.alpha(Theme.surfaceBase, 0) }
                        GradientStop { position: 1; color: Theme.surfaceBase }
                    }
                }
            }
            CopyButton { id: cb; value: root.copyText; what: qsTr("answer"); Layout.alignment: Qt.AlignTop; onCopy: (t) => root.copy(t) }
        }
    }
    function copyNow() { cb.trigger() }
}
