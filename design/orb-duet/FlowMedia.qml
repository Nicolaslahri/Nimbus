// Interactive island study. Simulated playback only, with optional local cover art.
import QtQuick
import "../../shell/arc" as Arc
import "../arc-console" as Art
Rectangle {
    id:root
    width:1280;height:620;color:"#050a12";focus:true
    property bool capture:false
    property bool touring:true
    property real t:0
    property real phase:0
    property real amount:0
    property real energy:1
    property bool expanded:false
    property bool playing:true
    property int track:0
    property real position:231
    property url artwork:""
    property bool screenshot:false
    readonly property var tracks:[
        ["Heartless - Alex Wann Remix","WhoMadeWho",345],
        ["Afterglow","Nova",214],
        ["Night Drive","Solaris",186]
    ]
    readonly property var song:tracks[track]
    readonly property real progress:Math.min(1,position/song[2])
    readonly property color rose:track===0?"#ffa9d6":track===1?"#b5acff":"#78ebff"
    readonly property real p:ease(amount)
    readonly property real intro:ease((p-.54)/.45)
    readonly property real fold:Math.sin(p*Math.PI)
    function ease(q){q=Math.max(0,Math.min(1,q));return q*q*(3-2*q)}
    function clock(s){return Math.floor(s/60)+":"+String(Math.floor(s%60)).padStart(2,"0")}
    function toggle(){touring=false;expanded=!expanded}
    function control(i){
        touring=false
        if(i===1)playing=!playing
        else {track=(track+(i===2?1:tracks.length-1))%tracks.length;position=0;playing=true}
    }
    function seek(x){touring=false;position=Math.max(0,Math.min(1,x))*song[2]}
    function frame(s) {
        const dt=Math.max(0,Math.min(.05,s-t))
        t=s
        if(touring) {
            const a=s%11
            expanded=a>=1.65 && a<9.1
            playing=a<5.15 || a>=6.8
            position=231+Math.min(a,5.15)+Math.max(0,a-6.8)
        } else if(playing) {
            position+=dt
            if(position>=song[2])control(2)
        }
        amount=Math.min(1,Math.max(0,amount+(expanded?dt:-dt)/.94))
        energy+=(Number(playing)-energy)*(1-Math.exp(-dt*8))
        phase+=energy*dt
        if(energy>.005 || (amount>0 && amount<1)) {
            shell.requestPaint();spectrum.requestPaint()
            if(energy>.005)orb.renderOnce()
        }
    }
    onPositionChanged: spectrum.requestPaint()
    onPChanged: shell.requestPaint()
    onTrackChanged: shell.requestPaint()
    Keys.onEscapePressed: {touring=false;expanded=false}
    Keys.onSpacePressed:control(1)
    FrameAnimation {running:!root.capture && root.visible;onTriggered:root.frame(root.t+frameTime)}
    Item {
        id:player
        width:636+478*root.p;height:110+330*root.p
        anchors.centerIn:parent
        Rectangle {
            anchors.fill:parent;radius:55+25*root.p;color:"#0b1423"
            border.width:1;border.color:"#32394e"
        }
        MouseArea {anchors.fill:parent;onClicked:root.toggle()}
        Canvas {
            id:shell
            anchors.centerIn:parent;width:1230;height:560
            property var particles:[]
            property string cached:""
            function title(g) {
                g.font="26px sans-serif";g.fillStyle="#eef6ff"
                g.fillText(root.song[0],0,31)
            }
            onPaint: {
                const g=getContext("2d"), p=root.p, t=root.phase, f=root.fold
                g.reset()
                if(cached!==root.song[0]) {
                    cached=root.song[0]
                    title(g)
                    const data=g.getImageData(0,0,422,44).data, pts=[]
                    for(let y=4;y<40;y+=3)for(let x=y%2;x<418;x+=3)
                        if(data[4*(y*422+x)+3]>57)pts.push([x,y])
                    particles=pts
                }
                g.clearRect(0,0,width,height)
                g.translate((width-player.width)/2,(height-player.height)/2)
                const w=player.width,h=player.height,r=55+25*p
                const pi=Math.PI,sin=Math.sin,cos=Math.cos
                const blue="#81eaff",pink=root.rose,purple="#b0a1ff"
                function dot(x,y,size,c,alpha){
                    if(alpha<.005)return
                    g.globalAlpha=alpha;g.fillStyle=c
                    g.beginPath();g.arc(x,y,size,0,2*pi);g.fill()
                }
                const a=w/2-r,b=h-2*r,k=pi*r*.5,L=2*a+b+2*k
                for(let j=0;j<2;j++)for(let i=0;i<184;i++){
                    const q=i/184,d=L*q,side=j?1:-1
                    let x,y
                    if(d<a){x=d;y=0}
                    else if(d<a+k){const u=(d-a)/r;x=a+r*sin(u);y=r*(1-cos(u))}
                    else if(d<a+k+b){x=w/2;y=d-a-k+r}
                    else if(d<a+2*k+b){const u=(d-a-k-b)/r;x=a+r*cos(u);y=h-r+r*sin(u)}
                    else{x=L-d;y=h}
                    const crest=Math.pow(.5+.5*cos(q*2*pi-t*2.4+j*pi),9)
                    const bend=sin(2*pi*q)*f
                    x=w/2+side*x+side*bend*26
                    y+=bend*(42+10*sin(t*6+q*17))+3*crest*sin(t*6+q*42)
                    const c=j?pink:purple
                    dot(x,y,1.35+crest*1.6,c,.38+.6*crest)
                    if(crest>.3)dot(x,y,7,c,.13*crest)
                }
                if(p<.42){
                    g.save();g.translate(107,34);g.globalAlpha=1
                    g.beginPath();g.rect(0,0,422*(1-root.ease(p/.42)),46);g.clip()
                    title(g);g.restore()
                }
                if(f>.01)for(let i=0;i<particles.length;i++){
                    const x=particles[i][0],y=particles[i][1],v=x/422
                    const u=root.ease((p-.36*(1-v))/.63)
                    const wave=sin(pi*u)
                    const alpha=root.ease((p-.36*(1-v)+.04)/.09)*(1-root.ease((u-.73)/.27))
                    const dest=2*pi*v+u*1.28
                    const X=107+x+(deck.x+deck.width/2+154*cos(dest)-107-x)*u
                    const Y=34+y+(h/2+154*sin(dest)-34-y)*u
                    dot(X+wave*(74+12*cos(i)),Y+wave*(39*sin(v*8+u*5)+13*sin(i)),1.75,i%3?pink:blue,alpha)
                }
                for(let j=0;j<3;j++)for(let i=0;i<24;i++){
                    const v=i/23
                    const x=(1-p)*(w-124+v*57)+p*(w-698+v*605)
                    const y=(1-p)*55+p*231+sin(pi*v)*sin(v*10+j*1.7+t*4)*(3+root.energy*13+f*33)
                    dot(x,y,1.9,j?pink:blue,.7*(1-root.ease((p-.46)/.27)))
                }
            }
        }
        Item {
            id:deck
            width:84+289*root.p;height:width;x:13+11*root.p
            anchors.verticalCenter:parent.verticalCenter
            Arc.ArcView {
                id:orb;anchors.centerIn:parent;width:374;height:374;scale:deck.width/width
                hero:true;orbD:width;scene:"eq";glow:.35;shade:0
                animate:false;forceImage:true;fixedDt:root.capture?1/60:0
                speakLevel:root.energy*(.32+.13*Math.sin(root.phase*6))
            }
            Canvas {
                id:cover; width:190;height:190;anchors.centerIn:parent
                scale:(57+125*root.p)/width
                property url source:root.artwork
                property int current:root.track
                onSourceChanged:if(source.toString())loadImage(source)
                Component.onCompleted:if(source.toString())loadImage(source)
                onImageLoaded:requestPaint()
                onCurrentChanged:requestPaint()
                onPaint:{
                    const g=getContext("2d")
                    g.reset();g.save();g.beginPath();g.arc(95,95,94,0,6.284);g.clip()
                    if(!current && source.toString() && isImageLoaded(source)){
                        if(root.screenshot)g.drawImage(source,52,159,180,178,0,0,190,190)
                        else g.drawImage(source,0,0,190,190)
                    } else {
                        g.fillStyle="#15162b";g.fillRect(0,0,190,190)
                        for(let i=0;i<16;i++) {
                            g.beginPath();g.arc(95,95,10+i*5,0,6.284)
                            g.strokeStyle=i%3?"#344164":root.rose;g.lineWidth=i%3?2:3;g.stroke()
                        }
                        g.fillStyle=root.rose;g.beginPath();g.arc(95,95,33,0,6.284);g.fill()
                        g.fillStyle="#080e1c";g.beginPath();g.arc(95,95,8,0,6.284);g.fill()
                    }
                    g.restore()
                }
            }
            MouseArea {anchors.fill:parent;onClicked:root.toggle()}
        }
        Art.Glyph {
            width:33;height:33;name:"down";ink:root.rose
            x:player.width-56-13*root.p;y:38
            rotation:180*root.p
            MouseArea {anchors.fill:parent;anchors.margins:-17;onClicked:root.toggle()}
        }
        Item {
            width:630;height:340
            x:player.width-699
            y:(player.height-height)/2
            scale:.25+.75*root.p
            transformOrigin:Item.Center
            opacity:root.intro;visible:opacity>0;enabled:opacity>.9
            Text {
                text:root.playing?"NOW PLAYING    /    SPOTIFY":"PAUSED    /    SPOTIFY"
                font.letterSpacing:3;font.pixelSize:19;font.weight:Font.DemiBold;color:root.rose
            }
            Text {
                y:46;width:620;text:root.song[0];font.pixelSize:42;font.weight:Font.Medium
                fontSizeMode:Text.HorizontalFit;minimumPixelSize:25;elide:Text.ElideRight;color:"#eff6ff"
            }
            Text {y:110;text:root.song[1];font.pixelSize:28;color:"#afc0da"}
            Canvas {
                id:spectrum;y:149; width:626;height:79
                onPaint:{
                    const g=getContext("2d")
                    g.reset();g.lineCap="round"
                    for(let i=0;i<103;i++) {
                        const u=i/102,x=5+i*6
                        const h=(5+24*Math.pow(.5+.25*Math.sin(i*.37+root.phase*3)+.25*Math.cos(i*.79-root.phase*2),2))
                              *(.25+.75*root.energy)*Math.sin(Math.PI*u)
                        g.strokeStyle=u<root.progress?root.rose:"#384563";g.lineWidth=3
                        g.beginPath();g.moveTo(x,39-h);g.lineTo(x,40+h);g.stroke()
                    }
                    const pos=5+612*root.progress
                    g.beginPath();g.moveTo(pos,9);g.lineTo(pos,69);g.strokeStyle="#fff";g.lineWidth=3;g.stroke()
                    g.fillStyle="#fff";g.beginPath();g.arc(pos,9,5,0,6.29);g.fill()
                }
                MouseArea {
                    anchors.fill:parent
                    onPressed:mouse=>root.seek((mouse.x-5)/612)
                    onPositionChanged:mouse=>{if(pressed)root.seek((mouse.x-5)/612)}
                }
            }
            Text {y:233;text:root.clock(root.position);font.pixelSize:22;color:"#bbcee5"}
            Text {y:233;anchors.right:parent.right;text:root.clock(root.song[2]);font.pixelSize:22;color:"#bbcee5"}
            Row {
                y:254;spacing:38;anchors.horizontalCenter:parent.horizontalCenter
                Repeater {
                    model:3
                    Rectangle {
                        width:84;height:84;radius:42;color:index===1?root.rose:"transparent"
                        Art.Glyph {
                            anchors.centerIn:parent;width:38;height:38
                            ink:index===1?"#131326":"#eef5ff"
                            name:index===0?"prev":index===2?"next":root.playing?"pause":"play"
                        }
                        MouseArea {anchors.fill:parent;onClicked:root.control(index)}
                    }
                }
            }
        }
    }
}
