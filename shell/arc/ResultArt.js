.pragma library
// The drawing unit is 1/200 of the orb. Leave the middle clear for native
// text. No bitmap layers, blur passes, or full-screen background.
var blue="#75ebff", purple="#b5a1ff", jade="#78efcf", white="#eafcff"
var gold="#ffca83", rose="#ff92ba", dark="#091221", rail="#2e4765"
var tau=Math.PI*2, C=Math.cos, S=Math.sin

function paint(g,face) {
    const k=face.kind, t=face.phase, p=face.fraction
    g.reset()
    g.scale(face.width/200,face.height/200)
    g.translate(100,100)
    g.lineJoin="round"
    g.lineCap="round"
    function stroke(c,w,a) {
        g.globalAlpha=a===undefined?1:a
        g.lineWidth=w
        g.strokeStyle=c
        g.stroke()
        g.globalAlpha=1
    }
    function fill(c) {g.fillStyle=c;g.fill()}
    function line(x,y,X,Y,c,w,a) {
        g.beginPath();g.moveTo(x,y);g.lineTo(X,Y);stroke(c,w,a)
    }
    function dot(x,y,r,c) {
        g.beginPath();g.arc(x,y,r,0,tau);fill(c)
    }
    function arc(x,y,r,start,span,c,w,a) {
        if(span<=0)return
        g.beginPath();g.arc(x,y,r,start,start+span);stroke(c,w,a)
    }
    function bead(x,y,c,r) {
        dot(x,y,r*2.4,"#2d70cded")
        dot(x,y,r,c);dot(x-.35*r,y-.35*r,r*.46,white)
    }
    function radial(a,r,b,c,w) {line(C(a)*r,S(a)*r,C(a)*b,S(a)*b,c,w)}
    function path(points,c,w,bg) {
        g.beginPath();g.moveTo(points[0],points[1])
        for(let i=2;i<points.length;i+=2)g.lineTo(points[i],points[i+1])
        if(bg){g.closePath();fill(bg)}
        stroke(c,w)
    }
    function progress(r,col) {
        arc(0,0,r,0,tau,rail,2)
        arc(0,0,r,-tau/4,tau*p,col,2.8)
        const a=tau*(p-.25)
        bead(r*C(a),r*S(a),white,2.4)
    }
    function spark(x,y,c) {
        line(x-3,y,x+3,y,c,1.4);line(x,y-4,x,y+4,c,1.4)
    }

    if (k==="calc") {
        // Phase-shifted Lissajous ribbons weave around the number line.
        dot(0,0,80,dark)
        for(let j=0;j<5;j++){
            const c=[blue,purple,jade,blue,purple][j]
            const phase=t*1.85+j*.76
            function wave(a) {
                return 87+7*S(a*4+phase)+2.5*C(a*7-t*1.4)
            }
            g.beginPath()
            for(let i=0;i<=96;i++){
                const a=tau*i/96,r=wave(a)
                if(i===0)g.moveTo(r,0);else g.lineTo(r*C(a),r*S(a))
            }
            stroke(c,j===0?2.2:1.45,1-j*.13)
            const a=t*(j%2?.74:-.59)+j*2.5,r=wave(a)
            bead(C(a)*r,S(a)*r,c,2.6)
        }
        return
    }
    if (k==="convert") {
        if(face.currency){
            dot(0,0,80,"#081c20")
            // Streams accelerate around opposite ends and fan out at the tips.
            for(let j=0;j<2;j++){
                const c=j?jade:gold
                g.save();g.rotate(j*Math.PI)
                for(let i=0;i<3;i++){
                    const a=3.03+i*.12+.08*S(t*1.8+i),r=82+i*6
                    arc(0,0,r,a,5.62-a,c,i?1.25:2.6,1-i*.31)
                    const u=(t*.39+i*.31)%1
                    for(let m=0;m<9;m++){
                        const q=(u-m*.014+1)%1,b=a+(5.62-a)*q
                        dot(r*C(b),r*S(b),(3.5-m*.31)*S(Math.PI*q),m?c:white)
                    }
                }
                const dx=3*S(t*2)
                g.translate(dx,dx)
                path([46,-49,67,-49,67,-70],c,3.4)
                g.restore()
            }
        } else {
            // Caliper jaws slide in from the sides on entry.
            const shift=face.tickShift*22-3.7*(1+C(t*2))
            path([-78,-47,-45,-70,45,-70,78,-47,78,47,45,70,-45,70,-78,47],rail,1,dark)
            for(let j=0;j<2;j++){
                g.save();g.rotate(Math.PI*j)
                const c=j?purple:blue
                g.translate(shift,0)
                path([-51,-73,-80,-47,-80,47,-51,73],c,2)
                for(let i=-6;i<=6;i++)line(-92,i*7,i%3?-87:-82,i*7,c,1.3)
                path([-32,-61,32,-61,25,-66],c,1.6)
                bead(26*S(t*1.7),-61,c,1.9)
                g.restore()
            }
        }
        return
    }
    if(k==="media"){
        dot(0,0,74,"#120e25")
        for(let i=0;i<100;i++){
            const a=i*tau/100
            const h=face.playing ? 4+17*Math.pow(.5+.27*C(9*a-t*3)+.23*S(5*a+t*2),2) : 3
            radial(a,76,76+h,i<50?rose:purple,2.1)
        }
        if(face.duration>0) progress(70,rose)
        for(let j=0;j<4;j++){
            g.beginPath()
            for(let i=-48;i<=48;i+=2){
                const y=(face.crowded?-41:-21)+(face.playing?12:2)*C(i*Math.PI/96)*S(i*.12+t*2+j*.95)
                if(i===-48)g.moveTo(i,y);else g.lineTo(i,y)
            }
            stroke([rose,blue,purple,white][j],1.2,.85)
        }
        return
    }
    if(k==="weather"){
        const icon=face.dataIn.icon || "partly_cloudy_day"
        const night=icon.includes("night"), wet=/rain|drizzle|thunder|snow/.test(icon)
        dot(0,3,76,"#0b1b31")
        if(!wet && icon!=="cloud"){
            const x=night?-12:icon.startsWith("clear")?0:27,y=-54
            dot(x,y,27,night?white:gold)
            if(night)dot(x+10,y-7,25,"#0b1b31")
            else for(let i=0;i<16;i++){
                const a=tau*i/16+t*.08
                line(x+32*C(a),y+32*S(a),x+39*C(a),y+39*S(a),gold,2)
            }
        }
        if(!icon.startsWith("clear")){
            g.save();g.translate(8*S(t*.6),0)
            g.beginPath();g.moveTo(-42,-23)
            g.bezierCurveTo(-63,-24,-63,-52,-40,-52)
            g.bezierCurveTo(-36,-81,6,-82,12,-56)
            g.bezierCurveTo(32,-69,45,-52,42,-46)
            g.bezierCurveTo(65,-46,65,-23,45,-23)
            g.closePath();fill("#173555");stroke(blue,2);g.restore()
        }
        for(let i=0;i<3;i++){
            const x=13*S(t+i*2),y=65+i*8
            line(x-43+i*9,y,x+43-i*9,y,blue,2,.9-i*.22)
        }
        for(let i=0;i<8;i++){
            const x=(i%2?1:-1)*(67+i%3*8),y=(i%4)*22-42
            if(wet){const h=(t*22+i*4)%18;line(x,y+h,x-4,y+8+h,blue,2)}
            else if(i%3===0)spark(x,y,white)
            else dot(x,y,1.5,blue)
        }
        return
    }
    if(k==="clock"){
        dot(0,0,88,dark)
        for(let i=0;i<60;i++)radial(tau*i/60,i%5?84:76,89,i%5?rail:blue,i%5?1.5:3.4)
        const match=String(face.dataIn.title).match(/(\d+):(\d+)/)
        if(match){
            const m=Number(match[2]),h=Number(match[1])%12+m/60
            for(let j=0;j<2;j++){
                const a=tau*((j?m/60:h/12)-.25),r=j?65:45
                line(0,0,C(a)*r,S(a)*r,j?purple:blue,j?3:5)
            }
        }
        dot(0,0,4,white)
        const a=t*tau/60-1.15
        arc(0,0,94,a-.68,.68,rose,1.8);radial(a,76,92,rose,2.4);dot(C(a)*76,S(a)*76,2.8,rose)
        g.beginPath();g.roundedRect(-67,7,134,53,18,18);fill(dark)
        return
    }
    if(k==="date" || k==="event"){
        // A torn-off calendar page, with a real date from the result.
        for(let i=2;i>=0;i--){
            g.save();if(i)g.rotate(i*(.062+.064*S(t*1.6)));else g.rotate(-.085)
            g.beginPath();g.roundedRect(-68,-65,136,136,16,16)
            fill(i?"#181732":dark);stroke(i?"#54517d":purple,1.6)
            g.restore()
        }
        line(-69,-44,62,-55,purple,1.4)
        for(let i=-2;i<=2;i++)line(i*22,-78-i*2,i*22+1,-58-i*2,white,4)
        for(let i=-3;i<=3;i++)dot(i*12,51-i*1.1,2,rail)
        const x=36*S(t*1.45)
        bead(x,51-x*.09,purple,3)
        return
    }
    if(k==="system"){
        // Chip traces, with the busy fraction encoded in the contact pads.
        const small=face.width<78
        path([-50,-65,50,-65,65,-50,65,50,50,65,-50,65,-65,50,-65,-50],jade,2,"#071f20")
        for(let j=0;j<4;j++){
            g.save();g.rotate(j*Math.PI/2)
            for(let i=0;i<9;i++){
                const x=i*12-48,y=-76-6*(i%3),c=(j*9+i)<36*p?jade:rail
                line(x,-66,x,y,c,small?4:2)
                if(!small) {
                    dot(x,y,2,c)
                    const pulse=Math.pow(.5+.5*C(t*3-j*1.57-i*.32),5)
                    if(pulse>.01) {
                        line(x,-66,x,y,jade,3,pulse)
                        dot(x,y,3.1*pulse,white)
                    }
                }
            }
            if(!small)path([-54,-34,-54,-54,-34,-54],jade,2)
            g.restore()
        }
        return
    }
    if(k==="job"){
        dot(0,0,73,dark)
        const tint=face.dataIn.state==="failed"?rose:face.dataIn.state==="done"?jade:purple
        for(let i=0;i<12;i++){
            const a=i*tau/12-tau/4
            arc(0,0,83,a+.032,tau/12-.064,rail,9)
            arc(0,0,83,a+.032,(tau/12-.064)*Math.max(0,Math.min(1,p*12-i)),tint,9)
        }
        for(let i=0;i<3;i++)arc(0,0,94,t*.5+i*tau/3,.83,blue,1.8)
        return
    }
    if(k==="agenda" || k==="reminder"){
        // A curved timeline with one node per event.
        dot(0,0,72,"#0a1929")
        const count=Math.min(8,Math.max(1,Number(face.value)||1))
        arc(0,0,83,.65,tau-.97,rail,2)
        for(let i=0;i<count;i++){
            const a=-2.4+i*2.6/Math.max(1,count-1)
            bead(83*C(a),83*S(a),i?purple:jade,3+.92*S(t*2.4-i*1.3))
        }
        arc(0,0,93,1.26,1.8,blue,1.5)
        const cursor=1.81+1.1*S(t*.84)
        bead(83*C(cursor),83*S(cursor),white,2.2)
        for(let j=0;j<3;j++)line(57,23+j*10,84-j*5+8*S(t*2+j),23+j*10,j?purple:blue,3)
        return
    }
    if(k==="mail" || k==="inbox"){
        // The letter lifts out of a hinged envelope. Text stays on the
        // stationary front so the unread count never bobs with the paper.
        const lift=.5-.5*C(t*2.05+.9)
        const peak=-40-41*lift
        path([-78,-21,0,peak,78,-21,78,58,-78,58],purple,2,"#231d42")
        g.save()
        g.translate(0,-31*lift);g.rotate(.075*S(t*2.05+.9))
        g.beginPath();g.roundedRect(-55,-48,110,95,9,9)
        fill("#153452");stroke(blue,2)
        for(let i=0;i<3;i++)line(-37,-37+i*8,29-i*11,-37+i*8,i?blue:white,2.4,.84)
        g.restore()
        g.beginPath();g.roundedRect(-59,-45,118,106,12,12);fill(dark)
        for(let j=0;j<2;j++){
            g.save();if(j)g.scale(-1,1)
            path([-78,-22,-41,9,-41,37,-78,63],purple,2,"#292650")
            const u=.5+.5*S(t*2.05+j)
            bead(-78+37*u,-22+31*u,blue,2.3)
            g.restore()
        }
        path([-78,63,-42,34,-33,55,33,55,42,34,78,63,72,70,-72,70],purple,2,"#191a39")
        for(let i=0;i<4;i++){
            const u=(t*.37+i*.25)%1
            g.save();g.translate((i%2?1:-1)*(68+12*S(u*4)), -32-u*51)
            g.scale(1.7*S(u*Math.PI),1.7*S(u*Math.PI));g.rotate(t+i)
            spark(0,0,i%2?blue:white);g.restore()
        }
        return
    }
    if(k==="notes" || k==="shot"){
        for(let i=2;i>=0;i--){
            g.save();g.rotate((i-1)*(.14+.045*S(t)));g.translate(i*7,-i*5)
            g.beginPath();g.roundedRect(-63,-65,126,139,14,14)
            fill(dark);stroke([gold,purple,blue][i],2);g.restore()
        }
        if (k==="shot") {
            for(let i=0;i<4;i++){
                g.save();g.translate(5*S(t*2),5*S(t*2));path([-49,-28,-49,-46,-31,-46],blue,2.6);g.restore();g.rotate(Math.PI/2)
            }
        } else for(let i=0;i<3;i++)line(-27,26+10*i,19-7*i+9*S(t*2-i),26+10*i,gold,1.8)
        return
    }
    if(k==="answer"){
        dot(0,0,72,dark)
        for(let j=0;j<3;j++){
            g.beginPath()
            for(let i=0;i<=72;i++){
                const a=tau*i/72,r=82+10*S(4*a+j*2-t)
                if(i===0)g.moveTo(r,0);else g.lineTo(r*C(a),r*S(a))
            }
            stroke([blue,purple,jade][j],1.6,.85)
        }
        return
    }
    // The countdown is the only full progress dial.
    dot(0,0,91,dark)
    const c=k==="ring" || face.remaining<60?gold:blue
    for(let i=0;i<90;i++){
        const a=tau*(i/90-.25)+face.tickShift
        radial(a,80,i%5===0?92:85,i%5===0?c:rail,i%5===0?2.4:1.4)
    }
    if(k==="timer") {
        progress(73,c)
        for(let i=0;i<14;i++){
            const a=t*1.45-i*.043
            radial(a,82,96-i*.86,c,2.1)
        }
    }
    else {
        for(let j=0;j<2;j++){
            arc(0,0,96+2*S(t*3),j*Math.PI-.44,.88,gold,2)
            arc(0,0,72,j*Math.PI-.58,1.16,rose,3)
        }
    }
}
