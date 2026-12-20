pragma ComponentBehavior: Bound
// The "Camera use" card: what has used the camera (one tile per feature) or the result of the camera self test.
// Counters only. Lives inside ResultCard (kind "camera_ledger"), so the card chrome and padding come from there.
import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: led
    required property var ui
    required property var payload
    property color tone: ui.cyan
    signal action(string what, var arg)
    readonly property var p: payload || ({})
    readonly property bool selftest: p.mode === "selftest"
    readonly property bool bad: selftest && p.passed === false && !!(p.checks && p.checks.length)
    readonly property color mint: "#80e3bc"
    readonly property color amber: "#ffca89"     // the one caution hue: frames went to a cloud model
    readonly property bool symbols: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    spacing: 12

    RowLayout {
        Layout.fillWidth: true
        spacing: 7
        Text {
            text: led.symbols ? (led.p.icon || "shield") : ""
            visible: led.symbols
            font.family: "Material Symbols Rounded"; font.pixelSize: 18; color: led.tone
        }
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
            text: led.p.title || "Camera use"
            font.family: led.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold; color: led.tone
        }
    }
    ColumnLayout {
        Layout.fillWidth: true
        spacing: 3
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
            text: led.p.headline || ""
            font.family: led.ui.sans; font.pixelSize: 23; font.weight: Font.Bold
            color: led.bad ? led.ui.danger : led.ui.ink
        }
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
            visible: text !== ""
            text: led.p.sub || ""
            font.family: led.ui.sans; font.pixelSize: 13; color: led.ui.dim
        }
    }

    // ---- history: one tile per feature
    Repeater {
        model: led.selftest ? [] : (led.p.tiles || [])
        delegate: Rectangle {
            id: tile
            required property var modelData
            Layout.fillWidth: true
            implicitHeight: 58; radius: 14
            color: Qt.rgba(1, 1, 1, 0.06); border.color: Qt.rgba(1, 1, 1, 0.07)
            ColumnLayout {
                anchors.verticalCenter: parent.verticalCenter
                x: 14; width: parent.width - 28 - right.width - 12
                spacing: 2
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    text: tile.modelData.title
                    font.family: led.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: led.ui.ink
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    text: "Last used " + tile.modelData.last_used
                    font.family: led.ui.sans; font.pixelSize: 12; color: led.ui.dim
                }
            }
            ColumnLayout {
                id: right
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: parent.right; anchors.rightMargin: 14
                spacing: 2
                Text {
                    Layout.alignment: Qt.AlignRight; textFormat: Text.PlainText
                    text: tile.modelData.count + (tile.modelData.count === 1 ? " use · " : " uses · ") + tile.modelData.seconds
                    font.family: led.ui.sans; font.pixelSize: 13; color: led.ui.ink
                    font.features: { "tnum": 1 }
                }
                Text {
                    Layout.alignment: Qt.AlignRight
                    visible: tile.modelData.cloud === true; textFormat: Text.PlainText
                    text: "Cloud " + tile.modelData.cloud_seconds
                    font.family: led.ui.sans; font.pixelSize: 12; font.weight: Font.DemiBold; color: led.amber
                }
            }
        }
    }

    // ---- self test: one 14 px row per check
    ColumnLayout {
        Layout.fillWidth: true
        visible: led.selftest
        spacing: 7
        Repeater {
            model: led.selftest ? (led.p.checks || []) : []
            delegate: RowLayout {
                id: crow
                required property var modelData
                Layout.fillWidth: true
                spacing: 9
                Text {
                    Layout.preferredWidth: 18
                    horizontalAlignment: Text.AlignHCenter
                    text: led.symbols ? (crow.modelData.ok ? "check_circle" : "cancel") : (crow.modelData.ok ? "✓" : "✗")
                    font.family: led.symbols ? "Material Symbols Rounded" : led.ui.sans
                    font.pixelSize: led.symbols ? 18 : 14
                    color: crow.modelData.ok ? led.mint : led.ui.danger
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    text: crow.modelData.label
                    font.family: led.ui.sans; font.pixelSize: 14; color: led.ui.ink
                }
                Text {
                    visible: text !== ""; elide: Text.ElideRight; textFormat: Text.PlainText
                    Layout.maximumWidth: 150
                    text: crow.modelData.note || ""
                    font.family: led.ui.sans; font.pixelSize: 12; color: led.ui.dim
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            visible: !!led.p.holders && led.p.holders.length > 0
            implicitHeight: held.implicitHeight + 20; radius: 14
            color: Qt.rgba(1, 1, 1, 0.06); border.color: Qt.rgba(1, 1, 1, 0.07)
            Text {
                id: held
                anchors.verticalCenter: parent.verticalCenter
                x: 14; width: parent.width - 28; wrapMode: Text.Wrap; textFormat: Text.PlainText
                text: "Also holding a camera right now: " + (led.p.holders || []).join(", ")
                font.family: led.ui.sans; font.pixelSize: 13; color: led.ui.ink
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            visible: text !== ""
            text: led.p.holders_note || ""
            font.family: led.ui.sans; font.pixelSize: 12; color: led.ui.dim
        }
    }

    RowLayout {
        Layout.fillWidth: true
        Item { Layout.fillWidth: true }
        NimbusButton {
            ui: led.ui
            text: "Camera off"; symbol: "videocam_off"; fallback: "×"
            primary: true; accent: led.ui.danger
            implicitHeight: 36
            hint: "Stop every camera feature now"
            guarded: true
            onClicked: if (armed) led.ui.toClient({ cmd: "camera", op: "kill", source: "ledger-card" })
        }
    }
}
