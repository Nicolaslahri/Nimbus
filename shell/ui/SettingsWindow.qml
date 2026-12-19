import QtQuick
import QtQuick.Layouts
import "c"
import "SettingsWindow"

// Settings app shell: fills a real window (min 640x480). Navigation pane (search + SideNav) on the
// left, one rounded content pane on the right (Windows NavigationView layout; on Hyprland the
// window corners come from the compositor, the 16 px outline here only draws the border).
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
//   A11y: SideNav is a tab list, content pane is a labelled Pane per section, the search results are a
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
    readonly property bool searching: search.text.trim() !== ""
    readonly property int shownIndex: indexOf(shown)
    readonly property string shownLabel: shownIndex >= 0 ? sections[shownIndex].label : ""
    readonly property int navW: Math.min(260, Math.round(200 * Math.max(1, Type.scale)))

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
        {id: "look", label: qsTr("Look"), icon: "blur_circular", source: "LookPage.qml"},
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

    Rectangle {
        anchors.fill: parent
        color: Theme.bg
        radius: Theme.r.lg
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
    }

    // ---- navigation pane ----
    ColumnLayout {
        id: navPane
        anchors { left: parent.left; top: parent.top; bottom: parent.bottom; leftMargin: 8; topMargin: 16; bottomMargin: 12 }
        width: root.navW + 8
        spacing: 12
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
        SideNav {
            id: nav
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 120
            items: root.sections
            navWidth: root.navW
            focus: true
            onNavigate: function (id) { root.shown = id; root.navigate(id); ann.announce(qsTr("%1 settings").arg(root.shownLabel)); if (root.searching) search.text = "" }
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

    // ---- content pane ----
    Rectangle {
        id: content
        anchors { left: navPane.right; right: parent.right; top: parent.top; bottom: parent.bottom; leftMargin: 4; rightMargin: 8; topMargin: 8; bottomMargin: 8 }
        radius: Theme.r.md
        color: Theme.surface
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
        clip: true
        Accessible.role: Accessible.Pane
        Accessible.name: root.searching ? qsTr("Search results") : qsTr("%1 settings").arg(root.shownLabel)

        RowLayout {
            id: head
            anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: Theme.pagePad; rightMargin: 12; topMargin: 8 }
            height: Math.max(56, headTitle.implicitHeight + 24)
            spacing: 8
            Label {
                id: headTitle
                Layout.fillWidth: true
                text: root.searching ? qsTr("Search") : root.shownLabel
                role: "title"
                wrapMode: Text.NoWrap; elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            IconButton { visible: root.showClose; iconName: "close"; tip: qsTr("Close settings"); onClicked: root.close() }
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
