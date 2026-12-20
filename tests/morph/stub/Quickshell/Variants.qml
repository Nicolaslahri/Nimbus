import QtQuick
// Test stand-in for Quickshell's Variants: one delegate per model entry (the screens list is empty in tests).
Instantiator {
    default property alias variantDelegate: inst.delegate
    id: inst
}
