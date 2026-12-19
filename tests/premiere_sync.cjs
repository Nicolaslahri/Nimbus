const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict')
const list=(items,key='numItems')=>Object.defineProperty(items,key,{get(){return this.length}})
function clip(name,start,duration) {
    return {start:{seconds:start},end:{seconds:start+duration},inPoint:{seconds:0},outPoint:{seconds:duration},
        isSelected:()=>true,getSpeed:()=>1,projectItem:{nodeId:name,getMediaPath:()=>name}}
}
function sequence(id){
    const track=item=>list([{clips:list([item])}],'numTracks')
    return {name:'test',sequenceID:id,timebase:String(254016000000/25),
        getPlayerPosition:()=>({seconds:2}),videoTracks:track(clip('video.mov',10,20)),audioTracks:track(clip('mic.wav',9,5))}
}
const original=sequence('original')
const project={name:'Test',path:'D:/demo',sequences:list([original],'numSequences'),
    openSequence(id){this.activeSequence=this.sequences.find(s=>s.sequenceID===id);return true},
    deleteSequence(s){assert.notEqual(s,original);this.sequences.splice(this.sequences.indexOf(s),1)}}
original.clone=()=>project.sequences.push(sequence('copy'))
const ctx={app:{version:'26.0'},File:class{exists=true;readonly=true},Time:class{}}
vm.runInNewContext(fs.readFileSync('integrations/premiere/panel/src/host/premiere.jsx','utf8'),ctx)
const call=(fn,args={})=>JSON.parse(ctx.mcpDispatch(fn,JSON.stringify(args)))
assert.equal(call('nimbusReadiness').data.status,'no_project')
ctx.app.project=project
assert.equal(call('nimbusReadiness').data.status,'no_sequence')
project.activeSequence=original
assert.equal(call('nimbusReadiness').data.readOnly,true)
assert.equal(call('nimbusReadiness').data.playhead_seconds,2)
const snapshot=call('nimbusSyncSelection').data
const commit=()=>call('nimbusSyncCopy',{snapshot,target:13})
const track=original.audioTracks[0]
track.isLocked=()=>true
assert.equal(commit().success,false)
track.isLocked=()=>false
track.clips.push({...clip('other.wav',15,5),isSelected:()=>false})
assert.match(commit().error,/empty track/)
track.clips.pop()
assert.equal(project.sequences.length,1)
const move=ctx.moveClip
ctx.moveClip=()=>JSON.stringify({success:true})
assert.equal(commit().success,false)
assert.equal(project.sequences.length,1)
ctx.moveClip=move
const result=commit()
assert.equal(result.success,true,result.error)
assert.equal(result.data.start,13)
assert.equal(track.clips[0].start.seconds,9)
assert.equal(project.activeSequence.sequenceID,'copy')
console.log('Passed: host state, selection checks, occupied track, rollback, verified sync on a copy')
