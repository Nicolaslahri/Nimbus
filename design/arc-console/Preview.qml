import QtQuick
import "../../shell/arc" as Arc

Rectangle {
    id: root
    width: 1440
    height: 900
    color: "#040812"
    focus: true
    property real elapsed: 0
    property bool recording: false
    property bool reduced: false
    property bool gridOn: true
    property bool glowOn: true
    property bool collapsed: false
    property bool compact: false
    property bool slim: false
    property real fold: 0
    property real shrink: 0
    property real hideCards: 0
    property int activeWidget: -1
    function minimize() {
        input.text = input.text || mini.text;
        mini.text = input.text;
        if (slim) {
            collapsed = true;
        } else
            slim = true;
        menu = 0;
        root.forceActiveFocus();
    }
    function restore() {
        input.text = mini.text;
        stage.shiftX = 0;
        stage.shiftY = 0;
        if (collapsed)
            collapsed = false;
        else
            slim = false;
    }
    function easeTo(current, goal, dt) {
        let k = goal ? 1 : 0;
        return reduced || Math.abs(current - k) < .001 ? k : current + (k - current) * (1 - Math.exp(-dt * 13));
    }
    property int menu: 0
    property int stateIndex: 0
    property int modelChoice: 0
    property int track: 0
    property bool playing: true
    property int song: 99
    property int total: 1500
    property int remaining: 1103
    property bool running: true
    property string response: ""
    property var scenes: ["thinking", "eq", "countdown", "lens", "doc-scan", "learn", "clone", "notebook", "complete", "ready"]
    property var captions: ["Ready", "Listening", "Focus", "System scan", "Scanning", "Learning", "Working", "Notes", "Complete", "Standby"]
    property var models: ["Sonnet 5.5", "GPT", "Local"]
    property var historyItems: ["Play After Dark", "Start a 25 minute focus timer", "Check system usage"]
    property color cyan: "#83e4fa"
    property color violet: "#bdaaff"
    readonly property string pose: activeWidget === 0 ? (playing ? "Music" : "Paused") : stateIndex === 2 && !running ? "Paused" : captions[stateIndex]
    property real zoom: Math.min(1.34, width / 910, height / 805)
    property int cpu: Math.round(loadAt(52 + Math.floor(elapsed * 2)))
    property real signalLevel: 0.54 + .28 * Math.sin(elapsed * 5) + .15 * Math.sin(elapsed * 12)
    function loadAt(u) {
        return 26 + 9 * Math.sin(u * .69) + 6 * Math.cos(u * 1.79) + Math.pow(Math.max(0, Math.cos(u * .27)), 12) * 29;
    }
    function duration(sec) {
        return ("0" + Math.floor(sec / 60)).slice(-2) + ":" + ("0" + sec % 60).slice(-2);
    }
    function scene(i, msg) {
        activeWidget = -1;
        stateIndex = i;
        response = msg || "";
        menu = 0;
        arc.seq++;
        root.forceActiveFocus();
    }
    function focusWidget(i) {
        scene([1, 2, 3][i], [playing ? "Playing " + ["After Dark", "Orbit", "Night Drive"][track] : "Playback paused", running ? duration(remaining) + " remaining" : "Timer paused", "CPU " + cpu + "%   /   RAM 64%"][i]);
        activeWidget = i;
    }
    function changeTrack(dir) {
        track = (track + dir + 3) % 3;
        song = 0;
        playing = true;
        focusWidget(0);
    }
    function action(i) {
        if (i === 0)
            scene(4, "Scanning document");
        if (i === 1)
            scene(7, "New note");
        if (i === 2)
            scene(5, "Learning shortcut");
        if (i === 3)
            scene(6, "Organizing files");
    }
    function run() {
        let txt = input.text.trim(), s = txt.toLowerCase();
        if (!s) {
            scene(stateIndex === 1 ? 0 : 1);
            return;
        }
        mini.text = "";
        historyItems = [txt].concat(historyItems.slice(0, 2));
        input.text = "";
        let m = s.match(/(\d+)\s*(min|sec|minute|second)/);
        if (m) {
            total = Math.min(5999, Math.max(1, Number(m[1]) * (m[2][0] === "m" ? 60 : 1)));
            remaining = total;
            running = true;
            focusWidget(1);
        } else if (/timer|focus/.test(s)) {
            running = !/stop|pause/.test(s);
            focusWidget(1);
        } else if (/next song|next track/.test(s))
            changeTrack(1);
        else if (/play|music|pause/.test(s)) {
            playing = !s.includes("pause");
            focusWidget(0);
        } else if (/cpu|ram|system/.test(s))
            focusWidget(2);
        else if (/scan|screen/.test(s))
            action(0);
        else if (/note/.test(s))
            action(1);
        else
            scene(0, txt);
    }
    function advance(dt) {
        let prev = Math.floor(elapsed);
        elapsed += dt;
        fold = easeTo(fold, slim, dt);
        shrink = easeTo(shrink, collapsed, dt);
        hideCards = easeTo(hideCards, compact, dt);
        if (Math.floor(elapsed) > prev) {
            if (playing) {
                song++;
                if (song > 257)
                    changeTrack(1);
            }
            if (running && remaining > 0) {
                remaining--;
                if (!remaining) {
                    running = false;
                    scene(8, "Focus session complete");
                }
            }
        }
        if (recording)
            arc.renderOnce();
    }
    function setMenu(i) {
        menu = menu === i ? 0 : i;
        root.forceActiveFocus();
    }
    property double tick: Date.now()
    Timer {
        interval: 33
        running: !root.recording
        repeat: true
        onTriggered: {
            let now = Date.now();
            root.advance(Math.min(.25, (now - root.tick) / 1000));
            root.tick = now;
        }
    }
    Keys.onEscapePressed: {
        if (menu)
            menu = 0;
        else if (collapsed)
            restore();
        else
            minimize();
    }
    Keys.onRightPressed: scene((stateIndex + 1) % scenes.length)
    Keys.onLeftPressed: scene((stateIndex + scenes.length - 1) % scenes.length)
    Keys.onSpacePressed: scene(stateIndex === 1 ? 0 : 1)
    Keys.onPressed: event => {
        if (event.key === Qt.Key_K && event.modifiers & Qt.ControlModifier) {
            collapsed = false;
            slim = false;
            input.forceActiveFocus();
            event.accepted = true;
        }
    }
    onCompactChanged: {
        stage.shiftX = 0;
        stage.shiftY = 0;
    }
    Atmosphere {
        anchors.fill: parent
    }
    MouseArea {
        anchors.fill: parent
        onClicked: {
            root.menu = 0;
            root.forceActiveFocus();
        }
    }
    Item {
        id: stage
        property real shiftX: 0
        property real shiftY: 0
        width: 824
        height: 700 - 228 * root.hideCards
        scale: root.zoom
        x: (root.width - width) / 2 + shiftX
        y: (root.height - height) / 2 + shiftY

        Item {
            id: panels
            anchors.fill: parent
            opacity: Math.max(0, 1 - root.fold * 1.6)
            enabled: !root.slim
            scale: 1 - root.fold * .14
            visible: opacity > 0
            Surface {
                id: main
                width: 824
                height: 472
                radius: 28
                gradient: Gradient {
                    GradientStop {
                        position: 0
                        color: "#fa111a2f"
                    }
                    GradientStop {
                        position: .47
                        color: "#f9070d1b"
                    }
                    GradientStop {
                        position: 1
                        color: "#fc0e1528"
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    onClicked: {
                        root.menu = 0;
                        root.forceActiveFocus();
                    }
                }
                Row {
                    x: 26
                    y: 21
                    spacing: 12
                    Glyph {
                        name: "n"
                        ink: root.cyan
                        width: 31
                        weight: 2.4
                    }
                    Text {
                        text: "NIMBUS"
                        font.pixelSize: 18
                        font.letterSpacing: 4.2
                        font.weight: Font.Bold
                        color: "#eff7ff"
                        anchors.verticalCenter: parent.verticalCenter
                    }
                }
                Row {
                    anchors.right: parent.right
                    anchors.rightMargin: 20
                    y: 18
                    spacing: 7
                    Row {
                        spacing: 8
                        anchors.verticalCenter: parent.verticalCenter
                        Rectangle {
                            width: 7
                            height: 7
                            radius: 4
                            color: root.cyan
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        Tag {
                            text: "ONLINE"
                            color: root.cyan
                            font.pixelSize: 11
                        }
                    }
                    Item {
                        width: 6
                        height: 1
                    }
                    Rectangle {
                        width: 1
                        height: 16
                        color: "#34415d"
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Key {
                        icon: "sliders"
                        hint: "Preferences"
                        ink: root.menu === 3 ? root.cyan : "#bcc9e3"
                        onTapped: root.setMenu(3)
                    }
                    Key {
                        icon: "minus"
                        hint: "Compact bar"
                        onTapped: root.minimize()
                    }
                }
                SignalField {
                    id: field
                    width: 800
                    height: 270
                    x: 12
                    y: 32
                    clock: root.reduced ? 0 : root.elapsed
                    tone: arc.accent
                    gridOn: root.gridOn
                    strength: root.stateIndex === 1 ? .8 + root.signalLevel : root.stateIndex === 2 ? .38 : .88
                }
                Row {
                    y: 294
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 13
                    Rectangle {
                        height: 1
                        width: 34
                        color: arc.accent
                        opacity: .43
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Tag {
                        text: root.pose.toUpperCase()
                        color: arc.accent
                        font.pixelSize: 13
                        font.letterSpacing: 3.2
                    }
                    Rectangle {
                        height: 1
                        width: 34
                        color: arc.accent
                        opacity: .43
                        anchors.verticalCenter: parent.verticalCenter
                    }
                }
                Rectangle {
                    id: bar
                    x: 23
                    y: 332
                    width: 778
                    height: 70
                    radius: 19
                    border.width: 1
                    border.color: input.activeFocus ? root.cyan : "#50617e"
                    color: input.activeFocus ? "#132437" : "#111d31"
                    Behavior on border.color {
                        ColorAnimation {
                            duration: 180
                        }
                    }
                    Key {
                        x: 12
                        anchors.verticalCenter: parent.verticalCenter
                        icon: "plus"
                        size: 21
                        hint: "Actions"
                        onTapped: root.setMenu(2)
                    }
                    Rectangle {
                        x: 55
                        width: 1
                        height: 23
                        color: "#394a63"
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    TextInput {
                        id: input
                        x: 75
                        width: 610
                        anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: 20
                        color: "#f2f6ff"
                        clip: true
                        selectByMouse: true
                        selectionColor: "#31577b"
                        onAccepted: root.run()
                        onActiveFocusChanged: if (activeFocus)
                            root.menu = 0
                        Keys.onEscapePressed: {
                            text = "";
                            root.forceActiveFocus();
                        }
                    }
                    Text {
                        x: 75
                        width: 610
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        visible: !input.text && !input.activeFocus
                        text: root.activeWidget === 2 ? "CPU " + root.cpu + "%   /   RAM 64%" : root.stateIndex === 2 && root.running ? root.duration(root.remaining) + " remaining" : root.response || (root.stateIndex === 1 ? "Listening…" : "Ask Nimbus anything…")
                        font.pixelSize: 20
                        color: root.response ? "#f2f7ff" : "#afbed6"
                    }
                    Key {
                        width: 48
                        height: 48
                        radius: 14
                        anchors.right: parent.right
                        anchors.rightMargin: 11
                        anchors.verticalCenter: parent.verticalCenter
                        icon: input.text ? "send" : "mic"
                        size: 24
                        ink: "#0b152a"
                        fill: root.stateIndex === 1 ? root.violet : root.cyan
                        hint: input.text ? "Run command" : "Toggle listening preview"
                        onTapped: root.run()
                    }
                }
                Row {
                    x: 19
                    y: 417
                    spacing: 7
                    Key {
                        icon: "star"
                        label: root.models[root.modelChoice]
                        ink: root.violet
                        arrow: true
                        onTapped: root.setMenu(1)
                    }
                    Rectangle {
                        height: 16
                        width: 1
                        color: "#34415d"
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Key {
                        icon: "bolt"
                        label: "Quick actions"
                        onTapped: root.setMenu(2)
                    }
                }
                Row {
                    anchors.right: parent.right
                    anchors.rightMargin: 21
                    y: 417
                    spacing: 9
                    Key {
                        icon: "history"
                        hint: "History"
                        onTapped: root.setMenu(4)
                    }
                    Key {
                        icon: "grid"
                        label: "Widgets"
                        ink: root.compact ? "#abb8d0" : root.cyan
                        onTapped: {
                            root.compact = !root.compact;
                            root.menu = 0;
                        }
                    }
                }
            }
            Row {
                y: 490 - 24 * root.hideCards
                spacing: 16
                opacity: 1 - root.hideCards
                enabled: !root.compact
                Repeater {
                    model: 3
                    Module {
                        required property int index
                        kind: index
                        app: root
                    }
                }
            }
        }
        Surface {
            anchors.centerIn: parent
            width: 648
            height: 112
            radius: 24
            opacity: Math.max(0, 2 * root.fold - 1) * (1 - root.shrink)
            visible: opacity > 0
            enabled: root.slim && !root.collapsed
            scale: .95 + .05 * root.fold
            TextInput {
                id: mini
                x: 86
                y: 20
                width: 357
                clip: true
                font.pixelSize: 18
                color: "#f2f7ff"
                selectByMouse: true
                onAccepted: {
                    input.text = text;
                    text = "";
                    root.run();
                }
                Keys.onEscapePressed: {
                    text = "";
                    root.forceActiveFocus();
                }
            }
            Text {
                x: 86
                y: 20
                width: 357
                elide: Text.ElideRight
                visible: !mini.text && !mini.activeFocus
                text: root.response || (root.stateIndex === 1 ? "Listening…" : "Ask Nimbus anything…")
                font.pixelSize: 18
                color: "#c0cfea"
            }
            Row {
                x: 456
                y: 16
                spacing: 3
                Repeater {
                    model: 21
                    Item {
                        required property int index
                        width: 2
                        height: 34
                        Rectangle {
                            anchors.centerIn: parent
                            width: 2
                            radius: 1
                            color: index < 10 ? root.cyan : root.violet
                            height: 3 + Math.sin(index * .15) * (11 + Math.sin((root.reduced ? 0 : root.elapsed) * 7 + index * .7) * 10)
                        }
                    }
                }
            }
            Key {
                x: 586
                y: 12
                width: 43
                height: 43
                radius: 14
                fill: root.cyan
                ink: "#0b152a"
                icon: mini.text ? "send" : "mic"
                size: 22
                hint: "Voice preview"
                onTapped: {
                    input.text = mini.text;
                    mini.text = "";
                    root.run();
                }
            }
            Rectangle {
                x: 20
                y: 64
                height: 1
                width: 608
                color: "#32415d"
            }
            Row {
                x: 14
                y: 71
                spacing: 5
                Key {
                    icon: "star"
                    ink: root.violet
                    label: root.models[root.modelChoice]
                    arrow: true
                    onTapped: root.setMenu(1)
                }
                Key {
                    icon: "bolt"
                    label: "Quick actions"
                    onTapped: root.setMenu(2)
                }
            }
            Row {
                anchors.right: parent.right
                anchors.rightMargin: 15
                y: 71
                spacing: 7
                Key {
                    icon: "grid"
                    ink: root.cyan
                    label: "Expand"
                    onTapped: root.restore()
                }
                Key {
                    icon: "minus"
                    hint: "Minimize to orb"
                    onTapped: root.minimize()
                }
            }
        }
        Arc.ArcView {
            id: arc
            objectName: "hero"
            x: stage.width / 2 - 280 * root.fold * (1 - root.shrink) - width / 2
            y: 167 + (stage.height / 2 - 167) * root.fold - 24 * root.fold * (1 - root.shrink) - height / 2
            width: orbD
            height: width
            orbD: 190 - 134 * root.fold + 112 * root.shrink
            hero: true
            shade: 0
            scene: root.collapsed ? "ready" : root.scenes[root.stateIndex]
            forceImage: root.recording
            animate: !root.recording
            fixedDt: root.recording ? 1 / 30 : 0
            extra: ({
                    cdLeft: root.remaining,
                    cdTotal: root.total,
                    stage: 1,
                    fraction: .63,
                    paused: !root.playing
                })
            reducedMotion: root.reduced
            glow: root.glowOn ? 1 : 0
            speakLevel: root.signalLevel
            micLevel: root.signalLevel
            hover: drag.containsMouse ? 1 : 0

            MouseArea {
                id: drag
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                property point start
                property bool moved: false
                onPressed: m => {
                    start = mapToItem(root, m.x, m.y);
                    moved = false;
                }
                onPositionChanged: m => {
                    if (!pressed)
                        return;
                    let p = mapToItem(root, m.x, m.y);
                    if (Math.abs(p.x - start.x) + Math.abs(p.y - start.y) < 4 && !moved)
                        return;
                    moved = true;
                    let dx = (root.width - (root.collapsed ? 180 : stage.width) * root.zoom) / 2, dy = (root.height - (root.collapsed ? 180 : stage.height) * root.zoom) / 2;
                    stage.shiftX = Math.max(-dx, Math.min(dx, stage.shiftX + p.x - start.x));
                    stage.shiftY = Math.max(-dy, Math.min(dy, stage.shiftY + p.y - start.y));
                    start = p;
                }
                onClicked: m => {
                    if (moved)
                        return;
                    if (m.button === Qt.RightButton) {
                        stage.shiftX = 0;
                        stage.shiftY = 0;
                    } else if (root.collapsed || root.slim)
                        root.restore();
                    else
                        root.scene((root.stateIndex + 1) % root.scenes.length);
                }
            }
        }
        Item {
            anchors.centerIn: arc
            visible: !root.slim && (root.stateIndex === 1 || root.stateIndex === 2)
            width: 120
            height: 80
            Rectangle {
                anchors.centerIn: parent
                width: 121
                height: 58
                radius: 28
                visible: root.stateIndex === 2
                color: "#091220"
                Tag {
                    anchors.centerIn: parent
                    text: root.duration(root.remaining)
                    color: "#e4fbff"
                    font.pixelSize: 26
                    font.letterSpacing: 0
                }
            }
            Row {
                anchors.centerIn: parent
                spacing: 4
                visible: root.stateIndex === 1
                Repeater {
                    model: 13
                    Item {
                        required property int index
                        width: 3
                        height: 54
                        Rectangle {
                            width: 3
                            radius: 1.5
                            anchors.centerIn: parent
                            color: index < 6 ? root.cyan : "#ece1ff"
                            height: 5 + Math.sin(index * .26) * (root.activeWidget === 0 && !root.playing ? 0 : 25 + Math.cos(index * 1.45 + (root.reduced ? 0 : root.elapsed) * 10) * 16)
                        }
                    }
                }
            }
        }
        Surface {
            id: popup
            property var options: root.menu === 1 ? root.models : root.menu === 2 ? ["Scan document", "New note", "Learn shortcut", "Organize files"] : root.menu === 3 ? ["Orb glow", "Signal grid", "Reduced motion"] : root.historyItems
            x: root.slim ? (root.menu === 1 ? 100 : 245) : root.menu === 1 ? 23 : root.menu === 2 ? 166 : stage.width - width - 23
            y: root.slim ? stage.height / 2 + 12 - height : root.menu === 3 ? 64 : 408 - height
            width: root.menu === 4 ? 340 : 244
            height: options.length * 43 + 22
            radius: 16
            visible: root.menu > 0 && !root.collapsed
            MouseArea {
                anchors.fill: parent
            }
            Column {
                x: 11
                y: 11
                Repeater {
                    model: popup.options
                    Rectangle {
                        required property int index
                        required property string modelData
                        width: popup.width - 22
                        height: 43
                        radius: 10
                        color: hot.containsMouse ? "#24314b" : "transparent"
                        Text {
                            x: 11
                            anchors.verticalCenter: parent.verticalCenter
                            color: "#ebf5ff"
                            text: modelData
                            width: parent.width - 52
                            elide: Text.ElideRight
                            font.pixelSize: 15
                        }
                        Glyph {
                            anchors.right: parent.right
                            anchors.rightMargin: 9
                            anchors.verticalCenter: parent.verticalCenter
                            width: 16
                            ink: root.cyan
                            name: root.menu === 1 ? (index === root.modelChoice ? "check" : "") : root.menu === 2 ? ["scan", "plus", "star", "grid"][index] : root.menu === 3 ? ([root.glowOn, root.gridOn, root.reduced][index] ? "check" : "") : "history"
                        }
                        MouseArea {
                            id: hot
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                if (root.menu === 3) {
                                    if (index === 0)
                                        root.glowOn = !root.glowOn;
                                    else if (index === 1)
                                        root.gridOn = !root.gridOn;
                                    else
                                        root.reduced = !root.reduced;
                                    return;
                                }
                                if (root.menu === 1)
                                    root.modelChoice = index;
                                else if (root.menu === 2)
                                    root.action(index);
                                else if (root.menu === 4) {
                                    input.text = modelData;
                                    input.forceActiveFocus();
                                }
                                root.menu = 0;
                            }
                        }
                    }
                }
            }
        }
    }
}
