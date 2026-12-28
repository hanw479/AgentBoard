'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const script=new vm.Script(fs.readFileSync(path.join(__dirname,'../web/trpg.js'),'utf8'));
function session(){
  const c=vm.createContext({});
  script.runInContext(c);
  c.ui=vm.runInContext('ui',c);
  c.ui.home={stories:[{id:'train',title:'列车'}],agents:['agent'],skills:['技艺'],
    pf:{versions:{ruleset_version:'one'},builds:[{id:'scholar'}]},
    game:{sizes:[1,2],default:2},book_shelf:{max_selected:4,max_bytes:32*1024*1024}};
  c.form=c.ui.form=c.defaultForm(c.ui.home);
  c.document={querySelector:()=>null,querySelectorAll:()=>[]};
  c.drawHome=()=>{};
  c.press=action=>c.click({target:{closest:()=>({dataset:{do:action}})}});
  return c;
}
const bad='<img src=x onerror="unsafe()">';
const book={id:'a'.repeat(32),rev:3,active:true,title:bad,raw:'SENSITIVE-FILE',
  enabled:4,disabled:2,total:6,counts:{gm:2,character:1,public:1},skipped:{macro_or_script:1,regex:1},
  format:'object',constant:1,source_sha256:'abc',unknown:3};
test('only explicit references are submitted and mode changes revoke the offline selection',()=>{
  const c=session();
  assert.ok(c.shelfControls(c.form).includes('导入 JSON'));
  for(const system of ['classic','pf2e']){
    c.press(system);
    c.press('demo');
    assert.equal(c.configuration(c.form).worldbooks,undefined);
    c.form.worldbooks=[book];
    const config=JSON.parse(JSON.stringify(c.configuration(c.form)));
    assert.deepEqual(config.worldbooks,[{id:book.id,rev:3}]);
    assert.doesNotMatch(JSON.stringify(config),/SENSITIVE-FILE|unsafe/);
    c.press('ai');
    assert.equal(c.configuration(c.form).worldbooks,undefined);
  }
  c.form.worldbooks=[book];
  c.press('classic');
  assert.equal(c.configuration(c.form).worldbooks,undefined);
});
test('untrusted book names and text remain inert and previews distinguish scoped content',()=>{
  const c=session();
  c.form.worldbooks=[book];
  for(const view of [c.shelfControls(c.form),c.bookRow(book,true)]){
    assert.match(view,/&lt;img/);
    assert.doesNotMatch(view,/<img|SENSITIVE-FILE/);
  }
  const invalid=c.bookRow({id:book.id,title:'损坏的世界书',damaged:true});
  assert.match(invalid,/移除/);
  assert.doesNotMatch(invalid,/includeBook|预览/);
  const report=c.bookReport(book);
  assert.match(report,/主持 2/);
  assert.match(report,/角色 1/);
  assert.match(report,/正则/);
  const html=c.bookResults({rows:[{title:bad,text:bad,keywords:[bad],secondary:[bad],
    audience:'character',actor:bad,scene:bad,logic:bad,more:true}],count:14,page:0,page_size:12});
  assert.match(html,/下一页/);
  assert.match(html,/展开全文/);
  assert.match(html,/&lt;img/);
  assert.doesNotMatch(html,/<img/);
  assert.match(c.bookResults({rows:[],count:0,page:0,page_size:12}),/没有匹配/);
});
test('only the dedicated upload path receives an unchanged file',async()=>{
  const c=session(), calls=[];
  Object.assign(c,{AbortController,setTimeout,clearTimeout,fetch:async(url,options)=>{
    calls.push({url,options});
    return {ok:true,json:async()=>({})};
  }});
  const file=Buffer.from('{"entries":[],"entries":{}}');
  await c.api('/worldbook',file);
  await c.api('',{action:'book_list'});
  assert.equal(calls[0].url,'/api/campaign/worldbook');
  assert.equal(calls[0].options.headers['Content-Type'],'application/json');
  assert.equal(calls[0].options.body,file);
  assert.equal(calls[1].options.body,'{"action":"book_list"}');
});
