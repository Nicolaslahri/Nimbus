import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "AppearancePage"

// Settings > Appearance. Instant apply: each change goes to Theme.override (live) and out through appearance(patch) / a11y(patch).
// The host owns the truth and echoes it back through the properties below (events `appearance`, `a11y`).
// appearance patch keys: scheme, accentSource, accent (hex, only with source "swatch"), name, persona, avatar ("" = remove),
//   textScale, reduceMotion, reduceTransparency, rounding ("os" | 8 | 12 | 16).
// a11y patch keys: announce, soundCues, keyHints, captions.
// Orb and bar: look(key, value) with key heroOrb | alwaysShowBar | orbSize | orbAdaptiveShade | size | compact | position.
Item {
    id: root

    // ---- in ----
    property string scheme: "auto"                 // auto | dark | light | hc
    property string accentSource: "os"             // os | theme | swatch
    property color accentOS: "transparent"         // detected system accent (alpha 0 = none)
    property string accentSwatch: ""               // chosen hex when source is swatch
    property var swatches: [
        { hex: "#3b82f6", name: qsTr("Blue") }, { hex: "#0f9b8e", name: qsTr("Teal") },
        { hex: "#2f9e44", name: qsTr("Green") }, { hex: "#c77c02", name: qsTr("Amber") },
        { hex: "#e5604d", name: qsTr("Coral") }, { hex: "#d6457f", name: qsTr("Rose") } ]
    property string themePath: ""                  // ~/.config/nimbus/theme.json (Windows: %APPDATA%\nimbus\theme.json)
    property color accentTheme: "transparent"      // accent read from theme.json
    property string themeState: "missing"          // ok | missing | invalid | loading
    property string themeMessage: ""               // parse error or "Loaded 14:02"
    property string name: "Nimbus"
    property string persona: ""
    property string avatar: ""                     // file URL or ""
    property real textScale: 1.0                   // 0.85 .. 1.5
    property string reduceMotion: "auto"           // auto | on | off
    property bool osReducedMotion: Motion.osReduced
    property bool reduceTransparency: false
    property string roundingMode: "os"             // os | 8 | 12 | 16
    property int osRounding: 12
    property var a11y: ({ announce: "all", soundCues: true, keyHints: true, captions: false, screenReader: false })
    property bool loading: false
    property string error: ""
    // orb and bar (the old "Look" popup)
    property bool heroOrb: true                    // orb only: idle and working show just the orb
    property bool alwaysShowBar: false
    property int orbSize: 112                      // 80 .. 160 in steps of 8
    property bool orbAdaptiveShade: true
    property string barSize: "medium"              // small | medium | large
    property bool barCompact: false
    property string barPosition: "custom"          // custom | bottom | bottom-left | bottom-right | top | top-left | top-right
    property bool canTop: true                     // the desktop can place the bar at the top
    readonly property bool orbLook: heroOrb && !alwaysShowBar     // the orb is what shows while idle
    readonly property var positions: [
        { value: "custom", label: qsTr("Where I put it") }, { value: "bottom", label: qsTr("Bottom") },
        { value: "bottom-left", label: qsTr("Bottom left") }, { value: "bottom-right", label: qsTr("Bottom right") },
        { value: "top", label: qsTr("Top") }, { value: "top-left", label: qsTr("Top left") }, { value: "top-right", label: qsTr("Top right") } ]
    readonly property var shownPositions: positions.filter(function (o) { return canTop || o.value.indexOf("top") !== 0 })

    // ---- out ----
    signal look(string key, var value)
    signal appearance(var patch)
    signal a11yPatch(var patch)
    signal reloadTheme()
    signal openThemeFile()
    signal chooseAvatar()
    signal dismissError()

    readonly property bool wide: width >= 940
    readonly property int previewW: Math.round(336 * Math.max(1, Type.scale))
    implicitWidth: 1000
    implicitHeight: wide ? Math.max(flick.contentHeight, 640) : flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Appearance settings")

    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    // ---------------------------------------------------------------- apply
    function _hex(c) { return String(Qt.color(c)) }
    function _patch(p) {
        var o = {}
        if (p.scheme !== undefined) { scheme = p.scheme; o.scheme = p.scheme }
        if (p.accentSource !== undefined) accentSource = p.accentSource
        if (p.accent !== undefined) accentSwatch = p.accent
        if (p.accentSource !== undefined || p.accent !== undefined)
            o.accent = accentSource === "swatch" && accentSwatch !== "" ? accentSwatch : "transparent"
        if (p.textScale !== undefined) { textScale = p.textScale; o.textScale = p.textScale }
        if (p.reduceMotion !== undefined) { reduceMotion = p.reduceMotion; o.reduceMotion = p.reduceMotion }
        if (p.reduceTransparency !== undefined) { reduceTransparency = p.reduceTransparency; o.reduceTransparency = p.reduceTransparency }
        if (p.rounding !== undefined) { roundingMode = String(p.rounding); o.rounding = roundingMode === "os" ? osRounding : parseInt(roundingMode) }
        if (p.name !== undefined) name = p.name
        if (p.persona !== undefined) persona = p.persona
        if (p.avatar !== undefined) avatar = p.avatar
        Theme.override(o)
        appearance(p)
    }
    function _patchA11y(p) {
        var a = {}
        for (var k in root.a11y) a[k] = root.a11y[k]
        for (var j in p) a[j] = p[j]
        root.a11y = a
        a11yPatch(p)
    }

    property var _undo: null
    property string _toast: ""
    function resetToSystem() {
        _undo = { scheme: scheme, accentSource: accentSource, accent: accentSwatch, textScale: textScale,
                  reduceMotion: reduceMotion, reduceTransparency: reduceTransparency, rounding: roundingMode }
        _patch({ scheme: "auto", accentSource: "os", textScale: 1.0, reduceMotion: "auto", reduceTransparency: false, rounding: "os" })
        _toast = qsTr("Appearance now follows your system.")
        ann.announce(_toast, false)
    }
    readonly property bool followsSystem: scheme === "auto" && accentSource === "os" && Math.abs(textScale - 1) < 0.001
        && reduceMotion === "auto" && !reduceTransparency && roundingMode === "os"

    readonly property string sysMode: Theme.osDark ? qsTr("dark") : qsTr("light")
    readonly property string suggestedAccent: _hex(Theme.ensure(Theme.accent, Theme.surfaceBase, 3.0))
    function _validHex(t) { return /^#?[0-9a-fA-F]{6}$/.test(t.trim()) }

    Announcer { id: ann }

    // ---------------------------------------------------------------- page body
    Item {
        id: body
        anchors.fill: parent

        Flickable {
            id: flick
            anchors { left: parent.left; top: parent.top; bottom: parent.bottom
                      right: root.wide ? side.left : parent.right }
            contentWidth: width
            contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height
            T.ScrollBar.vertical: Scroller {}

            // keep the focused control on screen when tabbing
            Connections {
                target: root.Window.window
                function onActiveFocusItemChanged() {
                    var it = root.Window.window ? root.Window.window.activeFocusItem : null
                    if (!it) return
                    for (var a = it; a; a = a.parent) if (a === flick.contentItem) break
                    if (!a) return
                    var p = it.mapToItem(flick.contentItem, 0, 0)
                    var pad = Theme.sp.xxl
                    if (p.y < flick.contentY + pad) flick.contentY = Math.max(0, p.y - pad)
                    else if (p.y + it.height > flick.contentY + flick.height - pad)
                        flick.contentY = Math.min(flick.contentHeight - flick.height, p.y + it.height - flick.height + pad)
                }
            }

            ColumnLayout {
                id: page
                x: Theme.sp.xxxl; y: Theme.sp.xxxl
                width: Math.min(flick.width - Theme.sp.xxxl * 2, 720)
                spacing: Theme.sp.xxl
                enabled: !root.loading
                opacity: root.loading ? 0.5 : 1

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    Label { Layout.fillWidth: true; text: qsTr("Appearance"); role: "title"; Accessible.role: Accessible.Heading }
                    Spinner { visible: root.loading; Accessible.name: qsTr("Loading appearance") }
                    Button {
                        text: qsTr("Follow system")
                        iconName: "sync"
                        enabled: !root.followsSystem
                        reason: qsTr("Already following your system")
                        onClicked: root.resetToSystem()
                        Accessible.name: qsTr("Reset appearance to system defaults")
                    }
                }

                Banner {
                    visible: root.error !== ""
                    Layout.fillWidth: true
                    severity: "danger"
                    title: qsTr("Couldn't save that change")
                    text: root.error
                    dismissible: true
                    onDismissed: root.dismissError()
                }

                Banner {
                    visible: contrast.failures.length > 0 && !Theme.hc
                    Layout.fillWidth: true
                    severity: "warning"
                    title: contrast.accentFails ? qsTr("This accent is hard to see") : qsTr("Some colours are below the contrast target")
                    text: contrast.accentFails
                        ? qsTr("Sliders, toggles and the focus ring reach only %1 to 1 against cards (3 to 1 is the minimum). Text in the accent colour is corrected automatically.").arg(contrast.accentRatio.toFixed(1))
                        : qsTr("Open the contrast check below to see which ones.")
                    actionText: contrast.accentFails && root.accentSource !== "os" ? qsTr("Use a stronger shade") : ""
                    onAction: root._patch({ accentSource: "swatch", accent: root.suggestedAccent })
                }

                // preview on narrow layouts
                PreviewPanel {
                    visible: !root.wide
                    Layout.fillWidth: true
                    name: root.name; avatar: root.avatar; persona: root.persona
                }

                // ------------------------------------------------ orb and bar
                ColumnLayout {
                    objectName: "orbAndBar"
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Orb and bar") }
                    PrefRow {
                        Layout.fillWidth: true
                        title: qsTr("Orb only")
                        description: qsTr("Idle and working show just the orb. Click it to open the bar.")
                        Toggle {
                            objectName: "lookHero"; implicitWidth: 40
                            Binding on checked { value: root.heroOrb }
                            Accessible.name: qsTr("Orb only")
                            onToggled: root.look("heroOrb", checked)
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true
                        title: qsTr("Always show the bar")
                        description: qsTr("Keep the full command bar on screen.")
                        Toggle {
                            objectName: "lookBar"; implicitWidth: 40
                            Binding on checked { value: root.alwaysShowBar }
                            Accessible.name: qsTr("Always show the bar")
                            onToggled: root.look("alwaysShowBar", checked)
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true; wide: true
                        enabled: root.orbLook; opacity: root.orbLook ? 1 : 0.45
                        title: qsTr("Orb size")
                        description: qsTr("The orb on screen resizes as you drag.")
                        RowLayout {
                            width: parent.width; spacing: Theme.sp.md
                            Slider {
                                id: orbSlider
                                objectName: "orbSizeSlider"
                                Layout.fillWidth: true
                                label: qsTr("Orb size"); from: 80; to: 160; stepSize: 8
                                snapMode: T.Slider.SnapAlways
                                Binding on value { value: root.orbSize; when: !orbSlider.pressed }
                                onMoved: root.look("orbSize", value)
                            }
                            Label { objectName: "orbSizeLabel"; text: root.orbSize + " px"; role: "bodyStrong" }
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true
                        enabled: root.orbLook; opacity: root.orbLook ? 1 : 0.45
                        title: qsTr("Adapt to the wallpaper")
                        description: qsTr("A faint shade behind the orb keeps it readable on bright wallpapers.")
                        Toggle {
                            objectName: "lookShade"; implicitWidth: 40
                            Binding on checked { value: root.orbAdaptiveShade }
                            Accessible.name: qsTr("Adapt to the wallpaper")
                            onToggled: root.look("orbAdaptiveShade", checked)
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true; wide: true
                        title: qsTr("Bar size")
                        description: qsTr("How large the command bar is.")
                        ChipGroup {
                            objectName: "barSize"
                            width: parent.width
                            label: qsTr("Bar size")
                            options: [ { id: "small", label: qsTr("Small") }, { id: "medium", label: qsTr("Medium") }, { id: "large", label: qsTr("Large") } ]
                            Binding on current { value: root.barSize }
                            onChanged: root.look("size", current)
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true
                        title: qsTr("Compact bar")
                        description: qsTr("Tighter spacing, less height.")
                        Toggle {
                            objectName: "barCompact"; implicitWidth: 40
                            Binding on checked { value: root.barCompact }
                            Accessible.name: qsTr("Compact bar")
                            onToggled: root.look("compact", checked)
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true; divider: false
                        title: qsTr("Bar position")
                        description: qsTr("Where the bar sits on the screen.")
                        Select {
                            objectName: "barPosition"
                            implicitWidth: 200
                            label: qsTr("Bar position")
                            model: root.shownPositions
                            currentIndex: { for (var i = 0; i < root.shownPositions.length; ++i) if (root.shownPositions[i].value === root.barPosition) return i; return -1 }
                            onActivated: function (i) { root.look("position", root.shownPositions[i].value) }
                        }
                    }
                }

                // ------------------------------------------------ colour scheme
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Colour scheme") }
                    PrefRow {
                        Layout.fillWidth: true; wide: true; divider: false
                        title: qsTr("Theme")
                        description: root.scheme === "auto" ? qsTr("Follows your system, which is %1 right now.").arg(root.sysMode)
                            : root.scheme === "hc" ? qsTr("Black and white with strong outlines. No transparency or shadows.")
                            : qsTr("Always %1, whatever your system uses.").arg(root.scheme === "dark" ? qsTr("dark") : qsTr("light"))
                        ChipGroup {
                            id: schemeGroup
                            width: parent.width
                            label: qsTr("Theme")
                            options: [ { id: "auto", label: qsTr("Auto"), icon: "sync" }, { id: "dark", label: qsTr("Dark"), icon: "dark_mode" },
                                       { id: "light", label: qsTr("Light"), icon: "light_mode" }, { id: "hc", label: qsTr("High contrast"), icon: "contrast" } ]
                            Binding on current { value: root.scheme }
                            onChanged: root._patch({ scheme: current })
                        }
                    }
                }

                // ------------------------------------------------ accent
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader {
                        Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                        title: qsTr("Accent colour")
                        description: qsTr("Used only for what is selected, live or in progress.")
                    }
                    Banner {
                        visible: Theme.hc
                        Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.sm
                        severity: "info"
                        text: qsTr("High contrast uses fixed colours, so the accent is paused.")
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Theme.sp.lg
                        enabled: !Theme.hc
                        opacity: Theme.hc ? 0.5 : 1
                        ChipGroup {
                            Layout.fillWidth: true
                            label: qsTr("Accent source")
                            options: [ { id: "os", label: qsTr("System"), icon: "settings" }, { id: "theme", label: qsTr("theme.json"), icon: "palette" },
                                       { id: "swatch", label: qsTr("Pick a colour"), icon: "tune" } ]
                            Binding on current { value: root.accentSource }
                            onChanged: root._patch({ accentSource: current })
                        }

                        // system
                        RowLayout {
                            visible: root.accentSource === "os"
                            Layout.fillWidth: true
                            spacing: Theme.sp.md
                            Rectangle {
                                implicitWidth: 28; implicitHeight: 28; radius: 14
                                color: root.accentOS.a > 0 ? root.accentOS : Theme.accentDefault
                                border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong
                            }
                            Label {
                                Layout.fillWidth: true; dim: true
                                text: root.accentOS.a > 0 ? qsTr("Taken from your system: %1").arg(root._hex(root.accentOS))
                                    : qsTr("Your system doesn't share an accent, so Nimbus uses its own cyan.")
                            }
                        }

                        // theme.json
                        ColumnLayout {
                            visible: root.accentSource === "theme"
                            Layout.fillWidth: true
                            spacing: Theme.sp.sm
                            TextField {
                                Layout.fillWidth: true
                                label: qsTr("Theme file")
                                text: root.themePath
                                readOnly: true
                                clearable: false
                                help: qsTr("Edit this file, or let matugen or pywal write it. Changes apply on their own.")
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Theme.sp.md
                                Button {
                                    text: qsTr("Reload")
                                    iconName: "sync"
                                    busy: root.themeState === "loading"
                                    onClicked: root.reloadTheme()
                                }
                                Button { text: qsTr("Open file"); variant: "subtle"; iconName: "open_in_new"; onClicked: root.openThemeFile() }
                                Item { Layout.fillWidth: true }
                                Rectangle {
                                    visible: root.themeState === "ok" && root.accentTheme.a > 0
                                    implicitWidth: 20; implicitHeight: 20; radius: 10
                                    color: root.accentTheme; border.width: 1; border.color: Theme.strokeStrong
                                }
                            }
                            Banner {
                                Layout.fillWidth: true
                                visible: root.themeState === "missing" || root.themeState === "invalid"
                                severity: root.themeState === "invalid" ? "danger" : "warning"
                                title: root.themeState === "invalid" ? qsTr("Couldn't read theme.json") : qsTr("No theme file found")
                                text: root.themeMessage !== "" ? root.themeMessage
                                    : qsTr("Nimbus is using the system accent until a file with an accent colour appears.")
                            }
                            RowLayout {
                                visible: root.themeState === "ok"
                                spacing: Theme.sp.sm
                                Icon { name: "check_circle"; size: 16; color: Theme.success }
                                Label { text: root.themeMessage !== "" ? root.themeMessage : qsTr("Loaded"); role: "caption"; dim: true }
                            }
                        }

                        // swatch
                        ColumnLayout {
                            visible: root.accentSource === "swatch"
                            Layout.fillWidth: true
                            spacing: Theme.sp.lg
                            Swatches {
                                swatches: root.swatches
                                current: root.accentSwatch
                                onPicked: function (hex) { root._patch({ accentSource: "swatch", accent: hex }) }
                            }
                            TextField {
                                id: hexField
                                Layout.preferredWidth: 220; Layout.maximumWidth: 220
                                label: qsTr("Custom hex")
                                placeholder: "#3b82f6"
                                clearable: false
                                error: text !== "" && !root._validHex(text) ? qsTr("Use six digits, like #3b82f6.") : ""
                                Binding { target: hexField; property: "text"; value: root.accentSwatch; when: !hexField.inputField.activeFocus }
                                onAccepted: if (root._validHex(text)) root._patch({ accentSource: "swatch", accent: (text.trim().charAt(0) === "#" ? "" : "#") + text.trim().toLowerCase() })
                                inputField.onEditingFinished: if (root._validHex(text)) root._patch({ accentSource: "swatch", accent: (text.trim().charAt(0) === "#" ? "" : "#") + text.trim().toLowerCase() })
                            }
                        }
                    }
                }

                // ------------------------------------------------ shape and surfaces
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Shape and surfaces") }
                    PrefRow {
                        Layout.fillWidth: true; wide: true
                        title: qsTr("Corner rounding")
                        description: qsTr("How round cards, fields and buttons are.")
                        ChipGroup {
                            width: parent.width
                            label: qsTr("Corner rounding")
                            options: [ { id: "os", label: qsTr("Match system") }, { id: "8", label: qsTr("Square") },
                                       { id: "12", label: qsTr("Soft") }, { id: "16", label: qsTr("Round") } ]
                            Binding on current { value: root.roundingMode }
                            onChanged: root._patch({ rounding: current })
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true; divider: false
                        title: qsTr("Reduce transparency")
                        description: qsTr("Solid backgrounds and no shadows. Easier to read on busy wallpapers.")
                        onActivated: tTrans.toggle()
                        Toggle {
                            id: tTrans
                            implicitWidth: 40
                            Binding on checked { value: root.reduceTransparency }
                            Accessible.name: qsTr("Reduce transparency")
                            onToggled: root._patch({ reduceTransparency: checked })
                        }
                    }
                }

                // ------------------------------------------------ text size
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Text size") }
                    PrefRow {
                        Layout.fillWidth: true; wide: true; divider: false
                        title: qsTr("Size of text in Nimbus")
                        description: qsTr("Applies to the bar, cards and settings. Buttons grow with it.")
                        RowLayout {
                            width: parent ? parent.width : 300
                            spacing: Theme.sp.lg
                            Label { text: "A"; role: "caption"; dim: true; Accessible.ignored: true }
                            Slider {
                                id: scaleSlider
                                Layout.fillWidth: true
                                from: 0.85; to: 1.5; stepSize: 0.05; ticks: 14; unit: "×"
                                snapMode: T.Slider.SnapAlways
                                label: qsTr("Text size")
                                Binding on value { value: root.textScale; when: !scaleSlider.pressed && !scaleCommit.running }
                                onMoved: scaleCommit.restart()
                                onPressedChanged: if (!pressed) scaleCommit.restart()
                                Timer { id: scaleCommit; interval: 280; onTriggered: root._patch({ textScale: Math.round(scaleSlider.value * 100) / 100 }) }
                            }
                            Label { text: "A"; role: "title"; dim: true; Accessible.ignored: true }
                            Label {
                                Layout.preferredWidth: 48; horizontalAlignment: Text.AlignRight
                                text: Math.round(scaleSlider.value * 100) + "%"; role: "bodyStrong"
                                Accessible.ignored: true
                            }
                        }
                    }
                }

                // ------------------------------------------------ contrast
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    SectionHeader {
                        Layout.fillWidth: true
                        title: qsTr("Contrast check")
                        description: qsTr("Measured live from the colours you have chosen.")
                    }
                    ContrastReadout { id: contrast; Layout.fillWidth: true }
                }

                // ------------------------------------------------ motion
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Motion") }
                    PrefRow {
                        Layout.fillWidth: true; wide: true; divider: false
                        title: qsTr("Animations")
                        description: root.reduceMotion === "auto"
                            ? (root.osReducedMotion ? qsTr("Your system asks for less motion, so animations are off.") : qsTr("Follows your system. Animations are on right now."))
                            : root.reduceMotion === "on" ? qsTr("Fades and movement are replaced by instant changes. Progress still updates.")
                            : qsTr("Animations stay on, even if your system asks for less.")
                        ChipGroup {
                            width: parent.width
                            label: qsTr("Animations")
                            options: [ { id: "auto", label: qsTr("Match system") }, { id: "on", label: qsTr("Reduce") }, { id: "off", label: qsTr("Full") } ]
                            Binding on current { value: root.reduceMotion }
                            onChanged: root._patch({ reduceMotion: current })
                        }
                    }
                }

                // ------------------------------------------------ name and persona
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.lg
                    SectionHeader {
                        Layout.fillWidth: true
                        title: qsTr("Name and persona")
                        description: qsTr("How the assistant is called and how it sounds. Persona changes tone only, never what Nimbus may do.")
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.sp.lg
                        Rectangle {
                            id: avatarTile
                            implicitWidth: 64; implicitHeight: 64; radius: Theme.r.md
                            color: Theme.surfaceRaised
                            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong
                            Accessible.role: Accessible.Graphic
                            Accessible.name: root.avatar !== "" ? qsTr("Current avatar") : qsTr("No avatar chosen, showing the first letter of the name")
                            Image {
                                id: avatarImg
                                anchors.fill: parent; anchors.margins: 1
                                source: root.avatar; fillMode: Image.PreserveAspectCrop; asynchronous: true
                                visible: status === Image.Ready
                            }
                            Label {
                                anchors.centerIn: parent; visible: !avatarImg.visible
                                text: (root.name !== "" ? root.name : "N").charAt(0).toUpperCase(); role: "hero"
                                Accessible.ignored: true
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Theme.sp.sm
                            Label { text: qsTr("Avatar"); role: "bodyStrong" }
                            RowLayout {
                                spacing: Theme.sp.sm
                                Button { text: root.avatar !== "" ? qsTr("Change image") : qsTr("Choose image"); iconName: "upload"; onClicked: root.chooseAvatar() }
                                Button { visible: root.avatar !== ""; text: qsTr("Remove"); variant: "subtle"; onClicked: root._patch({ avatar: "" }) }
                            }
                        }
                    }
                    TextField {
                        id: nameField
                        Layout.fillWidth: true
                        label: qsTr("Name")
                        placeholder: "Nimbus"
                        help: qsTr("Shown on the bar and in replies.")
                        Binding { target: nameField; property: "text"; value: root.name; when: !nameField.inputField.activeFocus }
                        function commit() { var t = text.trim(); if (t !== root.name) root._patch({ name: t }) }
                        onAccepted: commit()
                        inputField.onEditingFinished: commit()
                    }
                    TextField {
                        id: personaField
                        Layout.fillWidth: true
                        label: qsTr("Persona")
                        multiline: true; lines: 3
                        placeholder: qsTr("For example: short, dry and friendly. Replies in Hinglish when I do.")
                        help: qsTr("Describe the tone in your own words.")
                        Binding { target: personaField; property: "text"; value: root.persona; when: !personaField.inputField.activeFocus }
                        inputField.onEditingFinished: if (text !== root.persona) root._patch({ persona: text })
                    }
                }

                // ------------------------------------------------ accessibility
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    SectionHeader {
                        Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                        title: qsTr("Accessibility")
                    }
                    Banner {
                        visible: root.a11y.screenReader === true
                        Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.sm
                        severity: "info"
                        text: qsTr("A screen reader is running. Nimbus will announce state changes while you work.")
                    }
                    PrefRow {
                        Layout.fillWidth: true
                        title: qsTr("Spoken updates")
                        description: qsTr("What a screen reader hears while Nimbus works.")
                        Select {
                            id: announceSel
                            implicitWidth: 220
                            label: qsTr("Spoken updates")
                            model: [ { value: "all", label: qsTr("Every change") }, { value: "important", label: qsTr("Important only") }, { value: "off", label: qsTr("Nothing") } ]
                            currentIndex: { var v = root.a11y.announce; return v === "important" ? 1 : v === "off" ? 2 : 0 }
                            onActivated: function (i) { root._patchA11y({ announce: model[i].value }) }
                        }
                    }
                    PrefRow {
                        Layout.fillWidth: true
                        title: qsTr("Sound cues")
                        description: qsTr("A short tone when Nimbus starts and stops listening, and when a task ends.")
                        onActivated: tCue.toggle()
                        Toggle { id: tCue; implicitWidth: 40; Binding on checked { value: root.a11y.soundCues === true }
                            Accessible.name: qsTr("Sound cues"); onToggled: root._patchA11y({ soundCues: checked }) }
                    }
                    PrefRow {
                        Layout.fillWidth: true
                        title: qsTr("Captions for speech")
                        description: qsTr("Keep what Nimbus says on screen as text, even after it finishes speaking.")
                        onActivated: tCap.toggle()
                        Toggle { id: tCap; implicitWidth: 40; Binding on checked { value: root.a11y.captions === true }
                            Accessible.name: qsTr("Captions for speech"); onToggled: root._patchA11y({ captions: checked }) }
                    }
                    PrefRow {
                        Layout.fillWidth: true; divider: false
                        title: qsTr("Keyboard hints")
                        description: qsTr("Show shortcut keys next to buttons and in the footer.")
                        onActivated: tKeys.toggle()
                        Toggle { id: tKeys; implicitWidth: 40; Binding on checked { value: root.a11y.keyHints === true }
                            Accessible.name: qsTr("Keyboard hints"); onToggled: root._patchA11y({ keyHints: checked }) }
                    }
                }
            }
        }

        // preview rail on wide layouts: stays put while the form scrolls
        PreviewPanel {
            id: side
            visible: root.wide
            // sits beside the form, not at the far edge of a wide window
            x: Math.min(parent.width - width - Theme.sp.xxxl, Theme.sp.xxxl * 3 + 720)
            anchors { top: parent.top; topMargin: Theme.sp.xxxl }
            width: root.previewW
            name: root.name; avatar: root.avatar; persona: root.persona
        }
    }

    Loader {
        active: root._toast !== ""
        anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: Theme.sp.xl }
        sourceComponent: Toast {
            text: root._toast
            icon: "check_circle"
            actionText: root._undo ? qsTr("Undo") : ""
            onAction: { root._patch(root._undo); root._undo = null; root._toast = "" }
            onDismissed: root._toast = ""
        }
    }
}
