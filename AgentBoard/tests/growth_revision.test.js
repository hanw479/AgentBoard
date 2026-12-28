"use strict";

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const first='Alpha', second='Beta', noop=()=>{}, ts='2026-01-01 01:02:03';
const prior = {key:'群聊心得 #9', body:'已核对的经验', writer:'agent', scope:'group_self', rev:2,
               source:'群聊 #2 · 发言 #112', updated:ts};
const merge = {agent:second,id:83,rev:3,ts,key:prior.key,action:'合并',topic:3,line:208,body:'整合内容',
               previous:[prior,{...prior,key:'群聊心得 #19',source:'群聊 #1 · 发言 #19'}],undoable:true};
const member = {name:'测试成员', enabled:true, task_tools:[], steps:1, timeout:1, model:'test'};
const common = {agents:{[first]:member,[second]:member},running:{},chats:[]};
const card = {...common,card:member,items:[prior],events:{items:[merge]}};
const room = {id:2,title:'旧话题',status:'ended',count:5,budget:5};
const sourcePage = {...common,room,latest:{...room,id:3},topics:[room],anchor:112,more:false,more_after:true,
                    items:[{id:112,topic:2,author:second,role:'assistant',body:'最初的发言',ts}]};

// Exercise the real renderers and event handlers. Fulfil network calls in the desired order.
function browser(){
  const requests=[],nodes=new Map(),listeners=[],downloads=[];
  function node(selector){
    if(['#persona','#pick','.character'].includes(selector)||selector.startsWith('#partial'))return null;
    if(!nodes.has(selector))nodes.set(selector,{
      value:'',dataset:{},firstChild:{},textContent:'',style:{setProperty:noop},hidden:true,
      classList:{toggle:noop,add:noop,remove:noop,contains:()=>false},
      scrollTop:0,scrollHeight:200,clientHeight:60,replaceChildren:noop,
      querySelector:node,querySelectorAll:()=>[],setAttribute:noop,addEventListener:noop,
      appendChild(child){child.parentNode=this},
      focus(){ctx.document.activeElement=this},scrollIntoView(){this.scrolled=true}
    });
    return nodes.get(selector);
  }
  function fetch(path,options){
    return new Promise(resolve=>requests.push({
      url:new URL(path,'http://mock.invalid'), body:options?.body&&JSON.parse(options.body),
      async reply(data,ok=true){resolve({ok,status:ok?200:400,json:async()=>data});await new Promise(setImmediate)}
    }));
  }
  const ctx=vm.createContext({
    document:{body:node('body'),querySelector:node,querySelectorAll:()=>[],
      addEventListener(k,f){if(k==='click')listeners.push(f)},
      createElement(tag){assert.equal(tag,'a');return {click(){downloads.push(this.href)}}}},
    window:{addEventListener:noop},history:{replaceState:noop},location:{hash:'',pathname:'/'},
    localStorage:{getItem:noop,setItem:noop},setTimeout:noop,clearTimeout:noop,setInterval:noop,
    matchMedia:()=>({matches:false,addEventListener:noop}),fetch,URLSearchParams,
    URL:{createObjectURL:b=>b,revokeObjectURL:noop},Blob
  });
  for(const name of ['app','cards','growth']){
    vm.runInContext(readFileSync(join(__dirname,'../web/'+name+'.js'),'utf8'),ctx,{filename:name+'.js'});
  }
  const run=s=>vm.runInContext(s,ctx);
  function button(html,attribute){
    const start=(html.match(/<button\b[^>]*>/g)||[]).find(s=>s.includes(' '+attribute+'='));
    assert.ok(start,'expected control '+attribute);
    const dataset={};
    for(const [,k,v] of start.matchAll(/data-([a-z-]+)="([^"]*)"/g))
      dataset[k.replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase())]=v;
    return {dataset,isConnected:true,classList:{contains:()=>false},setAttribute:noop,removeAttribute:noop,
      closest(q){return q==='button'||q==='#agentEvents'||q==='['+attribute+']'?this:null}};
  }
  function click(target){for(const f of listeners)f({target,preventDefault:noop})}
  async function open(){
    run("cardSection='events'");
    ctx.select(second,0,'card');
    await requests[0].reply(card);
    return node('#stream').innerHTML;
  }
  return {ctx,node,requests,open,run,button,click,downloads};
}

test('current group notes and historical versions link to their own source, private text never does',async()=>{
  const b=browser(),html=await b.open();
  assert.match(html,/data-source-line="112"/);
  assert.match(html,/data-source-line="208"/);
  assert.match(html,/data-source-line="19"/);
  assert.match(b.ctx.memoryList(),/data-source-line="112"/);
  b.ctx.note=prior;
  b.run("state.items=[{...note,writer:'user'},{...note,scope:'self'},{...note,source:'<img src=x>'}]");
  const notes=b.ctx.memoryList();
  assert.doesNotMatch(notes,/data-source-line|<img src=x>/);
  assert.match(notes,/&lt;img src=x&gt;/);
  assert.doesNotMatch(b.ctx.eventRows([{...merge,undoable:false}]),/data-undo-merge/);
  const legacy=b.ctx.eventRows([{...merge,previous:[{key:'旧值',body:'旧记录'}],undoable:undefined}]);
  assert.match(legacy,/旧记录/);
  assert.doesNotMatch(legacy,/data-undo-merge|undefined/);
});

test('opening an old source focuses the right line, keeps the window on polling and exports the whole topic',async()=>{
  const b=browser(),html=await b.open();
  b.click(b.button(html,'data-source-line'));
  const q=b.requests[1].url.searchParams;
  assert.equal(q.get('view'),'room');
  assert.equal(q.get('chat'),'2');
  assert.equal(q.get('before'),'112');
  assert.equal(q.get('take'),'80');
  await b.requests[1].reply(sourcePage);
  assert.equal(b.run('view'),'room');
  assert.equal(b.run('topic'),2);
  assert.match(b.node('#stream').innerHTML,/data-line="112" tabindex="-1"/);
  assert.equal(b.ctx.document.activeElement,b.node('[data-line="112"]'));
  assert.ok(b.ctx.document.activeElement.scrolled);
  b.ctx.refresh();
  assert.equal(b.requests[2].url.searchParams.get('before'),'112');
  await b.requests[2].reply(sourcePage);
  const downloading=b.node('#export').onclick();
  assert.equal(b.requests[3].url.searchParams.has('before'),false);
  await b.requests[3].reply({...sourcePage,items:sourcePage.items.concat({...sourcePage.items[0],id:300})});
  await downloading;
  assert.deepEqual(JSON.parse(await b.downloads[0].text()).items.map(m=>m.id),[112,300]);
  b.click(b.button(b.node('#stream').innerHTML,'data-topic'));
  assert.equal(b.requests[4].url.searchParams.has('before'),false);
  assert.equal(b.requests[4].url.searchParams.get('chat'),'2');
});

test('a late source response cannot displace a newly selected member',async()=>{
  const b=browser(),html=await b.open();
  b.click(b.button(html,'data-source-line'));
  b.ctx.select(first,0,'card');
  await b.requests[2].reply({...card,items:[],events:{items:[]}});
  await b.requests[1].reply(sourcePage);
  assert.equal(b.run('view'),'card');
  assert.equal(b.run('agent'),first);
  assert.doesNotMatch(b.node('#stream').innerHTML,/最初的发言/);
});

test('wrong topic, line or author keeps the original card and reports the failed jump',async()=>{
  for(const change of [{topic:3},{id:209},{author:first}]){
    const b=browser(),html=await b.open();
    b.click(b.button(html,'data-source-line'));
    await b.requests[1].reply({...sourcePage,items:[{...sourcePage.items[0],...change}]});
    assert.equal(b.run('view'),'card');
    assert.ok(b.node('#toast').textContent);
  }
});

test('undo sends the immutable event owner once and refreshes on success or conflict',async()=>{
  for(const ok of [true,false]){
    const b=browser(),html=await b.open();
    const control=b.button(html,'data-undo-merge');
    b.click(control);b.click(control);
    assert.equal(b.requests.length,2);
    assert.equal(b.requests[1].url.pathname,'/api/events');
    assert.deepEqual(b.requests[1].body,{agent:second,event:83,action:'undo'});
    await b.requests[1].reply(ok?{event:83,restored:[{key:prior.key,rev:4},{key:'群聊心得 #19',rev:4}]}:
      {error:'存在冲突，未撤销任何内容'},ok);
    assert.equal(b.requests[2].url.searchParams.get('agent'),second);
    b.click(control);
    assert.equal(b.requests.length,3,'do not unlock the old button before refreshed history arrives');
    await b.requests[2].reply({...card,events:{items:[{...merge,undoable:false}]}});
    assert.doesNotMatch(b.node('#stream').innerHTML,/data-undo-merge/);
    assert.match(b.node('#toast').textContent,ok?/恢复/:/冲突/);
  }
});

test('stale room activity cannot keep a forgotten note available while switching views',async()=>{
  const b=browser();
  const current={...sourcePage,room:{...room,id:3},event_id:83,event_count:1,anchor:undefined};
  b.ctx.select(first,0,'room');
  await b.requests[0].reply(current);
  await b.requests[1].reply({items:[merge]});
  assert.match(b.node('#roomEvents').innerHTML,/整合内容/);
  b.ctx.select(second,0,'card');
  await b.requests[2].reply({...card,items:[],events:{items:[]}});
  assert.doesNotMatch(b.node('#roomEvents').innerHTML,/整合内容/);
  assert.doesNotMatch(b.node('span').textContent,/整合内容/);
});

test('room activity uses the writer of the merge even while the other member is selected',async()=>{
  const b=browser(),current={...room,id:3};
  b.ctx.select(first,0,'room');
  await b.requests[0].reply({...common,latest:current,room:current,topics:[current],items:[],
    event_id:83,event_count:1});
  await b.requests[1].reply({items:[merge]});
  b.click(b.button(b.node('#roomEvents').innerHTML,'data-undo-merge'));
  assert.deepEqual(b.requests[2].body,{agent:second,event:83,action:'undo'});
  await b.requests[2].reply({event:83,restored:[{key:prior.key,rev:4}]});
  assert.equal(b.requests[3].url.searchParams.get('agent'),first);
  assert.equal(b.requests[3].url.searchParams.get('view'),'room');
});
