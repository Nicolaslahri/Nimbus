import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One section page. Owns its own scroll position (kept while another section is shown), loads its
// content lazily on first visit, and shows loading / error / unavailable states in place of it.
//
// Contract for the content item at `source` (all optional):
//   property string sectionId      set to this section's id after load
//   property string query          set to the active search text
//   function focusSetting(key)     scroll to and focus the setting with that key
//   property bool embedded         set to true after load: the window already shows the title and pads the page,
//                                  so the page drops its own heading and outer margin
//   property bool fillHeight       true: the page wants at least the visible height (it scrolls inside itself)
//   implicitHeight                 content height (the page scrolls when taller than the window)
Item {
    id: root
    property string sectionId: ""
    property string title: ""
    property url source: ""
    property bool wanted: false            // true once the section has been shown
    property string query: ""
    property real maxContentWidth: 720
    property real minContentWidth: 360
    property string pendingKey: ""
    property var attach: null              // host hook function(sectionId, item): bind data and connect signals after load
    property int attempt: 0
    readonly property bool loaded: loader.status === Loader.Ready
    readonly property real scrollY: flick.contentY

    signal retry()

    function focusSetting(key) {
        if (loader.item && typeof loader.item.focusSetting === "function") loader.item.focusSetting(key)
        else pendingKey = key
    }
    function reload() { attempt++ }
    function ensureVisible(item) {
        if (!item || !flick.contentItem) return
        var p = item.mapToItem(flick.contentItem, 0, 0)
        var top = p.y - Theme.pagePad, bottom = p.y + item.height + Theme.pagePad
        if (top < flick.contentY) flick.contentY = Math.max(0, top)
        else if (bottom > flick.contentY + flick.height) flick.contentY = Math.min(flick.contentHeight - flick.height, bottom - flick.height)
    }

    clip: true
    Accessible.role: Accessible.Pane
    Accessible.name: title
    Accessible.description: qsTr("Settings for %1").arg(title)

    // keep the focused control on screen when tabbing through a tall page
    Connections {
        target: root.Window.window
        enabled: root.visible
        function onActiveFocusItemChanged() {
            var f = root.Window.window ? root.Window.window.activeFocusItem : null
            for (var p = f; p; p = p.parent) if (p === flick.contentItem) { root.ensureVisible(f); return }
        }
    }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: Math.max(width, root.minContentWidth + 2 * Theme.pagePad)
        contentHeight: body.height + 2 * Theme.pagePad
        readonly property real fillH: Math.max(0, height - 2 * Theme.pagePad)
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        clip: true
        T.ScrollBar.vertical: Scroller {}
        T.ScrollBar.horizontal: Scroller {}

        Item {
            id: body
            x: Theme.pagePad
            y: Theme.pagePad
            width: Math.min(root.maxContentWidth, flick.contentWidth - 2 * Theme.pagePad)
            height: loader.active && loader.status === Loader.Ready ? loader.height : ph.implicitHeight

            Loader {
                id: loader
                width: parent.width
                height: item ? (item.fillHeight === true ? Math.max(item.implicitHeight, flick.fillH) : item.implicitHeight) : 0
                active: root.wanted
                asynchronous: true
                source: root.attempt >= 0 && root.source.toString() !== "" ? root.source : ""
                onLoaded: {
                    if (item.sectionId !== undefined) item.sectionId = root.sectionId
                    if (item.embedded !== undefined) item.embedded = true
                    if (item.query !== undefined) item.query = Qt.binding(function () { return root.query })
                    if (root.attach) root.attach(root.sectionId, item)
                    if (root.pendingKey !== "" && typeof item.focusSetting === "function") {
                        item.focusSetting(root.pendingKey); root.pendingKey = ""
                    }
                }
            }

            // loading skeleton after 200 ms, error, or not available
            ColumnLayout {
                id: ph
                width: parent.width
                visible: loader.status !== Loader.Ready
                spacing: 8
                readonly property bool loading: loader.status === Loader.Loading
                readonly property bool failed: loader.status === Loader.Error
                Timer { id: skeletonDelay; interval: 200; running: ph.loading; onRunningChanged: if (!running) ph.showSkeleton = false; onTriggered: ph.showSkeleton = true }
                property bool showSkeleton: false

                Repeater {
                    model: ph.loading ? 6 : 0
                    delegate: Rectangle {
                        required property int index
                        Layout.fillWidth: true
                        Layout.preferredHeight: index === 0 ? 28 : Theme.rowH
                        Layout.preferredWidth: index === 0 ? 160 : -1
                        Layout.maximumWidth: index === 0 ? 160 : 100000
                        Layout.topMargin: index === 1 ? 16 : 0
                        radius: index === 0 ? Theme.r.xs : Theme.r.sm
                        color: Theme.surfaceRaised
                        opacity: ph.showSkeleton ? (index === 0 ? 0.9 : 0.6) : 0
                        Behavior on opacity { NumberAnimation { duration: Motion.base } }
                        SequentialAnimation on opacity {
                            running: ph.showSkeleton && ph.loading && !Motion.reduced && root.visible
                            loops: Animation.Infinite
                            NumberAnimation { to: 0.35; duration: 700; easing.type: Easing.InOutSine }
                            NumberAnimation { to: index === 0 ? 0.9 : 0.6; duration: 700; easing.type: Easing.InOutSine }
                        }
                        Accessible.ignored: true
                    }
                }
                Label { visible: ph.loading && ph.showSkeleton; text: qsTr("Loading %1").arg(root.title); dim: true; role: "caption"
                    Layout.topMargin: 4; Accessible.role: Accessible.StaticText }

                EmptyState {
                    visible: ph.failed || (!ph.loading && root.source.toString() === "")
                    Layout.fillWidth: true
                    Layout.topMargin: 64
                    icon: ph.failed ? "error" : "extension"
                    title: ph.failed ? qsTr("Couldn’t load %1").arg(root.title) : qsTr("This page isn’t available yet")
                    help: ph.failed ? qsTr("This page failed to open. Your settings are unchanged.") : qsTr("%1 has no page in this build.").arg(root.title)
                    actionText: ph.failed ? qsTr("Try again") : ""
                    onAction: { root.reload(); root.retry() }
                }
            }
        }
    }
}
