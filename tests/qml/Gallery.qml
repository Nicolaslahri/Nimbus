import QtQuick
import "../../shell/draw"

// Every stroke shape over a light and a dark backdrop (used by draw_shapes.qml and for eyeballing renders).
Item {
    id: root
    width: 960; height: 520
    property bool animate: false
    Rectangle { x: 0; y: 0; width: 480; height: 520; color: "#e9ebf0" }
    Rectangle { x: 480; y: 0; width: 480; height: 520; color: "#161826" }
    Repeater {
        model: [0, 480]
        delegate: Item {
            required property int modelData
            x: modelData; width: 480; height: 520
            Text { x: 30; y: 30; text: "Project settings"; font.pixelSize: 26; color: modelData ? "#eee" : "#222" }
            Arrow { objectName: "arrow"; x1: 40; y1: 120; x2: 220; y2: 80; animate: root.animate }
            Arrow { objectName: "carrow"; x1: 260; y1: 70; x2: 440; y2: 150; curve: 0.35; color: "violet"; animate: root.animate }
            Ellipse { objectName: "ellipse"; bx: 40; bw: 170; by: 170; bh: 80; color: "danger"; animate: root.animate }
            Ellipse { objectName: "circle"; bx: 260; bw: 90; by: 160; bh: 90; color: "amber"; animate: root.animate }
            Box { objectName: "box"; bx: 370; by: 170; bw: 90; bh: 60; animate: root.animate }
            Box { objectName: "rbox"; bx: 40; by: 280; bw: 150; bh: 50; radius: 12; fillColor: "violet"; color: "violet"; animate: root.animate }
            Highlighter { objectName: "hl"; bx: 220; by: 288; bw: 200; bh: 26; animate: root.animate }
            Text { x: 224; y: 288; text: "highlighted words"; font.pixelSize: 20; color: modelData ? "#eee" : "#222" }
            Underline { objectName: "ul"; x1: 40; y1: 380; x2: 200; y2: 380; animate: root.animate; color: "cyan" }
            Underline { objectName: "wul"; x1: 240; y1: 380; x2: 440; y2: 380; wavy: true; animate: root.animate; color: "danger" }
            Freehand {
                objectName: "ink"; animate: root.animate; color: "amber"
                points: [{x:40,y:460},{x:80,y:430},{x:120,y:465},{x:160,y:430},{x:200,y:465},{x:230,y:440}]
            }
            Measure { objectName: "measure"; x1: 260; y1: 450; x2: 440; y2: 450; animate: root.animate }
        }
    }
}
