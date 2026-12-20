// Shared particle surface. The host keeps one ArcView and supplies its centre
// in local coordinates. Sample text only when the headline changes.
import QtQuick
Item {
    id: surface
    property color tint: "#8fe5ff"
    property real clock: 0
    property real transfer: 0
    property real target: -276
    property real radius: 60
    property real energy: .4
    property string title: ""
    property string message: ""
    property string shown: message
    property bool keepRim: false
    property real sweep: keepRim ? transfer*.21 : transfer
    property real inset: 48
    property int size: 34
    property int textBaseline: 107
    readonly property real bodyAlpha: 1-ease((sweep-.09)/.70)
    function ease(n) { n=Math.max(0,Math.min(1,n)); return n*n*(3-2*n) }
    function draw() { canvas.requestPaint() }
    Rectangle {
        anchors.centerIn: parent
        width: parent.width*(1-.31*surface.sweep)
        height: parent.height*(1-.38*surface.sweep)
        radius: surface.radius
        opacity: surface.bodyAlpha
        color: "#0a1422"; border.width:1; border.color:"#243950"
    }
    Canvas {
        id: canvas
        x:-108; y:-470; width:surface.width+216; height:surface.height+536
        property var beads: []
        property string key: ""
        function lettering(g, all) {
            g.font="bold 19px sans-serif"
            g.fillStyle=all ? "#ffffff" : surface.tint
            g.fillText(surface.title,surface.inset,48)
            g.font=surface.size+"px sans-serif"
            g.fillStyle="#f1f7ff"
            g.fillText(all?surface.message:surface.shown,surface.inset,surface.textBaseline)
        }
        onPaint: {
            const g=getContext("2d")
            g.reset()
            const w=surface.width,h=surface.height,T=surface.clock
            const f=surface.transfer, rim=surface.sweep, c=surface.tint
            const id=surface.title+"|"+surface.message
            if(key!==id) {
                key=id
                lettering(g,true)
                const map=g.getImageData(0,0,w,132).data, points=[]
                for(let y=23;y<126;y+=4)for(let x=45+y%3;x<w-20;x+=4) {
                    const a=map[(y*w+x)*4+3]
                    if(a>36)points.push([x,y,a/255])
                }
                beads=points
            }
            g.clearRect(0,0,width,height)
            g.translate(108,470)
            const pi=Math.PI, sin=Math.sin, cos=Math.cos
            const blue="#84eaff",violet="#baabff",ice="#edffff"
            function dot(x,y,r,a,col) {
                if(a<.008)return
                g.globalAlpha=Math.min(1,a)
                g.fillStyle=col
                g.beginPath();g.arc(x,y,r,0,2*pi);g.fill()
            }
            function move(x,y,side,v,u,seed,a,r,col,trail) {
                if(u>=1)return
                const angle=side*(.21+v*2.70)
                const tx=w/2+137*sin(angle),ty=surface.target+137*cos(angle)
                const lift=sin(pi*u)
                const twist=sin(6.28*u+seed*4+T*2)
                const px=x+(tx-x)*u+lift*(side*(68+v*55)+twist*16)
                const py=y+(ty-y)*u+lift*(38*cos(5*v+u*3)+twist*11)
                a*=1-surface.ease((u-.72)/.27)
                if(trail) {
                    dot(px,py,r*3.6,a*.12,col)
                    if(lift>.08) {
                        g.lineWidth=1.4;g.strokeStyle=col;g.globalAlpha=a*lift*.49
                        g.beginPath();g.moveTo(px,py)
                        g.lineTo(px-lift*(tx-x)*.03,py-lift*(ty-y)*.032);g.stroke()
                    }
                }
                dot(px,py,r*(1+.35*lift),a,col)
            }
            if(f<.38) {
                g.save(); g.beginPath()
                g.rect(Math.max(0,(f-.045)*3200),0,w,138);g.clip()
                lettering(g,false);g.restore()
            }
            if(f>.005)for(let i=0;i<beads.length;i++){
                const p=beads[i], local=f-.045-p[0]/3200
                if(local<-.035)continue
                const j=(i*.618034)%1
                const u=surface.ease((local+j*.027)/(.51+.12*j))
                move(p[0],p[1],p[0]<w*.42?-1:1,.08+.77*Math.abs(p[0]-w*.42)/(w*.52)+.1*j,
                     u,j,p[2]*surface.ease((local+.035)/.06),1.56,i%3?ice:c,i%8===0)
            }
            const r=Math.min(surface.radius,h/2), straight=w/2-r, quarter=pi*r/2, edge=h-2*r
            const length=2*(straight+quarter)+edge
            for(let side=-1;side<=1;side+=2)for(let i=0;i<180;i++) {
                const v=i/180,d=v*length
                let x,y
                if(d<straight){x=d;y=0}
                else if(d<straight+quarter){
                    const a=(d-straight)/r
                    x=straight+r*sin(a);y=r*(1-cos(a))
                } else if(d<straight+quarter+edge){x=w/2;y=r+d-straight-quarter}
                else if(d<straight+2*quarter+edge) {
                    const a=(d-straight-quarter-edge)/r
                    x=straight+r*cos(a);y=h-r+r*sin(a)
                } else {x=length-d;y=h}
                const u=surface.ease((rim-.05-.21*(1-v))/.7)
                const crest=Math.pow(.5+.5*cos(2*pi*v-side*T*2.4),7)
                const wave=surface.energy*5*sin(20*v-T*4)*sin(v*pi)
                move(w/2+side*x,y+wave,side,v,u,v,.33+.61*crest+.37*sin(u*pi),
                     1.22+crest,i%12===0?ice:side<0?c:violet,i%4===0)
            }
        }
    }
}
