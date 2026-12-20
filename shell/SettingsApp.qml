// The Nimbus settings app: one real window (Super+, or `qs ipc call nimbus settingsApp`). Thin Quickshell host:
// the pages and their daemon wiring live in SettingsAppBody.qml, which the Windows host shares.
import Quickshell
import Quickshell.Io
import QtQuick
import "ui"

FloatingWindow {
    id: win
    required property var ui            // the ShellRoot (shell.qml)
    property string section: "general"

    title: "Nimbus settings"
    visible: false
    implicitWidth: 960
    implicitHeight: 700
    minimumSize: Qt.size(640, 480)
    color: Theme.bg

    function open(id) { if (id && body.hasSection(id)) { section = id; body.section = id } visible = true }
    function openSection(id, key) { win.open(id); body.openSection(id, key || "") }

    Process {
        id: avatarPicker
        stdout: SplitParser { onRead: data => { const f = String(data).trim(); if (f !== "") win.ui.toClient({ cmd: "appearance", op: "avatar", path: f }) } }
    }

    SettingsAppBody {
        id: body
        anchors.fill: parent
        ui: win.ui
        onSectionChanged: win.section = section
        onCloseRequested: win.visible = false
        onChooseAvatarRequested: avatarPicker.exec(["sh", "-c",
            "zenity --file-selection --title='Choose a picture' --file-filter='Images | *.png *.jpg *.jpeg *.webp' 2>/dev/null || kdialog --getopenfilename \"$HOME\" 'Images (*.png *.jpg *.jpeg *.webp)' 2>/dev/null"])
    }
}
