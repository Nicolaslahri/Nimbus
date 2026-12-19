import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// In-place settings for one widget. Fields come from widget.params [{key,label,type,options?,default?}] when the
// widget declares them, otherwise they are inferred from the keys of widget.config (bool, number, text).
// Emits the whole config object with the one changed key (the daemon validates and echoes it back).
ColumnLayout {
    id: root
    property var widget: ({})
    signal edited(var cfg)

    spacing: Theme.sp.md
    readonly property var cfg: widget && widget.config ? widget.config : ({})
    readonly property var fields: {
        var out = []
        var ps = widget && widget.params ? widget.params : null
        if (ps && ps.length) {
            for (var i = 0; i < ps.length; ++i) out.push(ps[i])
        } else {
            for (var k in cfg) {
                var v = cfg[k], t = typeof v
                if (t === "boolean") out.push({ key: k, label: k, type: "bool" })
                else if (t === "number") out.push({ key: k, label: k, type: "number" })
                else if (t === "string") out.push({ key: k, label: k, type: "text" })
            }
        }
        return out
    }
    function val(f) { return cfg[f.key] !== undefined ? cfg[f.key] : f.default }
    function set(key, value) {
        var c = {}
        for (var k in cfg) c[k] = cfg[k]
        c[key] = value
        edited(c)
    }

    Label { visible: root.fields.length === 0; Layout.fillWidth: true; dim: true; role: "caption"
        text: qsTr("This widget has nothing to set up.") }

    Repeater {
        model: root.fields
        delegate: Loader {
            id: ld
            required property var modelData
            Layout.fillWidth: true
            sourceComponent: modelData.type === "bool" ? boolC : modelData.type === "choice" ? choiceC : textC
        }
    }

    Component {
        id: boolC
        Toggle {
            readonly property var f: parent && parent.modelData ? parent.modelData : ({})
            label: f.label || f.key
            Binding on checked { value: !!root.val(f) }
            onToggled: root.set(f.key, checked)
        }
    }
    Component {
        id: choiceC
        ColumnLayout {
            readonly property var f: parent && parent.modelData ? parent.modelData : ({})
            spacing: Theme.sp.xs
            Label { Layout.fillWidth: true; text: f.label || f.key; role: "bodyStrong" }
            Select {
                Layout.fillWidth: true
                label: f.label || f.key
                model: (f.options || []).map(function (o) { return typeof o === "object" ? o : { value: o, label: String(o) } })
                Component.onCompleted: {
                    var cur = root.val(f)
                    for (var i = 0; i < model.length; ++i) if (model[i].value === cur) currentIndex = i
                }
                onActivated: function (i) { root.set(f.key, model[i].value) }
            }
        }
    }
    Component {
        id: textC
        TextField {
            readonly property var f: parent && parent.modelData ? parent.modelData : ({})
            readonly property bool num: f.type === "number"
            label: f.label || f.key
            text: root.val(f) === undefined ? "" : String(root.val(f))
            error: num && text !== "" && isNaN(Number(text)) ? qsTr("Enter a number") : ""
            onAccepted: commit()
            inputField.onEditingFinished: commit()
            function commit() {
                if (num) { if (text !== "" && !isNaN(Number(text))) root.set(f.key, Number(text)) }
                else if (text !== String(root.val(f) === undefined ? "" : root.val(f))) root.set(f.key, text)
            }
        }
    }
}
