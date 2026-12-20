import QtQuick
import QtQuick.Layouts
import QtTest
import "../../../shell"

// Behaviour of the three phone components against a mock `ui` root: what they show, what they send the daemon.
TestCase {
    id: tc
    name: "PhoneUi"
    when: windowShown
    width: 700; height: 900
    visible: true

    MockUi { id: ui }
    Item {
        id: stage
        width: 700; height: 900
        PhonePairCard { id: pair; ui: ui; width: 640; visible: ui.phonePair !== null }
        PhoneDevices { id: devices; ui: ui; width: 640; visible: ui.phoneDevices !== null && ui.showPhone }
        PhoneIndicator { id: banner; ui: ui; visible: ui.phoneIndicator !== null }
    }

    function init() {
        ui.phonePair = null; ui.phoneDevices = null; ui.phoneIndicator = null; ui.showPhone = false
        ui.sent = []; ui.dismissed = 0; ui.closed = 0
    }
    function sentWhat(what) { return ui.sent.filter(c => c.what === what) }
    function qrRows(n) {
        const rows = []
        for (let y = 0; y < n; y++) { let r = ""; for (let x = 0; x < n; x++) r += ((x + y) % 3 === 0 || (x < 7 && y < 7)) ? "1" : "0"; rows.push(r) }
        return rows
    }
    function waiting(extra) {
        return Object.assign({ id: "p1", state: "waiting", url: "https://pc.example.ts.net/p", qr: qrRows(25), server_fp: "a1b2c3d4e5f60718",
                               expires_in_s: 300, total_s: 300, recv: Date.now() }, extra || {})
    }
    function request(extra) {
        return Object.assign({ id: "p1", state: "request", device: { name: "Pixel 8", platform: "Android", fingerprint: "9f3ac71e04d2b685" },
                               expires_in_s: 120, total_s: 300, recv: Date.now() }, extra || {})
    }
    function all(root, name) {
        const out = []
        const walk = it => {
            if (!it) return
            if (it.objectName === name && out.indexOf(it) < 0) out.push(it)
            const kids = it.children || []
            for (let i = 0; i < kids.length; i++) walk(kids[i])
            if (it.contentItem && it.contentItem !== it) walk(it.contentItem)
        }
        walk(root)
        return out
    }
    function settle() { wait(40); waitForRendering(stage) }   // layouts polish on the next frame; clicks need final positions
    function click(name) {
        settle()
        const b = findChild(stage, name)
        verify(b !== null, name + " exists")
        verify(b.visible, name + " visible")
        mouseClick(b)
    }

    // ---------------------------------------------------------------- pairing card
    function test_helpers() {
        compare(pair.groups("a1b2c3d4e5f60718"), "A1B2 C3D4 E5F6 0718")
        compare(pair.groups("a1:b2-c3"), "A1B2 C3")
        compare(pair.clockText(300), "5:00")
        compare(pair.clockText(61.2), "1:02")
        compare(pair.clockText(9), "0:09")
        compare(pair.normalizeQr(["10", "01"]).length, 2)
        compare(pair.normalizeQr([[1, 0], [0, 1]])[1][1], true)
        compare(pair.normalizeQr(["101", "010"]).length, 0)      // not square: not a code
        compare(pair.normalizeQr(null).length, 0)
    }

    function test_waiting_shows_qr_address_and_key() {
        ui.phonePair = waiting()
        compare(pair.phase, "waiting")
        verify(pair.hasQr)
        compare(findChild(stage, "urlText").text, "https://pc.example.ts.net/p")
        compare(findChild(stage, "serverFp").text, "A1B2 C3D4 E5F6 0718")
        verify(findChild(stage, "cancelButton").visible)
        verify(!findChild(stage, "approveButton").visible)
        // the canvas really painted dark modules on the light tile
        wait(200)
        waitForRendering(stage)
        const tile = findChild(stage, "qrTile")
        const img = grabImage(tile)
        let dark = 0, light = 0
        for (let y = 14; y < tile.height - 14; y += 3)
            for (let x = 14; x < tile.width - 14; x += 3) {
                const r = img.red(x, y)
                if (r < 60) dark++; else if (r > 200) light++
            }
        verify(dark > 40, "dark modules painted: " + dark)
        verify(light > 40, "light modules painted: " + light)
    }

    function test_waiting_without_qr_says_so() {
        ui.phonePair = waiting({ qr: [] })
        verify(!pair.hasQr)
        compare(findChild(stage, "urlText").text, "https://pc.example.ts.net/p")
    }

    function test_cancel_sends_cancel_and_closes() {
        ui.phonePair = waiting()
        click("cancelButton")
        compare(sentWhat("pair_cancel").length, 1)
        compare(sentWhat("pair_cancel")[0].id, "p1")
        compare(ui.dismissed, 1)
        compare(sentWhat("pair_decision").length, 0)
    }

    function test_escape_cancels_waiting_and_denies_request() {
        ui.phonePair = waiting()
        pair.forceActiveFocus()
        keyClick(Qt.Key_Escape)
        compare(sentWhat("pair_cancel").length, 1)
        ui.phonePair = request()
        pair.forceActiveFocus()
        keyClick(Qt.Key_Escape)
        const d = sentWhat("pair_decision")
        compare(d.length, 1)
        compare(d[0].approve, false)
    }

    function test_request_shows_device_and_fingerprint() {
        ui.phonePair = request()
        compare(pair.phase, "request")
        compare(findChild(stage, "deviceName").text, "Pixel 8")
        compare(findChild(stage, "deviceFp").text, "9F3A C71E 04D2 B685")
        verify(findChild(stage, "approveButton").visible)
        verify(findChild(stage, "denyButton").visible)
    }

    function test_approve_sends_true_once_and_only_on_click() {
        ui.phonePair = request()
        pair.forceActiveFocus()
        keyClick(Qt.Key_Return)                      // Return must never approve
        keyClick(Qt.Key_Enter)
        keyClick(Qt.Key_Space)
        compare(ui.sent.length, 0)
        click("approveButton")
        const d = sentWhat("pair_decision")
        compare(d.length, 1)
        compare(d[0].approve, true)
        compare(d[0].id, "p1")
    }

    function test_deny_sends_false_and_closes() {
        ui.phonePair = request()
        click("denyButton")
        const d = sentWhat("pair_decision")
        compare(d.length, 1)
        compare(d[0].approve, false)
        compare(ui.dismissed, 1)
    }

    function test_expiry_cancels_once_and_offers_retry() {
        ui.phonePair = waiting({ expires_in_s: 0 })
        compare(pair.phase, "expired")
        compare(sentWhat("pair_cancel").length, 1)
        wait(600)                                    // the clock keeps ticking: still one cancel
        compare(sentWhat("pair_cancel").length, 1)
        verify(findChild(stage, "retryButton").visible)
        click("retryButton")
        compare(sentWhat("pair_start").length, 1)
        compare(ui.dismissed, 1)
    }

    function test_expired_request_is_denied() {
        ui.phonePair = request({ expires_in_s: 0 })
        compare(pair.phase, "expired")
        const d = sentWhat("pair_decision")
        compare(d.length, 1)
        compare(d[0].approve, false)
    }

    function test_clock_turns_warm_in_the_last_minute() {
        ui.phonePair = waiting({ expires_in_s: 40 })
        compare(String(pair.clock), "#ffca89")
        ui.phonePair = waiting({ expires_in_s: 200 })
        compare(String(pair.clock), String(ui.cyan))
    }

    function test_server_says_approved() {
        ui.phonePair = Object.assign(request(), { state: "approved" })
        compare(pair.phase, "approved")
        verify(!findChild(stage, "approveButton").visible)
        verify(findChild(stage, "doneButton").visible)
        click("doneButton")
        compare(ui.dismissed, 1)
        compare(ui.sent.length, 0)
    }

    // ---------------------------------------------------------------- devices card
    function devicesData(extra) {
        return Object.assign({ enabled: true, allow_lan: false, push: false, screen_view: false, max_devices: 3, listening: "127.0.0.1:8443",
            devices: [{ id: "a", name: "Pixel 8", platform: "Android", last_seen: Date.now() / 1000 - 5, online: true },
                      { id: "b", name: "iPad", platform: "iOS", last_seen: Date.now() / 1000 - 7200, online: false }] }, extra || {})
    }
    function open(extra) { ui.phoneDevices = devicesData(extra); ui.showPhone = true }
    function toggleOf(name) { return findChild(stage, name) }
    function pressToggle(pref) {
        settle()
        const p = findChild(stage, pref)
        mouseClick(p, p.width - 20, p.height / 2)
    }

    function test_ago() {
        const n = 1000000 * 1000
        compare(devices.ago(0, n), "Never connected")
        compare(devices.ago(1000000 - 10, n), "Just now")
        compare(devices.ago(1000000 - 600, n), "10 min ago")
        compare(devices.ago(1000000 - 3600, n), "1 hour ago")
        compare(devices.ago(1000000 - 3 * 3600, n), "3 hours ago")
        compare(devices.ago(1000000 - 3 * 86400, n), "3 days ago")
        const now = Date.now()
        compare(devices.ago(now - 600000, now), "10 min ago")             // milliseconds work too
    }

    function test_devices_list_and_refresh() {
        open()
        compare(sentWhat("refresh").length, 1)
        compare(all(stage, "deviceRow").length, 2)
        compare(findChild(stage, "countText").text, "2 of 3")
        compare(findChild(stage, "statusLine").text, "Listening on 127.0.0.1:8443")
        const seen = all(stage, "lastSeen").map(t => t.text)
        verify(seen[0].indexOf("Connected now") >= 0, seen[0])
        verify(seen[1].indexOf("Last seen 2 hours ago") >= 0, seen[1])
    }

    function test_off_by_default_state_disables_the_rest() {
        open({ enabled: false, devices: [] })
        compare(findChild(stage, "statusLine").text, "Off. Nothing is listening.")
        verify(!findChild(stage, "pairButton").enabled)
        verify(findChild(stage, "emptyText").visible)
        compare(findChild(stage, "prefLan").allowed, false)
        compare(findChild(stage, "prefPush").allowed, false)
        compare(findChild(stage, "prefScreen").allowed, false)
        verify(findChild(stage, "prefEnabled").allowed)
    }

    function test_enable_switch_sends_setting() {
        open({ enabled: false, devices: [] })
        pressToggle("prefEnabled")
        const s = sentWhat("setting")
        compare(s.length, 1)
        compare(s[0].key, "enabled")
        compare(s[0].value, true)
        compare(findChild(stage, "prefEnabled").active, true)     // shown at once
        ui.phoneDevices = devicesData({ enabled: false, devices: [] })   // the daemon refused: it snaps back
        compare(findChild(stage, "prefEnabled").active, false)
    }

    function test_push_and_screen_switches() {
        open()
        pressToggle("prefPush")
        pressToggle("prefScreen")
        const s = sentWhat("setting")
        compare(s.length, 2)
        compare(s[0].key, "push"); compare(s[0].value, true)
        compare(s[1].key, "screen_view"); compare(s[1].value, true)
    }

    function test_home_wifi_needs_a_second_yes() {
        open()
        pressToggle("prefLan")
        compare(sentWhat("setting").length, 0)                    // asked, not done
        verify(findChild(stage, "lanWarning").visible)
        click("lanKeepOff")
        compare(sentWhat("setting").length, 0)
        verify(!findChild(stage, "lanWarning").visible)
        pressToggle("prefLan")
        click("lanTurnOn")
        const s = sentWhat("setting")
        compare(s.length, 1)
        compare(s[0].key, "allow_lan"); compare(s[0].value, true)
    }

    function test_home_wifi_off_is_one_click() {
        open({ allow_lan: true })
        pressToggle("prefLan")
        const s = sentWhat("setting")
        compare(s.length, 1)
        compare(s[0].value, false)
    }

    function test_revoke_needs_two_clicks() {
        open()
        settle()
        const first = all(stage, "revokeButton")[0]
        mouseClick(first)
        compare(sentWhat("revoke").length, 0)
        compare(first.text, "Revoke?")
        mouseClick(first)
        const r = sentWhat("revoke")
        compare(r.length, 1)
        compare(r[0].id, "a")
    }

    function test_revoke_arming_times_out() {
        open()
        settle()
        const first = all(stage, "revokeButton")[0]
        mouseClick(first)
        compare(first.text, "Revoke?")
        tryCompare(first, "text", "Revoke", 4500)
    }

    function test_revoke_all_needs_two_clicks() {
        open()
        click("revokeAllButton")
        compare(sentWhat("revoke_all").length, 0)
        click("revokeAllButton")
        compare(sentWhat("revoke_all").length, 1)
    }

    function test_pair_button_and_limit() {
        open()
        click("pairButton")
        compare(sentWhat("pair_start").length, 1)
        ui.phoneDevices = devicesData({ max_devices: 2 })
        verify(!findChild(stage, "pairButton").enabled)
        compare(findChild(stage, "pairButton").text, "Phone limit reached")
    }

    function test_escape_closes_devices_card() {
        open()
        devices.forceActiveFocus()
        keyClick(Qt.Key_Escape)
        compare(ui.closed, 1)
    }

    // ---------------------------------------------------------------- screen banner
    function test_banner_names_the_phone_and_stops() {
        ui.phoneIndicator = { active: true, device: "Pixel 8", since_ms: Date.now() - 134000 }
        verify(banner.active)
        compare(findChild(stage, "whoText").text, "Pixel 8 can see your screen")
        wait(1100)
        verify(findChild(stage, "elapsedText").text.indexOf("2:") === 0, findChild(stage, "elapsedText").text)
        click("stopButton")
        compare(sentWhat("stop_screen").length, 1)
    }

    function test_banner_has_no_other_way_out() {
        ui.phoneIndicator = { active: true, device: "Pixel 8", since_ms: Date.now() }
        banner.forceActiveFocus()
        keyClick(Qt.Key_Escape)
        compare(ui.sent.length, 0)
        compare(ui.closed, 0)
        verify(banner.visible)
    }

    function test_banner_clock() {
        compare(banner.clockText(5), "0:05")
        compare(banner.clockText(754), "12:34")
        compare(banner.clockText(3725), "1:02:05")
    }

    function test_banner_unknown_device() {
        ui.phoneIndicator = { active: true, since_ms: Date.now() }
        compare(findChild(stage, "whoText").text, "A phone can see your screen")
    }
}
