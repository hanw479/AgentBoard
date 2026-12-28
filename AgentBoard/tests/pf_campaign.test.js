'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const bundle=new vm.Script(readFileSync(join(__dirname,'../web/trpg.js'),'utf8'));
const evil='<img src=x onerror="never()">';
function page(agents=['agent-a','agent-b']){
  const ctx=vm.createContext({});
  bundle.runInContext(ctx);
  const ui=ctx.ui=vm.runInContext('ui',ctx);
  ui.home={stories:[{id:'train',title:'经典标题',premise:'旅途',theme:'悬疑'}],
    game:{sizes:[1,2,3,4,5,6],default:2},skills:['洞察'],archives:[],agents,
    pf:{id:'pf2e',builds:[{id:'scholar',title:'学者',attributes:{int:4},skills:{},boosts:{},
      feats:[],equipment:[],spells:[],prepared_names:[],options:{general:'fleet'}}],
      versions:{ruleset_version:'remaster-1',dataset_fingerprint:'pinned'},max_rounds:30}};
  ui.form=ctx.defaultForm(ui.home);
  return ctx;
}
const plain=value=>JSON.parse(JSON.stringify(value));

test('PF2e forms send only reviewed build choices and leave classic request fields alone',()=>{
  const c=page(), f=c.ui.form;
  const baseline=plain(c.configuration(f));
  Object.assign(f,{system:'pf2e',title:'港湾试炼',human:true,manual:true,hero:{hp:500},npc:'agent-b'});
  f.builds[1]='custom';
  f.tailored[1]={options:{general:'fleet'},hp:999,damage:100};
  const body=plain(c.configuration(f));
  assert.deepEqual(body,{action:'create',ruleset_id:'pf2e',ruleset_version:'remaster-1',title:'港湾试炼',
    story:'harbor',mode:'ai',gm:'agent-a',npc:'agent-b',seats:[null,'agent-b'],builds:['scholar',{general:'fleet'}],
    extended_rules:false,extended_world:false,pin:c.ui.home.pf.versions});
  assert.equal(baseline.story,'train');
  assert.equal(baseline.ruleset_id,undefined);
  Object.assign(f,{mode:'demo',extended_world:true,extended_rules:true});
  const demo=plain(c.configuration(f));
  assert.equal(demo.gm,'demo');
  assert.equal(demo.npc,'demo');
  assert.deepEqual(demo.seats,[null,'demo']);
  assert.equal(demo.pin,undefined);
  assert.doesNotMatch(c.setup(),/agent-a|agent-b|自由行动|轮数/);
});

test('source labels, evidence, lore and custom names cannot create live markup',()=>{
  const c=page([evil]);
  c.ui.form.system='pf2e';
  c.ui.form.title=evil;
  assert.doesNotMatch(c.home(),/<img src=x/);
  assert.match(c.home(),/港湾试炼/);
  assert.doesNotMatch(c.pfSource('javascript:alert(1)'),/href=/);
  assert.doesNotMatch(c.pfSource('https://paizo.com.example.invalid/a'),/href=/);
  assert.match(c.pfSource('https://github.com/foundryvtt/pf2e/'),/noopener noreferrer/);
  const rule=c.pfEvidence([{kind:'spell',name:evil,publication:evil,mechanics:{raw:evil},links:[evil],
    remaster:true,stable_id:evil,source:'javascript:alert(1)',traits:[evil],prerequisites:[evil]}]);
  assert.doesNotMatch(rule,/<img src=x|href=/);
  assert.match(rule,/&lt;img/);
  const lore=c.loreEntries([{id:evil,book:evil,keyword:evil,source:evil,text:evil,
    references:[{name:evil,stable_id:evil,edition:false}],rule_ids:[]}],{});
  assert.doesNotMatch(lore,/<img src=x/);
  assert.match(lore,/旧版只读/);
});

test('a PF2e player can submit only a menu id and no free-text outcome',()=>{
  const c=page();
  const g={task:'human',pf:{combat:{actor:'p1',actors:{p1:{name:'学徒'},foe:{name:evil}}},
    choices:[{id:'strike',target:'foe',cost:1,label:'打击'},{id:'end',target:'p1',cost:0,label:'结束回合'}]}};
  const html=c.controller({game:g});
  assert.match(html,/id="pfMove"/);
  assert.match(html,/value="strike"/);
  assert.doesNotMatch(html,/<textarea|自由行动|<img src=x/);
  assert.doesNotMatch(c.controller({game:g,external:true}),/id="pfMove"/);
  assert.doesNotMatch(c.controller({game:g,job:'busy'}),/id="pfMove"/);
});

test('public preview and actual narration evidence have distinct scopes and inert sources',()=>{
  const c=page();
  const tokens={lore:400,events:50,character:1200,rules:900,used:2610,remaining:3020,reserve:2560};
  const g={worldbook:[],pf:{tokens,filtered:{},rule_names:{strike:'打击'},narration:{
    tokens,elapsed_ms:0.125,filtered:{budget:2},rules:['strike'],
    hits:[{title:evil,source:'javascript:alert(1)',reason:'keyword',truncated:true}]}}};
  const html=c.pfLore(g);
  for(const marker of ['公开预览 · 0 条','上次主持调用 · 1 条设定 · 1 条规则','检索 0.125 毫秒',
    '容量不足 2','关键词 · 摘录','&lt;img','打击'])assert(html.includes(marker),marker);
  assert.doesNotMatch(html,/<img src=x|href=/);
  g.pf.narration=null;
  assert.doesNotMatch(c.pfLore(g),/上次主持调用/);
});

test('instant spectator redaction also erases PF2e private cards and book entries at the ending',()=>{
  const c=page();
  const g={revealed:true,task:'ended',truth:'hidden',missions:[{goal:'hidden'}],
    pf:{details:{p1:{equipment:['hidden']}},personal:[{text:'hidden'}],combat:{actor:'p1'}}};
  c.redact(g);
  assert.doesNotMatch(JSON.stringify(g),/hidden/);
  assert.equal(g.revealed,false);
  assert.equal(g.pf.combat.actor,'p1');
});

test('numeric proof, four-degree outcome and narration stay visibly separate',()=>{
  const c=page();
  const event={id:'strike',actor:'p1',target:'foe',sequence:1,label:'打击',cost:1,
    rolls:[{sides:20,value:20},{sides:4,value:3}],degree:'大成功',check:{name:'匕首攻击',die:20,modifier:5,total:25,dc:15},
    damage:6,text:'守卫受到 6 点伤害。',hp_before:12,hp_after:6,map:0,rule_ids:['pf2e:actions:abc']};
  const game={pf:{combat:{actors:{p1:{id:'p1',name:'青岑'}}},rule_names:{'pf2e:actions:abc':'打击'}}};
  const html=c.pfEvent({text:evil,event},game);
  for(const marker of ['DC 15','大成功','HP 12 → 6','D20 · 20','D4 · 3','核对裁定','pfNarration','&lt;img'])
    assert(html.includes(marker),marker);
  assert.doesNotMatch(html,/<img src=x/);
});
