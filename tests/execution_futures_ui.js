const assert=require('assert'),fs=require('fs')
const html=fs.readFileSync('templates/command_center.html','utf8')
class Node {
 constructor(){this.children=[];this.value='7'}
 append(...xs){this.children.push(...xs)}
 replaceChildren(...xs){this.children=xs}
 showModal(){this.open=true}
 close(){this.open=false}
 get content(){return (this.textContent||'')+this.children.map(x=>typeof x==='string'?x:x.content).join(' ')}
}
const els={},document={getElementById:id=>els[id]??=Object.assign(new Node(),{id}),createElement:()=>new Node()}
Node.prototype.dataset={}
document.querySelectorAll=()=>[]
eval(html.slice(html.indexOf('const $='),html.indexOf('function link('))+html.slice(html.indexOf('function drawEtfs'),html.indexOf("$('runEtfReplay').onclick="))+`
let etfData=null,etfPlan=[],etfBusy=false
let saved
const empty=()=>{}
const fetch=async(path,opts)=>{
 saved=JSON.parse(opts.body)
 return {ok:true,json:async()=>({symbols:saved.symbols,enabled:true,now:100,alerts:[],rows:[{symbol:'/MES',contract:'/MESH7',proxy:'SPY',state:'Entry',trade:{future:true,spot:5000,sign:1,proxy:'SPY',walls:[490,510],rr:3},tracking:{published:'2026-12-18T10:00:00',spot:5000,stop:4990,first:5010,target:5030},expires:130}]})}
}
$('slotMicro').onclick()
$('slot1').value=''
$('slot2').value=' aapl '
etfLoad(true).then(()=>{
 assert.deepEqual(saved.symbols,['/MES','AAPL'])
 assert.equal($('replaySymbol').children.length,2)
 assert.equal($('etfGrid').children.length,2)
 assert($('etfGrid').content.includes('LONG'))
 assert($('etfGrid').content.includes('/MESH7'))
 assert(!$('etfGrid').content.includes('CALL'))
 console.log('Preset, mixed slots, replay choices and futures card passed')
})
`)
