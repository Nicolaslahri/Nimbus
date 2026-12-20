// Standalone, silent motion study. Run with qml TimerMorph.qml or capture via frame(seconds).
import QtQuick
import "../../shell/arc" as Arc
import "../arc-console" as Art

Rectangle {
    id: root
    width: 1280; height: 900
    color: "#050a12"
    property bool capture: false
    property real t: 0
    readonly property real start: 3.2
    readonly property int duration: 8
    readonly property real age: t-start
    readonly property real secondsLeft: Math.max(0, Math.min(duration,duration-age))
    readonly property real after: age-duration
    readonly property real roll: ease((age-Math.floor(age))/.24)
    readonly property real fold: ease((age+.02)/.97)
    readonly property real face: ease((age-.39)/.46)*(1-ease(after/.35))
    readonly property real active: fold*(1-ease((after-1.36)/.8))
    readonly property bool hearing: t>=1.1 && age<0
    readonly property bool showInput: hearing || (age>=0 && after<1)
    readonly property color gold: "#ffca87"
    readonly property color cyan: "#85e8ff"
    function ease(x) {
        x=Math.min(1,Math.max(0,x))
        return x*x*(3-2*x)
    }
    function frame(seconds) {
        t=seconds%14.5
        globe.renderOnce()
        if (weave.visible) weave.requestPaint()
        if (age>=0 && after<.7) ticks.requestPaint()
    }
    FrameAnimation {
        running: !root.capture && root.visible
        onTriggered: root.frame(root.t+Math.min(.05,frameTime))
    }
    // Same ArcView and spring simulation from the first bead through the alarm.
    Arc.ArcView {
        id: globe
        width: 560; height: width
        anchors.horizontalCenter: parent.horizontalCenter
        y: 60+106*root.active
        scale: .78+.22*root.active
        hero: true; orbD: width; glow: .46; shade: 0
        animate: false; forceImage: root.capture; fixedDt: root.capture ? 1/60 : 0
        scene: root.hearing ? "userspeaking" : root.age<0 || root.after>=1.36 ? "ready" :
               root.after<0 ? "countdown" : "alarm"
        micLevel: root.hearing ? (.34+.17*Math.sin(root.t*9)+.11*Math.sin(root.t*16)) : 0
        extra: ({cdLeft:root.secondsLeft,cdTotal:root.duration})
        Canvas {
            id: ticks
            anchors.fill: parent
            visible: root.age>=0 && root.after<.62
            onPaint: {
                const g=getContext("2d")
                g.reset(); g.translate(width/2,height/2); g.lineCap="round"
                const release=root.ease(root.after/.52)
                const r=width*.5*(.54+.08*root.secondsLeft/10)*1.3
                for(let i=0;i<60;++i) {
                    const u=i/60
                    const enter=root.ease((root.age-.17-.38*u)/.53)
                    const a=2*Math.PI*(u-.25)-.78*(1-enter)+release*.45
                    const outer=r+4-(1-enter)*91+release*43
                    const inner=outer-(i%5?10:23)*enter
                    const lit=u>=1-root.secondsLeft/root.duration
                    g.globalAlpha=enter*(1-release)*(lit?.90:i%5?.23:.49)
                    g.strokeStyle=lit?root.gold:"#99b2d3"
                    g.lineWidth=i%5?2:3.4
                    g.beginPath();g.moveTo(Math.cos(a)*inner,Math.sin(a)*inner)
                    g.lineTo(Math.cos(a)*outer,Math.sin(a)*outer);g.stroke()
                }
            }
        }
        Rectangle {
            anchors.centerIn: parent
            width: 354; height: width; radius: width/2
            color: root.color
            opacity: .92*root.ease((root.age-.27)/.49)*(1-root.ease((root.after+0.03)/.32))
        }
        Item {
            anchors.centerIn: parent
            width: 300; height: 196
            opacity: root.face
            scale: .77+.23*root.face
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 6; text:"TIMER"; font.pixelSize:19
                font.letterSpacing: 4; font.weight: Font.DemiBold; color:root.gold
            }
            Row {
                anchors.centerIn: parent
                Repeater {
                    model: 5
                    delegate: Item {
                        required property int index
                        width: index===2 ? 23 : 51; height:100;clip:true
                        readonly property bool rolling: index===4 && root.age>=1
                        Repeater {
                            model: 2
                            delegate: Text {
                                required property int index
                                visible: !index || parent.rolling
                                width:parent.width; height:parent.height
                                horizontalAlignment:Text.AlignHCenter;verticalAlignment:Text.AlignVCenter
                                readonly property real offset: parent.rolling ? 1-root.roll-index : 0
                                y: offset*height*.73
                                opacity: 1-Math.abs(offset)
                                text: parent.index===2 ? ":" : parent.index===4 ?
                                    String(Math.min(root.duration, Math.max(0,root.duration-Math.floor(root.age))+index)) : "0"
                                color: parent.index===2 ? root.gold : "#f3f9ff"
                                font.pixelSize: 77; font.weight: Font.Medium
                                font.features: { "tnum":1 }
                            }
                        }
                    }
                }
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 158; text:"8 s total"; color:"#a6bcd3"; font.pixelSize:21
            }
        }
    }
    Text {
        anchors.horizontalCenter: parent.horizontalCenter; y:811
        text:"Time’s up"; color:root.gold; font.pixelSize:35
        opacity:root.ease((root.after-.12)/.25)*(1-root.ease((root.after-1.21)/.32))
    }
    // The cue runs backwards on return. The ends of the trail follow the
    // current orb centre and scale, including while the globe is moving.
    readonly property real transfer: ease((age+.16)/1.29)*(1-ease((after-1.34)/1.36))
    readonly property real listeningMix: ease((t-.97)/.27)*(1-ease((after-.75)/.3))
    readonly property string request: "Set a timer for eight seconds"
    readonly property string hint: "Ask Nimbus anything…"
    readonly property real speech: .45+.22*Math.sin(t*8.3)+.18*Math.sin(t*13)
    Rectangle {
        id: pill
        anchors.horizontalCenter: parent.horizontalCenter
        readonly property real close: root.ease((root.transfer-.10)/.51)
        width: 960-840*close; height:142-105*close
        y: 720-height/2-36*close; radius:height/2
        opacity:1-root.ease((root.transfer-.09)/.36)
        color:"#0a1422"; border.width:1; border.color:"#243950"
    }
    Canvas {
        id: weave
        x: 120; y: 160; width: 1040; height: 680
        visible: root.transfer<1
        property var cloud
        property var outline
        // Reuse a short palette for the turn from voice blue to timer amber.
        readonly property var tones: {
            const ramps={}
            for (const c of ["#82ebff","#e3faff","#b9a7ff"]) {
                const a=parseInt(c.slice(1),16)
                const ramp=[]
                for(let i=0;i<=32;i++) {
                    const f=i/32
                    ramp.push(Qt.rgba(((a>>16)*(1-f)+255*f)/255,
                        (((a>>8)&255)*(1-f)+204*f)/255,((a&255)*(1-f)+134*f)/255,1))
                }
                ramps[c]=ramp
            }
            return ramps
        }
        // Sample glyphs once at the actual font size. A local release time
        // peels the same pixels off the baseline instead of fading a label.
        function glyphs(g, prompt, title) {
            g.clearRect(0,0,1040,160)
            g.fillStyle="#fff"
            g.font="bold 18px sans-serif"
            g.fillText(title,101,51)
            g.font="36px sans-serif"
            g.fillText(prompt,100,108)
            const pixels=g.getImageData(0,0,790,140).data
            const dots=[]
            for(let y=26;y<130;y+=4) {
                for(let x=99+(y%3);x<790;x+=4) {
                    const a=pixels[(y*790+x)*4+3]
                    if(a>44) dots.push([x-520,y-71,a/255])
                }
            }
            return dots
        }
        function border() {
            const list=[]
            const arc=Math.PI*71, half=818+arc
            for(let i=0;i<300;i++) {
                const d=(i%150)/150*half, side=i<150?1:-1
                let x,y
                if(d<409){x=d;y=-71}
                else if(d<409+arc) {
                    const a=(d-409)/71-Math.PI/2
                    x=409+71*Math.cos(a);y=71*Math.sin(a)
                } else {x=half-d;y=71}
                list.push([x*side,y,d/half])
            }
            return list
        }
        onPaint: {
            const g=getContext("2d")
            g.reset()
            if (!cloud) {
                cloud=[glyphs(g,root.hint,"N I M B U S"),glyphs(g,root.request,"L I S T E N I N G")]
                outline=border()
            }
            g.clearRect(0,0,width,height)
            g.translate(520,560)
            const t=root.t, f=root.transfer, live=root.listeningMix
            const cy=globe.y+globe.height/2-720
            const radius=globe.scale*(root.after>1 ? 206 : 560*.65*(.54+.08*root.secondsLeft/10)*1.10)
            const sin=Math.sin, cos=Math.cos, pi=Math.PI
            const blue="#82ebff", ice="#e3faff", lilac="#b9a7ff"
            function dot(x,y,r,c,a) {
                if(a<.005) return
                g.fillStyle=c; g.globalAlpha=Math.min(1,a)
                g.beginPath();g.arc(x,y,r,0,2*pi);g.fill()
            }
            // The left and right halves curl round opposite sides of the
            // glass. Velocity tends to zero as each bead reaches the dial.
            function fly(x,y,u,v,side,seed,size,col,alpha,trail) {
                const a=side*(.09+v*2.95)
                const tx=radius*sin(a), ty=cy+radius*cos(a)
                const h=sin(pi*u), bend=side*(90+65*v)
                const twist=sin(6.28*u+seed*3.4+t*1.9)
                const px=x+(tx-x)*u + h*(bend+twist*17)
                const py=y+(ty-y)*u + h*(53*cos(v*4+u*2)+twist*13)
                const brightness=alpha*(1-root.ease((u-.81)/.19))
                const color=root.after<1 && u>.35 ? tones[col][Math.round(32*root.ease((u-.35)/.42))] : col
                if(trail && h>.03) {
                    g.globalAlpha=brightness*h*.42;g.lineWidth=1.7
                    g.strokeStyle=color;g.beginPath();g.moveTo(px,py)
                    g.lineTo(px-h*(tx-x+pi*cos(pi*u)*bend)*.033,py-h*(ty-y)*.033)
                    g.stroke()
                }
                if(trail) dot(px,py,size*3.1,color,brightness*.12)
                dot(px,py,size*(1+.34*h),color,brightness)
            }
            if(f<.38) {
                // Wipe in the same direction as the lifting letter particles.
                g.save()
                g.beginPath();g.rect(-560+Math.max(0,f-.055)*2640,-76,1110,152);g.clip()
                g.font="bold 18px sans-serif"
                g.fillStyle=blue; g.globalAlpha=1-live;g.fillText("N I M B U S",-419,-20)
                g.globalAlpha=live;g.fillText("L I S T E N I N G",-419,-20)
                g.font="36px sans-serif";g.fillStyle="#b1c5dc"
                g.globalAlpha=1-live;g.fillText(root.hint,-420,37)
                g.fillStyle="#f3f9ff";g.globalAlpha=live
                g.fillText(root.request.slice(0,Math.max(0,Math.floor((t-1.1)*20))),-420,37)
                g.restore()
            }
            if(f>.015) {
                const dots=cloud[root.showInput?1:0]
                for(let i=0;i<dots.length;i++) {
                    const d=dots[i], x=d[0], y=d[1], jitter=(i*.618034)%1
                    const local=f-.055-(x+560)/2640
                    if(local<-.039)continue
                    const u=root.ease((local+.025*jitter)/(.47+.12*jitter))
                    const side=x< -100?-1:1
                    const v=.10+.74*Math.abs(x+100)/360+.095*jitter
                    fly(x,y,u,v,side,jitter,1.55,i%3?ice:blue,d[2]*root.ease((local+.039)/.062),i%8===0)
                }
            }
            for(let i=0;i<outline.length;i++) {
                const d=outline[i], v=d[2], side=i<150?1:-1
                const u=root.ease((f-.065-.22*(1-v))/.68)
                const crest=Math.pow(.5+.5*cos(2*pi*v-t*2.7),6)
                const pulse=(.15+.85*live)*crest
                const ripple=live*root.speech*4*sin(v*21-t*4)*sin(v*pi)
                const c=side<0?blue:lilac
                fly(d[0],d[1]+ripple,u,v,side,v,1.25+pulse,i%10===0?ice:c,
                    .34+pulse*.61+sin(u*pi)*.42,i%4===0)
            }
            if (f>.13 && f<.98) {
                // The rim of the send button leaves in a final spiral.
                const dissolve=root.ease((f-.13)/.17)
                for(let j=0;j<44;j++) {
                    const phase=j/44, a=2*pi*phase
                    const u=root.ease((f-.16-.12*phase)/.65)
                    fly(399+40*cos(a),40*sin(a),u,.22+.64*phase,1,phase,1.8,
                        j%4?blue:ice,.77*dissolve,j%4===0)
                }
            }
            // A small voice coil sits beside the transcript. The strands lift
            // with the right-hand stream when the command is accepted.
            for(let j=0;j<3;j++) {
                for(let i=0;i<40;i++) {
                    const v=i/39, x=115+v*180
                    const y=7+sin(v*pi)*(4+live*root.speech*25)*sin(v*10+t*4+j*1.85)
                    const u=root.ease((f-.22-.095*v)/.61)
                    fly(x,y,u,.37+v*.46,1,j*.22+v,1.45,j===1?lilac:blue,.34+.38*live,false)
                }
            }
        }
    }
    Rectangle {
        readonly property real lift: root.ease((root.transfer-.17)/.29)
        width:80;height:80;radius:40;scale:1-lift
        x:999-64*lift;y:680-99*lift
        color:"#142e40"; opacity:1-lift
        Art.Glyph { anchors.centerIn: parent; width:40;height:40;name:"mic";ink:root.cyan;opacity:1-root.listeningMix }
        Art.Glyph { anchors.centerIn: parent; width:40;height:40;name:"send";ink:root.cyan;opacity:root.listeningMix }
    }
}
