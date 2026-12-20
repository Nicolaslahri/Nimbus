// Motion study only. No daemon, file access or real permission prompts.
import QtQuick
import "../../shell/arc" as Arc
import "../arc-console" as Art

Rectangle {
    id: root
    signal settingsRequested()
    property bool detached: false
    width: 1344; height: detached ? 980 : 560; color: "#050a12"
    property real t: 0
    property bool capture: false
    // start, scene, heading, message, height, accent, controls, icon
    property bool flowing: false
    property real endTime: 31
    property var beats: conversation
    readonly property var conversation: [
        [0,"ready","Nimbus","Ask Nimbus anything…",154,"#8bdfff",[],"mic"],
        [1.6,"userspeaking","Listening","Find the largest clips in my project",166,"#81eaff",[],"send"],
        [4,"handoff","Which project?","I found two Premiere projects.",258,"#c1aaff",["Coast • Final","Coast • Draft"],"mic"],
        [7,"thinking","Coast   /   Final","Checking file sizes…",166,"#b6a1ff",[],"x"],
        [9,"doc-scan","Largest clips","Coast   /   Final",358,"#82e6fc",["Show in folder","Copy paths"],"expand"],
        [13,"speaking","Speaking","The two largest clips take up 8.6 GB together.",358,"#8eead8",["Show in folder","Copy paths"],"pause"],
        [16,"userspeaking","Listening","Move them both to Archive",166,"#81eaff",[],"send"],
        [18,"waiting","Permission required","Move both clips to Archive?",296,"#ffcd89",["Deny","Allow once"],"x"],
        [22,"clone","Moving 2 clips","Coast   /   Final     →     Archive",200,"#adacff",[],"x"],
        [25,"fault","Move paused","Archive is disconnected. Both originals are safe.",258,"#ffa3ac",["Cancel","Try again"],"x"],
        [28,"complete","Done","Moved both clips to Archive.",246,"#7cebd0",["Show in folder","Undo"],"check"]
    ]
    property int index: 0
    readonly property var b: beats[index]
    readonly property real age: t-b[0]
    readonly property real untilNext: (index+1<beats.length ? beats[index+1][0] : endTime)-t
    function smooth(x) { x=Math.max(0,Math.min(1,x)); return x*x*(3-2*x) }
    readonly property real blend: smooth(age/.48)
    readonly property bool staying: flowing && ((index===4 && untilNext<.65) || (index===5 && age<.65))
    readonly property real transfer: Math.max(0,1-Math.min(age,untilNext)/.64)
    readonly property real reveal: flowing ? 1-smooth((transfer-.04)/.38) : smooth((age-.06)/.33)*smooth(untilNext/.21)
    readonly property real level: .32+.19*Math.sin(t*7)+.1*Math.sin(t*13)
    readonly property real fraction: .08+.63*smooth(age/2.8)
    readonly property color tint: b[5]
    function frame(seconds) {
        t=seconds%endTime
        let i=0
        while(i+1<beats.length && t>=beats[i+1][0])i++
        index=i
        orb.renderOnce()
        thread.requestPaint()
        if (detached) link.requestPaint()
        if (flowing) skin.draw()
    }
    Timer {
        running: !root.capture && root.visible
        interval: 16; repeat: true
        onTriggered: root.frame(root.t+1/60)
    }
    Rectangle {
        id: bar
        anchors.horizontalCenter: parent.horizontalCenter
        y: root.detached ? root.height-height-68 : (root.height-height)/2
        // Keep the action baseline below the transcript even during expansion.
        function requiredHeight(beat) {
            return beat[6].length ? Math.max(244,beat[4]) : beat[4]
        }
        readonly property int prior: requiredHeight(root.beats[(root.index+root.beats.length-1)%root.beats.length])
        width: root.detached ? 1024 : 1140; height: prior+(requiredHeight(root.b)-prior)*root.blend
        radius: Math.min(79,height*.34)
        color: root.flowing ? "transparent" : "#0a1422"; border.width: root.flowing ? 0 : 2; border.color: "#25384f"
        FlowSurface {
            id:skin
            anchors.fill:parent; visible:root.flowing
            clock:root.t; tint:root.tint; transfer:root.transfer; keepRim:root.staying || (root.age<.65 ? [1,12,13,15].includes(root.index) : [0,11,12,14].includes(root.index))
            title:root.b[2].toUpperCase().split("").join(" ")
            readonly property bool incremental: root.b[1]==="userspeaking" || root.b[1]==="type"
            message:incremental && root.age<.64 ? "" : root.b[3]
            shown: incremental ? root.b[3].slice(0,Math.max(0,Math.floor((root.age-.28)*25))) : message
            radius:bar.radius; target:orb.y+orb.height/2
            size:message.length>42 ? 30 : 34
            energy:root.b[1]==="userspeaking" || root.b[1]==="speaking" ? root.level : .24
        }
        Arc.ArcView {
            id: orb
            width: root.detached ? 396 : 136; height: width
            x: root.detached ? (bar.width-width)/2 : 12
            y: root.detached ? -height-85+5*Math.sin(root.t*1.6) : 10
            scene: root.b[1]; hero: true; orbD: width; glow:.68; shade:0
            animate: false; forceImage: true; fixedDt: 1/60
            micLevel: root.level; speakLevel: root.level
            progress: root.fraction
            extra: scene==="countdown" ? ({cdLeft: Math.max(.1,root.untilNext),cdTotal:5}) : ({})
        }
        // Draw the tether in its own narrow strip, leaving the orb canvas fixed in size.
        Canvas {
            id: link
            visible: root.detached && !root.flowing
            width: 184; height: 126
            x: (bar.width-width)/2; y: 5-height
            onPaint: {
                const g=getContext("2d")
                g.reset()
                const t=root.t, cx=width/2, end=height-6
                g.lineCap="round"
                g.strokeStyle=root.tint
                g.fillStyle=root.tint
                for(let j=0;j<3;j++) {
                    g.beginPath()
                    for(let y=0;y<=end;y+=2) {
                        const u=y/end
                        const x=cx+(1-u)*(15+6*Math.sin(t*2))*Math.sin(6*u+t*2+j*2.094)
                        if(!y)g.moveTo(x,y);else g.lineTo(x,y)
                    }
                    g.globalAlpha=j===0?.49:.22
                    g.lineWidth=1.6;g.stroke()
                    const f=(t*.54+j/3)%1, u=root.b[1]==="userspeaking"?1-f:f
                    g.globalAlpha=.92*Math.sin(u*Math.PI)
                    g.beginPath()
                    g.arc(cx+(1-u)*(15+6*Math.sin(t*2))*Math.sin(6*u+t*2+j*2.094),u*end,2.6,0,2*Math.PI)
                    g.fill()
                }
                g.globalAlpha=.76
                g.beginPath();g.moveTo(cx-33,end);g.lineTo(cx+33,end);g.lineWidth=2;g.stroke()
                g.beginPath();g.arc(cx,end,4,0,2*Math.PI);g.fill()
            }
        }
        Canvas {
            id: thread
            x: root.detached ? 45 : 147; width: 848; height: 32; y: 125; opacity: root.flowing ? root.reveal : 1
            onPaint: {
                const g=getContext("2d"), t=root.t, i=root.index
                g.reset()
                const voice=i===1 || i===5 || i===6
                const active=i===8 ? root.fraction : root.b[1]==="countdown" ? root.untilNext/5 : 1
                g.lineCap="round"
                g.strokeStyle="#25384f";g.lineWidth=2
                g.beginPath();g.moveTo(0,16);g.lineTo(width,16);g.stroke()
                for(let j=0;j<3;j++) {
                    g.beginPath()
                    for(let x=0;x<=width*active;x+=3) {
                        const u=x/width
                        const heightAt=voice ? 9+root.level*8 : i===3 ? 7 : 2
                        const y=16+heightAt*Math.sin(u*Math.PI)*Math.sin(23*u-t*3+j*1.5)*Math.cos(8*u+t*1.4)
                        if(x===0)g.moveTo(x,y);else g.lineTo(x,y)
                    }
                    g.lineWidth=i===8?3:1.45
                    g.strokeStyle=j===1?"#a297ff":root.tint
                    g.globalAlpha=(j===0?.85:.38)*root.reveal
                    g.stroke()
                }
                for(let j=0;j<3;j++) {
                    const u=(t*.21+j/3)%1
                    g.globalAlpha=Math.sin(Math.PI*u)*root.reveal
                    g.fillStyle=root.tint
                    g.beginPath();g.arc(width*(active<1?active:u),16,3.2,0,Math.PI*2);g.fill()
                }
            }
        }
        Item {
            anchors.fill: parent; opacity: root.staying ? 1 : root.reveal
            transform: Translate { x: root.detached ? -112 : 0; y: 9*(1-root.reveal) }
            Text {
                visible: !root.flowing; x: 160; y: 32
                text: root.b[2].toUpperCase(); color: root.tint
                font.pixelSize: 19; font.letterSpacing: 3; font.weight: Font.DemiBold
            }
            Text {
                visible: !root.flowing; x: 159; y: 71; width: 820
                text: root.b[1]==="userspeaking" ? root.b[3].slice(0,Math.floor(root.age*23)) : root.b[3]
                font.pixelSize: 34; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 27
                color: root.index===0 ? "#a8bbd1" : "#eff6ff"
            }
            Rectangle {
                scale:root.flowing ? root.reveal : 1; width:76;height:76;radius:38;x:1025;y:40
                color: Qt.alpha(root.tint,.10); border.color: Qt.alpha(root.tint,.38);border.width:2
                Art.Glyph {name: root.b[7]; ink: root.tint; width: 36;height:36;anchors.centerIn:parent}
            }
            Row {
                visible: root.flowing && root.b[1]==="ready"
                x:780; y:58; spacing:11
                Art.Glyph {name:"sliders";width:28;height:28;ink:root.tint}
                Text {text:"Quick settings";font.pixelSize:23;color:root.tint}
            }
            MouseArea {
                enabled:root.flowing && root.b[1]==="ready"
                x:768;y:37;width:232;height:78
                onClicked:root.settingsRequested()
            }
            Column {
                visible: root.index===4 || root.index===5
                x:160;y:155;spacing:11
                Repeater {
                    model:["Tidepool_04.mov","Headland_12.mov"]
                    Row {
                        spacing:24
                        Text {text:modelData; color:"#edf7ff";font.pixelSize:26;width:290}
                        Item {
                            width:366;height:33
                            Rectangle {y:14;width:366;height:6;radius:3;color:"#22334a"}
                            Rectangle {
                                y:14;width:(index?217:366)*(root.index===5?1:root.smooth((root.age-.25-index*.16)/.65))
                                height:6;radius:3;color:index?"#beacff":"#7ee5fa"
                            }
                        }
                        Text {text:index?"3.2 GB":"5.4 GB";font.pixelSize:25;color:"#c2d5eb"}
                    }
                }
            }
            Text {
                x:160; y:158; color:"#c0cfe0";font.pixelSize:23
                text:root.index===7 ? "8.6 GB   ·   This may break links in Premiere." :
                    root.index===8 ? Math.floor(root.fraction*100)+"%    /    8.6 GB" : ""
            }
            Row {
                objectName: "resultActions"
                x:160; y:Math.max(158,bar.height-86); spacing:42
                opacity:root.smooth((bar.height-198)/38)
                Repeater {
                    model:root.b[6]
                    Row {
                        spacing:14
                        // Indicate a simulated selection before the study advances.
                        readonly property bool picked: (root.index===2 && index===0) ||
                            (root.b[1]==="vault" && index===1) || (root.b[1]==="countdown" && index===0) ||
                            ((root.index===7 || root.index===9) && index===1)
                        readonly property real pick: picked ? root.smooth((.84-root.untilNext)/.32) : 0
                        scale: 1+.045*Math.sin(pick*Math.PI)
                        transformOrigin: Item.Left
                        Art.Glyph {
                            width:29;height:29;y:4
                            name: modelData==="Cancel"?"x":parent.pick>.5?"check":root.index===2?"play":root.index===7 || root.index===9 ? (index===0?"x":root.index===9?"reset":"check") : index===0?"expand":root.index===10?"reset":"grid"
                            ink: root.index===7 && index===0?"#ced9eb":root.tint
                        }
                        Text {
                            text:parent.pick>.5 && root.index===7 ? "Allowed once" : modelData;font.pixelSize:26;font.weight:Font.Medium
                            color:root.index===7 && index===0?"#ced9eb":root.tint
                        }
                    }
                }
            }
            Text {
                visible:root.index===7 || root.b[1]==="countdown"; x:788;y:bar.height-80
                text:root.b[1]==="countdown" ? "Submitting in "+Math.ceil(root.untilNext)+"s" : "Auto-deny in "+Math.ceil(15-root.age)+"s";font.pixelSize:21;color:"#becadd"
            }
        }
    }
}
