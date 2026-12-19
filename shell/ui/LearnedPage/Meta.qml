pragma Singleton
import QtQuick

// Labels, glyphs and tones for learned-item kinds and statuses. Pure data, no layout.
QtObject {
    readonly property var kinds: [
        { id: "fact",    label: qsTr("Fact"),    plural: qsTr("Facts"),    icon: "info",       hint: qsTr("Something true about you or your setup") },
        { id: "rule",    label: qsTr("Rule"),    plural: qsTr("Rules"),    icon: "shield",     hint: qsTr("How you want Nimbus to behave") },
        { id: "skill",   label: qsTr("Skill"),   plural: qsTr("Skills"),   icon: "bolt",       hint: qsTr("A way of doing a task in an app") },
        { id: "lesson",  label: qsTr("Lesson"),  plural: qsTr("Lessons"),  icon: "psychology", hint: qsTr("Something learned from a mistake") },
        { id: "concept", label: qsTr("Concept"), plural: qsTr("Concepts"), icon: "lightbulb",     hint: qsTr("What a word or name means to you") },
        { id: "note",    label: qsTr("Note"),    plural: qsTr("Notes"),    icon: "edit",       hint: qsTr("A loose note kept for later") }
    ]
    readonly property var statuses: [
        { id: "quarantine", label: qsTr("Quarantined"), icon: "block",    tone: "warning", hint: qsTr("Held back. Never used until you approve it.") },
        { id: "candidate",  label: qsTr("Candidate"),   icon: "hourglass_empty",      tone: "accent",  hint: qsTr("Waiting for your review.") },
        { id: "probation",  label: qsTr("On trial"),    icon: "schedule", tone: "neutral", hint: qsTr("Used carefully while Nimbus checks it holds up.") },
        { id: "active",     label: qsTr("Active"),      icon: "check",    tone: "success", hint: qsTr("Trusted and in use.") },
        { id: "suspect",    label: qsTr("Suspect"),     icon: "warning",  tone: "danger",  hint: qsTr("Contradicted by something newer. Needs a look.") }
    ]
    function _find(list, id) { for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i]; return null }
    function kind(id) { return _find(kinds, id) || { id: id, label: id, plural: id, icon: "info", hint: "" } }
    function status(id) { return _find(statuses, id) || { id: id, label: id, icon: "info", tone: "neutral", hint: "" } }
    function needsReview(s) { return s === "quarantine" || s === "candidate" || s === "suspect" }
    // trust and confidence arrive as 0..1 or 0..100
    function pct(v) { var n = Number(v); if (isNaN(n)) return 0; return Math.max(0, Math.min(100, Math.round(n <= 1 ? n * 100 : n))) }
}
