import QtQuick
import QtQuick.Layouts
import "../../shell"

Rectangle {
    id: root
    property string scene: "cards"
    color: "#0c0d16"
    width: 700; height: scene === "cards" || scene === "cards2" ? 1000 : scene === "preview" ? 420 : scene === "tray" ? 620 : 760
    property var actions: []
    MockUi { id: mock; objectName: "mock" }
    ListModel {
        id: steps
        ListElement { label: "Opening Files"; detail: "~/Documents/a-very-long-folder-name/with/many/segments"; st: "ok" }
        ListElement { label: "Searching for the report"; detail: ""; st: "running" }
    }
    readonly property var answer: ({type: "answer", q: "Why is the sky blue and what makes sunsets red, in one sentence?", text: "Air molecules scatter short blue wavelengths far more than red ones, so the sky looks blue by day; at sunset light travels through more air, the blue is scattered away and red is what is left."})
    readonly property var weather: ({type: "weather", place: "Bengaluru, Karnataka, India", temp: 24, cond: "Partly cloudy with light rain later", high: 29, low: 20, feels: 25, wind: 11, icon: "partly_cloudy_day",
        hours: [{t: "3 PM", icon: "cloud", temp: 26}, {t: "4 PM", icon: "rainy", temp: 24}, {t: "5 PM", icon: "rainy", temp: 23}]})
    readonly property var media: ({type: "media", title: "A really quite long track title that should elide nicely", artist: "Some Artist and Another Artist", playing: true, pos: 61, len: 214, t0: Date.now() / 1000})
    readonly property var notes: ({type: "notes", items: ["Buy milk", "Call the dentist about the Tuesday appointment that was moved twice already and now needs a long note", "Renew passport"]})
    readonly property var timer: ({type: "timer", id: "t1", label: "Pasta", ends: Date.now() / 1000 + 312, total: 600})
    readonly property var job: ({type: "job", id: "j1", state: "running", label: "interview-final-v3-with-a-long-name.mp4", detail: "Rendering with stabilisation", stage: "Render", stages: ["Analyse", "Render", "Export"], index: 1, percent: 42, speed: "2.1x", eta: "1:12 left"})
    readonly property var info: ({type: "info", icon: "info", title: "Screenshot folder", text: "Everything is saved under Pictures/Screenshots by date."})
    readonly property var system: ({type: "system", title: "System usage", rows: [{icon: "memory", label: "CPU", pct: 34, text: "5900X"}, {icon: "storage", label: "Memory", pct: 71, text: "22.7 of 32 GB"}]})

    ColumnLayout {
        visible: root.scene === "cards" || root.scene === "cards2"
        x: 30; y: 20; width: 640; spacing: 14
        Repeater {
            model: root.scene === "cards" ? [root.answer, root.weather, root.media, root.notes] : [root.timer, root.job, root.info, root.system]
            ResultCard {
                required property var modelData
                objectName: modelData.type + "Card"
                Layout.fillWidth: true; Layout.preferredHeight: implicitHeight; ui: mock; d: modelData
                onAction: (what, arg) => root.actions.push(what)
            }
        }
    }
    readonly property var preview: ({type: "job", id: "j2", state: "preview", label: "grade-preview.mp4", stage: "Preview", stages: ["Preview", "Render"], index: 0,
        count: 3, shot: 0, before: Qt.resolvedUrl("swatch.png"), thumb: Qt.resolvedUrl("swatch.png"), approve: "Grade copy", review: true})
    ColumnLayout {
        visible: root.scene === "preview"
        x: 30; y: 20; width: 640
        ResultCard { objectName: "previewCard"; Layout.fillWidth: true; Layout.preferredHeight: implicitHeight; ui: mock; d: root.preview }
    }
    ColumnLayout {
        visible: root.scene === "tray"
        x: 30; y: 20; width: 640; spacing: 12
        TaskTray { id: t1; ui: ui1; entries: steps }
        MockUi { id: ui1; busy: true }
        TaskTray { id: t2; ui: ui2; entries: steps }
        TaskTray { id: t3; objectName: "tray3"; ui: ui3; entries: steps }
        MockUi { id: ui2; errorText: "Could not reach the model server at 192.168.0.62:8090: connection refused after 3 retries." }
        MockUi { id: ui3; objectName: "mock3"; sayText: "Nimbus opened the file for you and then ran into a very long sentence that has to wrap across more than one line to prove wrapping works well enough." }
    }
    ColumnLayout {
        visible: root.scene === "bar"
        x: 30; y: 20; width: 640; spacing: 20
        CommandBar { ui: mock; Layout.fillWidth: true }
        CommandBar { ui: uiBusy; Layout.fillWidth: true }
        CommandBar { ui: uiRec; Layout.fillWidth: true }
        MockUi { id: uiBusy; busy: true; status: "Opening Files" }
        MockUi { id: uiRec; listening: true; partial: "open the folder with last week's invoices and" }
    }
}
