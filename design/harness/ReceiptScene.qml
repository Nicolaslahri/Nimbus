import QtQuick
import QtQuick.Layouts
import "file:///mnt/DriveD/Projects/Nimbus-wt/feedback-ui/shell"

ColumnLayout {
    id: sc
    property var host
    property real t: Date.now()
    spacing: 10
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t
        exit: ({outcome: "done", verified: true, ms: 3200})
        change: ({summary: "Moved 3 files to Archive", items: [{label: "invoice-march.pdf"}, {label: "invoice-april.pdf"}, {label: "scan_0042.png"}],
                  undo_id: "u41", undo_until: sc.t + 15 * 60000 - 200}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t; expanded: true
        exit: ({outcome: "done", verified: true, ms: 12400})
        change: ({summary: "Renamed 7 clips in Reel_v4", items: [{label: "A001.mov to Reel_v4_01.mov"}, {label: "A002.mov to Reel_v4_02.mov"}, {label: "A003.mov to Reel_v4_03.mov"}, {label: "A004.mov to Reel_v4_04.mov"}],
                  undo_id: "u42", undo_until: sc.t + 42000}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t
        exit: ({outcome: "done", verified: false}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t
        exit: ({outcome: "queued"}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t
        exit: ({outcome: "done", verified: null, dry: true})
        change: ({summary: "Would move 3 files to Archive", dry: true, items: [{label: "invoice-march.pdf"}]}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t
        exit: ({outcome: "done", verified: true, ms: 900})
        undoResult: ({undo_id: "u43", ok: true})
        change: ({summary: "Archived 2 emails", undo_id: "u43", undo_until: sc.t + 600000}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t
        exit: ({outcome: "done", verified: true})
        undoResult: ({undo_id: "u44", ok: false, plain: "Archive was emptied, so Nimbus could not put the files back."})
        change: ({summary: "Deleted 4 files", undo_id: "u44", undo_until: sc.t + 600000}) }
    ChangeReceipt { ui: sc.host; tick: false; nowMs: sc.t; standalone: false
        exit: ({outcome: "done", verified: true, ms: 3200})
        change: ({summary: "Moved 3 files to Archive", undo_id: "u45", undo_until: sc.t + 15 * 60000 - 200}) }
}
