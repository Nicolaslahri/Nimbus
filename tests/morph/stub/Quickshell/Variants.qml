import QtQml

// Stand-in for Quickshell's Variants: keeps the model and the delegate, creates nothing (no screens offscreen).
QtObject {
    property var model: []
    default property Component delegate
}
