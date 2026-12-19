import QtQuick
import QtQuick.Layouts
import "."

// Browser half of the Connect step. A view: StepConnect owns the daemon traffic and passes state in.
//
// phase: idle (not installed yet) | waiting (code shown) | connected | error | nobrowser
Rectangle {
    id: root
    objectName: "extensionCard"
    property string phase: "idle"
    property var browsers: []             // [{id, name, ext_url}]
    property string selected: ""          // browser id picked for the install
    property string code: ""
    property string extensionDir: ""
    property string connectedApp: ""      // "Chrome"; "" when the daemon could not tell
    property var error: null              // {code, detail} from the daemon
    property bool copied: false
    property bool pathCopied: false
    property bool primaryAction: true     // one primary per screen: StepConnect says whether this card owns it

    signal pick(string browserId)
    signal install()
    signal showCode()
    signal copy()
    signal copyPath()
    signal recheck()
    signal fix(string command)

    readonly property string browserName: {
        for (var i = 0; i < browsers.length; i++) if (browsers[i].id === selected) return browsers[i].name
        return browsers.length > 0 ? browsers[0].name : ""
    }
    readonly property bool done: phase === "connected"
    readonly property Item tail: phase === "error" ? errorBox : waitRow      // the part the step scrolls into view

    implicitWidth: Look.cardWidth - 2 * Look.pad
    implicitHeight: col.implicitHeight + 32
    radius: Look.rTile
    color: Look.tile
    border.width: 1
    border.color: done ? Qt.alpha(Look.cyan, 0.4) : Look.tileLine
    Behavior on border.color { ColorAnimation { duration: Look.hoverMs } }
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Browser")
    Accessible.description: done ? qsTr("Connected") : phase === "waiting" ? qsTr("Waiting for the extension") : qsTr("Not connected")

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 16 }
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Rectangle {
                Layout.alignment: Qt.AlignTop
                implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                color: root.done ? Qt.alpha(Look.cyan, 0.16) : Look.tile
                Glyph { anchors.centerIn: parent; name: root.done ? "check" : "language"; size: 20; color: root.done ? Look.cyan : Look.ink }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Txt {
                    Layout.fillWidth: true
                    role: "step"
                    text: root.done ? (root.connectedApp !== "" ? qsTr("Connected to %1.").arg(root.connectedApp) : qsTr("Connected to your browser."))
                                    : qsTr("Let Nimbus use your browser.")
                }
                Txt {
                    Layout.fillWidth: true
                    visible: !root.done
                    role: "detail"
                    text: qsTr("The extension lets Nimbus read and click in tabs. It only acts when you ask.")
                }
            }
        }

        ColumnLayout {      // no supported browser
            visible: root.phase === "nobrowser"
            Layout.fillWidth: true
            spacing: 10
            Txt { Layout.fillWidth: true; role: "detail"; text: qsTr("No supported browser found. Install Chrome, Edge or Brave, then check again.") }
            Btn { text: qsTr("Check again"); iconName: "refresh"; onClicked: root.recheck() }
        }

        ColumnLayout {      // idle: what was found, one primary
            visible: root.phase === "idle"
            Layout.fillWidth: true
            spacing: 10
            Txt { Layout.fillWidth: true; role: "fine"
                  text: root.browsers.length > 1 ? qsTr("Found on this PC. Pick one.") : qsTr("Found on this PC: %1.").arg(root.browserName) }
            Flow {
                visible: root.browsers.length > 1
                Layout.fillWidth: true
                spacing: 8
                Repeater {
                    model: root.browsers
                    delegate: Btn {
                        required property var modelData
                        readonly property bool on: modelData.id === root.selected
                        text: modelData.name
                        iconName: on ? "check" : ""
                        selected: on
                        onClicked: root.pick(modelData.id)
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Btn { primary: root.primaryAction; selected: !root.primaryAction; text: qsTr("Install extension"); iconName: "extension"; onClicked: root.install() }
                Btn { text: qsTr("Show pairing code"); onClicked: root.showCode() }
            }
        }

        ColumnLayout {      // waiting or problem: the folder, then the code
            visible: root.phase === "waiting" || root.phase === "error"
            Layout.fillWidth: true
            spacing: 10

            Txt {
                Layout.fillWidth: true
                visible: root.extensionDir !== ""
                role: "detail"
                text: qsTr("In %1, turn on Developer mode, choose Load unpacked, and pick this folder.").arg(root.browserName !== "" ? root.browserName : qsTr("your browser"))
            }
            RowLayout {
                visible: root.extensionDir !== ""
                Layout.fillWidth: true
                spacing: 8
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: pathText.implicitHeight + 18
                    radius: Look.rInput; color: Look.input; border.width: 1; border.color: Look.tileLine
                    Txt {
                        id: pathText
                        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 10 }
                        role: "fine"
                        color: Look.ink
                        font.family: Look.mono
                        wrapMode: Text.WrapAnywhere
                        text: root.extensionDir
                    }
                }
                Btn {
                    text: root.pathCopied ? qsTr("Copied") : qsTr("Copy path")
                    iconName: root.pathCopied ? "check" : "content_copy"
                    selected: root.pathCopied
                    onClicked: root.copyPath()
                }
            }

            PairCode { Layout.fillWidth: true; code: root.code; copied: root.copied; onCopy: root.copy() }
            Txt { Layout.fillWidth: true; role: "body"; text: qsTr("Open the Nimbus extension and paste this code.") }
            RowLayout {
                id: waitRow
                visible: root.phase === "waiting"
                spacing: 8
                Rectangle {
                    width: 8; height: 8; radius: 4; color: Look.violet
                    SequentialAnimation on opacity {
                        running: root.phase === "waiting" && !Look.reducedMotion && root.visible
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.35; duration: 700; easing.type: Easing.InOutSine }
                        NumberAnimation { to: 1; duration: 700; easing.type: Easing.InOutSine }
                    }
                }
                Txt { role: "detail"; text: qsTr("Waiting for the extension") }
            }
        }

        ErrorPanel {
            id: errorBox
            visible: root.phase === "error" && root.error !== null
            Layout.fillWidth: true
            code: root.error ? root.error.code : "unknown"
            detail: root.error ? (root.error.detail || "") : ""
            primaryFix: root.primaryAction
            onFix: (command) => root.fix(command)
        }
    }

    opacity: 0
    scale: Look.arriveScale
    Component.onCompleted: arrive.start()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: root; property: "opacity"; to: 1; duration: Look.arrive }
        NumberAnimation { target: root; property: "scale"; to: 1; duration: Look.pop; easing.type: Easing.OutCubic }
    }
}
