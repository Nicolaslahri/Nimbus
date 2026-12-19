import QtQuick
import ".."

// Themed Text. `role` picks size/line/weight from Type. Wraps by default, never clips
// Devanagari (proportional line height 1.4, no letter spacing).
Text {
    id: t
    property string role: "body"
    property bool dim: false
    property bool faint: false
    readonly property bool deva: /[ऀ-ॿ]/.test(text)
    font: Type.font(role)
    color: faint ? Theme.textFaint : dim ? Theme.textDim : Theme.text
    wrapMode: Text.Wrap
    lineHeightMode: Text.ProportionalHeight
    lineHeight: deva ? 1.4 : Type.ratio(role)
    renderType: Text.NativeRendering
    Accessible.role: Accessible.StaticText
    Accessible.name: text
}
