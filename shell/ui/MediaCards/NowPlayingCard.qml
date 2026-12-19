import QtQuick
import QtQuick.Layouts
import "../c"
import ".."

// Now playing: flat art, title/artist, seek slider, transport, up next. Space toggles play.
Card {
    id: root
    property var media: null
    property bool loading: false
    signal playPause()
    signal seek(real seconds)
    signal next()
    signal prev()
    signal like()

    readonly property bool has: media !== null && media !== undefined && (media.title || "") !== ""
    readonly property real dur: has ? Math.max(0, media.dur || 0) : 0
    readonly property real pos: has ? Math.max(0, Math.min(dur > 0 ? dur : (media.pos || 0), media.pos || 0)) : 0
    readonly property bool playing: has && !!media.playing
    readonly property var queue: has && media.queue ? media.queue : []

    function fmt(s) {
        s = Math.max(0, Math.round(s))
        var m = Math.floor(s / 60), r = s % 60
        return m + ":" + (r < 10 ? "0" : "") + r
    }

    title: qsTr("Now playing")
    icon: "music_note"
    summary: has ? media.title + (media.artist ? ", " + media.artist : "") + ", " + (playing ? qsTr("playing") : qsTr("paused")) : qsTr("Nothing playing")
    Accessible.role: Accessible.Grouping
    activeFocusOnTab: false
    focus: true

    Keys.onSpacePressed: function (e) { if (has) { playPause(); e.accepted = true } }

    // loading skeleton
    RowLayout {
        visible: root.loading
        Layout.fillWidth: true; spacing: 16
        Rectangle { width: 72; height: 72; radius: Theme.r.sm; color: Theme.surfaceRaised }
        ColumnLayout {
            spacing: 8; Layout.fillWidth: true
            Rectangle { Layout.preferredWidth: 180; height: 14; radius: 4; color: Theme.surfaceRaised }
            Rectangle { Layout.preferredWidth: 120; height: 12; radius: 4; color: Theme.surfaceRaised }
        }
    }

    EmptyState {
        visible: !root.loading && !root.has
        Layout.fillWidth: true
        icon: "music_note"
        title: qsTr("Nothing playing")
        help: qsTr("Say \"play some music\" to start.")
    }

    RowLayout {
        visible: !root.loading && root.has
        Layout.fillWidth: true
        spacing: 16
        // Flat art tile; no spin, no shadow.
        Rectangle {
            Layout.preferredWidth: 72; Layout.preferredHeight: 72
            radius: Theme.r.sm
            color: Theme.surfaceRaised
            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
            clip: true
            Accessible.ignored: true
            Icon { anchors.centerIn: parent; name: "music_note"; size: 24; color: Theme.textFaint; visible: art.status !== Image.Ready }
            Image {
                id: art
                anchors.fill: parent
                source: root.has && root.media.art ? root.media.art : ""
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                sourceSize.width: 144; sourceSize.height: 144
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            Label { Layout.fillWidth: true; text: root.has ? root.media.title : ""; role: "subtitle"; wrapMode: Text.NoWrap; elide: Text.ElideRight }
            Label { Layout.fillWidth: true; text: root.has ? (root.media.artist || "") : ""; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight
                visible: text !== "" }
            RowLayout {
                spacing: 8
                Icon { name: root.playing ? "play_arrow" : "pause"; size: 16; color: root.playing ? Theme.accentText : Theme.textFaint }
                Label { text: root.playing ? qsTr("Playing") : qsTr("Paused"); role: "caption"; dim: true }
            }
        }
        IconButton {
            iconName: "thumb_up"; tip: qsTr("Like this track"); Layout.alignment: Qt.AlignTop
            selected: root.has && !!root.media.liked
            onClicked: root.like()
        }
    }

    // seek
    ColumnLayout {
        visible: !root.loading && root.has
        Layout.fillWidth: true; spacing: 0
        Slider {
            id: seekBar
            Layout.fillWidth: true
            label: qsTr("Playback position")
            from: 0; to: Math.max(1, root.dur); stepSize: 5
            enabled: root.dur > 0
            Binding { target: seekBar; property: "value"; value: root.pos; when: !seekBar.pressed }
            Accessible.description: qsTr("%1 of %2").arg(root.fmt(seekBar.value)).arg(root.fmt(root.dur))
            onMoved: if (!pressed) root.seek(value)
            onPressedChanged: if (!pressed) root.seek(value)
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 12; Layout.rightMargin: 12
            Label { text: root.fmt(seekBar.value); role: "mono"; faint: true; wrapMode: Text.NoWrap }
            Item { Layout.fillWidth: true }
            Label { text: root.dur > 0 ? root.fmt(root.dur) : "--:--"; role: "mono"; faint: true; wrapMode: Text.NoWrap }
        }
    }

    // transport
    RowLayout {
        visible: !root.loading && root.has
        Layout.alignment: Qt.AlignHCenter
        spacing: 16
        IconButton { iconName: "skip_previous"; tip: qsTr("Previous track"); onClicked: root.prev() }
        Button {
            large: true
            iconName: root.playing ? "pause" : "play_arrow"
            text: root.playing ? qsTr("Pause") : qsTr("Play")
            variant: "primary"
            Accessible.name: text
            onClicked: root.playPause()
        }
        IconButton { iconName: "skip_next"; tip: qsTr("Next track"); onClicked: root.next() }
    }

    // up next
    ColumnLayout {
        visible: !root.loading && root.has && root.queue.length > 0
        Layout.fillWidth: true; spacing: 2
        Label { text: qsTr("Up next"); role: "caption"; dim: true; Layout.bottomMargin: 2; Layout.leftMargin: 12 }
        Repeater {
            model: Math.min(3, root.queue.length)
            ListRow {
                required property int index
                Layout.fillWidth: true
                dense: true
                pos: index; count: Math.min(3, root.queue.length)
                title: root.queue[index].title || ""
                subtitle: root.queue[index].artist || ""
                focusPolicy: Qt.NoFocus
                Accessible.name: title
            }
        }
        Label { visible: root.queue.length > 3; text: qsTr("+%1 more").arg(root.queue.length - 3); role: "caption"; faint: true
            Layout.leftMargin: 12 }
    }
}
