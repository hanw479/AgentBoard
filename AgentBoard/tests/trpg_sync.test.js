'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const script = new vm.Script(readFileSync(join(__dirname,'../web/trpg.js'),'utf8'),{filename:'web/trpg.js'});

function context(){
  const timers=new Map(), nodes=new Map(), busy=[];
  const c=vm.createContext({AbortController,
    setTimeout(fn,ms){timers.set(fn,ms);return fn},
    clearTimeout(key){timers.delete(key)}});
  script.runInContext(c);
  c.ui=vm.runInContext('ui',c);
  const app={setAttribute(){busy.push(true)},removeAttribute(){busy.push(false)},contains(){return false}};
  const shelf={contains(){return false},focus(){this.focused=true},scrollIntoView(){this.scrolled=true}};
  nodes.set('#app',app);
  nodes.set('#shelf',shelf);
  nodes.set('.jump',{});
  c.document={hidden:false,querySelector:key=>nodes.get(key)};
  c.location={hash:'#home'};
  c.toast=message=>{c.notice=message};
  c.ui.home={archives:[],damaged:0};
  c.draw=state=>{c.ui.state=state};
  c.nodes=nodes;c.timers=timers;c.busy=busy;
  return c;
}
function ready(c){
  c.ui.id='a'.repeat(32);
  c.location.hash='#'+c.ui.id;
  c.ui.state={id:c.ui.id,rev:1,checkpoints:[],game:{task:'act',round:1,turn:0,revealed:false,truth:'',missions:[]}};
  return c.ui.state;
}
test('an aborted write is reported as uncertain, never replayed',async()=>{
  const c=context();
  let attempts=0;
  c.fetch=(_,options)=>new Promise((resolve,reject)=>{
    attempts++;
    options.signal.addEventListener('abort',()=>reject(new Error('transport details')));
  });
  const pending=c.api('',{action:'run'});
  const [[expire,delay]]=c.timers;
  assert.equal(delay,12000);
  expire();
  await assert.rejects(pending,error=>error.uncertain&&/回执/.test(error.message)&&!error.message.includes('transport'));
  assert.equal(attempts,1);
  assert.equal(c.timers.size,0);
});
test('after a lost copy receipt, controls remain locked until the shelf has been checked',async()=>{
  const c=context(), extra={id:'b'.repeat(32),rev:1,checkpoint:3};
  let writes=0,done,started;
  const reading=new Promise(resolve=>{started=resolve});
  c.api=async(path,body)=>{
    if(body){
      writes++;
      assert.equal(body.action,'recover');
      throw Object.assign(new Error('回执丢失'),{uncertain:true});
    }
    return new Promise(resolve=>{done=resolve;started()});
  };
  const first=c.send('recover',extra);
  await reading;
  assert.ok(c.ui.busy);
  await c.send('recover',extra);
  assert.equal(writes,1);
  done({archives:[{...extra,story:'train',title:'恢复记录',running:true}],damaged:1});
  await first;
  assert.equal(c.nodes.get('.jump').textContent,'存档 1');
  assert.match(c.nodes.get('#shelf').outerHTML,/恢复记录/);
  assert.deepEqual(c.busy,[true,false]);
  assert.match(c.notice,/核对/);
  assert.deepEqual([...c.timers.values()],[2000]);
});
test('checkpoint refresh does not override a typed draft or keep an outdated automatic label',()=>{
  const c=context(),s=ready(c);
  c.dialog=(_,body)=>{c.modal=body};
  c.nodes.set('#mark input',{value:'旧默认名'});
  s.game.turn=2;
  c.saves();
  assert.match(c.modal,/第 1 轮 · 2 次行动后/);
  assert.doesNotMatch(c.modal,/旧默认名/);
  const warn={};
  c.nodes.set('#saveError',warn);
  const edit=value=>c.edit({type:'input',target:{form:{id:'mark'},name:'label',value}});
  edit('自定<名称>');
  c.ui.markError='已更新<请重试>';
  s.game.turn=3;
  c.saves();
  assert.match(c.modal,/自定&lt;名称&gt;/);
  assert.match(c.modal,/已更新&lt;请重试&gt;/);
  assert.doesNotMatch(c.modal,/id="saveError" hidden/);
  edit('');
  assert.equal(warn.hidden,true);
  assert.equal(c.ui.markError,'');
  assert.equal(c.ui.markDraft,'');
});
test('a failed reveal stays hidden and an obsolete response cannot change the selected campaign',async()=>{
  const c=context(),s=ready(c);
  c.ui.reveal=true;
  c.api=async()=>{throw new Error('unavailable')};
  await c.read();
  assert.equal(c.ui.reveal,false);
  assert.match(c.notice,/保持隐藏/);
  let done;
  c.api=()=>new Promise(resolve=>{done=resolve});
  const pending=c.read();
  c.ui.epoch++;
  done({...s,rev:2});
  await pending;
  assert.equal(c.ui.state.rev,1);
});
test('hiding private fields is synchronous even during a delayed confirmation read',async()=>{
  const c=context(),s=ready(c);
  c.ui.reveal=true;
  Object.assign(s.game,{revealed:true,truth:'保密',missions:[{seat:1,goal:'保密'}]});
  let done,started;
  const reading=new Promise(resolve=>{started=resolve});
  c.api=(_,body)=>body?{}:new Promise(resolve=>{done=resolve;started()});
  const pending=c.send('step');
  await reading;
  const late=structuredClone(s),epoch=c.ui.epoch;
  late.rev=2;
  c.click({target:{closest:()=>({dataset:{do:'reveal'}})}});
  assert.equal(c.ui.epoch,epoch);
  assert.equal(c.ui.reveal,false);
  assert.doesNotMatch(JSON.stringify(c.ui.state),/保密/);
  done(late);
  await pending;
  assert.equal(c.ui.state.rev,2);
  assert.doesNotMatch(JSON.stringify(c.ui.state),/保密/);
  assert.equal(c.ui.busy,0);
});
test('another tab can rename a bookmark at the same revision without redrawing the room',async()=>{
  const c=context(),s=ready(c);
  let draws=0,saves=0;
  c.draw=state=>{draws++;c.ui.state=state};
  c.nodes.set('#modal[open][data-kind="saves"]',{});
  c.nodes.set('[data-do="saves"]',{});
  c.saves=()=>saves++;
  c.api=async()=>s;
  await c.read();
  for(const label of ['原题','更名']){
    c.api=async()=>({...s,checkpoints:[{id:1,label}]});
    await c.read();
    assert.equal(c.ui.state.checkpoints[0].label,label);
  }
  assert.equal(saves,2);
  assert.equal(draws,1);
  assert.match(c.nodes.get('[data-do="saves"]').innerHTML,/存档点 1/);
});
test('only the active visible view polls, shelf recovery displays escaped metadata',()=>{
  const c=context(),id='c'.repeat(32);
  const markup=c.recoveries([{id,title:'<冒险>',checkpoints:[{id:7,rev:11,label:'"记录"'}]}]);
  assert.match(markup,/&lt;冒险&gt;/);
  assert.match(markup,/&quot;记录&quot;/);
  assert.match(markup,/data-point="7"\s+data-rev="11"/);
  c.focusShelf();
  assert.ok(c.nodes.get('#shelf').focused&&c.nodes.get('#shelf').scrolled);
  c.watchShelf();
  assert.deepEqual([...c.timers.values()],[15000]);
  c.document.hidden=true;
  c.watchShelf();
  const s=ready(c);
  c.later();
  assert.equal(c.timers.size,0);
  c.document.hidden=false;
  s.job='job';
  c.later();
  assert.deepEqual([...c.timers.values()],[550]);
  s.job='';s.game.task='ended';
  c.later();
  assert.equal(c.timers.size,0);
});
