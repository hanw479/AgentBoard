'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const script = new vm.Script(readFileSync(join(__dirname,'../web/trpg.js'),'utf8'),{filename:'web/trpg.js'});

function session(){
  const c=vm.createContext({});
  script.runInContext(c);
  c.ui=vm.runInContext('ui',c);
  c.nodes=new Map();
  c.document={querySelector:key=>c.nodes.get(key),querySelectorAll:()=>[]};
  c.ui.home={agents:['one'],stories:[{id:'train',title:'列车',premise:'雾'}],
    game:{sizes:[1,2],default:2},worldbooks:[{id:'shan',title:'补充设定',count:16}],
    skills:['技艺'],classic:{local_lore:true,worldbook_version:'dynamic'},
    pf:{builds:[{id:'wizard'}],versions:{ruleset_version:'demo'}}};
  c.ui.form=c.defaultForm(c.ui.home);
  c.drawHome=()=>{};
  c.dialog=(title,body,kind)=>{c.modal={title,body,kind}};
  c.press=(action,id)=>c.click({target:{closest:()=>({dataset:{do:action,id}})}});
  c.ui.id='ab'.repeat(16);
  c.ui.state={id:c.ui.id,rev:4,checkpoints:[],game:{books:['车站'],turn:0,count:2,round:1,rounds:2,
    owner:1,seats:[null,'one'],cards:[],missions:[],task:'human',actor:1,progress:0,target:2,
    history:[],worldbook:[{book:'车站',keyword:'栈桥',text:'明天开放。'}],
    personal_lore:[{book:'笔记',keyword:'港口',text:'私密暗号。'}],
    lore:{version:'demo',hits:[{reason:'keyword',source:'地志',truncated:true}],
      tokens:{used:420,lore:400,context:1600},filtered:{budget:1},nodes:2}}};
  return c;
}

test('a local source is opt-in per mode and excluded from PF2e',()=>{
  const c=session(), f=c.ui.form;
  const change=checked=>c.edit({type:'change',target:{form:{id:'create'},name:'local_lore',checked}});
  assert.match(c.bookChoices(f),/最多 10 条/);
  assert.equal(c.configuration(f).local_lore,undefined);
  c.press('story','custom');
  c.press('pf2e'); c.press('demo'); c.press('classic');
  assert.equal(f.story,'train');
  change(true);
  assert.equal(c.configuration(f).local_lore,true);
  c.press('ai');
  assert.equal(c.configuration(f).local_lore,undefined);
  change(true);
  c.press('pf2e');
  assert.equal(c.configuration(f).local_lore,undefined);
  c.press('classic');
  delete c.ui.home.classic;
  assert.doesNotMatch(c.bookChoices(f),/local_lore/);
  assert.equal(c.configuration(f).local_lore,undefined);
  assert.match(c.bookChoices(f),/最多显示 3 条/);
});

test('query and public preview never render personal material, even at the end',()=>{
  const c=session(), g=c.ui.state.game;
  const bad='<img src=x onerror=bad()>';
  g.lore.hits[0].source=bad;
  g.worldbook[0].text=bad;
  g.personal_lore[0].keyword=bad;
  c.loreDialog(g);
  assert.match(c.modal.body,/公开预览 · 约 400 Token/);
  assert.match(c.modal.body,/摘录/);
  assert.match(c.modal.body,/容量不足 1/);
  assert.match(c.modal.body,/&lt;img/);
  assert.doesNotMatch(c.modal.body,/<img|私密暗号/);
  assert.match(c.players(g),/私密暗号/);
  c.team();
  assert.match(c.modal.body,/本席资料/);
  assert.doesNotMatch(c.modal.body,/<img/);
  g.owner=0;g.task='ended';g.revealed=true;
  assert.doesNotMatch(c.players(g),/私密暗号/);
  c.team();
  assert.doesNotMatch(c.modal.body,/私密暗号/);
  c.redact(g);
  assert.equal(g.personal_lore.length,0);
  delete g.lore;
  c.loreDialog(g);
  assert.doesNotMatch(c.modal.body,/pfBrowse|Token/);
});

test('only a deliberate legacy checkpoint upgrade sends the new branch flag',()=>{
  const c=session(), sent=[];
  c.ui.state.checkpoints.push({id:3,label:'出发前',created:new Date().toISOString()});
  c.send=(action,extra)=>sent.push([action,JSON.stringify(extra)]);
  c.saves();
  assert.doesNotMatch(c.modal.body,/upgradeLore/);
  c.ui.state.game.can_upgrade_lore=true;
  c.saves();
  assert.match(c.modal.body,/仅在新分支启用动态世界书/);
  c.press('fork','3');
  c.nodes.set('#modal[open] #upgradeLore',{checked:true});
  c.press('fork','3');
  c.ui.state.game.can_upgrade_lore=false;
  c.press('fork','3');
  assert.deepEqual(sent,[['fork','{"checkpoint":3}'],['fork','{"checkpoint":3,"dynamic_lore":true}'],
    ['fork','{"checkpoint":3}']]);
});

test('out of order searches, a new turn, and a closed modal discard stale responses',async()=>{
  const c=session(), panel={}, tasks=[];
  c.nodes.set('#loreResults',panel);
  c.api=(_,args)=>new Promise(resolve=>{
    assert.deepEqual(Object.keys(args).sort(),['action','id','query']);
    assert.equal(args.action,'lookup_lore');
    tasks.push(resolve);
  });
  const response=text=>({...c.ui.state.game,turn:0,worldbook:[{book:'车站',keyword:'站台',text}],
    diagnostics:{elapsed_ms:0.2}});
  const first=c.lookupLore('第一'),second=c.lookupLore('第二');
  tasks[1](response('最新结果'));await second;
  tasks[0](response('过期内容'));await first;
  assert.match(panel.innerHTML,/最新结果/);
  assert.doesNotMatch(panel.innerHTML,/过期内容|私密暗号/);
  const next=c.lookupLore('第三');
  c.ui.state.game.turn=1;
  tasks[2](response('旧场景'));await next;
  assert.match(panel.textContent,/重新查阅/);
  const final=c.lookupLore('第四');
  c.nodes.delete('#loreResults');
  tasks[3](response('关闭之后'));await final;
  assert.doesNotMatch(panel.innerHTML,/关闭之后/);
});
