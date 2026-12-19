import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Render gallery: every type and state, from fixture.cards. Not used in production.
Item {
    id: root
    readonly property var cards: (typeof fixture !== "undefined" && fixture.cards) ? fixture.cards : []
    implicitWidth: Theme.stackW + 48
    implicitHeight: col.implicitHeight + 48
    ColumnLayout {
        id: col
        x: 24; y: 24
        width: Theme.stackW
        spacing: Theme.sp.md
        Repeater {
            model: root.cards
            Card {
                id: c
                required property var modelData
                Layout.fillWidth: true
                title: modelData.title || ""
                icon: modelData.icon || ""
                status: modelData.error ? "error" : "normal"
                Body {
                    Layout.fillWidth: true
                    type: c.modelData.type
                    payload: c.modelData.payload || ({})
                    loading: !!c.modelData.loading
                    error: c.modelData.error || ""
                    errorDetail: c.modelData.errorDetail || ""
                    thing: c.modelData.thing || ""
                }
            }
        }
    }
}
