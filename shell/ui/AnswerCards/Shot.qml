import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// shot: {path, name?}. Preview + path; Reveal / Copy path. Missing file shows a calm placeholder.
FocusScope {
    id: root
    property var payload: ({})
    signal copy(string text)
    signal action(string id)
    readonly property string path: (payload.path || "").replace(/\\/g, "/")
    readonly property string fileName: payload.name || path.split("/").pop()
    readonly property string folder: path.length > fileName.length ? path.slice(0, path.length - fileName.length - 1) : ""
    readonly property string copyText: path
    implicitWidth: 560
    implicitHeight: row.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Screenshot %1").arg(fileName)
    Accessible.description: folder

    RowLayout {
        id: row
        width: parent.width
        spacing: Theme.sp.lg
        Rectangle {
            Layout.preferredWidth: 200; Layout.preferredHeight: 120
            Layout.alignment: Qt.AlignTop
            radius: Theme.r.sm
            color: Theme.surfaceInput
            border.width: 1; border.color: Theme.stroke
            clip: true
            Icon { anchors.centerIn: parent; visible: img.status !== Image.Ready; name: "movie"; size: 24; color: Theme.textFaint }
            Image {
                id: img
                anchors.fill: parent; anchors.margins: 1
                asynchronous: true
                fillMode: Image.PreserveAspectFit
                sourceSize.width: 400
                source: root.path === "" ? "" : "file://" + (root.path.startsWith("/") ? "" : "/") + encodeURI(root.path).replace(/#/g, "%23").replace(/\?/g, "%3F")
                opacity: status === Image.Ready ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: Motion.base } }
                Accessible.ignored: true
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: Theme.sp.xs
            Label { Layout.fillWidth: true; text: root.fileName; role: "bodyStrong"; wrapMode: Text.NoWrap; elide: Text.ElideMiddle }
            Label { Layout.fillWidth: true; text: root.folder; role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideMiddle; visible: root.folder !== "" }
            Item { Layout.preferredHeight: Theme.sp.sm }
            RowLayout {
                spacing: Theme.sp.sm
                Button { text: qsTr("Show in folder"); iconName: "folder"; onClicked: root.action("reveal") }
                Button { text: qsTr("Open"); iconName: "open_in_new"; onClicked: root.action("open") }
                CopyButton { id: cb; value: root.copyText; what: qsTr("path"); onCopy: (t) => root.copy(t) }
            }
        }
    }
    function copyNow() { cb.trigger() }
}
