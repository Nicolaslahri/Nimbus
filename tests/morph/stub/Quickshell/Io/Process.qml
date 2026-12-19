import QtQuick
QtObject {
    property bool running: false
    property var command: []
    property bool stdinEnabled: false
    property var stdout: null
    property var stderr: null
    property var writes: []
    signal exited(int code, int status)
    function write(s) { writes.push(s) }
    function exec(c) { command = c }
}
