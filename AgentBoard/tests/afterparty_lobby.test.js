'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const noop=()=>{};
const plain=data=>JSON.parse(JSON.stringify(data));
const tick=()=>new Promise(setImmediate);
const scripts=['games','online','cast','millions','beacon'].map(name=>
  new vm.Script(readFileSync(join(__dirname,'../web/'+name+'.js'),'utf8'),{filename:name+'.js'}));

function lobby(count=2){
  const posts=[],notices=[],events={},nodes=new Map(),routes=[];
  let seq=0;
  const players=Array.from({length:count},(_,i)=>({id:'m'+i,name:'同伴',enabled:true,avatar:''}));
  const games=[['wolf',[9,10,12]],['beacon',[2,3,4,5,6]],['millions',[3,4,5,6,7,8]]]
    .map(([key,sizes])=>({key,name:key,sizes,default:sizes[0],players}));
  const table={catalog:{games},room:7,current:7,game:null,rooms:[],online:{phase:'ready',members:[]}};
  const state={agents:Object.fromEntries(players.map(p=>[p.id,p])),table};
  function $(selector){
    if(selector==='#playMove')return null;
    if(!nodes.has(selector))nodes.set(selector,{
      dataset:{},classList:{add:noop,remove:noop},querySelector:$,
      scrollIntoView:noop,focus:noop,replaceChildren(){this.innerHTML=''},
      addEventListener(type,fn){if(selector==='#gameView')(events[type]??=[]).push(fn)}
    });
    return nodes.get(selector);
  }
  const ctx=vm.createContext({
    $,state,agent:'m0',chat:0,pending:false,stamp:'',URLSearchParams,
    notify:value=>notices.push(value),icon:()=>'',esc:v=>String(v??'').replaceAll('<','&lt;'),
    openAfterparty:options=>routes.push(plain(options)),
    newRequestId:()=>String(++seq).padStart(32,'0'),
    async api(path,data){assert.equal(path,'game');posts.push(plain(data));throw Error('网络中断')},
    async refresh(){show({...state.table})},
    async select(_agent,_chat,view){assert.equal(view,'games');ctx.renderGames()}
  });
  for(const script of scripts)script.runInContext(ctx);
  const ui=vm.runInContext('gameUI',ctx);
  function show(next=state.table){state.table=next;ctx.renderGames()}
  function click(game,extra={}){
    const button={dataset:{game,...extra}};
    for(const fn of events.click)fn({target:{closest:s=>s==='button'?button:null}});
  }
  function seat(i,value){
    for(const fn of events.change)fn({target:{dataset:{seat:String(i)},value,matches:()=>false}});
  }
  show();
  return {ctx,ui,state,posts,notices,routes,show,click,seat,html:()=>$('#gameView').innerHTML};
}

test('missing seats are explicit, occupied members disabled and duplicate changes rejected',()=>{
  const h=lobby();
  h.click('setup',{type:'wolf'});
  assert.match(h.html(),/还缺 6 位/);
  assert.match(h.html(),/data-game="create"[^>]*disabled/);
  assert.match(h.html(),/value="member:m0" disabled/);
  assert.match(h.html(),/同伴 · 成员 1/);
  h.seat(3,'member:m0');
  assert.equal(h.ui.seats[3],'empty');
  h.click('create');
  assert.equal(h.posts.length,0);
  h.click('setup',{type:'beacon'});
  h.click('watch');
  assert.deepEqual(plain(h.ui.seats),['member:m1','member:m0']);
  h.ctx.resizeTable(6);
  assert.equal(h.ui.seats.filter(k=>k==='empty').length,4);
  h.ctx.toggleHost(true);
  assert.equal(h.ui.seats.filter(k=>k===null).length,1);
  assert.equal(h.ui.seats.filter(k=>k==='empty').length,3);
});

test('twelve mixed seats, removal of a guest and an unavailable member never clone or auto-pay',async()=>{
  const h=lobby(9);
  const friends=[1,2].map(id=>({id:'p'+id,name:'朋友'+id,live:true,ready:true}));
  h.state.table.online.members=friends;
  h.ui.social=true;
  h.click('setup',{type:'wolf'});
  h.ctx.resizeTable(12);
  assert.equal(h.ctx.assignGuests(),0);
  h.show();
  assert.equal(h.ctx.seatProblem(),'');
  h.click('create');
  h.click('create');
  await tick();
  assert.equal(h.posts.length,1);
  assert.equal(h.posts[0].social,false);
  assert.deepEqual(h.posts[0].seats,[null,...Array.from({length:9},(_,i)=>({agent:'m'+i})),'guest:p1','guest:p2']);
  friends[0].live=false;
  h.show();
  assert.match(h.html(),/等待重连/);
  assert.match(h.html(),/还缺 1 位/);
  h.state.table.online.members=[];
  h.state.agents.m1.tableEligible=false;
  h.show();
  assert.match(h.html(),/还缺 3 位/);
});

test('invitation only prefills, strips private context and never reuses a previous guest session',async()=>{
  const h=lobby();
  h.ui.god=true;
  await h.ctx.prefillAfterpartyGame({game_type:'beacon',seats:[null,{agent:'m0',secret:'fixture-private-payload'},'guest:old','m1'],
    invite:{id:23,rev:2,body:'old body'}});
  assert.equal(h.posts.length,0);
  assert.equal(h.ui.god,false);
  assert.deepEqual(plain(h.ui.seats),[null,'member:m0','empty','member:m1']);
  assert.doesNotMatch(h.html(),/old body|fixture-private-payload|guest:old/);
  h.ctx.resizeTable(3);
  h.seat(2,'member:m1');
  h.ui.social=true;
  await h.ctx.createTable();
  const first=h.posts[0];
  assert.deepEqual(first,{action:'new',game_type:'beacon',current:7,host_name:'',social:true,request_id:first.request_id,
    seats:[null,{agent:'m0'},{agent:'m1'}],invite:{id:23,rev:2}});
  assert.match(first.request_id,/^[a-f0-9]{32}$/);
  await h.ctx.createTable();
  assert.deepEqual(h.posts[1],first);
  h.ui.social=false;
  await h.ctx.createTable();
  assert.notEqual(h.posts[2].request_id,first.request_id);
  h.click('lobby');
  await tick();
  assert.equal(h.ui.invite,null);
});

test('a busy room keeps the invitation unconsumed and invalid seats require explicit replacement',async()=>{
  const h=lobby();
  h.state.table.rooms=[{id:7,status:'playing',game_type:'beacon',size:3}];
  h.ctx.when=()=>'-';
  await h.ctx.prefillAfterpartyGame({game_type:'beacon',seats:['m0','m0','missing'],invite:{id:5,rev:1}});
  assert.match(h.html(),/返回房间/);
  assert.doesNotMatch(h.html(),/data-game="create"/);
  assert.equal(h.posts.length,0);
  h.state.table.rooms[0].status='ended';
  h.show();
  assert.match(h.html(),/还缺 2 位/);
  assert.deepEqual(plain(h.ui.invite),{id:5,rev:1});
});

test('all-human tables admit no member IDs or AI charges',()=>{
  const h=lobby(0);
  h.state.table.online.members=[{id:'friend',name:'海风',live:true,ready:true}];
  h.click('setup',{type:'beacon'});
  h.ctx.assignGuests();
  h.show();
  assert.match(h.html(),/全真人对局，不调用模型/);
  h.ui.hostName='海风';
  assert.match(h.ctx.seatProblem(),/重名/);
  h.ui.hostName='法官';
  assert.match(h.ctx.seatProblem(),/保留/);
  h.ui.hostName='雾';
  assert.equal(h.ctx.seatProblem(),'');
});

test('a late directory cannot overwrite the latest binding or poison a retry',async()=>{
  const h=lobby(2),catalog=h.state.table.catalog;
  let resolve;
  h.ctx.api=path=>path==='game-catalog'?new Promise(ok=>{resolve=ok}):Promise.resolve(h.state.table);
  const first=h.ctx.gameState({m0:{enabled:true,tableEligible:true}});
  const next={m0:{enabled:true,tableEligible:false}};
  h.ctx.api=async path=>path==='game-catalog'?{games:catalog.games.map(g=>({...g,players:[]}))}:h.state.table;
  h.show(await h.ctx.gameState(next));
  resolve(catalog);
  await first;
  h.show(await h.ctx.gameState(next));
  assert.deepEqual(plain(vm.runInContext('gamePlayers()',h.ctx)),[]);
});

function finishedWolf(){
  const h=lobby();
  const players=[{id:1,agent:'m0',name:'同伴',alive:true},{id:2,agent:'m1',name:'同伴',alive:true}];
  h.state.table.game={status:'ended',game_type:'wolf',players,logs:[],result:'结束',rev:5};
  h.state.table.reviews=[{room:7,agent:'m0',rev:2,round:1,body:'<建议>'},
    {room:8,agent:'m1',rev:1,round:1,body:'别处内容'}];
  Object.assign(h.ui,{room:7,page:'room'});
  h.show();
  return h;
}

test('only the chosen review revision is submitted and retries carry only its receipt',async()=>{
  const h=finishedWolf();
  assert.match(h.html(),/1 号 · 同伴/);
  assert.match(h.html(),/&lt;建议>/);
  assert.doesNotMatch(h.html(),/<建议>|别处内容/);
  assert.equal(h.posts.length,0);
  const button={room:'7',seatId:'1',version:'2'};
  for(const change of [{room:'8'},{seatId:'2'},{version:'3'}]){
    h.click('confirm_review',{...button,...change});
  }
  assert.equal(h.posts.length,0);
  h.click('confirm_review',button);
  h.click('confirm_review',button);
  await tick();
  assert.equal(h.posts.length,1);
  const first=h.posts[0];
  assert.deepEqual(first,{room:7,agent:'m0',action:'confirm_review',rev:2,request_id:first.request_id});
  assert.match(first.request_id,/^[a-f0-9]{32}$/);
  h.click('confirm_review',button);
  await tick();
  assert.deepEqual(h.posts[1],first);
  h.state.table.reviews[0].rev++;
  h.show();
  h.click('confirm_review',button);
  assert.equal(h.posts.length,2);
  h.click('confirm_review',{...button,version:'3'});
  await tick();
  assert.notEqual(h.posts[2].request_id,first.request_id);
});

test('after-table actions pass a public reference only, and one distinct member cannot be a group',()=>{
  const h=finishedWolf();
  for(const intent of ['chat','interview','album','invite']){
    h.click(intent);
    const common={room:7,round:1,game_type:'wolf'};
    assert.deepEqual(h.routes.at(-1),['chat','interview'].includes(intent)?
      {...common,tab:'interview',intent}:{...common,tab:intent});
  }
  h.state.table.game.players[1].agent='m0';
  h.show();
  assert.match(h.html(),/至少两位不同/);
  assert.doesNotMatch(h.html(),/data-game="interview"/);
});

test('replay defaults to the source type, disables omniscience even in the current room and rejects stale sources',async()=>{
  const h=finishedWolf();
  Object.assign(h.ui,{god:true,channel:'dm'});
  await h.ctx.openAfterpartyReplay({room:7,round:1});
  assert.equal(h.ui.god,false);
  assert.equal(h.ui.channel,'public');
  assert.equal(h.ui.page,'room');
  await h.ctx.openAfterpartyReplay({room:8,round:1});
  assert.equal(h.ui.page,'lobby');
  assert.match(h.notices.at(-1),/公开结算/);
  await h.ctx.openAfterpartyReplay({room:7,round:1,game_type:'beacon'});
  assert.equal(h.ui.page,'lobby');
});

test('an invitation restores its public options and original seats without consuming it',async()=>{
  const h=lobby(10),invite={id:12,rev:2};
  const seats=[null,...Array.from({length:8},(_,i)=>({agent:'m'+i}))];
  await h.ctx.prefillAfterpartyGame({game_type:'wolf',seats,invite,
    options:{win:'屠城',sheriff:true,no_repeat:true,social:true,body:'私人说明'}});
  assert.equal(h.ui.win,'屠城');
  assert.equal(h.ui.chief,true);
  assert.equal(h.ui.noRepeat,false);
  assert.equal(h.ui.social,false);
  assert.match(h.html(),/id="inviteGame"/);
  assert.doesNotMatch(h.html(),/私人说明/);
  h.click('setup',{type:'beacon'});
  h.ctx.resizeTable(4);
  assert.equal(h.ui.seats.length,4);
  assert.deepEqual(plain(h.ui.invite),invite);
  assert.equal(h.posts.length,0);
  h.click('restore_invite');
  assert.equal(h.ui.gameType,'wolf');
  assert.equal(h.ui.seats.length,9);
  await h.ctx.createTable();
  assert.deepEqual(h.posts[0].invite,invite);
  assert.deepEqual(h.posts[0].seats,seats);
  assert.equal(h.posts[0].win,'屠城');
  assert.equal(h.posts[0].sheriff,true);
  assert.equal(h.posts[0].no_repeat,undefined);
  assert.equal(h.posts[0].social,false);
});

test('only applicable Boolean rule values reach a fresh auction invite',async()=>{
  const h=lobby(),invite={id:11,rev:4},seats=[null,'m0','m1'];
  for(const [options,expected] of [
    [{no_repeat:true,random_leader:false,win:'屠城',social:true},[true,false]],
    [{no_repeat:'false',random_leader:0},[false,true]],
    [null,[false,true]]]){
    await h.ctx.prefillAfterpartyGame({game_type:'millions',seats,invite,options});
    assert.equal(h.ui.win,'屠边');
    await h.ctx.createTable();
    const request=h.posts.at(-1);
    assert.deepEqual([request.no_repeat,request.random_leader],expected);
    assert.equal(request.social,false);
    assert.equal(request.win,undefined);
  }
});

test('switching to an ineligible layout withdraws consent until it is explicitly restored',()=>{
  const h=lobby(2);
  h.click('setup',{type:'beacon'});
  h.click('watch');
  h.ui.social=true;
  h.click('human');
  assert.equal(h.ui.social,false);
  h.click('watch');
  assert.doesNotMatch(h.html(),/id="gameSocial"[^>]*checked/);
  h.ui.social=true;
  h.click('lobby');
  assert.equal(h.ui.social,false);
});

test('an ended table cannot inherit a current photo or a guest connection by seat number',()=>{
  const h=finishedWolf();
  h.state.agents.m0.avatar='new-photo';
  h.ctx.robot=()=>'<img src="/current-only">';
  h.state.table.online.members=[{seat:1,id:'guest1',live:true,name:'旧友'}];
  h.show();
  assert.doesNotMatch(h.html(),/current-only|presence live|管理联机玩家/);
  h.state.table.game.status='playing';
  h.state.table.game.result='';
  h.state.table.current=8;
  h.show();
  assert.doesNotMatch(h.html(),/current-only|presence live|管理联机玩家/);
  h.state.table.current=7;
  h.show();
  assert.match(h.html(),/current-only/);
  assert.match(h.html(),/presence live/);
  assert.match(h.html(),/管理联机玩家/);
});

test('an old host keeps campaign links, rules and historical tables without registering its cast',async()=>{
  for(const empty of [false,true]){
    const h=lobby(),visited=[];
    h.ctx.when=()=>'-';
    h.ctx.document={head:{querySelector:()=>null}};
    h.state.table.online.members=[{id:'oldguest',name:'客人',live:true}];
    const games=h.state.table.catalog.games.map(g=>({...g,name:g.key==='beacon'?'灯塔接力':g.name,
      players:empty?[]:[{agent:'m0',id:'retired',name:'旧人物'}]}));
    const campaigns=[{key:'trpg',mode:'campaign',page:'/trpg',sizes:[1,2,3],default:2,
      name:'轻量跑团',genre:'冒险',description:'独立存档'}];
    const rooms=[{id:7,status:'ended',size:4,game_type:'beacon',result:'点灯完成'}];
    h.ctx.api=async path=>{
      visited.push(path);
      return path==='game-catalog'?{games,campaigns}:{...h.state.table,rooms};
    };
    h.show(await h.ctx.gameState({}));
    assert.equal(h.state.table.catalog.legacy,true);
    assert.match(h.html(),/href="\/trpg#shelf"/);
    assert.match(h.html(),/data-game="open" data-id="7"[^>]*>.*灯塔接力/);
    assert.match(h.html(),/data-game="rules" data-type="beacon"/);
    assert.doesNotMatch(JSON.stringify(h.state.table.catalog),/retired|旧人物/);
    assert.doesNotMatch(h.html(),/报名下一局|待报名/);
    h.click('setup',{type:'beacon'});
    assert.doesNotMatch(h.html(),/data-game="create"/);
    assert.deepEqual(visited,['game?room=0&god=0','game-catalog']);
  }
});

test('a live guest who has not signed up cannot be assigned or carried over by an invite',async()=>{
  const h=lobby(0);
  const guest={id:'f1',name:'潮',live:true,ready:false};
  h.state.table.online.members=[guest];
  await h.ctx.prefillAfterpartyGame({game_type:'beacon',seats:[null,{}],invite:{id:4,rev:1}});
  h.ctx.assignGuests();
  assert.deepEqual(plain(h.ui.seats),[null,'empty']);
  assert.match(h.html(),/待报名/);
  assert.match(h.html(),/value="guest:f1" disabled/);
  assert.match(h.html(),/data-game="create"[^>]*disabled/);
  guest.ready=true;
  h.show();
  h.ctx.assignGuests();
  h.show();
  assert.equal(h.ctx.seatProblem(),'');
  guest.ready=false;
  h.show();
  h.click('create');
  assert.equal(h.posts.length,0);
  assert.match(h.html(),/还缺 1 位/);
  assert.deepEqual(plain(h.ui.invite),{id:4,rev:1});
});
