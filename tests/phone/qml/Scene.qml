import QtQuick
import QtQuick.Layouts
import "../../../shell"

// Cards on the Nimbus backdrop, for the render check: one MockUi, the three phone components stacked.
Rectangle {
    id: scene
    width: 700; height: 1100
    color: "#0f1020"
    property alias ui: mock
    property bool showPair: true
    property bool showDevices: true
    property bool showIndicator: true
    MockUi { id: mock; objectName: "mock" }
    ColumnLayout {
        x: 30; y: 20; width: 640; spacing: 10
        PhoneIndicator { ui: mock; visible: scene.showIndicator && mock.phoneIndicator !== null; Layout.alignment: Qt.AlignLeft }
        PhonePairCard { objectName: "pair"; ui: mock; visible: scene.showPair && mock.phonePair !== null }
        PhoneDevices { objectName: "devices"; ui: mock; visible: scene.showDevices && mock.phoneDevices !== null }
    }
}
