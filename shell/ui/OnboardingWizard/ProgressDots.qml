import QtQuick

// Where the person is in setup: one dot per step that applies to them. Never a percentage.
Row {
    id: root
    property var ob: ({})
    property string current: ""
    readonly property var order: ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"]
    readonly property var labels: ({
        "welcome": qsTr("Welcome"), "brain": qsTr("Brain"), "mic": qsTr("Microphone"), "hotkey": qsTr("Shortcut"),
        "voicereply": qsTr("Spoken replies"), "connect": qsTr("Connect"), "try": qsTr("Try it")
    })
    // Steps that do not apply (na) are left out; the rest keep the daemon's order.
    readonly property var items: {
        var src = (ob && ob.steps) ? ob.steps : []
        var out = []
        for (var i = 0; i < src.length; ++i) {
            var s = src[i]
            if (s.status === "na" && s.id !== current) continue
            out.push({ id: s.id, status: s.status || "todo", label: labels[s.id] || s.title || s.id })
        }
        if (out.length === 0 && current !== "") out.push({ id: current, status: "todo", label: labels[current] || current })
        return out
    }
    readonly property int position: { for (var i = 0; i < items.length; ++i) if (items[i].id === current) return i; return -1 }
    spacing: 8
    Accessible.role: Accessible.Grouping
    Accessible.name: position >= 0 ? qsTr("Step %1 of %2: %3").arg(position + 1).arg(items.length).arg(items[position].label) : qsTr("Setup progress")
    Repeater {
        model: root.items
        delegate: StepNode {
            required property var modelData
            status: modelData.status
            current: modelData.id === root.current
        }
    }
}
