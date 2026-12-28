// Run the game picker and guest avatar renderer against an in-memory catalog.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const noop = ()=>{};
const source = name=>readFileSync(join(__dirname, '../web/'+name+'.js'), 'utf8');
const esc = s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');

function host(...ids) {
  const elements = new Map(), requests = [];
  const agents = Object.fromEntries(ids.map(id=>[id,{enabled:true,provider:'openai'}]));
  agents.Spectator = {enabled:true,provider:'other'};
  function $(key) {
    if(!elements.has(key))elements.set(key,{addEventListener:noop});
    return elements.get(key);
  }
  const ctx=vm.createContext({
    $,esc,icon:()=>'',URLSearchParams,guestOptions:()=>[['guest:one','在线朋友']],
    state:{agents,table:{online:{members:[{id:'one',name:'朋友',live:true}]}}},
    async api(path){
      if(path.startsWith('game?'))return ctx.state.table;
      requests.push(path);
      assert.equal(path,'game-catalog');
      const players=ids.filter(id=>agents[id].enabled&&agents[id].provider==='openai'&&agents[id].tableEligible!==false)
        .map(id=>({id,name:agents[id].name||id,avatar:agents[id].avatar||'',enabled:true}));
      return {games:[{key:'wolf',name:'狼人杀',sizes:[9],default:9,players}]};
    }
  });
  vm.runInContext(source('games'),ctx);
  const run=code=>vm.runInContext(code,ctx);
  async function load(){
    const {catalog}=await ctx.gameState(agents);
    ctx.registerGameTypes(catalog.games,catalog.campaigns);
  }
  return {agents,requests,run,load};
}

test('member choices use explicit IDs even when they resemble control or guest values',async()=>{
  const ids=['guest:one','member:demo','empty','mixed','Alpha','__proto__'];
  const {run,load}=host(...ids);
  await load();
  run("gameUI.seats=[null,'guest:one','empty',...gamePlayers()]");
  assert.deepEqual(JSON.parse(run("JSON.stringify(gameUI.seats.filter(k=>k!=='empty').map(seatRequest))")),
    [null,'guest:one',...ids.map(agent=>({agent}))]);
  const html=run('setupForm()');
  assert.ok(html.includes('value="guest:one"')&&html.includes('value="member:guest:one"'));
  assert.doesNotMatch(html,/Spectator|图鉴|实例|换一批|模型分配/);
});

test('the lobby escapes member names and refreshes on renaming or eligibility changes',async()=>{
  const id='长名字测试"<img>是否安全';
  const {agents,requests,run,load}=host(id,'Beta');
  await load();
  await load();
  assert.deepEqual(requests,['game-catalog']);
  run('dealSeats(9)');
  const html=run('setupForm()');
  assert.ok(html.includes(esc(id)));
  assert.ok(!html.includes(id));
  agents.Beta.name='改名';
  await load();
  assert.match(run('setupForm()'),/改名/);
  agents.Beta.enabled=false;
  await load();
  assert.deepEqual(Array.from(run('gamePlayers()')),['member:'+id]);
  agents[id].provider='other';
  await load();
  assert.deepEqual(Array.from(run('gamePlayers()')),[]);
  assert.match(run('setupForm()'),/还缺/);
});

test('guest faces never fetch local, old or foreign artwork',()=>{
  const element={addEventListener:noop};
  const ctx=vm.createContext({
    location:{protocol:'https:',hash:'#back-'+'0'.repeat(43)},
    crypto:require('node:crypto').webcrypto,window:element,document:{addEventListener:noop,querySelector:()=>element,body:{}}
  });
  vm.runInContext(source('player'),ctx);
  const face=vm.runInContext('(game_type,instance)=>{data={game:{game_type}};return face({agent:true,id:1,instance})}',ctx);
  const suffix='_'+'a'.repeat(64);
  for(const [type,base] of [['wolf','dragon12'],['millions','m_fish08'],['beacon','b_dragon06']]){
    for(const key of [base,base+suffix]){
      assert.doesNotMatch(face(type,key),/src=|<img|\.jpg|avatar/);
    }
  }
  for (const key of ['../dragon01','b_dragon07','b_dragon06.jpg','b_dragon06'+suffix.slice(1),
                     'b_dragon06'+suffix+'x','m_fish08'+suffix,'fish01','b_dragon06" onerror="x']) {
    assert.ok(!face('beacon',key).includes('<img'));
  }
});

test('the catalog refreshes in both directions on a host eligibility change', async()=>{
  const {agents,requests,run,load}=host('member');
  for(const allowed of [false,true,false]){
    agents.member.tableEligible=allowed;
    await load();
    await load();
    assert.deepEqual(Array.from(run('gamePlayers()')),allowed?['member:member']:[]);
  }
  assert.deepEqual(requests,['game-catalog','game-catalog','game-catalog']);
});
