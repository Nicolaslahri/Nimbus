import QtQuick
import QtQuick.Layouts
import ".."
import "../c"
import "Money.js" as M

// Daily spend for the last days, as plain Rectangles. Today is the last bar. Exact figures are in `summary`
// so nothing depends on seeing the bars.
Item {
    id: root
    property var days: []                  // [{date, cost, tokens}]
    property string currency: "USD"
    readonly property real peak: { var m = 0; for (var i = 0; i < days.length; ++i) m = Math.max(m, M.cost(days[i])); return m }
    readonly property int peakIndex: { var k = -1, m = 0; for (var i = 0; i < days.length; ++i) { var c = M.cost(days[i]); if (c > m) { m = c; k = i } } return k }
    readonly property string summary: peakIndex < 0 ? qsTr("No spend in the last %1 days").arg(days.length)
        : qsTr("Last %1 days. Highest was %2 on %3.").arg(days.length).arg(M.money(peak, currency)).arg(days[peakIndex].date)
    implicitHeight: 96
    implicitWidth: 320
    Accessible.role: Accessible.Graphic
    Accessible.name: summary

    ColumnLayout {
        anchors.fill: parent
        spacing: Theme.sp.xs
        RowLayout {
            Layout.fillWidth: true
            Label { Layout.fillWidth: true; text: qsTr("Last %1 days").arg(root.days.length); role: "caption"; dim: true; wrapMode: Text.NoWrap; Accessible.ignored: true }
            Label { visible: root.peak > 0; text: qsTr("Peak %1").arg(M.money(root.peak, root.currency)); role: "caption"; dim: true; wrapMode: Text.NoWrap; Accessible.ignored: true }
        }
        Item {
            id: plot
            Layout.fillWidth: true; Layout.fillHeight: true
            Accessible.ignored: true
            // baseline
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: Theme.hc ? Theme.text : Theme.stroke }
            Row {
                anchors.fill: parent
                spacing: 4
                Repeater {
                    model: root.days
                    Item {
                        required property var modelData
                        required property int index
                        readonly property bool last: index === root.days.length - 1
                        width: (plot.width - (root.days.length - 1) * 4) / Math.max(1, root.days.length)
                        height: plot.height
                        Rectangle {
                            anchors.bottom: parent.bottom
                            width: parent.width
                            // zero days keep a 2 px stub so the row of bars never looks broken
                            height: root.peak > 0 ? Math.max(2, (parent.height - 2) * M.cost(modelData) / root.peak) : 2
                            radius: 2
                            color: last ? Theme.accent : Theme.tint(Theme.accent, 0.45)
                            border.width: Theme.hc ? 1 : 0; border.color: Theme.text
                            Behavior on height { NumberAnimation { duration: Motion.slow; easing.type: Motion.enter } }
                        }
                    }
                }
            }
        }
    }
}
