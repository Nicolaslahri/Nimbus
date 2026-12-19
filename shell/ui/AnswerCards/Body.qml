import QtQuick
import ".."

// The dispatcher: picks the body for `type`, handles loading / error, and Ctrl+C.
FocusScope {
    id: root
    property string type: "answer"
    property var payload: ({})
    property bool loading: false
    property string error: ""             // non-empty = failed; text is what could not load ("weather")
    property string errorDetail: ""
    property string thing: ""              // name used for loading text when `error` is empty
    signal copy(string text)
    signal action(string id)
    signal checkItem(int index)
    signal retry()
    readonly property Item body: loader.item
    readonly property string copyText: body && body.copyText !== undefined ? body.copyText : ""
    implicitWidth: 560
    implicitHeight: loader.implicitHeight
    activeFocusOnTab: false

    Component { id: answerC;    Answer    { payload: root.payload; onCopy: (t) => root.copy(t) } }
    Component { id: calcC;      Calc      { payload: root.payload; kind: root.type; onCopy: (t) => root.copy(t) } }
    Component { id: weatherC;   Weather   { payload: root.payload } }
    Component { id: systemC;    System    { payload: root.payload } }
    Component { id: notesC;     Notes     { payload: root.payload; onCopy: (t) => root.copy(t); onCheckItem: (i) => root.checkItem(i) } }
    Component { id: shotC;      Shot      { payload: root.payload; onCopy: (t) => root.copy(t); onAction: (id) => root.action(id) } }
    Component { id: cancelledC; Cancelled { payload: root.payload; onAction: (id) => root.action(id) } }
    Component { id: infoC;      Info      { payload: root.payload; onAction: (id) => root.action(id) } }
    Component { id: failedC;    Failed    { thing: root.error !== "" ? root.error : root.thing; detail: root.errorDetail; loading: root.loading && root.error === ""; onRetry: root.retry() } }

    Loader {
        id: loader
        width: parent.width
        focus: true
        sourceComponent: (root.error !== "" || root.loading) ? failedC
            : ({ answer: answerC, calc: calcC, convert: calcC, weather: weatherC, system: systemC, notes: notesC,
                 shot: shotC, cancelled: cancelledC, info: infoC })[root.type] || answerC
    }
    Keys.onPressed: (e) => {
        if (e.matches(StandardKey.Copy) && copyText !== "") {
            if (body && body.copyNow) body.copyNow(); else root.copy(copyText)
            e.accepted = true
        }
    }
}
