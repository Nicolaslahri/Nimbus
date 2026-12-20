import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"
import "AccountsPage"

// Settings > Accounts. The services Nimbus signs in to for you, one card each: messaging (Telegram, Discord, Slack,
// WhatsApp), mail and calendar, OBS, Spotify, plus the business details invoices use. Before this page these were set up
// in a terminal or by editing the config file.
// Instant apply: each button sends one request ({cmd:"accounts", op, service, ...}); the daemon answers with
// accounts_state, which the host keeps in `st`. Secrets are sent once, cleared here, and never come back.
// Out: accounts({op:"state"|"connect"|"test"|"disconnect"|"cancel"|"business_save", service?, account?, fields?, confirmed?}).
Item {
    id: root

    // ---- in ----
    property var st: ({ services: [], business: ({ name: "", gstin: "", address: "", phone: "", upi_id: "", bank: "", due_days: 15, saved: false }),
                        result: null, error: "" })
    property bool loading: false

    // ---- out ----
    signal accounts(var msg)

    property string openId: ""
    readonly property var services: (st && st.services) || []
    readonly property var result: (st && st.result) || null
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Accounts settings")

    readonly property var groups: [
        { id: "messaging", title: qsTr("Messaging"), text: qsTr("Nimbus reads chats for you. It sends a message only after you say yes.") },
        { id: "mail", title: qsTr("Mail and calendar"), text: "" },
        { id: "media", title: qsTr("Streaming and music"), text: "" }
    ]
    function inGroup(g) { return services.filter(s => s.group === g) }
    function resultFor(id) { return result && result.service === id ? result : null }

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        root.accounts({ op: "state" })
    }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            Banner {
                Layout.fillWidth: true
                severity: "info"
                title: qsTr("Sign-ins stay on this computer")
                text: qsTr("Tokens and passwords are saved privately here and are never shown again or sent to a model. Disconnect forgets them.")
            }
            Banner {
                visible: !!root.st.error
                objectName: "acct_error"
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Accounts problem")
                text: root.st.error || ""
            }

            Repeater {
                model: root.groups
                delegate: ColumnLayout {
                    id: grp
                    required property var modelData
                    readonly property var rows: root.inGroup(modelData.id)
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    visible: rows.length > 0
                    SectionHeader { Layout.fillWidth: true; title: grp.modelData.title; description: grp.modelData.text }
                    Repeater {
                        model: grp.rows
                        delegate: ServiceCard {
                            required property var modelData
                            Layout.fillWidth: true
                            svc: modelData
                            result: root.resultFor(modelData.id)
                            expanded: root.openId === modelData.id
                            onToggleExpanded: root.openId = root.openId === modelData.id ? "" : modelData.id
                            onSend: msg => root.accounts(msg)
                        }
                    }
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader { Layout.fillWidth: true; title: qsTr("Invoices and payments") }
                BusinessCard {
                    Layout.fillWidth: true
                    biz: root.st.business
                    result: root.resultFor("business")
                    expanded: root.openId === "business"
                    onToggleExpanded: root.openId = root.openId === "business" ? "" : "business"
                    onSave: fields => root.accounts({ op: "business_save", fields: fields })
                }
            }
        }
    }
}
