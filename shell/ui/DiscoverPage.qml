import QtQuick
import QtQuick.Layouts
import "OnboardingWizard"
import "DiscoverPage"

// Settings > Discover: what Nimbus can do in this build, each with a real example to run and an Off switch for its tips.
// Opened from the sidebar or by voice ("What can you do?": the daemon emits open_discover, the host shows this page).
//
// In   items [{id, title, body, icon, action: {label, cmd, payload}, off, dismissed, tried}]   from the daemon `tips` event
//      loading, error, query
// Out  tryIt(item)        host: ui.send(item.action.cmd, item.action.payload), then tips_dismiss {id, accepted: true}
//      setOff(id, off)    host: ui.send("tips_off", {id, off})
//      reload()           host: ui.send("tips_list", {})
// Page contract (SettingsPage): sectionId, query, embedded, focusSetting(key), implicitHeight.
// Look names used: cardTop, cardBottom, hairline, tile, tileLine, cyan, ink, dim, rCard, rTile, pad, gap, tileSize.
Item {
    id: root

    property string sectionId: "discover"
    property string query: ""
    property bool embedded: false
    property var items: []
    property bool loading: false
    property string error: ""

    signal tryIt(var item)
    signal setOff(string id, bool off)
    signal reload()
    signal openTour()           // host: ui.openWizard("tour")

    readonly property var shownItems: {
        var q = query.trim().toLowerCase()
        if (q === "") return items || []
        return (items || []).filter(function (it) { return ((it.title || "") + " " + (it.body || "")).toLowerCase().indexOf(q) >= 0 })
    }
    readonly property bool empty: !loading && error === "" && (items || []).length === 0
    readonly property bool noMatch: !loading && error === "" && (items || []).length > 0 && shownItems.length === 0

    function focusSetting(key) {
        for (var i = 0; i < rows.count; ++i) {
            var r = rows.itemAt(i)
            if (r && r.item.id === key) { r.forceActiveFocus(); return }
        }
    }

    implicitWidth: Look.cardWidth
    implicitHeight: col.implicitHeight + (embedded ? 0 : 40)
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Discover")

    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root && k.charAt(0) !== "_") root[k] = fixture[k]
    }

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: root.embedded ? 0 : 20 }
        spacing: Look.stack

        ColumnLayout {
            visible: !root.embedded
            Layout.fillWidth: true
            spacing: 4
            Txt { Layout.fillWidth: true; role: "title"; text: qsTr("Discover") }
            Txt { Layout.fillWidth: true; role: "detail"; text: qsTr("What Nimbus can do on this PC. Ask “what can you do?” any time to open this list.") }
        }

        Rectangle {
            id: card
            Layout.fillWidth: true
            implicitHeight: body.implicitHeight + 8
            radius: Look.rCard
            gradient: Gradient {
                GradientStop { position: 0; color: Look.cardTop }
                GradientStop { position: 1; color: Look.cardBottom }
            }
            border.width: 1
            border.color: Look.hairline

            ColumnLayout {
                id: body
                anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: Look.pad; rightMargin: Look.pad; topMargin: 4 }
                spacing: 0

                TourRow { Layout.fillWidth: true; visible: root.query.trim() === ""; onOpen: root.openTour() }

                Repeater {
                    id: rows
                    model: root.shownItems
                    delegate: FeatureRow {
                        Layout.fillWidth: true
                        item: modelData
                        divider: index < rows.count - 1
                        onTryIt: function (it) { root.tryIt(it) }
                        onSetOff: function (id, off) { root.setOff(id, off) }
                    }
                }

                // Empty, loading, no match and error all say what happened and what to do, in place.
                EmptyHint {
                    id: hint
                    visible: root.empty || root.noMatch || root.loading || root.error !== ""
                    Layout.fillWidth: true
                    Layout.topMargin: 24
                    Layout.bottomMargin: 24
                    iconName: root.error !== "" ? "error" : root.loading ? "progress_activity" : root.noMatch ? "search" : "extension"
                    title: root.error !== "" ? qsTr("Could not load the list")
                         : root.loading ? qsTr("Loading")
                         : root.noMatch ? qsTr("Nothing matches")
                         : qsTr("Nothing to show yet")
                    help: root.error !== "" ? root.error
                        : root.loading ? qsTr("One moment.")
                        : root.noMatch ? qsTr("Try a different word.")
                        : qsTr("New abilities show up here as soon as they are part of this build.")
                    actionText: root.error !== "" ? qsTr("Try again") : ""
                    onAction: root.reload()
                }
            }
        }
    }
}
