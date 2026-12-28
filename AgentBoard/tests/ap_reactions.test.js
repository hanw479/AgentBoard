'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const script = readFileSync(join(__dirname, '../web/ap_reactions.js'), 'utf8');
const member = {id:'A', name:'阿光', avatar:'v1'};
const base = {access:'owner', room:17, member, hidden:false};
function reaction(expression='happy', at=100) {
  return {room:17, member:'A', at, expression, committed:true, authorized:true, visibility:'public'};
}

// An explicit clock makes expiry, replayed snapshots and interrupted updates deterministic.
function fixture(storage=new Map()) {
  let now = 100000, seq = 0;
  const timers = new Map(), requests = [], reads = [];
  class Node {
    constructor(tag) {
      this.tagName = tag;
      this.ownerDocument = document;
      this.children = [];
      this.dataset = {};
      this.attrs = {};
    }
    append(...nodes) {
      this.children.push(...nodes);
      for (const node of nodes) if (typeof node==='object') node.parent=this;
    }
    replaceChildren(...nodes) { this.children=[]; this.append(...nodes); }
    remove() { this.parent.children=this.parent.children.filter(n=>n!==this); }
    focus() { document.activeElement=this; }
    click() { if (!this.disabled) this.onclick?.(); }
    getContext() { return {drawImage:bitmap=>{ this.png=bitmap.png; }}; }
    toDataURL() { return this.png; }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    removeAttribute(name) { delete this.attrs[name]; }
    set src(path) { requests.push(path); }
  }
  const document = {createElement:tag=>new Node(tag), createElementNS:(ns,tag)=>new Node(tag)};
  const window = {
    localStorage:{
      getItem(key) { reads.push(key); return storage.get(key)??null; },
      setItem(key,value) { storage.set(key,value); },
      removeItem(key) { storage.delete(key); }
    },
    createImageBitmap:async file=>({width:1,height:1,png:file.png,close(){}})
  };
  vm.runInNewContext(script, {
    window, document, atob, Date:{now:()=>now},
    setTimeout(fn, delay) { timers.set(++seq,{fn, time:now+delay}); return seq; },
    clearTimeout(id) { timers.delete(id); }
  });
  const root = new Node('span');
  const mount = opts => window.AgentBoardReactions.mount(root, opts);
  function tick(ms) {
    now += ms;
    for (const [id,timer] of timers) if (timer.time <= now) {
      timers.delete(id);
      timer.fn();
    }
  }
  function settings(members=[member]) {
    const box=window.AgentBoardReactions.settings({document,members});
    function find(node,cls) {
      if (node.className?.split(' ').includes(cls)) return node;
      for (const child of node.children||[]) {
        const found=find(child,cls);
        if (found) return found;
      }
    }
    return cls=>find(box,'ap-face-'+cls);
  }
  return {mount,root,tick,timers,requests,settings,window,reads,storage,face:()=>root.children[0]};
}

test('eight public expressions have distinct local icons, visible labels and one shared avatar', () => {
  const f = fixture(), handle = f.mount(base);
  const paths = new Set();
  for (const [expression, text] of Object.entries({
    neutral:'平静',happy:'开心',thinking:'思考',proud:'得意',surprised:'惊讶',
    awkward:'尴尬',speechless:'无语',sad:'沮丧'
  })) {
    handle.update({event:reaction(expression,100+paths.size)});
    const face = f.face();
    assert.equal(face.dataset.apExpression,expression);
    assert.equal(face.attrs.role,'img');
    assert.equal(face.attrs['aria-label'],'阿光，'+text);
    assert.equal(face.children[1].textContent,text);
    paths.add(face.children[0].children[2].children[0].attrs.d);
    f.tick(1000);
  }
  assert.equal(paths.size,8);
  assert.deepEqual(f.requests,['/api/avatar?agent=A&v=v1']);
  handle.destroy();
  assert.equal(f.timers.size,0);
  assert.equal(f.root.children.length,0);
});

test('private, uncommitted, mismatched or unrecognized events fail closed without timers', () => {
  for (const change of [
    {committed:false},{committed:1},{authorized:false},{authorized:undefined},
    {visibility:'dm'},{member:'B'},{room:18},{expression:'__proto__'},
    {expression:['happy']},{at:101},{at:91},{at:undefined},{at:'100'}
  ]) {
    const f = fixture();
    f.mount({...base,event:{...reaction(),...change}});
    assert.equal(f.face().dataset.apExpression,'neutral',JSON.stringify(change));
    assert.equal(f.timers.size,0);
  }
});

test('hidden tables never inspect an event or private state, and disabling leaves just the same portrait', () => {
  const f = fixture();
  const options = {
    access:'owner',room:17,member,
    get event() { throw Error('must not inspect the event'); },
    get role() { throw Error('must not inspect identity'); },
    get score() { throw Error('must not inspect scores'); }
  };
  const h = f.mount(options);
  assert.equal(f.face().dataset.apExpression,'neutral');
  h.update({hidden:false,event:reaction()});
  assert.equal(f.face().dataset.apExpression,'happy');
  h.update({hidden:true});
  assert.equal(f.face().dataset.apExpression,'neutral');
  h.update({enabled:false,hidden:false,get event(){throw Error('disabled');}});
  assert.equal(f.face().children[1].hidden,true);
  const badge=f.face().children[0].children[2];
  assert.equal(badge.attrs.visibility,'hidden');
  assert.notEqual(badge.children[0].attrs.visibility,'visible');
  assert.equal(f.face().attrs['aria-label'],'阿光');
  assert.equal(f.timers.size,0);
  assert.deepEqual(f.requests,['/api/avatar?agent=A&v=v1']);
});

test('expiry uses commit time, survives refresh and rejects late snapshots after a room change', () => {
  const f = fixture(), h = f.mount({...base,event:reaction()});
  f.tick(3000);
  h.update({event:reaction()});
  f.tick(5000);
  assert.equal(f.face().dataset.apExpression,'neutral');
  h.update({event:reaction('proud',108)});
  h.update({event:reaction('sad',106)});
  assert.equal(f.face().dataset.apExpression,'proud');
  h.update({room:18});
  h.update({event:reaction('thinking',108)});
  assert.equal(f.face().dataset.apExpression,'neutral');
  assert.equal(f.timers.size,0);
  const next = f.mount({...base,event:reaction('awkward',108)});
  h.destroy();
  assert.equal(f.face().dataset.apExpression,'awkward');
  next.update({access:'guest'});
  assert.equal(f.timers.size,0);
  assert.equal(f.root.children.length,0);
});

test('guest, independent campaign and missing access cannot load even a portrait', () => {
  for (const access of ['guest','campaign',undefined]) {
    const f = fixture();
    f.mount({access,get member(){throw Error('no roster');}});
    assert.deepEqual(f.requests,[]);
    assert.equal(f.root.children.length,0);
  }
});

test('a new room requires explicit public visibility and a late event cannot clear the new expression', () => {
  const f = fixture(), h = f.mount({...base,event:reaction()});
  const next = {...reaction('sad'),room:18};
  h.update({room:18,event:next});
  assert.equal(f.face().dataset.apExpression,'neutral');
  h.update({hidden:false,event:next});
  assert.equal(f.face().dataset.apExpression,'sad');
  const [timer] = f.timers.keys();
  h.update({event:next});
  h.update({event:reaction()});
  assert.deepEqual([...f.timers.keys()],[timer]);
  assert.equal(f.face().dataset.apExpression,'sad');
  h.destroy();
});

test('fallback uses plain initials, ignores remote portraits and handles an unavailable local image', () => {
  const f = fixture();
  const h = f.mount({...base,member:{id:'A',name:'<img>',portrait:'https://invalid.example/a.png'}});
  assert.deepEqual(f.requests,[]);
  const portrait = f.face().children[0];
  assert.equal(portrait.children[0].textContent,'<');
  h.update({member:{id:'A',name:'灯塔',portrait:'/crew/test.png'}});
  assert.deepEqual(f.requests,['/crew/test.png']);
  const [fallback,photo] = f.face().children[0].children;
  photo.onerror();
  assert.equal(photo.hidden,true);
  assert.equal(fallback.textContent,'灯');
});

// Two one-pixel, opaque PNGs. Only the decoder and canvas are substituted.
const png1='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGOQq/jwHwAExAKGMOAiWwAAAABJRU5ErkJggg==';
const png2='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGOIqvjwHwAFtALCjh59uAAAAABJRU5ErkJggg==';
function picture(png=png1, type='image/png') {
  const bytes=Buffer.from(png.split(',')[1],'base64');
  return Object.assign(new Blob([bytes],{type}),{png});
}
async function choose(ui,file=picture()) {
  const input=ui('file');
  input.files=[file];
  await input.onchange();
}
function select(ui,field,value) {
  ui(field).value=value;
  ui(field).onchange();
}

test('a preview is not persisted until confirmed; replace, undo and restore affect just one slot',async()=>{
  const owner={...member,avatar:'private-version',portrait:'/crew/local.png'};
  const f=fixture(), ui=f.settings([owner,{...owner,id:'B'},{id:'C',name:'禁用',enabled:false}]);
  assert.equal(ui('member').children.length,2);
  assert.equal(ui('expression').children.length,8);
  assert.notEqual(ui('member').children[0].textContent,ui('member').children[1].textContent);
  select(ui,'expression','happy');
  await choose(ui);
  assert.equal(f.storage.size,0);
  ui('cancel').click();
  assert.equal(f.storage.size,0);
  await choose(ui);
  ui('save').click();
  assert.deepEqual([...f.storage.values()],[png1]);
  assert.doesNotMatch([...f.storage.keys()].join(),/阿光|private-version|crew/);
  await choose(ui,picture(png2));
  ui('save').click();
  assert.deepEqual([...f.storage.values()],[png2]);
  ui('undo').click();
  assert.deepEqual([...f.storage.values()],[png1]);
  select(ui,'member',ui('member').children[1].value);
  await choose(ui,picture(png2));
  ui('save').click();
  assert.deepEqual([...f.storage.values()],[png1,png2]);
  const other=ui('member').value;
  select(ui,'expression','sad');
  assert.ok(ui('reset').hidden);
  select(ui,'expression','happy');
  assert.equal(ui('member').value,other);
  ui('reset').click();
  assert.deepEqual([...f.storage.values()],[png1]);
  ui('undo').click();
  assert.deepEqual([...f.storage.values()],[png1,png2]);
  assert.deepEqual(f.requests,[]);
});

test('rejects disguised, oversized and non-PNG files before decoding, and fails without overwriting',async()=>{
  const f=fixture(),ui=f.settings();
  await choose(ui);
  ui('save').click();
  let calls=0;
  f.window.createImageBitmap=async()=>{calls++;throw Error('broken');};
  const tooWide=Buffer.from(png1.split(',')[1],'base64');
  tooWide.writeUInt32BE(1025,16);
  for (const input of [
    new Blob(['<svg><image href="https://example.invalid"/></svg>'],{type:'image/png'}),
    picture(png1,'image/svg+xml'), new Blob([tooWide],{type:'image/png'}),
    new Blob([new Uint8Array(1024*1024+1)],{type:'image/png'})
  ]) {
    await choose(ui,input);
    assert.equal(calls,0);
    assert.ok(ui('save').disabled||ui('save').hidden);
    assert.ok(ui('status').textContent);
  }
  await choose(ui);
  assert.equal(calls,1);
  assert.deepEqual([...f.storage.values()],[png1]);
});

test('late image processing cannot cross member selections; unavailable browser storage keeps drafts safe',async()=>{
  const f=fixture(),ui=f.settings([member,{id:'B',name:'乙'}]);
  const normal=f.window.createImageBitmap;
  let resume,closed=false;
  const ready=new Promise(start=>{f.window.createImageBitmap=()=>new Promise(ok=>{resume=ok;start()});});
  const late=choose(ui);
  await ready;
  select(ui,'member',ui('member').children[1].value);
  resume({width:1,height:1,png:png1,close(){closed=true;}});
  await late;
  assert.ok(closed);
  assert.ok(ui('save').disabled||ui('save').hidden);
  f.window.createImageBitmap=normal;
  await choose(ui);
  const put=f.window.localStorage.setItem;
  f.window.localStorage.setItem=()=>{throw Error('quota');};
  ui('save').click();
  assert.equal(f.storage.size,0);
  assert.match(ui('status').textContent,/空间|保存失败/);
  f.window.localStorage.setItem=put;
  ui('save').click();
  assert.deepEqual([...f.storage.values()],[png1]);
});

test('only fresh authorized events can select a custom badge; neutral expiry reads no storage',async()=>{
  const f=fixture(),ui=f.settings();
  select(ui,'expression','happy');
  await choose(ui);
  ui('save').click();
  f.reads.length=0;
  const h=f.mount({...base,hidden:true,event:reaction()});
  const badge=f.face().children[0].children[2];
  h.update({enabled:false,hidden:false,event:reaction()});
  h.update({enabled:true,event:{...reaction(),authorized:false}});
  h.update({event:{...reaction(),visibility:'dm'}});
  h.update({event:reaction('happy',91)});
  assert.equal(f.reads.length,0);
  assert.equal(badge.children.length,1);
  h.update({event:reaction()});
  const image=badge.children[1];
  assert.equal(image.attrs.href,png1);
  f.tick(3000);
  h.update({event:reaction()});
  f.tick(5000);
  assert.equal(badge.children.length,1);
  assert.equal(f.reads.length,1);
  assert.deepEqual(f.requests,['/api/avatar?agent=A&v=v1']);
  assert.equal(f.face().dataset.apExpression,'neutral');
  h.update({event:reaction('happy',108)});
  h.update({hidden:true});
  assert.equal(badge.children.length,1);
  h.destroy();
  assert.equal(f.timers.size,0);
});

test('tampered or blocked storage never turns supplied strings into asset URLs',()=>{
  const f=fixture();
  for (const value of ['https://example.invalid/test.png','data:image/svg+xml,<svg/>','data:image/png;base64,PGltZz4=',png1+'?url=bad',null]){
    f.window.localStorage.getItem=()=>{if (!value) throw Error('blocked');return value;};
    f.mount({...base,event:reaction()});
    const badge=f.face().children[0].children[2];
    assert.equal(badge.children.length,1);
    assert.equal(f.face().dataset.apExpression,'happy');
  }
  assert.ok(f.requests.every(path=>path==='/api/avatar?agent=A&v=v1'));
});

test('a custom calm expression is transient; a missing image or late decode leaves the fallback intact',async()=>{
  const f=fixture(),ui=f.settings();
  select(ui,'expression','neutral');
  await choose(ui);
  ui('save').click();
  const h=f.mount(base),badge=f.face().children[0].children[2];
  assert.equal(badge.children.length,1);
  h.update({event:reaction('neutral')});
  const first=badge.children[1];
  first.onload();
  assert.equal(badge.children[0].attrs.visibility,'hidden');
  f.tick(8000);
  assert.equal(badge.children.length,1);
  first.onload();
  assert.notEqual(badge.children[0].attrs.visibility,'hidden');
  h.update({event:reaction('neutral',108)});
  badge.children[1].onerror();
  assert.equal(badge.children.length,1);
  assert.notEqual(badge.children[0].attrs.visibility,'hidden');
  assert.equal(f.face().attrs['aria-label'],'阿光，平静');
});

test('concurrent editors cannot overwrite a newer picture from the same browser',async()=>{
  const f=fixture(),one=f.settings(),two=f.settings();
  await choose(one);
  await choose(two,picture(png2));
  one('save').click();
  two('save').click();
  assert.deepEqual([...f.storage.values()],[png1]);
  assert.match(two('status').textContent,/其他页面/);
  assert.ok(two('save').hidden);
});
