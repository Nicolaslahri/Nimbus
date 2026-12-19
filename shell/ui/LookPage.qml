import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Look. What Nimbus shows while idle: just the orb, or the full bar, and how the orb is drawn.
// Instant apply: every control emits setValue(key, value) the moment it changes; the host owns the truth and echoes
// it back through the properties below.
// Keys sent: heroOrb (bool), alwaysShowBar (bool), orbSize (int, snapped to orbStep), orbAdaptiveShade (bool).
// Defaults match shell.qml: orb only, 112 px, a shade sampled from the wallpaper.
Item {
    id: root

    // ---- in ----
    property bool heroOrb: true                // idle and working show just the orb
    property bool alwaysShowBar: false         // keep the full bar on screen
    property int orbSize: 112
    property bool orbAdaptiveShade: true
    property bool embedded: false              // inside the Settings window: no own title, no outer margin
    property string query: ""
    property string sectionId: ""

    // ---- out ----
    signal setValue(string key, var value)

    readonly property int orbMin: 80
    readonly property int orbMax: 160
    readonly property int orbStep: 8
    function snapOrbSize(v) {
        var n = (v === null || v === undefined || v === "") ? NaN : Number(v)
        if (!isFinite(n)) return 112
        return Math.max(orbMin, Math.min(orbMax, Math.round(n / orbStep) * orbStep))
    }
    // the orb is what you see while idle; the size and shade only matter then
    readonly property bool orbLook: heroOrb && !alwaysShowBar
    readonly property int orbPx: snapOrbSize(orbSize)

    readonly property int pad: embedded ? 0 : Theme.sp.xxxl
    implicitWidth: 640
    implicitHeight: page.implicitHeight + pad * 2
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Look settings")

    // Render/test hook: when a `fixture` context property exists, seed the inputs from it.
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    function focusSetting(key) {
        var t = key === "heroOrb" ? heroToggle : key === "alwaysShowBar" ? barToggle
              : key === "orbSize" ? sizeSlider : key === "orbAdaptiveShade" ? shadeToggle : null
        if (t) t.forceActiveFocus()
    }

    ColumnLayout {
        id: page
        x: root.pad; y: root.pad
        width: Math.min(root.width - root.pad * 2, 760)
        spacing: Theme.sp.xxl

        Label { visible: !root.embedded; Layout.fillWidth: true; text: qsTr("Look"); role: "title"; Accessible.role: Accessible.Heading }

        // ------------------------------------------------ what stays on screen
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0
            SectionHeader {
                Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                title: qsTr("On screen")
                description: qsTr("Choose what you see while Nimbus is idle or working.")
            }
            SettingRow {
                objectName: "lookHeroRow"
                Layout.fillWidth: true
                title: qsTr("Orb only")
                description: qsTr("Idle and working show just the orb. Click it to open the bar.")
                onActivated: heroToggle.toggle()
                Toggle {
                    id: heroToggle
                    objectName: "lookHero"
                    implicitWidth: 40
                    Binding on checked { value: root.heroOrb }
                    Accessible.name: qsTr("Orb only")
                    onToggled: root.setValue("heroOrb", checked)
                }
            }
            SettingRow {
                objectName: "lookBarRow"
                Layout.fillWidth: true
                divider: false
                title: qsTr("Always show the bar")
                description: qsTr("Keep the full command bar on screen, as before.")
                onActivated: barToggle.toggle()
                Toggle {
                    id: barToggle
                    objectName: "lookBar"
                    implicitWidth: 40
                    Binding on checked { value: root.alwaysShowBar }
                    Accessible.name: qsTr("Always show the bar")
                    onToggled: root.setValue("alwaysShowBar", checked)
                }
            }
        }

        // ------------------------------------------------ the orb itself (only while the orb is what is shown)
        ColumnLayout {
            id: orbOptions
            objectName: "lookOptions"
            Layout.fillWidth: true
            spacing: 0
            enabled: root.orbLook
            opacity: root.orbLook ? 1 : 0.45
            Behavior on opacity { NumberAnimation { duration: Motion.base } }
            SectionHeader {
                Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                title: qsTr("The orb")
                description: root.orbLook ? "" : qsTr("These apply when the orb is shown on its own. Turn on Orb only and turn off Always show the bar.")
            }
            SettingRow {
                Layout.fillWidth: true
                wide: true
                title: qsTr("Orb size")
                description: qsTr("The orb on screen resizes as you drag.")
                RowLayout {
                    width: parent ? parent.width : 320
                    spacing: Theme.sp.lg
                    Slider {
                        id: sizeSlider
                        objectName: "orbSizeSlider"
                        Layout.fillWidth: true
                        from: root.orbMin; to: root.orbMax; stepSize: root.orbStep
                        snapMode: T.Slider.SnapAlways
                        label: qsTr("Orb size")
                        unit: " px"
                        Binding on value { value: root.orbPx; when: !sizeSlider.pressed }
                        onMoved: root.setValue("orbSize", root.snapOrbSize(value))
                    }
                    Label {
                        objectName: "orbSizeLabel"
                        text: qsTr("%1 px").arg(root.orbPx)
                        role: "caption"; dim: true
                        Layout.minimumWidth: 48
                        horizontalAlignment: Text.AlignRight
                    }
                }
            }
            SettingRow {
                Layout.fillWidth: true
                divider: false
                title: qsTr("Adapt to the wallpaper")
                description: qsTr("A faint shade behind the orb keeps it readable on bright wallpapers.")
                onActivated: shadeToggle.toggle()
                Toggle {
                    id: shadeToggle
                    objectName: "lookShade"
                    implicitWidth: 40
                    Binding on checked { value: root.orbAdaptiveShade }
                    Accessible.name: qsTr("Adapt to the wallpaper")
                    onToggled: root.setValue("orbAdaptiveShade", checked)
                }
            }
        }
    }
}
