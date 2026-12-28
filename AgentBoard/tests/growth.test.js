'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');

function host(modern=true){
  const nodes=new Map(),noop=()=>{};
  function node(id){
    if(!nodes.has(id))nodes.set(id,{addEventListener:noop,showModal:noop,querySelector:node,querySelectorAll:()=>[]});
    return nodes.get(id);
  }
  const ctx=vm.createContext({
    $:node,agent:'Alpha',view:'card',pending:false,isRendered:()=>true,
    document:{addEventListener:noop},matchMedia:()=>({addEventListener:noop}),
    esc:v=>String(v??''),avatar:noop,icon:()=>'',roleName:k=>k,when:v=>v
  });
  if(modern)ctx.openAfterparty=noop;
  for(const name of ['cards','growth','bonds']){
    vm.runInContext(readFileSync(join(__dirname,'../web',name+'.js'),'utf8'),ctx);
  }
  return {rows:ctx.eventRows,choose(scope){
    const control=node('[name=scope]');
    control.value=scope;
    control.onchange();
    return node('#memoryAudience').textContent;
  },edit(scope){
    ctx.openMemory({scope,key:'观察',body:'合成记忆',writer:'agent',rev:1});
    return node('#memoryDialog').innerHTML;
  }};
}

test('editing an autonomous note never opts it into broader sharing',()=>{
  for(const modern of [true,false]){
    const {edit,choose}=host(modern);
    for(const scope of ['trait','group_self','self'])assert.match(edit(scope),/value="private" selected/);
    for(const scope of ['shared','recall'])assert.ok(edit(scope).includes('value="'+scope+'" selected'));
    const notice=choose('shared');
    assert.match(notice,/群聊.*来源.*不限/);
    assert.equal(notice.includes('桌游'),modern);
    assert.equal(notice.includes('赛后采访'),modern);
    assert.doesNotMatch(choose('private'),/桌游|群聊/);
    assert.match(choose('recall'),/私聊.*检索/);
  }
});

test('only a receipt-backed event links to a confirmed review after a later user edit',()=>{
  const {rows}=host();
  const event={id:1,agent:'Alpha',rev:1,key:'复盘 #7 · 2',action:'新增',ts:'今天',
    source:'对局 #7 · 第 2 轮',body:'合成经验',previous:[]};
  const html=rows([{...event,review_origin:{room:7,round:2}}]);
  assert.match(html,/复盘建议/);
  assert.match(html,/data-bond-source="7"/);
  assert.match(html,/data-bond-round="2"/);
  assert.doesNotMatch(html,/私聊自记/);
  assert.match(rows([event]),/私聊自记/);
  assert.doesNotMatch(rows([event]),/data-bond-source/);
  assert.match(rows([{...event,topic:3,line:8}]),/data-source-line="8"/);
});
