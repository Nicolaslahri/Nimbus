import QtQuick
import "../GeneralPage"
import "../c"

// A SettingRow with one switch. `value` is the daemon's truth; `toggled(on)` reports the user's change.
SettingRow {
    id: row
    property bool value: false
    property string name: ""               // objectName of the switch (tests, accessibility tooling)
    signal toggled(bool on)
    onActivated: sw.toggle()
    Toggle {
        id: sw
        objectName: row.name
        implicitWidth: 40
        Binding on checked { value: row.value }
        Accessible.name: row.title
        onToggled: row.toggled(checked)
    }
}
