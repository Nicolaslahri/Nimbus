import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One island pill. 36 px tall, pill radius. Hover or keyboard focus reveals trailing actions
// (snooze for reminders, close for everything) over the right edge, so width never jumps.
// Colour is never the only signal: warning swaps the kind icon for "warning" and thickens the border.
T.AbstractButton {
    id: control
    property var pill: ({})
    property string remainingText: ""
    property string spoken: ""
    property bool current: false
    property int maxLabel: 168

    readonly property string kind: pill.kind || "timer"
    readonly property string tone: pill.tone || "neutral"
    readonly property bool quiet: pill.quiet === true
    readonly property bool warn: tone === "warning"
    readonly property bool known: pill.progress !== undefined && pill.progress !== null && pill.progress >= 0
    readonly property bool playing: pill.playing !== false
    readonly property bool isReminder: kind === "reminder"
    readonly property bool reveal: (hovered || visualFocus || actionHover.hovered) && enabled
    readonly property color toneColor: warn ? Theme.warning : tone === "accent" ? Theme.accentText : Theme.textDim
    readonly property string iconForKind: warn && kind !== "media" ? "warning"
        : kind === "timer" ? "hourglass_empty" : kind === "reminder" ? "notifications"
        : kind === "media" ? "music_note" : kind === "job" ? "sync" : "monitoring"

    signal moveFocus(int dir)
    signal openRequested()
    signal cancelRequested()
    signal snoozeRequested()

    implicitHeight: 36
    leftPadding: 14; rightPadding: 14
    implicitWidth: Math.round(content.implicitWidth + 28)
    hoverEnabled: true
    activeFocusOnTab: current
    focusPolicy: current ? Qt.StrongFocus : Qt.ClickFocus
    opacity: quiet ? 0.78 : 1
    scale: down && !Motion.reduced ? Motion.pressScale : 1
    Behavior on scale { NumberAnimation { duration: Motion.fast } }

    Accessible.role: Accessible.ListItem
    Accessible.name: spoken
    Accessible.description: isReminder ? qsTr("Enter opens, S snoozes, Delete dismisses") : qsTr("Enter opens, Delete cancels")
    Accessible.focusable: true
    Accessible.onPressAction: control.openRequested()

    readonly property color baseFill: warn ? Theme.mix(Theme.surfaceRaised, Theme.warning, Theme.dark ? 0.14 : 0.12)
        : tone === "accent" ? Theme.mix(Theme.surfaceRaised, Theme.accent, Theme.dark ? 0.14 : 0.10)
        : Theme.surfaceRaised

    background: Rectangle {
        radius: height / 2
        color: control.down ? Theme.mix(control.baseFill, Theme.text, 0.10)
             : control.hovered ? Theme.mix(control.baseFill, Theme.text, 0.05) : control.baseFill
        border.width: control.warn || Theme.hc ? 2 : 1
        border.color: control.warn ? Theme.warning : control.tone === "accent" ? Theme.tint(Theme.accent, 0.7)
            : Theme.hc ? Theme.text : Theme.stroke
        Behavior on color { ColorAnimation { duration: Motion.fast } }

        // determinate progress: thin track along the bottom edge
        Rectangle {
            visible: control.known && control.kind !== "media"
            x: parent.height / 2; y: parent.height - 6
            width: parent.width - parent.height; height: 2; radius: 1
            color: Theme.tint(Theme.text, 0.14)
            Rectangle {
                width: parent.width * Math.max(0, Math.min(1, control.pill.progress || 0))
                height: parent.height; radius: 1
                color: control.warn ? Theme.warning : Theme.accent
                Behavior on width { NumberAnimation { duration: Motion.slow; easing.type: Motion.enter } }
            }
        }
    }

    contentItem: Item {
        implicitWidth: content.implicitWidth
        implicitHeight: 36
        Row {
            id: content
            anchors.verticalCenter: parent.verticalCenter
            anchors.left: parent.left
            anchors.leftMargin: 0
            spacing: 8
            Item {
                width: 16; height: 16
                anchors.verticalCenter: parent.verticalCenter
                Icon { anchors.fill: parent; visible: !(control.kind === "job" && !control.known && !control.warn)
                    name: control.iconForKind; size: 16; color: control.toneColor }
                Spinner { anchors.fill: parent; size: 16; color: control.toneColor
                    visible: control.kind === "job" && !control.known && !control.warn }
            }
            Waveform {
                visible: control.kind === "media"
                anchors.verticalCenter: parent.verticalCenter
                bars: 4; barWidth: 2; height: 14
                mode: control.playing ? "speaking" : "idle"
                level: 0.8
                color: control.tone === "warning" ? Theme.warning : Theme.accent
            }
            Label {
                id: lab
                anchors.verticalCenter: parent.verticalCenter
                text: control.pill.label || ""
                role: "body"
                height: 22
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.NoWrap
                elide: Text.ElideRight
                width: Math.min(Math.ceil(tm.advanceWidth) + 2, control.maxLabel)
                TextMetrics { id: tm; text: lab.text; font: lab.font }
                Accessible.ignored: true
            }
            Label {
                visible: text !== ""
                // share the label's baseline; smaller caption/mono text centred would ride high
                y: lab.y + lab.baselineOffset - baselineOffset
                text: control.remainingText
                role: control.kind === "timer" ? "mono" : "caption"
                dim: !control.warn
                color: control.warn ? Theme.warning : Theme.textDim
                wrapMode: Text.NoWrap
                Accessible.ignored: true
            }
        }
    }

    // trailing actions, drawn over the right edge
    Rectangle {
        id: actions
        anchors.right: parent.right
        anchors.rightMargin: 2
        anchors.verticalCenter: parent.verticalCenter
        height: parent.height - 4
        width: actionRow.implicitWidth + 6
        radius: height / 2
        color: control.baseFill
        opacity: control.reveal ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Motion.fast } }
        HoverHandler { id: actionHover }
        Row {
            id: actionRow
            anchors.centerIn: parent
            spacing: 0
            IconButton {
                visible: control.isReminder
                width: 32; height: 32
                iconName: "schedule"; tip: qsTr("Snooze"); focusPolicy: Qt.NoFocus
                onClicked: control.snoozeRequested()
            }
            IconButton {
                width: 32; height: 32
                iconName: control.isReminder ? "check" : "close"
                tip: control.isReminder ? qsTr("Dismiss") : qsTr("Cancel"); focusPolicy: Qt.NoFocus
                onClicked: control.cancelRequested()
            }
        }
    }

    FocusRing { target: control; radius: 18 }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    onClicked: openRequested()
    Keys.onReturnPressed: openRequested()
    Keys.onEnterPressed: openRequested()
    Keys.onSpacePressed: openRequested()
    Keys.onDeletePressed: cancelRequested()
    Keys.onBackPressed: cancelRequested()
    Keys.onLeftPressed: moveFocus(-1)
    Keys.onRightPressed: moveFocus(1)
    Keys.onPressed: (e) => {
        if (e.key === Qt.Key_S && isReminder) { snoozeRequested(); e.accepted = true }
        else if (e.key === Qt.Key_Home) { moveFocus(-1000); e.accepted = true }
        else if (e.key === Qt.Key_End) { moveFocus(1000); e.accepted = true }
    }
}
