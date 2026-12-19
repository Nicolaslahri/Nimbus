import QtQuick
import QtQuick.Layouts
import "OnboardingWizard"

// Shown after an update, or when a check regresses: names only what broke, never replays the wizard.
//   "Something stopped working since the update: the microphone."   [Fix] [Dismiss]
//
// In : repair   onboarding.repair[]  each item is a step id ("mic") or {id, name?}; unknown ids use `name` or the id
// Out: fix(ids) the broken step ids, fixes run per id (setup_fix) or open Settings > Setup; dismiss()
// Same shell as the Setup card: radius 24, navy gradient, hairline, a faint amber edge because something regressed.
Rectangle {
    id: root
    property var repair: []

    signal fix(var ids)
    signal dismiss()

    function idOf(r) { return typeof r === "string" ? r : (r && r.id ? r.id : "") }
    readonly property var ids: repair.map(idOf).filter(function (s) { return s !== "" })
    readonly property var names: repair.map(function (r) {
        var id = idOf(r)
        if (id === "") return ""
        if (typeof r === "object" && r.name) return r.name
        var m = Copy.step(id)
        return m.short
    }).filter(function (s) { return s !== "" })
    readonly property string message: Copy.repairText(names)

    visible: ids.length > 0
    implicitWidth: Look.cardWidth
    implicitHeight: body.implicitHeight + 2 * Look.padY
    radius: Look.rCard
    border.width: 1
    border.color: Qt.alpha(Look.amber, 0.32)
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint(Look.cardTop, Qt.alpha(Look.amber, 0.05)) }
        GradientStop { position: 1; color: Look.cardBottom }
    }
    Accessible.role: Accessible.AlertMessage
    Accessible.name: message

    // Arrive: opacity 0 to 1 in 160 ms, like the other cards. No motion when reduced.
    onVisibleChanged: if (visible && Look.arrive > 0) arrive.restart()
    NumberAnimation { id: arrive; target: root; property: "opacity"; from: 0; to: 1; duration: Look.arrive }

    ColumnLayout {
        id: body
        x: Look.pad; y: Look.padY; width: parent.width - 2 * Look.pad
        spacing: 14
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Rectangle {
                Layout.alignment: Qt.AlignTop
                implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                color: Qt.alpha(Look.amber, 0.16)
                Glyph { anchors.centerIn: parent; name: "build_circle"; size: 20; color: Look.amber }
            }
            Txt { Layout.fillWidth: true; role: "step"; text: root.message }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Item { Layout.fillWidth: true }
            Btn { text: Copy.setup.repairDismiss; onClicked: root.dismiss() }
            Btn { text: Copy.setup.repairAction; primary: true; onClicked: root.fix(root.ids) }
        }
    }
}
