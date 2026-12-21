// Execute the real template render functions with a small DOM fixture.
// No browser packages, network calls or application bootstrap are needed.
const fs=require('fs');
const path=require('path');
const vm=require('vm');
const assert=require('assert');
const root=path.resolve(__dirname,'..');
const catalog=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const template=fs.readFileSync(path.join(root,'templates/scanner_builder.html'),'utf8');
function declaration(name){
  const start=template.indexOf(`function ${name}(`);
  assert(start>=0,name);
  const tail=template.slice(start);
  const next=tail.indexOf('\nfunction ',1);
  // These selected declarations are followed by another function declaration.
  assert(next>0,name);
  return tail.slice(0,next);
}
const app=vm.createContext({functionCatalog:catalog});
for(const name of ['esc','functionMetaByName','metaReturnLabel','metaUnitLabel','metaHelpText','typeBadge','signatureParams','functionHelpHtml','functionSnippet']){
  vm.runInContext(declaration(name),app);
}
const sequence=catalog.find(x=>x.name==='CISDThenMSS');
app.meta=sequence;
const help=vm.runInContext('functionHelpHtml(meta,true,6)',app);
assert(help.includes('requireMSS'));
assert(help.includes('false'));
assert(help.includes('ANY'));
assert(help.includes('20, 10'));
assert(help.includes('Current parameter: requireMSS=true'));
assert.equal(vm.runInContext('functionSnippet(meta)',app),sequence.examples[0]);
app.meta=catalog.find(x=>x.name==='SlopePct');
assert(!vm.runInContext('functionSnippet(meta)',app).includes('>'));
assert(!vm.runInContext('functionSnippet(meta)',app).includes('<'));
app.meta=catalog.find(x=>x.name==='CISDThenMSSInfo');
assert(vm.runInContext('functionHelpHtml(meta)',app).includes('mss_time'));
app.meta={name:'test',signature:'test()',examples:['<img src=x onerror=alert(1)>'],help:'<script>bad</script>'};
const escaped=vm.runInContext('functionHelpHtml(meta)',app);
assert(!escaped.includes('<img'));assert(escaped.includes('&lt;img'));

const elements={
  'search-input':{value:''},'count-label':{},'results-body':{},
};
const guideTemplate=fs.readFileSync(path.join(root,'templates/scanner_primitives_guide.html'),'utf8');
const guideScript=guideTemplate.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/\nloadCatalog\(\);\s*$/,'');
const guide=vm.createContext({document:{getElementById:id=>elements[id],querySelectorAll:()=>[]}});
vm.runInContext(guideScript,guide);
guide.payload=catalog;
vm.runInContext('allPrimitives=payload;renderPrimitives()',guide);
let html=elements['results-body'].innerHTML;
assert(html.includes('CISDThenMSSInfo'));
assert(html.includes('Return-field reference'));
assert(html.includes('structure_level'));
assert(html.includes('requireMSS=false'));
assert(html.includes('is_bull_flag'));
assert(html.includes('ATR'));
assert.equal((html.match(/class="prim-row"/g)||[]).length,catalog.length);
elements['search-input'].value='requireMSS=false';
vm.runInContext('renderPrimitives()',guide);
assert(elements['results-body'].innerHTML.includes('CISDThenMSS'));
elements['search-input'].value='mss_time';
vm.runInContext('renderPrimitives()',guide);
assert(elements['results-body'].innerHTML.includes('CISDThenMSSInfo'));
elements['search-input'].value='';
guide.payload=[{name:'<img src=x>',signature:'<script>()',help:'<img>',examples:['<img>'],parameters:[{name:'<img>',description:'<img>',default:'<img>'}]}];
vm.runInContext('allPrimitives=payload;renderPrimitives()',guide);
html=elements['results-body'].innerHTML;
assert(!html.includes('<img'));assert(!html.includes('<script>'));assert(html.includes('&lt;img'));
console.log('Both help views passed: examples, parameters, fields, search, insertion and escaping.');
