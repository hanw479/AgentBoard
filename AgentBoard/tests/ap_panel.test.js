'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const web = file => readFileSync(join(__dirname,'../web',file),'utf8');
const script = web('ap_panel.js');
const tick = () => new Promise(resolve=>setImmediate(resolve));
const copy = value => JSON.parse(JSON.stringify(value));
const ok = data => ({ok:true,data});
const error = code => ({ok:false,error:{code,message:'sensitive internal trace'}});
const lobby = (members=['A','B'])=>({game_type:'beacon',members,host:false,guests:0,options:{}});
const accepted = (id=1)=>({id,rev:2,status:'accepted',config:lobby(),can_confirm:true,
  actions:['invite.prefill','invite.revoke'],blockers:[]});

// This one synthetic AP1 host drives both the dependency-free tests and the
// temporary browser page. No external service, real avatar, card or database.
function lighthouse() {
  const ref = {memory_id:41,rev:2};
  const now = Math.floor(Date.now()/1000);
  const members = [
    {id:'A',name:'阿光',model:'offline',avatar:'sample-v1'},
    {id:'B',name:'小满',model:'offline'},
    {id:'C',name:'青禾',model:'offline'}
  ];
  const candidate = {verified:true,status:'ended',room:17,round:2,game_type:'beacon',
    body:'供能 3/3，校光 1/2，未点亮',witnesses:['A','B']};
  const memory = {...candidate,ref,kind:'event',at:now-300,round_count:1};
  const personal = {kind:'impression',ref,memory_ref:{memory_id:42,rev:1},at:now-100,
    tags:{trust:1,cooperation:1}};
  const first = {id:11,rev:1,author:'A',body:'这次只差一点，下次想和大家再试一次。',
    created:now,unread:true,unread_count:1,likes:2,comments:1,generated:true,liked:false,
    depth:0,parent_id:null,root_id:null,visibility:'public',hidden:false,room:17,
    emoji:'happy',committed:true,authorized:true};
  const second = {id:12,rev:2,author:'B',kind:'suggestion',body:'下一局开始前，一起对一遍灯塔的目标吧。',
    created:now-120,generated:true,depth:0,parent_id:null,root_id:null,likes:0,comments:0};
  const data = {
    members,candidate,memory,personal,posts:[first,second],
    comments:[{...second,id:101,depth:1,parent_id:11,root_id:11}],album:[],muted:[],invites:[],drafts:[],
    status:{enabled:false,paused:false,posts:true,comments:true,invites:false,day_limit:8,room_limit:4,
      caps:{day:20,room:4},today:{attempts:0,known_tokens:null,unknown_tokens:0},rev:1}
  };
  const hidden = new Set();
  const log = [], listeners = new Set();
  const success = value=>({ok:true,data:JSON.parse(JSON.stringify(value))});
  const fail = code=>({ok:false,error:{code,message:'internal only'}});
  const record = (name,arg)=>log.push([name,JSON.parse(JSON.stringify(arg))]);
  const host = {
    data,log,listeners,
    notify(){ for (const fn of listeners) fn(); },
    ports:{
      access:'owner',actor:'我',members,candidate,cardOwner:'A',
      subscribe(fn){listeners.add(fn); return ()=>listeners.delete(fn);},
      confirmMemory(source) {
        record('confirmMemory',source);
        data.album = [memory];
        return success({ref});
      },
      manageMemory(change){record('manageMemory',change);return success({});},
      openCard(options){record('openCard',options);return success({});},
      openSource(options){record('openSource',options);return success({});},
      openRoom(options){record('openRoom',options);return success({});},
      prefillGame(options){record('prefillGame',options);return success({});},
      async request(req) {
        const {action,payload:p={}} = req;
        record(action,req);
        const override = host.override?.(req);
        if (override !== undefined) return override;
        const post = [...data.posts,...data.comments].find(row=>row.id===(p.id||p.parent_id));
        const invite = data.invites.find(row=>row.id===p.id);
        const draft = data.drafts.find(row=>row.id===p.id);
        const visible = row=>!hidden.has(row.id) && !hidden.has(row.parent_id);
        const receipt = (id,rev)=>success({id,rev,replayed:false});
        if (req.ref && (req.ref.memory_id!==memory.ref.memory_id || req.ref.rev!==memory.ref.rev)) return fail('stale_ref');
        switch (action) {
        case 'automation.status': return success({...data.status,...(p.room?{remaining_room:3}:{})});
        case 'automation.configure': Object.assign(data.status,p); return receipt(undefined,++data.status.rev);
        case 'automation.pause': data.status.paused = true; return receipt(undefined,++data.status.rev);
        case 'automation.resume': data.status.paused = false; return receipt(undefined,++data.status.rev);
        case 'feed.list':
          return success({items:data.posts.filter(visible),muted:data.muted,more:false,before:null});
        case 'feed.detail':
          return success({post,comments:data.comments.filter(c=>visible(c)&&c.root_id===post.id),more:false,before:null});
        case 'feed.post':
          data.posts.unshift({id:21,rev:1,author:'我',generated:false,body:p.body,ref:req.ref,
            parent_id:null,root_id:null,depth:0,created:now});
          return receipt(21,1);
        case 'feed.reply': {
          const root = data.posts.find(row=>row.id===(post.root_id||post.id));
          root.comments++;
          const id = 102+data.comments.length;
          data.comments.unshift({id,rev:1,author:'我',generated:false,body:p.body,
            depth:post.depth+1,parent_id:post.id,root_id:root.id,ref:post.ref,created:now});
          return receipt(id,1);
        }
        case 'feed.like': post.liked=p.liked; post.likes+=p.liked?1:-1; return receipt(post.id,post.rev);
        case 'feed.read': {
          const root = data.posts.find(row=>row.id===(post.root_id||post.id));
          if (post.root_id) {post.unread=false;post.unread_count=0;}
          root.unread_count = Math.max(0,root.unread_count-1);
          root.unread=root.unread_count>0;
          return receipt(post.id,post.rev);
        }
        case 'feed.hide':
          if (p.hidden) hidden.add(p.id);
          else hidden.delete(p.id);
          return receipt(post.id,post.rev);
        case 'feed.delete':
          data.comments=data.comments.filter(row=>row.id!==p.id && row.parent_id!==p.id);
          data.posts=data.posts.filter(row=>row.id!==p.id);
          return receipt(post.id,post.rev+1);
        case 'feed.mute': data.muted=p.muted?[p.member]:[]; return receipt();
        case 'album.list': return success({items:data.album,next_cursor:null});
        case 'album.detail': return data.album.length ? success({
          room:memory.room,game_type:memory.game_type,witnesses:memory.witnesses,at:memory.at,
          rounds:[{round:memory.round,ref:memory.ref,body:memory.body}]
        }) : fail('source_invalid');
        case 'relation.overview': {
          const shared = [p.owner,p.peer].sort().join('')==='AB';
          const ratings = p.owner==='A' && personal.authorized!==false ?
            {trust:{value:1,at:personal.at,memory_ref:personal.memory_ref},
              cooperation:{value:1,at:personal.at,memory_ref:personal.memory_ref}} : {};
          return success({items:shared ? [{...p,shared_games:1,ratings}] : [],next_cursor:null});
        }
        case 'relation.timeline': {
          const {room,round,body,game_type,ref,at} = memory;
          const items = [p.owner,p.peer].sort().join('')==='AB' ? [{kind:'event',room,round,body,game_type,ref,at}] : [];
          if (items.length && p.owner==='A') items.unshift(personal);
          return success({items,next_cursor:null});
        }
        case 'interview.prepare': {
          if (p.members.length>6) return fail('choose_subset');
          const plan = {id:20+data.drafts.length,rev:1,ref,members:p.members,mode:p.mode,host:p.members[0],
            question:p.question||'这一局最值得一起回顾的是什么？',status:'draft',
            actions:['interview.start','interview.defer'],blockers:[]};
          data.drafts.unshift(plan);
          return success(plan);
        }
        case 'interview.list': return success({items:data.drafts,more:false});
        case 'interview.start':
          if (Object.keys(p).some(key=>key!=='id')) return fail('invalid');
          draft.status='started';
          return success({id:draft.id,rev:++draft.rev,status:'started',topic_id:30,body:'not forwarded'});
        case 'interview.defer':
          draft.status='deferred';
          draft.rev++;
          draft.actions=['interview.start'];
          return success(draft);
        case 'invite.propose': {
          if (!req.ref) return fail('invalid_source');
          const config = {game_type:memory.game_type,members:memory.witnesses,host:false,guests:0,options:{},...p};
          const invitation = {id:55,rev:1,config,status:'pending',expires_at:now+3600,can_confirm:false,
            actions:['invite.accept','invite.defer','invite.decline','invite.revoke'],blockers:[]};
          data.invites.push(invitation);
          return success(invitation);
        }
        case 'invite.list': return success({items:data.invites,more:false});
        case 'invite.accept':
          Object.assign(invite,{status:'accepted',actions:['invite.prefill','invite.revoke'],rev:invite.rev+1,
            can_confirm:true});
          return success(invite);
        case 'invite.prefill': return success({...invite,ref,body:memory.body,secret:'internal only',start:true});
        case 'invite.defer': case 'invite.decline': case 'invite.revoke':
          invite.status = {'invite.defer':'deferred','invite.decline':'declined','invite.revoke':'revoked'}[action];
          invite.rev++;
          invite.actions = invite.status==='deferred'?invite.actions.filter(a=>a!=='invite.defer'):[];
          return success(invite);
        default: return fail('unsupported');
        }
      }
    }
  };
  return host;
}

// Minimal DOM for the actual delegated events. Browser assertions below cover
// native form submission, focus, accessibility names, colors and layout.
function pageFixture() {
  class Node {
    constructor(tag) {
      this.ownerDocument = document;
      this.nodeType = 1;
      this.tagName = tag;
      this.attrs = {};
      this.listeners = {};
      this.dataset = {};
      this.children = [];
      this.value = '';
    }
    get textContent() { return this.children.map(n=>n.textContent??n).join(''); }
    set textContent(s) { this.replaceChildren(s); }
    append(...children) {
      for (const n of children) {
        if (n?.nodeType) { n.remove(); n.parent = this; }
        this.children.push(n);
      }
    }
    replaceChildren(...children) {
      for (const n of this.children) if (n?.nodeType) n.parent=null;
      this.children=[];
      this.append(...children);
    }
    remove() {
      if (this.parent) this.parent.children=this.parent.children.filter(n=>n!==this);
      this.parent=null;
    }
    contains(node) { return node===this || !!node?.parent && this.contains(node.parent); }
    setAttribute(k,v) { this.attrs[k]=String(v); }
    closest(tag) { return this.tagName===tag ? this:this.parent?.closest(tag); }
    querySelectorAll(s) {
      const matches = n=>s==='[data-ap-key]' ? n.dataset.apKey!==undefined : s.split(',').includes(n.tagName);
      return this.children.filter(n=>n?.nodeType).flatMap(n=>[...(matches(n)?[n]:[]),...n.querySelectorAll(s)]);
    }
    addEventListener(k,fn) { (this.listeners[k]??=new Set()).add(fn); }
    removeEventListener(k,fn) { this.listeners[k]?.delete(fn); }
    focus() { document.activeElement=this; }
    emit(type,event={}) {
      for (let n=this;n;n=n.parent) {
        for (const fn of n.listeners[type]||[]) fn({type,target:this,preventDefault(){},stopPropagation(){},...event});
      }
    }
  }
  const document = {createElement:tag=>new Node(tag),createElementNS:(ns,tag)=>new Node(tag)};
  const root = new Node('div'), window = {};
  vm.runInNewContext(script,{window,document,crypto:webcrypto},{filename:'ap_panel.js'});
  const demo = lighthouse();
  const mount = (ports=demo.ports)=>window.AgentBoardAfterparty.mount(root,ports);
  const find = key=>root.querySelectorAll('[data-ap-key]').find(n=>n.dataset.apKey===key);
  function node(key) {
    const el = find(key);
    assert.ok(el,'Missing '+key+' in '+root.textContent);
    return el;
  }
  async function click(id) {
    const elem = node(id);
    assert.ok(!elem.disabled,id+' should be enabled');
    elem.focus();
    if (elem.type==='submit') elem.closest('form').emit('submit');
    else elem.emit('click');
    await tick();
  }
  async function change(id,value) {
    const el = node(id);
    el[typeof value==='boolean'?'checked':'value']=value;
    if (el.oninput) el.oninput();
    else el.emit('change');
    await tick();
  }
  const calls = name=>demo.log.filter(row=>row[0]===name).map(row=>row[1]);
  return {demo,root,mount,find,node,click,change,calls,focus:()=>document.activeElement?.dataset.apKey};
}

test('lighthouse from the verified candidate to an interview and a source-free changed lobby', async()=>{
  const {demo,root,mount,click,change,calls,focus} = pageFixture();
  const handle = mount();
  await handle.ready;
  assert.deepEqual(demo.log.map(row=>row[0]),['feed.list','automation.status']);
  assert.deepEqual(calls('automation.status')[0],{action:'automation.status',payload:{room:17}});
  assert.match(root.textContent,/供能 3\/3，校光 1\/2，未点亮/);
  await click('source-ending');
  assert.deepEqual(calls('openSource'),[{room:17,round:2,channel:'public',god:false,roster:false}]);
  await click('remember');
  assert.deepEqual(calls('confirmMemory'),[{room:17,round:2,automation_rev:1}]);
  assert.deepEqual(calls('album.detail'),[{action:'album.detail',ref:{memory_id:41,rev:2}}]);
  assert.equal(focus(),'back');
  await click('source-record');
  assert.deepEqual(calls('openSource')[1],{ref:{memory_id:41,rev:2},room:17,round:2,channel:'public',god:false,roster:false});
  await click('interview');
  assert.deepEqual(calls('interview.prepare'),[]);
  await click('prepare');
  assert.deepEqual(calls('interview.prepare')[0].payload,{members:['A','B'],mode:'handoff'});
  assert.equal(calls('interview.start').length,0);
  assert.doesNotMatch(root.textContent,/青禾/);
  await click('start');
  const [request] = calls('interview.start');
  assert.deepEqual(request.ref,{memory_id:41,rev:2});
  assert.deepEqual(request.payload,{id:20});
  assert.equal(request.expected_rev,1);
  assert.deepEqual(calls('openRoom'),[{topic:30}]);
  await click('propose');
  await change('choose-B',false);
  await change('choose-C',true);
  assert.match(root.textContent,/不附带旧局来源/);
  await click('send-invite');
  const [proposal] = calls('invite.propose');
  assert.deepEqual(proposal.payload,{game_type:'beacon',members:['A','C']});
  assert.deepEqual(proposal.ref,{memory_id:41,rev:2});
  await click('accept-55');
  assert.equal(calls('invite.prefill')[0].expected_rev,2);
  assert.deepEqual(calls('prefillGame'),[lobby(['A','C'])]);
  assert.doesNotMatch(root.textContent,/供能|internal only/);
  for (const [name,req] of demo.log) if (name.includes('.') && name!=='automation.status') {
    assert.doesNotMatch(JSON.stringify(req),/"(?:body|witnesses|actor|author|role|identity|model|god|room|round)"/);
    if (!name.endsWith('.list') && !['album.detail','automation.status','invite.prefill'].includes(name)) {
      assert.match(req.request_id,/^[a-f0-9]{32}$/);
    }
  }
  handle.destroy();
  assert.equal(root.textContent,'');
  assert.equal(demo.listeners.size,0);
});

test('curation stays with the versioned memory ports, never reuses a personal view in the album or feed', async()=>{
  const {demo,mount,click,change,root,calls,find} = pageFixture();
  const {personal,memory} = demo.data;
  demo.data.album.push(memory,{...memory,...personal});
  demo.data.posts.push({...demo.data.posts[0],...personal,id:15,body:'仅 A 的个人看法'});
  const h = mount();
  await h.ready;
  assert.doesNotMatch(root.textContent,/仅 A/);
  await click('tab-album');
  assert.doesNotMatch(root.textContent,/仅 A/);
  await click('album-41');
  assert.equal(find('revise-record'),undefined);
  await click('forget-record');
  await click('tab-relations');
  assert.match(root.textContent,/信任 · 正向/);
  await click('source-entry-42');
  assert.deepEqual(calls('openSource')[0],{ref:personal.ref,channel:'public',god:false,roster:false});
  await click('card-from');
  assert.deepEqual(calls('openCard'),[{member:'A',section:'bonds'}]);
  await click('locate-entry-42');
  assert.deepEqual(calls('openCard')[1],{member:'A',section:'bonds',ref:personal.memory_ref});
  await click('revise-entry-42');
  assert.deepEqual(calls('manageMemory'),[
    {operation:'forget',member:'A',ref:{memory_id:41,rev:2}},
    {operation:'revise',member:'A',ref:{memory_id:42,rev:1}}
  ]);
  await click('swap');
  assert.match(root.textContent,/已确认共同参与 1 局/);
  assert.doesNotMatch(root.textContent,/信任 · 正向/);
  demo.data.personal.authorized = false;
  await click('swap');
  assert.doesNotMatch(root.textContent,/信任 · 正向/);
  assert.deepEqual(calls('relation.timeline').at(-2).payload,{owner:'B',peer:'A'});
  await change('to','C');
  assert.match(root.textContent,/尚不了解/);
  h.destroy();
});

test('only roster IDs on the verified game open a holder-specific opinion dialog',async()=>{
  const {demo,mount,click,change,calls,node}=pageFixture();
  const name='guest:regular';
  demo.data.members[1].id=name;
  demo.data.candidate.witnesses=['A',name];
  demo.data.memory.witnesses=['A',name];
  const h=mount();
  await h.ready;
  await click('remember');
  const holder=node('memory-holder');
  assert.equal(holder.value,'A');
  assert.doesNotMatch(holder.textContent,/青禾/);
  await change('memory-holder',name);
  await click('opine-record');
  assert.deepEqual(calls('manageMemory'),[{member:name,operation:'opine',ref:demo.data.memory.ref}]);
  assert.equal(calls('feed.post').length,0);
  h.destroy();
});

test('a parked comment is dropped after a successful late send, never replayed on its own',async()=>{
  const {demo,mount,click,change,calls,node}=pageFixture();
  const h=mount();
  await h.ready;
  let complete;
  demo.override=req=>req.action==='feed.reply'?new Promise(resolve=>{complete=resolve;}):undefined;
  await click('detail-11');
  await change('text','已经确认发出');
  await click('submit');
  await click('tab-invites');
  complete(ok({id:115,rev:1,replayed:false}));
  await tick();
  await click('tab-feed');
  await click('detail-11');
  assert.equal(node('text').value,'');
  assert.equal(calls('feed.reply').length,1);
  h.destroy();
});

test('comment drafts survive settings and navigation only on their original thread and reply', async()=>{
  const {demo,mount,click,change,node,find,calls} = pageFixture();
  const h = mount();
  await h.ready;
  await click('detail-11');
  await click('reply-101');
  await change('text','先核对目标，再各自确认。');
  await click('settings');
  await click('back');
  assert.equal(node('text').value,'先核对目标，再各自确认。');
  assert.ok(find('cancel-reply'));
  await click('tab-invites');
  await click('tab-feed');
  await click('detail-12');
  assert.equal(node('text').value,'');
  await change('text','另一条动态');
  await click('back');
  await click('detail-11');
  assert.equal(node('text').value,'先核对目标，再各自确认。');
  assert.ok(find('cancel-reply'));
  assert.equal(calls('feed.reply').length,0);
  demo.override = req=>req.action==='feed.reply'?error('offline'):undefined;
  await click('submit');
  await click('settings');
  await click('back');
  demo.override = undefined;
  await click('submit');
  const [first,retry] = calls('feed.reply');
  assert.equal(first.payload.parent_id,101);
  assert.deepEqual(retry,first);
  await click('back');
  await click('detail-11');
  assert.equal(node('text').value,'');
  assert.ok(!find('cancel-reply'));
  await click('back');
  await click('detail-12');
  assert.equal(node('text').value,'另一条动态');
  h.destroy();
  const next=mount();
  await next.ready;
  await click('detail-12');
  assert.equal(node('text').value,'');
  next.destroy();
});

test('draft restoration requires a current source, available parent and unchanged authorization', async()=>{
  for(const cause of ['revision','recipient','permission','scope']){
    const {demo,mount,click,change,node,find,calls} = pageFixture();
    const {posts,comments,memory} = demo.data;
    posts[0].ref={...memory.ref};
    comments[0].ref={...memory.ref};
    const h = mount();
    await h.ready;
    await click('detail-11');
    await click('reply-101');
    await change('text','只给当时在场的人');
    await click('settings');
    if(cause==='revision')posts[0].ref.rev++;
    if(cause==='scope')delete posts[0].ref;
    if(cause==='recipient')comments.length=0;
    if(cause==='permission')demo.override=req=>req.action==='feed.detail'?error('forbidden'):undefined;
    await click('back');
    if(cause==='permission'){
      assert.ok(!find('text'));
      demo.override=undefined;
      await h.refresh();
    }
    assert.equal(node('text').value,'');
    assert.ok(!find('cancel-reply'));
    assert.deepEqual(calls('feed.reply'),[]);
    h.destroy();
  }
});

test('local posts and shared reflections have separate unsent text and respect cancel',async()=>{
  const {mount,click,change,node,calls}=pageFixture();
  const h=mount();
  await h.ready;
  await click('compose');
  await change('text','仅本机的草稿');
  await click('settings');
  await click('back');
  assert.equal(node('text').value,'仅本机的草稿');
  await click('tab-feed');
  await click('remember');
  await click('compose');
  assert.equal(node('text').value,'');
  await change('text','本局的感想');
  await click('cancel-compose');
  await click('compose');
  assert.equal(node('text').value,'');
  await click('tab-feed');
  assert.equal(node('text').value,'仅本机的草稿');
  await click('cancel-compose');
  await click('compose');
  assert.equal(node('text').value,'');
  assert.deepEqual(calls('feed.post'),[]);
  h.destroy();
});

test('owner can host, nominate an interviewee and keep the public question out of hidden data',async()=>{
  const {demo,mount,click,change,calls,root}=pageFixture();
  const {memory}=demo.data;
  demo.data.album=[memory];
  demo.override=req=>req.action==='interview.prepare'?ok({
    ...req.payload,ref:req.ref,id:23,rev:1,status:'draft',actions:['interview.start'],blockers:[]
  }):undefined;
  const panel=mount({...demo.ports,ref:memory.ref,intent:'interview'});
  await panel.ready;
  assert.equal(calls('interview.prepare').length,0);
  await change('host','');
  await change('guest','B');
  await change('question','如何分配校光？');
  await click('prepare');
  assert.deepEqual(calls('interview.prepare')[0].payload,
    {members:['A','B'],host:null,guest:'B',mode:'handoff',question:'如何分配校光？'});
  assert.match(root.textContent,/我来主持/);
  assert.match(root.textContent,/小满/);
  assert.equal(calls('interview.start').length,0);
  panel.destroy();
});

test('public round switching never confirms the previous choice and explicit filters reset paging',async()=>{
  const {demo,mount,click,change,calls,root}=pageFixture();
  const candidate=demo.data.candidate;
  const panel=mount({...demo.ports,candidates:[{...candidate,round:1,body:'第一轮的结果'},candidate]});
  await panel.ready;
  await change('candidate-round','1');
  assert.match(root.textContent,/第一轮的结果/);
  await click('remember');
  assert.deepEqual(calls('confirmMemory'),[{room:17,round:1,automation_rev:1}]);
  await panel.update({tab:'relations',cardOwner:'B',peer:'A'});
  await change('game-filter','beacon');
  await change('period-filter','7');
  const filter=calls('relation.timeline').at(-1).payload;
  assert.deepEqual([filter.owner,filter.peer,filter.game_type],['B','A','beacon']);
  assert.ok(Math.abs(filter.since+7*86400-Date.now()/1000)<3);
  assert.deepEqual(filter,calls('relation.overview').at(-1).payload);
  panel.destroy();
});

test('an invitation binds the lobby handoff to its receipt and offers an explicit cross-game replacement',async()=>{
  const {demo,mount,click,change,calls,root}=pageFixture();
  const {memory}=demo.data;
  demo.data.album=[memory];
  const handoffs=[];
  const panel=mount({...demo.ports,tab:'invites',prefillGame:(config,ticket)=>{
    handoffs.push(copy({config,ticket}));return ok({});
  }});
  demo.data.invites=[{...accepted(),initiator:{kind:'member',id:'A'},room:17,round:2,ref:memory.ref,
    reason:memory.body}];
  await panel.ready;
  await panel.refresh();
  assert.match(root.textContent,/阿光/);
  assert.match(root.textContent,/校光/);
  await click('prefill-1');
  assert.deepEqual(handoffs,[{config:lobby(),ticket:{id:1,rev:2}}]);
  await panel.update({ref:memory.ref,intent:'invite'});
  await change('invite-game','millions');
  await change('host-seat',true);
  await click('send-invite');
  assert.deepEqual(calls('invite.propose').at(-1).payload,
    {members:['A','B'],game_type:'millions',host:true});
  panel.destroy();
});


test('a stale page, swapped direction or previous owner mount cannot populate the active view', async()=>{
  const {demo,mount,click,root,calls,find} = pageFixture();
  let finish,first = true;
  demo.override = req=>{
    if (first && req.action==='feed.list') {
      first = false;
      return new Promise(resolve=>{finish=resolve;});
    }
  };
  const old = mount();
  assert.match(root.textContent,/正在读取/);
  const current = mount();
  await current.ready;
  assert.equal(demo.listeners.size,1);
  old.destroy();
  const currentText = root.textContent;
  finish(ok({items:[]}));
  await old.ready;
  assert.equal(root.textContent,currentText);
  let delayed;
  demo.override = req=>{
    if (req.action==='relation.timeline' && req.payload.owner==='A') {
      return new Promise(resolve=>{ delayed=resolve; });
    }
  };
  await click('tab-relations');
  assert.ok(find('swap'));
  await click('swap');
  delayed(ok({items:[demo.data.personal]}));
  await tick();
  assert.match(root.textContent,/已确认共同参与 1 局/);
  assert.doesNotMatch(root.textContent,/信任 · 正向/);
  const n = calls('relation.timeline').length;
  demo.notify();
  await tick();
  assert.equal(calls('relation.timeline').length,n+1);
  await current.update({access:'guest'});
  assert.equal(demo.listeners.size,0);
  assert.equal(root.textContent,'');
  demo.notify();
  assert.equal(calls('relation.timeline').length,n+1);
});

test('management is opt-in, and a finished but unverified or duplicate-seat table cannot be saved', async()=>{
  for (const access of ['guest','campaign',undefined]) {
    const {mount,root,demo} = pageFixture();
    await mount({access,get members(){throw Error('no roster');},request:demo.ports.request}).ready;
    assert.equal(root.textContent,'');
    assert.deepEqual(demo.log,[]);
  }
  for (const invalid of [
    {status:'scoring'},{verified:false},{game_type:'trpg'},{witnesses:['A','A']},
    {witnesses:['我','A']},{witnesses:['A','B','A']},{witnesses:['A',' B']},
    {witnesses:['A','guest']},{game_type:'wolf',round:2},{round:0}
  ]) {
    const {demo,mount,find,root} = pageFixture();
    const h = mount({...demo.ports,candidate:{...demo.data.candidate,...invalid}});
    await h.ready;
    assert.ok(!find('remember'));
    assert.doesNotMatch(root.textContent,/供能/);
    h.destroy();
  }
});

test('source revision and forgetting invalidate pending drafts, interviews and late navigation', async()=>{
  for (const mode of ['revision','forgotten','navigate','destroy']) {
    const {demo,mount,root,calls,click,find} = pageFixture();
    const h = mount();
    await h.ready;
    await click('remember');
    await click('interview');
    await click('prepare');
    let complete;
    demo.override = req=>{
      if (req.action==='interview.start') return new Promise(resolve=>{complete=resolve;});
    };
    await click('start');
    assert.equal(find('start').disabled,true);
    if (mode==='revision') {
      demo.data.memory.ref={memory_id:41,rev:3};
      demo.notify();
    } else if (mode==='forgotten') {
      demo.data.album=[];
      demo.notify();
    } else if (mode==='navigate') await click('tab-feed');
    else h.destroy();
    complete(ok({id:20,rev:2,status:'started',topic_id:33}));
    await tick();
    assert.equal(calls('openRoom').length,0);
    assert.ok(!find('start'));
    assert.doesNotMatch(root.textContent,/供能|internal only/);
    if (mode==='revision') assert.match(root.textContent,/来源版本/);
    if (mode==='forgotten') assert.match(root.textContent,/失效/);
    h.destroy();
  }
});

test('feed controls use actual replies and stable member IDs, with explicit confirmation and focus return', async()=>{
  const {demo,mount,click,change,find,node,focus,root,calls} = pageFixture();
  demo.data.members[1].name='阿光';
  const h = mount();
  await h.ready;
  assert.match(root.textContent,/阿光 · B/);
  await click('unread');
  assert.equal(find('detail-12'),undefined);
  await click('detail-11');
  await click('read-11');
  await click('back');
  assert.match(root.textContent,/没有未读/);
  assert.deepEqual(calls('feed.read')[0].payload,{id:11});
  assert.equal(calls('feed.read')[0].expected_rev,1);
  await click('unread');
  await click('mute-B');
  assert.match(node('mute-B').textContent,/取消静音/);
  await click('mute-B');
  await click('mute-B');
  const mutes = calls('feed.mute');
  assert.deepEqual(mutes.map(m=>m.payload),[
    {member:'B',muted:true},{member:'B',muted:false},{member:'B',muted:true}
  ]);
  assert.notEqual(mutes[0].request_id,mutes[2].request_id);
  await click('like-11');
  assert.equal(node('like-11').attrs['aria-pressed'],'true');
  assert.equal(calls('feed.like')[0].expected_rev,1);
  await click('detail-11');
  assert.equal(focus(),'back');
  node('back').emit('keydown',{key:'Escape'});
  await tick();
  assert.equal(focus(),'detail-11');
  await click('detail-11');
  await change('text','<img onerror=bad>回到岸边');
  await click('submit');
  assert.deepEqual(calls('feed.reply')[0].payload,{parent_id:11,body:'<img onerror=bad>回到岸边'});
  assert.match(root.textContent,/<img onerror=bad>/);
  assert.equal(root.querySelectorAll('img').length,0);
  await click('hide-comment-101');
  await click('confirm');
  assert.deepEqual(calls('feed.hide')[0].payload,{id:101,hidden:true});
  assert.ok(!find('hide-comment-101'));
  await click('undo-hide');
  assert.deepEqual(calls('feed.hide')[1].payload,{id:101,hidden:false});
  assert.ok(find('hide-comment-101'));
  await click('delete-11');
  assert.equal(focus(),'cancel-confirm');
  await click('cancel-confirm');
  assert.equal(focus(),'delete-11');
  assert.deepEqual(calls('feed.delete'),[]);
  await click('delete-11');
  await click('confirm');
  assert.ok(!find('detail-11'));
  await click('compose');
  await change('text','请先对齐目标。');
  await click('submit');
  assert.deepEqual(calls('feed.post')[0].payload,{body:'请先对齐目标。'});
  assert.match(root.textContent,/请先对齐目标/);
  h.destroy();
});


test('write retries are explicit, reuse the request ID, preserve typed text and never imply success on errors', async()=>{
  const {demo,mount,change,click,node,root,calls} = pageFixture();
  const h = mount();
  await h.ready;
  await click('compose');
  await change('text','岸边的钟响了。');
  demo.override = req=>{if (req.action==='feed.post') throw Error('transport details');};
  await click('submit');
  assert.equal(node('text').value,'岸边的钟响了。');
  assert.match(root.textContent,/连接中断/);
  assert.doesNotMatch(root.textContent,/transport details|已发布/);
  demo.override = undefined;
  await click('retry');
  const [first,second] = calls('feed.post');
  assert.deepEqual(first,second);
  assert.match(root.textContent,/已发布/);
  demo.override = req=>req.action==='feed.like' ? {ok:true}:undefined;
  await click('like-11');
  assert.match(root.textContent,/有效结果/);
  assert.equal(node('like-11').attrs['aria-pressed'],'false');
  h.destroy();
});

test('unverified successes keep the exact draft request until an edit, including after remount',async()=>{
  for (const action of ['feed.post','feed.reply','interview.prepare']) {
    for (const bad of ['missing-id','wrong-request']) for (const reopen of [false,true]) {
      const {demo,mount,click,change,node,find,calls,root}=pageFixture();
      const interview=action==='interview.prepare', reply=action==='feed.reply';
      const field=interview?'question':'text', send=interview?'prepare':'submit';
      const {memory}=demo.data;
      demo.data.album=[memory];
      const ports={...demo.ports,draftStore:new Map()};
      if (interview) Object.assign(ports,{ref:memory.ref,intent:'interview'});
      let panel=mount(ports);await panel.ready;
      if (reply) {await click('detail-11');await click('reply-101');}
      else if (!interview) await click('compose');
      demo.override=req=>{
        if (req.action!==action) return;
        const data=interview ? {...req.payload,ref:req.ref,host:'A',rev:1,status:'draft',actions:['interview.start']} :
          {rev:1,replayed:false};
        return bad==='missing-id'?ok(data):{...ok({...data,id:81}),request_id:'not-this-write'};
      };
      await change(field,'保留原稿');await click(send);
      assert.equal(node(field).value,'保留原稿');
      assert.match(root.textContent,/未收到有效结果.*原请求编号/);
      if (reopen) {
        panel.destroy();panel=mount(ports);await panel.ready;
        if (reply) {await click('detail-11');assert.ok(find('cancel-reply'));}
        assert.equal(node(field).value,'保留原稿');
        await click(send);
      } else await click('retry');
      const [first,second]=calls(action);
      assert.deepEqual(second,first);
      assert.equal(node(field).value,'保留原稿');
      await change(field,'重新编辑');
      assert.ok(!find('retry'));
      await click(send);
      const edited=calls(action)[2];
      assert.notEqual(edited.request_id,first.request_id);
      demo.override=undefined;
      await click(send);
      assert.deepEqual(calls(action)[3],edited);
      assert.ok(!find(field)?.value);
      assert.equal(calls('interview.start').length,0);
      panel.destroy();
    }
  }
});

test('owner memory keeps text and its retry across close, without restoring another owner or directory',async()=>{
  for (const boundary of ['same','access','directory','actor','cancel']) {
    const {demo,mount,click,change,find,node,calls}=pageFixture();
    const ports={...demo.ports,draftStore:new Map()};
    const handle=mount(ports);
    await handle.ready;
    await click('compose');
    await change('text','关窗前的内容');
    demo.override=req=>req.action==='feed.post'?error('offline'):undefined;
    await click('submit');
    if (boundary==='cancel') await click('cancel-compose');
    if (boundary==='access') await handle.update({access:'guest'});
    else handle.destroy();
    if (boundary==='directory') ports.members=ports.members.slice(0,2);
    if (boundary==='actor') ports.actor='另一房主';
    let ready;
    demo.override=req=>req.action==='feed.list'?new Promise(resolve=>{ready=resolve;}):undefined;
    const again=mount(ports);
    await tick();
    assert.ok(!find('text'));
    ready(ok({items:[]}));
    await again.ready;
    demo.override=null;
    assert.equal(calls('feed.post').length,1);
    if (boundary==='same') {
      assert.equal(node('text').value,'关窗前的内容');
      await click('submit');
      assert.deepEqual(calls('feed.post')[0],calls('feed.post')[1]);
    } else assert.ok(!find('text'),boundary);
    again.destroy();
    assert.equal(ports.draftStore.size,0);
  }
});

test('an in-memory store from a different document cannot introduce a draft',async()=>{
  const prior=pageFixture(),next=pageFixture();
  const draftStore=new Map();
  const panel=prior.mount({...prior.demo.ports,draftStore});
  await panel.ready;await prior.click('compose');await prior.change('text','只在原页面');
  panel.destroy();
  const changed=next.mount({...next.demo.ports,draftStore});
  await changed.ready;
  assert.ok(!next.find('text'));
  assert.equal(draftStore.size,0);
  changed.destroy();
});

test('reopening a reply rechecks its thread, parent, revision and visibility before showing text',async()=>{
  for (const cause of ['same','hidden','revision','recipient','parent','audience','source','revoked']) {
    const {demo,mount,click,change,find,node,calls}=pageFixture();
    const ports={...demo.ports,draftStore:new Map()};
    const post=demo.data.posts[0],parent=demo.data.comments[0];
    post.ref=parent.ref={...demo.data.memory.ref};
    const handle=mount(ports);
    await handle.ready;
    await click('detail-11'); await click('reply-101'); await change('text','只给这条回复');
    demo.override=req=>req.action==='feed.reply'?error('offline'):undefined;
    await click('submit');handle.destroy();
    const again=mount(ports);
    await again.ready;
    await click('detail-12');
    assert.equal(node('text').value,'');
    await click('back');
    if (cause==='hidden') parent.hidden=true;
    if (cause==='revision') post.rev++;
    if (cause==='recipient') parent.author='C';
    if (cause==='parent') parent.rev++;
    if (cause==='audience') post.visibility='local';
    if (cause==='source') post.ref.rev++;
    if (cause==='revoked') demo.override=req=>req.action==='feed.detail'?error('forbidden'):undefined;
    await click('detail-11');
    assert.equal(calls('feed.reply').length,1);
    demo.override=null;
    if (cause==='revoked') {
      assert.ok(!find('text'));
      await again.refresh();
    }
    if (cause==='same') {
      assert.equal(node('text').value,'只给这条回复');
      assert.ok(find('cancel-reply'));
      await click('submit');
      assert.deepEqual(calls('feed.reply')[1],calls('feed.reply')[0]);
    } else assert.equal(node('text').value,'',cause);
    again.destroy();
  }
});

test('a question and chosen speakers return only for the verified round and its original witnesses',async()=>{
  for (const cause of ['same','newRound','newRoster','disabled','forgotten','cancel']) {
    const {demo,mount,click,change,find,node,calls}=pageFixture();
    const {memory}=demo.data;
    memory.witnesses=['A','B','C'];
    demo.data.album=[memory];
    const ports={...demo.ports,ref:memory.ref,intent:'interview',draftStore:new Map()};
    const handle=mount(ports);
    await handle.ready;
    await change('choose-C',false);
    await change('host','B');await change('guest','A');
    await change('mode','free');await change('question','这轮如何分工？');
    await click('settings');await click('back');
    assert.equal(node('question').value,'这轮如何分工？');
    assert.equal(node('host').value,'B');assert.equal(node('guest').value,'A');
    assert.equal(node('choose-C').checked,false);
    assert.equal(node('mode').value,'free');
    demo.override=req=>req.action==='interview.prepare'?error('offline'):undefined;
    await click('prepare');
    if (cause==='cancel') await click('cancel-editor');
    handle.destroy();
    if (cause==='newRound') memory.round++;
    if (cause==='newRoster') memory.witnesses=['A','B'];
    if (cause==='disabled') ports.members[0].enabled=false;
    if (cause==='forgotten') demo.data.album=[];
    const next=mount(ports);
    await next.ready;
    assert.equal(calls('interview.prepare').length,1);
    if (cause==='same') {
      assert.equal(node('question').value,'这轮如何分工？');
      await click('prepare');
      const [first,second]=calls('interview.prepare');
      assert.deepEqual(first,second);
      assert.deepEqual(second.payload,{members:['B','A'],guest:'A',mode:'free',question:'这轮如何分工？'});
      await change('question','另一个问题');await click('prepare');
      assert.notEqual(calls('interview.prepare')[2].request_id,first.request_id);
    } else assert.ok(!find('question')?.value,cause);
    assert.equal(calls('interview.start').length,0);
    next.destroy();
  }
});

test('a late success cannot navigate or remove a newer edit parked after a remount',async()=>{
  const {demo,mount,click,change,node,calls}=pageFixture();
  const ports={...demo.ports,draftStore:new Map()};
  const old=mount(ports);
  await old.ready;
  let finish;
  demo.override=req=>req.action==='feed.post'?new Promise(resolve=>{finish=resolve;}):undefined;
  await click('compose');await change('text','最初的编辑');await click('submit');
  old.destroy();
  const current=mount(ports);await current.ready;
  await change('text','修改后的编辑');await click('settings');
  finish(ok({id:22,rev:1,replayed:false}));await tick();
  assert.ok(node('enabled'));
  await click('back');assert.equal(node('text').value,'修改后的编辑');
  assert.equal(calls('feed.post').length,1);
  current.destroy();
});

test('a restored editor settles only its own complete late receipt without navigating or resubmitting',async()=>{
  for (const action of ['feed.post','feed.reply','interview.prepare']) {
    for (const remount of [false,true]) for (const result of ['ok','edit','offline','malformed','wrong-id']) {
      const {demo,mount,click,change,node,find,calls}=pageFixture();
      const interview=action==='interview.prepare', reply=action==='feed.reply';
      const field=interview?'question':'text', send=interview?'prepare':'submit';
      const {memory}=demo.data;
      memory.witnesses=['A','B','C'];
      demo.data.album=[memory];
      const ports={...demo.ports,draftStore:new Map()};
      if (interview) Object.assign(ports,{ref:memory.ref,intent:'interview'});
      let panel=mount(ports);
      await panel.ready;
      if (reply) {await click('detail-11');await click('reply-101');}
      else if (!interview) await click('compose');
      let finish;
      demo.override=req=>req.action===action?new Promise(resolve=>{finish=resolve;}):undefined;
      await change(field,'原始内容');await click(send);
      if (remount) {
        panel.destroy();
        panel=mount(ports);
        await panel.ready;
        if (reply) await click('detail-11');
      } else {
        await click('settings');await click('back');
      }
      assert.equal(node(field).value,'原始内容');
      if (result==='edit') {
        if (interview) {await change('choose-C',false);await change('host','B');}
        else await change(field,'重新编辑');
      } else if (!node(send).disabled) await click(send);
      assert.equal(calls(action).length,1);
      const request=calls(action)[0];
      const receipt=interview ? {id:7,rev:1,...request.payload,host:'A',ref:memory.ref,
        status:'draft',actions:['interview.start']} : {id:22,rev:1,replayed:false};
      if (result==='malformed') {
        if (interview) receipt.members=['A','B'];
        else delete receipt.id;
      }
      finish(result==='offline'?error('offline'):{...ok(receipt),request_id:result==='wrong-id'?'other':request.request_id});
      await tick();
      assert.equal(calls(action).length,1);
      assert.equal(calls('interview.start').length,0);
      assert.ok(!find('start'));
      if (result==='ok') {
        assert.ok(!find(field)?.value && !find('cancel-reply'));
        assert.ok(find(interview?'drafts':reply?'text':'compose'));
      } else {
        assert.equal(node(field).value,result==='edit'&&!interview?'重新编辑':'原始内容');
        if (interview && result==='edit') {
          assert.equal(node('host').value,'B');
          assert.equal(node('choose-C').checked,false);
        }
        if (reply) assert.ok(find('cancel-reply'));
        demo.override=req=>req.action===action?error('offline'):undefined;
        await click(send);
        assert.equal(calls(action)[1].request_id===request.request_id,result!=='edit');
      }
      panel.destroy();
    }
  }
});

test('another foreground action retains its lock while a restored draft settles',async()=>{
  const {demo,mount,click,change,find,node,calls}=pageFixture();
  let posted,replayed;
  demo.override=req=>req.action==='feed.post'?new Promise(resolve=>{posted=resolve;}):undefined;
  demo.ports.openSource=()=>new Promise(resolve=>{replayed=resolve;});
  const panel=mount();await panel.ready;
  await click('compose');await change('text','只发一次');await click('submit');
  await click('settings');await click('back');
  await click('source-ending');
  posted(ok({id:22,rev:1,replayed:false}));await tick();
  assert.equal(node('source-ending').disabled,true);
  replayed(ok({}));await tick();
  assert.ok(!find('text') && !node('compose').disabled);
  assert.equal(calls('feed.post').length,1);
  panel.destroy();
});

test('returning to the thread after an offline reply retires the old destination and its retry',async()=>{
  const {demo,mount,click,change,find,calls}=pageFixture();
  const panel=mount();
  await panel.ready;
  await click('detail-11');await click('reply-101');await change('text','发给原帖');
  demo.override=req=>req.action==='feed.reply'?error('offline'):undefined;
  await click('submit');
  assert.ok(find('retry'));
  await click('cancel-reply');
  assert.ok(!find('retry'));
  await click('submit');
  const [first,next]=calls('feed.reply');
  assert.equal(first.payload.parent_id,101);
  assert.equal(next.payload.parent_id,11);
  assert.notEqual(first.request_id,next.request_id);
  panel.destroy();
});

test('a late prepare receipt cannot retire a later host or speaker selection',async()=>{
  const {demo,mount,click,change,node,calls}=pageFixture();
  const {memory}=demo.data;
  demo.data.album=[memory];
  const ports={...demo.ports,ref:memory.ref,intent:'interview',draftStore:new Map()};
  const prior=mount(ports);await prior.ready;
  let finish;
  demo.override=req=>req.action==='interview.prepare'?new Promise(resolve=>{finish=resolve;}):undefined;
  await change('question','重新安排发言');await click('prepare');
  prior.destroy();
  const next=mount(ports);await next.ready;
  await change('host','B');await change('guest','A');await click('settings');
  finish(ok({id:7,rev:1,ref:memory.ref,host:'A',members:['A','B'],mode:'handoff',question:'重新安排发言',
    status:'draft',actions:['interview.start']}));
  await tick();await click('back');
  assert.equal(node('host').value,'B');
  assert.equal(node('guest').value,'A');
  assert.equal(node('question').value,'重新安排发言');
  assert.equal(calls('interview.start').length,0);
  next.destroy();
});

test('delayed public replay checks the original page after resolving the album source',async()=>{
  for (const change of ['none','route','refresh','destroy']) {
    const {demo,mount,click,calls}=pageFixture();
    const {memory}=demo.data;
    demo.data.album=[memory];
    let finish;
    const navigate=demo.ports.openSource;
    demo.ports.openSource=async(target,isCurrent=()=>true)=>{
      await new Promise(resolve=>{finish=resolve;});
      return isCurrent()?navigate(target):error('cancelled');
    };
    const panel=mount({...demo.ports,ref:memory.ref});
    await panel.ready;
    await click('source-record');
    if (change==='route') await click('tab-invites');
    if (change==='refresh') await panel.refresh();
    if (change==='destroy') panel.destroy();
    finish();await tick();
    assert.equal(calls('openSource').length,change==='none'?1:0,change);
    panel.destroy();
  }
});

test('a budget read finishing during a separate action still enables the current room afterward',async()=>{
  const {demo,mount,click,node,root}=pageFixture();
  let status,source;
  demo.override=req=>req.action==='automation.status'?new Promise(resolve=>{status=resolve;}):undefined;
  demo.ports.openSource=()=>new Promise(resolve=>{source=resolve;});
  const panel=mount();
  await tick();await click('source-ending');
  status(ok({...demo.data.status,remaining_room:2,enabled:true,today:{attempts:8}}));
  await panel.ready;
  source(ok({}));await tick();
  assert.ok(!node('remember').disabled);
  assert.match(root.textContent,/预计最多尝试 2 次/);
  assert.match(root.textContent,/今日剩余 0 次.*改日/);
  panel.destroy();
});

test('a pending, mismatched or failed budget cannot confirm, and a conflict requires a fresh click',async()=>{
  const {demo,mount,click,node,root,calls,find}=pageFixture();
  let finish;
  demo.override=req=>req.action==='automation.status'?new Promise(resolve=>{finish=resolve;}):undefined;
  const panel=mount();
  await tick();
  assert.equal(node('remember').disabled,true);
  node('remember').emit('click');
  finish(error('offline'));await panel.ready;
  assert.equal(node('remember').disabled,true);
  const active={...demo.data.status,rev:5,enabled:true,remaining_room:3,today:{attempts:7}};
  demo.override=req=>req.action==='automation.status'?ok({...active,room:{id:18}}):undefined;
  await click('budget-retry');
  assert.equal(node('remember').disabled,true);
  demo.override=req=>req.action==='automation.status'?ok({...active,room:{attempts:1}}):undefined;
  await click('budget-retry');
  assert.match(root.textContent,/预计最多尝试 3 次/);
  assert.match(root.textContent,/今日剩余 1 次.*改日/);
  assert.equal(calls('confirmMemory').length,0);
  const confirm=demo.ports.confirmMemory;
  demo.ports.confirmMemory=source=>{
    demo.log.push(['confirmMemory',copy(source)]);
    active.rev++;active.remaining_room=0;
    return error('conflict');
  };
  await click('remember');
  assert.deepEqual(calls('confirmMemory'),[{room:17,round:2,automation_rev:5}]);
  assert.match(root.textContent,/预计最多尝试 0 次/);
  assert.ok(!find('retry'));
  assert.deepEqual(calls('album.detail'),[]);
  demo.ports.confirmMemory=confirm;
  await click('remember');
  assert.deepEqual(calls('confirmMemory')[1],{room:17,round:2,automation_rev:6});
  panel.destroy();
});

test('saving a setting blocks confirmation across navigation; inviting alone makes no attempt',async()=>{
  const {demo,mount,click,change,node,root,calls}=pageFixture();
  const panel=mount();await panel.ready;
  await click('settings');
  assert.match(root.textContent,/同一次模型请求/);
  assert.match(root.textContent,/全局静音.*屏蔽.*取消.*阻止双方/);
  await change('enabled',true);await change('posts',false);
  await change('comments',false);await change('invites',true);
  let complete;
  demo.override=req=>req.action==='automation.configure'?new Promise(resolve=>{complete=resolve;}):undefined;
  await click('submit');await click('back');await panel.refresh();
  assert.equal(node('remember').disabled,true);
  assert.equal(calls('confirmMemory').length,0);
  Object.assign(demo.data.status,calls('automation.configure')[0].payload,{rev:2});
  complete(ok({rev:2,replayed:false}));await tick();
  assert.match(root.textContent,/自动发帖已关闭.*本次自动互动 0 次/);
  await click('remember');
  assert.deepEqual(calls('confirmMemory'),[{room:17,round:2,automation_rev:2}]);
  panel.destroy();
});

test('valid long and joined member IDs survive all the way to the exact interview payload',async()=>{
  const {demo,mount,click,find,calls}=pageFixture();
  const ids=['A'.repeat(129),'灯'.repeat(257),'👩‍🔬'];
  const bad=['','我',' 前','后 ','中\0间','\u0085外','\u001d外'];
  const members=[...ids,...bad].map(id=>({id,name:'同名'}));
  demo.data.memory.witnesses=demo.data.candidate.witnesses=ids;
  const panel=mount({...demo.ports,members});
  await panel.ready;
  for (const id of bad) assert.ok(!find('mute-'+id));
  for (const id of ids) assert.ok(find('mute-'+id));
  await click('remember');await click('interview');await click('prepare');
  assert.deepEqual(calls('interview.prepare')[0].payload.members,ids);
  assert.match(calls('interview.prepare')[0].request_id,/^[a-f0-9]{32}$/);
  panel.destroy();
});

test('an offline automation retry stays bound to its original revision and never blocks a fresh stop',async()=>{
  for (const outcome of ['unchanged','changed','pause']) {
    const {demo,mount,click,change,node,find,calls,root}=pageFixture();
    demo.data.status.enabled=outcome==='pause';
    const h=mount();await h.ready;
    await click('settings');await change('enabled',true);await change('limit','20');
    let read;
    demo.override=req=>req.action==='automation.configure'?error('offline'):
      req.action==='automation.status'?new Promise(resolve=>{read=resolve;}):undefined;
    await click('submit');
    const [first]=calls('automation.configure');
    assert.equal(first.expected_rev,1);
    assert.equal(first.payload.day_limit,20);
    await click('status-retry');
    assert.equal(node('retry').disabled,true);
    node('retry').emit('click');
    assert.equal(calls('automation.configure').length,1);
    demo.override=undefined;
    if (outcome==='changed') Object.assign(demo.data.status,{rev:5,enabled:false,day_limit:3});
    const response=ok({...demo.data.status,remaining_room:3});
    if (outcome==='pause') await click('pause');
    read(response);await tick();
    if (outcome==='unchanged') {
      await click('retry');
      assert.deepEqual(calls('automation.configure'),[first,first]);
    } else {
      assert.ok(!find('retry'));
      assert.equal(calls('automation.configure').length,1);
      if (outcome==='pause') {
        assert.equal(calls('automation.pause').length,1);
        assert.match(root.textContent,/已暂停/);
      } else {
        assert.equal(node('enabled').checked,false);
        assert.equal(node('limit').value,'3');
        assert.match(root.textContent,/核对最新设置/);
        await change('limit','4');await click('submit');
        const second=calls('automation.configure')[1];
        assert.equal(second.expected_rev,5);
        assert.notEqual(second.request_id,first.request_id);
        assert.equal(second.payload.day_limit,4);
        assert.equal(second.payload.enabled,false);
      }
    }
    h.destroy();
  }
});

test('rereading after a settings conflict clears only the resolved notice and restores feed updates',async()=>{
  for (const action of ['automation.configure','automation.pause']) {
    const {demo,mount,click,change,node,find,calls,root}=pageFixture();
    const pause=action==='automation.pause';
    demo.data.status.enabled=true;
    const h=mount();await h.ready;
    if (!pause) {await click('settings');await change('limit','20');}
    demo.override=req=>req.action===action?error('conflict'):
      req.action==='automation.status'?error('offline'):undefined;
    await click(pause?'pause':'submit');
    assert.match(root.textContent,/记录已更新/);
    await click('retry');
    assert.ok(!node('status-retry').disabled && !node('retry').disabled);
    assert.match(root.textContent,/连接中断/);
    let read;
    demo.override=req=>req.action==='automation.status'?new Promise(resolve=>{read=resolve;}):undefined;
    await click(pause?'budget-retry':'status-retry');
    assert.equal(node('retry').disabled,true);
    Object.assign(demo.data.status,{rev:2,day_limit:3});
    read(ok({...demo.data.status,remaining_room:2}));await tick();
    assert.ok(!find('notice') && !find('retry') && !find('status-retry'));
    assert.doesNotMatch(root.textContent,/记录已更新|连接中断/);
    assert.equal(calls(action).length,1);
    demo.override=undefined;
    if (!pause) {assert.equal(node('limit').value,'3');await click('back');}
    assert.equal(h.invalidate(),true);
    await tick();h.destroy();
  }
});

test('a finishing settings reread cannot dismiss a newer action retry',async()=>{
  const {demo,mount,click,node,root}=pageFixture();
  demo.data.status.enabled=true;
  const h=mount();await h.ready;
  let read,opens=0;
  demo.override=req=>req.action==='automation.pause'?error('conflict'):
    req.action==='automation.status'?new Promise(resolve=>{read=resolve;}):undefined;
  demo.ports.openSource=()=>++opens===1?error('offline'):ok({});
  await click('pause');await click('retry');
  await click('source-ending');
  const newer=node('retry');
  read(ok({...demo.data.status,rev:2,remaining_room:2}));await tick();
  assert.match(root.textContent,/连接中断/);
  assert.equal(node('retry'),newer);
  assert.equal(h.invalidate(),false);
  await click('retry');
  assert.equal(opens,2);
  h.destroy();
});

test('budget and settings retries hold keyboard focus until the owner moves it',async()=>{
  for (const area of ['budget','status']) for (const result of ['success','failure','move']) {
    const {demo,mount,click,node,focus,root}=pageFixture();
    demo.override=req=>req.action==='automation.status'?error('offline'):undefined;
    const h=mount();await h.ready;
    if (area==='status') await click('settings');
    let complete;
    demo.override=req=>req.action==='automation.status'?new Promise(resolve=>{complete=resolve;}):undefined;
    await click(area+'-retry');
    assert.equal(focus(),area+'-wait');
    assert.equal(node(focus()).attrs.role,'status');
    if (result==='move') node('tab-invites').focus();
    complete(result==='failure'?error('offline'):ok({...demo.data.status,remaining_room:3}));
    await tick();
    assert.equal(focus(),result==='move'?'tab-invites':result==='failure'?area+'-retry':area==='budget'?'remember':'enabled');
    assert.ok(root.contains(root.ownerDocument.activeElement));
    h.destroy();
  }
});

test('a worker warning is visible on both budget views without exposing a diagnostic',async()=>{
  const {demo,mount,click,root}=pageFixture();
  demo.data.status.warning='internal worker diagnostic';
  const h=mount();await h.ready;
  for (const settings of [false,true]) {
    if (settings) await click('settings');
    assert.match(root.textContent,/自动互动未完成.*不会自动重发/);
    assert.doesNotMatch(root.textContent,/internal worker diagnostic/);
  }
  demo.data.status.warning='';
  await h.refresh();
  assert.doesNotMatch(root.textContent,/自动互动未完成/);
  h.destroy();
});

test('automation stays off until explicitly enabled, validates budget and can pause independently', async()=>{
  const {mount,click,change,calls,node,root} = pageFixture();
  const h = mount();
  await h.ready;
  assert.equal(calls('automation.configure').length,0);
  await click('settings');
  assert.equal(node('enabled').checked,false);
  await change('enabled',true);
  await change('limit','0');
  await click('submit');
  assert.match(root.textContent,/1 至 20/);
  assert.equal(calls('automation.configure').length,0);
  await change('limit','3');
  await change('room-limit','5');
  await click('submit');
  assert.match(root.textContent,/1 至 4/);
  assert.equal(calls('automation.configure').length,0);
  await change('room-limit','2');
  await change('invites',true);
  await change('comments',false);
  await click('submit');
  assert.deepEqual(calls('automation.configure')[0].payload,
    {enabled:true,day_limit:3,room_limit:2,posts:true,comments:false,invites:true});
  assert.equal(calls('automation.configure')[0].expected_rev,1);
  assert.match(root.textContent,/今日 0 \/ 3 次/);
  await click('pause');
  assert.match(root.textContent,/已暂停/);
  await click('resume');
  assert.equal(calls('automation.pause').length,1);
  assert.equal(calls('automation.resume').length,1);
  assert.equal(calls('automation.pause')[0].expected_rev,2);
  assert.equal(calls('automation.resume')[0].expected_rev,3);
  await change('enabled',false);
  await click('submit');
  assert.equal(calls('automation.configure').at(-1).payload.enabled,false);
  h.destroy();
});

test('seven witnesses require a smaller interview; busy or quota failures let the owner defer', async()=>{
  const {demo,mount,click,change,find,node,root,calls} = pageFixture();
  for (let i=4;i<=8;i++) {
    demo.data.members.push({id:String(i),name:'成员'+i});
    demo.data.memory.witnesses.push(String(i));
  }
  const h = mount();
  await h.ready;
  await click('remember');
  await click('interview');
  assert.equal(node('prepare').disabled,true);
  assert.match(root.textContent,/最多 6 人/);
  assert.ok(!find('choose-C'));
  await change('choose-8',false);
  await click('prepare');
  for (const [code,msg] of [['topic_busy',/群聊正在进行/],['quota',/已达到生成预算/]]) {
    demo.override = req=>req.action==='interview.start' ? error(code):undefined;
    await click('start');
    assert.match(root.textContent,msg);
    assert.doesNotMatch(root.textContent,/internal trace/);
    assert.equal(calls('openRoom').length,0);
  }
  await click('defer-interview');
  assert.equal(calls('interview.defer').length,1);
  assert.equal(calls('interview.prepare')[0].payload.members.length,6);
  await click('drafts');
  await click('plan-20');
  assert.ok(!find('defer-interview'));
  demo.override = undefined;
  await click('start');
  assert.deepEqual(calls('openRoom'),[{topic:30}]);
  assert.equal(calls('interview.start').at(-1).expected_rev,2);
  h.destroy();
});

test('invitation states route only allowed controls and never create a table', async()=>{
  const {demo,mount,click,node,find,root,calls} = pageFixture();
  const invite = {id:1,rev:1,status:'pending',config:lobby(),actions:['invite.accept']};
  demo.data.invites = [invite,{...invite,id:2,expires_at:1},{...invite,id:3,config:lobby(['A','missing'])},
    {...invite,id:4,actions:['invite.defer','invite.decline']},{...invite,id:5,actions:['invite.revoke']}];
  const h = mount();
  await h.ready;
  await click('tab-invites');
  assert.ok(!find('accept-2'));
  assert.equal(node('accept-3').disabled,true);
  assert.match(root.textContent,/过期/);
  assert.match(root.textContent,/缺少可用角色卡/);
  await click('defer-4');
  await click('decline-4');
  await click('revoke-5');
  for (const op of ['defer','decline','revoke']) assert.equal(calls('invite.'+op).length,1);
  for (const [code,pattern] of [['guest_offline',/掉线/],['room_busy',/进行中的牌桌/],
    ['duplicate',/编号已使用/],['conflict',/记录已更新/],['expired',/已过期/]]) {
    demo.override = req=>req.action==='invite.accept' ? error(code):undefined;
    await click('accept-1');
    assert.match(root.textContent,pattern);
    assert.equal(calls('invite.prefill').length,0);
  }
  demo.override = req=>req.action==='invite.prefill' ? error('active_table'):undefined;
  await click('accept-1');
  assert.ok(!find('accept-1'));
  assert.match(root.textContent,/进行中的牌桌/);
  demo.override = req=>req.action==='invite.prefill' ? ok({...invite,config:lobby(['A','A'])}):undefined;
  await click('prefill-1');
  assert.equal(calls('prefillGame').length,0);
  demo.override = undefined;
  await click('prefill-1');
  assert.deepEqual(calls('prefillGame'),[lobby()]);
  assert.equal(calls('invite.accept').length,6);
  h.destroy();
});

test('changing page before a delayed prefill never invokes the lobby port', async()=>{
  const {demo,mount,click,calls} = pageFixture();
  demo.data.invites = [accepted()];
  let finish;
  demo.override = req=>req.action==='invite.prefill' ? new Promise(resolve=>{finish=resolve;}):undefined;
  const h = mount();
  await h.ready;
  await click('tab-invites');
  await click('prefill-1');
  await click('tab-album');
  finish(ok(demo.data.invites[0]));
  await tick();
  assert.equal(calls('prefillGame').length,0);
  h.destroy();
});

test('host locators open a confirmed detail read-only, or return to the exact pending round',async()=>{
  const {demo,mount,find,calls,root} = pageFixture();
  const {memory,candidate} = demo.data;
  demo.data.album.push(memory);
  const panel = mount({...demo.ports,candidate:null,ref:{...memory.ref,body:'ignored'}});
  await panel.ready;
  assert.deepEqual(calls('album.detail'),[{action:'album.detail',ref:memory.ref}]);
  assert.deepEqual(calls('automation.status'),[{action:'automation.status'}]);
  assert.ok(find('interview') && find('propose'));
  assert.deepEqual(calls('interview.prepare'),[]);
  assert.deepEqual(calls('invite.propose'),[]);
  await panel.update({ref:null,candidate});
  assert.ok(find('remember'));
  assert.match(root.textContent,/第 17 局 · 第 2 轮/);
  assert.deepEqual(calls('confirmMemory'),[]);
  await panel.update({ref:{memory_id:41,rev:1}});
  assert.match(root.textContent,/来源版本/);
  assert.ok(!find('interview') && !find('propose'));
  panel.destroy();
});

test('S2 roots, comments and nested replies use individual IDs, counts and trusted revisions',async()=>{
  const {demo,mount,click,change,node,find,calls,root} = pageFixture();
  const {posts,comments,memory} = demo.data;
  Object.assign(posts[0],{ref:memory.ref,unread_count:2});
  Object.assign(comments[0],{ref:memory.ref,unread_count:1,unread:true});
  const panel = mount();
  await panel.ready;
  assert.match(node('tab-feed').textContent,/2/);
  assert.ok(!find('read-11'));
  await click('detail-11');
  await click('read-11');
  assert.ok(!find('read-11') && find('read-101'));
  assert.match(node('tab-feed').textContent,/1/);
  await click('read-101');
  assert.equal(node('tab-feed').textContent,'动态');
  assert.deepEqual(calls('feed.read').map(r=>[r.payload,r.expected_rev]),[[{id:11},1],[{id:101},2]]);
  await click('like-101');
  await click('like-101');
  assert.deepEqual(calls('feed.like').map(r=>r.payload),[{id:101,liked:true},{id:101,liked:false}]);
  await click('reply-101');
  await change('text','试试站在高处。');
  await click('submit');
  const [reply] = calls('feed.reply');
  assert.deepEqual(reply.payload,{parent_id:101,body:'试试站在高处。'});
  assert.equal(reply.expected_rev,2);
  assert.deepEqual(reply.ref,memory.ref);
  assert.match(root.textContent,/回复 小满/);
  assert.ok(!find('reply-103'));
  await click('delete-comment-103');
  await click('confirm');
  assert.deepEqual(calls('feed.delete')[0].payload,{id:103});
  for (const name of ['feed.read','feed.like','feed.delete']) {
    for (const req of calls(name)) {
      assert.deepEqual(Object.keys(req).sort(),['action','expected_rev','payload','request_id']);
      assert.match(req.request_id,/^[a-zA-Z0-9._:-]{1,128}$/);
    }
  }
  panel.destroy();
});

test('S2 pagination follows the server cursor even after permissions filter an entire page',async()=>{
  const {demo,mount,click,change,node,find,calls,root} = pageFixture();
  const {posts,comments} = demo.data;
  demo.override = req=>{
    if (req.action==='feed.list') return req.payload?.before===42 ?
      ok({items:posts,more:false,before:null}) : ok({items:[],more:true,before:42});
    if (req.action==='feed.detail') return req.payload.before===90 ?
      ok({post:posts[0],comments:[],more:false,before:null}) :
      ok({post:posts[0],comments,more:true,before:90});
  };
  const panel = mount();
  await panel.ready;
  assert.ok(!find('mute-A'));
  await click('older');
  assert.deepEqual(calls('feed.list')[1],{action:'feed.list',payload:{before:42}});
  await click('detail-11');
  await click('reply-101');
  await change('text','仅回复这一条评论');
  await click('older');
  assert.deepEqual(calls('feed.detail').at(-1),{action:'feed.detail',payload:{id:11,before:90}});
  assert.equal(node('text').value,'');
  assert.match(root.textContent,/取消针对它的回复/);
  assert.ok(!find('older'));
  await click('newer');
  assert.ok(find('reply-101'));
  await click('back');
  assert.deepEqual(calls('feed.list').at(-1).payload,{before:42});
  await click('newer');
  assert.ok(!find('detail-11'));
  panel.destroy();
});

test('S2 only publishes user text, validates Unicode length and retains drafts through conflict',async()=>{
  const {demo,mount,click,change,node,root,calls} = pageFixture();
  const panel = mount();
  await panel.ready;
  await click('remember');
  await click('compose');
  for (const body of ['  ','a\0b','灯'.repeat(1001)]) {
    await change('text',body);
    await click('submit');
  }
  assert.equal(calls('feed.post').length,0);
  const body = '🌊'.repeat(1000);
  await change('text',body);
  for (const code of ['busy','limit','internal','conflict']) {
    demo.override = req=>req.action==='feed.post' ? error(code):undefined;
    await click('submit');
    assert.doesNotMatch(root.textContent,/已发布|群聊正在进行|sensitive internal/);
    assert.equal(node('text').value,body);
  }
  await click('retry');
  assert.equal(node('text').value,body);
  demo.override = req=>req.action==='feed.post' ? ok({}):undefined;
  await click('submit');
  assert.doesNotMatch(root.textContent,/已发布/);
  demo.override = undefined;
  await click('submit');
  const req = calls('feed.post').at(-1);
  assert.deepEqual(req.payload,{body});
  assert.deepEqual(req.ref,demo.data.memory.ref);
  assert.deepEqual(Object.keys(req).sort(),['action','payload','ref','request_id']);
  assert.match(root.textContent,/已发布/);
  panel.destroy();
});

test('S2 usage distinguishes unmeasured attempts, counts and remaining room budget',async()=>{
  const {demo,mount,click,root} = pageFixture();
  const status = demo.data.status;
  Object.assign(status,{today:{attempts:3,known_tokens:null,unknown_tokens:3},uncertain:1});
  const panel = mount();
  await panel.ready;
  await click('settings');
  assert.match(root.textContent,/另有 3 次用量未知/);
  assert.doesNotMatch(root.textContent,/已知用量/);
  assert.match(root.textContent,/第 17 局还可尝试 3 次/);
  assert.match(root.textContent,/不会自动重发/);
  Object.assign(status.today,{known_tokens:17,unknown_tokens:1});
  await panel.refresh();
  assert.match(root.textContent,/已知用量 17 tokens/);
  assert.match(root.textContent,/另有 1 次用量未知/);
  panel.destroy();
});

test('S1 pages group by room, open only the selected anchor and revalidate each round',async()=>{
  const {demo,mount,click,change,find,node,root,calls} = pageFixture();
  const {memory} = demo.data;
  const earlier = {memory_id:30,rev:1};
  const room = {game_type:'beacon',room:17,witnesses:['A','B'],at:memory.at};
  const cursor = '[123,17,"beacon"]';
  const options = [{round:1,ref:earlier,body:'第一轮公开结果'},{round:2,ref:memory.ref,body:memory.body}];
  demo.override = req=>{
    if (req.action==='album.list') return req.payload?.cursor ? ok({items:[],next_cursor:null}) :
      ok({items:[{...room,ref:earlier,round_count:2}],next_cursor:cursor});
    if (req.action==='album.detail') return ok({...room,rounds:options});
  };
  const panel = mount();
  await panel.ready;
  await click('tab-album');
  assert.match(root.textContent,/已确认 2 轮/);
  assert.doesNotMatch(root.textContent,/供能|第一轮公开结果/);
  await click('older');
  assert.deepEqual(calls('album.list').at(-1).payload,{cursor});
  await click('newer');
  await click('album-30');
  assert.match(root.textContent,/第一轮公开结果/);
  assert.doesNotMatch(root.textContent,/供能/);
  await click('compose');
  await change('text','第一轮的感想');
  await click('round-2');
  assert.ok(!find('text'));
  assert.deepEqual(calls('album.detail').map(r=>r.ref),[earlier,memory.ref]);
  assert.match(root.textContent,/供能/);
  assert.doesNotMatch(root.textContent,/第一轮公开结果/);
  assert.equal(node('round-2').attrs['aria-pressed'],'true');
  await click('source-record');
  assert.deepEqual(calls('openSource')[0],{ref:memory.ref,room:17,round:2,god:false,roster:false,channel:'public'});
  options[1].ref={memory_id:41,rev:3};
  await panel.refresh();
  assert.ok(!find('interview'));
  assert.doesNotMatch(root.textContent,/供能/);
  panel.destroy();
});

test('S1 private tags and change history require the exact card owner, never a generic owner view',async()=>{
  const {demo,mount,click,root,calls,find} = pageFixture();
  const {personal} = demo.data;
  let inspected = 0;
  demo.override = req=>{
    if (req.action==='relation.overview') {
      return ok({items:[{owner:'A',peer:'B',shared_games:0,get ratings(){
        inspected++;
        return {trust:{value:1,at:personal.at,memory_ref:personal.memory_ref,
          previous:{value:-1,at:personal.at-1,memory_ref:{memory_id:39,rev:1}}}};
      }}]});
    }
    if (req.action==='relation.timeline') {
      return ok({items:[{kind:'impression',memory_ref:personal.memory_ref,at:personal.at,
        get tags(){ inspected++; return {trust:1}; },get body(){throw Error('raw note');}}],
        next_cursor:req.payload.cursor?null:'[1,42]'});
    }
  };
  const panel = mount({...demo.ports,cardOwner:null});
  await panel.ready;
  await click('tab-relations');
  assert.equal(inspected,0);
  assert.match(root.textContent,/尚不了解/);
  await panel.update({cardOwner:'A'});
  assert.match(root.textContent,/此前负向/);
  assert.match(root.textContent,/信任 · 正向/);
  assert.ok(!find('source-entry-42'));
  await click('older');
  assert.deepEqual(calls('relation.timeline').at(-1).payload,{owner:'A',peer:'B',cursor:'[1,42]'});
  await click('swap');
  assert.deepEqual(calls('relation.timeline').at(-1).payload,{owner:'B',peer:'A'});
  assert.doesNotMatch(root.textContent,/信任 · 正向|此前负向/);
  await click('swap');
  await panel.update({cardOwner:null});
  assert.doesNotMatch(root.textContent,/信任 · 正向|此前负向/);
  panel.destroy();
});

test('S3 selects the host and question before preparation, keeps busy drafts and rejects stale receipts',async()=>{
  const {demo,mount,click,change,root,find,calls} = pageFixture();
  const panel = mount();
  await panel.ready;
  await click('remember');
  await click('interview');
  await change('host','B');
  await change('mode','free');
  await change('question','灯'.repeat(241));
  await click('prepare');
  assert.equal(calls('interview.prepare').length,0);
  await change('question','下一轮如何配合？');
  demo.override = req=>req.action==='interview.prepare'?ok({
    ...req.payload,ref:req.ref,id:12,rev:1,status:'draft',host:'B',actions:['interview.defer'],
    blockers:[{code:'topic_busy',message:'private detail'}]
  }):undefined;
  await click('prepare');
  assert.deepEqual(calls('interview.prepare')[0].payload,{members:['B','A'],mode:'free',question:'下一轮如何配合？'});
  assert.ok(find('defer-interview') && !find('start'));
  assert.match(root.textContent,/先结束原话题/);
  assert.doesNotMatch(root.textContent,/private detail/);
  demo.override = req=>req.action==='interview.defer'?ok({id:12,rev:2,status:'deferred',
    actions:[],blockers:[{code:'stale'}]}):undefined;
  await click('defer-interview');
  assert.match(root.textContent,/失效/);
  assert.doesNotMatch(root.textContent,/采访已暂缓/);
  panel.destroy();
});

test('adjusting stale seats needs a second live check and never bypasses other blockers',async()=>{
  const {demo,mount,click,node,find,calls}=pageFixture();
  demo.data.members[1].enabled=false;
  const config={...lobby(),guests:1};
  const draft={...accepted(16),config,can_confirm:false,
    blockers:[{code:'member_disabled'},{code:'guest_offline'}]};
  demo.data.invites=[draft,
    {...draft,id:15,blockers:[...draft.blockers,{code:'room_busy'}]},
    {...draft,id:14,blockers:[{code:'muted'}]},
    {...draft,id:13,blockers:[{code:'cooldown'}]}];
  const h=mount({...demo.ports,tab:'invites'});
  await h.ready;
  assert.ok(node('prefill-16').disabled);
  for(const id of [13,14,15])assert.ok(!find('adjust-'+id));
  demo.override=req=>req.action==='invite.prefill'?ok({...draft,blockers:[{code:'room_busy'}]}):undefined;
  await click('adjust-16');
  assert.equal(calls('prefillGame').length,0);
  demo.override=undefined;
  await click('adjust-16');
  assert.deepEqual(calls('prefillGame'),[config]);
  assert.equal(calls('invite.prefill').length,2);
  assert.deepEqual(calls('invite.consume'),[]);
  h.destroy();
});

test('only eligible cards and a legal number of seats can be proposed for a different game',async()=>{
  const {demo,mount,click,change,node,calls,root}=pageFixture();
  demo.data.members[2].tableEligible=false;
  const h=mount({...demo.ports,tableSizes:{millions:[3,4,5,6,7,8],beacon:[2,3,4,5,6],wolf:[9,10,12]}});
  await h.ready;
  await click('remember');
  await click('propose');
  await change('invite-game','millions');
  assert.ok(node('send-invite').disabled);
  assert.match(root.textContent,/还差 1 席/);
  await change('guest-seats','1');
  assert.ok(!node('send-invite').disabled);
  await change('choose-C',true);
  assert.ok(node('send-invite').disabled);
  await change('choose-C',false);
  await click('send-invite');
  assert.deepEqual(calls('invite.propose')[0].payload,{game_type:'millions',members:['A','B'],guests:1});
  h.destroy();
});

test('S3 invitation blockers, terminal states and lobby options are honored without a table start',async()=>{
  const {demo,mount,click,find,node,calls,root} = pageFixture();
  const config = {...lobby(),game_type:'millions',host:true,guests:1,options:{no_repeat:true}};
  demo.data.invites=[
    {...accepted(10),can_confirm:false,blockers:[{code:'room_busy'}]},
    {...accepted(9),can_confirm:false,blockers:[{code:'guest_offline'}]},
    {...accepted(8),config},
    {id:7,rev:3,status:'consumed',room_id:99},
    {id:6,rev:1,status:'invalid',blockers:[{code:'invalid_source'}]},
    {id:5,rev:2,status:'expired'}
  ];
  const panel = mount();
  await panel.ready;
  await click('tab-invites');
  assert.match(root.textContent,/进行中的牌桌/);
  assert.match(root.textContent,/访客已掉线/);
  assert.match(root.textContent,/已开局/);
  assert.match(root.textContent,/已过期/);
  assert.match(root.textContent,/已失效/);
  assert.equal(node('prefill-10').disabled,true);
  assert.equal(node('prefill-9').disabled,true);
  assert.ok(find('revoke-10'));
  await click('revoke-10');
  assert.deepEqual(calls('invite.revoke')[0].payload,{id:10});
  for (const patch of [
    {config:{...config,guests:0}}, {config:{...config,options:{secret:'x'}}},
    {can_confirm:false}, {actions:[]}, {blockers:[{code:'guest_offline'}]}
  ]) {
    demo.override=req=>req.action==='invite.prefill' ? ok({...accepted(8),config,...patch}):undefined;
    await click('prefill-8');
    assert.equal(calls('prefillGame').length,0);
  }
  demo.override = undefined;
  await click('prefill-8');
  assert.deepEqual(calls('prefillGame'),[config]);
  assert.deepEqual(calls('invite.consume'),[]);
  panel.destroy();
});

test('S3 keeps original settings via an empty proposal, and validates an explicit id cursor',async()=>{
  const {demo,mount,click,calls} = pageFixture();
  const panel = mount();
  await panel.ready;
  await click('remember');
  await click('propose');
  await click('send-invite');
  assert.deepEqual(calls('invite.propose')[0].payload,{});
  assert.deepEqual(calls('invite.propose')[0].ref,demo.data.memory.ref);
  demo.override = req=>req.action==='invite.list' ?
    ok({items:[accepted(24),accepted(20)],more:!req.payload?.before}):undefined;
  await panel.refresh();
  await click('older');
  assert.deepEqual(calls('invite.list').at(-1).payload,{before:20});
  await click('newer');
  assert.ok(!calls('invite.list').at(-1).payload);
  panel.destroy();
});

// Run under the workspace guard with an installed Playwright and, optionally,
// AGENTBOARD_TEST_BROWSER. Intercept even the initial HTML and avatar in memory.
if (process.argv[2]==='--offline-browser') {
  test('temporary local-only browser page exercises both native scripts', {timeout:90000},async()=>{
    const {chromium} = require('playwright');
    const port = Number(process.env.PWG_PORT);
    assert.ok(port>0 && port<65536 && port!==8765,'Use a guard lease with --port auto');
    const base = 'http://127.0.0.1:'+port;
    const browser = await chromium.launch({headless:true,executablePath:process.env.AGENTBOARD_TEST_BROWSER||undefined});
    try {
      const unexpected = [], errors = [], photos = [];
      const serve = route=>{
        const url = route.request().url();
        if (url===base+'/') return route.fulfill({contentType:'text/html; charset=utf-8',
          body:'<!doctype html><html lang="zh-CN"><meta name="viewport" content="width=device-width,initial-scale=1">'+
          '<link rel="icon" href="data:,"><title>S4</title><body><div id="root"></div></body></html>'});
        if (['sample-v1','sample-motion'].some(v=>url===base+'/api/avatar?agent=A&v='+v)) {
          photos.push(url);
          return route.fulfill({contentType:'image/svg+xml',body:
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 42 42"><rect width="42" height="42" fill="#fde7c7"/>'+
            '<path d="M9 30V13l5 3a13 13 0 0 1 14 0l5-3v17q-12 10-24 0Z" fill="#b96036"/>'+
            '<path d="M15 23v2m12-2v2m-8 3q2 3 4 0" stroke-linecap="round" stroke-width="2" stroke="white" fill="none"/></svg>'});
        }
        unexpected.push(url);
        return route.abort();
      };
      async function openPage(viewport,touch=false) {
        const page = await browser.newPage({viewport,locale:'zh-CN',serviceWorkers:'block',hasTouch:touch,isMobile:touch});
        page.setDefaultTimeout(5000);
        page.on('pageerror',e=>errors.push(e.message));
        await page.route('**/*',serve);
        await page.goto(base+'/');
        for (const file of ['style.css','cards.css','games.css','room.css','bonds.css','ap_reactions.css','ap_panel.css']) {
          await page.addStyleTag({content:web(file)});
        }
        await page.addScriptTag({content:web('ap_reactions.js')});
        await page.addScriptTag({content:script});
        await page.addScriptTag({content:'window.lighthouse = '+lighthouse.toString()+';'});
        return page;
      }
      const page = await openPage({width:1440,height:900});
      const key = id=>page.locator('[data-ap-key="'+id+'"]');
      const click = id=>key(id).click();
      const focus = ()=>page.evaluate(()=>document.activeElement.dataset.apKey);
      const screenshot = async name=>{
        if (process.env.PWG_LOGS) await page.screenshot({path:join(process.env.PWG_LOGS,'S4-'+name+'.png'),fullPage:true});
      };
      const check = async (label,target=page)=>{
        const overflow = await target.evaluate(()=>[document.documentElement,...document.querySelectorAll('#root,#root *')]
          .filter(n=>n.clientWidth && n.scrollWidth>n.clientWidth+2 && !n.matches('input,textarea,select'))
          .map(n=>[n.tagName,n.className,n.clientWidth,n.scrollWidth]));
        assert.deepEqual(overflow,[],label+' '+JSON.stringify(overflow));
      };
      const contrast = async label=>{
        // Resolve CSS color-mix in Chromium, including the workbench dark theme.
        const low = await page.evaluate(()=>{
          const canvas = document.createElement('canvas').getContext('2d',{willReadFrequently:true});
          function luminance(color) {
            canvas.fillStyle=color;
            canvas.fillRect(0,0,1,1);
            const values = Array.from(canvas.getImageData(0,0,1,1).data.slice(0,3),v=>v/255)
              .map(v=>v<=.04045 ? v/12.92 : ((v+.055)/1.055)**2.4);
            return .2126*values[0]+.7152*values[1]+.0722*values[2];
          }
          const results = [];
          for (const n of document.querySelectorAll('#root *')) {
            if (!n.clientWidth || n.disabled || ![...n.childNodes].some(c=>c.nodeType===3 && c.textContent.trim())) continue;
            const fg = luminance(getComputedStyle(n).color);
            let p=n;
            while (p.parentElement && getComputedStyle(p).backgroundColor==='rgba(0, 0, 0, 0)' &&
              !p.classList.contains('ap-ending')) p=p.parentElement;
            const bg = luminance(p.classList.contains('ap-ending')?
              getComputedStyle(p).getPropertyValue('--ap-soft'):getComputedStyle(p).backgroundColor);
            const ratio=(Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
            if (ratio<4.5) results.push([n.className,ratio.toFixed(2)]);
          }
          return results;
        });
        assert.deepEqual(low,[],label+' text contrast '+JSON.stringify(low));
      };
      const mount = (target=page)=>target.evaluate(async()=>{
        window.demo = window.lighthouse();
        demo.ports.draftStore = new Map();
        window.panel = window.AgentBoardAfterparty.mount(document.getElementById('root'),demo.ports);
        await panel.ready;
      });
      const reopen = (target,album=false)=>target.evaluate(async selected=>{
        panel.destroy();
        const ports=selected?{...demo.ports,ref:demo.data.memory.ref,intent:'interview'}:demo.ports;
        window.panel=window.AgentBoardAfterparty.mount(document.getElementById('root'),ports);
        await panel.ready;
      },album);
      await mount();
      await page.waitForFunction(()=>document.querySelector('.ap-portrait img')?.naturalWidth>0);
      assert.equal(await page.locator('.ap-reaction[data-ap-expression=happy]').count(),1);
      assert.equal(await page.locator('.ap-initial').last().textContent(),'小');
      await check('wide');
      await contrast('wide');
      assert.equal(await page.getByRole('img',{name:'阿光，开心'}).count(),1);
      await page.keyboard.press('Tab');
      assert.equal(await focus(),'refresh');
      assert.equal(await key('refresh').evaluate(n=>getComputedStyle(n).outlineStyle),'solid');
      await page.keyboard.press('Tab');
      assert.equal(await focus(),'settings');
      await screenshot('1440');
      await page.setViewportSize({width:390,height:844});
      await check('phone');
      await screenshot('390');
      for (const scope of ['budget','status']) {
        if (scope==='status') await click('settings');
        await page.evaluate(async()=>{
          demo.override=req=>req.action==='automation.status'?{ok:false,error:{code:'offline'}}:undefined;
          await panel.refresh();
          demo.override=req=>req.action==='automation.status'?new Promise(resolve=>{window.resumeBudget=resolve;}):undefined;
        });
        for (const outcome of ['failure','success']) {
          await key(scope+'-retry').press('Enter');
          assert.equal(await focus(),scope+'-wait');
          assert.equal(await key(scope+'-wait').evaluate(n=>getComputedStyle(n).outlineStyle),'solid');
          const move=scope==='budget' && outcome==='success';
          if (move) await page.keyboard.press('Tab');
          const moved=await focus();
          if (move) assert.equal(moved,'source-ending');
          await page.evaluate(ok=>resumeBudget(ok?{ok:true,data:{...demo.data.status,remaining_room:3}}:
            {ok:false,error:{code:'offline'}}),outcome==='success');
          await key(scope+'-wait').waitFor({state:'detached'});
          assert.equal(await focus(),outcome==='failure'?scope+'-retry':move?moved:'enabled');
        }
        await page.evaluate(()=>{demo.override=undefined;});
      }
      await click('back');
      await page.evaluate(()=>{
        demo.override=req=>req.action==='feed.post'?new Promise(resolve=>{window.finishPost=resolve;}):undefined;
      });
      await key('compose').press('Enter');
      await key('text').fill('确认前不重发');
      await key('submit').press('Enter');
      await reopen(page);
      assert.equal(await key('text').inputValue(),'确认前不重发');
      await key('text').focus();
      await page.evaluate(()=>{
        finishPost({ok:true,data:{id:93,rev:1,replayed:false}});
        demo.override=undefined;
      });
      await key('compose').waitFor();
      assert.equal(await focus(),'compose');
      assert.equal(await page.evaluate(()=>demo.log.filter(([name])=>name==='feed.post').length),1);
      const beforeRevocation = photos.length;
      await page.evaluate(async()=>{
        demo.data.posts[0].emoji = null;
        await panel.refresh();
      });
      assert.equal(await page.getByRole('img',{name:'阿光，平静'}).count(),1);
      await page.evaluate(async()=>{
        Object.assign(demo.data.posts[0],{hidden:true,emoji:'sad'});
        await panel.refresh();
      });
      assert.equal(await page.getByRole('img',{name:'阿光，平静'}).count(),1);
      assert.equal(photos.length,beforeRevocation);
      // The revoked reaction check above is not an authorized reply target.
      await page.evaluate(async()=>{
        Object.assign(demo.data.posts[0],{hidden:false,emoji:null});
        await panel.refresh();
      });
      await key('detail-11').focus();
      await page.keyboard.press('Enter');
      await key('text').waitFor();
      assert.equal(await focus(),'back');
      await click('reply-101');
      assert.equal(await focus(),'text');
      await key('text').fill('下轮我想再试试。');
      await reopen(page);
      await key('detail-11').press('Enter');
      assert.equal(await key('text').inputValue(),'下轮我想再试试。');
      assert.equal(await key('cancel-reply').count(),1);
      await click('submit');
      await page.getByText('回复 小满',{exact:true}).waitFor();
      await check('two levels of comments');
      await screenshot('comments');
      await click('delete-comment-103');
      assert.equal(await focus(),'cancel-confirm');
      await page.keyboard.press('Escape');
      assert.equal(await focus(),'delete-comment-103');
      await page.keyboard.press('Escape');
      await key('detail-11').waitFor();
      assert.equal(await focus(),'detail-11');
      await click('remember');
      await click('interview');
      await key('question').fill('下一局怎样分工？');
      await key('host').selectOption('B');
      await key('mode').selectOption('free');
      await click('settings');
      await key('back').press('Enter');
      assert.equal(await key('host').inputValue(),'B');
      await reopen(page,true);
      assert.equal(await key('mode').inputValue(),'free');
      assert.equal(await key('question').inputValue(),'下一局怎样分工？');
      assert.equal(await page.evaluate(()=>[...demo.ports.draftStore.values()].length),0);
      await check('choose interview');
      await screenshot('roster');
      await click('prepare');
      await check('interview');
      await screenshot('interview');
      await click('start');
      await click('propose');
      await key('choose-B').uncheck();
      await key('choose-C').check();
      await click('send-invite');
      await click('accept-55');
      await page.waitForFunction(()=>demo.log.some(([name])=>name==='prefillGame'));
      const log = await page.evaluate(()=>demo.log);
      assert.deepEqual(log.find(r=>r[0]==='openRoom')[1],{topic:30});
      assert.deepEqual(log.find(r=>r[0]==='prefillGame')[1],lobby(['A','C']));
      await screenshot('prefill');
      await click('tab-album');
      await page.getByText('已确认 1 轮',{exact:true}).waitFor();
      await check('album');
      await screenshot('album');
      await click('album-41');
      await click('drafts');
      await page.getByText('本页没有这条共同经历的采访草稿。',{exact:true}).waitFor();
      await page.keyboard.press('Escape');
      assert.equal(await focus(),'drafts');
      await click('tab-relations');
      await page.getByText('个人看法 · 仅持有者',{exact:true}).waitFor();
      await check('timeline');
      await contrast('timeline');
      await screenshot('timeline');
      await click('swap');
      assert.equal(await page.getByText('个人看法 · 仅持有者',{exact:true}).count(),0);
      await key('to').selectOption('C');
      await page.getByText('尚不了解',{exact:true}).waitFor();
      await check('relations');
      await click('settings');
      await contrast('settings');
      await screenshot('settings');
      await key('expressions').uncheck();
      await click('tab-feed');
      await key('detail-11').waitFor();
      assert.equal(await page.locator('.ap-caption:visible').count(),0);
      await page.emulateMedia({reducedMotion:'reduce'});
      await page.evaluate(()=>document.body.classList.add('dark'));
      await mount();
      assert.equal(await page.locator('.ap-portrait svg').first().evaluate(n=>getComputedStyle(n).transform),'none');
      await contrast('dark');
      await screenshot('dark');
      await page.evaluate(async()=>{
        const long = '岸边的小灯亮了，风从很远的地方吹过来。'.repeat(12)+'x'.repeat(120);
        demo.data.members[0].name = long;
        demo.data.posts[0].body = '<img src=x onerror="alert(1)">'+long;
        demo.data.candidate.body = long;
        await panel.update({members:demo.data.members,candidate:demo.data.candidate});
      });
      assert.equal(await page.locator('.ap-body img').count(),0);
      for (const width of [1440,1101,1100,791,790,753,752,561,560,390,385,384,353,352,320,280]) {
        await page.setViewportSize({width,height:844});
        await check('long text '+width);
      }
      await page.setViewportSize({width:1440,height:900});
      await page.evaluate(()=>{document.getElementById('root').style.width='300px';});
      await check('sidebar');
      await click('settings');
      await check('sidebar settings');
      await page.evaluate(()=>{document.documentElement.style.fontSize='200%';});
      await check('large settings');
      await click('tab-feed');
      await check('large feed');
      await page.evaluate(async()=>{
        document.documentElement.style.fontSize='';
        document.getElementById('root').style.width='';
        document.body.classList.remove('dark');
        demo.data.posts=[];
        await panel.update({candidate:null,members:[]});
      });
      await page.getByText('还没有动态',{exact:true}).waitFor();
      await check('empty');
      await screenshot('empty');
      await page.evaluate(()=>{
        demo.override=req=>req.action==='feed.list'?new Promise(resolve=>{window.late=resolve;}):undefined;
        window.slow=panel.refresh();
      });
      assert.equal(await page.locator('[aria-busy=true]').count(),1);
      await click('tab-album');
      await page.evaluate(async()=>{late({ok:true,data:{items:[]}});await slow;});
      await page.getByText('还没有共同回忆',{exact:true}).waitFor();
      const before = photos.length;
      await page.evaluate(async()=>{
        window.previous = demo;
        window.guest = lighthouse();
        window.panel = window.AgentBoardAfterparty.mount(document.getElementById('root'),{...guest.ports,access:'guest'});
        await panel.ready;
      });
      assert.deepEqual(await page.evaluate(()=>[previous.listeners.size,guest.listeners.size,guest.log.length]),[0,0,0]);
      assert.equal(await page.locator('#root *').count(),0);
      assert.equal(photos.length,before);
      // A single avatar remains mounted while all eight expressions change.
      // Interrupt a live transform and verify that no asset URL changes with it.
      await page.emulateMedia({reducedMotion:'no-preference'});
      const motion = await page.evaluate(async()=>{
        const frame = document.getElementById('root');
        const slot = document.createElement('span');
        frame.append(slot);
        const opts = {access:'owner',room:17,hidden:false,member:{...guest.data.members[0],avatar:'sample-motion'}};
        const h = window.AgentBoardReactions.mount(slot,opts);
        const svg = slot.querySelector('svg');
        const show = expression=>h.update({event:{expression,member:'A',room:17,authorized:true,
          visibility:'public',committed:true,at:Math.floor(Date.now()/1000)}});
        const frameTime = ()=>new Promise(resolve=>requestAnimationFrame(resolve));
        await slot.querySelector('img').decode();
        await frameTime();
        const initial = getComputedStyle(svg).transform;
        show('happy');
        await frameTime();
        const first = svg.getAnimations().map(a=>a.transitionProperty);
        show('thinking');
        await frameTime();
        const end = svg.getAnimations().map(a=>a.transitionProperty);
        const labels = [];
        for (const mood of ['neutral','happy','thinking','proud','surprised','awkward','speechless','sad']) {
          show(mood);
          labels.push(slot.querySelector('.ap-caption').textContent);
        }
        h.update({enabled:false});
        const visible = getComputedStyle(svg).visibility;
        h.destroy();
        frame.replaceChildren();
        return {initial,first,end,labels,visible};
      });
      assert.notEqual(motion.initial,'none');
      assert.deepEqual(motion.first,['transform']);
      assert.deepEqual(motion.end,['transform']);
      assert.deepEqual(motion.labels,['平静','开心','思考','得意','惊讶','尴尬','无语','沮丧']);
      assert.equal(motion.visible,'hidden');
      assert.equal(photos.length,before+1);
      await page.evaluate(async()=>{
        const root = document.getElementById('root');
        const footer = document.createElement('div');
        footer.className = 'gameRow gameFoot';
        const slot = document.createElement('div');
        const lobby = document.createElement('button');
        lobby.textContent = '返回大厅';
        footer.append('本局已结束',lobby,slot);
        const game = document.createElement('div');
        game.id='gameView';
        game.append(footer);
        root.append(game);
        const {members,candidate} = lighthouse().ports;
        window.entry = window.AgentBoardAfterparty.mount(slot,{
          access:'owner',mode:'entry',members,candidate,openPanel:locator=>{
            window.locator = locator;
            return {ok:true};
          }
        });
        await entry.ready;
      });
      await page.setViewportSize({width:390,height:844});
      await check('terminal footer');
      assert.ok((await key('enter').boundingBox()).width>80);
      await click('enter');
      assert.deepEqual(await page.evaluate(()=>window.locator),{room:17,round:2});
      await page.evaluate(()=>entry.destroy());
      const phone = await openPage({width:390,height:844},true);
      await mount(phone);
      await phone.emulateMedia({reducedMotion:'reduce'});
      await phone.evaluate(()=>{
        demo.override=req=>req.action==='automation.status'?new Promise(resolve=>{window.statusReply=resolve;}):undefined;
        window.loadingBudget=panel.refresh();
      });
      const remember=phone.locator('[data-ap-key=remember]');
      await remember.waitFor();
      assert.ok(await remember.isDisabled());
      await phone.evaluate(async()=>{
        statusReply({ok:false,error:{code:'offline'}});await loadingBudget;demo.override=undefined;
      });
      assert.ok(await remember.isDisabled());
      await phone.getByRole('button',{name:'重新读取预算'}).tap();
      await phone.getByText(/自动生成已关闭.*本次自动互动 0 次/).waitFor();
      assert.ok(await remember.isEnabled());
      assert.equal(await phone.evaluate(()=>demo.log.some(([key])=>key==='confirmMemory')),false);
      await check('touch',phone);
      assert.deepEqual(await phone.locator('#root button:visible').evaluateAll(buttons=>
        buttons.filter(n=>n.offsetHeight<44).map(n=>n.dataset.apKey)),[]);
      await phone.getByRole('button',{name:'写动态'}).tap();
      await phone.getByRole('textbox',{name:'写动态'}).fill('这次先试试键盘。');
      await reopen(phone);
      assert.equal(await phone.getByRole('textbox',{name:'写动态'}).inputValue(),'这次先试试键盘。');
      await phone.evaluate(()=>{
        demo.override=req=>req.action==='feed.post'?{ok:true,data:{rev:1,replayed:false}}:undefined;
      });
      await phone.getByRole('button',{name:'发布动态'}).tap();
      await phone.getByText(/未收到有效结果.*原请求编号/).waitFor();
      await phone.evaluate(()=>{demo.override=undefined;});
      await phone.getByRole('button',{name:'重试',exact:true}).tap();
      await phone.getByText('这次先试试键盘。',{exact:true}).waitFor();
      const posts=await phone.evaluate(()=>demo.log.filter(([name])=>name==='feed.post'));
      assert.equal(posts.length,2);
      assert.deepEqual(posts[0],posts[1]);
      await phone.getByRole('button',{name:/散场设置/}).tap();
      await phone.getByRole('checkbox',{name:'允许自动生成'}).tap();
      await phone.getByRole('spinbutton',{name:'每日最多生成次数'}).fill('2');
      await phone.getByRole('button',{name:'保存设置'}).tap();
      await phone.evaluate(()=>{
        demo.override=req=>req.action==='automation.pause'?{ok:false,error:{code:'conflict'}}:undefined;
      });
      await phone.getByRole('button',{name:'立即暂停'}).tap();
      await phone.getByRole('button',{name:'重试',exact:true}).press('Enter');
      await phone.locator('[data-ap-key=notice]').waitFor({state:'detached'});
      assert.equal(await phone.evaluate(()=>document.activeElement.dataset.apKey),'enabled');
      await phone.evaluate(()=>{demo.override=undefined;});
      await phone.getByRole('button',{name:'立即暂停'}).tap();
      await phone.getByRole('button',{name:'继续自动生成'}).waitFor();
      await check('touch pause',phone);
      await phone.close();
      assert.deepEqual(unexpected,[]);
      assert.deepEqual(errors,[]);
      console.log('S4 browser',browser.version(),'no page errors, no unexpected requests, no overflow; screenshots in PWG_LOGS');
    } finally {
      await browser.close();
    }
  });
}

test('a reply draft is tied to the precise source revision, not just the post ID', async()=>{
  const {demo,mount,click,change,node,root,calls} = pageFixture();
  const post = demo.data.posts[0];
  post.ref = {...demo.data.memory.ref};
  const h = mount();
  await h.ready;
  await click('detail-11');
  await change('text','只关联版本二的感想');
  await h.refresh();
  assert.equal(node('text').value,'只关联版本二的感想');
  post.ref.rev=3;
  await h.refresh();
  assert.equal(node('text').value,'');
  assert.match(root.textContent,/旧草稿已清除/);
  await change('text','只关联版本三的感想');
  delete post.ref;
  await h.refresh();
  assert.equal(node('text').value,'');
  assert.deepEqual(calls('feed.reply'),[]);
  h.destroy();
});

test('a rejected confirmation and unauthorized plans cannot become shared experiences or interviews', async()=>{
  const {demo,mount,root,click,find,calls} = pageFixture();
  const h = mount();
  await h.ready;
  demo.ports.confirmMemory = ()=>ok({room:17,round:2});
  await click('remember');
  assert.doesNotMatch(root.textContent,/已保存|已记下/);
  assert.ok(!find('interview'));
  assert.deepEqual(calls('album.detail'),[]);
  demo.data.album.push(demo.data.memory);
  await click('tab-album');
  await click('album-41');
  demo.override=req=>req.action==='interview.prepare'?ok({id:1,rev:2,ref:req.ref,members:['A','C']}):undefined;
  await click('interview');
  await click('prepare');
  assert.match(root.textContent,/权限/);
  assert.ok(!find('start'));
  assert.doesNotMatch(root.textContent,/供能|仅 A 的个人看法/);
  h.destroy();
});

test('footer mode is a read-free launcher and forwards only a verified locator', async()=>{
  const {demo,mount,root,find,click} = pageFixture();
  const opened = [];
  const h = mount({...demo.ports,mode:'entry',openPanel:locator=>{opened.push(copy(locator));return ok({});}});
  await h.ready;
  assert.equal(root.textContent,'散场之后');
  assert.deepEqual(demo.log,[]);
  await click('enter');
  assert.deepEqual(opened,[{room:17,round:2}]);
  await h.update({candidate:{...demo.data.candidate,ref:{...demo.data.memory.ref,body:'private'}}});
  await click('enter');
  assert.deepEqual(opened[1],{room:17,round:2,ref:{memory_id:41,rev:2}});
  await h.update({candidate:null});
  assert.ok(!find('enter'));
  assert.deepEqual(demo.log,[]);
  h.destroy();
});

test('an offline lobby handoff always rechecks expiry and never reaccepts the invitation', async()=>{
  const {demo,mount,click,calls,root} = pageFixture();
  demo.data.invites = [accepted()];
  let attempts = 0;
  demo.ports.prefillGame = ()=>{attempts++;return error('offline');};
  const h = mount();
  await h.ready;
  await click('tab-invites');
  await click('prefill-1');
  assert.equal(attempts,1);
  assert.doesNotMatch(root.textContent,/已预填大厅/);
  demo.override = req=>req.action==='invite.prefill'?error('expired'):undefined;
  await click('retry');
  assert.equal(calls('invite.prefill').length,2);
  assert.equal(calls('invite.accept').length,0);
  assert.equal(attempts,1);
  assert.match(root.textContent,/已过期/);
  h.destroy();
});

test('a slow status response cannot replace a newer paused state, and stop is independent of a slow feed', async()=>{
  const {demo,mount,click,root,calls} = pageFixture();
  Object.assign(demo.data.status,{enabled:true,today:{attempts:8}});
  const h = mount();
  await h.ready;
  assert.match(root.textContent,/已达到生成预算/);
  let resolveFeed,resolveStatus;
  demo.override = req=>{
    if (req.action==='feed.list') return new Promise(resolve=>{resolveFeed=resolve;});
    if (req.action==='automation.status' && !resolveStatus) return new Promise(resolve=>{resolveStatus=resolve;});
  };
  const old = h.refresh();
  await click('pause');
  assert.equal(calls('automation.pause').length,1);
  assert.match(root.textContent,/已暂停/);
  resolveFeed(ok({items:[]}));
  resolveStatus(ok({...demo.data.status,paused:false}));
  await old;
  assert.match(root.textContent,/已暂停/);
  h.destroy();
});

test('nonpublic rows and out-of-direction observations are discarded before reading their text', async()=>{
  const {demo,mount,click,root} = pageFixture();
  let reads = 0;
  const hidden = {...demo.data.posts[0],visibility:'private',get body(){reads++;return 'forbidden';}};
  demo.override = req=>{
    if (req.action==='feed.list') return ok({items:[hidden]});
    if (req.action==='relation.timeline') return ok({...req.payload,items:[{
      ...demo.data.personal,owner:'B',peer:'A',get tags(){reads++;return {};}
    }]});
  };
  const h = mount();
  await h.ready;
  await click('tab-relations');
  assert.match(root.textContent,/尚不了解/);
  assert.equal(reads,0);
  h.destroy();
});
