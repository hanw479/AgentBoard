'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const noop = () => {};
const flush = () => new Promise(resolve => setImmediate(resolve));
const script = file => new vm.Script(readFileSync(join(__dirname, '../web', file), 'utf8'), {filename:file});
const network = {provider:'localrun', previousProvider:'cloudflare', changedAt:1751000045000,
  pendingSeats:[2, 3], receiptAt:1751000000000};
const receiptTime = new Date(network.receiptAt).toTimeString().slice(0,8);

test('host sees route changes, pending seats and the last accepted action after a disconnect', () => {
  const online = {network, phase:'ready', mode:'auto', provider:'localrun', locked:true, reconnect:true,
    lines:[{name:'localrun', ms:53, state:'ready'}], members:[{name:'甲', seat:1, id:'a', live:true, ms:80,
      receiptAt:network.receiptAt}, {name:'乙', seat:2, id:'b', live:false}, {name:'丙', seat:3, id:'c', live:false}]};
  const state = vm.createContext({state:{table:{online}}, gameEl:{addEventListener:noop},
    $:noop, esc:String, icon:() => ''});
  script('online.js').runInContext(state);
  const panel = state.onlinePanel();
  assert.match(panel, /Cloudflare.*localhost\.run/);
  assert.match(panel, /待重连.*2、3/);
  assert.ok(panel.includes(receiptTime));
  assert.match(state.networkSummary(), /待重连.*2、3/);
  assert.ok(state.networkSummary().includes(receiptTime));
  online.phase = 'failed';
  assert.match(state.onlinePanel(), /待重连.*2、3/);
});

// The real player script owns request arbitration, seat drafts and rendering.
// This fixture replaces only DOM elements, transport and timeouts.
function client({hash="",seat=""}={}) {
  const pending = [], store = new Map(), nodes = new Map(), handlers = {};
  if(seat)store.set("seat",seat);
  const find = s => nodes.get(s) || null;
  const add = (s, props={}) => {
    const node = {id:s.slice(1), textContent:'', value:'', disabled:false, focus:noop, ...props};
    nodes.set(s, node);
    return node;
  };
  for (const key of ['network','brand','notice','mind-done','mind-cancel','mind-reset','diagnose',
       'network-info','connection-close']) add('#'+key);
  add('#mind-fields',{replaceChildren:noop});
  for (const key of ['mind','connection']) add('#'+key,{open:false, showModal(){this.open=true},close(){this.open=false}});
  add('meta[name="theme-color"]');
  const app=add('#app',{querySelector:find});
  Object.defineProperty(app,'innerHTML',{
    get(){return this.html},
    set(html){
      this.html=html;
      if(html.includes('id="join"'))add('#join');else nodes.delete('#join');
      for(const s of ['#act','#list','#picker','#mind-label','#edit-mind','#auto-reject',
          '#act textarea','#act select','form button.primary','#replay-round','#replay-seat'])nodes.delete(s);
      for(const id of ['auto-reject','replay-round','replay-seat'])if(html.includes('id="'+id+'"'))add('#'+id);
      if(html.includes('id="list"'))add('#list',{scrollHeight:2,clientHeight:1,scrollTop:0,querySelectorAll:()=>[]});
      if(!html.includes('id="act"'))return;
      const submit=add('form button.primary'),elements=[submit,add('#edit-mind')];
      if(html.includes('<textarea'))elements.push(add('#act textarea'));
      if(html.includes('<select'))elements.push(add('#act select'));
      if(html.includes('id="picker"'))add('#picker',{querySelectorAll:()=>[]});
      add('#mind-label');
      add('#act',{elements,setAttribute:noop,querySelector:s=>s==='.primary'?submit:find('#act '+s)});
    }
  });
  const document={body:{},querySelector:find,addEventListener:noop};
  let nonce=0;
  const state = vm.createContext({document,window:{addEventListener:(k,f)=>{handlers[k]=f}},
    location:{protocol:'http:',hash}, history:{replaceState:noop},
    crypto:{getRandomValues:x=>x.fill(++nonce)}, AbortController, setTimeout:(fn,ms)=>{if(ms===900||ms===1800)queueMicrotask(fn)}, clearTimeout:noop,
    performance:{now:()=>50}, sessionStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},
    fetch:(url,options)=>new Promise((resolve,reject)=>pending.push({
      url, body:JSON.parse(options.body), signal:options.signal, headers:options.headers,
      lost(){reject(Error('offline'));return flush()},
      reply(data,status=200){
        resolve({ok:status===200,status,headers:{get:()=>'application/json'},json:async()=>data});
        return flush();
      }
    }))});
  script('player.js').runInContext(state);
  const take = url => {const job=pending.shift();assert.equal(job?.url,url);return job};
  const tab = channel => app.onclick({target:{closest:()=>({dataset:{channel}})}});
  const pick = value => find('#picker').onclick({target:{closest:()=>({dataset:{field:'mode'},value})}});
  const edit = text => {const e=find('#act textarea');e.value=text;e.oninput()};
  const submit = () => find('#act').onsubmit({preventDefault:noop});
  return {state,find,app,take,tab,submit,edit,pick,handlers,pending,store,document};
}
function snapshot(kind='beacon',op='talk') {
  const beacon=kind==='beacon';
  const options=op==='talk'?{say:'发送'}:op==='contribute'?{power:'供能 · 2 点',focus:'校光 · 1 点'}:
    {accept:'接受买退',reject:'拒绝并留场'};
  const players=[{id:1,name:'甲',alive:true,specialty:'power',choice:'',cash:5},
    {id:2,name:'海鸥',alive:true,agent:true,instance:beacon?'b_fish01':'m_fish01',cash:5}];
  const game={game_type:kind,me:1,rev:3,round:1,day:1,rounds:beacon?3:6,leader:1,actor:1,players,
    station:{name:'潮汐礁',power:2,focus:1},lit:0,goal:2,ledger:[],counts:{},status:'playing',
    my_mind:{note:'只有我能看到',reads:[]},period:op==='talk'?'公开协商':'秘密贡献',result:'',
    logs:[{ch:'public',author:2,text:'我来补位',day:1},{ch:'dm',to:1,text:'私信内容',day:1}],
    action:{id:1,op,turn_key:'turn-'+op,options,speech:op!=='contribute',title:op}};
  if(!beacon)Object.assign(game,{preference:{round:1,enabled:false,ceiling:2,version:4},
    offer:{from:2,to:1,amount:2},contract:{name:'合约',pool:6},roles:{}});
  return {name:'甲',room:6,draftId:'abc',game,network,version:'6:1:3:2:2'};
}

test('a reclaim link never polls an old seat before the player opts in',()=>{
 const p=client({hash:'#back-'+'b'.repeat(43),seat:'old-seat'});
 p.handlers.online();
 p.handlers.pageshow({persisted:true});
 p.find('#network').onclick();
 assert.equal(p.pending.length,0);
});
for(const reclaim of [false,true])test('lost '+(reclaim?'reclaim':'join')+' retries the same join on manual sync and network return',async()=>{
 const ticket='b'.repeat(43);
 const p=client({hash:'#'+(reclaim?'back-':'')+ticket,seat:reclaim?'old-seat':''});
 if(!reclaim)await p.take('/poll').reply({error:'等待加入'},401);
 p.find('#join').onsubmit({preventDefault:noop,target:{elements:reclaim?{}:{nick:{value:'风铃'}}}});
 let first;
 async function fail(){
    for(let i=0;i<3;i++){
       const req=p.take('/join');
       if(!first)first=req.body;
       assert.deepEqual(req.body,first);
       await req.lost();
    }
    assert.equal(p.pending.length,0);
    assert.match(p.find('#network').textContent,/点此重试/);
 }
 await fail();
 assert.equal(first.invite,ticket);
 assert.match(first.joinId,/^[a-f0-9]{48}$/);
 p.find('#network').onclick();
 await fail();
 p.handlers.online();
 const retried=p.take('/join');
 assert.deepEqual(retried.body,first);
 await retried.reply({...snapshot(),session:'new-seat'});
 assert.equal(p.store.get('seat'),'new-seat');
 p.handlers.online();
 const poll=p.take('/poll');
 assert.equal(poll.headers['X-Seat'],'new-seat');
 assert.ok(!('invite' in poll.body));
});

test('diagnostics report the last confirmed move during offline retries without exposing session data', async () => {
  const p=client();
  await p.take('/poll').reply({...snapshot(),session:'hidden-seat'});
  assert.equal(typeof p.find('#diagnose').onclick,'function');
  p.find('#diagnose').onclick();
  assert.equal(p.find('#connection').open,true);
  const info=p.find('#network-info');
  assert.match(info.textContent,/Cloudflare.*localhost\.run/);
  assert.match(info.textContent,/待重连.*2、3/);
  assert.ok(info.textContent.includes(receiptTime));
  assert.doesNotMatch(info.textContent,/hidden-seat|abc/);
  p.find('#network').onclick();
  const offline=p.take('/poll');
  await offline.lost();
  assert.match(info.textContent,/连接中断/);
  assert.ok(info.textContent.includes(receiptTime));
  p.handlers.online();
  const poll=p.take('/poll');
  assert.equal(poll.headers['X-Seat'],'hidden-seat');
  await poll.reply({same:true});
  assert.ok(info.textContent.includes(receiptTime));
  assert.doesNotMatch(info.textContent,/连接中断/);
  p.find('#connection-close').onclick();
  assert.equal(p.find('#connection').open,false);
});

test('beacon speech is required, persists across tab changes and sends only this seat’s edits', async () => {
  const p=client();
  await p.take('/poll').reply(snapshot());
  assert.match(p.document.title,/灯塔接力/);
  assert.match(p.app.innerHTML,/潮汐礁/);
  assert.match(p.app.innerHTML,/供能 2 点/);
  assert.match(p.app.innerHTML,/校光 1 点/);
  assert.doesNotMatch(p.app.innerHTML,/<img|\.jpg|\/api\/avatar|afterparty/);
  assert.match(p.app.innerHTML,/class="face seat-2"/);
  assert.doesNotMatch(p.app.innerHTML,/私信内容|狼人杀/);
  p.edit('    ');
  p.submit();
  assert.equal(p.pending.length,0);
  p.edit('我负责供能');
  p.tab('seats');
  assert.match(p.app.innerHTML,/只有我能看到/);
  assert.match(p.app.innerHTML,/已发言/);
  assert.equal(p.find('#act textarea').value,'我负责供能');
  p.find('#edit-mind').onclick();
  assert.match(p.find('#mind-fields').innerHTML,/协作/);
  p.find('#mind-fields').oninput({target:{value:'等待队友',dataset:{edit:'note'},setCustomValidity:noop}});
  p.find('#mind-done').onclick();
  p.submit();
  const job=p.take('/move');
  assert.equal(job.body.text,'我负责供能');
  assert.equal(job.body.choice,'say');
  assert.equal(job.body.note,'等待队友');
  assert.match(job.body.moveId,/^[a-f0-9]{32}$/);
  const next=snapshot('beacon','contribute');
  next.game.rev++;
  await job.reply({...next,confirmed:job.body.moveId});
  assert.equal(p.find('#act textarea'),null);
  assert.match(p.find('#picker').innerHTML,/校光 · 1 点/);
  p.submit();
  assert.equal(p.pending.length,0);
  p.pick('focus');
  p.submit();
  const secret=p.take('/move');
  assert.equal(secret.body.choice,'focus');
  assert.equal(secret.body.text,'');
  assert.notEqual(secret.body.moveId,job.body.moveId);
  const game={...next.game,rev:5,action:null,result:'点亮 2 座灯塔，全队获胜',status:'scoring',rated:1,total:2,
    ledger:[{round:1,station:next.game.station,power:2,focus:1,success:true}]};
  await secret.reply({...next,game,confirmed:secret.body.moveId});
  assert.match(p.app.innerHTML,/点亮 2 座灯塔/);
  assert.match(p.app.innerHTML,/复盘.*1\s*\/\s*2/);
  assert.match(p.app.innerHTML,/供能 2\/2/);
  assert.equal(p.find('#act'),null);
  p.find('#network').onclick();
  await p.take('/poll').reply({...next,game:{...game,paused:true,rev:6,error:'等待房主处理'}});
  assert.match(p.app.innerHTML,/等待房主处理/);
  assert.match(p.app.innerHTML,/点亮 2 座灯塔/);
});

test('changing a private preference keeps the pending manual response and its saved draft', async () => {
  const p=client(),first=snapshot('millions','respond');
  await p.take('/poll').reply(first);
  assert.ok(p.find('#auto-reject'));
  assert.match(p.app.innerHTML,/仍需手动/);
  p.pick('reject');
  p.edit('价格不合适');
  p.find('#network').onclick();
  const old=p.take('/poll');
  p.find('#auto-reject').onclick();
  const job=p.take('/preference');
  p.tab('seats');
  assert.ok(p.find('#auto-reject').disabled);
  assert.ok(p.find('#act').elements.every(field=>field.disabled));
  assert.ok(old.signal.aborted);
  assert.equal(job.body.round,1);
  assert.equal(job.body.room,6);
  assert.equal(job.body.version,4);
  assert.equal(job.body.enabled,true);
  for(const key of ['moveId','joinId','choice','text','note','peer'])assert.ok(!(key in job.body));
  const next=snapshot('millions','respond');
  next.game.preference={enabled:true,version:5,round:1,ceiling:2};
  next.version+=':p5';
  await job.reply(next);
  await old.reply(first);
  assert.match(p.app.innerHTML,/aria-pressed="true"/);
  assert.equal(p.find('#act textarea').value,'价格不合适');
  p.find('#auto-reject').onclick();
  const no=p.take('/preference');
  assert.equal(no.body.enabled,false);
  assert.equal(no.body.version,5);
  await no.lost();
  const check=p.take('/poll');
  assert.equal(check.body.wait,false);
  assert.equal(check.body.after,0);
  await check.reply(next);
  p.submit();
  const move=p.take('/move');
  assert.equal(move.body.choice,'reject');
  assert.equal(move.body.text,'价格不合适');
  assert.equal(move.body.rev,3);
  assert.match(move.body.moveId,/^[a-f0-9]{32}$/);
});

test('losing another seat does not replace a speech editor or interrupt typing', async () => {
  const p=client(), first=snapshot();
  await p.take('/poll').reply(first);
  p.edit('正在输入');
  const editor=p.find('#act textarea');
  p.find('#network').onclick();
  const second=snapshot();
  second.network={...network,pendingSeats:[2]};
  second.version+=':s2';
  await p.take('/poll').reply(second);
  assert.equal(p.find('#act textarea'),editor);
  assert.match(p.find('#network-info').textContent,/待重连.*2 号/);
});

test('guest replay follows a seat using settled public events only, never a private or open round', async () => {
  const p=client(),value=snapshot('millions','respond'),g=value.game;
  g.round=3;
  g.ledger=[1,2].map(round=>({round,contract:{name:'委托'+round},share:2,rows:[
    {id:1,role:'护航',bid:1,cash:7,delta:1,outcome:'一席受聘'},
    {id:2,cash:5,delta:-1,outcome:'二席退席'}]}));
  g.logs.push({day:2,ch:'public',author:1,text:'本席表态'}, {day:2,ch:'public',author:2,text:'他人提到 1 号'},
    {day:2,ch:'public',author:0,text:'1 号成功当选'}, {day:2,ch:'public',to:1,text:'误标的个人通知'},
    {day:2,ch:'dm',to:1,text:'个人底价'}, {day:3,ch:'public',author:1,text:'尚未结算'},
    {day:2,ch:'public',period:'亮牌结算',text:'重复账本'});
  await p.take('/poll').reply(value);
  p.tab('book');
  assert.ok(p.find('#replay-seat')&&p.find('#replay-round'));
  assert.equal(p.find('#auto-reject'),null,'a stale previous-round preference cannot be toggled');
  p.app.onchange({target:{id:'replay-seat',value:'1'}});
  assert.match(p.app.innerHTML,/本席表态/);
  assert.match(p.app.innerHTML,/1 号成功当选/);
  assert.doesNotMatch(p.app.innerHTML,/他人提到|个人通知|个人底价|尚未结算|重复账本|二席退席/);
  p.app.onchange({target:{id:'replay-round',value:'1'}});
  assert.match(p.app.innerHTML,/一席受聘/);
  assert.doesNotMatch(p.app.innerHTML,/本席表态|私信内容/);
});

test('returning players actively register without a new session, and can withdraw on the same screen',async()=>{
  const p=client({seat:'original'});
  const before={name:'潮',room:0,waitingPhase:'ended',waiting:1,ready:false,signup:'choice1',version:'end1'};
  await p.take('/poll').reply(before);
  assert.match(p.app.innerHTML,/报名下一局/);
  const choose=stamp=>p.app.onclick({target:{closest:()=>({id:'joinNext',dataset:{signup:stamp}})}});
  choose('choice1');
  choose('choice1');
  const first=p.take('/join');
  assert.deepEqual(first.body,{signup:'choice1',ready:true});
  assert.equal(first.headers['X-Seat'],'original');
  assert.equal(p.pending.length,0);
  await first.lost();
  const retry=p.take('/join');
  assert.deepEqual(retry.body,first.body);
  await retry.reply({...before,ready:true,signup:'choice2',version:'end2'});
  assert.match(p.app.innerHTML,/取消报名/);
  choose('choice1');
  assert.equal(p.pending.length,0);
  choose('choice2');
  assert.deepEqual(p.take('/join').body,{signup:'choice2',ready:false});
  assert.equal(p.store.get('seat'),'original');
});

test('no registration appears during play, then the finished table stays readable while signing up',async()=>{
  const p=client({seat:'original'});
  const current=snapshot();
  await p.take('/poll').reply(current);
  assert.doesNotMatch(p.app.innerHTML,/joinNext/);
  const game={...current.game,status:'ended',result:'本局已结束',action:null,rev:4};
  const ended={...current,game,signup:'signup1',ready:false,version:'end1'};
  p.handlers.online();
  await p.take('/poll').reply(ended);
  assert.match(p.app.innerHTML,/报名下一局/);
  p.tab('seats');
  assert.match(p.app.innerHTML,/海鸥/);
  p.handlers.online();
  await p.take('/poll').reply({...ended,signup:'signup2',ready:true,version:'end2'});
  assert.match(p.app.innerHTML,/取消报名/);
  assert.match(p.app.innerHTML,/海鸥/);
});
