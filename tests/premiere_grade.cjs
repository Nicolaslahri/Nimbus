// Exercise the shipped CEP dispatcher without starting Premiere or opening a project.
const fs = require('node:fs')
const vm = require('node:vm')
const assert = require('node:assert/strict')
const code = fs.readFileSync('integrations/premiere/panel/src/host/premiere.jsx','utf8')
function collection(items, key='numItems') {
    return Object.defineProperty(items,key,{ get() { return items.length } })
}
function shot(start=2, end=8, inPoint=10) {
    return {start,end,inPoint,outPoint:inPoint+end-start,components:collection([]),
        projectItem:{getMediaPath:()=> 'D:/footage.mp4',nodeId:'19'}}
}
function fixture(mode, count=0) {
    let selected = true
    function seq(id) {
        const items = count ? Array.from({length:count},(_,i)=>shot(i,i+1,i)) : [shot(),shot(9,10,24)]
        items[0].isSelected = ()=>selected
        return {name:'Edit',sequenceID:id,videoTracks:collection([
            {clips:collection(items)},
            {clips:collection([shot()]),isLocked:()=>true}
        ],'numTracks')}
    }
    const original=seq('original')
    const project={activeSequence:original, sequences:collection([original],'numSequences'),
        openSequence(id) {this.activeSequence=this.sequences.find(s=>s.sequenceID===id);return true},
        deleteSequence(copy){assert.notEqual(copy,original); this.sequences.splice(this.sequences.indexOf(copy),1)}}
    original.clone=()=>{project.sequences.push(seq('copy')); return true}
    function effect(clip) {
        assert.notEqual(project.activeSequence,original)
        const keys=mode==='lut'?['Input LUT']:['Exposure','Temperature','Tint']
        const properties=keys.map(displayName=>({displayName,value:mode==='lut'?'':0,
            getValue(){return this.value},
            setValue(value){if (mode!=='fail' || clip.start!==2) this.value=value}
        }))
        clip.components.push({displayName:'Lumetri Color',properties:collection(properties)})
    }
    function getVideoTrackAt(t) {
        assert.notEqual(project.activeSequence,original)
        const clips=project.activeSequence.videoTracks[t].clips
        return {
            numItems:clips.length+1,
            getItemAt(i){
                if (!i) return {type:'Empty'}
                const clip=clips[i-1]
                return {type:'Clip',start:{seconds:clip.start},addVideoEffect:()=>effect(clip)}
            },
            razor(time){
                const i=clips.findIndex(c=>c.start<time && c.end>time)
                const c=clips[i]
                clips.splice(i,1,shot(c.start,time,c.inPoint),shot(time,c.end,c.inPoint+time-c.start))
            }
        }
    }
    const ctx={app:{project,enableQE(){}},Time:class{get ticks(){return this.seconds}},
        qe:{project:{getActiveSequence:()=>({getVideoTrackAt}),getVideoEffectByName:x=>x}}}
    vm.runInNewContext(code,ctx)
    const dispatch=(name,args)=>JSON.parse(ctx.mcpDispatch(name,JSON.stringify(args)))
    if (mode==='monitor') {
        original.videoTracks[0].clips[1].projectItem.getColorSpace=()=>({name:'Sony S-Log3/S-Gamut3.Cine'})
        const snapshot=dispatch('nimbusGradeTimeline',{}).data
        assert.equal(snapshot.clips[1].colorSpace,'Sony S-Log3/S-Gamut3.Cine')
        const frames=[{track:0,index:1,time:9.5,path:'C:/Temp/nimbus-media-test/monitor-1.png'}]
        let calls=0
        original.exportFramePNG=(time,path)=>{
            assert.equal(time.seconds,9.5)
            assert.equal(path,frames[0].path)
            calls++
        }
        assert.equal(dispatch('nimbusGradeFrames',{snapshot,frames}).success,true)
        frames[0].index=0
        frames[0].time=3
        assert.match(dispatch('nimbusGradeFrames',{snapshot,frames}).error,/covers/)
        assert.equal(calls,1)
        return
    }
    const snapshot=dispatch('nimbusGradeTimeline',{}).data
    assert.equal(snapshot.clips[count||2].skip,'locked track')
    const actions=count ? Array.from({length:count},(_,i)=>({offset:i,split:false,track:0,index:i,lut:'D:/Shot'+i+'.cube'})) : [2,5,9].map((offset,i)=>({offset,split:i===1,track:0,index:i===2?1:0,
        lut:'D:/Shot'+i+'.cube',controls:{Exposure:.7,Temperature:13,Tint:-1}}))
    if (mode==='changed') original.videoTracks[0].clips[0].end=7
    if (mode==='selection') {
        selected=false
        const stale=dispatch('nimbusGradeCopy',{snapshot,actions,scope:'selected'})
        assert.match(stale.error,/Selection changed/)
        assert.equal(project.sequences.length,1)
        return
    }
    const result=dispatch('nimbusGradeCopy',{snapshot,actions,basicOnlyAllowed:true,scope:'all'})
    assert.equal(original.videoTracks[0].clips.length,count||2)
    assert.equal(original.videoTracks[0].clips[0].components.length,0)
    if (mode==='changed'|| mode==='fail') {
        assert.equal(result.success,false)
        assert.match(result.error,mode==='changed'?/Timeline changed/:/Cannot verify Lumetri Exposure.*Partial copy removed/)
        assert.equal(project.activeSequence,original)
        assert.equal(project.sequences.length,1)
    } else {
        assert.equal(result.success,true,result.error)
        assert.equal(result.data.applied,count||3)
        assert.equal(result.data.basic,mode==='lut'?0:3)
        const copy=project.activeSequence
        assert.equal(copy.videoTracks[1].clips[0].components.length,0)
        copy.videoTracks[0].clips.forEach((c,i)=>assert.equal(c.components[0].properties[0].getValue(),
            mode==='lut'?actions[i].lut:.7))
    }
}
for (const mode of ['lut','basic','changed','fail','selection']) fixture(mode)
for (const count of [20,50]) fixture('lut',count)
console.log('Passed: 20 and 50 clips, LUTs, numeric controls, stale timeline, changed selection, rollback')

fixture('monitor')
