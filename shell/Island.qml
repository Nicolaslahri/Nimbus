// The island: running things (timers, reminders, now playing) live here as small pills once their card has been
// seen for a moment, out of the way of the work area. Click a pill to open its full card; click again to close.
// Where it sits is a setting (top centre, top right, bottom right).
import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland

PanelWindow {
    id: island
    required property var ui          // the shell root
    required property ListModel items // {key, kind, json}
    property string open: ""          // key of the pill whose card is open
    readonly property bool bottom: ui.dockPos === "bottom-right"

    visible: items.count > 0
    anchors { top: !bottom; bottom: bottom; right: ui.dockPos !== "top" }
    margins { top: 10; bottom: 10; right: ui.dockPos !== "top" ? 16 : 0 }
    implicitWidth: 680
    implicitHeight: 460
    color: "transparent"
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "nimbus-island"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    mask: Region { item: pills; Region { item: openCard } }

    property real now: Date.now() / 1000
    Timer { running: island.visible; interval: 250; repeat: true; onTriggered: island.now = Date.now() / 1000 }

    function clock(s) {
        s = Math.max(0, Math.round(s))
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
        const pad = n => (n < 10 ? "0" : "") + n
        return h ? h + ":" + pad(m) + ":" + pad(x) : m + ":" + pad(x)
    }
    function dataOf(key) {
        for (let i = 0; i < items.count; i++) if (items.get(i).key === key) return JSON.parse(items.get(i).json)
        return null
    }
    onVisibleChanged: if (!visible) open = ""

    // ---------------------------------------------------------------- pills
    Row {
        id: pills
        spacing: 8
        y: island.bottom ? parent.height - height : 0
        anchors.right: island.ui.dockPos !== "top" ? parent.right : undefined
        anchors.horizontalCenter: island.ui.dockPos === "top" ? parent.horizontalCenter : undefined
        layoutDirection: island.ui.dockPos === "top" ? Qt.LeftToRight : Qt.RightToLeft

        Repeater {
            model: island.items
            delegate: Rectangle {
                id: pill
                required property string key
                required property string kind
                required property string json
                readonly property var d: JSON.parse(json)
                readonly property real remain: (d.ends || d.at || 0) - island.now
                readonly property bool isOpen: island.open === key
                height: 40; radius: 20
                width: content.implicitWidth + 28
                color: isOpen ? "#29324c" : pillHover.hovered ? "#272940" : island.ui.glass
                HoverHandler { id: pillHover }
                Behavior on color { ColorAnimation { duration: 160 } }
                border.color: isOpen ? Qt.rgba(0.37, 0.89, 1, 0.55) : island.ui.hairline; border.width: 1
                Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                // the pill grows out of nothing when it arrives
                scale: 0.4; opacity: 0
                Component.onCompleted: { scale = 1; opacity = 1 }
                Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutBack } }
                Behavior on opacity { NumberAnimation { duration: 200 } }

                Row {
                    id: content
                    anchors.centerIn: parent
                    spacing: 9

                    // timer: a small ring
                    Canvas {
                        visible: pill.kind === "timer"; width: 22; height: 22; anchors.verticalCenter: parent.verticalCenter
                        property real frac: Math.max(0, Math.min(1, pill.remain / Math.max(1, pill.d.total || 1)))
                        onFracChanged: requestPaint()
                        onPaint: {
                            const c = getContext("2d"); c.reset(); c.lineWidth = 3; c.lineCap = "round"
                            c.strokeStyle = "rgba(255,255,255,0.15)"; c.beginPath(); c.arc(11, 11, 8.5, 0, Math.PI * 2); c.stroke()
                            c.strokeStyle = String(island.ui.cyan); c.beginPath()
                            c.arc(11, 11, 8.5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); c.stroke()
                        }
                    }
                    Text {
                        visible: pill.kind === "reminder"; anchors.verticalCenter: parent.verticalCenter
                        text: "notifications"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: island.ui.violet
                    }
                    // media: album art + little bars when playing
                    Rectangle {
                        visible: pill.kind === "media"; width: 26; height: 26; radius: 7; clip: true
                        anchors.verticalCenter: parent.verticalCenter; color: Qt.rgba(1, 1, 1, 0.08)
                        Image { anchors.fill: parent; source: pill.d.art || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true }
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: pill.kind === "media" ? (pill.d.title || "") : (pill.d.label || (pill.kind === "timer" ? "Timer" : "Reminder"))
                        width: Math.min(implicitWidth, pill.kind === "media" ? 190 : 150); elide: Text.ElideRight
                        font.family: island.ui.sans; font.pixelSize: 13; color: island.ui.dim
                    }
                    Text {
                        visible: pill.kind !== "media"; anchors.verticalCenter: parent.verticalCenter
                        text: island.clock(pill.remain)
                        font.family: island.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; font.features: { "tnum": 1 }
                        color: pill.remain < 60 && pill.kind === "timer" ? "#ffb86b" : island.ui.ink
                    }
                    Row {
                        visible: pill.kind === "media"; spacing: 2; anchors.verticalCenter: parent.verticalCenter
                        Repeater {
                            model: 3
                            Rectangle {
                                required property int index
                                width: 3; radius: 1.5; color: island.ui.cyan; anchors.bottom: parent.bottom
                                height: 6
                                SequentialAnimation on height {
                                    running: pill.kind === "media" && pill.d.playing; loops: Animation.Infinite
                                    NumberAnimation { to: 14 - index * 3; duration: 260 + index * 90 }
                                    NumberAnimation { to: 5; duration: 300 + index * 70 }
                                }
                            }
                        }
                    }
                }
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor; hoverEnabled: true
                    onClicked: island.open = pill.isOpen ? "" : pill.key
                }
            }
        }
    }

    // ---------------------------------------------------------------- the open pill's full card
    ResultCard {
        id: openCard
        ui: island.ui
        solid: true
        visible: island.open !== "" && d !== null
        d: island.open !== "" && island.ui.liveRev >= 0 ? island.dataOf(island.open) : null
        width: 600
        x: island.ui.dockPos === "top" ? (parent.width - width) / 2 : parent.width - width
        y: island.bottom ? pills.y - height - 10 : pills.height + 10
        onAction: (what, arg) => { if (what === "dismiss") island.open = ""; else island.ui.cardAction(what, arg) }
        transformOrigin: island.bottom ? Item.Bottom : Item.Top
    }
}
