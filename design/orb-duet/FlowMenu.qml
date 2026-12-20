// Full navigation study. All preferences and example values stay in the preview.
import QtQuick
import QtQuick.Controls.Basic
import "../../shell/arc" as Arc
import "../arc-console" as Art
Item {
    id: menu
    required property var host
    property int section:0
    property real changed:-2
    property var choices:({})
    readonly property real age:host.t-changed
    readonly property var sections:["General","Setup","Models and keys","Voice","Audio","Hotkeys","Integrations","Discover","Learned","Widgets","Profiles","Appearance","Privacy","History","Usage","System"]
    readonly property var scenes:["ready","paired","thinking","speaking","userspeaking","shortcut","switching","lens","learn","eq","handoff","ready","vault","loop-scroll","clone","desktop"]
    readonly property var accents:["#82eaff","#88e8c8","#c3aeff","#94eed4","#8de8ff","#ffca88","#b9acff","#82eaff","#ffc499","#ffabd5","#95dfff","#c2a3ff","#91ddff","#8cead9","#b7adff","#86e4fb"]
    readonly property color tint:accents[section]
    readonly property var descriptions:[
        "Choose when Nimbus starts and listens.","Check your desktop setup.","Choose the assistant for your next request.",
        "Choose how Nimbus sounds.","Manage microphone and playback.","Keyboard shortcuts for the bar.",
        "Choose which tools Nimbus can use.","Explore commands and examples.","Control what Nimbus remembers.",
        "Choose what appears on your desktop.","Switch between saved preferences.","Adjust the orb and command bar.",
        "Decide what Nimbus keeps.","Review recent activity.","See your recent model activity.","Check your desktop connection."
    ]
    readonly property var entries:[
        [["Launch at login",true],["Always listening",true],["Ask before deleting",true],["Review pause",true]],
        [["Microphone","Connected"],["Voice model","Ready"],["Desktop control","Dry run"],["Setup checks","3 of 3"]],
        [["Default model",host.models],["Provider","Anthropic"],["Local server","Not connected"],["API keys","Managed locally"]],
        [["Quiet",false],["Voice speed",["1.0×","1.1×","1.2×","0.9×"]],["Listening sounds",true],["Task finished sound",true]],
        [["Microphone",["System default","USB microphone"]],["Output",["System default","Headphones"]],["Noise suppression",true],["Input monitoring",false]],
        [["Open Nimbus","Ctrl + Space"],["Quick actions","Ctrl + K"],["Cancel","Esc"],["Send","Enter"]],
        [["Premiere Pro",true],["Browser",true],["Calendar",false],["Mail",false]],
        [["Focus timer","Set a 25 minute timer"],["Media","Pause my music"],["Calculator","What is 18% of 240?"],["Weather","Will it rain today?"]],
        [["Learn from my choices",true],["Review pause",true],["Learned actions","3 examples"],["Last updated","Today"]],
        [["Timers",true],["Now playing",true],["Weather",false],["System stats",false]],
        [["Active profile",["Personal","Work","Focus"]],["Default profile",["Personal","Work","Focus"]],["Remember last profile",true],["Show profile in bar",false]],
        [["Orb size",["112 px","128 px","144 px","160 px","80 px","96 px"]],["Adapt to wallpaper",true],["Always show bar",false],["Bar position",["Bottom","Top","Top right","Bottom right"]]],
        [["Ask before deleting",true],["Save local history",true],["Keep history for",["30 days","7 days","90 days","1 year"]],["Learn from my choices",true]],
        [["Today","3 requests"],["Latest","Find the largest clips"],["Earlier","Set a focus timer"],["Earlier","Show system stats"]],
        [["Time range",["Today","This week","This month"]],["Requests","24"],["Local commands","18"],["Model requests","6"]],
        [["Desktop service","Connected"],["Microphone","Ready"],["Rendering","Qt Quick"],["Motion","Adaptive"]]
    ]
    function jump(i) {
        if(section!==i){section=i;changed=host.t}
    }
    function navigate(i) { host.touring=false; jump(i) }
    function tick() {orb.renderOnce(); panel.draw()}
    function matches(i) {
        const q=search.text.toLowerCase().trim()
        return !q || sections[i].toLowerCase().includes(q) ||
            entries[i].some(e=>e[0].toLowerCase().includes(q))
    }
    function read(e) {
        const label=e[0], idx=host.options.indexOf(label)
        if(idx>=0)return host.toggles[idx]
        if(label==="Default model")return host.models[host.modelChoice]
        if(label==="Orb size")return Math.round(host.orbPx)+" px"
        return choices[label] ?? (Array.isArray(e[1])?e[1][0]:e[1])
    }
    function update(e) {
        host.touring=false
        const label=e[0], idx=host.options.indexOf(label), val=read(e)
        if(idx>=0){host.flip(idx);return}
        if(label==="Default model"){host.modelChoice=(host.modelChoice+1)%host.models.length;return}
        if(label==="Orb size"){host.orbPx=host.orbPx>=160?80:host.orbPx+8;return}
        const copy=Object.assign({},choices)
        copy[label]=typeof val==="boolean"?!val:e[1][(e[1].indexOf(val)+1)%e[1].length]
        choices=copy
    }
    Rectangle {
        anchors.fill:parent;radius:46;color:"#091320";border.width:2;border.color:"#26394e"
    }
    Rectangle {x:356;y:36;width:1;height:parent.height-72;color:"#25394c"}
    Text {x:40;y:32;text:"N I M B U S";font.pixelSize:19;font.weight:Font.DemiBold;color:menu.tint}
    Text {x:38;y:70;text:"Full settings";font.pixelSize:36;color:"#eef6ff"}
    TextField {
        id:search;x:38;y:125;width:286;height:50
        placeholderText:"Search settings";color:"#ecf6ff";placeholderTextColor:"#96aac4";font.pixelSize:22
        background:Item {Rectangle {anchors.bottom:parent.bottom;width:parent.width;height:1;color:search.activeFocus?menu.tint:"#30455e"}}
        onActiveFocusChanged:if(activeFocus)menu.host.touring=false
        onAccepted: {
            const q=text.trim().toLowerCase()
            const exact=menu.sections.findIndex(s=>s.toLowerCase()===q)
            const match=exact>=0?exact:menu.sections.findIndex((s,i)=>menu.matches(i))
            if(match>=0)menu.navigate(match)
        }
    }
    Column {
        x:30;y:193
        Repeater {
            model:menu.sections
            delegate:Item {
                required property int index
                required property string modelData
                width:304;height:42;visible:menu.matches(index)
                readonly property bool selected:menu.section===index
                Rectangle {x:8;y:17;width:8;height:8;radius:4;color:parent.selected?menu.tint:"#364859"}
                Text {
                    x:32;anchors.verticalCenter:parent.verticalCenter;text:parent.modelData
                    font.pixelSize:22;font.weight:parent.selected?Font.DemiBold:Font.Normal
                    color:parent.selected?menu.tint:hit.containsMouse?"#fff":"#afc4da"
                }
                MouseArea {id:hit;anchors.fill:parent;hoverEnabled:true;onClicked:menu.navigate(parent.index)}
            }
        }
        Text {visible:!menu.sections.some((s,i)=>menu.matches(i)); text:"No matching settings";color:"#a4b7cf";font.pixelSize:22}
    }
    Item {
        x:401;y:30;width:244;height:55
        Art.Glyph {name:"sliders";ink:menu.tint;width:29;height:29;y:12}
        Text {x:45;y:12;text:"Quick settings";font.pixelSize:23;color:menu.tint}
        MouseArea {anchors.fill:parent;onClicked:menu.host.showFull(false)}
    }
    Text {x:916;y:46;text:"P R E V I E W";color:"#8aa4be";font.pixelSize:17}
    Art.Glyph {
        x:1143;y:40;width:31;height:31;name:"x";ink:"#cfdeed"
        MouseArea {anchors.fill:parent;anchors.margins:-14;onClicked:{menu.host.showFull(false);menu.host.choose(-1)}}
    }
    Arc.ArcView {
        id:orb;x:643;y:96;width:280;height:280;hero:true;orbD:width
        scene:menu.scenes[menu.section];glow:.4;shade:0
        animate:false; forceImage:true;fixedDt:menu.host.capture?1/60:0
        scale:menu.section===11?.78+.22*(menu.host.orbPx-80)/80:1
        speakLevel:.4+.17*Math.sin(menu.host.t*7);micLevel:speakLevel
        progress:.52
    }
    FlowSurface {
        id:panel;x:397;y:410;width:774;height:440;radius:50
        title:menu.sections[menu.section].toUpperCase().split("").join(" ")
        message:menu.descriptions[menu.section];size:27;clock:menu.host.t;tint:menu.tint
        target:-174;keepRim:true;transfer:1-menu.host.ease(menu.age/.6)
    }
    Column {
        x:445;y:548
        Repeater {
            model:menu.entries[menu.section]
            delegate:Item {
                required property int index
                required property var modelData
                width:675;height:67
                readonly property var value:menu.read(modelData)
                readonly property bool toggle:typeof value==="boolean"
                readonly property bool cycle:Array.isArray(modelData[1])
                opacity:menu.host.ease((menu.age-.12-index*.05)/.35)
                x:20*(1-opacity)
                Rectangle {width:parent.width;height:1;color:"#203245"}
                Text {anchors.verticalCenter:parent.verticalCenter;text:parent.modelData[0];font.pixelSize:24;color:"#deebf8"}
                Text {
                    anchors.right:parent.right;anchors.rightMargin:parent.toggle?80:0;anchors.verticalCenter:parent.verticalCenter
                    text:parent.toggle?(parent.value?"On":"Off"):parent.value+(parent.cycle?"   ›":"")
                    font.pixelSize:22;color:parent.toggle||parent.cycle?menu.tint:"#acc0d6"
                }
                Rectangle {
                    visible:parent.toggle;x:615;y:32;width:60;height:3;color:parent.value?menu.tint:"#456075"
                    Rectangle {
                        x:parent.parent.value?42:0;y:-8;width:19;height:19;radius:10;color:parent.color
                        Behavior on x { NumberAnimation {duration:220;easing.type:Easing.OutCubic} }
                    }
                }
                MouseArea {anchors.fill:parent; enabled:parent.toggle||parent.cycle;onClicked:menu.update(parent.modelData)}
            }
        }
    }
}
