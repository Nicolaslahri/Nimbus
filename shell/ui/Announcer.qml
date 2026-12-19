import QtQuick

// Live region. Debounced 600 ms, latest message wins (stale ones are dropped).
// Assertive messages bypass the debounce. Place one near the window root.
Item {
    id: root
    property string message: ""
    property bool assertive: false
    property int debounce: 600
    property string pending: ""
    property bool pendingAssertive: false
    width: 1; height: 1; opacity: 0

    function announce(text, urgent) {
        if (urgent === true) {
            timer.stop(); pending = ""
            _emit(text, true)
        } else {
            pending = text; pendingAssertive = false
            timer.restart()
        }
    }
    function _emit(text, urgent) {
        assertive = urgent
        message = ""          // force a change event for repeated text
        message = text
    }
    Timer {
        id: timer
        interval: root.debounce
        onTriggered: { if (root.pending !== "") root._emit(root.pending, false); root.pending = "" }
    }
    Accessible.role: assertive ? Accessible.AlertMessage : Accessible.StaticText
    Accessible.name: message
    Accessible.description: assertive ? "assertive" : "polite"
}
