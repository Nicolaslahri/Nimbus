import QtQuick
import QtQuick.Layouts
import "c"
import "SettingsWindow"
import "settings_groups"

// Settings app shell, bloom look: fills a real window (min 640x480). Left rail: the orb (it changes with the section),
// search, and the six groups (settings_groups/GroupNav, one open at a time, a strand and a bead down to the chosen
// section). Right: a big light title, one line of what the page holds, then the real page. One dark glass sheet; on
// Hyprland the window corners come from the compositor, the outline here only draws the border.
//
//   In:   sections [{id,label,icon,badge?,badgeTone?,source?}], current, query,
//         searchIndex [{section,key,label,keywords?,hint?}], indexLoading, indexError,
//         appVersion, showClose
//   Out:  navigate(section)               user picked a section (host updates `current`)
//         close()                         Esc with an empty search, or the close button
//         settingOpened(section, key)     a search result was chosen (key "" = a section)
//         searchRetry()                   user asked to retry a failed index
//   Calls: focusSearch(), focusNav(), openSection(id, key)   deep links: ui.openSettings("hotkeys")
//   Keys: Ctrl+F search, Up/Down + Enter pick a result, PageUp/PageDown previous/next section,
//         Ctrl+Comma is handled by the host (it opens/focuses this window), Esc clears search then closes.
//   A11y: GroupNav is a tab list, content pane is a labelled Pane per section, the search results are a
//         list with "n of m", section and result counts go through Announcer (polite, debounced).
//   Page contract: see SettingsWindow/SettingsPage.qml (sectionId, query, focusSetting(key)).
FocusScope {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    property var sections: fx.sections !== undefined ? fx.sections : defaultSections
    property string current: fx.current !== undefined ? fx.current : (sections.length ? sections[0].id : "")
    property alias query: search.text
    property var searchIndex: fx.searchIndex !== undefined ? fx.searchIndex : []
    property bool indexLoading: fx.indexLoading === true
    property string indexError: fx.indexError !== undefined ? fx.indexError : ""
    property string appVersion: fx.appVersion !== undefined ? fx.appVersion : ""
    property var attach: null               // function(sectionId, pageItem): the host binds live data and connects page signals
    property bool showClose: fx.showClose !== undefined ? fx.showClose : true
    readonly property int minimumWidth: 640
    readonly property int minimumHeight: 480

    signal navigate(string section)
    signal close()
    signal settingOpened(string section, string key)
    signal searchRetry()

    implicitWidth: fx.width !== undefined ? fx.width : 880
    implicitHeight: fx.height !== undefined ? fx.height : 640

    // what is shown; follows `current`, also changed by the user without breaking a host binding
    property string shown: current
    onCurrentChanged: shown = current
    // the orb's scenes that play once settle back to "ready" after their length
    property bool sceneSettled: false
    onShownChanged: { sceneSettled = false; var t = grouping.once[grouping.sceneFor(shown)]; if (t) settle.interval = 1000 * t; if (t) settle.restart(); else settle.stop() }
    Timer { id: settle; onTriggered: root.sceneSettled = true }
    readonly property bool searching: search.text.trim() !== ""
    readonly property int shownIndex: indexOf(shown)
    readonly property string groupName: { var gi = grouping.groupIndexOf(shown); return gi >= 0 ? grouping.groups[gi].g : "" }
    readonly property string shownLabel: shownIndex >= 0 ? sections[shownIndex].label : ""
    readonly property int navW: Math.min(280, Math.round(210 * Math.max(1, Type.scale)))

    readonly property var defaultSections: [
        {id: "general", label: qsTr("General"), icon: "tune"},
        {id: "setup", label: qsTr("Setup"), icon: "checklist", source: "SetupPage.qml"},
        {id: "models", label: qsTr("Models and keys"), icon: "key"},
        {id: "voice", label: qsTr("Voice"), icon: "volume_up"},
        {id: "audio", label: qsTr("Audio"), icon: "mic"},
        {id: "hotkeys", label: qsTr("Hotkeys"), icon: "keyboard"},
        {id: "integrations", label: qsTr("Integrations"), icon: "extension"},
        {id: "discover", label: qsTr("Discover"), icon: "explore", source: "DiscoverPage.qml"},
        {id: "learned", label: qsTr("Learned"), icon: "psychology"},
        {id: "widgets", label: qsTr("Widgets"), icon: "widgets"},
        {id: "profiles", label: qsTr("Profiles"), icon: "person"},
        {id: "appearance", label: qsTr("Appearance"), icon: "palette"},
        {id: "privacy", label: qsTr("Privacy"), icon: "shield"},
        {id: "history", label: qsTr("History"), icon: "history"},
        {id: "usage", label: qsTr("Usage"), icon: "monitoring"},
        {id: "system", label: qsTr("System"), icon: "memory"}
    ]

    function indexOf(id) { for (var i = 0; i < sections.length; i++) if (sections[i].id === id) return i; return -1 }
    function go(delta) {
        if (!sections.length) return
        var i = Math.max(0, Math.min(sections.length - 1, (shownIndex < 0 ? 0 : shownIndex) + delta))
        if (sections[i].id !== shown) { shown = sections[i].id; navigate(shown); ann.announce(qsTr("%1 settings").arg(shownLabel)) }
    }
    function focusSearch() { search.inputField.forceActiveFocus(); search.inputField.selectAll() }
    function focusNav() { nav.forceActiveFocus() }
    // Deep link: show a section and optionally focus one setting inside it.
    function openSection(id, key) {
        if (indexOf(id) < 0) return
        search.text = ""
        shown = id
        var page = pageFor(id)
        if (page) page.wanted = true
        if (key && page) page.focusSetting(key); else nav.forceActiveFocus()
    }
    function pageFor(id) { for (var i = 0; i < pages.count; i++) { var p = pages.itemAt(i); if (p && p.sectionId === id) return p } return null }

    // matches every word of the query against label, keywords and section name; label-prefix first
    readonly property var results: {
        var words = search.text.toLowerCase().split(/\s+/).filter(function (w) { return w.length > 0 })
        if (!words.length) return []
        var pool = [], i, s
        for (i = 0; i < sections.length; i++) {
            s = sections[i]
            pool.push({section: s.id, key: "", label: s.label, keywords: "", sectionLabel: s.label, icon: s.icon, hint: qsTr("Section")})
        }
        for (i = 0; i < searchIndex.length; i++) {
            var e = searchIndex[i], si = indexOf(e.section)
            if (si < 0) continue
            pool.push({section: e.section, key: e.key || "", label: e.label, keywords: e.keywords || "", sectionLabel: sections[si].label, icon: sections[si].icon, hint: e.hint || ""})
        }
        var scored = []
        for (i = 0; i < pool.length; i++) {
            var r = pool[i], lab = r.label.toLowerCase(), hay = lab + " " + r.keywords.toLowerCase() + " " + r.sectionLabel.toLowerCase(), ok = true
            for (var w = 0; w < words.length; w++) if (hay.indexOf(words[w]) < 0) { ok = false; break }
            if (!ok) continue
            var score = lab.indexOf(words[0]) === 0 ? 0 : lab.indexOf(words[0]) > 0 ? 1 : 2
            if (r.key === "") score -= 0.5
            scored.push({r: r, score: score, order: i})
        }
        scored.sort(function (a, b) { return a.score - b.score || a.order - b.order })
        return scored.map(function (x) { return x.r })
    }
    onResultsChanged: {
        if (!searching) return
        ann.announce(results.length === 0 ? qsTr("No settings match") : (results.length === 1 ? qsTr("1 setting found") : qsTr("%1 settings found").arg(results.length)))
    }
    function choose(r) {
        if (!r) return
        openSection(r.section, r.key)
        navigate(r.section)
        settingOpened(r.section, r.key)
        ann.announce(qsTr("%1, %2").arg(r.label).arg(r.sectionLabel))
    }

    Component.onCompleted: { if (fx.query !== undefined) search.text = fx.query; nav.forceActiveFocus() }

    SettingsGroups { id: grouping; sections: root.sections }
    Announcer { id: ann }
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Nimbus settings")

    Keys.onEscapePressed: function (e) { if (searching) { search.text = ""; focusSearch() } else close(); e.accepted = true }
    Keys.onPressed: function (e) {
        if (searching) return
        if (e.key === Qt.Key_PageDown) { go(1); e.accepted = true }
        else if (e.key === Qt.Key_PageUp) { go(-1); e.accepted = true }
    }
    // SideNav steps by 5 on Page keys; here they must step by one section, so claim them while the nav has focus.
    Shortcut { sequence: "PgDown"; enabled: nav.activeFocus; onActivated: root.go(1) }
    Shortcut { sequence: "PgUp"; enabled: nav.activeFocus; onActivated: root.go(-1) }
    Shortcut { sequence: "Ctrl+F"; onActivated: root.focusSearch() }
    Shortcut { sequence: "Ctrl+PgDown"; onActivated: root.go(1) }
    Shortcut { sequence: "Ctrl+PgUp"; onActivated: root.go(-1) }

    // ---- the sheet: one dark glass pane (bloom look)
    Rectangle {
        anchors.fill: parent
        color: Theme.sheet
        radius: Theme.r.xl
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.sheetEdge
    }
    MouseArea { anchors.fill: parent; z: -1 }       // the sheet swallows clicks meant for what is under it

    // ---- the rail: orb that follows the section, search, six groups with a strand and a bead
    ColumnLayout {
        id: navPane
        anchors { left: parent.left; top: parent.top; bottom: parent.bottom; leftMargin: 20; topMargin: 22; bottomMargin: 14 }
        width: root.navW + 8
        spacing: 12
        RailHead {
            id: railHead
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
            scene: grouping.once[grouping.sceneFor(root.shown)] && root.sceneSettled ? "ready" : grouping.sceneFor(root.shown)
            name: root.groupName
        }
        TextField {
            id: search
            Layout.fillWidth: true
            Layout.leftMargin: 4; Layout.rightMargin: 4
            placeholder: qsTr("Search settings")
            Accessible.name: qsTr("Search settings")
            Accessible.description: qsTr("Type to filter every setting. Down arrow moves to the results.")
            Component.onCompleted: {
                inputField.Keys.pressed.connect(function (e) {
                    if (e.key === Qt.Key_Down) {
                        if (root.searching) results.activeIndex = Math.min(results.activeIndex + 1, root.results.length - 1)
                        else nav.forceActiveFocus()
                        e.accepted = true
                    } else if (e.key === Qt.Key_Up && root.searching) { results.activeIndex = Math.max(0, results.activeIndex - 1); e.accepted = true }
                    else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && root.searching) { root.choose(root.results[results.activeIndex]); e.accepted = true }
                    else if (e.key === Qt.Key_Escape && root.searching) { search.text = ""; e.accepted = true }
                })
            }
            onTextChanged: results.activeIndex = 0
        }
        Flickable {
            id: navFlick
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 120
            contentWidth: width
            contentHeight: nav.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height
            function reveal() {
                var y0 = nav.y + 4 + nav.beadTarget - nav.rowH, y1 = y0 + nav.rowH * 2
                if (y0 < contentY) contentY = Math.max(0, y0)
                else if (y1 > contentY + height) contentY = Math.min(Math.max(0, contentHeight - height), y1 - height)
            }
            Connections { target: nav; function onBeadTargetChanged() { navFlick.reveal() } }
            onHeightChanged: reveal()
            Component.onCompleted: reveal()
            GroupNav {
                id: nav
                width: navFlick.width
                groups: grouping.groups
                tint: railHead.tintText
                navWidth: root.navW
                focus: true
                onNavigate: function (id) { root.shown = id; root.navigate(id); ann.announce(qsTr("%1 settings").arg(root.shownLabel)); if (root.searching) search.text = "" }
            }
        }
        Binding { target: nav; property: "current"; value: root.shown }
        Label {
            visible: root.appVersion !== ""
            Layout.leftMargin: 14
            text: qsTr("Nimbus %1").arg(root.appVersion)
            role: "caption"; faint: true
            wrapMode: Text.NoWrap; elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }
    Rectangle { x: navPane.x + navPane.width + 10; y: 30; width: 1; height: parent.height - 60; color: Theme.hc ? Theme.text : Theme.sheetEdge }

    // ---- the page: big light title, one line of what it holds, then the real page
    Item {
        id: content
        anchors { left: navPane.right; right: parent.right; top: parent.top; bottom: parent.bottom; leftMargin: 22; rightMargin: 16; topMargin: 10; bottomMargin: 14 }
        clip: true
        Accessible.role: Accessible.Pane
        Accessible.name: root.searching ? qsTr("Search results") : qsTr("%1 settings").arg(root.shownLabel)

        Item {
            id: head
            anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: Theme.pagePad; rightMargin: 4 }
            height: headTitle.implicitHeight + (headBlurb.visible ? headBlurb.implicitHeight : 0) + 36
            Text {
                id: headTitle
                anchors { left: parent.left; right: closeBtn.left; top: parent.top; topMargin: 18 }
                text: root.searching ? qsTr("Search") : root.shownLabel
                color: Theme.text
                font: Qt.font({ families: Type.families, pixelSize: Math.round(34 * Type.scale), weight: Font.ExtraLight, letterSpacing: -0.5 })
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
                Accessible.name: text
            }
            Label {
                id: headBlurb
                anchors { left: parent.left; right: closeBtn.left; top: headTitle.bottom; topMargin: 2; rightMargin: 12 }
                visible: !root.searching && text !== ""
                text: grouping.blurbFor(root.shown)
                role: "bodyLg"; dim: true
                wrapMode: Text.NoWrap; elide: Text.ElideRight
            }
            IconButton {
                id: closeBtn
                visible: root.showClose
                anchors { right: parent.right; top: parent.top; topMargin: 14 }
                iconName: "close"; tip: qsTr("Close settings")
                onClicked: root.close()
            }
        }

        Item {
            id: host
            anchors { left: parent.left; right: parent.right; top: head.bottom; bottom: parent.bottom }

            Repeater {
                id: pages
                model: root.sections
                delegate: SettingsPage {
                    id: pg
                    required property var modelData
                    anchors.fill: parent
                    sectionId: modelData.id
                    title: modelData.label
                    source: modelData.source !== undefined && modelData.source !== "" ? Qt.resolvedUrl(modelData.source) : ""
                    visible: root.shown === modelData.id && !root.searching
                    query: ""
                    attach: root.attach
                    Component.onCompleted: if (root.shown === modelData.id) wanted = true
                    Connections { target: root; function onShownChanged() { if (root.shown === pg.sectionId) pg.wanted = true } }
                    onRetry: reload()
                }
            }

            EmptyState {
                visible: root.sections.length === 0
                anchors.centerIn: parent
                width: Math.min(360, parent.width - 2 * Theme.pagePad)
                icon: "tune"
                title: qsTr("No settings to show")
                help: qsTr("Nimbus has not reported any settings sections yet.")
            }

            SearchResults {
                id: results
                anchors.fill: parent
                visible: root.searching
                results: root.results
                query: root.query
                loading: root.indexLoading
                error: root.indexError
                onChosen: function (r) { root.choose(r) }
                onCleared: { search.text = ""; root.focusSearch() }
                onRetry: root.searchRetry()
            }
        }
    }
}
