import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Measures the live Theme token pairs. Re-evaluates whenever a token changes.
// `failures` lists the checks under target; `accentFails` is true when the accent as a fill/ring is too faint.
Item {
    id: root
    property bool expanded: false
    function row(id, label, hint, fg, bg, need) {
        var r = Theme.contrast(fg, bg)
        return { id: id, label: label, hint: hint, fg: fg, bg: bg, need: need, ratio: r, ok: r >= need - 0.005 }
    }
    readonly property var checks: {
        var s = Theme.surfaceBase
        var worstStatus = Math.min(Theme.contrast(Theme.success, s), Theme.contrast(Theme.warning, s), Theme.contrast(Theme.danger, s))
        var list = [
            row("text", qsTr("Body text"), qsTr("Text on cards"), Theme.text, s, 4.5),
            row("dim", qsTr("Secondary text"), qsTr("Help lines and subtitles"), Theme.textDim, s, 4.5),
            row("faint", qsTr("Captions"), qsTr("Smallest text"), Theme.textFaint, s, 4.5),
            row("accentText", qsTr("Accent text"), qsTr("Links and selected labels"), Theme.accentText, s, 4.5),
            row("onAccent", qsTr("Button label"), qsTr("Text on the accent fill"), Theme.textOnAccent, Theme.accentFill, 4.5),
            row("accentFill", qsTr("Accent shapes"), qsTr("Sliders, toggles, progress"), Theme.accentFill, s, 3.0),
            row("focus", qsTr("Focus ring"), qsTr("Keyboard focus outline"), Theme.focusRing, Theme.bg, 3.0),
            row("border", qsTr("Field borders"), qsTr("Inputs and unchecked toggles"), Theme.strokeStrong, Theme.surfaceInput, 3.0)
        ]
        var st = row("status", qsTr("Status colours"), qsTr("Success, warning and danger (lowest)"), Theme.success, s, 4.5)
        st.ratio = worstStatus; st.ok = worstStatus >= 4.5 - 0.005
        list.push(st)
        return list
    }
    readonly property var failures: checks.filter(function (c) { return !c.ok })
    readonly property bool accentFails: failures.some(function (c) { return c.id === "accentFill" || c.id === "focus" })
    readonly property real accentRatio: Theme.contrast(Theme.accentFill, Theme.surfaceBase)

    implicitWidth: 480
    implicitHeight: col.implicitHeight

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right }
        spacing: Theme.sp.sm

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Icon { name: root.failures.length === 0 ? "check_circle" : "warning"; size: 20
                color: root.failures.length === 0 ? Theme.success : Theme.warning }
            Label {
                Layout.fillWidth: true
                role: "bodyStrong"
                wrapMode: Text.Wrap
                text: root.failures.length === 0
                    ? qsTr("All %1 colour checks pass").arg(root.checks.length)
                    : qsTr("%1 of %2 colour checks are below target").arg(root.failures.length).arg(root.checks.length)
            }
            Button {
                variant: "subtle"
                text: root.expanded ? qsTr("Hide details") : qsTr("Show details")
                iconName: root.expanded ? "expand_less" : "expand_more"
                onClicked: root.expanded = !root.expanded
                Accessible.name: text
            }
        }

        ColumnLayout {
            visible: root.expanded
            Layout.fillWidth: true
            spacing: 0
            Repeater {
                model: root.checks
                Item {
                    id: line
                    required property var modelData
                    required property int index
                    Layout.fillWidth: true
                    implicitHeight: Math.max(44, lr.implicitHeight + Theme.sp.sm * 2)
                    Accessible.role: Accessible.StaticText
                    Accessible.name: qsTr("%1: %2 to 1, %3").arg(modelData.label).arg(modelData.ratio.toFixed(1))
                        .arg(modelData.ok ? qsTr("passes") : qsTr("below the %1 to 1 target").arg(modelData.need))
                    RowLayout {
                        id: lr
                        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
                        spacing: Theme.sp.md
                        // sample: the real pair, so you can see it
                        Rectangle {
                            implicitWidth: 40; implicitHeight: 28; radius: Theme.r.xs
                            color: line.modelData.bg
                            border.width: 1; border.color: Theme.stroke
                            Text {
                                anchors.centerIn: parent; text: "Aa"; color: line.modelData.fg
                                font: Type.font("bodyStrong"); renderType: Text.NativeRendering
                                Accessible.ignored: true
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 0
                            Label { Layout.fillWidth: true; text: line.modelData.label; wrapMode: Text.Wrap }
                            Label { Layout.fillWidth: true; text: line.modelData.hint; role: "caption"; dim: true; wrapMode: Text.Wrap }
                        }
                        Label { text: line.modelData.ratio.toFixed(1) + " : 1"; role: "mono"; dim: true }
                        Badge {
                            text: line.modelData.ok ? qsTr("Pass") : qsTr("Low")
                            icon: line.modelData.ok ? "check" : "warning"
                            tone: line.modelData.ok ? "success" : "warning"
                        }
                    }
                    Rectangle {
                        visible: line.index < root.checks.length - 1
                        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
                        height: 1; color: Theme.stroke
                    }
                }
            }
            Label {
                Layout.fillWidth: true; Layout.topMargin: Theme.sp.sm
                wrapMode: Text.Wrap; role: "caption"; faint: true
                text: qsTr("Targets: 4.5 to 1 for text, 3 to 1 for shapes and outlines. Nimbus lightens or darkens accent text on its own to meet them.")
            }
        }
    }
}
