import QtQuick
QtObject {
    property string path: ""
    property bool watchChanges: false
    property bool printErrors: true
    property string stored: ""
    signal loaded()
    signal loadFailed(var err)
    signal fileChanged()
    function text() { return stored }
    function reload() {}
    function setText(t) { stored = t }
    Component.onCompleted: if (stored === "") loadFailed("none"); else loaded()
}
