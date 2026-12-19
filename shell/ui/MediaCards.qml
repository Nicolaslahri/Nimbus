import QtQuick
import QtQuick.Layouts
import "c"
import "MediaCards"

// Media surface: now playing, audio output, Home Assistant. Pure data in, signals out.
//   In:  media{title,artist,art,pos,dur,playing,queue[]}  audio{outputs[{id,name,volume,default,bt}]}
//        home{entities[{id,name,state,kind}]}  connected (Home Assistant)  loading
//   Out: playPause() seek(s) next() prev() like() setOutput(id) setVolume(id,v) toggleEntity(id)  (+ reconnect())
// Render: python3 tools/render_qml.py shell/ui/MediaCards.qml tests/fixtures/ui/MediaCards.json
FocusScope {
    id: root
    property var media: null
    property var audio: null
    property var home: null
    property bool connected: true
    property bool loading: false
    signal playPause()
    signal seek(real seconds)
    signal next()
    signal prev()
    signal like()
    signal setOutput(string id)
    signal setVolume(string id, real v)
    signal toggleEntity(string id)
    signal reconnect()

    // Preview mode (renderer only): fixture.scenarios lays several states side by side.
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    readonly property var scenarios: fx.scenarios !== undefined ? fx.scenarios : null

    implicitWidth: scenarios ? 1320 : Theme.stackW
    implicitHeight: scenarios ? grid.implicitHeight + 40 : stack.implicitHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Media and devices")

    Component {
        id: stackComp
        ColumnLayout {
            id: st
            property var d: ({})
            spacing: 12
            NowPlayingCard { Layout.fillWidth: true; media: st.d.media || null; loading: !!st.d.loading
                onPlayPause: root.playPause(); onSeek: function (s) { root.seek(s) }
                onNext: root.next(); onPrev: root.prev(); onLike: root.like() }
            AudioOutputCard { Layout.fillWidth: true; audio: st.d.audio || null; loading: !!st.d.loading
                onSetOutput: function (id) { root.setOutput(id) }
                onSetVolume: function (id, v) { root.setVolume(id, v) } }
            HomeCard { Layout.fillWidth: true; home: st.d.home || null; connected: st.d.connected !== false; loading: !!st.d.loading
                onToggleEntity: function (id) { root.toggleEntity(id) }; onReconnect: root.reconnect() }
        }
    }

    ColumnLayout {
        id: stack
        visible: !root.scenarios
        anchors.left: parent.left; anchors.right: parent.right
        spacing: 12
        NowPlayingCard { Layout.fillWidth: true; media: root.media; loading: root.loading
            onPlayPause: root.playPause(); onSeek: function (s) { root.seek(s) }
            onNext: root.next(); onPrev: root.prev(); onLike: root.like() }
        AudioOutputCard { Layout.fillWidth: true; audio: root.audio; loading: root.loading
            onSetOutput: function (id) { root.setOutput(id) }
            onSetVolume: function (id, v) { root.setVolume(id, v) } }
        HomeCard { Layout.fillWidth: true; home: root.home; connected: root.connected; loading: root.loading
            onToggleEntity: function (id) { root.toggleEntity(id) }; onReconnect: root.reconnect() }
    }

    GridLayout {
        id: grid
        visible: !!root.scenarios
        x: 20; y: 20; width: parent.width - 40
        columns: 2; columnSpacing: 20; rowSpacing: 20
        Repeater {
            model: root.scenarios || []
            ColumnLayout {
                id: cell
                required property var modelData
                Layout.fillWidth: true; Layout.alignment: Qt.AlignTop
                spacing: 8
                Label { text: cell.modelData.label || ""; role: "caption"; dim: true }
                Loader {
                    Layout.fillWidth: true
                    sourceComponent: stackComp
                    onLoaded: item.d = cell.modelData
                }
            }
        }
    }
}
