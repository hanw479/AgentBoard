"use strict";

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {webcrypto} = require('node:crypto');

const source = readFileSync(join(__dirname, '../web/app.js'), 'utf8');
const first='Alpha', second='Beta', noop=()=>{};
function msg(id, chat=1) {
  return {id, chat, ts:'2026-01-01 00:00:00', role:'user', body:'消息'+id};
}
function page(items, version='v1', options={}) {
  const person={enabled:true, model:'test', steps:1, timeout:30, task_tools:[]};
  const {agent=first,chat=1}=options;
  return {agent,chat,version,items,patches:[],more:false,more_after:false,full:false,
    agents:{[first]:person,[second]:person},running:{},chats:chat?[{id:chat,agent,title:'私聊'+chat}]:[],
    ...options};
}

// Execute the real event handlers and control response ordering. Count stream
// replacements separately from incremental inserts and give messages a height.
function browser() {
  const requests=[], downloads=[], nodes=new Map(), clicks=[], edits=[];
  let tick;
  function el(selector) {
    if (selector.startsWith('#partial') || ['#pick','.pending','.empty, .pending'].includes(selector)) return null;
    if (!nodes.has(selector)) {
      const fields={}, attrs={};
      nodes.set(selector,{
        id:selector.slice(1), value:'', dataset:fields, textContent:'', style:{setProperty:noop}, firstChild:{},
        scrollHeight:200,clientHeight:80,scrollTop:0,isConnected:true,
        classList:{add:noop,remove:noop,toggle:noop,contains:()=>false},
        closest(q){return q==='button'?this:null},
        setAttribute(k,v){attrs[k]=v}, getAttribute(k){return attrs[k]},removeAttribute(k){delete attrs[k]},
        querySelector:el,querySelectorAll:()=>[],replaceChildren:noop,remove:noop,
        focus(){app.document.activeElement=this},
        set innerHTML(html){
          if(selector==='#stream')edits.push({kind:'replace',html});
          this.html=html;
        },
        get innerHTML(){return this.html || ''},
        insertAdjacentHTML(where,html) {
          edits.push({kind:'insert',where,html});
          el('#stream').scrollHeight+=(html.match(/<article /g)||[]).length*100;
        }
      });
    }
    return nodes.get(selector);
  }
  function fetch(path, opts) {
    return new Promise((resolve,reject)=>requests.push({
      url:new URL(path,'http://mock.invalid'), body:opts?.body && JSON.parse(opts.body),
      async reply(data) {resolve({ok:true,json:async()=>data});await new Promise(setImmediate)},
      async disconnect(){reject(Error('连接中断'));await new Promise(setImmediate)}
    }));
  }
  const app=vm.createContext({
    document:{body:el('body'),querySelector:el,querySelectorAll:()=>[],
      addEventListener(type,fn){if(type==='click')clicks.push(fn)},
      createElement(tag){assert.equal(tag,'a');return {click(){downloads.push(this.href)}}}},
    localStorage:{getItem:noop,setItem:noop},location:{hash:'',pathname:'/'},history:{replaceState:noop},
    window:{addEventListener:noop},setTimeout:noop,clearTimeout:noop,setInterval(fn){tick=fn},
    fetch,URLSearchParams,Blob,URL:{createObjectURL:blob=>blob,revokeObjectURL:noop},
    crypto:webcrypto, syncActivity:noop,renderCard:noop,EventSource:class { close(){} }
  });
  vm.runInContext(source,app,{filename:'web/app.js'});
  function click(data,button=el('button')) {
    button.dataset=data;
    for(const fn of clicks)fn({target:button});
  }
  return {app,el,requests,downloads,edits,click,tick,
    submit:()=>el('#compose').onsubmit({preventDefault:noop}),
    ids:()=>Array.from(vm.runInContext('state.items.map(m=>m.id)',app)),
    async open(data) {app.select(data.agent,data.chat,'chat');await requests.at(-1).reply(data)}
  };
}

test('a damaged receipt stays visible without offering an unsafe retry', async()=>{
  const {open,el}=browser();
  const item={...msg(1),turn:{status:'damaged',id:'id1',attempt:1,operations:[]}};
  await open(page([item,msg(2)]));
  const html=el('#stream').innerHTML;
  assert.match(html,/回执异常/);
  assert.match(html,/消息2/);
  assert.doesNotMatch(html,/data-resume=|undefined/);
});

test('idle polling asks for the current version and never replaces a focused history',async()=>{
  const {open,el,requests,tick,edits,app}=browser();
  await open(page([msg(3),msg(5)],'v1',{more:true}));
  const stream=el('#stream'), earlier=el('#earlier');
  assert.match(stream.innerHTML,/查看更早/);
  assert.equal(stream.getAttribute('aria-live'),'off');
  earlier.focus();
  stream.scrollTop=32;
  tick();
  const q=requests[1].url.searchParams;
  assert.equal(q.get('version'),'v1');
  assert.equal(q.get('after'),'5');
  await requests[1].reply({agent:first,chat:1,same:true,version:'v1'});
  assert.equal(edits.filter(e=>e.kind==='replace').length,1);
  assert.equal(stream.scrollTop,32);
  assert.equal(app.document.activeElement,earlier);
  assert.equal(el('#status span').textContent,'本地已连接');
});

test('older and newer pages may arrive concurrently, preserving anchor and announcing only additions',async()=>{
  const {open,el,requests,tick,click,edits,app,ids}=browser();
  await open(page([msg(5),msg(7)],'v1',{more:true}));
  const earlier=el('#earlier'), stream=el('#stream');
  earlier.focus();
  stream.scrollTop=8;
  click({earlier:'yes'},earlier);
  assert.equal(requests[1].url.searchParams.get('before'),'5');
  click({earlier:'yes'},earlier);
  assert.equal(requests.length,2);
  tick();
  assert.equal(requests[2].url.searchParams.get('after'),'7');
  await requests[2].reply(page([msg(9)],'v2'));
  assert.equal(stream.scrollTop,8);
  assert.deepEqual(ids(),[5,7,9]);
  assert.match(el('#chatAnnouncements').textContent,/消息9/);
  await requests[1].reply(page([msg(3)],'older',{more:true}));
  assert.deepEqual(ids(),[3,5,7,9]);
  assert.equal(stream.scrollTop,108);
  assert.equal(app.document.activeElement,earlier);
  assert.doesNotMatch(el('#chatAnnouncements').textContent,/消息[357]/);
  assert.equal(edits.filter(e=>e.kind==='replace').length,1);
  tick();
  assert.equal(requests[3].url.searchParams.get('version'),'v2');
  assert.equal(requests[3].url.searchParams.get('after'),'9');
});

test('old page arriving first does not discard a concurrent catch-up page',async()=>{
  const {open,el,requests,tick,click,ids}=browser();
  await open(page([msg(3)],'v1',{more:true}));
  click({earlier:'yes'},el('#earlier'));
  tick();
  assert.equal(requests.length,3);
  await requests[1].reply(page([msg(1)],'newerThanFirstPage'));
  await requests[2].reply(page([msg(5)],'v2',{more_after:true}));
  assert.equal(requests[3].url.searchParams.get('after'),'5');
  await requests[3].reply(page([msg(7)],'v2'));
  assert.deepEqual(ids(),[1,3,5,7]);
  assert.equal(el('#earlier').hidden,true);
});

test('late earlier and forward pages cannot follow a switch to another member',async()=>{
  const {open,el,requests,tick,click,ids}=browser();
  await open(page([msg(5)],'v1',{more:true}));
  click({earlier:'yes'},el('#earlier'));
  tick();
  assert.equal(requests.length,3);
  await open(page([msg(8,2)],'v3',{agent:second,chat:2}));
  await requests[2].reply(page([msg(9)],'v2'));
  await requests[1].reply(page([msg(3)]));
  assert.deepEqual(ids(),[8]);
  assert.equal(el('#heading').textContent,'私聊2');
  assert.doesNotMatch(el('#chatAnnouncements').textContent,/消息9/);
});

test('private export fetches the complete original chat even after a switch',async()=>{
  const {open,el,requests,downloads}=browser();
  await open(page([msg(3)]));
  const exporting=el('#export').onclick();
  assert.equal(requests.length,2);
  const q=requests[1].url.searchParams;
  assert.equal(q.get('full'),'1');
  assert.equal(q.get('chat'),'1');
  assert.equal(q.get('agent'),first);
  await open(page([msg(8,2)],'v2',{agent:second,chat:2}));
  await requests[1].reply(page([msg(1),msg(3)],'v3',{full:true}));
  await exporting;
  assert.deepEqual(JSON.parse(await downloads[0].text()),{view:'chat',agent:first,items:[msg(1),msg(3)]});
});

test('private export rejects a wrong owner, chat, message or truncated page',async()=>{
  const {open,el,requests,downloads}=browser();
  await open(page([msg(3)]));
  for(const changes of [{agent:second},{chat:2},{items:[msg(2,2)]},{items:[]},{full:false},{more:true}]){
    const exporting=el('#export').onclick();
    assert.equal(requests.at(-1).url.searchParams.get('full'),'1');
    await requests.at(-1).reply(page([msg(1),msg(3)],'v2',{full:true,...changes}));
    await exporting;
  }
  assert.equal(downloads.length,0);
});

test('a private export never falls through to the room selected during the request',async()=>{
  const {open,app,el,requests,downloads}=browser();
  await open(page([msg(1)]));
  const exporting=el('#export').onclick();
  app.select(first,1,'room');
  const room={id:7,status:'ended',count:150,title:'群聊'};
  await requests[2].reply({...page([]),room,latest:room,topics:[room],more:true,items:[msg(7)]});
  await requests[1].reply(page([msg(1)],'v2',{full:true}));
  assert.equal(requests.length,3);
  await exporting;
  assert.deepEqual(JSON.parse(await downloads[0].text()).items,[msg(1)]);
});

test('a lost receipt retries with one ID while an intentional second message gets a fresh ID',async()=>{
  const {open,el,requests,submit}=browser();
  await open(page([],'v1',{chat:0}));
  el('#prompt').value='同一条';
  const firstTry=submit();
  const sent=requests[1].body;
  assert.match(sent.request_id,/^[0-9a-f]{32}$/);
  await requests[1].disconnect();
  await requests[2].reply({agent:first,chat:0,same:true,version:'v1'});
  await firstTry;
  assert.equal(el('#prompt').value,'同一条');
  const retry=submit();
  assert.deepEqual(requests[3].body,sent);
  await requests[3].reply({chat:1,request_id:sent.request_id});
  await requests[4].reply(page([msg(1)]));
  await retry;
  assert.equal(el('#prompt').value,'');
  el('#prompt').value='同一条';
  submit();
  assert.match(requests[5].body.request_id,/^[0-9a-f]{32}$/);
  assert.notEqual(requests[5].body.request_id,sent.request_id);
  assert.equal(requests[5].body.chat,1);
});

test('a receipt-only update exposes committed operations and resumes the original turn without erasing a draft',async()=>{
  const {open,el,requests,tick,click,edits}=browser();
  const turn={id:'a'.repeat(32),status:'running',attempt:2,operations:[]};
  await open(page([{...msg(1),turn}]));
  el('#prompt').value='保留草稿';
  tick();
  const patch={id:1,chat:1,role:'user',turn:{...turn,status:'interrupted',
    operations:[{step:2,name:'create',object_id:42,post_id:11}]}};
  await requests[1].reply(page([],'v2',{patches:[patch]}));
  assert.match(el('[data-receipt="1"]').innerHTML,/继续本轮/);
  assert.match(el('[data-receipt="1"]').innerHTML,/#42/);
  assert.match(el('[data-receipt="1"]').innerHTML,/#11/);
  assert.equal(edits.filter(e=>e.kind==='replace').length,1);
  assert.equal(el('#chatAnnouncements').textContent,'');
  click({resume:'1'});
  assert.deepEqual(requests[2].body,{agent:first,chat:1,text:'消息1',request_id:turn.id,resume:true,expected_attempt:2});
  click({resume:'1'});
  assert.equal(requests.length,3);
  await requests[2].reply({chat:1,request_id:turn.id});
  await requests[3].reply(page([],'v3',{patches:[{...patch,turn:{...turn,status:'completed'}}]}));
  assert.equal(el('#prompt').value,'保留草稿');
  assert.doesNotMatch(el('[data-receipt="1"]').innerHTML,/继续本轮/);
});

test('an explicit new request after a lost acknowledgement gets another ID even for identical text',async()=>{
  const {open,el,requests,submit,click}=browser();
  await open(page([msg(1)]));
  el('#prompt').value='再创建一次';
  const pending=submit();
  await requests[1].disconnect();
  await requests[2].disconnect();
  await pending;
  assert.match(el('#privacy').innerHTML,/作为新请求发送/);
  click({freshSend:'yes'});
  assert.equal(requests[3].body.text,requests[1].body.text);
  assert.notEqual(requests[3].body.request_id,requests[1].body.request_id);
});

test('a lost resume and failed poll leave the turn retryable',async()=>{
  const {open,el,requests,click}=browser();
  const turn={id:'c'.repeat(32),status:'failed',operations:[]};
  await open(page([{...msg(1),turn}]));
  click({resume:'1'});
  await requests[1].disconnect();
  await requests[2].disconnect();
  assert.equal(el('#send').disabled,false);
  click({resume:'1'});
  assert.deepEqual(requests[3].body,requests[1].body);
});

test('late post-send refresh cannot move focus into an unrelated chat',async()=>{
  const {open,app,el,requests,submit}=browser();
  await open(page([msg(1)]));
  el('#prompt').value='测试';
  const sent=submit();
  await requests[1].reply({chat:1,request_id:requests[1].body.request_id});
  await open(page([msg(3,2)],'v2',{agent:second,chat:2}));
  const focus=el('#filter');
  focus.focus();
  await requests[2].reply(page([msg(2)],'v3'));
  await sent;
  assert.equal(app.document.activeElement,focus);
});
