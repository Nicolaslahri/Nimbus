pragma ComponentBehavior: Bound
// AI-made widgets: the preview card, the placed widgets, and the "remove it?" question. Every value arrives from
// widget_ai.py as plain text and numbers; the optional `qml` string was checked there against an allow-list.
import QtQuick
import QtQuick.Layouts

Item {
    id: wc
    required property var ui          // the shell root: palette, fonts
    property var d: null              // {mode, items: [{id, title, accent, width, blocks, qml, data, ...}], say}
    signal action(string what, var arg)

    readonly property string mode: d ? (d.mode || "placed") : "placed"
    readonly property var items: d && d.items ? d.items : []
    readonly property bool single: items.length === 1
    readonly property color tone: single && items[0].accent ? items[0].accent : ui.cyan
    property real now: Date.now() / 1000
    implicitWidth: 640
    implicitHeight: col.implicitHeight

    Timer { running: wc.visible; interval: 1000; repeat: true; onTriggered: wc.now = Date.now() / 1000 }
    // Keep the values fresh at the pace the widget asked for (the daemon answers with a quiet card).
    Timer {
        running: wc.visible && wc.items.length > 0 && wc.mode !== "confirm_remove"
        repeat: true
        interval: 1000 * Math.max(15, wc.items.reduce((m, i) => Math.min(m, i.refresh || 60), 3600))
        onTriggered: wc.action("widget_poll", { id: wc.d.id, mode: wc.mode })
    }

    function clock(s) {
        s = Math.max(0, Math.round(s))
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
        const pad = n => (n < 10 ? "0" : "") + n
        return h ? h + ":" + pad(m) + ":" + pad(x) : pad(m) + ":" + pad(x)
    }
    function until(s) {
        s = Math.max(0, Math.round(s))
        const dd = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60)
        return dd > 0 ? dd + "d " + h + "h" : h + "h " + m + "m"
    }

    component Sym: Text {
        property real size: 18
        font.family: "Material Symbols Rounded"; font.pixelSize: size; color: wc.ui.ink
    }
    component Label: Text {
        property real size: 14
        property bool bold: false
        font.family: wc.ui.sans; font.pixelSize: size; font.weight: bold ? Font.DemiBold : Font.Normal
        textFormat: Text.PlainText
        color: wc.ui.ink; elide: Text.ElideRight
    }

    ColumnLayout {
        id: col
        width: parent.width
        spacing: 12

        Label {
            visible: wc.mode === "confirm_remove" || (wc.d && wc.d.say && wc.mode === "preview")
            Layout.fillWidth: true
            text: wc.d && wc.d.say ? wc.d.say : ""
            color: wc.mode === "confirm_remove" ? wc.ui.danger : wc.ui.dim
            size: 13; bold: wc.mode === "confirm_remove"
        }

        Flow {
            Layout.fillWidth: true
            spacing: 12
            Repeater {
                model: wc.items
                delegate: Rectangle {
                    id: tile
                    required property var modelData
                    readonly property color accent: modelData.accent || wc.ui.cyan
                    width: Math.min(modelData.width || 310, wc.width)
                    height: inner.implicitHeight + 28
                    radius: 18
                    color: Qt.rgba(1, 1, 1, 0.06)
                    border.color: Qt.alpha(accent, 0.35)

                    ColumnLayout {
                        id: inner
                        x: 14; y: 14; width: parent.width - 28
                        spacing: 8
                        RowLayout {
                            Layout.fillWidth: true; spacing: 6
                            Sym { text: tile.modelData.icon || "widgets"; color: tile.accent; size: 16 }
                            Label { Layout.fillWidth: true; text: tile.modelData.title; color: tile.accent; bold: true; size: 12 }
                        }
                        Label {
                            visible: !!tile.modelData.error
                            Layout.fillWidth: true; text: tile.modelData.error || ""
                            color: wc.ui.danger; size: 11; wrapMode: Text.WordWrap; elide: Text.ElideNone
                        }
                        Repeater {
                            model: tile.modelData.blocks
                            delegate: ColumnLayout {
                                id: blk
                                required property var modelData
                                readonly property string kind: modelData.type
                                readonly property real remaining: kind === "pomodoro"
                                    ? (modelData.running ? Math.max(0, modelData.ends - wc.now) : modelData.remaining) : 0
                                Layout.fillWidth: true
                                spacing: 4

                                Label {
                                    visible: blk.kind === "text"
                                    Layout.fillWidth: true
                                    text: blk.modelData.text || ""
                                    size: blk.modelData.size || 15; bold: !!blk.modelData.bold
                                    horizontalAlignment: blk.modelData.align === "center" ? Text.AlignHCenter
                                                       : blk.modelData.align === "right" ? Text.AlignRight : Text.AlignLeft
                                    wrapMode: Text.WordWrap; elide: Text.ElideNone
                                }
                                // value
                                Label { visible: blk.kind === "value" && !!blk.modelData.label; Layout.fillWidth: true
                                        text: blk.modelData.label || ""; color: wc.ui.dim; size: 12 }
                                Label { visible: blk.kind === "value"; Layout.fillWidth: true; text: blk.modelData.value || ""
                                        size: 30; bold: true; color: blk.modelData.trend > 0 ? "#9debd0" : blk.modelData.trend < 0 ? wc.ui.danger : wc.ui.ink }
                                Label { visible: blk.kind === "value" && !!blk.modelData.sub; Layout.fillWidth: true
                                        text: blk.modelData.sub || ""; color: wc.ui.dim; size: 12 }
                                // list
                                Repeater {
                                    model: blk.kind === "list" ? blk.modelData.rows : []
                                    delegate: ColumnLayout {
                                        id: row
                                        required property var modelData
                                        Layout.fillWidth: true; spacing: 0
                                        Label { Layout.fillWidth: true; text: row.modelData.title; size: 13 }
                                        Label { visible: !!row.modelData.sub; Layout.fillWidth: true; text: row.modelData.sub
                                                color: wc.ui.dim; size: 11 }
                                    }
                                }
                                Label { visible: blk.kind === "list" && blk.modelData.rows.length === 0; Layout.fillWidth: true
                                        text: blk.modelData.empty || ""; color: wc.ui.dim; size: 13 }
                                // countdown
                                Label { visible: blk.kind === "countdown" && !!blk.modelData.label; Layout.fillWidth: true
                                        text: blk.modelData.label || ""; color: wc.ui.dim; size: 12 }
                                Label { visible: blk.kind === "countdown"; Layout.fillWidth: true
                                        text: wc.now >= blk.modelData.until ? "Done" : wc.until(blk.modelData.until - wc.now)
                                        size: 28; bold: true }
                                Rectangle {
                                    visible: blk.kind === "countdown"; Layout.fillWidth: true; implicitHeight: 6; radius: 3; color: "#20ffffff"
                                    Rectangle {
                                        height: parent.height; radius: 3; color: tile.accent
                                        width: parent.width * Math.max(0, Math.min(1, (wc.now - blk.modelData.start)
                                               / Math.max(1, blk.modelData.until - blk.modelData.start)))
                                    }
                                }
                                // pomodoro
                                Label { visible: blk.kind === "pomodoro"; Layout.fillWidth: true
                                        text: (blk.modelData.label || "") + (blk.modelData.round ? "  ·  round " + blk.modelData.round + " of " + blk.modelData.cycles : "")
                                        color: wc.ui.dim; size: 12 }
                                Label { visible: blk.kind === "pomodoro"; Layout.fillWidth: true; text: wc.clock(blk.remaining)
                                        size: 40; bold: true }
                                Rectangle {
                                    visible: blk.kind === "pomodoro"; Layout.fillWidth: true; implicitHeight: 6; radius: 3; color: "#20ffffff"
                                    Rectangle {
                                        height: parent.height; radius: 3; color: tile.accent
                                        width: parent.width * (blk.modelData.total > 0 ? Math.max(0, Math.min(1, 1 - blk.remaining / blk.modelData.total)) : 0)
                                    }
                                }
                                RowLayout {
                                    visible: blk.kind === "pomodoro"; Layout.fillWidth: true; spacing: 6
                                    NimbusButton {
                                        ui: wc.ui; accent: tile.accent; primary: true; implicitHeight: 32
                                        text: blk.modelData.running ? "Pause" : "Start"
                                        onClicked: wc.action("widget_pomodoro", { id: tile.modelData.id, op: "toggle", mode: wc.mode })
                                    }
                                    NimbusButton {
                                        ui: wc.ui; accent: tile.accent; selected: true; implicitHeight: 32; text: "Skip"
                                        onClicked: wc.action("widget_pomodoro", { id: tile.modelData.id, op: "skip", mode: wc.mode })
                                    }
                                    NimbusButton {
                                        ui: wc.ui; accent: tile.accent; selected: true; implicitHeight: 32; text: "Reset"
                                        onClicked: wc.action("widget_pomodoro", { id: tile.modelData.id, op: "reset", mode: wc.mode })
                                    }
                                }
                                // progress
                                RowLayout {
                                    visible: blk.kind === "progress"; Layout.fillWidth: true
                                    Label { Layout.fillWidth: true; text: blk.modelData.label || ""; color: wc.ui.dim; size: 12 }
                                    Label { text: blk.modelData.text || ""; size: 12; bold: true }
                                }
                                Rectangle {
                                    visible: blk.kind === "progress"; Layout.fillWidth: true; implicitHeight: 6; radius: 3; color: "#20ffffff"
                                    Rectangle {
                                        height: parent.height; radius: 3; color: tile.accent
                                        width: parent.width * (blk.modelData.fraction || 0)
                                        Behavior on width { NumberAnimation { duration: 340; easing.type: Easing.OutCubic } }
                                    }
                                }
                                // spark
                                Label { visible: blk.kind === "spark" && !!blk.modelData.label; Layout.fillWidth: true
                                        text: blk.modelData.label || ""; color: wc.ui.dim; size: 11 }
                                Row {
                                    visible: blk.kind === "spark"; Layout.fillWidth: true; Layout.preferredHeight: 38
                                    spacing: 2
                                    Repeater {
                                        model: blk.kind === "spark" ? blk.modelData.points : []
                                        delegate: Item {
                                            id: bar
                                            required property real modelData
                                            width: Math.max(2, (tile.width - 28) / Math.max(1, blk.modelData.points.length) - 2); height: 38
                                            Rectangle {
                                                width: parent.width; radius: 1; color: Qt.alpha(tile.accent, 0.8)
                                                height: 3 + 35 * bar.modelData; anchors.bottom: parent.bottom
                                            }
                                        }
                                    }
                                }
                                Rectangle { visible: blk.kind === "divider"; Layout.fillWidth: true; implicitHeight: 1; color: "#20ffffff" }
                            }
                        }
                        // optional sandboxed QML: parsed against an allow-list by the daemon, given only data, now and ui
                        Item {
                            id: custom
                            visible: !!tile.modelData.qml
                            Layout.fillWidth: true
                            Layout.preferredHeight: child ? Math.max(child.height, child.implicitHeight) : 0
                            property var child: null
                            function setup(obj) {
                                obj.values = tile.modelData.data || ({})
                                obj.ui = ({ ink: wc.ui.ink, dim: wc.ui.dim, cyan: wc.ui.cyan, violet: wc.ui.violet, danger: wc.ui.danger })
                                obj.now = wc.now
                                obj.width = Qt.binding(() => custom.width)
                                return obj
                            }
                            function build() {
                                if (child) { child.destroy(); child = null }
                                if (!tile.modelData.qml) return
                                try {
                                    child = setup(Qt.createQmlObject(tile.modelData.qml, custom, "nimbus-widget"))
                                } catch (e) { console.warn("widget qml refused:", e) }
                            }
                            Component.onCompleted: build()
                            Binding { target: custom.child; property: "now"; value: wc.now; when: custom.child !== null }
                        }
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Label {
                Layout.fillWidth: true
                visible: wc.mode === "preview"
                text: "Say what to change, like “make it smaller and blue”"
                color: wc.ui.dim; size: 12
            }
            Label {
                Layout.fillWidth: true
                visible: wc.mode !== "preview"
                text: ""
            }
            NimbusButton {
                ui: wc.ui; accent: wc.tone; selected: true; implicitHeight: 36
                visible: wc.mode === "preview"; text: "Discard"
                onClicked: wc.action("widget_discard", { id: wc.d.id })
            }
            NimbusButton {
                ui: wc.ui; accent: wc.tone; primary: true; implicitHeight: 36; symbol: "push_pin"
                visible: wc.mode === "preview"; text: "Place"
                onClicked: wc.action("widget_place", { id: wc.d.id })
            }
            NimbusButton {
                ui: wc.ui; accent: wc.ui.danger; selected: true; implicitHeight: 36
                visible: wc.mode === "placed" && wc.single; text: "Remove"
                onClicked: wc.action("widget_remove", { id: wc.d.id })
            }
            NimbusButton {
                ui: wc.ui; accent: wc.tone; selected: true; implicitHeight: 36
                visible: wc.mode === "confirm_remove"; text: "Keep"
                onClicked: wc.action("dismiss", null)
            }
            NimbusButton {
                ui: wc.ui; accent: wc.ui.danger; primary: true; implicitHeight: 36
                visible: wc.mode === "confirm_remove"; text: "Remove"
                onClicked: wc.action("widget_remove_yes", { id: wc.d.id })
            }
        }
    }
}
