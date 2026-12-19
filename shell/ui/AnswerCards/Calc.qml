import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// calc / convert: {expr, result} (convert may also carry from/to, e.g. "5 km" -> "3.1 mi").
// The result is the one big number: tabular figures, shrinks to fit, never wraps.
FocusScope {
    id: root
    property var payload: ({})
    property string kind: "calc"
    signal copy(string text)
    readonly property bool pair: kind === "convert" && !!payload.from && !!payload.to
    readonly property string resultText: pair ? String(payload.to) : String(payload.result === undefined ? "" : payload.result)
    readonly property string exprText: pair ? String(payload.from) : String(payload.expr || "")
    readonly property string copyText: resultText
    implicitWidth: 560
    implicitHeight: row.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: pair ? qsTr("%1 equals %2").arg(exprText).arg(resultText) : qsTr("%1 equals %2").arg(exprText).arg(resultText)

    RowLayout {
        id: row
        width: parent.width
        spacing: Theme.sp.lg
        ColumnLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.xs
            Label {
                Layout.fillWidth: true
                text: root.pair ? root.exprText : (root.exprText + " =")
                role: "bodyLg"; dim: true
                wrapMode: Text.NoWrap; elide: Text.ElideMiddle

                Accessible.ignored: true
            }
            Label {
                id: big
                Layout.fillWidth: true
                text: root.resultText
                role: "numeral"
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 20
                wrapMode: Text.NoWrap

                Accessible.ignored: true
            }
        }
        CopyButton { id: cb; value: root.copyText; what: qsTr("result"); Layout.alignment: Qt.AlignTop; onCopy: (t) => root.copy(t) }
    }
    function copyNow() { cb.trigger() }
}
