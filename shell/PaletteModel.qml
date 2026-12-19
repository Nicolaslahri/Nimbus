import QtQuick

// State and keyboard logic of the quick actions palette (Ctrl+K in the bar). The daemon does the searching
// (palette.py); this keeps the results, the highlighted row, and runs the chosen one. Shared by the Linux and
// Windows bars: `ui` is the bar's root and must offer toClient(obj), send(text), input and busy.
QtObject {
    id: pal
    required property var ui
    property bool open: false
    property var items: []
    property int index: 0
    property string note: ""
    property int seq: 0
    readonly property bool hasItems: items.length > 0
    readonly property var current: hasItems ? items[Math.max(0, Math.min(index, items.length - 1))] : null

    function show() {
        if (ui.listening || ui.transcribing) return
        ui.showSettings = false
        note = ""
        items = []
        open = true
        ui.input.forceActiveFocus()
        search(ui.input.text)
    }
    function close() {
        if (!open) return
        open = false
        items = []
        note = ""
        ui.input.forceActiveFocus()
    }
    function toggle() { open ? close() : show() }

    function search(text) {
        seq += 1
        ui.toClient({ cmd: "palette", q: text, seq: seq })
    }
    function onResults(d) {
        if (!open || d.seq !== seq) return    // an answer to an older keystroke
        items = d.items || []
        index = 0
    }
    function move(delta) {
        if (!hasItems) return
        index = (index + delta + items.length) % items.length
    }
    function pick(i) {
        if (i >= 0 && i < items.length) { index = i; runSelected() }
    }

    function runSelected() {
        const it = current
        if (!it) return
        if (it.kind === "fill") {              // needs a few more words: put it in the box for you to finish
            ui.toClient({ cmd: "palette_run", id: it.id })
            close()
            ui.input.text = it.text
            ui.input.cursorPosition = it.text.length
            return
        }
        if (it.text !== "" && ui.busy) {       // the bar cannot start a second task
            note = "Nimbus is busy. Stop the task first, or wait."
            return
        }
        ui.toClient({ cmd: "palette_run", id: it.id })
        close()
        if (it.text !== "") ui.send(it.text)
    }
}
