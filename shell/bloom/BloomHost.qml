// The adapter between the host (Quickshell on Linux, bar.py on Windows) and the bloom stage. API v1: frozen, additions only.
// Subclass it in each host (LinuxHost.qml, windows/WinBloomHost.qml). Every default is safe, so a host overrides only what it has.
// Geometry is in logical px, in stage coordinates (0,0 = top-left of the stage item).
import QtQuick

QtObject {
    // ---- geometry
    property real screenW: 1920
    property real screenH: 1080
    property rect workArea: Qt.rect(0, 0, screenW, screenH)   // usable region (Windows: the monitor work area; Linux: the whole screen)
    property real dpr: 1.0                                    // 1.3333 on the Linux display; 1.25 / 1.5 on Windows
    property point origin: Qt.point(0, 0)                     // the window's top-left on the desktop (logical px), for marks that arrive in desktop coordinates
    property point orbHome: Qt.point(-1, -1)                  // saved orb centre; (-1,-1) = the default spot (bottom centre, 96 px up)
    property point pointer: Qt.point(-1, -1)                  // global pointer in stage coordinates, (-1,-1) = unknown (the eyes wander)
    // ---- environment
    property string fontFamily: "sans-serif"                  // BloomFont.family
    property bool visible: true                               // false when hidden / locked / another session: the stage stops painting
    property bool screenLocked: false
    property bool gpuDraw: true                               // the beads and eyes are drawn by a shader; false (or no usable GPU) draws them with the 2D canvas
    property bool iconFont: false                             // Material Symbols Rounded is installed
    // ---- input mask: the stage fills these, the host turns them into a click-through mask
    property var hitItems: []                                 // [Item]: Linux (Region { item: })
    property string hitRects: "[]"                            // JSON [[x,y,w,h]|[x,y,w,h,"e"],...] in stage coordinates: Windows (bridge.setMask)
    // ---- keyboard
    property bool keyboardWanted: false                       // a text field or panel needs keys
    property bool keyboardExclusive: false                    // password / confirm: take the keys even if that steals focus
    // ---- host -> stage requests
    signal focusRequested()                                   // hotkey or tray: open the typing pill
    signal menuRequested()                                    // Ctrl+, / tray "Settings": open the orb menu
    signal screenChanged()                                    // geometry / dpr / work area changed: re-pick the pill side, clamp the orb
    // ---- stage -> host calls (override; the defaults do nothing)
    function orbMoved(cx, cy) {}                              // persist after a drag (logical px, stage coordinates)
    function openSettings(section) {}                         // section id as in SettingsWindow ("" = the last one)
    function intent(kind, data) {}                            // see the kinds below
    function copyText(text) {}                                // clipboard
    function openPath(path) {}                                // "Show in folder", "Open"
    function openUrl(url) {}
    function orbPx(settingSize) { return Math.round(settingSize * 184 / 112) }   // ui.orbSize (80..160) -> the orb's diameter
}
// intent(kind, data) kinds; the host maps each to the existing ui function:
//   "submit"   {text}                typed request                      -> ui.send(text)
//   "confirm"  {id, ok, always}      permission pill                    -> ui.answer(ok, always)
//   "review"   {id, do}              "cancel" | "now" | "wait"          -> ui.reviewAnswer(do)
//   "secret"   {id, value|cancel}    password / bank code
//   "elevate"  {id, do}              skip | copy | done
//   "card"     {kind, id, name, arg} any card action button            -> ui.cardAction(name, arg)
//   "stop"     {}   "pause" {}   "resume" {}   "step" {do: next|skip|stop}
//   "pick"     {id, index}           a choice / which repo / model
//   "menu"     {id}                  quick | model | jobs | cost | settings (settings also calls openSettings)
//   "dismiss"  {}                    Esc / click-away
//   "mute"     {on}                  microphone switch
