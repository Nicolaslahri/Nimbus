import QtQuick
import QtQuick.Layouts

// BindDiff: what Nimbus would change, shown before anything is written.
//   mode "diff"  Hyprland: the exact lines that will be added, as a diff, with "Add" and "Not now". Nothing is written until Add.
//   mode "copy"  any other desktop: the bind lines, with a Copy button. Nimbus writes nothing.
// state: ask | working | added | declined | copied | error. Look tokens only. Added lines are cyan, removed lines danger red, the
// rest dim; the sign is always printed too, so colour is never the only cue.
Rectangle {
    id: root
    property string mode: "diff"
    property string path: ""
    property string diff: ""
    property var lines: []                    // bind lines (copy mode, and a plain-text fallback)
    property string state: "ask"
    property string backup: ""
    property string errorText: ""
    signal add()
    signal notNow()
    signal copied()

    readonly property string fileName: path === "" ? "hyprland.conf" : path.split("/").pop()
    property string shortPath: path                 // the path as the user knows it (~/.config/hypr/hyprland.conf)
    readonly property var rows: {
        var out = []
        var src = mode === "diff" ? diff.split("\n") : lines
        for (var i = 0; i < src.length; ++i) {
            var l = src[i]
            if (mode === "diff") {
                if (l === "" || l.indexOf("--- ") === 0 || l.indexOf("+++ ") === 0 || l.indexOf("@@") === 0) continue
                if (l.substring(1).trim() === "") continue     // blank spacer lines add nothing to read
                out.push({ sign: l.charAt(0) === "+" || l.charAt(0) === "-" ? l.charAt(0) : " ", text: l.substring(1) })
            } else {
                out.push({ sign: " ", text: l })
            }
        }
        return out
    }
    readonly property string plainText: mode === "diff"
        ? rows.filter(function (r) { return r.sign === "+" }).map(function (r) { return r.text }).join("\n")
        : lines.join("\n")

    function copyText() {
        clip.text = plainText
        clip.selectAll()
        clip.copy()
        clip.text = ""
        root.state = "copied"
        root.copied()
        copiedTimer.restart()
    }
    TextEdit { id: clip; visible: false }
    Timer { id: copiedTimer; interval: 1600; onTriggered: if (root.state === "copied") root.state = "ask" }

    implicitWidth: 560
    implicitHeight: col.implicitHeight + 28
    radius: Look.rTile
    color: Look.tile
    border.width: 1
    border.color: Look.tileLine
    Accessible.role: Accessible.Grouping
    Accessible.name: mode === "diff" ? qsTr("Lines to add to %1").arg(fileName) : qsTr("Shortcut lines to bind yourself")

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
        spacing: 10

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            Txt {
                Layout.fillWidth: true; role: "step"
                text: root.mode === "diff" ? qsTr("Add these lines to %1?").arg(root.fileName) : qsTr("Bind these keys in your desktop settings")
            }
            Txt {
                Layout.fillWidth: true; role: "detail"
                text: root.mode === "diff" ? (root.state === "added" ? root.shortPath
                                   : root.shortPath !== "" ? root.shortPath + qsTr(". Nothing changes until you press Add.") : qsTr("Nothing changes until you press Add."))
                                           : qsTr("Nimbus cannot bind keys on this desktop. Nothing was changed.")
            }
        }

        // the lines
        Rectangle {
            Layout.fillWidth: true
            visible: root.rows.length > 0
            implicitHeight: Math.min(132, codeCol.implicitHeight + 20)
            radius: Look.rInput
            color: Look.input
            border.width: 1
            border.color: Look.tileLine
            Flickable {
                id: codeFlick
                anchors { fill: parent; margins: 10 }
                contentWidth: codeCol.implicitWidth
                contentHeight: codeCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentHeight > height || contentWidth > width
                Column {
                    id: codeCol
                    spacing: 2
                    Repeater {
                        model: root.rows
                        Row {
                            required property var modelData
                            spacing: 8
                            Text {
                                text: parent.modelData.sign
                                color: parent.modelData.sign === "+" ? Look.cyan : parent.modelData.sign === "-" ? Look.danger : Look.dim
                                font.family: Look.mono; font.pixelSize: Look.sizeFine
                                Accessible.ignored: true
                            }
                            Text {
                                text: parent.modelData.text
                                textFormat: Text.PlainText
                                color: parent.modelData.sign === "+" ? Look.ink : parent.modelData.sign === "-" ? Look.danger : Look.dim
                                font.family: Look.mono; font.pixelSize: Look.sizeFine
                                renderType: Text.NativeRendering
                                Accessible.ignored: true
                            }
                        }
                    }
                }
            }
            Accessible.role: Accessible.StaticText
            Accessible.name: root.plainText
        }

        // actions
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            visible: root.state === "ask" || root.state === "working" || root.state === "copied" || root.state === "declined"
            Txt {
                Layout.fillWidth: true
                role: "detail"
                visible: root.state === "declined" || root.state === "copied"
                text: root.state === "copied" ? qsTr("Copied.") : qsTr("Not added. Your config was not changed.")
                color: root.state === "copied" ? Look.cyan : Look.dim
            }
            Item { Layout.fillWidth: true; visible: !(root.state === "declined" || root.state === "copied") }
            Btn {
                visible: root.mode === "diff" && root.state !== "declined"
                text: qsTr("Not now")
                enabled: root.state === "ask"
                onClicked: root.notNow()
            }
            Btn {
                visible: root.mode === "diff"
                text: root.state === "declined" ? qsTr("Add after all") : qsTr("Add")
                iconName: "add"
                selected: true
                busy: root.state === "working"
                onClicked: if (root.state !== "working") root.add()
            }
            Btn {
                visible: root.mode === "copy"
                text: qsTr("Copy")
                iconName: "content_copy"
                selected: true
                onClicked: root.copyText()
            }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: root.state === "added"
            spacing: 8
            Glyph { name: "check_circle"; size: 20; color: Look.cyan; Layout.alignment: Qt.AlignTop }
            Txt {
                Layout.fillWidth: true; role: "detail"; color: Look.ink
                text: root.backup !== "" ? qsTr("Added to %1. A backup is next to it.").arg(root.fileName) : qsTr("Already in %1. Nothing to change.").arg(root.fileName)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: root.state === "error"
            spacing: 8
            Glyph { name: "error"; size: 20; color: Look.danger; Layout.alignment: Qt.AlignTop }
            Txt { Layout.fillWidth: true; role: "detail"; color: Look.ink; text: root.errorText !== "" ? root.errorText : qsTr("Nimbus could not change your config. Nothing was written.") }
            Btn { text: qsTr("Try again"); selected: true; onClicked: root.add() }
        }
    }
}
