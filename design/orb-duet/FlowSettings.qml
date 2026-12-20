// Local UI study. Click any tab to leave autoplay. Space resumes the tour.
// All changes are held in this preview only, including mode and model.
import QtQuick
import "../../shell/arc" as Arc
import "../arc-console" as Art

Rectangle {
    id: root
    width: 1344; height: 980; color:"#050a12"; focus:true
    property bool capture:false
    property bool touring:true
    property bool full:false
    property bool menuTour:false
    property real sinceFull:-2
    readonly property real expand:ease((t-sinceFull)/.56)
    readonly property real zoom:full?expand:1-expand
    readonly property int selectedSection:menu.section
    function revealFull(value) {
        if(value===full)return
        sinceFull=t; full=value
        if(!value)root.forceActiveFocus()
    }
    function showFull(value) { touring=false; revealFull(value) }
    function openQuick() { choose(0) }

    property real t:0
    property real changed:-2
    property int page:-1
    property int nextPage:-1
    property int previous:-1
    property real transition: -10
    property int modelChoice:0
    property var toggles:[true,true,false,true]
    property real orbPx:112
    property int delay:3
    property int action:-1
    readonly property var tabs:["Settings","Models","Quick actions","Review pause","Look"]
    readonly property var offsets:[0,173,336,566,808]
    readonly property var accents:["#83eaff","#c1acff","#86f2cd","#ffca88","#ffa5ce","#8be5ff"]
    readonly property var scenes:["listening","thinking","lens","countdown","ready","ready"]
    readonly property var headlines:["Voice and control","Choose a model","What do you need?","Pause before the final click","Orb appearance","Ask Nimbus anything…"]
    readonly property var options:["Always listening","Ask before deleting","Quiet","Review pause"]
    readonly property var models:["Sonnet 5.5","Opus 5.5","Haiku 5.5"]
    readonly property var commands:["Weather","Focus timer","Reminder","Screenshot","Now playing","System stats"]
    readonly property var times:[0,2,6.5,11,15.5,20,25]
    readonly property int slot:page<0?5:page
    readonly property color tint:accents[slot]
    readonly property real age:t-changed
    readonly property real phase:t-transition
    readonly property real fold:phase<.57?ease(phase/.57):1-ease((phase-.57)/.64)
    readonly property bool crossing:previous===-1 || nextPage===-1
    readonly property real open:crossing ? (nextPage===-1?1:0)+(nextPage===-1?-1:1)*ease((phase-.28)/.73) : 1
    readonly property real selectedX:offsets[Math.max(0,previous)]+
        (offsets[Math.max(0,nextPage)]-offsets[Math.max(0,previous)])*ease((phase-.2)/.7)
    function ease(x) {x=Math.min(1,Math.max(0,x));return x*x*(3-2*x)}
    function select(n) {
        if(n===nextPage)return
        previous=page; nextPage=n; transition=t
    }
    function choose(n) { touring=false; select(n) }
    function flip(n) {const a=toggles.slice();a[n]=!a[n];toggles=a}
    function frame(s) {
        t=s
        if(menuTour) {
            select(t<1.5?-1:0)
            revealFull(t>=5.4 && t<18.4)
            const n=t<8.8?0:t<11.9?3:t<15.1?9:11
            if(full && menu.section!==n)menu.jump(n)
        } else if(touring) {
            const now=t%28
            let i=0
            while(i+1<times.length && times[i+1]<=now)i++
            select(i===0||i===6?-1:i-1)
            toggles=[true,true,now>=4.55,true]
            modelChoice=now>=9?1:0
            action=now>=13.5?1:-1
            delay=now>=18?5:3
            orbPx=112+32*ease((now-22)/1.35)
        }
        if(phase>=.57 && page!==nextPage) {page=nextPage;changed=t}
        if(zoom<1){face.renderOnce();skin.draw();rail.requestPaint()}
        if(zoom>0)menu.tick()
    }
    Keys.onSpacePressed: if(!full)touring=!touring
    Keys.onEscapePressed: if(full)showFull(false);else choose(-1)
    FrameAnimation {running: !root.capture && root.visible; onTriggered:root.frame(root.t+Math.min(.06,frameTime))}
    Item {
        id: panel
        opacity:1-root.ease(root.zoom/.66)
        visible:opacity>0; enabled:!root.full
        scale:1-.12*root.zoom
        x:160;width:1024;height:156+337*root.open;y:928-height
        FlowSurface {
            id:skin; anchors.fill:parent
            tint:root.tint;clock:root.t;transfer:root.fold;keepRim:!root.crossing
            title:root.page<0?"N I M B U S":"Q U I C K    S E T T I N G S"
            message:root.headlines[root.slot]
            radius:60; target:face.y+face.height/2
            energy:.28
        }
        Arc.ArcView {
            id:face; width:372;height:width
            anchors.horizontalCenter:parent.horizontalCenter
            y:-height-78+root.open*53
            scale:(1-root.open*.17)*(root.page===4 ? root.orbPx/124 : 1)
            hero:true;orbD:width;glow:.44;shade:0
            forceImage:true;animate:false;fixedDt:root.capture?1/60:0
            scene:root.scenes[root.slot]
            micLevel:.32+.16*Math.sin(root.t*6)
            extra:({cdLeft:root.delay,cdTotal:10,cdPaused:true})
        }
        Text {
            x:686; y:57; font.pixelSize:24; font.weight:Font.Medium
            text:root.page<0?"Quick settings":"Full settings   ↗"
            color:root.tint;opacity:1-root.ease(root.fold/.45)
            MouseArea {
                anchors.fill:parent;anchors.margins:-18
                onClicked:if(root.page<0)root.openQuick();else root.showFull(true)
            }
        }
        Item {
            x:910;y:35;width:76;height:76
            opacity:1-root.ease(root.fold/.55)
            Rectangle {anchors.fill:parent;radius:38;color:Qt.alpha(root.tint,.09);border.color:Qt.alpha(root.tint,.4);border.width:2}
            Art.Glyph {anchors.centerIn:parent;name:root.page<0?"sliders":"x";width:36;height:36;ink:root.tint}
            MouseArea {anchors.fill:parent;onClicked:root.choose(root.page<0?0:-1)}
        }
        Item {
            x:48;y:149;width:928;height:61;opacity:root.open
            visible:opacity>.02
            Repeater {
                model:root.tabs
                Text {
                    x:root.offsets[index];text:modelData;font.pixelSize:24
                    color:index===root.page?root.tint:"#a5b6cd"
                    font.weight:index===root.page?Font.DemiBold:Font.Normal
                    MouseArea {anchors.fill:parent;anchors.margins:-12;onClicked:root.choose(index)}
                }
            }
            Canvas {
                id:rail; width:928;height:26;y:36
                onPaint:{
                    const g=getContext("2d");g.reset()
                    g.fillStyle="#233953";g.fillRect(0,12,width,2)
                    for(let i=0;i<30;i++) {
                        const u=i/29
                        g.fillStyle=root.tint;g.globalAlpha=.35+.65*Math.sin(u*Math.PI)
                        g.beginPath();g.arc(root.selectedX+3+i*3.35,13+Math.sin(u*9-root.t*4)*3*Math.sin(Math.PI*u),2.2,0,6.29);g.fill()
                    }
                }
            }
        }
        Item {
            x:48;y:224;width:928;height:250
            visible:root.page>=0 && opacity>0
            opacity:1-root.ease((root.fold-.04)/.45)
            Repeater {
                model:root.page===0?root.options:root.page===1?root.models:root.page===2?root.commands:[]
                Item {
                    id:row
                    required property int index
                    required property string modelData
                    readonly property bool quick:root.page===2
                    readonly property bool selected:root.page===0?root.toggles[index]:root.page===1?root.modelChoice===index:root.action===index
                    readonly property real enter:root.ease((root.age-.19-index*.037)/.44)
                    width:quick?443:928;height:root.page===0?59:79
                    x:(quick?index%2*469:0)+26*(1-enter)
                    y:(quick?Math.floor(index/2):index)*height
                    opacity:enter
                    Art.Glyph {
                        x:3;y:11;width:32;height:32
                        name:row.quick?["star","timer","history","scan","sound","chip"][row.index]:
                            root.page===1?(row.selected?"check":"star"):["mic","check","sound","history"][row.index]
                        ink:row.selected?root.tint:"#839ab7"
                    }
                    Text {x:57;y:11;text:row.modelData;font.pixelSize:26;color:row.selected?"#eff7ff":"#acc1d8"}
                    Text {
                        visible:root.page===1 || row.quick
                        anchors.right:parent.right;anchors.rightMargin:24;y:13
                        text:row.quick?(row.selected?"Selected":"↗"):(row.selected?"Selected":"Select")
                        color:row.selected?root.tint:"#8c9fb8";font.pixelSize:22
                    }
                    Item {
                        visible:root.page===0; x:795; y:25
                        Text {x:-72;y:-13;text:row.selected?"On":"Off";color:row.selected?root.tint:"#90a5c2";font.pixelSize:21}
                        Rectangle {width:110;height:3;color:row.selected?root.tint:"#39506b"}
                        Rectangle {
                            x:row.selected?96:0;y:-10;width:23;height:23;radius:12;color:row.selected?root.tint:"#8199b4"
                            Behavior on x {enabled:!root.capture; NumberAnimation {duration:280;easing.type:Easing.OutCubic}}
                        }
                    }
                    MouseArea { anchors.fill:parent;onClicked:{
                        root.touring=false
                        if(root.page===0)root.flip(row.index)
                        else if(root.page===1)root.modelChoice=row.index
                        else root.action=row.index
                    }}
                }
            }
            Column {
                visible:root.page===3; spacing:26
                Text {text:"Hold before sending or submitting";font.pixelSize:26;color:"#e8f0fc"}
                Row {
                    spacing:48
                    Repeater {
                        model:[0,2,3,5,8,10]
                        Text {
                            text:modelData?modelData+" s":"Off";font.pixelSize:33
                            color:root.delay===modelData?root.tint:"#8a9fb8"
                            MouseArea {anchors.fill:parent;anchors.margins:-12;onClicked:{root.touring=false;root.delay=modelData}}
                        }
                    }
                }
                Text {text:root.delay?"Say “wait” to stop the action.":"Review pause is off.";font.pixelSize:23;color:"#b2c5dd"}
            }
            Item {
                visible:root.page===4;anchors.fill:parent
                Text {text:"Orb size";color:"#e8f0fc";font.pixelSize:27}
                Text {anchors.right:parent.right;text:Math.round(root.orbPx)+" px";color:root.tint;font.pixelSize:28}
                Rectangle {y:90;width:912;height:4;color:"#283d56"}
                Rectangle {y:90;width:912*(root.orbPx-80)/80;height:4;color:root.tint}
                Repeater {
                    model:11
                    Rectangle {x:index*91.2;y:85;width:2;height:15;color:"#b7cee6"}
                }
                Rectangle {x:912*(root.orbPx-80)/80-14;y:78;width:28;height:28;radius:14;color:root.tint}
                MouseArea {
                    y:52;width:924;height:80
                    function setSize(mx){root.touring=false;root.orbPx=80+8*Math.round(10*root.easeLinear(mx/912))}
                    onPressed:mouse=>setSize(mouse.x)
                    onPositionChanged:mouse=>{if(pressed)setSize(mouse.x)}
                }
                Text {y:140;text:"Drag to preview the orb at its new size.";font.pixelSize:23;color:"#b2c5dd"}
            }
        }
    }
    FlowMenu {
        id:menu; host:root
        width:1220;height:908; anchors.centerIn:parent
        enabled:root.full;visible:opacity>0
        opacity:root.ease((root.zoom-.19)/.81)
        scale:.88+.12*root.zoom
    }
    function easeLinear(x){return Math.min(1,Math.max(0,x))}
}
