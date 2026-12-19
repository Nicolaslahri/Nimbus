import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// weather: {place, temp, cond, hi, lo, feels?, wind?, unit?, icon?, hourly[{t,temp,icon?}]}
// Temperature leads. Condition glyph is quiet (textDim); no sky colours, no float animation.
FocusScope {
    id: root
    property var payload: ({})
    signal copy(string text)
    readonly property string u: payload.unit || "°"
    readonly property var hourly: payload.hourly || []
    readonly property string copyText: (payload.place ? payload.place + ": " : "") + payload.temp + u + ", " + (payload.cond || "")
    implicitWidth: 560
    implicitHeight: col.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Weather%1, %2 degrees, %3").arg(payload.place ? " in " + payload.place : "").arg(payload.temp).arg(payload.cond || "")
    Accessible.description: qsTr("High %1, low %2").arg(payload.hi).arg(payload.lo)
        + (payload.feels !== undefined ? qsTr(", feels like %1").arg(payload.feels) : "")

    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.lg
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.lg
            Icon { name: root.payload.icon || "partly_cloudy_day"; size: 24; scale: 2; color: Theme.textDim; Layout.preferredWidth: 48; Layout.preferredHeight: 48; Layout.alignment: Qt.AlignVCenter }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                Label {
                    Layout.fillWidth: true
                    text: root.payload.temp + root.u
                    role: "numeral"
                    wrapMode: Text.NoWrap

                    Accessible.ignored: true
                }
                Label { Layout.fillWidth: true; text: root.payload.cond || ""; role: "bodyLg"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
            }
            GridLayout {
                columns: 2
                columnSpacing: Theme.sp.md
                rowSpacing: Theme.sp.xs
                Layout.alignment: Qt.AlignVCenter
                Label { text: qsTr("High"); role: "caption"; dim: true; Accessible.ignored: true }
                Label { text: root.payload.hi + root.u; role: "bodyStrong"; Accessible.ignored: true }
                Label { text: qsTr("Low"); role: "caption"; dim: true; Accessible.ignored: true }
                Label { text: root.payload.lo + root.u; role: "bodyStrong"; Accessible.ignored: true }
                Label { visible: root.payload.feels !== undefined; text: qsTr("Feels like"); role: "caption"; dim: true; Accessible.ignored: true }
                Label { visible: root.payload.feels !== undefined; text: root.payload.feels + root.u; role: "bodyStrong"; Accessible.ignored: true }
                Label { visible: root.payload.wind !== undefined; text: qsTr("Wind"); role: "caption"; dim: true; Accessible.ignored: true }
                Label { visible: root.payload.wind !== undefined; text: root.payload.wind + " km/h"; role: "bodyStrong"; Accessible.ignored: true }
            }
        }
        Rectangle { visible: root.hourly.length > 0; Layout.fillWidth: true; implicitHeight: 1; color: Theme.stroke }
        RowLayout {
            visible: root.hourly.length > 0
            Layout.fillWidth: true
            spacing: Theme.sp.xs
            Accessible.role: Accessible.List
            Accessible.name: qsTr("Hourly forecast")
            Repeater {
                model: root.hourly
                ColumnLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    spacing: Theme.sp.xs
                    Accessible.role: Accessible.ListItem
                    Accessible.name: modelData.t + ", " + modelData.temp + qsTr(" degrees")
                    Label { Layout.fillWidth: true; text: modelData.t; role: "caption"; dim: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.NoWrap; Accessible.ignored: true }
                    Icon { name: modelData.icon || "partly_cloudy_day"; size: 20; color: Theme.textDim; Layout.alignment: Qt.AlignHCenter }
                    Label { Layout.fillWidth: true; text: modelData.temp + root.u; role: "bodyStrong"; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.NoWrap; Accessible.ignored: true }
                }
            }
        }
    }
}
