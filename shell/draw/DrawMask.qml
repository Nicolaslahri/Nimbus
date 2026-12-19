import Quickshell
import QtQuick

// The click mask of one overlay window: one Region per hit rect, rebuilt whenever `rects` changes.
//   PanelWindow { mask: dm.region;  DrawMask { id: dm; rects: HG.toLocal(HG.forScreen(...), mon) } }
// With no rects the mask is empty, so the whole window is click-through. Replaces the old padded bounding boxes.
Scope {
    id: root
    property var rects: []                       // [{x, y, w, h}] window-local
    readonly property alias region: all

    Region { id: all; regions: parts.instances }
    Variants {
        id: parts
        model: root.rects
        Region {
            required property var modelData
            x: modelData.x; y: modelData.y; width: modelData.w; height: modelData.h
        }
    }
}
