'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const source = readFileSync(join(__dirname,'../web/ap_host.js'),'utf8');
const copy = value => JSON.parse(JSON.stringify(value));
const tick = () => new Promise(resolve=>setImmediate(resolve));

function workspace(){
  const panels=[], events=[], requests=[], saved=new Map();
  const root={focus(){},replaceChildren(view){this.notice=view;}};
  const nav={hidden:true}, field={};
  const state={agents:{A:{name:'甲',enabled:true,tableEligible:true,avatar:'v3',model:'secret-model'},
                       B:{name:'乙',enabled:true,tableEligible:false,instructions:'private-note'}},
    revision:1,tableSizes:{beacon:[2,3],millions:[3,4]},items:[{body:'private-chat'}]};
  const window={AgentBoardAfterparty:{mount(_,ports){
    const view={ports,ready:Promise.resolve(),destroy(){this.disposed=true;},
      invalidate(){this.refreshes=(this.refreshes||0)+1;return !this.typing;}};
    panels.push(view);
    return view;
  }}};
  const env={window,state,view:'card',agent:'A',chat:3,selected:{B:1},gameUI:{},pending:false,
    controlPending:false,cardSection:'bonds',location:{hash:''},isRendered:()=>true,
    document:{body:{classList:{add(){},remove(){}}},createElement:()=>({nodes:[],setAttribute(){},
      append(...nodes){this.nodes.push(...nodes);}})},
    $:s=>s==='#afterpartyPanel'?root:s==='#afterpartyNav'?nav:field,
    select(a,c,v){
      events.push(['navigate',a,c,v]);
      env.agent=a;env.chat=c;env.view=v;
    },
    localStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)},
    api:async(route,body)=>{
      requests.push([route,copy(body)]);
      return env.reply(route,body);
    },
    reply:()=>({ok:true,data:{}}),newRequestId:()=>String(requests.length+1),
    notify:s=>events.push(['message',s]),openAfterpartyReplay:x=>events.push(['replay',copy(x)]),
    prefillAfterpartyGame:x=>events.push(['lobby',copy(x)]),
    bondsUI:{locate:async x=>{events.push(['locate',copy(x)]);return true;}}};
  const host=vm.runInNewContext(source+'\nafterpartyHost',env,{filename:'ap_host.js'});
  const show=async target=>{
    host.open(target);
    host.sync(state);
    await tick();
    return panels.at(-1)?.ports;
  };
  return {host,env,state,nav,root,panels,events,requests,saved,show};
}

test('only the selected holder can request directional ratings, with no profile or chat in the panel',async()=>{
  const {show,nav,requests,state}=workspace();
  assert.equal(nav.hidden,false);
  const panel=await show({agent:'A',peer:'B',tab:'relations'});
  assert.deepEqual(copy(panel.members),[{id:'A',name:'甲',enabled:true,tableEligible:true,avatar:'v3'},
    {id:'B',name:'乙',enabled:true,tableEligible:false}]);
  assert.deepEqual(copy(panel.tableSizes),state.tableSizes);
  assert.doesNotMatch(JSON.stringify(panel),/secret-model|private-note|private-chat/);
  await panel.request({action:'relation.overview',payload:{owner:'A',peer:'B'}});
  await panel.request({action:'relation.timeline',payload:{owner:'B',peer:'A'}});
  await panel.request({action:'album.list'});
  assert.deepEqual(requests.map(([,r])=>r.card_owner),['A',undefined,undefined]);
});

test('acknowledgement retries bind request ids to the same verified round and refuse forged locators',async()=>{
  const {env,show,requests}=workspace();
  const candidate={room:17,round:2,game_type:'beacon',witnesses:['A','B'],body:'已核实的结算'};
  let sent=0;
  env.reply=(route,command)=>{
    if(route==='afterparty')return {ok:true,data:{options:[candidate],automatic:true}};
    if(!sent++)throw Error('transport');
    return {kind:'event',source:'game',origin:command.origin,id:41,rev:3};
  };
  const panel=await show({room:17,round:2,game_type:'beacon',tab:'invite'});
  assert.equal(panel.intent,'invite');
  assert.equal((await panel.confirmMemory({room:9,round:2})).ok,false);
  assert.equal(requests.length,1);
  assert.equal((await panel.confirmMemory({room:17,round:2})).ok,false);
  assert.equal(requests.length,1);
  const data={room:17,round:2,automation_rev:5,body:'not the source',witnesses:['B']};
  await assert.rejects(panel.confirmMemory(data),/transport/);
  assert.deepEqual(copy(await panel.confirmMemory(data)),{ok:true,data:{ref:{memory_id:41,rev:3}}});
  assert.deepEqual(requests[1],requests[2]);
  assert.deepEqual(requests[2][1],{agent:'A',action:'save',kind:'event',source:'game',
    origin:{room:17,round:2},body:candidate.body,request_id:'2',automation_rev:5});
});

test('the game memory shortcut finds an unsaved round and rejects stale spending consent',async()=>{
  const {env,show,requests}=workspace();
  const base={room:17,game_type:'beacon',witnesses:['A','B'],body:'公开结算'};
  const options=[{...base,round:1},{...base,round:2,ref:{memory_id:11,rev:1}}];
  env.reply=route=>{
    if(route==='afterparty')return {ok:true,data:{options,automatic:true}};
    throw Object.assign(Error('自动互动设置已变化，请核对用量后再记下。'),{status:409});
  };
  const panel=await show({room:17,round:2,game_type:'beacon',tab:'album',preferUnsaved:true});
  assert.equal(panel.candidate.round,1);
  assert.equal(panel.tab,'feed');
  for(const rev of [5,6]){
    const result=await panel.confirmMemory({room:17,round:1,automation_rev:rev});
    assert.equal(result.error.code,'conflict');
  }
  assert.notEqual(requests[1][1].request_id,requests[2][1].request_id);
  const exact=await show({room:17,round:2,game_type:'beacon'});
  assert.deepEqual(copy(exact.ref),{memory_id:11,rev:1});
});

test('the same owner directory can resume unsent text in memory only',async()=>{
  const {host,env,state,show,saved}=workspace();
  const first=await show({});
  first.draftStore.set('feed:new',{draft:{text:'待发送内容'}});
  host.close();
  env.view='room';
  const next=await show({});
  assert.equal(next.draftStore.get('feed:new').draft.text,'待发送内容');
  assert.equal(saved.size,0);
  host.close();
  state.agents.A.avatar='new-photo';
  state.agents.B.portrait='changed';
  const refreshed=await show({});
  assert.equal(refreshed.draftStore.get('feed:new')?.draft.text,'待发送内容');
  host.close();
  env.view='card';
  state.agents.B.enabled=false;
  const changed=await show({});
  assert.equal(changed.draftStore.size,0);
});

test('only a dispatched draft write can deliver a late acknowledgement to a closed panel',async()=>{
  for(const action of ['feed.reply','feed.post','interview.prepare','feed.list','invite.accept']){
    const {env,show,host,requests}=workspace();
    const panel=await show({});
    let release;
    env.reply=()=>new Promise(resolve=>{release=resolve;});
    const command={action,request_id:'posted'};
    const result=panel.request(command);
    host.close();
    const response={ok:true,data:{id:11,rev:1,replayed:false}};
    release(response);
    if(['feed.reply','feed.post','interview.prepare'].includes(action)){
      assert.deepEqual(copy(await result),response);
    }else assert.equal((await result).ok,false);
    assert.equal((await panel.request(command)).ok,false);
    assert.equal(requests.length,1);
  }
});

test('a different panel tab cancels a delayed source lookup within the same host mount',async()=>{
  const {env,show,events}=workspace();
  const panel=await show({});
  const ref={memory_id:41,rev:3};
  let release,current=true;
  env.reply=()=>new Promise(resolve=>{release=resolve;});
  const delayed=panel.openSource({ref},()=>current);
  current=false;
  const receipt={ok:true,data:{room:2,rounds:[{round:1,ref}]}};
  release(receipt);
  assert.equal((await delayed).ok,false);
  assert.equal(events.filter(e=>e[0]==='replay').length,0);
  const live=panel.openSource({ref},()=>true);
  release(receipt);
  assert.equal((await live).ok,true);
  assert.equal(events.filter(e=>e[0]==='replay').length,1);
});

test('a replaced mount cancels late candidate and replay reads and all its navigation callbacks',async()=>{
  const {env,show,host,events,panels,requests}=workspace();
  let finish;
  env.reply=()=>new Promise(resolve=>{finish=resolve;});
  await show({room:2,round:1});
  host.close();
  finish({ok:true,data:{options:[{room:2,round:1}]}});
  await tick();
  assert.equal(panels.length,0);
  const panel=await show({});
  const old=panel.openSource({ref:{memory_id:41,rev:3}});
  host.close();
  env.view='room';
  finish({ok:true,data:{room:2,rounds:[{round:1,ref:{memory_id:41,rev:3}}]}});
  assert.equal((await old).ok,false);
  assert.equal((await panel.request({action:'feed.list'})).ok,false);
  assert.equal(requests.length,2);
  const count=events.length;
  assert.equal((await panel.openCard({member:'A'})).ok,false);
  assert.equal((await panel.openRoom({topic:5})).ok,false);
  assert.equal((await panel.prefillGame({members:['A'],guests:0},{id:1,rev:2})).ok,false);
  assert.equal(events.length,count);
});

test('a valid invitation transfers only public rules, an unused guest slot and the invitation receipt',async()=>{
  const {events,show,requests}=workspace();
  const panel=await show({tab:'invites'});
  const config={game_type:'beacon',host:true,members:['A'],guests:1,options:{},guest_key:'never',
    ref:{memory_id:2,rev:7},reason:'do not forward',thought:'old choice'};
  assert.equal((await panel.prefillGame(config,{id:5,rev:3})).ok,true);
  assert.deepEqual(events.at(-1),['lobby',{game_type:'beacon',seats:[null,{agent:'A'},{}],
    options:{},invite:{id:5,rev:3}}]);
  assert.equal(requests.length,0);
});

test('pending input delays background refresh, and a changed member directory destroys the previous view',async()=>{
  const {host,show,panels,state,saved}=workspace();
  const first=await show({});
  first.setExpressions(false);
  assert.equal(saved.get('agentboard.afterparty.expressions'),'off');
  panels[0].typing=true;
  state.revision++;
  host.sync(state);
  panels[0].typing=false;
  host.sync(state);
  host.sync(state);
  assert.equal(panels[0].refreshes,2);
  state.agents.A.enabled=false;
  host.sync(state);
  await tick();
  assert.equal(panels[0].disposed,true);
  assert.equal(panels[1].ports.expressions,false);
  assert.equal(panels[1].ports.members[0].enabled,false);
  assert.equal((await first.request({action:'feed.list'})).ok,false);
});
