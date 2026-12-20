// Resize the preview independently of its design coordinate system.
import QtQuick
Rectangle {
    id:preview
    width: 1008; height:735; color:"#050a12"
    property int demo:0
    function settings(full) {
        demo=0
        view.item.openQuick()
        view.item.showFull(full)
    }
    Loader {
        id:view
        anchors.centerIn:parent
        scale: Math.min(preview.width/width,preview.height/height)
        source:["FlowSettings.qml","FlowBar.qml","TimerMorph.qml","FlowMedia.qml"][preview.demo]
        focus:true
    }
    Connections {
        target:view.item;ignoreUnknownSignals:true
        function onSettingsRequested(){preview.settings(false)}
    }
    Shortcut { sequence:"1"; onActivated:preview.settings(false) }
    Shortcut { sequence:"4"; onActivated:preview.settings(true) }
    Shortcut { sequence:"2"; onActivated:preview.demo=1 }
    Shortcut { sequence:"5"; onActivated:preview.demo=3 }
    Shortcut { sequence:"3"; onActivated:preview.demo=2 }
}
