import QtQuick
import "AnswerCards" as AC

// Card bodies for answer, calc, convert, weather, system, notes, shot, cancelled, info.
// Put inside a Card (title/icon/urgency come from the card event). Single accent, icons textDim.
//   type: answer|calc|convert|weather|system|notes|shot|cancelled|info
//   payload shapes: see AnswerCards/*.qml headers and tests/fixtures/ui/AnswerCards.json
// Out: copy(text), action(id), checkItem(i), retry(). Ctrl+C copies the result.
// When a `fixture` context property with `cards` exists (tools/render_qml.py) it shows a gallery instead.
FocusScope {
    id: root
    property string type: "answer"
    property var payload: ({})
    property bool loading: false
    property string error: ""
    property string errorDetail: ""
    property string thing: ""
    signal copy(string text)
    signal action(string id)
    signal checkItem(int index)
    signal retry()
    readonly property bool gallery: typeof fixture !== "undefined" && !!fixture.cards
    implicitWidth: gallery ? (demo.item ? demo.item.implicitWidth : 0) : body.implicitWidth
    implicitHeight: gallery ? (demo.item ? demo.item.implicitHeight : 0) : body.implicitHeight
    Loader {
        id: demo
        active: root.gallery
        visible: active
        width: parent.width
        source: "AnswerCards/Demo.qml"
    }
    AC.Body {
        id: body
        visible: !root.gallery
        width: parent.width
        focus: true
        type: root.type; payload: root.payload; loading: root.loading; error: root.error
        errorDetail: root.errorDetail; thing: root.thing
        onCopy: (t) => root.copy(t)
        onAction: (id) => root.action(id)
        onCheckItem: (i) => root.checkItem(i)
        onRetry: root.retry()
    }
}
