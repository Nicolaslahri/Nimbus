import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."

// VoicePicker: installed voices, each with a Play button. Every voice says the same sentence so they can be compared.
// Audio starts only when Play is pressed (never on open, never on select). One voice plays at a time: Play on another row
// first stops the current one, and the playing row's button reads Stop. The daemon decides what is spoken; this item only
// sends the voice id.
//
// Host contract:
//   voices      [{id, name, language, local, cloud, engine_label}] as sent by `tts_voices`, local-only first
//   selected    voice id used for spoken replies;  signal picked(id)
//   playing     voice id the daemon reports as playing, "" when silent
//   sentence    the fixed sentence (shown, never editable)
//   signal play(id)  signal stop()
// Keys: Up/Down move between voices, Space or Enter selects, P plays or stops the focused voice.
//
// Look tokens used: sans, ink, dim, cyan, hairline, tileFill, tileLine, hover, primaryInk, danger. No hex literals here.
FocusScope {
    id: root
    property var voices: []
    property string selected: ""
    property string playing: ""
    property string sentence: "Your timer is set for ten minutes"
    property bool reducedMotion: false
    property string sans: Look.sans
    property int maxVisibleRows: 4
    signal picked(string id)
    signal play(string id)
    signal stop()

    readonly property bool symbols: Qt.fontFamilies().includes("Material Symbols Rounded")
    readonly property int rowH: 60
    readonly property int gap: 8
    readonly property int shown: Math.min(voices.length, maxVisibleRows)
    property int focusIdx: 0

    function languageName(code) {
        const names = { "en": qsTr("English"), "hi": qsTr("Hindi"), "es": qsTr("Spanish"), "fr": qsTr("French"), "de": qsTr("German"),
                        "pt": qsTr("Portuguese"), "it": qsTr("Italian"), "ja": qsTr("Japanese"), "zh": qsTr("Chinese"), "ru": qsTr("Russian") }
        if (!code) return ""
        const parts = code.split("-")
        const base = names[parts[0].toLowerCase()] || parts[0]
        return parts.length > 1 ? base + " (" + parts[1] + ")" : base
    }
    function detailFor(v) {
        const lang = languageName(v.language)
        const where = v.cloud ? qsTr("Online, the spoken text is sent out") : qsTr("On this PC")
        return lang !== "" ? lang + "  ·  " + where : where
    }
    function togglePlay(v) { if (root.playing === v.id) root.stop(); else root.play(v.id) }

    implicitWidth: 600
    implicitHeight: shown === 0 ? 0 : shown * rowH + (shown - 1) * gap
    visible: voices.length > 0
    activeFocusOnTab: true
    Accessible.role: Accessible.List
    Accessible.name: qsTr("Voices")
    onFocusIdxChanged: list.positionViewAtIndex(focusIdx, ListView.Contain)
    Keys.onPressed: function (e) {
        if (voices.length === 0) return
        if (e.key === Qt.Key_Down) { focusIdx = Math.min(voices.length - 1, focusIdx + 1); e.accepted = true }
        else if (e.key === Qt.Key_Up) { focusIdx = Math.max(0, focusIdx - 1); e.accepted = true }
        else if (e.key === Qt.Key_Space || e.key === Qt.Key_Return || e.key === Qt.Key_Enter) { root.picked(voices[focusIdx].id); e.accepted = true }
        else if (e.key === Qt.Key_P) { togglePlay(voices[focusIdx]); e.accepted = true }
    }

    ListView {
        id: list
        anchors.fill: parent
        model: root.voices
        spacing: root.gap
        clip: true
        interactive: root.voices.length > root.maxVisibleRows
        boundsBehavior: Flickable.StopAtBounds
        delegate: Rectangle {
            id: row
            required property var modelData
            required property int index
            readonly property bool on: root.selected === modelData.id
            readonly property bool isPlaying: root.playing === modelData.id
            width: ListView.view.width - (list.interactive ? 10 : 0)
            height: root.rowH
            radius: 12
            color: on ? Qt.alpha(Look.cyan, 0.08) : rowHover.hovered ? Look.hover : Look.tileFill
            border.width: on ? 1.5 : 1
            border.color: on ? Look.cyan : Look.tileLine
            Accessible.role: Accessible.ListItem
            Accessible.name: modelData.name
            Accessible.description: root.detailFor(modelData)
            Accessible.selectable: true
            Accessible.selected: on
            Accessible.onPressAction: root.picked(modelData.id)

            Rectangle {   // keyboard focus ring
                anchors.fill: parent; anchors.margins: -3
                radius: parent.radius + 3
                color: "transparent"; border.width: 2; border.color: Look.ink
                visible: root.activeFocus && root.focusIdx === row.index
            }
            HoverHandler { id: rowHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: { root.forceActiveFocus(); root.focusIdx = row.index; root.picked(row.modelData.id) } }

            RowLayout {
                anchors { fill: parent; leftMargin: 14; rightMargin: 10 }
                spacing: 12
                Text {   // selected mark: a check, so the state is not colour alone
                    Layout.preferredWidth: 20
                    horizontalAlignment: Text.AlignHCenter
                    font.family: root.symbols ? "Material Symbols Rounded" : root.sans
                    font.pixelSize: Look.px(18)
                    color: row.on ? Look.cyan : Look.dim
                    text: row.on ? (root.symbols ? "check_circle" : "✓") : (root.symbols ? "radio_button_unchecked" : "○")
                    Accessible.ignored: true
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text {
                        Layout.fillWidth: true
                        text: row.modelData.name
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        font.family: root.sans; font.pixelSize: Look.sizeBody; font.weight: Font.DemiBold
                        color: Look.ink
                    }
                    Text {
                        Layout.fillWidth: true
                        text: root.detailFor(row.modelData)
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        font.family: root.sans; font.pixelSize: Look.sizeDetail
                        color: Look.dim
                    }
                }
                T.Button {   // Play / Stop: the NimbusButton look (quiet, tinted when active)
                    id: playBtn
                    hoverEnabled: true
                    padding: 6
                    implicitHeight: 38
                    implicitWidth: Math.max(86, pr.implicitWidth + 24)
                    text: row.isPlaying ? qsTr("Stop") : qsTr("Play")
                    Accessible.name: row.isPlaying ? qsTr("Stop %1").arg(row.modelData.name) : qsTr("Play %1").arg(row.modelData.name)
                    scale: down && !root.reducedMotion ? 0.96 : 1
                    Behavior on scale { enabled: !root.reducedMotion; NumberAnimation { duration: 90 } }
                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                    onClicked: root.togglePlay(row.modelData)
                    background: Rectangle {
                        radius: 10
                        color: row.isPlaying ? Qt.alpha(Look.cyan, playBtn.hovered ? 0.22 : 0.13) : playBtn.hovered ? Look.hover : "transparent"
                        border.width: 1
                        border.color: playBtn.visualFocus ? Look.ink : row.isPlaying ? Qt.alpha(Look.cyan, 0.5) : Look.hairline
                    }
                    contentItem: Item {
                        implicitWidth: pr.implicitWidth
                        RowLayout {
                            id: pr
                            anchors.centerIn: parent
                            spacing: 6
                            Text {
                                font.family: root.symbols ? "Material Symbols Rounded" : root.sans
                                font.pixelSize: Look.px(18)
                                color: row.isPlaying ? Look.cyan : Look.ink
                                text: row.isPlaying ? (root.symbols ? "stop" : "■") : (root.symbols ? "play_arrow" : "▶")
                                Accessible.ignored: true
                            }
                            Text {
                                text: playBtn.text
                                textFormat: Text.PlainText
                                font.family: root.sans; font.pixelSize: Look.sizeDetail; font.weight: Font.Medium
                                color: row.isPlaying ? Look.cyan : Look.ink
                            }
                        }
                    }
                }
            }
        }
    }
}
