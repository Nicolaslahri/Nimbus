const fs = require('node:fs')
const vm = require('node:vm')
const assert = require('node:assert/strict')
const code = fs.readFileSync('integrations/premiere/panel/src/host/premiere.jsx','utf8')
const ticks = 254016000000*1001/30000
const time = frame=>({ticks:String(frame*ticks),seconds:frame*1001/30000})
const track = (...items)=>({clips:Object.assign(items,{numItems:items.length})})
const tracks = (...items)=>Object.assign(items,{numTracks:items.length})
let head = 0, mode = 0, selected = true
const proxy = 'D:/Nimbus Proxies/123456789012345678901234_Proxy.mov'
function source(nodeId,path='') {
    return {nodeId,getMediaPath:()=> 'D:/Camera/'+nodeId+'.mov',canProxy:()=>true,
        hasProxy:()=>!!path,getProxyPath:()=>path,
        attachProxy(file,hiRes){ assert.equal(hiRes,0); path=file; return 0 }}
}
const one=source('a'), two=source('b','broken.mov'), three=source('c')
const clip = (start,end,item,select=false)=>({name:item.nodeId,start:time(start),end:time(end),
    isSelected:()=>select && selected,projectItem:item})
const markers = [{name:'Chapter One',start:time(14)},{name:'End',start:time(50)}]
const seq = {timebase:String(ticks),end:time(3000).ticks,sequenceID:'S',
    videoTracks:tracks(track(clip(0,30,one,true),clip(30,60,one),clip(100,150,two)), track(clip(40,80,three))),
    audioTracks:tracks(track(clip(0,15,one))),
    markers:{getFirstMarker:()=>markers[0],getNextMarker:m=>markers[markers.indexOf(m)+1]},
    getPlayerPosition:()=>time(head), setPlayerPosition:t=>{head=Math.round(Number(t)/ticks)},
    getInPointAsTime:()=>time(17),getOutPointAsTime:()=>time(27)}
const ctx={app:{project:{activeSequence:seq,path:'P'},getEnableProxies:()=>mode,setEnableProxies:v=>{mode=v;return 1}},
    File:class {constructor(path) {this.fsName=path; this.exists=path!=='broken.mov' && path!=='D:/Camera/offline.mov'}}}
vm.runInNewContext(code,ctx)
const call=(fn,args)=>JSON.parse(ctx.mcpDispatch(fn,JSON.stringify(args)))
function move(kind,expected,args={}) {
    const r = call('nimbusNavigate',{kind,...args})
    assert.equal(r.success,true,JSON.stringify(r));assert.equal(r.data.frame,expected);assert.equal(head,expected)
}
move('cut',30,{delta:1})
move('cut',15,{audio:true,track:1,delta:-1})
move('marker',50,{delta:1})
move('named',14,{name:'chapter one'})
move('missing',30,{delta:1})
move('broken',100,{delta:1})
move('number',40,{number:3})
assert.match(call('nimbusNavigate',{kind:'edge',scope:'clip'}).error,/Multiple/)
move('edge',29,{scope:'selected clip',end:true})
move('seconds',59,{delta:1})
move('frame',54,{delta:-5})
move('clip',0,{delta:-1,track:1})
move('frame',0,{delta:-100})
move('in',17)
move('out',27)
move('edge',3000,{scope:'timeline',end:true})
assert.match(call('nimbusNavigate',{kind:'cut',delta:1}).error,/No matching/)
assert.equal(call('toggleProxies',{enabled:true}).data.verified,true)
const inventory=scope=>call('nimbusProxyInventory',{scope})
assert.equal(inventory('all').data.enabled,true)
assert.deepEqual(inventory('all').data.items.map(i=>i.status),['missing','broken link','missing'])
assert.equal(inventory('selected').data.items.length,1)
const attach = (links)=>call('nimbusAttachGenerated',{scope:'selected',id:'S',project:'P',links})
const link = {id:'a',path:one.getMediaPath(),proxy}
assert.equal(attach([link,{...link,id:'b'}]).success,false)
assert.equal(one.hasProxy(),false)
selected=false
assert.equal(attach([link]).success,false)
selected=true
assert.equal(attach([link]).data.attached,1)
assert.equal(attach([link]).success,false)
assert.equal(inventory('selected').data.items[0].status,'ready')
three.attachProxy=()=>0
const unverified=call('nimbusAttachGenerated',{scope:'all',id:'S',project:'P',links:[{id:'c',path:three.getMediaPath(),proxy}]})
assert.match(unverified.error,/Cannot verify/)
seq.videoTracks=tracks(track(clip(30,50,source('offline'))))
move('offline',30,{delta:-1})
seq.videoTracks=tracks(track(...Array.from({length:100},(_,i)=>clip(i*30,i*30+30,one))))
move('number',2970,{number:100})
assert.equal(inventory('all').data.items.length,1)
console.log('Passed: fractional FPS, 100 clips, audio/video edits, markers, scopes, proxy deduplication, stale selection and link verification')
