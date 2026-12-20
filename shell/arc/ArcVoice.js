.pragma library
// Speech changes the shape of the filaments while their light stays steady.
function prepare(S, ctx, dt) {
    const v = ctx.st
    v.reply = S.scene === "speaking"
    const target = v.reply ? S.au.rms : Math.min(1,Math.max(0, (ctx.inp.mic-.035)*1.1))
    const last = v.level || 0
    v.level = last + (target-last)*(1-Math.exp(-dt*(target>last?19:6)))
    v.phase = (v.phase || 0) + dt * (1.65+2*v.level)
    const e = v.level
    ctx.core({r:8,i:.065})
    for (let k=0;k<2;k++)
        ctx.arc(k,false,{r:118+6*k,tx:.26*Math.sin(S.t+k),tz:k*2,
            spd:k?-.32:.41,span:2.7,a:.31,head:.6,mix:k,w:1.1})
}

function node(i,S,ctx,out) {
    const v=ctx.st, e=v.level, p=v.phase, tau=2*Math.PI
    out.seg=0
    if (v.reply) {
        // Three flowing loops open outward with the voice.
        const band=Math.floor(i/40), a=tau*(i%40)/40, q=band*tau/3
        const r=86+4*e+(9+16*e)*Math.sin(3*a-p+q)+7*Math.sin(5*a+p)
        out.x=r*Math.cos(a)
        out.y=r*Math.sin(a)
        out.z=34*Math.cos(3*a-p+q)
        ctx.rX(out,.34*Math.sin(S.t*1.3))
        ctx.rY(out,.29*Math.cos(S.t))
        out.mix=.28+.26*Math.cos(a+q)
        out.b=.78
        out.s=.8
        out.heat=0
        if(i%40===39) {out.xl=i-39;out.xa=.92}
        else out.seg=.91
    } else if(i<64) {
        // A quiet double rim stays in place when speech begins.
        const a=tau*(i%32)/32+S.t*.18, side=i<32?1:-1
        const r=96+side*(6+6*Math.sin(2*a+S.t))+3*Math.sin(S.t*2)+2*e
        out.x=r*Math.cos(a)
        out.y=r*Math.sin(a)
        out.z=side*23*Math.sin(a+S.t)
        out.b=.72+.2*Math.cos(a*3-p)
        out.mix=.4-.35*Math.cos(a)
        out.s=.75
        if(i%32===31){out.xl=i-31;out.xa=.58}
        else out.seg=.58
    } else {
        // The remaining 56 points pair into 28 voice bars.
        const bar=(i-64)>>1, x=bar/27*2-1
        const shape=Math.pow(1-x*x,.72)
        const wave=.58+.23*Math.sin(bar*1.35-p*2)+.19*Math.cos(bar*.49+p*3)
        out.x=x*83
        out.y=(i%2?1:-1)*(1.2+shape*(2+2*Math.sin(p+5*x)+64*e*wave))
        out.z=8
        out.b=.86
        out.mix=.12+.65*(x+1)/2
        out.s=.65
        out.seg=i%2?0:1
    }
}
