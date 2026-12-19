import QtQuick
import ".."

// Render harness: shows one case from the fixture. Not used by the shell.
// fixture = { show: "<caseName>", cases: { name: { ...ConfirmSheet props } } }
Item {
    id: demo
    implicitWidth: 720
    implicitHeight: 640
    readonly property var c: fixture.cases[fixture.show]
    Rectangle { anchors.fill: parent; color: Theme.bg }
    // fake window content behind the scrim
    Column {
        anchors.left: parent.left; anchors.top: parent.top; anchors.margins: 24; spacing: 12
        Repeater { model: 8
            Rectangle { width: 420 - index * 20; height: 14; radius: 4; color: Theme.surfaceRaised } }
    }
    ConfirmSheet {
        id: sheet
        promptId: demo.c.id
        risk: demo.c.risk
        title: demo.c.title
        summary: demo.c.summary || ""
        preview: demo.c.preview || ""
        rule: demo.c.rule || ""
        why: demo.c.why || ""
        untrusted: demo.c.untrusted === true
        countdownS: demo.c.countdownS === undefined ? 60 : demo.c.countdownS
        scopeOptions: demo.c.scopeOptions || ["once"]
        verb: demo.c.verb || ""
        Component.onCompleted: shown = true
    }
}
