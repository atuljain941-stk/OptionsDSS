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
 return {ok:true,json:async()=>({symbols:saved.symbols,enabled:true,now:100,alerts:[],rows:[{symbol:'/MES',contract:'/MESH7',rsidiff90:{'2m':{value:21.15,bar:'2026-12-18T10:02:00-05:00'},'15m':{value:-20.35},'1h':{value:0},'2h':{value:4},'4h':{value:-8}},proxy:'SPY',state:'Entry',trade:{future:true,spot:5000,sign:1,proxy:'SPY',walls:[490,510],rr:3},tracking:{published:'2026-12-18T10:00:00',spot:5000,stop:4990,first:5010,target:5030},expires:130}]})}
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
 const text=$('etfGrid').content
 assert(text.includes('RSIDiff90'))
 for(const value of ['2m','15m','1h','2h','4h','+21.15','-20.35','0.00','+4.00','-8.00'])assert(text.includes(value),value)
 assert(!text.includes('NaN'))
 console.log('Preset, mixed slots, replay choices and futures card passed')
})
`)
