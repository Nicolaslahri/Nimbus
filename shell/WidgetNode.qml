pragma ComponentBehavior: Bound
// One node of a widget picture (see docs/widgets.md). The frame is already resolved by widgets.py: every {{ }} is
// filled in, so this only draws. Used by WidgetView.qml on Linux and on Windows.
// A QML type cannot instantiate itself, so the owner (WidgetView.qml) hands every node the Component to use for its
// children in `self`: a delegate that is this same type. Containers just Repeat it over their children.
import QtQuick
import QtQuick.Layouts

Loader {
    id: ld
    required property var node
    required property var ui
    property bool inRow: false
    property string childAlign: "start"
    property Component self: null     // the Component for a child node (see above)
    signal act(string name, var args)

    readonly property string kind: node && node.type ? node.type : ""
    readonly property bool grows: node && (node.grow === true || node.type === "spacer")
    Layout.fillWidth: ld.inRow ? ld.grows : (ld.kind !== "button" && ld.kind !== "image" || ld.grows)
    Layout.fillHeight: ld.grows
    Layout.preferredWidth: node && node.width !== undefined ? Number(node.width) : -1
    Layout.preferredHeight: node && node.height !== undefined && kind !== "progress" ? Number(node.height) : -1
    Layout.alignment: ld.inRow ? Qt.AlignVCenter : (childAlign === "center" ? Qt.AlignHCenter : childAlign === "end" ? Qt.AlignRight : Qt.AlignLeft)
    opacity: node && node.opacity !== undefined ? Number(node.opacity) : 1
    sourceComponent: kind === "column" ? colC : kind === "row" ? rowC : kind === "stack" ? stackC : kind === "text" ? textC
                   : kind === "image" ? imageC : kind === "progress" ? progressC : kind === "button" ? buttonC
                   : kind === "divider" ? dividerC : kind === "spacer" ? spacerC : null

    function tone(name, fallback) {
        const n = String(name || "")
        if (n === "") return fallback
        if (n === "cyan") return ld.ui.cyan
        if (n === "violet") return ld.ui.violet
        if (n === "ink") return ld.ui.ink
        if (n === "dim") return ld.ui.dim
        if (n === "danger") return ld.ui.danger
        if (n === "warn") return "#ffca82"
        if (n === "ok") return "#8fefcd"
        return /^#[0-9a-fA-F]{3,8}$/.test(n) ? n : fallback
    }
    function num(v, d) { const x = Number(v); return isFinite(x) && v !== "" && v !== null && v !== undefined ? x : d }

    Component {
        id: colC
        ColumnLayout {
            readonly property string childAlign: ld.node.align || "start"
            readonly property bool isRow: false
            spacing: ld.num(ld.node.spacing, 6)
            Repeater {
                model: ld.node.children || []
                delegate: ld.self
            }
        }
    }
    Component {
        id: rowC
        RowLayout {
            readonly property string childAlign: "start"
            readonly property bool isRow: true
            spacing: ld.num(ld.node.spacing, 6)
            Repeater {
                model: ld.node.children || []
                delegate: ld.self
            }
        }
    }
    Component {
        id: stackC
        Item {   // children drawn on top of each other from the top-left corner
            readonly property string childAlign: "start"
            readonly property bool isRow: false
            implicitWidth: childrenRect.x + childrenRect.width
            implicitHeight: childrenRect.y + childrenRect.height
            Repeater {
                model: ld.node.children || []
                delegate: ld.self
            }
        }
    }
    Component {
        id: textC
        Text {
            width: ld.width
            text: ld.node.text === undefined || ld.node.text === null ? "" : String(ld.node.text)
            textFormat: Text.PlainText
            color: ld.tone(ld.node.color, ld.ui.ink)
            font.family: ld.node.mono ? "monospace" : ld.ui.sans
            font.pixelSize: Math.max(8, Math.min(120, ld.num(ld.node.size, 14)))
            font.weight: ld.node.weight === "bold" ? Font.Bold : ld.node.weight === "medium" ? Font.Medium : Font.Normal
            horizontalAlignment: ld.node.align === "center" ? Text.AlignHCenter : ld.node.align === "end" ? Text.AlignRight : Text.AlignLeft
            maximumLineCount: Math.max(1, ld.num(ld.node.lines, 1))
            wrapMode: maximumLineCount > 1 ? Text.Wrap : Text.NoWrap
            elide: Text.ElideRight
        }
    }
    Component {
        id: imageC
        Image {
            // network or local files only: no data:, qrc: or other schemes
            source: /^(https?|file):\/\//.test(String(ld.node.src || "")) ? ld.node.src : ""
            asynchronous: true
            fillMode: ld.node.fit === "contain" ? Image.PreserveAspectFit : Image.PreserveAspectCrop
            width: ld.num(ld.node.width, 64); height: ld.num(ld.node.height, 64)
            sourceSize.width: width * 2; sourceSize.height: height * 2
        }
    }
    Component {
        id: progressC
        ColumnLayout {
            id: pr
            readonly property bool ring: ld.node.style === "ring"
            readonly property real frac: Math.max(0, Math.min(1, ld.num(ld.node.fraction, 0)))
            readonly property color accent: ld.tone(ld.node.color, ld.ui.cyan)
            spacing: 4
            width: ld.width
            Text {
                visible: !pr.ring && text !== ""
                text: ld.node.label === undefined || ld.node.label === null ? "" : String(ld.node.label)
                textFormat: Text.PlainText
                color: ld.ui.dim; font.family: ld.ui.sans; font.pixelSize: 12
                Layout.fillWidth: true; elide: Text.ElideRight
            }
            Rectangle {
                visible: !pr.ring
                Layout.fillWidth: true
                implicitHeight: Math.max(2, Math.min(24, ld.num(ld.node.height, 6)))
                radius: height / 2
                color: Qt.rgba(1, 1, 1, 0.10)
                Rectangle {
                    width: parent.width * pr.frac; height: parent.height; radius: parent.radius
                    color: pr.accent
                    Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                }
            }
            Item {
                visible: pr.ring
                implicitWidth: ld.num(ld.node.height, 64); implicitHeight: implicitWidth
                Layout.alignment: Qt.AlignHCenter
                Canvas {
                    id: cv
                    anchors.fill: parent
                    onPaint: {
                        const c = getContext("2d"); c.reset()
                        const r = width / 2 - 5, cx = width / 2, cy = height / 2
                        c.lineWidth = 6; c.lineCap = "round"
                        c.strokeStyle = "rgba(255,255,255,0.10)"
                        c.beginPath(); c.arc(cx, cy, r, 0, Math.PI * 2); c.stroke()
                        if (pr.frac > 0) {
                            c.strokeStyle = pr.accent
                            c.beginPath(); c.arc(cx, cy, r, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * pr.frac); c.stroke()
                        }
                    }
                    Connections { target: pr; function onFracChanged() { cv.requestPaint() } function onAccentChanged() { cv.requestPaint() } }
                    onWidthChanged: requestPaint()
                }
                Text {
                    anchors.centerIn: parent
                    text: ld.node.label === undefined || ld.node.label === null ? "" : String(ld.node.label)
                    textFormat: Text.PlainText
                    color: ld.ui.ink; font.family: ld.ui.sans; font.pixelSize: 13; font.weight: Font.Medium
                }
            }
        }
    }
    Component {
        id: buttonC
        NimbusButton {
            ui: ld.ui
            text: ld.node.text === undefined || ld.node.text === null ? "" : String(ld.node.text)
            symbol: ld.node.icon || ""
            fallback: ""
            primary: ld.node.style !== "ghost"
            accent: ld.tone(ld.node.color, ld.ui.cyan)
            hint: text
            onClicked: ld.act(String(ld.node.action || ""), ld.node.args || ({}))
        }
    }
    Component {
        id: dividerC
        Rectangle { height: 1; width: ld.width; color: ld.tone(ld.node.color, ld.ui.hairline) }
    }
    Component { id: spacerC; Item { implicitHeight: 1; implicitWidth: 1 } }
}
