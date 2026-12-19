import QtQuick

// Text in the onboarding type scale. role: title | lead | body | step | detail | fine | label | code
Text {
    id: root
    property string role: "body"
    property bool tabularNums: false
    readonly property var scale: ({
        "title":  { px: Look.sizeTitle,  w: Font.DemiBold, dim: false },
        "lead":   { px: Look.sizeBody,   w: Font.Normal,   dim: false },
        "body":   { px: Look.sizeBody,   w: Font.Normal,   dim: false },
        "step":   { px: Look.sizeStep,   w: Font.DemiBold, dim: false },
        "detail": { px: Look.sizeDetail, w: Font.Normal,   dim: true },
        "fine":   { px: Look.sizeFine,   w: Font.Normal,   dim: true },
        "label":  { px: Look.sizeButton, w: Font.Medium,   dim: false },
        "code":   { px: Look.sizeCode,   w: Font.DemiBold, dim: false }
    })
    readonly property var spec: scale[role] || scale["body"]
    color: spec.dim ? Look.dim : Look.ink
    font.family: role === "code" ? Look.mono : Look.sans
    font.pixelSize: spec.px
    font.weight: spec.w
    font.features: (tabularNums || role === "code") ? { "tnum": 1 } : ({})
    lineHeight: Look.lineHeight
    wrapMode: Text.Wrap
    textFormat: Text.PlainText
    renderType: Text.NativeRendering
    Accessible.role: Accessible.StaticText
    Accessible.name: text
}
