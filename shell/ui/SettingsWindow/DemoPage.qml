import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Sample section content used by fixtures and the renderer only. Real pages come from the other
// agents' Settings* surfaces and plug in through `sections[].source`.
ColumnLayout {
    id: page
    property string sectionId: ""
    property string query: ""
    readonly property bool many: sectionId === "hotkeys"
    spacing: 24
    implicitHeight: childrenRect.height

    function focusSetting(key) { if (key === "speed") speed.forceActiveFocus(); else name.forceActiveFocus() }

    ColumnLayout {
        visible: !page.many
        Layout.fillWidth: true
        spacing: 12
        SectionHeader { Layout.fillWidth: true; title: qsTr("Spoken replies"); description: qsTr("Nimbus can read answers aloud. Changes apply immediately.") }
        Toggle { Layout.fillWidth: true; label: qsTr("Read replies aloud"); checked: true }
        Toggle { Layout.fillWidth: true; label: qsTr("Speak in Hindi when I do"); checked: false }
        Label { text: qsTr("Voice"); role: "bodyStrong"; Layout.topMargin: 4 }
        Select { id: voice; Layout.fillWidth: true; label: qsTr("Voice"); model: [{"value": "a", "label": "Aria (warm)"}, {"value": "b", "label": "Kabir (calm)"}]; textRole: "label" }
        Label { text: qsTr("Speaking speed"); role: "bodyStrong"; Layout.topMargin: 4 }
        Slider { id: speed; Layout.fillWidth: true; label: qsTr("Speaking speed"); from: 0.5; to: 2; value: 1; unit: "x"; ticks: 4 }
        TextField { id: name; Layout.fillWidth: true; label: qsTr("Name to use in greetings"); text: "Nicolas"; help: qsTr("Used when Nimbus talks to you. आपका नाम हिंदी में भी लिख सकते हैं।") }
    }
    ColumnLayout {
        visible: !page.many
        Layout.fillWidth: true
        spacing: 8
        SectionHeader { Layout.fillWidth: true; title: qsTr("Privacy"); description: qsTr("A long description that has to wrap onto a second line without clipping, even at a larger text size or in a narrow window.") }
        Banner { Layout.fillWidth: true; severity: "info"; text: qsTr("Voice is processed on this PC. Nothing is sent unless you pick a cloud voice.") }
        Repeater {
            model: 3
            delegate: ListRow { required property int index; Layout.fillWidth: true; title: [qsTr("Keep voice clips for 7 days"), qsTr("Allow screen reading"), qsTr("Share crash reports")][index]; subtitle: qsTr("Off by default"); icon: "shield"; chevron: true }
        }
    }
    ColumnLayout {
        visible: page.many
        Layout.fillWidth: true
        spacing: 2
        SectionHeader { Layout.fillWidth: true; title: qsTr("Shortcuts"); description: qsTr("Global keys work from any app.") }
        Repeater {
            model: 22
            delegate: ListRow {
                required property int index
                Layout.fillWidth: true
                title: index === 0 ? qsTr("Talk to Nimbus") : qsTr("Command %1").arg(index)
                subtitle: index % 3 === 0 ? qsTr("Works while a game is running") : ""
                icon: "keyboard"; keys: index === 0 ? ["Super", "Space"] : ["Ctrl", "Alt", String(index % 10)]
                pos: index; count: 22
            }
        }
    }
}
